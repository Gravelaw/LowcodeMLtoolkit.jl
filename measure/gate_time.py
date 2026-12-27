import sys, time, asyncio, tempfile, collections
from pathlib import Path

sys.path.insert(0, "tests")
form = sys.argv[1]
import os

os.environ["ITHAX_ML_HOME"] = tempfile.mkdtemp()
from lowcodeml import project

project.STORAGE = form
import test_gate as g
from lowcodeml import library, reuse

home = Path(tempfile.mkdtemp())
a = time.perf_counter()
p = g.new_home(home)
p.steps("staff", g.FIXES)
made = library.save("fixes", "sent", reuse.fixes_of(p.store, "staff"))
(home / "shared" / "sent.json").write_text(library.as_file("fixes", made["name"])["text"], "utf-8")
library.delete("fixes", "sent")
print(form, "setup", round(time.perf_counter() - a, 1))


async def run(calls):
    client, _ = g.connect(g.server(home).mcp, g.YES)
    out = []
    async with client:
        for t, x in calls:
            s = time.perf_counter()
            r = await client.call_tool(t, x)
            out.append((time.perf_counter() - s, t, bool(r.is_error)))
    return out


async def main():
    for name, calls in (("right", g.RIGHT), ("wrong", g.WRONG)):
        o = await run(calls)
        print(
            form,
            name,
            len(o),
            "calls",
            round(sum(x[0] for x in o), 1),
            "s; slowest:",
            *[f"{t}={s:.1f}" for s, t, _ in sorted(o, reverse=True)[:14]],
        )


asyncio.run(main())
