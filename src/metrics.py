"""Performance measures computed from regular daily marks."""

import numpy as np
import pandas as pd


def daily_marks(equity: pd.Series) -> pd.Series:
    grid = pd.date_range(equity.index[0], equity.index[-1], freq="24h")
    return equity.reindex(equity.index.union(grid)).sort_index().ffill().reindex(grid)


def performance(equity: pd.Series, capital: float) -> dict:
    equity = equity.sort_index().astype(float)
    if equity.empty or not np.isfinite(equity).all() or (equity <= 0).any():
        raise ValueError("Equity must contain finite positive values")
    elapsed_days = (equity.index[-1] - equity.index[0]).total_seconds() / 86400
    daily = daily_marks(equity)
    returns = daily.pct_change().dropna()
    std = float(returns.std(ddof=1)) if len(returns) > 1 else 0.0
    drawdown = equity / equity.cummax() - 1
    total = float(equity.iloc[-1] / capital - 1)
    return {
        "pnl": float(equity.iloc[-1] - capital),
        "return_pct": total * 100,
        "annualized_pct": (float(equity.iloc[-1] / capital) ** (365 / elapsed_days) - 1) * 100 if elapsed_days > 0 else 0.0,
        "sharpe_zero_rf": float(returns.mean() / std * np.sqrt(365)) if std > 0 else None,
        "max_drawdown_pct": -float(drawdown.min()) * 100,
        "days": elapsed_days,
    }
