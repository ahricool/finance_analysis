# -*- coding: utf-8 -*-
"""Database startup bootstrap routines."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from finance_analysis.database.session import DatabaseManager


def bootstrap_database(manager: "DatabaseManager") -> None:
    """Run migrations and initialize required default data."""
    from finance_analysis.database.migrations import run_alembic_upgrade_head
    from finance_analysis.database.repositories.user import UserRepository

    run_alembic_upgrade_head()

    # Mark the manager usable before repository-driven bootstrap work.
    # ``ensure_default_admin`` uses ``get_session()`` on this same manager;
    # delaying this flag leaves a half-initialized singleton that later
    # surfaces as a 500 during first login.
    manager._initialized = True
    try:
        UserRepository(manager).ensure_default_admin()
        from finance_analysis.database.seed import seed_quant_reference_data

        seed_quant_reference_data(manager)
        from finance_analysis.database.style_seed import seed_style

        with manager.session_scope() as session:
            seed_style(session.connection())
    except Exception:
        manager._initialized = False
        raise
