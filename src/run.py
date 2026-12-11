"""Calibrate, evaluate and export the historical experiment."""

import argparse
from dataclasses import asdict, replace
from pathlib import Path
import json
import os

os.environ.setdefault("MPLCONFIGDIR", str(Path(__file__).resolve().parents[1] / ".work/matplotlib"))
import numpy as np
import pandas as pd
from fractal.core.base import Observation

from metrics import daily_marks, performance
from strategy import Hour, Params, RangeStrategy, v2_growth

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results"


def load_hours():
    path = ROOT / "data/swaps.csv.gz"
    swaps = pd.read_csv(path, usecols=["timestamp", "price_quote_per_base", "pool_liquidity"])
    swaps["timestamp"] = pd.to_datetime(swaps.timestamp, utc=True)
    swaps["hour"] = swaps.timestamp.dt.floor("h")
    hourly = swaps.groupby("hour", sort=True).price_quote_per_base.last()
    grid = pd.date_range(hourly.index[0], hourly.index[-1], freq="h")
    hourly = hourly.reindex(grid).ffill()
    log_returns = np.log(hourly).diff()
    variance = log_returns.pow(2).ewm(halflife=24, adjust=False).mean()
    # Before sufficient history, a fixed conservative hourly sigma is used.
    sigma = np.sqrt(variance).fillna(0.01)
    groups = {t: g for t, g in swaps.groupby("hour", sort=False)}
    hours = []
    previous = float(swaps.price_quote_per_base.iloc[0])
    for i, t in enumerate(grid):
        g = groups.get(t)
        if g is None:
            prices, liquidity = np.array([previous]), np.array([])
        else:
            prices = np.r_[previous, g.price_quote_per_base.to_numpy(float)]
            liquidity = g.pool_liquidity.to_numpy(float)
        previous = float(prices[-1])
        hours.append(Hour(price=previous, prices=prices, active_liquidity=liquidity,
                          number=i, sigma=float(sigma.loc[t]), timestamp=str(t + pd.Timedelta(hours=1))))
    return hours


def window(hours, start, end):
    a, b = pd.Timestamp(start, tz="UTC"), pd.Timestamp(end, tz="UTC")
    selected = [h for h in hours if a < pd.Timestamp(h.timestamp) <= b]
    if not selected or pd.Timestamp(selected[-1].timestamp) != b:
        raise ValueError(f"Incomplete window {start}..{end}")
    first = selected[0]
    initial = Hour(price=float(first.prices[0]), prices=np.array([first.prices[0]]),
                   number=first.number - 1, sigma=hours[max(0, first.number - 1)].sigma,
                   timestamp=str(a))
    warm = [h for h in hours if a - pd.Timedelta(hours=24) < pd.Timestamp(h.timestamp) <= a]
    return initial, selected, warm


