"""Tests verifying complete code-owned metadata and structured rules across all crypto and stock strategies."""
from __future__ import annotations

from finance_analysis.crypto_strategy.catalog import (
    CATALOG,
    CORR_SWING,
    DUAL_ALPHA_BETA,
    TRADFI,
    TURTLE,
    strategy_metadata,
    strategy_rules,
)
from finance_analysis.interfaces.api.v1.endpoints.crypto_strategy import backtests
from finance_analysis.stock_strategies.registry import STRATEGIES

REQUIRED_META_KEYS = {
    "strategy_key",
    "name",
    "research_id",
    "research_round",
    "research_url",
    "category",
    "direction",
    "cadence",
    "universe",
    "exposure",
    "summary",
}
REQUIRED_RULE_KEYS = {"entry", "exit", "stop_loss", "take_profit", "sizing", "execution", "research"}


def test_all_crypto_strategies_expose_complete_metadata_and_structured_rules():
    payload = backtests()
    items = payload["items"]
    assert {item["key"] for item in items} == {
        "perp_gk_exp_ccgk_early_8h_1x",
        TRADFI,
        "perp_macro_squeeze_8h_1x",
        "perp_vchan_semivol_8h_1x",
        "perp_crypto5_ofi_carry_12h_1x",
        "perp_lead15_xs_rv_24h_1x",
        "soxl_sqbox_3h_s2_1x",
    }

    by_key = {item["key"]: item for item in items}
    for key in CATALOG:
        meta = strategy_metadata(key)
        rules = strategy_rules(key)
        assert REQUIRED_META_KEYS.issubset(meta.keys())
        assert meta["strategy_key"] == key
        assert meta["research_url"] == f"https://data.ahri.cool/research/{meta['research_round']}/"
        assert all(str(meta[k]).strip() for k in REQUIRED_META_KEYS)
        assert {r["key"] for r in rules} == REQUIRED_RULE_KEYS
        assert all(r["label"].strip() and r["text"].strip() for r in rules)
        if key in by_key:
            assert by_key[key]["metadata"] == meta
            assert by_key[key]["rules"] == rules

    assert "PERP1_Dual_v3_D05" in strategy_metadata(DUAL_ALPHA_BETA)["research_id"]
    assert "2026-12-22-high-cagr-factors" in strategy_metadata(DUAL_ALPHA_BETA)["research_round"]
    assert "PERP3_M02_v3_M27" in strategy_metadata(CORR_SWING)["research_id"]
    assert "2026-12-22-high-cagr-factors" in strategy_metadata(CORR_SWING)["research_round"]
    assert "PERP4_Turtle_v4_U16" in strategy_metadata(TURTLE)["research_id"]


def test_all_stock_strategies_expose_complete_metadata_and_standardized_rules():
    from finance_analysis.interfaces.api.v1.schemas.stock_strategies import Strategy as StrategySchema
    from finance_analysis.stock_strategies.registry import parameters

    for spec in STRATEGIES:
        for market in spec.markets:
            described = parameters(spec, market).describe(market)
            parsed = StrategySchema.model_validate(described)
            assert parsed.metadata is not None
            assert parsed.metadata.strategy_key == spec.key
            assert parsed.metadata.research_id == spec.source_id(market)
            assert {r.key for r in parsed.rules} == REQUIRED_RULE_KEYS
            meta = described["metadata"]
            rules = described["rules"]
            assert REQUIRED_META_KEYS.issubset(meta.keys())
            assert all(str(meta[k]).strip() for k in REQUIRED_META_KEYS)
            assert all(r["label"].strip() and r["text"].strip() for r in rules)

    # Verify breadth inherits effective ATR on CN and account DD on US AND preserves breadth category
    breadth_spec = next(s for s in STRATEGIES if s.key == "breadth")
    cn_desc = parameters(breadth_spec, "CN").describe("CN")
    us_desc = parameters(breadth_spec, "US").describe("US")
    assert "广度" in cn_desc["metadata"]["category"]
    assert "广度" in us_desc["metadata"]["category"]
    cn_stop = next(r["text"] for r in cn_desc["rules"] if r["key"] == "stop_loss")
    us_stop = next(r["text"] for r in us_desc["rules"] if r["key"] == "stop_loss")
    assert "倍数 3" in cn_stop
    assert "20%" in us_stop and "20 个交易日" in us_stop
