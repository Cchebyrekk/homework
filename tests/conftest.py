import importlib
import shutil
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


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
