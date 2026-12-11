"""Independent checks of inventory, fees and the trading clock."""

from datetime import datetime, timedelta, timezone
import math

import numpy as np
import pytest
from fractal.core.base import Observation
from fractal.core.entities import UniswapV3LPConfig

from src.strategy import Hour, Params, RangeStrategy, ReplayLP, range_prices, unit_fees, v2_growth
from src.metrics import performance


def hour(number, prices, *, terminal=False, sigma=0.01):
    values = np.asarray(prices, dtype=float)
    stamp = datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(hours=number)
    state = Hour(price=float(values[-1]), prices=values, number=number,
                 timestamp=stamp.isoformat(), sigma=sigma, terminal=terminal)
    return Observation(timestamp=stamp, states={"LP": state})


def pair_position(fee=0.003, **config):
    lp = ReplayLP(UniswapV3LPConfig(pool_fee_rate=fee, fee_model="aggregate",
                                  token0_decimals=6, token1_decimals=18,
                                  notional_side="token0", **config))
    lp.update_state(Hour(price=100.0, prices=np.array([100.0])))
    # L=100, sqrt(a)=9, sqrt(p)=10, sqrt(b)=11, in human units.
    lp.action_open_position_from_pair(token0_amount=100.0,
                                     token1_amount=100 * (1 / 10 - 1 / 11),
                                     price_lower=81.0, price_upper=121.0)
    assert lp.internal_state.liquidity == pytest.approx(100.0)
    return lp


def test_zero_cost_constant_price_conserves_capital_through_final_close():
    params = Params(mode="passive", capital=10_000, fee=0, slippage=0,
                    gas_mint=0, gas_close=0)
    strategy = RangeStrategy(params=params)
    for event in (hour(0, [100]), hour(1, [100, 100]),
                  hour(2, [100, 100]), hour(2, [100], terminal=True)):
        strategy.step(event)
    assert strategy.lp.balance == pytest.approx(params.capital, abs=1e-8)
    assert not strategy.lp.is_position


def test_monotone_swap_earns_only_the_input_token():
    fee = 0.003
    fx, fy = unit_fees([100, 121], 81, 121, fee)
    assert fx == 0
    assert fy == pytest.approx(fee / (1 - fee))
    fx, fy = unit_fees([100, 81], 81, 121, fee)
    assert fy == 0
    assert fx == pytest.approx((1 / 9 - 1 / 10) * fee / (1 - fee))


def test_fee_overlap_is_clipped_to_both_boundaries():
    fee = 0.003
    fx, fy = unit_fees([64, 144], 81, 121, fee)
    assert fx == 0
    assert fy == pytest.approx((11 - 9) * fee / (1 - fee))
    assert unit_fees([144, 169], 81, 121, fee) == (0, 0)
    assert unit_fees([49, 64], 81, 121, fee) == (0, 0)


def test_round_trip_has_fees_despite_equal_hourly_closes():
    fee = 0.003
    fx, fy = unit_fees([100, 121, 100], 81, 121, fee)
    assert fx == pytest.approx((1 / 10 - 1 / 11) * fee / (1 - fee))
    assert fy == pytest.approx(fee / (1 - fee))
    assert fx > 0 and fy > 0
    assert unit_fees([100, 100], 81, 121, fee) == (0, 0)


def test_inserted_intermediate_prices_do_not_change_monotone_fee():
    coarse = unit_fees([64, 144], 81, 121, 0.003)
    refined = unit_fees([64, 81, 90, 100, 121, 144], 81, 121, 0.003)
    assert refined == pytest.approx(coarse)


@pytest.mark.parametrize("prices", [[0, 100], [100, float("nan")], [], [-1]])
def test_invalid_price_paths_are_rejected(prices):
    with pytest.raises(ValueError):
        unit_fees(prices, 81, 121, 0.003)


