import subprocess, sys, time, statistics as st

for code in (
    "pass",
    "import numpy",
    "import polars",
    "import duckdb",
    "import lowcodeml",
    "import lowcodeml.actions",
    "import scipy.stats",
    "import sklearn.ensemble",
):
    took = []
    for _ in range(6):
        s = time.perf_counter()
        subprocess.run([sys.executable, "-P", "-c", code], check=True)
        took.append((time.perf_counter() - s) * 1000)
    print(f"{code:30s} first {took[0]:6.0f} ms, then {st.median(took[1:]):6.0f} ms", flush=True)
