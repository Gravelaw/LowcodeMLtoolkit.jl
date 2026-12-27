import sys, time, shutil, tempfile, statistics as st, polars as pl, numpy as np
from pathlib import Path
import lowcodeml as lc
from lowcodeml import project, store_files as sf, data

form = sys.argv[1]
project.STORAGE = form
r = np.random.default_rng(0)
n = 700
df = pl.DataFrame(
    {
        "id": range(n),
        **{f"x{i}": r.normal(size=n) for i in range(12)},
        "c": r.choice(["a", "b", "c"], n),
        "y": r.choice(["yes", "no"], n),
    }
)
d = Path(tempfile.mkdtemp())
df.write_csv(d / "t.csv")


def t(name, f, k=8):
    a = []
    for i in range(k):
        s = time.perf_counter()
        f(i)
        a.append((time.perf_counter() - s) * 1000)
    print(
        f"{form:8s}{name:22s} first {a[0]:7.0f}  median {st.median(a[1:]) if k > 1 else 0:7.1f} ms",
        flush=True,
    )


ps = [lc.create(d / f"p{i}", task="classification") for i in range(8)]
t("import csv", lambda i: ps[i].add(d / "t.csv", "t"))
t("roles", lambda i: ps[i].roles("t", y="target"))
t("split", lambda i: ps[i].split("t"))
s = ps[0].store
v = data.view_path(s, "t")
t("write small", lambda i: sf.write(s, df, s.path / "data" / f"z{i}"), 12)
t("scan+collect", lambda i: sf.scan(v).collect(), 12)
t("read", lambda i: sf.read(v), 12)
t("count", lambda i: sf.count(v), 12)
t("select 1 col", lambda i: sf.scan(v).select("x1").collect(), 12)
t("query", lambda i: ps[i].query("select c,avg(x1) from t group by c"))
t("train logistic", lambda i: ps[i].train("logistic"), 4)
t("overview", lambda i: ps[i].overview("t"), 4)
shutil.rmtree(d, ignore_errors=True)