def test_lp_is_one_token_outside_each_boundary():
    lp = pair_position(fee=0)
    lp.update_state(Hour(price=64, prices=np.array([100, 64])))
    assert lp.stable_amount == 0
    assert lp.volatile_amount == pytest.approx(100 * (1 / 9 - 1 / 11))
    lp.update_state(Hour(price=144, prices=np.array([64, 144])))
    assert lp.volatile_amount == 0
    assert lp.stable_amount == pytest.approx(200)


def test_volatile_fees_remain_tokens_and_revalue_at_later_prices():
    lp = pair_position()
    lp.update_state(Hour(price=81, prices=np.array([100, 81])))
    earned = 100 * (1 / 9 - 1 / 10) * 0.003 / 0.997
    assert lp.fee_volatile == pytest.approx(earned)
    assert lp.fee_stable == 0
    cash_before = lp.internal_state.cash
    # A pure valuation update, not another historical swap.
    lp.update_state(Hour(price=121, prices=np.array([])))
    assert lp.fee_volatile == pytest.approx(earned)
    assert lp.internal_state.cash == pytest.approx(cash_before)
    principal = lp.stable_amount + 121 * lp.volatile_amount + cash_before
    assert lp.balance - principal == pytest.approx(121 * earned)


def test_collection_does_not_add_fee_inventory_twice():
    lp = pair_position(slippage_pct=0.001)
    lp.update_state(Hour(price=100, prices=np.array([100, 121, 81, 100])))
    before = lp.balance
    sold = lp.volatile_amount + lp.fee_volatile
    expected = before - sold * 100 * 0.004
    lp.action_close_position()
    assert lp.balance == pytest.approx(expected, abs=1e-10)
    assert lp.internal_state.cash == pytest.approx(expected, abs=1e-10)
    assert lp.fee_volatile == lp.fee_stable == 0
    assert not lp.is_position


@pytest.mark.parametrize("price", [100, 2345.67, 4000])
def test_bounds_are_on_native_ticks_with_correct_decimals(price):
    lower, upper = range_prices(price, 137, spacing=10)
    assert 0 < lower < price < upper
    # Ethereum USDC/WETH: native quote is WETH per USDC, decimals 6/18.
    for bound in (lower, upper):
        native_tick = math.log((1 / bound) / 1e-12) / math.log(1.0001)
        assert native_tick / 10 == pytest.approx(round(native_tick / 10), abs=1e-7)
    width_in_ticks = math.log(upper / lower) / math.log(1.0001)
    assert width_in_ticks == pytest.approx(280, abs=1e-7)


def test_reset_is_delayed_and_does_not_earn_the_triggering_hour_twice():
    strategy = RangeStrategy(params=Params(width_ticks=60, fee=0.003,
                                          gas_mint=0, gas_close=0, slippage=0))
    strategy.step(hour(0, [100]))
    original = (strategy.lp.internal_state.price_lower,
                strategy.lp.internal_state.price_upper)
    original_l = strategy.lp.internal_state.liquidity
    expected_fx, expected_fy = unit_fees([100, 120], *original, 0.003)
    strategy.step(hour(1, [100, 120]))
    assert strategy.resets == 0
    assert strategy.pending == 2
    assert (strategy.lp.internal_state.price_lower,
            strategy.lp.internal_state.price_upper) == original
    expected = original_l * (120 * expected_fx + expected_fy)
    assert strategy.lp.fees_earned_quote == pytest.approx(expected)
    strategy.step(hour(2, [120, 120]))
    assert strategy.resets == 1
    assert strategy.lp.is_in_range
    assert strategy.lp.fees_earned_quote == pytest.approx(expected)


def test_initial_position_earns_none_of_the_initial_observation_swaps():
    strategy = RangeStrategy(params=Params(gas_mint=0, gas_close=0))
    strategy.step(hour(0, [100, 80, 120]))
    assert strategy.lp.fees_earned_quote == 0
    assert strategy.lp.fee_volatile == strategy.lp.fee_stable == 0


