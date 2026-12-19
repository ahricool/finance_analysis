# -*- coding: utf-8 -*-
"""Tests for database session configuration."""

from unittest.mock import Mock, patch

import pytest

from finance_analysis.database import DatabaseManager


def test_database_sessions_do_not_expire_on_commit(caplog):
    caplog.set_level("INFO", logger="finance_analysis.database.session")
    DatabaseManager.reset_instance()
    config = Mock()
    config.get_db_url.return_value = "postgresql+psycopg2://user:pass@localhost:5432/test"
    config.db_pool_size = 1
    config.db_max_overflow = 0
    config.db_pool_recycle = 300

    try:
        with (
            patch("finance_analysis.database.session.get_database_config", return_value=config),
            patch("finance_analysis.database.session.create_engine", return_value=object()),
            patch("finance_analysis.database.session.event.listen"),
            patch("finance_analysis.database.session.bootstrap_database"),
        ):
            db = DatabaseManager()

        assert db._SessionLocal.kw["expire_on_commit"] is False
        assert "数据库初始化完成" in caplog.text
        assert config.get_db_url.return_value not in caplog.text
    finally:
        DatabaseManager.reset_instance()


def test_invalid_database_url_is_not_echoed_in_error(monkeypatch):
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    url = "unsupported://localhost/test"
    with pytest.raises(ValueError, match="仅支持 PostgreSQL") as error:
        DatabaseManager(url)
    assert url not in str(error.value)
