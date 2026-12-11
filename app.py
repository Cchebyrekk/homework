import re
import sqlite3
from datetime import date
from functools import wraps
from io import BytesIO
from pathlib import Path
from secrets import compare_digest, token_hex

from cachelib.file import FileSystemCache
from flask import Flask, abort, g, redirect, render_template, request, send_file, session, url_for
from flask_session import Session
from PIL import Image, ImageOps
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.config["DATABASE"] = Path(__file__).with_name("movies.db")
MAX_POSTER_BYTES = 2 * 1024 * 1024
session_dir = Path(app.instance_path) / "sessions"
session_dir.mkdir(parents=True, exist_ok=True)
app.config.update(
    SECRET_KEY=token_hex(32),
    MAX_CONTENT_LENGTH=MAX_POSTER_BYTES + 128 * 1024,
    SESSION_TYPE="cachelib",
    SESSION_CACHELIB=FileSystemCache(cache_dir=str(session_dir), mode=0o600),
    SESSION_PERMANENT=False,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_HTTPONLY=True,
)
Session(app)

statuses = {
    "planned": "В планах",
    "watching": "Смотрю",
    "watched": "Просмотрено",
}

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
        g.db.create_function("CASEFOLD", 1, str.casefold)
    return g.db


@app.teardown_appcontext
def close_db(error):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = get_db()
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS directors (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL UNIQUE
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS movies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL CHECK (length(trim(title)) > 0),
                review TEXT NOT NULL DEFAULT '',
                rating INTEGER CHECK (rating BETWEEN 1 AND 10),
                status TEXT NOT NULL CHECK (status IN ('planned', 'watching', 'watched')),
                created_at TEXT,
                director_id INTEGER REFERENCES directors(id),
                user_id INTEGER NOT NULL REFERENCES users(id),
                poster BLOB,
                CHECK (status != 'watched' OR (length(trim(review)) > 0 AND rating IS NOT NULL))
            )
        """)
        db.execute("CREATE INDEX IF NOT EXISTS movies_user_id ON movies(user_id)")


with app.app_context():
    init_db()


@app.errorhandler(404)
def not_found(error):
    return render_template("error.html", message="Страница или фильм не найдены."), 404


@app.errorhandler(sqlite3.Error)
def database_error(error):
    app.logger.error("Ошибка SQLite: %s", error)
    error_code = getattr(error, "sqlite_errorcode", 0)
    if (error_code & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return render_template("error.html", message="База данных занята. Попробуйте ещё раз."), 503
    return render_template("error.html", message="Не удалось выполнить операцию с базой данных."), 500

@app.template_global()
def csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = token_hex(32)
    return session["csrf_token"]


@app.before_request
def check_csrf():
    if request.method == "POST" and request.endpoint and (
        "user_id" in session or request.endpoint in ("login", "register")
    ):
        expected = session.get("csrf_token", "")
        received = request.form.get("csrf_token", "")
        if not expected or not compare_digest(expected.encode(), received.encode()):
            abort(400)


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "GET":
        return render_template("auth.html", registering=True, username="")
    username = request.form.get("username", "").strip().lower()
    password = request.form.get("password", "")
    if not re.fullmatch(r"[a-z0-9_]{3,30}", username):
        error = "Логин должен содержать от 3 до 30 латинских букв, цифр или подчёркиваний."
    elif not 8 <= len(password) <= 128:
        error = "Пароль должен содержать от 8 до 128 символов."
    else:
        db = get_db()
        with db:
            result = db.execute(
                """INSERT INTO users (username, password_hash) VALUES (?, ?)
                   ON CONFLICT(username) DO NOTHING""",
                (username, generate_password_hash(password)),
            )
        if result.rowcount:
            return redirect(url_for("login"))
        error = "Этот логин уже занят."
    return render_template("auth.html", registering=True, username=username, error=error), 400


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template("auth.html", registering=False, username="")
    username = request.form.get("username", "").strip().lower()
    password = request.form.get("password", "")
    user = get_db().execute(
        "SELECT id, username, password_hash FROM users WHERE username = ?", (username,)
    ).fetchone()
    if user is None or len(password) > 128 or not check_password_hash(user["password_hash"], password):
        return render_template("auth.html", registering=False, username=username,
                               error="Неверный логин или пароль."), 401
    session.clear()
    session["user_id"] = user["id"]
    session["username"] = user["username"]
    app.session_interface.regenerate(session)
    return redirect(url_for("index"))


@app.post("/logout")
@login_required
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.errorhandler(400)
def invalid_request(error):
    return render_template("error.html", message="Не удалось проверить форму. Откройте её заново."), 400


@app.errorhandler(403)
def forbidden(error):
    return render_template("error.html", message="У вас нет доступа к этой записи."), 403


@app.errorhandler(413)
def request_too_large(error):
    return render_template("error.html", message="Постер должен быть не больше 2 МБ."), 413


sort_options = {
    "newest": ("Сначала новые", "created_at IS NULL, created_at DESC, id DESC"),
    "oldest": ("Сначала старые", "created_at IS NULL, created_at, id"),
    "title": ("По названию", "CASEFOLD(title), id"),
    "rating": ("Сначала высокая оценка", "rating IS NULL, rating DESC, id DESC"),
}


@app.route("/")
@login_required
def index():
    search = request.args.get("q", "").strip()[:200]
    status = request.args.get("status", "")
    director = request.args.get("director", "")
    sort = request.args.get("sort", "newest")
    if sort not in sort_options:
        sort = "newest"

    db = get_db()
    user_id = session["user_id"]
    directors = db.execute("""
        SELECT DISTINCT directors.id, directors.name
        FROM directors JOIN movies ON movies.director_id = directors.id
        WHERE movies.user_id = ?
        ORDER BY CASEFOLD(directors.name), directors.id
    """, (user_id,)).fetchall()

    conditions = ["user_id = ?"]
    parameters = [user_id]
    if search:
        escaped = search.casefold().replace("!", "!!").replace("%", "!%").replace("_", "!_")
        pattern = f"%{escaped}%"
        conditions.append("(CASEFOLD(title) LIKE ? ESCAPE '!' OR CASEFOLD(review) LIKE ? ESCAPE '!')")
        parameters.extend([pattern, pattern])
    if status in statuses:
        conditions.append("status = ?")
        parameters.append(status)
    else:
        status = ""
    director_ids = {str(row["id"]): row["id"] for row in directors}
    if director in director_ids:
        conditions.append("director_id = ?")
        parameters.append(director_ids[director])
    else:
        director = ""

    # В SQL подставляются только условия из кода и порядок из sort_options.
    where = " AND ".join(conditions)
    order = sort_options[sort][1]
    movies = db.execute(f"""
        SELECT id, title, rating, status, poster IS NOT NULL AS has_poster
        FROM movies WHERE {where} ORDER BY {order}
    """, parameters).fetchall()
    return render_template("index.html", movies=movies, statuses=statuses, directors=directors,
                           sort_options=sort_options, search=search, selected_status=status,
                           selected_director=director, selected_sort=sort)


def find_movie(movie_id):
    if movie_id > 2**63 - 1:
        abort(404)
    db = get_db()
    movie = db.execute("""
        SELECT movies.id, movies.title, movies.review, movies.rating, movies.status,
               movies.created_at, movies.user_id, directors.name AS director_name
        FROM movies LEFT JOIN directors ON directors.id = movies.director_id
        WHERE movies.id = ? AND movies.user_id = ?
    """, (movie_id, session["user_id"])).fetchone()
    if movie is None:
        if db.execute("SELECT 1 FROM movies WHERE id = ? AND user_id IS NOT NULL", (movie_id,)).fetchone():
            abort(403)
        abort(404)
    return movie


def read_poster(errors):
    upload = request.files.get("poster")
    if upload is None or not upload.filename:
        return None
    data = upload.read(MAX_POSTER_BYTES + 1)
    if len(data) > MAX_POSTER_BYTES:
        errors.append("Постер должен быть не больше 2 МБ.")
        return None
    try:
        with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as image:
            if image.width * image.height > 16_000_000:
                errors.append("Изображение должно быть не больше 16 мегапикселей.")
                return None
            preview = ImageOps.exif_transpose(image)
            preview.thumbnail((480, 720))
            output = BytesIO()
            preview.convert("RGB").save(output, "JPEG", quality=85)
            return output.getvalue()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        errors.append("Загрузите корректное изображение JPEG, PNG или WebP.")
        return None


def get_director_id(db, name):
    if not name:
        return None
    db.execute("INSERT INTO directors (name) VALUES (?) ON CONFLICT(name) DO NOTHING", (name,))
    return db.execute("SELECT id FROM directors WHERE name = ?", (name,)).fetchone()["id"]


@app.get("/movies/<int:movie_id>/poster")
@login_required
def movie_poster(movie_id):
    find_movie(movie_id)
    row = get_db().execute(
        "SELECT poster FROM movies WHERE id = ? AND user_id = ?", (movie_id, session["user_id"])
    ).fetchone()
    if row is None or row["poster"] is None:
        abort(404)
    response = send_file(BytesIO(row["poster"]), mimetype="image/jpeg")
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def validate_movie(title, review, rating, status, director_name):
    errors = []
    if not title:
        errors.append("Введите название фильма.")
    if len(director_name) > 120:
        errors.append("Имя режиссёра слишком длинное.")
    if status not in statuses:
        errors.append("Выберите статус фильма.")
    if status == "watched" and not review:
        errors.append("Введите отзыв о просмотренном фильме.")
    if status == "watched" and not rating:
        errors.append("Поставьте оценку просмотренному фильму.")
    if rating:
        try:
            rating_number = int(rating)
            if rating_number < 1 or rating_number > 10:
                errors.append("Оценка должна быть от 1 до 10.")
        except ValueError:
            errors.append("Оценка должна быть целым числом.")
    return errors


def read_movie_form():
    return {
        "title": request.form.get("title", ""),
        "review": request.form.get("review", ""),
        "rating": request.form.get("rating", ""),
        "status": request.form.get("status", ""),
        "director_name": request.form.get("director_name", ""),
    }


@app.route("/movies/<int:movie_id>")
@login_required
def detail(movie_id):
    movie = find_movie(movie_id)
    created_at = None
    if movie["created_at"]:
        created_at = date.fromisoformat(movie["created_at"])
    return render_template("detail.html", movie=movie, statuses=statuses,
                           created_at=created_at)


@app.route("/movies/<int:movie_id>/edit", methods=["GET", "POST"])
@login_required
def edit_movie(movie_id):
    movie = find_movie(movie_id)
    if request.method == "GET":
        values = dict(movie)
        if values["rating"] is None:
            values["rating"] = ""
        return render_template("edit.html", movie_id=movie_id, values=values,
                               statuses=statuses, errors=[])

    values = read_movie_form()
    title = values["title"].strip()
    review = values["review"].strip()
    rating = values["rating"].strip()
    status = values["status"]
    director_name = values["director_name"].strip()
    errors = validate_movie(title, review, rating, status, director_name)
    poster = read_poster(errors)
    if errors:
        return render_template("edit.html", movie_id=movie_id, values=values,
                               statuses=statuses, errors=errors), 400

    rating_number = int(rating) if rating else None
    db = get_db()
    with db:
        director_id = get_director_id(db, director_name)
        result = db.execute(
            """UPDATE movies SET title = ?, review = ?, rating = ?, status = ?,
                                 director_id = ?, poster = COALESCE(?, poster)
               WHERE id = ? AND user_id = ?""",
            (title, review, rating_number, status, director_id, poster, movie_id, session["user_id"]),
        )
        if result.rowcount == 0:
            abort(404)
    return redirect(url_for("detail", movie_id=movie_id))

@app.route("/movies/add", methods=["GET", "POST"])
@login_required
def add_movie():
    if request.method == "POST":
        values = read_movie_form()
        title = values["title"].strip()
        review = values["review"].strip()
        rating = values["rating"].strip()
        status = values["status"]
        director_name = values["director_name"].strip()
        errors = validate_movie(title, review, rating, status, director_name)
        poster = read_poster(errors)
        if errors:
            return render_template("add.html", values=values, statuses=statuses,
                                   errors=errors), 400
        rating_number = int(rating) if rating else None
        db = get_db()
        with db:
            director_id = get_director_id(db, director_name)
            db.execute(
                """INSERT INTO movies (title, review, rating, status, created_at, director_id, user_id, poster)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (title, review, rating_number, status, date.today().isoformat(), director_id,
                 session["user_id"], poster),
            )
        return redirect(url_for("index"))
    return render_template("add.html", values={"status": "watched"},
                           statuses=statuses, errors=[])


@app.route("/movies/<int:movie_id>/delete", methods=["GET", "POST"])
@login_required
def delete_movie(movie_id):
    movie = find_movie(movie_id)
    if request.method == "GET":
        return render_template("delete.html", movie=movie)

    db = get_db()
    with db:
        result = db.execute("DELETE FROM movies WHERE id = ? AND user_id = ?",
                            (movie_id, session["user_id"]))
        if result.rowcount == 0:
            abort(404)
    return redirect(url_for("index"))


if __name__ == "__main__":
    app.run()