def test_return_inside_range_cancels_pending_reset():
    strategy = RangeStrategy(params=Params(width_ticks=60, gas_mint=0, gas_close=0))
    strategy.step(hour(0, [100]))
    strategy.step(hour(1, [100, 120]))
    assert strategy.pending is not None
    strategy.step(hour(2, [120, 100]))
    assert strategy.pending is None
    assert strategy.resets == 0


def test_future_suffix_does_not_change_prefix_balances_or_decisions():
    def run(final_price):
        strategy = RangeStrategy(params=Params(mode="adaptive", gas_mint=0, gas_close=0))
        before_suffix = []
        for event in (hour(0, [100]), hour(1, [100, 120]), hour(2, [120, 120])):
            strategy.step(event)
            before_suffix.append((strategy.lp.balance, strategy.pending,
                                  strategy.lp.internal_state.price_lower,
                                  strategy.lp.internal_state.price_upper))
        strategy.step(hour(3, [120, final_price], sigma=10))
        return before_suffix, [trade for trade in strategy.trades if trade[0] <= hour(2, [120]).timestamp.isoformat()]
    left, left_trades = run(10)
    right, right_trades = run(1000)
    assert left == right
    assert left_trades == right_trades


def test_v2_compounding_matches_a_single_constant_product_swap():
    fee, x0, y0, gross_input = 0.003, 5.0, 500.0, 100.0
    x1 = x0 * y0 / (y0 + (1 - fee) * gross_input)
    y1 = y0 + gross_input
    p0, p1 = y0 / x0, y1 / x1
    z, increments = v2_growth([p0, p1], fee)
    assert z[0] == pytest.approx(gross_input / y0)
    expected_growth = math.sqrt(x1 * y1 / (x0 * y0))
    assert math.exp(float(increments.sum())) == pytest.approx(expected_growth)
    assert expected_growth > 1


def test_v2_zero_fee_round_trip_keeps_liquidity_constant():
    _, increments = v2_growth([100, 150, 70, 100], 0)
    assert math.exp(float(increments.sum())) == pytest.approx(1)


def test_insufficient_initial_gas_keeps_cash_without_impossible_mint():
    strategy = RangeStrategy(params=Params(capital=9, gas_mint=5, gas_close=5))
    strategy.step(hour(0, [100]))
    assert not strategy.lp.is_position
    assert strategy.lp.balance == pytest.approx(9)
    assert strategy.lp.internal_state.cash >= 0


def test_unaffordable_reset_after_price_collapse_does_not_create_debt():
    strategy = RangeStrategy(params=Params(capital=100, fee=0, slippage=0,
                                          gas_mint=5, gas_close=5, width_ticks=60))
    for event in (hour(0, [100]), hour(1, [100, 0.01]), hour(2, [0.01, 0.01])):
        strategy.step(event)
    assert strategy.lp.internal_state.cash >= 0
    assert strategy.lp.balance >= 0


def test_terminal_valuation_does_not_add_a_fictitious_holding_hour():
    lp = pair_position(fee=0)
    lp.update_state(Hour(price=100, prices=np.array([100, 100])))
    hours, seconds = lp.hours_held, lp.in_range_seconds
    lp.update_state(Hour(price=100, prices=np.array([100]), terminal=True))
    assert lp.hours_held == hours
    assert lp.in_range_seconds == seconds


def test_daily_sharpe_uses_two_full_days_not_partial_calendar_stubs():
    import pandas as pd
    index = pd.date_range("2024-01-01", periods=49, freq="h", tz="UTC")
    values = np.r_[np.linspace(100, 110, 25), np.linspace(110, 104.5, 25)[1:]]
    result = performance(pd.Series(values, index=index), 100)
    expected = np.mean([0.1, -0.05]) / np.std([0.1, -0.05], ddof=1) * np.sqrt(365)
    assert result["sharpe_zero_rf"] == pytest.approx(expected)
    assert result["days"] == 2
