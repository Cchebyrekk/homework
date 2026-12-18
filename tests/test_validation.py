import pytest


def test_movie_title_is_required(application):
    errors = application.validate_movie("", "", "", "planned", "")
    assert errors == ["Введите название фильма."]


def test_unknown_movie_status_is_rejected(application):
    errors = application.validate_movie("Фильм", "", "", "unknown", "")
    assert errors == ["Выберите статус фильма."]


def test_watched_movie_requires_review_and_rating(application):
    errors = application.validate_movie("Фильм", "", "", "watched", "")
    assert errors == [
        "Введите отзыв о просмотренном фильме.",
        "Поставьте оценку просмотренному фильму.",
    ]


@pytest.mark.parametrize("rating", ["1", "10"])
def test_watched_movie_accepts_rating_at_range_edges(application, rating):
    errors = application.validate_movie("Фильм", "Отзыв", rating, "watched", "")
    assert errors == []


@pytest.mark.parametrize(
    ("rating", "expected_error"),
    [
        ("0", "Оценка должна быть от 1 до 10."),
        ("11", "Оценка должна быть от 1 до 10."),
        ("abc", "Оценка должна быть целым числом."),
    ],
)
def test_invalid_rating_is_rejected(application, rating, expected_error):
    errors = application.validate_movie("Фильм", "Отзыв", rating, "watched", "")
    assert errors == [expected_error]


@pytest.mark.parametrize(
    ("length", "expected_errors"),
    [(120, []), (121, ["Имя режиссёра слишком длинное."])],
)
def test_director_name_length_limit(application, length, expected_errors):
    errors = application.validate_movie("Фильм", "", "", "planned", "А" * length)
    assert errors == expected_errors
