"""Ship the frozen studies alongside the package, even on metadata-only fresh DBs."""

import json
from importlib.resources import files

from finance_analysis.database.repositories import factor_research as repo
from .registry import REGISTRY


def library(db, market, identifier=None, offset=0, limit=20):
    if market not in ("CN", "US", "PERP"):
        raise LookupError(market)
    seed = json.loads(files(__package__).joinpath(f"round_{market}.json").read_text(encoding="utf-8"))
    history = repo.history(db, market, offset, limit + 1, seed)
    more = len(history) > limit
    history = history[:limit]
    if not history:
        raise LookupError("page out of range")
    identifier = identifier or history[0]["id"]
    record = seed if identifier == seed["id"] else repo.detail(db, market, identifier)
    if record is None:
        raise LookupError(identifier)
    return dict(catalog=[f.metadata() for f in REGISTRY.values() if market in f.markets], history=history, more=more, record=record)
