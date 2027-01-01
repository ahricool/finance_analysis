"""Small bounded batches keep maintenance independent of interactive chart reads."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import partial

from finance_analysis.core.time import utc_now
from finance_analysis.database.repositories.stock import InstrumentRepository
from finance_analysis.integrations.market_data import MarketDataService
from finance_analysis.integrations.market_data.bounded_requests import bounded_results
from finance_analysis.integrations.market_data.request_budget import BudgetExhausted, request_budget

# Keep a fixed upper bound even when third-party calls outlive a batch.
_POOL = ThreadPoolExecutor(max_workers=3, thread_name_prefix="profiles")


def sync_profiles(repository=None, service=None):
    repository = repository or InstrumentRepository()
    service = service or MarketDataService()
    sources = Counter()
    attempted = saved = deferred = 0
    for market, limit, seconds in (("CN", 120, 100), ("US", 100, 125), ("HK", 25, 45)):
        codes = repository.due_business_profiles(market, utc_now(), limit)
        if not codes:
            continue
        calls = {code: partial(service.get_business_profile, code) for code in codes}
        results = {}
        with request_budget(seconds):
            for code, profile, error in bounded_results(calls, _POOL, 2 if market == "CN" else 1):
                if isinstance(error, BudgetExhausted):
                    deferred += 1
                    continue
                results[code] = profile
                if profile:
                    sources[profile[1]] += 1
        attempted += len(results)
        if results:
            saved += repository.save_business_profiles(results, utc_now())
    return {"attempted": attempted, "saved": saved, "deferred": deferred, "sources": dict(sources)}