def run_lp(hours, start, end, params):
    first, selected, warm = window(hours, start, end)
    strategy = RangeStrategy(params=params)
    strategy.history = warm[-23:]
    records = [{"timestamp": first.timestamp, "equity": params.capital, "price": first.price,
                "fees": 0.0, "gas": 0.0, "swap_cost": 0.0, "resets": 0, "lower": np.nan, "upper": np.nan}]
    strategy.step(Observation(pd.Timestamp(first.timestamp).to_pydatetime(), {"LP": first}))
    for state in selected:
        strategy.step(Observation(pd.Timestamp(state.timestamp).to_pydatetime(), {"LP": state}))
        lp = strategy.lp
        records.append({"timestamp": state.timestamp, "equity": lp.balance, "price": state.price,
                        "fees": lp.fees_earned_quote, "gas": lp.gas_paid,
                        "swap_cost": sum(r.fee_paid for r in strategy.execution_ledger.records),
                        "resets": strategy.resets, "lower": lp.internal_state.price_lower,
                        "upper": lp.internal_state.price_upper})
    final = replace(selected[-1], prices=np.array([selected[-1].price]), active_liquidity=np.array([]), terminal=True)
    strategy.step(Observation(pd.Timestamp(final.timestamp).to_pydatetime(), {"LP": final}))
    lp = strategy.lp
    records[-1].update(equity=lp.balance, gas=lp.gas_paid,
                       swap_cost=sum(r.fee_paid for r in strategy.execution_ledger.records))
    frame = pd.DataFrame(records).set_index("timestamp")
    frame.index = pd.to_datetime(frame.index, utc=True)
    metric = performance(frame.equity, params.capital)
    metric.update(fees_quote=lp.fees_earned_quote, gas=lp.gas_paid,
                  swap_cost=records[-1]["swap_cost"], resets=strategy.resets,
                  turnover=sum(r.traded_notional for r in strategy.execution_ledger.records) / params.capital,
                  in_range_pct=100 * lp.in_range_seconds / (3600 * max(1, lp.hours_held)),
                  max_liquidity_share_pct=lp.max_liquidity_share * 100, skipped=strategy.skipped,
                  final_cash=lp.internal_state.cash, final_liquidity=lp.internal_state.liquidity)
    if abs(lp.balance - lp.internal_state.cash) > 1e-6 or lp.is_position or lp.balance <= 0:
        raise AssertionError("Final position did not settle to positive quote cash")
    return frame, metric, strategy.trades


def run_hodl(hours, start, end, params):
    first, selected, _ = window(hours, start, end)
    fee = params.fee + params.slippage
    entry_gas, exit_gas = params.gas_mint / 2, params.gas_close / 2
    invest = params.capital - entry_gas - exit_gas
    base = invest / (2 * first.price) * (1 - fee)
    cash = invest / 2 + exit_gas
    records = [{"timestamp": first.timestamp, "equity": params.capital}]
    records.extend({"timestamp": h.timestamp, "equity": cash + base * h.price} for h in selected)
    records[-1]["equity"] -= base * selected[-1].price * fee + exit_gas
    frame = pd.DataFrame(records).set_index("timestamp")
    frame.index = pd.to_datetime(frame.index, utc=True)
    metric = performance(frame.equity, params.capital)
    turnover = invest / 2 + base * selected[-1].price
    metric.update(fees_quote=0.0, gas=entry_gas + exit_gas, swap_cost=turnover * fee, turnover=turnover / params.capital,
                  resets=0, in_range_pct=None, max_liquidity_share_pct=None)
    return frame, metric


def run_v2(hours, start, end, params):
    first, selected, _ = window(hours, start, end)
    fee = 0.003
    execution_fee = params.fee + params.slippage
    invest = params.capital - params.gas_mint - params.gas_close
    x = invest / (2 * first.price) * (1 - execution_fee)
    y = invest / 2 * (1 - execution_fee)
    cash = params.capital - (x * first.price + y) - invest / 2 * execution_fee - params.gas_mint
    liquidity = np.sqrt(x * y)
    earned = 0.0
    records = [{"timestamp": first.timestamp, "equity": params.capital}]
    for h in selected:
        z, growth = v2_growth(h.prices, fee)
        before = liquidity * np.exp(np.r_[0.0, np.cumsum(growth)[:-1]])
        input_is_base = h.prices[1:] < h.prices[:-1]
        gross_base = before / np.sqrt(h.prices[:-1]) * z
        gross_quote = before * np.sqrt(h.prices[:-1]) * z
        earned += float(np.where(input_is_base, gross_base * h.prices[1:], gross_quote).sum() * fee)
        liquidity *= np.exp(growth.sum())
        records.append({"timestamp": h.timestamp, "equity": 2 * liquidity * np.sqrt(h.price) + cash})
    exit_notional = liquidity * np.sqrt(selected[-1].price)
    records[-1]["equity"] -= exit_notional * execution_fee + params.gas_close
    frame = pd.DataFrame(records).set_index("timestamp")
    frame.index = pd.to_datetime(frame.index, utc=True)
    metric = performance(frame.equity, params.capital)
    turnover = invest / 2 + exit_notional
    metric.update(fees_quote=earned, gas=params.gas_mint + params.gas_close,
                  swap_cost=turnover * execution_fee, turnover=turnover / params.capital,
                  resets=0, in_range_pct=100.0, max_liquidity_share_pct=None)
    return frame, metric


