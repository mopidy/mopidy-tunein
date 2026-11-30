import pytest

from mopidy_tunein import Extension


def test_get_default_config() -> None:
    ext = Extension()

    config = ext.get_default_config()

    assert "[tunein]" in config
    assert "enabled = true" in config


def test_get_config_schema() -> None:
    ext = Extension()

    schema = ext.get_config_schema()

    assert "timeout" in schema
    assert "filter" in schema


def test_timeout_must_be_at_least_one_second() -> None:
    schema = Extension().get_config_schema()

    assert schema["timeout"].deserialize("1000") == 1000
    with pytest.raises(ValueError, match="must be larger than 1000"):
        schema["timeout"].deserialize("999")
