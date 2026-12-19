"""Daily forecast scheduling, transport, exchange dates, and atomic persistence."""

import json
import os
import runpy
from contextlib import contextmanager, nullcontext
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from kombu.exceptions import OperationalError
from pydantic import ValidationError
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from finance_analysis.daily_forecast import service, ssh
from finance_analysis.daily_forecast.models import DailyForecast, DailyForecastBar
from finance_analysis.database.models.daily_forecast import DailyForecastAccuracyState, DailyForecastSnapshot
from finance_analysis.database.models.stock import Instrument, StockDaily
from finance_analysis.database.repositories.daily_forecast import DailyForecastRepository
from finance_analysis.market_review.trading_calendar import get_trading_days_between, get_upcoming_trading_days
from finance_analysis.tasks.celery.jobs.market_data_sync import tasks


AS_OF = date(2026, 11, 25)


def _history():
    dates = get_trading_days_between("us", date(2026, 11, 1), AS_OF)[-15:]
    return [SimpleNamespace(date=day, open=100, high=105, low=99, close=103, volume=5, amount=None) for day in dates]


IDENTITY = {"protocol": 1, "model": "small", "weights_revision": "fixed",
            "device": "mps", "interval": "1d", "release": "test"}


@pytest.fixture
def channel(monkeypatch):
    # Exercise the actual Paramiko transport logic with an offline, fragmented CLI stream.
    client = Mock()
    monkeypatch.setattr(ssh.paramiko, "SSHClient", lambda: nullcontext(client))
    monkeypatch.setattr(ssh.paramiko, "Ed25519Key", Mock())
    monkeypatch.setattr(ssh, "get_llm_config", lambda: SimpleNamespace(
        cli_ssh_host="localhost", cli_ssh_port=22, cli_ssh_username="tester", cli_ssh_password="fixture",
    ))
    monkeypatch.setenv("KRONOS_SSH_HOST_KEY", "dGVzdA==")
    channel = Mock()
    client.get_transport.return_value.open_session.return_value = nullcontext(channel)
    channel.recv_stderr_ready.return_value = False
    channel.exit_status_ready.side_effect = lambda: channel.shutdown_write.called
    channel.recv_exit_status.return_value = 0
    pending = [json.dumps(IDENTITY).encode() + b"\n"]
    channel.recv_ready.side_effect = lambda: bool(pending)
    channel.recv.side_effect = lambda size: pending.pop(0)
    request = runpy.run_path(str(Path(__file__).parents[1] / "kronos_worker/cli.py"))["Request"]

    def reply(data):
        wire = request.model_validate_json(data)
        assert wire.interval == "1d"
        with pytest.raises(ValidationError):
            request.model_validate({**wire.model_dump(), "interval": "1m"})
        window, = wire.windows
        response = {**IDENTITY, "predictions": [{"symbol": window.symbol, "bars": [
            {"timestamp": stamp, "open": 102, "high": 106, "low": 99, "close": 104}
            for stamp in window.targets
        ]}]}
        channel.mutate(response)
        encoded = json.dumps(response).encode() + b"\n"
        pending.extend((encoded[:20], encoded[20:]))

    channel.sendall.side_effect = reply
    yield channel
    client.get_host_keys.return_value.add.assert_called_once()
    assert client.connect.call_count == 1
    assert channel.exec_command.call_count == 1


def test_daily_forecast_only_uses_closed_histories_and_skips_holidays(channel):
    rows = _history()
    repo = Mock()
    repo.histories.return_value = {"AAPL.US": rows, "SHORT.US": rows[1:], "STALE.US": rows[:-1] + rows[-2:-1]}
    result = service.run_daily_forecast("US", AS_OF, [1, 2, 3], "/test path/cli", "small", repo)
    channel.exec_command.assert_called_once_with("exec '/test path/cli'")
    channel.shutdown_write.assert_called_once()
    channel.recv_exit_status.assert_called_once()
    payload = json.loads(channel.sendall.call_args.args[0])
    assert len(payload["windows"][0]["bars"]) == 15
    assert result["eligible_symbols"] == result["predicted_symbols"] == 1
    market, anchor, forecasts = repo.replace_market.call_args.args
    assert (market, anchor) == ("US", AS_OF)
    prediction, = forecasts
    assert prediction.symbol == "AAPL.US"
    assert prediction.anchor_close == 103
    assert len(prediction.bars) == 10
    assert [bar.trade_date for bar in prediction.bars[:2]] == [date(2026, 11, 27), date(2026, 11, 30)]


