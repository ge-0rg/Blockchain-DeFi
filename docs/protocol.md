# Research protocol

## Frozen experiment

Pool: Ethereum USDC/WETH 0.05%, address
`0x88e6a0c2ddd26feeb64f039a2c41296fcb3f5640`, native token0 USDC (6 decimals),
token1 WETH (18 decimals), tick spacing 10. The FairOnChain export supplies
1,171,000 ordered swaps from January through June 2024. The compact dataset
contains all rows in the selected source slice; upstream completeness against
Ethereum logs was not independently proved.

Training: January-February 2024; validation: March; held-out test: April-June
(91 days). `config.json` fixes the grid and objective before test inspection:
validation return in percentage points minus 0.5 times maximum drawdown in
percentage points. Fixed half-width candidates are 60, 120, 240 and 480 ticks;
adaptive volatility multipliers are 0.5, 1 and 2; cost multipliers are 1, 2 and 4.
Validation selects fixed width 240 ticks, adaptive k=1, and cost-aware k=1/c=1.

Capital: 10,000 USDC. EWMA variance has a 24-hour half-life; the adaptive width
uses a 24-hour forecast horizon and clips to 60-600 ticks. Decisions are hourly
with one-hour execution delay. A rejected reset is forced after 24 out-of-range
hours, still subject to the delay and affordability checks. No test return was
used to select the grid, objective or model parameters.

## Question and scope

Does a volatility-adaptive, transaction-cost-aware version of the standard
Uniswap V3 tau-reset rule improve net terminal wealth relative to a fixed-width
tau-reset rule on a held-out historical period? Report negative findings too.
This is option 2 of the assignment, independent of the classmates' basis trade.

The fixed rule resets a symmetric price range when the price leaves it. In
fractal-defi, TAU is a width in tick-spacing buckets, not a time interval. The
proposed rule changes width using completed past returns and may postpone a
reset when a forecast of fees does not cover its transaction cost. It does not
claim to be the first adaptive LP rule.

## Units and inventory

Use ETH as base token X and USDC as quote token Y; p is USDC per ETH, regardless
of the pool's native token order. Keep native decimals and tick ordering in the
data manifest. Never use raw sqrtPriceX96 as a human-unit price without scaling.

For liquidity L, bounds a < b, and c = min(max(p,a),b), the position holds

    x(p) = L (1/sqrt(c) - 1/sqrt(b)),
    y(p) = L (sqrt(c) - sqrt(a)).

Its marked wealth is p*x + y + p*fee_x + fee_y + cash. Fees remain separate token
inventories until collection. They do not automatically become USDC or increase
V3 liquidity. Value at withdrawal equals value before withdrawal less explicit
conversion costs and gas. No separate subtraction of impermanent loss: reserve
revaluation already includes it.

## Historical fee replay

Preferred input is a complete, ordered stream of swap endpoints p[i], with the
pool's fee tier f and, where available, input token amounts. Order by block and
transaction/log index; timestamp alone cannot resolve same-block swaps.

For a position already open before a historical swap:

    if p[i] > p[i-1]: fee_y += f/(1-f) * (y(p[i]) - y(p[i-1]));
    if p[i] < p[i-1]: fee_x += f/(1-f) * (x(p[i]) - x(p[i-1])).

The increments are nonnegative in the indicated directions, and reserves are
clipped to the LP bounds. This follows by multiplying historical input fees by
the local LP share L/L_pool: L_pool cancels within each price segment. The method
therefore handles crossings of other LPs' ticks without estimating TVL. It is
an infinitesimal, price-taking replay, not an exact EVM simulation. Assumptions:
one fee tier, zero protocol fee or an explicit known protocol-fee deduction,
negligible effect of our liquidity on the historical price path, and complete
swap observations. Token rounding is ignored. Zero-price-change swaps may have
nonzero fees; quantify their number and volume where amounts are present.

