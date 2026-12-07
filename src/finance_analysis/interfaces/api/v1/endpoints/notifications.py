"""Authenticated, read-only message center."""

import asyncio
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse

from finance_analysis.core.time import coerce_aware_utc
from finance_analysis.database.repositories.notification import NotificationRepository
from finance_analysis.database.repositories.user import UserRepository
from finance_analysis.interfaces.api.deps import get_effective_uid
from finance_analysis.interfaces.api.v1.schemas.notifications import NotificationDetail, NotificationListResponse

from finance_analysis.notification.categories import MessageType
from finance_analysis.users.auth import COOKIE_NAME, parse_session_uid

router = APIRouter()


def get_notification_repository():
    return NotificationRepository()


def timeline_query(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    keyword: Optional[str] = Query(None, max_length=300),
    route_type: Optional[str] = Query(None, max_length=32),
    message_type: list[MessageType] | None = Query(None),
    severity: Optional[str] = Query(None, max_length=16),
    start_time: Optional[datetime] = None,
    end_time: Optional[datetime] = None,
):
    if start_time and end_time and coerce_aware_utc(start_time) > coerce_aware_utc(end_time):
        raise HTTPException(422, "start_time must not exceed end_time")
    return dict(
        message_types=message_type,
        page=page,
        page_size=page_size,
        keyword=keyword,
        route_type=route_type,
        severity=severity,
        start_time=start_time,
        end_time=end_time,
    )


@router.get("", response_model=NotificationListResponse)
def list_notifications(query=Depends(timeline_query), uid=Depends(get_effective_uid),
                       repo=Depends(get_notification_repository)):
    return repo.list_messages(uid=uid, **query)


async def snapshots(repo, uid, query, cookie):
    while parse_session_uid(cookie) == uid:
        page = await asyncio.to_thread(repo.list_messages, uid=uid, **query)
        yield NotificationListResponse.model_validate(page).model_dump_json()
        await asyncio.sleep(15)


@router.get("/events")
async def notification_events(request: Request, query=Depends(timeline_query), uid=Depends(get_effective_uid),
                              repo=Depends(get_notification_repository)):
    async def events():
        async for snapshot in snapshots(repo, uid, query, request.cookies.get(COOKIE_NAME, "")):
            if await request.is_disconnected():
                break
            yield f"data: {snapshot}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "private, no-store", "X-Accel-Buffering": "no"})


@router.websocket("/ws")
async def notification_socket(socket: WebSocket, query=Depends(timeline_query)):
    cookie = socket.cookies.get(COOKIE_NAME, "")
    uid = parse_session_uid(cookie)
    await socket.accept()
    if not uid or not await asyncio.to_thread(lambda: UserRepository().get_by_uid(uid)):
        await socket.close(code=4401)
        return
    repo = await asyncio.to_thread(get_notification_repository)
    try:
        async for snapshot in snapshots(repo, uid, query, cookie):
            await socket.send_text(snapshot)
        await socket.close(code=4401)
    except WebSocketDisconnect:
        pass


@router.get("/{notification_id}", response_model=NotificationDetail)
def get_notification(
    notification_id: int,
    uid: int = Depends(get_effective_uid),
    repo=Depends(get_notification_repository),
):
    row = repo.get_message(notification_id, uid=uid)
    if row is None:
        raise HTTPException(404, "Notification not found")
    return row
