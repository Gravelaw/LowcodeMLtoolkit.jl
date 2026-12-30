"""Temporary: in which step do the digits differ? Fresh processes of an exported stack, each step noted."""

import collections, hashlib, json, os, pathlib, platform, subprocess, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor

SPY = '''
import hashlib as _h, collections as _c
_np = pipeline.np
_log = []
_old = pipeline._fit_pattern
def _s(a): return _h.sha256(_np.ascontiguousarray(a).tobytes()).hexdigest()[:6]
def _steps(x):
    from sklearn.covariance import LedoitWolf, empirical_covariance, ledoit_wolf_shrinkage
    x = x.astype(_np.float64); o = {"x": _s(x)}
    m = x.mean(axis=0); o["mean"] = _s(m); c = x - m; q = c**2; o["sq"] = _s(q)
    o["dot"] = _s(_np.dot(c.T, c)); o["dotq"] = _s(q.T @ q); o["emp"] = _s(empirical_covariance(x))
    o["shrink"] = float(ledoit_wolf_shrinkage(x)).hex()
    f = LedoitWolf().fit(x).covariance_; o["cov"] = _s(f)
    l = _np.linalg.cholesky(f); o["chol"] = _s(l); o["inv"] = _s(_np.linalg.inv(l))
    o["at"] = x.ctypes.data % 64
    return o
def _spy(name, params, x, *a, **k):
    if name != "distance": return _old(name, params, x, *a, **k)
    from threadpoolctl import threadpool_limits, threadpool_info
    before = [i["num_threads"] for i in threadpool_info()]
    out = _old(name, params, x, *a, **k)
    with threadpool_limits(1):
        steps = [_steps(x) for _ in range(3)]
    _log.append({"before": before, "real": _s(_np.array(out["whiten"])), "steps": steps})
    return out
pipeline._fit_pattern = _spy
'''


def main(minutes):
    sys.path.insert(0, "tests")
    import lowcodeml as lc
    from test_whole_rows import BOTH, islands

    print(platform.processor(), os.cpu_count(), flush=True)
    d = pathlib.Path(tempfile.mkdtemp())
    islands().write_csv(d / "shop.csv")
    p = lc.create(d / "demo", task="classification")
    p.add(d / "shop.csv")
    p.types("shop", note="text")
    p.roles("shop", buys="target", id="id", note="feature")
    p.split("shop")
    run = p.train("stack", params={"models": ["logistic", "lightgbm"], "lightgbm.n_estimators": 10}, prep=BOTH)
    out = pathlib.Path(p.export(run, d / "out", score_table="shop", output="probability")["path"])
    code = (out / "run.py").read_text(encoding="utf-8")
    code = code.replace("import portable as pipeline  # noqa: E402\n", "import portable as pipeline  # noqa: E402\n" + SPY, 1)
    code = code.replace("if problems:\n", 'print("LOG" + json.dumps(_log))\nif problems:\n', 1)
    assert "_spy" in code and "LOG" in code
    (out / "run.py").write_text(code, encoding="utf-8")
    end = time.time() + 60 * minutes
    seen = collections.defaultdict(collections.Counter)
    whole = {}

    def one(n):
        import shutil

        own = d / f"copy{n}"
        shutil.copytree(out, own)
        env = {**os.environ}
        if n == 1:
            env["POLARS_MAX_THREADS"] = "1"
        while time.time() < end:
            done = subprocess.run([sys.executable, "run.py"], cwd=own, capture_output=True, text=True, env=env)
            line = next((x for x in done.stdout.splitlines() if x.startswith("LOG")), None)
            if line is None:
                print(done.stdout[-500:], done.stderr[-1500:], flush=True)
                return
            log = json.loads(line[3:])
            seen[n]["bad" if done.returncode else "good"] += 1
            for i, call in enumerate(log):
                key = json.dumps([{k: v for k, v in s.items() if k != "at"} for s in call["steps"]] + [call["real"]])
                usual = whole.setdefault(i, (key, call))
                if key != usual[0]:
                    print("DIFF process", n, "call", i, "of", len(log), "returned", done.returncode, "\n usual", usual[1], "\n now  ", call, flush=True)

    with ThreadPoolExecutor(3) as pool:
        list(pool.map(one, range(3)))
    print("ALL", {k: dict(v) for k, v in seen.items()}, "calls", len(whole))


if __name__ == "__main__":
    main(float(sys.argv[1]))
