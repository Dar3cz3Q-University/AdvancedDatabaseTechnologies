from dbbench.config import Settings
from dbbench.engines import ADAPTERS, get_adapter
from dbbench.model import Engine


def test_every_engine_has_an_adapter():
    assert set(ADAPTERS) == set(Engine)


def test_adapter_matches_engine():
    for engine in Engine:
        assert get_adapter(engine, Settings()).engine == engine


def test_settings_read_env(monkeypatch):
    monkeypatch.setenv("POSTGRES_HOST", "postgres")
    monkeypatch.setenv("POSTGRES_PORT", "15432")
    s = Settings(_env_file=None)
    assert (s.postgres_host, s.postgres_port) == ("postgres", 15432)
