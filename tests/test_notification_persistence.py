"""Real message persistence, external delivery separation, and API user scope."""

from contextlib import contextmanager
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from finance_analysis.database.models import Notification, User
from finance_analysis.database.repositories.notification import NotificationRepository
from finance_analysis.interfaces.api.deps import get_effective_uid
from finance_analysis.interfaces.api.v1.endpoints import notifications
from finance_analysis.notification.config import NotificationConfig
from finance_analysis.notification.noise_control import reset_notification_noise_state
from finance_analysis.notification.service import NotificationService


class MessageDB:
    def __init__(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        User.__table__.create(self.engine)
        Notification.__table__.create(self.engine)
        with self.get_session() as session, session.begin():
            session.add_all([User(id=i, username=str(i), email=f"{i}@example.test", role="user") for i in (1, 2)])

    @contextmanager
    def get_session(self):
        with Session(self.engine, expire_on_commit=False) as session:
            yield session

    def _run_write_transaction(self, name, callback):
        with self.get_session() as session, session.begin():
            return callback(session)


@pytest.fixture
def repo():
    db = MessageDB()
    yield NotificationRepository(db)
    db.engine.dispose()


@pytest.fixture
def service(repo, monkeypatch):
    reset_notification_noise_state()
    config = NotificationConfig(telegram_bot_token="test", telegram_chat_id="1")
    monkeypatch.setattr("finance_analysis.notification.service.get_notification_config", lambda: config)
    monkeypatch.setattr("finance_analysis.database.repositories.notification.NotificationRepository", lambda: repo)
    svc = NotificationService()
    svc._markdown_to_image_channels = set()
    svc.send_to_telegram = Mock(return_value=True)
    yield svc
    reset_notification_noise_state()


@pytest.mark.parametrize("mode", ["success", "no_channel", "failure", "suppressed", "push_disabled"])
def test_one_business_message_one_row_before_delivery(repo, service, mode):
    if mode == "no_channel":
        service._available_channels = []
    elif mode == "failure":
        service.send_to_telegram.side_effect = RuntimeError("offline")
    elif mode == "suppressed":
        service._config.notification_min_severity = "critical"

    def delivered(content, **kwargs):
        assert content == "Short push"
        assert repo.list_messages(uid=1)["total"] == 1
        return True

    if mode == "success":
        service.send_to_telegram.side_effect = delivered
    result = service.send(
        "# Report\n\nFull content", message_type="research", push_content="Short push", uid=1, route_type="report", push=mode != "push_disabled"
    )
    assert result.notification_id is not None
    assert result.push_attempted is (mode in {"success", "failure"})
    assert result.push_sent is (mode == "success")
    rows = repo.list_messages(uid=1)["items"]
    assert len(rows) == 1 and rows[0]["title"] == "Report"
    assert repo.get_message(rows[0]["id"], uid=1).content == "# Report\n\nFull content"
    assert set(Notification.__table__.columns.keys()) == {
        "id",
        "uid",
        "title",
        "content",
        "message_type",
        "route_type",
        "severity",
        "created_at",
    }
    if mode in {"no_channel", "suppressed", "push_disabled"}:
        service.send_to_telegram.assert_not_called()


def test_persistence_failure_does_not_stop_delivery(repo, service, monkeypatch):
    monkeypatch.setattr(repo, "create", Mock(side_effect=RuntimeError("database unavailable")))
    result = service.send("still deliver", message_type="research", uid=1)
    assert result.notification_id is None
    assert result.push_attempted and result.push_sent
    service.send_to_telegram.assert_called_once()


def test_dedup_suppresses_push_only(repo, service):
    service._config.notification_dedup_ttl_seconds = 60
    assert service.send("same", message_type="research", uid=1).push_sent
    result = service.send("different persisted body", message_type="research", push_content="same", uid=1)
    assert result.notification_id is not None and not result.push_attempted and not result.push_sent
    assert repo.list_messages(uid=1)["total"] == 2
    service.send_to_telegram.assert_called_once()


def test_api_scope_filter_pagination_and_detail(repo):
    own = repo.create(message_type="research", uid=1, title="own", content="needle " + "x" * 1000, route_type="report", severity="info")
    other = repo.create(message_type="research", uid=2, title="other", content="private", route_type="report", severity="info")
    public = repo.create(message_type="market", uid=None, title="global", content="needle", route_type="alert", severity="warning")
    app = FastAPI()
    app.include_router(notifications.router, prefix="/api/v1/notifications")
    app.dependency_overrides[get_effective_uid] = lambda: 1
    app.dependency_overrides[notifications.get_notification_repository] = lambda: repo
    with TestClient(app) as client:
        result = client.get("/api/v1/notifications?uid=2").json()
        assert [x["id"] for x in result["items"]] == [public, own]
        assert result["total"] == 2
        assert [row["has_more"] for row in result["items"]] == [False, True]
        assert client.get("/api/v1/notifications?message_type=research").json()["total"] == 1
        assert client.get("/api/v1/notifications?message_type=market&message_type=research").json()["total"] == 2
        assert client.get("/api/v1/notifications?message_type=unknown").status_code == 422
        assert len(result["items"][1]["content_preview"]) == 240
        assert client.get(f"/api/v1/notifications/{other}").status_code == 404
        assert client.get(f"/api/v1/notifications/{public}").status_code == 200
        detail = client.get(f"/api/v1/notifications/{own}").json()
        assert len(detail["content"]) > 1000 and "uid" not in detail
        assert detail["created_at"].endswith("Z")
        result = client.get(
            "/api/v1/notifications", params={"keyword": "needle", "route_type": "report", "severity": "info"}
        ).json()
        assert result["total"] == 1 and result["items"][0]["id"] == own
        assert client.get("/api/v1/notifications?page_size=101").status_code == 422
        assert client.get("/api/v1/notifications?start_time=2030-01-01&end_time=2020-01-01").status_code == 422
        assert client.get("/api/v1/notifications?start_time=2030-01-01").json()["total"] == 0
        assert client.get("/api/v1/notifications?keyword=%25").json()["total"] == 0
        result = client.get("/api/v1/notifications?page_size=1&page=2").json()
        assert result["items"][0]["id"] == own and result["total"] == 2
    assert {x["id"] for x in repo.list_messages(uid=2)["items"]} == {other, public}
    with pytest.raises(ValueError):
        repo.list_messages(uid=None)


@pytest.mark.parametrize("content", ["中文🙂" * 3000, "x" * 14000, ('line\n' * 3000)])
def test_chunks_preserve_report(service, repo, content):
    result = service.send(content, message_type="research", uid=1)
    telegram = [call.args[0] for call in service.send_to_telegram.call_args_list]
    assert len(telegram) > 1
    assert all(len(part.encode("utf-8")) <= 4096 for part in telegram)
    assert "".join(part.split("\n", 1)[1] for part in telegram) == content
    assert result.channel_results == {"telegram": True}
    assert repo.get_message(result.notification_id, uid=1).content == content


def test_chunk_failure_stops_delivery(service):
    service.send_to_telegram.side_effect = [True, False]
    result = service.send("汉" * 5000, message_type="research", uid=1)
    assert result.channel_results == {"telegram": False}
    assert service.send_to_telegram.call_count == 2


def test_push_existing_uses_push_body_without_extra_row(repo, service):
    title = "美股盘中确认 · 09:45"
    notification_id = repo.create(message_type="research", uid=None, title=title, content="完整消息", route_type="alert", severity="warning")
    result = service.push_existing(
        "完整消息", notification_id=notification_id, title=title, route_type="alert", push_content="推送摘要"
    )
    assert result.push_sent
    service.send_to_telegram.assert_called_once_with("推送摘要", topic=24)
    assert repo.list_messages(uid=1)["total"] == 1


@pytest.mark.parametrize("topic", [10, 15, 18, 21, 24])
def test_telegram_topic_survives_chunking_markdown_fallback_and_photo(service, monkeypatch, topic):
    from finance_analysis.notification.senders.telegram import TelegramSender
    from finance_analysis.notification.routing import TelegramTopic

    service.send_to_telegram = TelegramSender.send_to_telegram.__get__(service)
    sent = []
    def post(url, **kwargs):
        payload = kwargs.get("json", kwargs.get("data"))
        assert payload["message_thread_id"] == topic and payload["chat_id"] == "1"
        sent.append(url.rsplit("/", 1)[-1])
        if "parse_mode" in payload:
            return Mock(status_code=400, text="can't parse entities")
        return Mock(status_code=200, json=lambda: {"ok": True})

    monkeypatch.setattr("requests.post", post)
    selected = TelegramTopic(topic)
    assert service.send("汉" * 2000, message_type="research", topic=selected).push_sent
    assert sent == ["sendMessage"] * 4
    service._markdown_to_image_channels = {"telegram"}
    monkeypatch.setattr("finance_analysis.reporting.md2img.markdown_to_image", lambda *a, **kw: b"image")
    assert service.push_existing("image", notification_id=1, topic=selected).push_sent
    assert sent[-1] == "sendPhoto"


def test_historical_stock_labels_are_read_only_and_preserve_links(repo, monkeypatch):
    from finance_analysis.database.repositories.stock import InstrumentRepository

    monkeypatch.setattr(InstrumentRepository, "names_in_session", lambda session, codes: {"AAPL.US": "苹果"})
    title = "AAPL.US 短线机会"
    body = title + "\n- AAPL.US（结构确认）\n- MSFT.US 多 · 入场 100\n[来源](https://example.test/AAPL.US)"
    ident = repo.create(message_type="research", uid=1, title=title, content=body, route_type="alert", severity="info")
    detail = repo.get_message(ident, uid=1)
    assert detail.title == "AAPL.US - 苹果 短线机会"
    assert "- AAPL.US - 苹果（结构确认）" in detail.content
    assert "MSFT.US - 名称暂缺 多" in detail.content
    assert detail.content.endswith("[来源](https://example.test/AAPL.US)")
    assert repo.list_messages(uid=1)["items"][0]["content_preview"] == detail.content
    with repo.db.get_session() as session:
        assert session.get(Notification, ident).content == body


def test_delivery_labels_title_full_text_and_short_push(service, repo, monkeypatch):
    calls = []

    def lookup(codes):
        calls.append(set(codes))
        return {"BRK.B.US": "伯克希尔 B"}

    monkeypatch.setattr("finance_analysis.database.repositories.stock.InstrumentRepository",
                        lambda: Mock(names_by_codes=lookup))
    result = service.send("持仓 BRK.B.US", message_type="research", title="BRK.B.US 变动", push_content="摘要 BRK.B.US")
    row = repo.get_message(result.notification_id, uid=1)
    assert calls == [{"BRK.B.US"}]
    assert row.title == "BRK.B.US - 伯克希尔 B 变动"
    assert row.content == "持仓 BRK.B.US - 伯克希尔 B"
    assert service.send_to_telegram.call_args.args[0] == "摘要 BRK.B.US - 伯克希尔 B"


def test_message_stock_labels_distinguish_names_reasons_and_evidence():
    from finance_analysis.notification.stock_labels import label_message, normalize_calendar_message

    names = {"AAPL.US": "苹果", "BRK.B.US": "伯克希尔 B"}
    text = "苹果（AAPL.US），观察（BRK.B.US），AAPL.US（数据缺失），`evidence.AAPL.US`"
    rendered = label_message(text, names)
    assert rendered == "苹果（AAPL.US），观察（BRK.B.US - 伯克希尔 B），AAPL.US - 苹果（数据缺失），`evidence.AAPL.US`"
    assert label_message(rendered, names) == rendered
    calendar = "【财经日历】时间调整 1 个事件\n- BRK.B 财报：2026-11-10"
    assert "BRK.B.US - 伯克希尔 B 财报" in label_message(normalize_calendar_message(calendar), names)


def test_streams_deliver_same_scoped_snapshot(repo, monkeypatch):
    import asyncio
    import json
    from starlette.websockets import WebSocketDisconnect

    repo.create(message_type="calendar", uid=1, title="mine", content="event", route_type="alert", severity="info")
    repo.create(message_type="calendar", uid=2, title="private", content="event", route_type="alert", severity="info")
    repo.create(message_type="trade", uid=None, title="fill", content="fill", route_type="alert", severity="info")
    monkeypatch.setattr(notifications, "NotificationRepository", lambda: repo)
    monkeypatch.setattr(notifications, "parse_session_uid", lambda token: 1 if token == "valid" else None)
    monkeypatch.setattr(notifications, "UserRepository", lambda: Mock(get_by_uid=lambda uid: True))
    app = FastAPI()
    app.include_router(notifications.router, prefix="/notifications")
    app.dependency_overrides[get_effective_uid] = lambda: 1

    async def expire(seconds):
        assert seconds == 15
        monkeypatch.setattr(notifications, "parse_session_uid", lambda token: None)

    # Stop after one interval without replacing the event loop's own sleep.
    monkeypatch.setattr(notifications, "asyncio", Mock(to_thread=asyncio.to_thread, sleep=expire))
    with TestClient(app) as client:
        with client.websocket_connect("/notifications/ws") as ws, pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 4401
        client.cookies.set(notifications.COOKIE_NAME, "valid")
        with client.websocket_connect("/notifications/ws?message_type=calendar") as ws:
            frame = ws.receive_json()
            assert [row["title"] for row in frame["items"]] == ["mine"]
        monkeypatch.setattr(notifications, "parse_session_uid", lambda token: 1 if token == "valid" else None)
        sse = client.get("/notifications/events?message_type=calendar")
        assert json.loads(sse.text.removeprefix("data: ")) == frame
