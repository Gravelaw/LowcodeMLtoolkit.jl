"""Measure the speed and memory targets of the spec on made-up data and write the results to a file.

    uv run scripts/benchmark.py --rows 10000000 --folder /tmp/bench --out results.json

Each measurement runs in its own process, so peak memory is not mixed between them.
"""

import argparse
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import polars as pl

NUMBERS, LABELS = 44, 4  # plus id and target: 50 columns


def make_data(path: Path, rows: int, block: int = 500_000) -> None:
    """Write one Parquet file block by block. The target depends on a few columns plus noise."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    writer, rng = None, np.random.default_rng(0)
    for start in range(0, rows, block):
        n = min(block, rows - start)
        x = rng.normal(size=(NUMBERS, n))
        signal = x[0] - 0.5 * x[1] + 0.3 * x[2] * x[3]
        frame = pl.DataFrame(
            {
                "id": np.arange(start, start + n),
                **{f"x{i}": pl.Series(x[i]).round(4) for i in range(NUMBERS)},
                **{
                    f"c{i}": pl.Series(rng.integers(0, 12, n)).cast(pl.String) + "_label"
                    for i in range(LABELS)
                },
                "y": (signal + rng.logistic(size=n) > 0).astype(np.int8),
            }
        )
        table = pa.table({c: frame[c].to_arrow() for c in frame.columns})
        table = table.cast(
            pa.schema(
                [
                    (
                        f.name,
                        pa.string()
                        if pa.types.is_large_string(f.type) or str(f.type) == "string_view"
                        else f.type,
                    )
                    for f in table.schema
                ]
            )
        )
        writer = writer or pq.ParquetWriter(path, table.schema)
        writer.write_table(table)
    writer.close()


def step(name: str, project: str, source: str) -> dict:
    """One measured step, in this process."""
    import lowcodeml as lc
    from lowcodeml.training import PeakMemory

    with PeakMemory() as memory:
        clock = time.perf_counter()
        if name == "import":
            p = lc.create(project, task="classification")
            result = p.add(source, "t")
            detail = {
                "rows": result["rows"],
                "columns": len(result["columns"]),
                "bytes": result["source"]["bytes"],
            }
        else:
            p = lc.Project(project)
            if name == "profile":
                detail = {"columns": len(p.profile("t")["columns"])}
            elif name == "split":
                p.roles("t", y="target", id="id")
                detail = p.split("t", folds=2, test_size=0.1)["rows"]
            else:
                run = p.train(
                    name.removeprefix("train "), params={"n_estimators": 100} if "lightgbm" in name else {}
                )
                detail = {"log_loss": run["summary"]["log_loss"]["mean"]}
        seconds = time.perf_counter() - clock
    return {
        "step": name,
        "seconds": round(seconds, 1),
        "peak_memory_gb": round(memory.peak / 2**30, 2),
        **detail,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=1_000_000)
    parser.add_argument("--folder", default="benchmark-data")
    parser.add_argument("--out", default="benchmark.json")
    parser.add_argument("--csv", action="store_true", help="import a CSV file instead of Parquet")
    parser.add_argument("--steps", default="import,profile,split,train logistic,train lightgbm")
    parser.add_argument("--one", nargs=3, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.one:
        print(json.dumps(step(*args.one)))
        return
    folder = Path(args.folder)
    folder.mkdir(parents=True, exist_ok=True)
    source = folder / f"data-{args.rows}.parquet"
    if not source.exists():
        make_data(source, args.rows)
    if args.csv:
        text = source.with_suffix(".csv")
        if not text.exists():
            pl.scan_parquet(source).sink_csv(text)
        source = text
    project = str(folder / f"project-{int(time.time())}")
    results = []
    for name in args.steps.split(","):
        done = subprocess.run(
            [sys.executable, __file__, "--one", name, project, str(source)], capture_output=True, text=True
        )
        if done.returncode:
            results.append({"step": name, "failed": done.stderr.strip().splitlines()[-1:]})
        else:
            results.append(json.loads(done.stdout.splitlines()[-1]))
        print(results[-1], flush=True)
        report = {
            "rows": args.rows,
            "file_gb": round(source.stat().st_size / 1e9, 2),
            "format": source.suffix,
            "cores": os.cpu_count(),
            "platform": platform.platform(),
            "results": results,
        }
        Path(args.out).write_text(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
