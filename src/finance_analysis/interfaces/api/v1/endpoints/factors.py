from fastapi import APIRouter, Depends, HTTPException, Query

from finance_analysis.factors.library import library
from finance_analysis.interfaces.api.deps import get_db, require_current_user
from finance_analysis.interfaces.api.v1.schemas.factors import Library, Market

router = APIRouter()


@router.get("", response_model=Library)
def overview(
    market: Market = "CN",
    run: str | None = Query(None, pattern="^[0-9a-f]{32}$"),
    offset: int = Query(0, ge=0),
    db=Depends(get_db),
    user=Depends(require_current_user),
):
    try:
        return library(db, market, run, offset)
    except LookupError as exc:
        raise HTTPException(404, "未找到该市场的研究记录") from exc
