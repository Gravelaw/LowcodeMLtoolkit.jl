# Install

You need Windows, Linux or a Mac, about 1 GB of free disk space, and [uv](https://docs.astral.sh/uv/getting-started/installation/), a small program that installs Python programs and brings Python along.

## Install and open

Type these commands in a terminal, a window for typed commands. On Windows, open Start and type *PowerShell*. On a Mac, open *Terminal*. Make a folder for your projects and go there:

```
mkdir my-projects
cd my-projects
```

Then install the app and open it:

```
uv tool install ithax-ml
ithax-ml ui
```

The second command opens the workbench in your browser. It shows the projects in the folder you are in, and new ones are made there. Closing the browser tab doesn't stop the app; press Ctrl+C in the terminal for that.

If the terminal doesn't know `ithax-ml`, run `uv tool update-shell` and open a new terminal.

## What your system also needs

**Windows.** Some models need the [Visual C++ Redistributable](https://aka.ms/vs/17/release/vc_redist.x64.exe). Most computers have it, and the app tells you if yours doesn't. Windows on ARM is not supported yet.

**Mac.** Boosted trees (LightGBM and XGBoost) and forests need one library: `brew install libomp`. The app is new on Macs and has had less use there than on Windows and Linux.

**Linux.** Desktop systems have what is needed. A very small server or container may lack the package `libgomp1`.

## Optional parts

| Install | For |
| --- | --- |
| `uv tool install "ithax-ml[mcp]"` | [AI assistants](../assistants.md) that work with your projects |
| `uv tool install "ithax-ml[postgres]"` | Tables from [PostgreSQL or TimescaleDB](../data/databases.md), and passwords in the password store of your system |
| `uv tool install "ithax-ml[oracle]"`, `"ithax-ml[delta]"` | Tables from [Oracle](../data/databases.md#oracle) and [Delta Lake](../data/databases.md#delta-lake) |
| `uv tool install "ithax-ml[catboost]"` | [CatBoost models](../model/train.md#pick-a-model). Needs about 410 MB more on Windows, 350 MB on Linux and 160 MB on a Mac |
| `uv tool install "ithax-ml[pyod]"` | [More ways to find unusual rows](../explore/groups.md#more-methods-with-pyod). Needs 60 to 85 MB more |
| `uv tool install --torch-backend auto "ithax-ml[networks]"` | [Neural networks that you draw](../model/networks.md) |

Close the app first. Name several at once, such as `"ithax-ml[mcp,networks]"`: installing again replaces the choice from before. Where a part is missing, the app shows the command for your computer, with the parts you already have.

XGBoost comes with the app. The older name `ithax-ml[gpu]` still works and adds nothing.

## Use it as a Python library

```
uv add ithax-ml
```

or `pip install ithax-ml`, with Python 3.11 or newer. Then write `import ithax_ml as ix`. The [Python reference](../reference/python.md) lists everything a project can do.

## Update

```
uv tool upgrade ithax-ml
```

A project made with one version opens in every later one. It may not open in an earlier one, and the app then says so. The [changelog](../changelog.md) says what is new, and what is worth doing again.

## Remove

`uv tool uninstall ithax-ml` removes the program. Your projects are ordinary folders and stay where they are until you delete them.
