# Tau-reset liquidity study

Uniswap V3 USDC/WETH: fixed ranges, volatility-adaptive ranges and a reset-cost
filter. January–February 2024 train, March validation, April–June final test.

The cost filter did not improve the base-case test result. Net returns were
−19.78% (fixed), −19.69% (adaptive) and −24.19% (adaptive with filter).
See `report/main.pdf` for the assumptions, comparisons and limitations.

## Run

Verified with Python 3.12:

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install --no-deps -r requirements.txt
.venv/bin/python -m pytest -q
.venv/bin/python src/run.py all
```

The pinned requirements include the complete set used by this project.
`--no-deps` deliberately excludes the library's unused optional pipeline dependencies.
This environment supports the backtest, not every optional fractal feature.

`calibrate` and `evaluate` can be run separately instead of `all`. Parameters
are selected using validation only; `results/selected.json` is then fixed for
the test. Results are saved in `results/`. Daily Sharpe uses complete UTC days;
drawdowns use hourly marks. Minor platform rounding can affect the last digits.

The data file is included. To download it again (about 1.45 GB of source rows
are read to regenerate the 20 MB file):

```sh
.venv/bin/python scripts/fetch_data.py
```

Source, license and hashes are in `data/manifest.json`; quality checks are in
`data/audit.json`. The source's completeness against all Ethereum logs is not
independently proven. Protocol fee is assumed zero; fee income is stressed.

## Report

```sh
.venv/bin/python scripts/build_report.py
cd report
tectonic main.tex
```

The five-page report uses plain course-level explanations, black-and-white
plots and 12 pt Times New Roman body text.
Times New Roman must be installed locally for report and plot generation.
`tectonic` is a separate TeX tool. Re-running the experiment updates the
plot; `build_report.py` updates the tables.

The V2 baseline is a counterfactual constant-product pool on the observed V3
price path, with 0.3% fees and compounding. It is not historical V2 performance.
The fixed tau rule is observed hourly and executed with a one-hour delay.
Gas and slippage are scenarios, not reconstructed historical execution costs.

## Checks

`docs/protocol.md` defines the accounting. Data and isolated-environment checks
are summarized in `docs/verification.md`. The project includes 25 tests of
inventory accounting, fee accrual and execution timing.