@pytest.mark.parametrize("failure", ["exit", "revision", "target", "timeout", "none"])
def test_multibatch_publication_requires_a_clean_exit(channel, failure):
    repo = Mock()
    rows = _history()
    earlier = SimpleNamespace(**(vars(rows[0]) | {"date": rows[0].date - timedelta(days=1)}))
    repo.histories.return_value = {"MSFT.US": rows, "AAPL.US": [earlier, *rows]}

    def mutate(response):
        if channel.sendall.call_count == 2:
            if failure == "revision":
                response["weights_revision"] = "changed"
            if failure == "target":
                response["predictions"][0]["bars"][0]["timestamp"] += 1
            if failure == "timeout":
                raise TimeoutError

    channel.mutate.side_effect = mutate
    channel.recv_exit_status.return_value = 1 if failure == "exit" else 0
    if failure == "none":
        result = service.run_daily_forecast("US", AS_OF, [1, 2], "/cli", "small", repo)
        assert result["predicted_symbols"] == 2
        repo.replace_market.assert_called_once()
    else:
        with pytest.raises((ValueError, RuntimeError, TimeoutError)):
            service.run_daily_forecast("US", AS_OF, [1, 2], "/cli", "small", repo)
        repo.replace_market.assert_not_called()
    assert channel.sendall.call_count == 2


