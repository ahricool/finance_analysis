"""Trader readiness requires an active local lease and functioning strategy modules."""
from finance_analysis.integrations.market_data.realtime_state import keys
from finance_analysis.market_stream.health import leased_heartbeat, run_healthcheck


def healthy(redis, hostname):
    status = leased_heartbeat(redis, hostname, keys.TRADER_HEARTBEAT_KEY, keys.TRADER_LEADER_LOCK_KEY)
    return (
        status.get("status") == "READY"
        and all(status.get(name) == "RUNNING" for name in ("intraday_options", "contract_simulation", "paper_alerts", "live_alerts"))
        and all(status.get(name) in {"RUNNING", "INACTIVE"} for name in ("paper_trade", "live_monitor"))
    )


if __name__ == "__main__":
    raise SystemExit(run_healthcheck(healthy))
