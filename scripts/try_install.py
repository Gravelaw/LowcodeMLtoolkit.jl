"""Try an installed app as a new user would: practice project, target, split, two boosted models, and the browser page.

    python scripts/try_install.py            # the command `ithax-ml` must be on the path

It uses only the standard library, because it runs outside the environment of the app.
"""

import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path


def run(*words: str, folder: Path) -> str:
    print("ithax-ml", *words, flush=True)
    done = subprocess.run([APP, *words], cwd=folder, capture_output=True, encoding="utf-8", errors="replace")
    if done.returncode:
        sys.exit(f"exit code {done.returncode}\n{done.stdout}\n{done.stderr}")
    return done.stdout


def open_page(folder: Path) -> None:
    print("ithax-ml ui", flush=True)
    words = [APP, "ui", str(folder), "--no-browser"]
    with subprocess.Popen(
        words, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8"
    ) as server:
        try:
            said = ""
            for line in server.stdout:
                said += line
                if found := re.search(r"http://\S+", line):
                    page = urllib.request.urlopen(found[0], timeout=30).read().decode()
                    if "Ithax-ML" not in page:
                        sys.exit(f"The page is not the workbench:\n{page[:500]}")
                    return
            sys.exit(f"The workbench gave no address:\n{said}")
        finally:
            server.terminate()


APP = shutil.which("ithax-ml") or sys.exit("The command ithax-ml is not on the path.")

if __name__ == "__main__":
    # On Windows the workbench may hold a file for a moment after it was stopped.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as name:
        work = Path(name)
        print("version", run("--version", folder=work).strip())
        run("practice", folder=work)
        project = work / "practice"
        run("roles", "customers", "left=target", "customer_id=id", "closing_fee=ignore", folder=project)
        run("split", "customers", folder=project)
        for model in ("lightgbm", "xgboost"):
            print(run("train", model, folder=project))
        open_page(work)
    print("The installed app works.")
