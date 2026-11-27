import sqlite3
from datetime import date
from pathlib import Path

from flask import Flask, abort, g, render_template, request, redirect, url_for

app = Flask(__name__)
app.config["DATABASE"] = Path(__file__).resolve().with_name("movies.db")

statuses = {
    "planned": "В планах",
    "watching": "Смотрю",
    "watched": "Просмотрено",
}

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(error):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = get_db()
    if db.execute("PRAGMA user_version").fetchone()[0] == 1:
        return

    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS movies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL CHECK (length(trim(title)) > 0),
                review TEXT NOT NULL DEFAULT '',
                rating INTEGER CHECK (rating BETWEEN 1 AND 10),
                status TEXT NOT NULL CHECK (status IN ('planned', 'watching', 'watched')),
                created_at TEXT,
                CHECK (status != 'watched' OR (length(trim(review)) > 0 AND rating IS NOT NULL))
            )
        """)
        if db.execute("PRAGMA user_version").fetchone()[0] == 0:
            db.execute("""
                INSERT INTO movies (title, review, rating, status, created_at) VALUES
                    ('Тачки', 'Понравилось, как Молния Маккуин в Радиатор-Спрингс находит друзей и учится ценить их больше, чем победу.', 7, 'watched', '2026-11-13'),
                    ('Тачки 2', 'Мэтр случайно становится участником шпионской операции. Понравилось, как гонки в разных странах сочетаются с приключениями Мэтра.', 8, 'watched', '2026-11-13'),
                    ('Шрек', 'Шрек и Осёл отправляются спасать принцессу Фиону. Больше всего понравились их перепалки и то, как мультфильм переиначивает знакомые сказки.', 8, 'watched', '2026-11-13')
            """)
            db.execute("PRAGMA user_version = 1")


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

@app.route("/")
def index():
    selected_status = request.args.get("status", "")
    db = get_db()
    if selected_status in statuses:
        movies = db.execute(
            "SELECT id, title, rating, status FROM movies WHERE status = ? ORDER BY id", (selected_status,)
        ).fetchall()
    else:
        selected_status = ""
        movies = db.execute("SELECT id, title, rating, status FROM movies ORDER BY id").fetchall()

    return render_template("index.html", movies=movies,
                           statuses=statuses, selected_status=selected_status)

def find_movie(movie_id):
    if movie_id > 2**63 - 1:
        abort(404)
    movie = get_db().execute("SELECT * FROM movies WHERE id = ?", (movie_id,)).fetchone()
    if movie is None:
        abort(404)
    return movie


def validate_movie(title, review, rating, status):
    errors = []
    if not title:
        errors.append("Введите название фильма.")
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
    }


@app.route("/movies/<int:movie_id>")
def detail(movie_id):
    movie = find_movie(movie_id)
    created_at = None
    if movie["created_at"]:
        created_at = date.fromisoformat(movie["created_at"])
    return render_template("detail.html", movie=movie, statuses=statuses,
                           created_at=created_at)


@app.route("/movies/<int:movie_id>/edit", methods=["GET", "POST"])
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
    errors = validate_movie(title, review, rating, status)
    if errors:
        return render_template("edit.html", movie_id=movie_id, values=values,
                               statuses=statuses, errors=errors), 400

    rating_number = int(rating) if rating else None
    db = get_db()
    with db:
        result = db.execute(
            "UPDATE movies SET title = ?, review = ?, rating = ?, status = ? WHERE id = ?",
            (title, review, rating_number, status, movie_id),
        )
        if result.rowcount == 0:
            abort(404)
    return redirect(url_for("detail", movie_id=movie_id))

@app.route("/movies/add", methods=["GET", "POST"])
def add_movie():
    if request.method == "POST":
        values = read_movie_form()
        title = values["title"].strip()
        review = values["review"].strip()
        rating = values["rating"].strip()
        status = values["status"]
        errors = validate_movie(title, review, rating, status)
        if errors:
            return render_template("add.html", values=values, statuses=statuses,
                                   errors=errors), 400
        rating_number = int(rating) if rating else None
        db = get_db()
        with db:
            db.execute(
                "INSERT INTO movies (title, review, rating, status, created_at) VALUES (?, ?, ?, ?, ?)",
                (title, review, rating_number, status, date.today().isoformat()),
            )
        return redirect(url_for("index"))
    return render_template("add.html", values={"status": "watched"},
                           statuses=statuses, errors=[])


@app.route("/movies/<int:movie_id>/delete", methods=["GET", "POST"])
def delete_movie(movie_id):
    movie = find_movie(movie_id)
    if request.method == "GET":
        return render_template("delete.html", movie=movie)

    db = get_db()
    with db:
        result = db.execute("DELETE FROM movies WHERE id = ?", (movie_id,))
        if result.rowcount == 0:
            abort(404)
    return redirect(url_for("index"))


if __name__ == "__main__":
    app.run(debug=True)