This formula is unsuitable for sampled prices or OHLC closes: they omit
within-bar reversals. Such data require a separately labelled approximate fee
model, sensitivity analysis and weaker conclusions. Pool fees divided by TVL
alone are not a concentrated-liquidity fee model.

If historical input amounts are available, compare our implied net inputs with
actual inputs and report the maximum and upper quantiles of the implied LP fee
share. Choose capital and a minimum width that keep this share small. Never
silently cap simulated fees to conceal an oversized LP.

## Event order and causal features

Batch all swaps into UTC hours for speed, retaining every endpoint in order.
Each batch starts with the previous hour's final price. There is one unchanged
LP range during a batch; reserve-delta fees are calculated over every swap,
not just the difference between hourly closes. A batch with no swaps earns no
fees, even if its marked price is forward-filled.

At the end of hour t:
1. Process every swap from hour t using the position present before the hour.
2. Accrue its fees and mark all inventories at the completed hour's final price.
3. Execute a still-valid signal generated at t-1, after the current hour's fees.
   Charge actual modeled conversion costs and gas at execution.
4. Update completed-hour indicators and plan any new action for the end of t+1.

Thus all dynamic strategies observe the range only hourly and use the same
one-hour execution delay. Describe the baseline as the standard tau-reset
decision rule under this discrete execution convention, not a byte-for-byte
reproduction of continuous or per-swap intervention in a source paper. A new
range earns none of the fees from the hour which has just completed. Identify
the initial price used to create the first position and its initial execution
time; swaps before this initialization do not earn LP fees.

Estimate volatility from a regular time series of completed returns, rather
than unweighted swap-event returns (activity changes the event clock). For
example, use hourly log returns and EWMA variance; use only the last completed
hour for a decision inside the next hour. Candidate half-width is

    w[t] = clip(k * sigma_hour[t] * sqrt(H_hours), w_min, w_max).

Round price boundaries to legal tick-spacing boundaries without narrowing the
declared minimum range. Fix H, the candidate k values and clipping bounds before
the test. A simple causal cost filter can replay only the previous lookback
window inside a proposed range, extrapolate its fee rate to H, and compare this
estimate with reset cost. Call this an estimator, not guaranteed future revenue.
The implementation compares the estimated fee difference between the proposed
and existing range against c times estimated reset cost. It assumes half of
wealth is swapped on the new zap-in when estimating cost; realized execution
uses the native V3 range-dependent ratio. Its initial warm fee history covers
approximately 23 actual hours, then reaches 24; this first-day convention is
retained after test inspection rather than corrected to improve outcomes.

## Execution and costs

Start all strategies with the same quote-denominated capital and price. Account
for initial acquisition, LP mint/burn, swaps needed at resets, and terminal
liquidation. A minimal conservative implementation may close positions to quote
and reopen from quote. If used, charge both conversions and disclose this route;
do not describe it as the minimum-net-swap execution cost.

Gas is a flat quote-denominated scenario, not reconstructed historical gas:
5 USDC each mint and burn/collect, hence 10 per reset; HODL entry and exit cost
2.5 USDC each. Base execution cost is the 5 bp pool fee plus 1 bp slippage on
the converted notional. Low cost uses 1 USDC per operation and zero additional
slippage; high cost uses 20 USDC and 5 bp slippage. A separate scenario reduces
fee revenues and their forecast by 25% with base execution costs. Fees earned
from historical traders and fees paid on the LP's own conversions are distinct
cash flows; neither is added or subtracted twice.
Stop trading or leave funds in cash when available wealth cannot cover a reset;
never permit negative wealth or impossible liquidity.

## Baselines and ablations

- Fixed-width tau-reset, reproducing the source decision rule on the same data.
- Buy-and-hold of the same initial value-weighted token mix, with acquisition
  and terminal sale costs.
- Passive Uniswap V3: same initial range and no later reset; include fees while
  active and initial/final gas. Select its width without test access.
- Uniswap V2: a full-range constant-product position. If the historical V3 price
  path drives it, label it a counterfactual Uniswap V2 model, not an observed V2
  pool backtest. Specify its fee tier. V2 fees should compound into reserves;
  a non-compounding variant is an additional model, not literal V2 mechanics.
