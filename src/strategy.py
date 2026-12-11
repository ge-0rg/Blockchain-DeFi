"""Swap-path accounting and hourly decisions using fractal-defi."""

from dataclasses import dataclass, field, replace
import math

import numpy as np
from fractal.core.base import Action, ActionToTake, BaseStrategy, BaseStrategyParams, NamedEntity
from fractal.core.entities import UniswapV3LPConfig, UniswapV3LPEntity, UniswapV3LPGlobalState


def unit_fees(prices, lower, upper, fee):
    """Small-LP input-token fees per unit L along every ordered swap."""
    p = np.asarray(prices, dtype=float)
    if lower <= 0 or upper <= lower or not 0 <= fee < 1:
        raise ValueError("Invalid range or fee")
    if p.size == 0 or not np.isfinite(p).all() or (p <= 0).any():
        raise ValueError("Prices must be finite and positive")
    s = np.clip(np.sqrt(p), math.sqrt(lower), math.sqrt(upper))
    dy = np.maximum(np.diff(s), 0).sum()
    dx = np.maximum(np.diff(1 / s), 0).sum()
    return float(dx * fee / (1 - fee)), float(dy * fee / (1 - fee))


def v2_growth(prices, fee=0.003):
    """Exact CPMM liquidity growth for the counterfactual swap price path."""
    p = np.asarray(prices, dtype=float)
    ratios = np.maximum(p[1:] / p[:-1], p[:-1] / p[1:])
    z = 2 * (ratios - 1) / (2 - fee + np.sqrt((2 - fee) ** 2 + 4 * (1 - fee) * (ratios - 1)))
    increments = 0.5 * (np.log1p(z) - np.log1p((1 - fee) * z))
    return z, increments


def range_prices(price, width_ticks, spacing=10, decimals0=6, decimals1=18, stable_side="token0"):
    scale = 10.0 ** (decimals0 - decimals1)
    native_price = 1 / price if stable_side == "token0" else price
    tick = math.log(native_price / scale) / math.log(1.0001)
    center = round(tick / spacing) * spacing
    width = max(spacing, math.ceil(width_ticks / spacing) * spacing)
    a = 1.0001 ** (center - width) * scale
    b = 1.0001 ** (center + width) * scale
    return (1 / b, 1 / a) if stable_side == "token0" else (a, b)


@dataclass
class Hour(UniswapV3LPGlobalState):
    prices: np.ndarray = field(default_factory=lambda: np.array([]))
    active_liquidity: np.ndarray = field(default_factory=lambda: np.array([]))
    number: int = 0
    sigma: float = 0.0
    timestamp: str = ""
    terminal: bool = False


class ReplayLP(UniswapV3LPEntity):
    def __init__(self, config, revenue_multiplier=1.0):
        super().__init__(config)
        self.revenue_multiplier = revenue_multiplier
        self.fee_volatile = 0.0
        self.fee_stable = 0.0
        self.fees_earned_quote = 0.0
        self.gas_paid = 0.0
        self.max_liquidity_share = 0.0
        self.in_range_seconds = 0.0
        self.hours_held = 0

    def update_state(self, state):
        if self.is_position and len(state.prices) and not state.terminal:
            a = self.internal_state
            dx, dy = unit_fees(state.prices, a.price_lower, a.price_upper, self.pool_fee_rate)
            dx, dy = dx * self.revenue_multiplier, dy * self.revenue_multiplier
            self.fee_volatile += a.liquidity * dx
            self.fee_stable += a.liquidity * dy
            self.fees_earned_quote += a.liquidity * (dx * state.price + dy)
            self.hours_held += 1
            # Time in range is measured at hourly closes, not by swap count.
            self.in_range_seconds += float(a.price_lower < state.price < a.price_upper) * 3600
            liq = state.active_liquidity
            if len(liq):
                raw_l = a.liquidity * 10 ** ((self.token0_decimals + self.token1_decimals) / 2)
                good = np.asarray(liq)[np.asarray(liq) > 0]
                if len(good):
                    self.max_liquidity_share = max(self.max_liquidity_share, float(raw_l / good.min()))
        # Native entity handles LP inventory; our swap-path model handles fees.
        super().update_state(replace(state, fees=0.0, fee_growth0=None, fee_growth1=None))

    @property
    def balance(self):
        return super().balance + self.fee_stable + self.fee_volatile * self.global_state.price

    def action_open_position(self, **kwargs):
        super().action_open_position(**kwargs)
        self.gas_paid += self.gas_cost_per_mint

    def action_close_position(self):
        p = self.global_state.price
        fee_swap = self.fee_volatile * p
        super().action_close_position()
        self.internal_state.cash += self.fee_stable + fee_swap * (1 - self.effective_fee_rate)
        self.record_execution("collect", fee_swap, fee_swap * self.effective_fee_rate)
        self.fee_volatile = self.fee_stable = 0.0
        self.gas_paid += self.gas_cost_per_burn + self.gas_cost_per_collect


