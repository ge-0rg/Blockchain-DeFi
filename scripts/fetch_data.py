"""Download a dated slice of the public FairOnChain swap CSV."""

import argparse
import csv
import gzip
import hashlib
import io
import json
import time
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

BASE = "https://files.deepmining.ch"
SOURCE = BASE + "/api/raw/ethereum/prices/eth_usdc_uniswap_v3_005.csv"
POOL = "0x88e6a0c2ddd26feeb64f039a2c41296fcb3f5640"
FIELDS = [
    "timestamp", "block_number", "transaction_index", "log_index",
    "price_quote_per_base", "pool_liquidity",
]


class Source:
    def __init__(self):
        request = urllib.request.Request(
            BASE + "/api/login", data=b"{}",
            headers={"Content-Type": "application/json", "User-Agent": "curl/8.7.1"}, method="POST",
        )
        self.token = urllib.request.urlopen(request, timeout=60).read().decode().strip('"')
        data, headers = self.read(0, 65535)
        self.size = int(headers["Content-Range"].rsplit("/", 1)[1])
        self.modified = headers.get("Last-Modified")
        self.header = data.split(b"\n", 1)[0].decode().strip()
        self.header_end = len(data.split(b"\n", 1)[0]) + 1

    def read(self, start, end):
        request = urllib.request.Request(SOURCE, headers={
            "X-Auth": self.token, "Range": f"bytes={start}-{end}", "User-Agent": "curl/8.7.1",
        })
        for attempt in range(4):
            try:
                with urllib.request.urlopen(request, timeout=120) as response:
                    if response.status != 206:
                        raise RuntimeError("The source must support HTTP byte ranges")
                    return response.read(), response.headers
            except Exception:
                if attempt == 3:
                    raise
                time.sleep(2 ** attempt)

    def boundary(self, target):
        low, high = self.header_end, self.size
        while high - low > 65536:
            middle = (low + high) // 2
            sample, _ = self.read(middle, min(middle + 8191, self.size - 1))
            skip = sample.index(b"\n") + 1
            line = sample[skip:].split(b"\n", 1)[0]
            location = middle + skip
            stamp = line.split(b",", 1)[0].decode()
            if stamp < target:
                low = location + len(line) + 1
            else:
                high = min(high, location)
        begin = max(self.header_end, low - 65536)
        sample, _ = self.read(begin, min(high + 65536, self.size - 1))
        skip = 0 if begin == self.header_end else sample.index(b"\n") + 1
        for line in sample[skip:].splitlines(keepends=True):
            if line.split(b",", 1)[0].decode() >= target:
                return begin + skip
            skip += len(line)
        raise RuntimeError("Could not locate date boundary")