- Adaptive width without the cost filter, and adaptive width with the filter.

Use the same historical window, capital, valuation clock and execution scenario
for all strategies. Reproduce the baseline rule, then discuss published source
results separately if their sample or assumptions differ. Do not compare raw
return levels from different samples as evidence of improvement.

An efficient compounding V2 model uses each historical price ratio
r=max(p[i]/p[i-1],p[i-1]/p[i]) and the pool fee f. Solve for gross input z as a
fraction of the initial input-token reserve:

    z = 2(r-1) / (2-f + sqrt((2-f)^2 + 4(1-f)(r-1))).

This solves (1+z)(1+(1-f)z)=r. Liquidity sqrt(k) grows by
sqrt((1+z)/(1+(1-f)z)); multiply these factors over every swap. At the final
price, reserves are x=L/sqrt(p), y=L*sqrt(p). Fees are already inside reserves:
record them as telemetry if desired, without adding them a second time. This
model imposes the same historical price path, not the same order flow, on V2.

## Calibration and evaluation

Freeze consecutive training, validation and final-test windows once coverage
is audited. Choose a small stated parameter grid. Choose parameters on train /
validation net wealth under the same base-cost scenario; report the selection
table. No width or cost-filter tuning after seeing final-test performance.
Carry only past indicator state into each window; declare any gaps or warm-up.

Predeclare descriptive market regimes using volatility/trend thresholds fitted
on training data. Report full-test results first, then regime breakdowns. Test
low/base/high costs, multiple capital levels where the small-LP approximation
holds, and fee haircuts for fee-model uncertainty. An untouched second period
is preferable to choosing the most favourable pool after evaluation.

## Outputs and acceptance

Report net PnL, total and annualized return, daily Sharpe (365-day scaling,
explicit zero or stated risk-free rate), maximum drawdown, fees by token and
quote value, gas, exchange costs, turnover, reset count and in-range time.
Use a common daily valuation grid and include initial and final costs. On a
short sample annualized return and Sharpe are descriptive, not stable forecasts.
Compare net performance with buy-and-hold to reveal LP opportunity cost. Include
black-and-white wealth/drawdown plots and one compact parameter/cost table.

Required correctness checks: reserve continuity and one-token boundary states;
price-orientation/decimals example; conservation at mint/burn; fee-direction
and in-range overlap; no same-swap look-ahead; no fees outside the range; fee
inventory mark-to-market; constant-price zero-cost invariance; positive costs
reduce wealth; final liquidation and cash accounting; repeatable results.

Open at draft time: source coverage, event ordering, protocol-fee setting,
capital, actual parameter grid and dates. These must be resolved before the
final test, or explicitly remain limitations rather than silently assumed facts.

Final status of these items: dates, grid, capital, ordering and complete selected
source slice are fixed as above and in the data audit. Historical protocol fees
were not retrieved; zero is an explicit assumption covered by a revenue haircut.
The export has 44 equal consecutive prices (0.0037575% of transitions), possibly
including float-rounding ties; their fee volume is not quantified. Continuous
intra-swap liquidity and the effect of this LP on future flow are not modeled.
Maximum liquidity-share diagnostics use observed swap endpoints, not an exact
intra-swap capacity bound. Accrued-fee quote telemetry values each hour's new
fees at that hour's final price, while actual wealth continuously revalues held
fee tokens at each hourly mark.

Sources: Uniswap V3 whitepaper, Sections 2 and 6;
https://app.uniswap.org/whitepaper-v3.pdf . Standard reset family: Fan et al.,
Sections 3.2 and 4, https://arxiv.org/html/2106.12033v5 . Historical liquidity
and approximation caveats: Urusov et al., Sections 4.3 and 5,
https://arxiv.org/html/2505.15338v2 . The fee-replay simplification above is our
deduction from proportional fee allocation and the reserve equations.
