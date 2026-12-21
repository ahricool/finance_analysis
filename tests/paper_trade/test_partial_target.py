from decimal import Decimal as D

import pytest

from finance_analysis.crypto_strategy.execution import order_delta


@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize("mode", ["fixed", "flexible"])
def test_guarded_partial_uses_held_units_and_never_reopens(side, mode):
    rule = {"filters": [{"filterType": "LOT_SIZE", "minQty": ".001", "maxQty": "1000", "stepSize": ".001"}]}
    for equity in (500, 2000):
        args = (D(".9") * side, D(equity), D(100), rule, 5, mode)
        assert order_delta(D("3.004") * side, *args, guarded=True, reduce_fraction=".4") == (
            -side * D("1.201"),
            True,
            "target",
        )
        assert order_delta(D(0), *args, guarded=True, reduce_fraction=".4")[0] == 0
        assert order_delta(D(side), *args, guarded=True)[0] == 0


@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize("mode", ["fixed", "flexible"])
def test_unguarded_dual_target_allows_entry_and_trims_actual_units(side, mode):
    rule = {"filters": [{"filterType": "LOT_SIZE", "stepSize": ".001"}]}
    args = (D(".2") * side, D(1000), D(100), rule, 1, mode)
    assert order_delta(D(side), *args) == (D(side), False, "target")
    # Alpha sells 40% of its half. Even if NAV sizing would buy, trim 20% of the actual net.
    assert order_delta(D("1.5") * side, *args, reduce_fraction=".2") == (-D(".3") * side, True, "target")
    assert order_delta(-D(side), *args, reduce_fraction=".2") == (D(side), True, "exit")
    with pytest.raises(ValueError, match="无效的减仓比例"):
        order_delta(D(side), *args, reduce_fraction="1")