@dataclass
class Params(BaseStrategyParams):
    mode: str = "fixed"
    capital: float = 10_000.0
    width_ticks: int = 240
    volatility_multiplier: float = 1.0
    cost_multiplier: float = 2.0
    min_ticks: int = 60
    max_ticks: int = 600
    fee: float = 0.0005
    slippage: float = 0.0001
    gas_mint: float = 5.0
    gas_close: float = 5.0
    delay_hours: int = 1
    max_wait_hours: int = 24
    revenue_multiplier: float = 1.0


class RangeStrategy(BaseStrategy[Params]):
    def set_up(self):
        p = self._params
        self.lp = ReplayLP(UniswapV3LPConfig(
            pool_fee_rate=p.fee, slippage_pct=p.slippage, fee_model="aggregate",
            token0_decimals=6, token1_decimals=18, notional_side="token0",
            gas_cost_per_mint=p.gas_mint, gas_cost_per_burn=p.gas_close,
        ), revenue_multiplier=p.revenue_multiplier)
        self.register_entity(NamedEntity("LP", self.lp))
        self.pending = None
        self.history = []
        self.initialized = False
        self.halted = False
        self.resets = 0
        self.skipped = 0
        self.out_since = None
        self.trades = []

    def width(self, state):
        p = self._params
        if p.mode in ("fixed", "passive"):
            return p.width_ticks
        ticks = p.volatility_multiplier * state.sigma * math.sqrt(24) / math.log(1.0001)
        return int(np.clip(math.ceil(ticks / 10) * 10, p.min_ticks, p.max_ticks))

    def new_range(self, state):
        return range_prices(state.price, self.width(state))

    def affordable(self, strategy):
        return max(0.0, self.lp.internal_state.cash - self._params.gas_mint - self._params.gas_close)

    def open_action(self, bounds):
        return ActionToTake("LP", Action("open_position", {
            "amount_in_notional": self.affordable,
            "price_lower": bounds[0], "price_upper": bounds[1],
        }))

    def gate(self, state, bounds):
        p = self._params
        if p.mode != "cost_aware" or len(self.history) < 24:
            return True
        prices = np.concatenate([h.prices[:-1] for h in self.history] + [self.history[-1].prices[-1:]])
        sqp, sqa, sqb = np.sqrt([state.price, bounds[0], bounds[1]])
        value_per_l = sqp - sqa + state.price * (1 / sqp - 1 / sqb)
        candidate_l = max(0.0, self.lp.balance - p.gas_close - p.gas_mint) / value_per_l
        dx, dy = unit_fees(prices, *bounds, p.fee)
        expected_new = candidate_l * (dx * state.price + dy) * p.revenue_multiplier
        a = self.lp.internal_state
        ox, oy = unit_fees(prices, a.price_lower, a.price_upper, p.fee)
        expected_old = a.liquidity * (ox * state.price + oy) * p.revenue_multiplier
        swapped = self.lp.volatile_amount * state.price + self.lp.fee_volatile * state.price + self.lp.balance / 2
        cost = p.gas_mint + p.gas_close + swapped * (p.fee + p.slippage)
        return expected_new - expected_old >= p.cost_multiplier * cost

    def predict(self):
        state = self.lp.global_state
        p = self._params
        if state.terminal:
            return [ActionToTake("LP", Action("close_position"))] if self.lp.is_position else []
        self.history.append(state)
        self.history = self.history[-24:]
        if not self.initialized:
            self.initialized = True
            deposit = ActionToTake("LP", Action("deposit", {"amount_in_notional": p.capital}))
            if p.capital <= p.gas_mint + p.gas_close:
                self.halted = True
                return [deposit]
            bounds = self.new_range(state)
            self.trades.append((state.timestamp, "open", *bounds))
            return [deposit, self.open_action(bounds)]
        if self.halted:
            return []
        if self.lp.balance < 2 * (p.gas_mint + p.gas_close) + 1:
            self.halted = True
            return [ActionToTake("LP", Action("close_position"))]
        if p.mode == "passive":
            return []
        outside = not self.lp.is_in_range
        if not outside:
            self.pending = self.out_since = None
            return []
        if self.out_since is None:
            self.out_since = state.number
        if self.pending is not None and state.number >= self.pending:
            bounds = self.new_range(state)
            self.pending = None
            self.out_since = None
            self.resets += 1
            self.trades.append((state.timestamp, "reset", *bounds))
            return [ActionToTake("LP", Action("close_position")), self.open_action(bounds)]
        if self.pending is None:
            forced = state.number - self.out_since >= p.max_wait_hours
            if self.gate(state, self.new_range(state)) or forced:
                self.pending = state.number + p.delay_hours
            else:
                self.skipped += 1
        return []
