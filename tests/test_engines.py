from dbbench.config import Settings
from dbbench.engines import ADAPTERS, get_adapter
from dbbench.engines.mariadb import MariaDbAdapter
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


def test_mariadb_plan_with_geometry_bytes_is_kept(monkeypatch):
    """ANALYZE FORMAT=JSON prints geometry constants as raw bytes, also `\\` and `"`: not valid
    JSON, so the plan is kept as text (which must be writable as UTF-8)."""

    class Connection:
        def rollback(self): ...

    adapter = MariaDbAdapter(Settings())
    adapter.conn = Connection()
    plans = iter(['{"key": "ix_a"}', '{"key": "ix_a", "condition": "\x01\\\xe6"\udce6"}'])
    monkeypatch.setattr(adapter, "_query", lambda query, params: [(next(plans),)])
    assert adapter._plan("SELECT 1", ()) == {"key": "ix_a"}
    text = adapter._plan("SELECT 1", ())
    assert '"key": "ix_a"' in text and text.encode()


def test_postgres_plans_every_call_for_its_own_parameters(monkeypatch):
    """Without prepared statements PostgreSQL cannot switch to a generic plan during a session."""
    options = {}
    monkeypatch.setattr("psycopg.connect", lambda **kwargs: options.update(kwargs))
    get_adapter(Engine.POSTGRES, Settings()).connect()
    assert options["prepare_threshold"] is None
