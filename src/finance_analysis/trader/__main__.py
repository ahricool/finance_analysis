"""CLI entry point for finance-analysis-trader."""
import asyncio
import signal


async def _run():
    from finance_analysis.core.shutdown import ServiceExecutor
    from finance_analysis.trader.service import TraderService

    service = TraderService()
    loop = asyncio.get_running_loop()
    service.shutdown.executor = ServiceExecutor()
    loop.set_default_executor(service.shutdown.executor)
    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signum, service.request_stop)
        except NotImplementedError:
            pass
    return 0 if await service.run() else 1


def main():
    from finance_analysis.config import load_env
    from finance_analysis.core.logging import setup_backend_logging
    from finance_analysis.core.paths import ensure_data_directories
    from finance_analysis.core.shutdown import configure_daemon_database

    load_env()
    configure_daemon_database()
    ensure_data_directories()
    setup_backend_logging(service="trader", log_prefix="trader")
    try:
        return asyncio.run(_run())
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
