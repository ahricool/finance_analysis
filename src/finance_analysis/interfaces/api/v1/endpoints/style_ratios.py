"""Authenticated ETF research. GET routes never schedule or persist work."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from finance_analysis.database.models.user import User
from finance_analysis.database.repositories import style_ratios as repo
from finance_analysis.interfaces.api.deps import (
    get_db,
    private_no_store,
    require_admin,
    require_current_user,
)
from finance_analysis.interfaces.api.v1.schemas import style_ratios as schema
from finance_analysis.style_ratios import rotation, service

router = APIRouter(dependencies=[Depends(private_no_store)])
SessionDep = Annotated[Session, Depends(get_db)]
Current = Annotated[User, Depends(require_current_user)]


def lookup(s, uid, key, rule=None, edit=False):
    rows = repo.visible(s, uid, key=key)
    if not rows or (edit and rows[0][0].uid != uid):
        raise HTTPException(404, "组合不存在")
    if rule and rule not in rows[0][0].config["rules"]:
        raise HTTPException(422, "该组合未配置此规则")
    return rows[0]


@router.get("/rotation", response_model=schema.Rotation)
def market_rotation(s: SessionDep, user: Current, query: Annotated[schema.RotationQuery, Query()]):
    return rotation.analyze(s, **query.model_dump())


@router.get("/overview", response_model=schema.Overview)
def overview(s: SessionDep, user: Current, market: schema.Market = "CN", as_of: schema.Day | None = None):
    return service.overview(s, user.id, market, as_of)


@router.get("/pairs/{key}", response_model=schema.Detail)
def detail(key: str, s: SessionDep, user: Current, rule: schema.Rule | None = None, as_of: schema.Day | None = None):
    return service.detail(s, *lookup(s, user.id, key, rule), rule, as_of)


@router.get("/pairs/{key}/series", response_model=schema.Series)
def series(result: Annotated[dict, Depends(detail)], start: schema.Day | None = None):
    if start:
        for k in ("events", "points"):
            result[k] = [row for row in result[k] if row["day"] >= str(start)]
    return result


@router.get("/pairs/{key}/events", response_model=schema.Events)
def events(result: Annotated[dict, Depends(detail)]):
    return result


@router.get("/pairs/{key}/performance", response_model=schema.Performance)
def performance(
    key: str, s: SessionDep, user: Current, as_of: schema.Day | None = None, start: schema.Day | None = None
):
    return service.detail(s, *lookup(s, user.id, key), None, as_of, start, True)


def submit(uid, market, key, **kwargs):
    from finance_analysis.tasks.celery.jobs.style_ratios.tasks import run_cn, run_us
    from finance_analysis.tasks.celery.schedule import require_scheduled_task_definition

    d = require_scheduled_task_definition("style_ratios_" + market.lower())
    if kwargs.get("private"):
        kwargs["owner_uid"] = uid
    try:
        task = run_cn if market == "CN" else run_us
        job = task.apply_async(
            kwargs=dict(key=key, _trigger_source="manual", _triggered_by_uid=uid, **kwargs),
            queue=d.queue,
            expires=d.expires,
        )
    except Exception as e:
        raise HTTPException(503, "任务提交失败，请重试") from e
    return dict(key=key, task_id=job.id)


@router.post("/run", response_model=schema.Accepted, status_code=202)
def run(body: schema.Run, s: SessionDep, user: Annotated[User, Depends(require_admin)]):
    if body.key and lookup(s, user.id, body.key)[0].market != body.market:
        raise HTTPException(422, "市场不匹配")
    if body.end and body.end > service.target(body.market):
        raise HTTPException(422, "超出已收盘日期")
    return submit(user.id, **body.model_dump(mode="json"))


def store(s, user, body, pair=None):
    try:
        key = service.save(s, user.id, body, pair)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    uid = user.id
    s.commit()
    return submit(uid, body.market, key, private=True)


@router.post("/pairs", response_model=schema.Accepted, status_code=202)
def create(body: schema.Edit, s: SessionDep, user: Current):
    return store(s, user, body)


@router.patch("/pairs/{key}", response_model=schema.Accepted, status_code=202)
def update(key: str, body: schema.Edit, s: SessionDep, user: Current):
    return store(s, user, body, lookup(s, user.id, key, edit=True)[0])


@router.delete("/pairs/{key}", status_code=204)
def remove(key: str, s: SessionDep, user: Current):
    s.delete(lookup(s, user.id, key, edit=True)[0])
    s.commit()
    return Response(status_code=204)


@router.put("/pairs/{key}/preferences", status_code=204)
def preferences(key: str, body: schema.Preferences, s: SessionDep, user: Current):
    pair, _ = lookup(s, user.id, key, body.rule)
    service.preference(s, user.id, pair, body)
    return Response(status_code=204)
