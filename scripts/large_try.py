"""Temporary: import a large made-up table and a file with "none", in the version that is installed."""

import json, os, platform, shutil, sys, time
from pathlib import Path


def make(path, rows):
    import numpy as np, polars as pl

    rng, part = np.random.default_rng(1), 500_000
    with open(path, "wb") as out:
        for first in range(0, rows, part):
            n = min(part, rows - first)
            a = {"id": np.arange(first, first + n)}
            a |= {f"value_{i}": (rng.normal(50, 12, n)).round(3) for i in range(30)}
            a |= {f"count_{i}": rng.integers(0, 1000, n) for i in range(9)}
            a |= {f"label_{i}": np.array(["Oslo", "Rome", "Lima", "Kyoto", "Accra"])[rng.integers(0, 5, n)] for i in range(5)}
            a["code"] = np.char.add("A", rng.integers(10_000, 18_000, n).astype(str))
            df = pl.DataFrame(a).with_columns(
                *(
                    (pl.lit("2024-01-01").str.to_date() + pl.duration(days=pl.Series(rng.integers(0, 700, n)))).alias(f"day_{i}")
                    for i in range(3)
                ),
                left=pl.when(pl.col("value_0") + pl.Series(rng.normal(0, 12, n)) > 60).then(pl.lit("yes")).otherwise(pl.lit("no")),
            )
            assert df.width == 49 + 0 or df.width == 50, df.width
            out.write(df.write_csv(include_header=first == 0).encode())
    print("file", rows, "rows", df.width, "columns", round(path.stat().st_size / 1e9, 2), "GB", flush=True)


def timed(out, what, work):
    start = time.perf_counter()
    try:
        found = work()
    except Exception as error:
        out[what] = f"{type(error).__name__}: {str(error)[:300]}"
        return None
    out[what] = round(time.perf_counter() - start, 1)
    return found


def run(folder, csv, words):
    from importlib.metadata import version

    import lowcodeml as lc
    import psutil

    out = {"version": version("ithax-ml")}
    p = lc.create(folder, task="classification")
    timed(out, "none_file", lambda: p.add(words))
    if isinstance(out["none_file"], float):
        got = p.query("select * from words order by id")
        out["none_rows"] = [got.height, got.null_count().row(0), got["note"].to_list()[:3]]
    added = timed(out, "import", lambda: p.add(csv, name="big"))
    if added is not None:
        out["stored_gb"] = round(sum(f.stat().st_size for f in Path(folder).rglob("*") if f.is_file()) / 1e9, 2)
        ask = "select label_0, count(*) as n, avg(value_0) as v from big group by 1 order by 1"
        out["rows"] = int(timed(out, "query", lambda: p.query(ask))["n"].sum())
        timed(out, "query_again", lambda: p.query(ask))
        timed(out, "overview", lambda: p.overview("big", understand="left"))
    mine = psutil.Process().memory_info()
    out["peak_gb"] = round(getattr(mine, "peak_wset", 0) / 1e9, 1)
    print("RESULT", json.dumps(out), flush=True)


if __name__ == "__main__":
    base = Path(sys.argv[1])
    if sys.argv[2] == "make":
        import psutil

        base.mkdir(exist_ok=True)
        print(platform.processor(), os.cpu_count(), round(psutil.virtual_memory().total / 1e9, 1), "GB", shutil.disk_usage(base).free // 10**9, "GB free")
        make(base / "big.csv", int(sys.argv[3]))
        lines = ["id,note,reason,other,amount"] + [f"{i},{'none' if i % 3 == 0 else 'pain'},{'none' if i % 2 else 'cold'},{'None' if i % 5 == 0 else 'x'},{i / 7:.2f}" for i in range(300)]
        (base / "words.csv").write_text("\n".join(lines) + "\n")
    else:
        folder = base / sys.argv[2]
        run(folder, base / "big.csv", base / "words.csv")
        shutil.rmtree(folder, ignore_errors=True)
