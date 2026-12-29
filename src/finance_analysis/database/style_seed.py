import json

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from ..style_ratios.catalog import EXTRA, PRESETS
from .core_index_etf import seed_core_index_etfs
from .models.style_ratios import StylePair


def seed_style(connection):
    # Partial SQLite migration fixtures may contain only contract tables.
    if connection.dialect.name != "sqlite" or sa.inspect(connection).has_table("universe"):
        seed_core_index_etfs(connection, EXTRA, "STYLE_RATIO")
    for position, (key, config) in enumerate(PRESETS.items()):
        value = (
            sa.cast(sa.literal(json.dumps(config, ensure_ascii=False)), sa.JSON)
            if connection.dialect.name == "postgresql"
            else config
        )
        connection.execute(
            insert(StylePair)
            .values(key=key, position=position, market=config["market"], config=value)
            .on_conflict_do_nothing(index_elements=["key"])
        )