def test_no_eligible_symbols_never_starts_kronos(monkeypatch):
    session = Mock()
    monkeypatch.setattr(service, "inference_session", session)
    repo = Mock()
    repo.histories.return_value = {"TEST.US": _history()[:1]}
    result = service.run_daily_forecast("US", AS_OF, [1], "/cli", "small", repo)
    assert result["eligible_symbols"] == 0
    session.assert_not_called()


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_retire_only_minute_preferences(backend):
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    migration = scripts.get_revision("0120_retire_minute_forecast").module
    url = "sqlite://" if backend == "sqlite" else os.getenv("PREVIEW_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("Requires an isolated PREVIEW_TEST_POSTGRES_URL")
    with create_engine(url).begin() as conn, Operations.context(MigrationContext.configure(conn)):
        if backend == "postgres":
            schema = f"kronos_retire_{uuid4().hex}"
            conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
        scripts.get_revision("0100_minute_forecast_optin").module.upgrade()
        conn.exec_driver_sql("INSERT INTO minute_forecast_preference VALUES ('TEST.US')")
        for table in ("opportunity_alert_preference", "daily_forecast_snapshot", "daily_forecast_accuracy"):
            conn.exec_driver_sql(f"CREATE TABLE {table} (symbol TEXT)")
            conn.exec_driver_sql(f"INSERT INTO {table} VALUES ('TEST.US')")
        migration.upgrade()
        assert set(inspect(conn).get_table_names()) == {
            "daily_forecast_accuracy", "daily_forecast_snapshot", "opportunity_alert_preference",
        }
        for table in inspect(conn).get_table_names():
            assert conn.exec_driver_sql(f"SELECT symbol FROM {table}").scalar_one() == "TEST.US"
        migration.downgrade()
        assert conn.exec_driver_sql("SELECT * FROM minute_forecast_preference").all() == []
        if backend == "postgres":
            conn.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')


def test_calendar_returns_only_known_sessions_at_calendar_boundary(monkeypatch):
    from finance_analysis.market_review import trading_calendar

    sessions = trading_calendar.get_exchange_calendar("cn").sessions
    assert get_upcoming_trading_days("cn", sessions[-2].date(), 10) == [sessions[-1].date()]
    assert get_upcoming_trading_days("cn", sessions[-1].date(), 10) == []
    monkeypatch.setattr(trading_calendar, "_XCALS_AVAILABLE", False)
    assert get_upcoming_trading_days("cn", AS_OF, 10) == []


def test_sync_dispatches_after_writes_for_a_partial_sync(monkeypatch):
    events = []
    summary = {"trade_date": AS_OF.isoformat(), "sync_status": "partial"}
    monkeypatch.setattr(tasks, "forecast_cli", lambda: "/cli")
    monkeypatch.setattr(tasks, "MarketDataSyncService", lambda **_: SimpleNamespace(
        run=lambda: events.append("sync") or summary,
    ))
    monkeypatch.setattr(tasks.forecast_daily_market, "delay", lambda market, day: (
        events.append((market, day)) or SimpleNamespace(id="forecast-id")
    ))
    assert tasks._sync_and_dispatch("US", "full")["kronos_forecast_task_id"] == "forecast-id"
    assert events == ["sync", ("US", AS_OF.isoformat())]

    failure = Mock(side_effect=OperationalError("broker unavailable"))
    monkeypatch.setattr(tasks.forecast_daily_market, "delay", failure)
    assert tasks._sync_and_dispatch("US", "full")["kronos_forecast_dispatch_failed"]
    monkeypatch.setattr(tasks, "MarketDataSyncService", Mock(side_effect=tasks.MarketDataSyncError("failed")))
    with pytest.raises(tasks.MarketDataSyncError):
        tasks._sync_and_dispatch("US", "full")
    failure.assert_called_once()


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_latest_only_migration_and_market_replacement(backend):
    url = "sqlite://" if backend == "sqlite" else os.getenv("PREVIEW_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("Requires an isolated PREVIEW_TEST_POSTGRES_URL")
    engine = create_engine(url)
    with engine.connect() as conn, conn.begin():
        if backend == "postgres":
            schema = f"kronos_{uuid4().hex}"
            conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
        migration = runpy.run_path(
            str(Path(__file__).parents[1] / "alembic/versions/0094_daily_kronos_forecast.py"),
        )
        accuracy_migration = runpy.run_path(
            str(Path(__file__).parents[1] / "alembic/versions/0095_daily_forecast_accuracy.py"),
        )
        operations = Operations(MigrationContext.configure(conn))
        migration["upgrade"].__globals__["op"] = operations
        migration["upgrade"]()
        accuracy_migration["upgrade"].__globals__["op"] = operations
        accuracy_migration["upgrade"]()
        assert inspect(conn).has_table("daily_forecast_snapshot")
        assert inspect(conn).has_table("daily_forecast_accuracy")

        @contextmanager
        def session_scope():
            with Session(conn, join_transaction_mode="create_savepoint") as session, session.begin():
                yield session

        repo = DailyForecastRepository(SimpleNamespace(
            session_scope=session_scope, get_session=lambda: Session(conn, join_transaction_mode="create_savepoint"),
        ))
        forecast = DailyForecast(
            symbol="AAPL.US", anchor_date=AS_OF, anchor_close=103, model="small", weights_revision="fixed",
            generated_at=datetime(2026, 11, 26, tzinfo=timezone.utc), lookback=240,
            bars=[DailyForecastBar(trade_date=date(2026, 11, 27), open=100, high=105, low=99, close=102)],
        )
        assert repo.replace_market("US", AS_OF, [forecast])
        assert repo.replace_market("CN", AS_OF, [forecast.model_copy(update={"symbol": "600000.SH"})])
        updated = forecast.model_copy(update={"symbol": "MSFT.US", "anchor_date": date(2026, 11, 26)})
        with pytest.raises(IntegrityError):
            repo.replace_market("US", updated.anchor_date, [updated, updated])
        assert repo.latest("US", "AAPL.US").bars == forecast.bars
        assert repo.replace_market("US", updated.anchor_date, [updated])
        assert not repo.replace_market("US", AS_OF, [forecast])
        assert repo.latest("US", "AAPL.US") is None
        assert repo.latest("US", "MSFT.US").anchor_date == updated.anchor_date
        assert repo.latest("CN", "600000.SH").symbol == "600000.SH"

        if backend == "postgres":
            Instrument.__table__.create(conn)
            StockDaily.__table__.create(conn)
            conn.execute(Instrument.__table__.insert(), [{
                "id": 1, "market": "US", "code": "MSFT.US", "native_code": "MSFT", "name": "Microsoft",
                "instrument_type": "STOCK", "currency": "USD", "source": "TEST",
            }])
            conn.execute(StockDaily.__table__.insert(), [
                {"instrument_id": 1, "date": row.date, "open": row.open, "high": row.high, "low": row.low,
                 "close": row.close, "volume": row.volume, "data_source": "TEST"} for row in _history()
            ])
            rows = repo.histories("US", [1], AS_OF, 3)["MSFT.US"]
            assert [row.date for row in rows] == [row.date for row in _history()[-3:]]
        accuracy_migration["downgrade"]()
        assert not inspect(conn).has_table("daily_forecast_accuracy")
        migration["downgrade"]()
        assert not inspect(conn).has_table("daily_forecast_snapshot")
        if backend == "postgres":
            conn.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
    engine.dispose()


def test_accuracy_scores_only_next_session_and_accumulates_once_on_same_weights():
    engine = create_engine("sqlite://")
    symbol = "AAPL.US"
    paths = [date(2026, 11, day) for day in (19, 20, 23, 24, 25, 27, 30)]
    with engine.begin() as connection:
        for model in (Instrument, StockDaily, DailyForecastSnapshot, DailyForecastAccuracyState):
            model.__table__.create(connection)
        connection.execute(Instrument.__table__.insert(), {
            "id": 1, "market": "US", "code": symbol, "native_code": "AAPL", "name": "Apple",
            "instrument_type": "STOCK", "currency": "USD", "source": "TEST",
        })
        connection.execute(StockDaily.__table__.insert(), [
            {"id": index, "instrument_id": 1, "date": day, "open": close, "high": close,
             "low": close, "close": close, "volume": 5, "data_source": "TEST"}
            for index, (day, close) in enumerate(zip(paths, [50, 52, 54, 57, 58, 64, 66], strict=True), 1)
        ])

    @contextmanager
    def session_scope():
        with Session(engine) as session, session.begin():
            yield session

    def forecast(index, anchor_close, closes, revision="fixed"):
        return DailyForecast(
            symbol=symbol, anchor_date=paths[index], anchor_close=anchor_close, model="small",
            weights_revision=revision, generated_at=datetime.combine(
                paths[index], datetime.min.time(), tzinfo=timezone.utc,
            ).replace(hour=23),
            lookback=240,
            bars=[
                DailyForecastBar(trade_date=day, open=close, high=close, low=close, close=close)
                for day, close in zip(paths[index + 1:], closes)
            ],
        )

    repo = DailyForecastRepository(SimpleNamespace(session_scope=session_scope, get_session=lambda: Session(engine)))
    friday = forecast(1, 52, [56, 59])
    assert repo.replace_market("US", paths[0], [forecast(0, 100, [102, 999])])
    assert repo.latest("US", symbol).accuracy is None
    # The actual anchor close was restated from 100 to 50. Forecast 102 is now 51.
    assert repo.replace_market("US", paths[1], [friday])
    first = repo.latest("US", symbol).accuracy
    assert first.trading_date == paths[1]
    assert first.recent.rows[0].error == 1
    assert first.average[0].count == 1
    assert repo.replace_market("US", paths[1], [friday])
    assert repo.latest("US", symbol).accuracy == first

    assert repo.replace_market("US", paths[2], [forecast(2, 54, [61])])
    accuracy = repo.latest("US", symbol).accuracy
    assert accuracy.recent.rows[0].error == 2
    assert accuracy.average[0].count == 2
    assert accuracy.average[0].mae == 1.5
    assert accuracy.average[0].baseline_mae == 2

    assert repo.replace_market("US", paths[3], [forecast(3, 57, [58], revision="new")])
    assert repo.latest("US", symbol).accuracy is None
    next_run = forecast(4, 58, [60], revision="new").model_copy(update={
        "generated_at": datetime(2026, 11, 27, 15, tzinfo=timezone.utc),
    })
    assert repo.replace_market("US", paths[4], [next_run])
    reset = repo.latest("US", symbol).accuracy
    assert reset.average[0].count == 1
    assert reset.average[0].mae == 0
    assert repo.replace_market("US", paths[5], [forecast(5, 64, [65], revision="new")])
    assert repo.latest("US", symbol).accuracy == reset
    engine.dispose()


def test_probe_checks_model_and_waits_for_clean_exit(channel, monkeypatch):
    monkeypatch.setenv("KRONOS_CLI_PATH", "/cli")
    monkeypatch.setenv("KRONOS_MODEL", "small")
    assert ssh.probe().model_dump() == IDENTITY
    channel.recv_exit_status.assert_called_once()


def test_wrong_model_is_rejected_before_sending_data(channel):
    with pytest.raises(ValueError, match="model mismatch"):
        with ssh.inference_session("/cli", "base"):
            pytest.fail("unexpected session")
    channel.sendall.assert_not_called()


def test_stalled_or_oversized_output_is_rejected(monkeypatch):
    channel = Mock()
    channel.recv_stderr_ready.return_value = False
    channel.recv_ready.return_value = False
    channel.exit_status_ready.return_value = False
    monkeypatch.setattr(ssh, "monotonic", Mock(side_effect=[0, 121, 0, 1]))
    with pytest.raises(TimeoutError):
        ssh._receive(channel)
    channel.recv_ready.return_value = True
    channel.recv.return_value = b"x" * (ssh.MAX_FRAME + 1)
    with pytest.raises(ValueError, match="oversized"):
        ssh._receive(channel)


def test_cli_handles_two_batches_and_exits_on_eof(monkeypatch):
    from io import BytesIO, StringIO

    cli = runpy.run_path(str(Path(__file__).parents[1] / "kronos_worker/cli.py"))
    alarm = Mock()
    monkeypatch.setattr(cli["signal"], "alarm", alarm)
    day = 86_400_000
    bars = [dict(timestamp=i * day, open=1, high=2, low=1, close=2, volume=100) for i in range(1, 16)]
    window = dict(symbol="TEST.US", timezone="UTC", bars=bars, targets=[16 * day])
    data = json.dumps({"protocol": 1, "interval": "1d", "windows": [window]}).encode()
    runner = Mock(identity=IDENTITY)
    runner.predict.return_value = {**IDENTITY, "predictions": []}
    output = StringIO()
    cli["run_session"](runner, BytesIO((data + b"\n") * 2), output)
    assert [json.loads(line) for line in output.getvalue().splitlines()] == [IDENTITY, *[runner.predict.return_value] * 2]
    assert runner.predict.call_count == 2
    alarm.assert_called_with(0)
    with pytest.raises(ValueError, match="framing"):
        cli["run_session"](runner, BytesIO(data), output)
