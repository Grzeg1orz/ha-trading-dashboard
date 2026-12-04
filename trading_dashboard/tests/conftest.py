import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["DEV_ALLOW_HTTP"] = "1"

from app.config import Config  # noqa: E402
from app.db import Database  # noqa: E402


@pytest.fixture
def cfg(tmp_path):
    c = Config(data_dir=str(tmp_path), config_dir=str(tmp_path))
    c.bybit_api_key = "key"
    c.bybit_api_secret = "secret"
    c.revolut_api_key = "rkey"
    c.allowed_remotes = ("127.0.0.1",)
    return c


@pytest.fixture
def db(cfg):
    d = Database(cfg.db_path)
    yield d
    d.close()
