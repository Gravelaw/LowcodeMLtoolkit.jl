"""Temporary: does a stack give the same digits each time on this computer?"""

import collections, hashlib, json, os, pathlib, platform, subprocess, sys, tempfile, time

sys.path.insert(0, "tests")
import lowcodeml as lc
from test_whole_rows import BOTH, islands

OWN = {"models": ["logistic", "lightgbm"], "lightgbm.n_estimators": 10}


def leaves(x, at=""):
    if isinstance(x, dict):
        for k, v in x.items():
            yield from leaves(v, f"{at}/{k}")
    elif isinstance(x, list):
        for i, v in enumerate(x):
            yield from leaves(v, f"{at}/{i}")
    else:
        yield at, x


def short(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True, default=str).encode()).hexdigest()[:8]


if __name__ == "__main__":
    minutes = float(sys.argv[1])
    print(platform.processor(), os.cpu_count(), flush=True)
    d = pathlib.Path(tempfile.mkdtemp())
    islands().write_csv(d / "shop.csv")
    p = lc.create(d / "demo", task="classification")
    p.add(d / "shop.csv")
    p.types("shop", note="text")
    p.roles("shop", buys="target", id="id", note="feature")
    p.split("shop")
    first, seen, start, i = {}, collections.Counter(), time.time(), 0
    while time.time() - start < 60 * minutes:
        i += 1
        run = p.train("stack", params=OWN, prep=BOTH)
        p.predict(run, "shop", d / "in.csv", output="probability")
        app = hashlib.sha256((d / "in.csv").read_bytes()).hexdigest()[:8]
        out = pathlib.Path(p.export(run, d / f"out{i}", score_table="shop", output="probability")["path"])
        code = (out / "run.py").read_text(encoding="utf-8")
        code += "\n" if False else ""
        mark = 'if plan["score"]:'
        assert mark in code
        code = code.replace(mark, '(HERE / "fitted.json").write_text(json.dumps(fitted, default=str))\n' + mark, 1)
        (out / "run.py").write_text(code, encoding="utf-8")
        done = subprocess.run([sys.executable, "run.py"], cwd=out, capture_output=True, text=True)
        other = hashlib.sha256((out / "predictions.csv").read_bytes()).hexdigest()[:8]
        fitted = json.loads((out / "fitted.json").read_text())
        seen["app", app] += 1
        seen["again", other, "model", short(fitted)] += 1
        if done.returncode:
            print(f"round {i}: returned {done.returncode}", app, other, flush=True)
            theirs = [json.loads(f.read_text(encoding="utf-8")) for f in (d / "demo").rglob("*.json") if run["id"] in str(f) and '"members"' in f.read_text(encoding="utf-8")]
            for model in theirs:
                model = model.get("fitted", model)
                a, b = dict(leaves(model)), dict(leaves(fitted))
                far = [(k, a[k], b[k]) for k in a if k in b and a[k] != b[k]]
                print(len(a), len(b), len(far), str(far)[:3000], flush=True)
        if not first:
            first = fitted
        elif short(first) != short(fitted):
            a, b = dict(leaves(first)), dict(leaves(fitted))
            print(f"round {i}: model differs", [(k, a.get(k), b.get(k)) for k in a if a.get(k) != b.get(k)][:12], flush=True)
    print(i, "rounds", *seen.items(), sep="\n")