def download(start, end, output):
    source = Source()
    first, last = source.boundary(start), source.boundary(end)
    print(f"Range {first}:{last}, {(last-first)/1e6:.1f} MB", flush=True)
    output.mkdir(parents=True, exist_ok=True)
    destination = output / "swaps.csv.gz"
    raw_hash = hashlib.sha256()
    pending = b""
    count = 0
    previous = None
    previous_values = None
    previous_price = None
    duplicates = 0
    first_stamp = last_stamp = None
    quality = {}
    monthly_rows, hours = Counter(), Counter()
    price_min, price_max = float("inf"), 0.0
    max_price_error = 0.0
    zero_amount_swaps = direction_mismatches = 0
    columns = source.header.split(",")
    with destination.open("wb") as raw_output:
        with gzip.GzipFile(fileobj=raw_output, filename="", mode="wb", mtime=0) as compressed:
            with io.TextIOWrapper(compressed, encoding="utf-8", newline="") as text:
                writer = csv.DictWriter(text, fieldnames=FIELDS)
                writer.writeheader()
                position = first
                while position < last:
                    data, headers = source.read(position, min(position + 8*1024*1024 - 1, last - 1))
                    if int(headers["Content-Range"].rsplit("/", 1)[1]) != source.size:
                        raise RuntimeError("Source size changed during download")
                    raw_hash.update(data)
                    position += len(data)
                    complete = pending + data
                    lines = complete.split(b"\n")
                    pending = lines.pop()
                    for values in csv.reader(line.decode() for line in lines if line):
                        row = dict(zip(columns, values))
                        if row["pool_address"].lower() != POOL:
                            raise ValueError("Unexpected pool")
                        if row["token0_decimals"] != "6" or row["token1_decimals"] != "18" or row["pool_fee_tier"] != "500":
                            raise ValueError("Unexpected token metadata")
                        key = tuple(int(row[n]) for n in ("block_number", "transaction_index", "log_index"))
                        if previous is not None and key < previous:
                            raise ValueError("Swap stream is not ordered")
                        if key == previous:
                            if values != previous_values:
                                raise ValueError("Conflicting duplicate event key")
                            duplicates += 1
                            continue
                        previous = key
                        previous_values = values
                        if not start <= row["timestamp"] < end:
                            raise ValueError("Date boundary error")
                        price = float(row["price_usdc_per_eth"])
                        liquidity = int(row["liquidity"])
                        if price <= 0 or liquidity <= 0:
                            raise ValueError("Non-positive price or active liquidity")
                        from_sqrt = 1e12 / (int(row["sqrt_price_x96"]) / 2**96)**2
                        max_price_error = max(max_price_error, abs(price / from_sqrt - 1))
                        amount0, amount1 = int(row["amount0_raw"]), int(row["amount1_raw"])
                        zero_amount_swaps += int(amount0 == 0 or amount1 == 0)
                        if previous_price is not None:
                            direction_mismatches += int(
                                (price > previous_price and amount0 < 0)
                                or (price < previous_price and amount1 < 0)
                            )
                        previous_price = price
                        monthly_rows[row["timestamp"][:7]] += 1
                        hours[row["timestamp"][:13]] += 1
                        price_min, price_max = min(price_min, price), max(price_max, price)
                        writer.writerow({
                            "timestamp": row["timestamp"],
                            "block_number": row["block_number"],
                            "transaction_index": row["transaction_index"],
                            "log_index": row["log_index"],
                            "price_quote_per_base": format(price, ".17g"),
                            "pool_liquidity": row["liquidity"],
                        })
                        quality[row["quality_flags"]] = quality.get(row["quality_flags"], 0) + 1
                        first_stamp = first_stamp or row["timestamp"]
                        last_stamp = row["timestamp"]
                        count += 1
                    print(f"{position-first:,}/{last-first:,} bytes; {count:,} swaps", flush=True)
                if pending.strip():
                    raise ValueError("Final swap line was incomplete")
    manifest = {
        "source": SOURCE,
        "documentation": "https://fair.deepmining.ch/ethereum",
        "schema_documentation": "https://github.com/DeepMining-Lab/Open_Price_Infra/blob/main/eth/README.md",
        "license": "CC-BY-SA-4.0",
        "citation": "Tovanich et al., FairOnChain, BCCA 2025, doi:10.1109/BCCA66705.2025.11229695",
        "retrieved_utc": datetime.now(timezone.utc).isoformat(),
        "source_last_modified": source.modified,
        "source_size_bytes": source.size, "source_byte_range": [first, last-1],
        "source_slice_sha256": raw_hash.hexdigest(),
        "file": destination.name,
        "file_sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
        "file_size_bytes": destination.stat().st_size, "columns": FIELDS,
        "requested_start_inclusive": start, "requested_end_exclusive": end,
        "first_swap": first_stamp, "last_swap": last_stamp,
        "rows": count, "duplicate_rows_removed": duplicates,
        "quality_flags": quality,
        "chain": "Ethereum mainnet", "chain_id": 1,
        "pool": POOL, "fee_tier": 0.0005, "tick_spacing": 10,
        "token0": {"symbol": "USDC", "decimals": 6, "address": "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48"},
        "token1": {"symbol": "WETH", "decimals": 18, "address": "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2"},
        "price_convention": "USDC per WETH; opposite to raw token1/token0 V3 tick",
        "processing": "Select complete consecutive time slice; preserve exact event order and raw active liquidity; represent source price as 17-digit float; remove exact adjacent duplicate event keys; retain only six columns needed for replay. No sampling or price interpolation.",
        "limitations": "Third-party on-chain extraction; completeness is not independently proved against all Ethereum logs. No mint/burn events or intra-swap tick crossing states are supplied.",
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    expected_hours = int((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() // 3600)
    audit = {
        "rows": count, "monthly_rows": dict(sorted(monthly_rows.items())),
        "observed_hours": len(hours), "expected_hours": expected_hours,
        "empty_hours": expected_hours - len(hours),
        "min_swaps_per_observed_hour": min(hours.values()),
        "max_swaps_per_hour": max(hours.values()), "event_order_errors": 0,
        "price_min_usdc_per_weth": price_min, "price_max_usdc_per_weth": price_max,
        "max_relative_price_error_vs_sqrt_price_x96": max_price_error,
        "zero_amount_swaps": zero_amount_swaps,
        "swap_direction_price_mismatches": direction_mismatches,
        "checks": "All source rows retained after documented duplicate removal; price independently inverted from exact sqrtPriceX96 before dropping unused columns; complete source event order checked; no sampled swaps or interpolated prices.",
        "limitations": "Completeness of the upstream Ethereum extraction was not independently established. Event order checks and dense time coverage do not prove source completeness.",
    }
    (output / "audit.json").write_text(json.dumps(audit, indent=2) + "\n")
    print(f"Saved {count:,} swaps: {first_stamp} to {last_stamp}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", default="2024-01-01 00:00:00+00:00")
    parser.add_argument("--end", default="2024-07-01 00:00:00+00:00")
    parser.add_argument("--output", type=Path, default=Path("data"))
    args = parser.parse_args()
    download(args.start, args.end, args.output)
