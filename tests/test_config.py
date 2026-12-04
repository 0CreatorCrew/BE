from app.core.config import Settings


def _settings(**overrides) -> Settings:
    base = {
        "POSTGRES_HOST": "db.example.com",
        "POSTGRES_USER": "app",
        "POSTGRES_PASSWORD": "p@ss:w/rd",
        "POSTGRES_DB": "creatorcrew",
    }
    return Settings(_env_file=None, **(base | overrides))


def test_database_url_escapes_password_and_sets_sslmode() -> None:
    url = _settings(POSTGRES_SSLMODE="require").database_url

    assert url is not None
    assert url.drivername == "postgresql+psycopg"
    assert url.password == "p@ss:w/rd"
    assert url.query["sslmode"] == "require"
    assert "p%40ss%3Aw%2Frd" in url.render_as_string(hide_password=False)


def test_database_url_is_none_when_any_setting_missing() -> None:
    assert _settings(POSTGRES_PASSWORD=None).database_url is None


def test_qdrant_configured_requires_url_and_api_key() -> None:
    assert _settings(QDRANT_URL="https://q.example.com", QDRANT_API_KEY="k").qdrant_configured
    assert not _settings(QDRANT_URL="https://q.example.com").qdrant_configured
    assert not _settings(QDRANT_API_KEY="k").qdrant_configured
