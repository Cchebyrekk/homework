import importlib
import re
import shutil
import sys
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from werkzeug.security import check_password_hash


ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "films-test-password"


@pytest.fixture
def application(tmp_path, monkeypatch):
    shutil.copyfile(ROOT / "app.py", tmp_path / "films_test_app.py")
    shutil.copytree(ROOT / "templates", tmp_path / "templates")
    monkeypatch.syspath_prepend(str(tmp_path))
    module = importlib.import_module("films_test_app")
    module.app.config["TESTING"] = True
    try:
        yield module
    finally:
        sys.modules.pop("films_test_app", None)


@pytest.fixture
def client(application):
    return application.app.test_client()


def submit(client, path, *, form_url=None, **fields):
    response = client.get(form_url or path)
    assert response.status_code == 200
    token = re.search(r'name="csrf_token" value="([^"]+)"', response.text)[1]
    return client.post(path, data={**fields, "csrf_token": token})


def register(client, name):
    assert submit(client, "/register", username=name, password=PASSWORD).location == "/login"


def sign_in(client, name):
    register(client, name)
    assert submit(client, "/login", username=name, password=PASSWORD).location == "/"


@pytest.fixture
def owner(client):
    sign_in(client, "alice")
    return client


def row(application, sql, *params):
    with application.app.app_context():
        return application.get_db().execute(sql, params).fetchone()


def add_movie(application, owner, title="Тестовый фильм", **values):
    form = {"title": title, "status": "planned", **values}
    assert submit(owner, "/movies/add", **form).location == "/"
    return row(application, "SELECT id FROM movies WHERE title = ?", title)["id"]


def picture(color="red"):
    data = BytesIO()
    Image.new("RGB", (800, 1200), color).save(data, "PNG")
    data.seek(0)
    return data, "poster.png"


def test_registration_stores_password_hash(application, client):
    register(client, "Alice")
    hashed = row(application, "SELECT password_hash FROM users WHERE username = ?", "alice")[0]
    assert hashed != PASSWORD and check_password_hash(hashed, PASSWORD)


def test_wrong_password_does_not_log_in(client):
    register(client, "alice")
    response = submit(client, "/login", username="alice", password="wrong-password")
    assert response.status_code == 401
    assert "Неверный логин или пароль" in response.text
    with client.session_transaction() as session:
        assert "user_id" not in session


def test_guest_is_sent_to_login(client):
    assert client.get("/movies/add").location == "/login"
    assert client.post("/movies/add").location == "/login"
    assert "Регистрация" in client.get("/login").text


def test_login_and_logout_change_session(application, owner):
    user = row(application, "SELECT id FROM users WHERE username = ?", "alice")
    with owner.session_transaction() as session:
        assert session["user_id"] == user["id"]
        assert session["username"] == "alice"
        assert "password_hash" not in session
    assert submit(owner, "/logout", form_url="/").location == "/login"
    with owner.session_transaction() as session:
        assert "user_id" not in session


def test_create_assigns_owner_and_shows_director(application, owner):
    movie_id = add_movie(application, owner, director_name="Режиссёр", user_id="999")
    assert "Режиссёр" in owner.get(f"/movies/{movie_id}").text
    result = row(application, """SELECT users.username, directors.name FROM movies
        JOIN users ON users.id = movies.user_id
        JOIN directors ON directors.id = movies.director_id WHERE movies.id = ?""", movie_id)
    assert tuple(result) == ("alice", "Режиссёр")


def test_owner_can_edit_and_delete_movie(application, owner):
    url = f"/movies/{add_movie(application, owner)}"
    assert submit(owner, url + "/edit", title="Новое название", status="watching").location == url
    assert "Новое название" in owner.get(url).text
    assert submit(owner, url + "/delete").location == "/"
    assert row(application, "SELECT id FROM movies WHERE title = ?", "Новое название") is None
    assert owner.get(url).status_code == 404


def test_search_filter_and_sort_work_together(application, owner):
    add_movie(application, owner, "Альфа", review="Гонки", rating="7", status="watched", director_name="Первый")
    add_movie(application, owner, "Бета", review="ГОНКИ", rating="9", status="watched", director_name="Первый")
    add_movie(application, owner, "Гонки в планах", director_name="Первый")
    add_movie(application, owner, "Другие гонки", review="Гонки", rating="10", status="watched", director_name="Второй")
    director_id = row(application, "SELECT id FROM directors WHERE name = ?", "Первый")[0]
    response = owner.get("/", query_string={"q": "гонки", "status": "watched", "sort": "rating", "director": director_id})
    assert response.status_code == 200
    assert re.findall(r'<h3><a href="/movies/\d+">([^<]+)</a></h3>', response.text) == ["Бета", "Альфа"]
    assert "Фильмов не найдено" in owner.get("/", query_string={"q": "Нет совпадения"}).text


def test_other_user_cannot_read_edit_or_delete_movie(application, owner):
    url = f"/movies/{add_movie(application, owner, 'Личный фильм Алисы')}"
    other = application.app.test_client()
    sign_in(other, "bob")
    assert "Личный фильм Алисы" not in other.get("/").text
    response = other.get(url)
    assert response.status_code == 403
    assert "Личный фильм Алисы" not in response.text
    assert submit(other, url + "/edit", form_url="/", title="Чужой", status="planned").status_code == 403
    assert submit(other, url + "/delete", form_url="/").status_code == 403
    assert "Личный фильм Алисы" in owner.get(url).text


@pytest.mark.parametrize("token", [None, "invalid-token"])
def test_csrf_rejects_movie_creation(application, owner, token):
    owner.get("/movies/add")
    data = {"title": "Фильм без защиты", "status": "planned"}
    if token is not None:
        data["csrf_token"] = token
    response = owner.post("/movies/add", data=data)
    assert response.status_code == 400
    assert "Не удалось проверить форму" in response.text
    assert row(application, "SELECT id FROM movies WHERE title = ?", data["title"]) is None


def test_poster_preview_is_private(application, owner):
    url = f"/movies/{add_movie(application, owner, poster=picture())}/poster"
    assert f'src="{url}"' in owner.get("/").text
    response = owner.get(url)
    assert response.mimetype == "image/jpeg"
    assert "no-store" in response.headers["Cache-Control"]
    with Image.open(BytesIO(response.data)) as preview:
        assert preview.size == (480, 720)
    guest = application.app.test_client()
    assert guest.get(url).location == "/login"
    sign_in(guest, "bob")
    assert guest.get(url).status_code == 403


def test_can_keep_and_replace_poster(application, owner):
    url = f"/movies/{add_movie(application, owner, poster=picture())}"
    original = owner.get(url + "/poster").data
    fields = {"title": "Новое название", "status": "planned"}
    assert submit(owner, url + "/edit", **fields).location == url
    assert owner.get(url + "/poster").data == original
    assert submit(owner, url + "/edit", **fields, poster=picture("blue")).location == url
    with Image.open(BytesIO(owner.get(url + "/poster").data)) as image:
        red, _, blue = image.getpixel((0, 0))
        assert blue > red


def test_invalid_poster_preserves_movie(application, owner):
    movie_id = add_movie(application, owner)
    url = f"/movies/{movie_id}"
    response = submit(owner, url + "/edit", title="Правка", status="planned",
                      poster=(BytesIO(b"not an image"), "fake.png"))
    assert response.status_code == 400
    assert "Загрузите корректное изображение" in response.text
    assert tuple(row(application, "SELECT title, poster FROM movies WHERE id = ?", movie_id)) == ("Тестовый фильм", None)
    assert owner.get(url + "/poster").status_code == 404