def dump(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n")


def calibrate(hours):
    protocol = json.loads((ROOT / "config.json").read_text())
    candidates = []
    for ticks in protocol["grid"]["fixed_ticks"]:
        candidates.append(Params(mode="fixed", width_ticks=ticks))
    for k in protocol["grid"]["volatility_multipliers"]:
        candidates.append(Params(mode="adaptive", volatility_multiplier=k))
        for cost in protocol["grid"]["cost_multipliers"]:
            candidates.append(Params(mode="cost_aware", volatility_multiplier=k, cost_multiplier=cost))
    rows = []
    for i, p in enumerate(candidates):
        _, metrics, _ = run_lp(hours, *protocol["validation"], p)
        score = metrics["return_pct"] - 0.5 * metrics["max_drawdown_pct"]
        rows.append(dict(candidate=i, **asdict(p), **metrics, score=score))
        print(f"calibration {i + 1}/{len(candidates)} {p.mode}: score={score:.4f}", flush=True)
    table = pd.DataFrame(rows)
    table.to_csv(OUT / "calibration.csv", index=False)
    selected = {}
    for mode in ("fixed", "adaptive", "cost_aware"):
        winner = table[table["mode"] == mode].sort_values(["score", "candidate"], ascending=[False, True]).iloc[0]
        selected[mode] = asdict(candidates[int(winner.candidate)])
    dump(OUT / "selected.json", selected)


def evaluate(hours):
    protocol = json.loads((ROOT / "config.json").read_text())
    selected = json.loads((OUT / "selected.json").read_text())
    interval = protocol["test"]
    params = {name: Params(**p) for name, p in selected.items()}
    params["passive_v3"] = replace(params["fixed"], mode="passive")
    metrics, curves = [], {}
    for name, p in params.items():
        frame, m, trades = run_lp(hours, *interval, p)
        curves[name] = frame.equity
        frame.to_csv(OUT / f"{name}_hourly.csv.gz", compression={"method": "gzip", "mtime": 0})
        pd.DataFrame(trades, columns=["timestamp", "action", "lower", "upper"]).to_csv(OUT / f"{name}_trades.csv", index=False)
        metrics.append(dict(strategy=name, **m))
        print(f"test {name}: PnL={m['pnl']:.2f}", flush=True)
    for name, fn in (("hodl", run_hodl), ("v2_model", run_v2)):
        frame, m = fn(hours, *interval, params["fixed"])
        curves[name] = frame.equity
        metrics.append(dict(strategy=name, **m))
    pd.DataFrame(metrics).to_csv(OUT / "metrics.csv", index=False)
    pd.DataFrame(curves).to_csv(OUT / "equity.csv", index_label="timestamp")
    stress = []
    for scenario, gas, slip, haircut in (("low_cost", 1, 0, 1), ("base", 5, 0.0001, 1),
                                       ("high_cost", 20, 0.0005, 1), ("fees_minus_25pct", 5, 0.0001, .75)):
        for name in ("fixed", "adaptive", "cost_aware"):
            p = replace(params[name], gas_mint=gas, gas_close=gas, slippage=slip, revenue_multiplier=haircut)
            _, m, _ = run_lp(hours, *interval, p)
            stress.append(dict(scenario=scenario, strategy=name, **m))
    pd.DataFrame(stress).to_csv(OUT / "sensitivity.csv", index=False)
    regimes(hours, interval, params, protocol)
    plot()


def regimes(hours, interval, params, protocol):
    train_a, train_b = [pd.Timestamp(t, tz="UTC") for t in protocol["train"]]
    train_sigma = [h.sigma for h in hours if train_a < pd.Timestamp(h.timestamp) <= train_b]
    q1, q2 = np.quantile(train_sigma, [1/3, 2/3])
    sigma = pd.Series({pd.Timestamp(h.timestamp): h.sigma for h in hours})
    rows = []
    for name in params:
        frame = pd.read_csv(OUT / f"{name}_hourly.csv.gz", index_col=0, parse_dates=True)
        pnl = frame.equity.diff().dropna()
        # Regime is known at the start of the hour.
        known = sigma.shift(1).reindex(pnl.index)
        labels = pd.cut(known, [-np.inf, q1, q2, np.inf], labels=["low", "medium", "high"])
        for regime in ("low", "medium", "high"):
            values = pnl[labels == regime]
            rows.append(dict(strategy=name, regime=regime, hours=len(values), pnl=values.sum(),
                             pnl_per_100h=values.mean() * 100 if len(values) else None))
    pd.DataFrame(rows).to_csv(OUT / "regimes.csv", index=False)
    dump(OUT / "regime_thresholds.json", {"sigma_hourly_terciles": [q1, q2]})


def plot():
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import font_manager
    for font in Path("/System/Library/Fonts/Supplemental").glob("Times New Roman*.ttf"):
        font_manager.fontManager.addfont(font)
    import matplotlib.pyplot as plt
    from matplotlib.dates import DateFormatter
    plt.rcParams.update({"font.family": "Times New Roman", "font.size": 11, "axes.spines.top": False, "axes.spines.right": False})
    hourly = pd.read_csv(OUT / "equity.csv", index_col=0, parse_dates=True)
    equity = hourly.apply(daily_marks)
    styles = {"fixed": ("0.1", "--"), "adaptive": ("0.4", "-."), "cost_aware": ("0", "-"),
              "passive_v3": ("0.55", ":"), "hodl": ("0.7", "--"), "v2_model": ("0.4", "-")}
    labels = {"fixed": "Обычный диапазон", "adaptive": "Изменяемая ширина", "cost_aware": "Ширина и фильтр",
              "passive_v3": "Пассивная V3", "hodl": "Хранение", "v2_model": "Модель V2"}
    fig, axes = plt.subplots(2, 1, figsize=(6.3, 3.8), sharex=True)
    for name in equity:
        color, style = styles[name]
        axes[0].plot(equity.index, 100 * (equity[name] / 10000 - 1), color=color, ls=style, label=labels[name], lw=1.1)
        dd = 100 * (equity[name] / equity[name].cummax() - 1)
        axes[1].plot(equity.index, dd, color=color, ls=style, lw=1.1)
    axes[0].set_ylabel("Доходность, %")
    axes[1].set_ylabel("Просадка, %")
    axes[1].xaxis.set_major_formatter(DateFormatter("%d.%m"))
    fig.legend(*axes[0].get_legend_handles_labels(), ncol=3, fontsize=9, frameon=False, loc="upper center")
    for ax in axes:
        ax.grid(axis="y", color="0.85", lw=.4)
    fig.tight_layout(rect=(0, 0, 1, .9))
    fig.savefig(ROOT / "report/equity.pdf", bbox_inches="tight")
    fig.savefig(ROOT / ".work/equity.png", dpi=150, bbox_inches="tight")
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["calibrate", "evaluate", "all"])
    args = parser.parse_args()
    OUT.mkdir(exist_ok=True)
    hours = load_hours()
    print(f"Loaded {len(hours)} hourly batches", flush=True)
    if args.stage in ("calibrate", "all"):
        calibrate(hours)
    if args.stage in ("evaluate", "all"):
        evaluate(hours)


if __name__ == "__main__":
    main()
