# Verification

- 1,171,000 swap events, January–June 2024; all 4,368 hours present.
- Source event order, price orientation and amount/price direction checked.
- Independent refetch of all 5,475 events on January 1 matched the dataset.
- 25 independent accounting and causal-timing tests passed.
- Final metrics independently recomputed from 2,185 hourly marks; error below
  3e-13. Regimes cover all 2,184 test hours and sum to total PnL.
- A new isolated Python 3.12 venv (no system site packages) installed the pinned
  core requirements, passed tests and reran calibration, test and stress cases.
- 14 of 15 result files matched byte-for-byte; calibration differed by at most
  3.84e-10 USDC, with unchanged parameter selection.
- Frozen configuration and selected parameters were unchanged in reproduction.

The full cost-filter hypothesis was not supported. Adaptive width alone added
9.08 USDC versus fixed tau and lowered drawdown, while worsening Sharpe. The
cost filter reduced costs but reduced final wealth by 441.16 USDC versus fixed.

Limits: upstream completeness and historical protocol fee are unverified;
price impact, transaction failure, MEV and historical gas are not reconstructed.
V2 is a counterfactual price-path model.
