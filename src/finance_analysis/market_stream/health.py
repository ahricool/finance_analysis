"""Local process readiness based on the elected instance and its expiring heartbeat."""
import socket

from finance_analysis.integrations.market_data.realtime_state import keys


def leased_heartbeat(redis, hostname, heartbeat_key, lease_key):
    status = redis.hgetall(heartbeat_key)
    if (
        status.get("instance_id", "").split(":", 1)[0] == hostname
        and status.get("lease_token")
        and redis.get(lease_key) == status["lease_token"]
        and redis.ttl(heartbeat_key) > 0
    ):
        return status
    return {}


def healthy(redis, hostname):
    status = leased_heartbeat(redis, hostname, keys.STREAMER_HEARTBEAT_KEY, keys.LEADER_LOCK_KEY)
    # A provider disconnection alone does not mean this service lost its lease.
    return status.get("trading_owner") == "trader"


def run_healthcheck(probe):
    from redis import Redis
    from finance_analysis.config import load_env
    from finance_analysis.market_stream.config import MarketStreamConfig

    load_env()
    try:
        with Redis.from_url(MarketStreamConfig.from_env().redis_url, decode_responses=True,
                            socket_connect_timeout=2, socket_timeout=2) as redis:
            return 0 if probe(redis, socket.gethostname()) else 1
    except Exception:
        return 1


if __name__ == "__main__":
    raise SystemExit(run_healthcheck(healthy))
