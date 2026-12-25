# Product specification

Version 2.0 · 2026-12-24 · Owner: Akshay

This replaces version 1.1, which described a Julia and React application. Requirement ids are kept, so old issues still point to the right place. New requirements start at PR-17.

## 1. Purpose

A local, low-code workbench for tabular data. It must be hard to fool yourself with it: test rows stay locked, uncertainty is shown, and every result can be repeated without the tool.

## 2. Users

| User | What they need |
| --- | --- |
| Data analyst | Open a messy file, summarize it, explain a change, share a report. No model needed. |
| Statistician | Correct tests with effect sizes, intervals, assumption checks, a record of every test, and code. |
| Data scientist | Safe splits, tuning, fair comparison, diagnostics, and an export that runs elsewhere. |
| MLOps engineer | Versioned models, promotion gates, rollback, scoring, serving, drift, lineage. |
| Data engineer | Reliable import, data contracts, idempotent batch jobs, simple stream scoring. |

Version 1.1 left out analysts, MLOps and data engineers. The owner added them, and statistics teams, on 2026-12-24.

## 3. How to read the status

- **Met**: works, and a test or a recorded run shows it.
- **Partly**: a named part is missing or not proven.
- **Not met**: not built or not measured.

No requirement has been accepted on the reference machine yet. "Met" therefore means met on the Linux development machine (4 cores, 15 GB of memory).

## 4. Functional requirements

| Id | Requirement | Status | Evidence and gaps |
| --- | --- | --- | --- |
| PR-01 Project | A project is a folder with a readable `project.toml`. It opens again after a restart. | Met | `tests/test_project.py`, `tests/test_api.py`, `tests/test_ui.py` |
| PR-02 Import | Every row of a CSV, Excel, Parquet, SQLite or DuckDB file is read. The SHA-256 checksum and row count are recorded. Several files can be added in one go, each as a table. Over the workbench's HTTP API, a file must be inside an approved folder. The real path is checked, so a link cannot leave it. The command line and Python have no such limit, because their user already has the rights of a shell. | Met | `tests/test_data.py`; approved folders in `tests/test_api.py`; several files in `tests/test_ui.py` and `tests/test_cli.py` |
| PR-03 Roles and types | Roles are target, id, feature, group, time and ignore. Values that do not fit a new type are listed with their row. The target can never be a feature. | Met | `tests/test_data.py` |
| PR-04 Profile | Count, missing share, unique values, range, mean, quantiles and a histogram or top values, from all rows in scope. Each chart has a table. | Met | `tests/test_data.py`. Every chart in the workbench has a Table link. |
| PR-05 Leakage warnings | Columns that nearly equal the target, ids that go with it, and values found only in the scoring rows are reported with evidence. Nothing is removed automatically. | Met | `tests/test_data.py`; scoring-table check run on Titanic |
| PR-06 Preparation | Imputing, encoding and scaling, and on request outlier limits, power transforms, bins, target averages, products, column selection, PCA, words from text, groups of similar rows and a score for unusual rows. All of it learns from training rows only and is reused unchanged on other rows. One setting lets the training rows decide per column. A preview shows the effect before training, and each run keeps charts of it. | Met | `tests/test_leakage.py` and `tests/test_prep.py` change validation rows and show that the fitted values stay the same. `tests/test_prep.py` compares with SciPy and scikit-learn, and shows that a row never sees its own answer. `tests/test_whole_rows.py` covers groups and unusual rows, down to the export. Browser: `tests/test_ui.py`. Lag and rolling features are not part of this. |
| PR-07 Splits | Random, stratified, group and time splits, fixed by a seed and a checksum. A group never spans two parts. Changed data makes the split stale. | Met | `tests/test_splits.py`, `tests/test_leakage.py` |
| PR-08 Test lock | Test rows are in their own file. Only the final evaluation opens it, and that is recorded first. | Met | `tests/test_leakage.py` deletes the file and trains anyway |
| PR-09 Training | A run records the data checksum, split, settings, seed, versions, time and peak memory. It can be cancelled. Folds and trials run side by side when that pays, with the same results. | Met | `tests/test_training.py`, `tests/test_folds.py`; cancelling in `tests/test_jobs.py` |
| PR-10 Models | Baseline, linear, ridge, quantile and count regression, logistic, random forest, support vector machine, neural network and gradient-boosted trees (LightGBM). XGBoost is an optional extra. A stack combines the models that the user picks and shows the share and the score of each. | Met | `tests/test_training.py`; `tests/test_models.py` compares with scikit-learn and takes each new model through versions, batch, HTTP, stream, drift and the export; browser in `tests/test_ui.py`; `tests/test_multiclass.py` for targets with 3 to 100 classes. XGBoost is tested when it is installed; CI does not install it. |
| PR-11 Tuning | One setting or a grid, of the model and of the preparation. Each trial is scored on validation folds and listed. | Met | `tests/test_training.py`; at most 200 trials. Weak trials can stop after their first fold. In a stack, the mix of models and the settings of each can be tuned (`tests/test_models.py`). `tests/test_whole_rows.py` shows that each trial scores as when it is trained alone. |
| PR-12 Compare | Scores, settings and time side by side, with a corrected interval on the difference. Runs on different splits are not ranked. | Met | `tests/test_training.py` |
| PR-13 Explain | Coefficients or gain, and permutation importance on validation rows. SHAP values that add up to the prediction, for one row or many, for runs, registered models, batch files and the HTTP service. Columns that say much the same are also shuffled together. One column: partial dependence. The target never appears, and locked test rows are not explained. | Met | `tests/test_training.py`; `tests/test_insight.py` compares with the Shapley definition, a tree worked out by hand and scikit-learn. `tests/test_scoring.py` covers batch reasons and `/v1/explain`. Standalone exports and stream scoring give no explanations. For an SVM with curves, a neural network, a stack and a forest with three or more classes the SHAP values are estimated; they add up to the prediction, but the credit of one column is approximate (`tests/test_models.py`). |
| PR-14 Predict and export | A prediction file that matches an example output file: columns, one row per id, no missing ids. | Met | `tests/test_scoring.py` |
| PR-15 Reproducible export | A small Python project that repeats the scores and the prediction file without Ithax-ML. | Met | `tests/test_export.py` runs an export in a clean environment |
| PR-16 Honest states | Loading, empty, error and unsupported states give a reason and a next action. No example data in a real project. | Met | `tests/test_api.py` checks that errors say what to do. Uploading, importing and measuring show the step, the share that is done where it is known, and a way to cancel (`tests/test_ui.py`). The other screens were checked by hand. |
| PR-17 Statistics | Group comparisons, associations and regression with effect size, interval, checks, row counts and code. The method never changes without saying so. | Met | `tests/test_stats.py` compares with published R results |
| PR-18 Test record | Every test is logged and p-values are adjusted within a family (Holm). | Met | `tests/test_stats.py` |
| PR-19 Explain a change | A change in an average is split by segment into mix and rate. The parts add up to the total. | Met | `tests/test_stats.py` |
| PR-20 Model versions | Versions never change. They carry checksums and rows with known answers. Models are not stored as pickle. | Met | `tests/test_registry.py` |
| PR-21 Promotion | Gates must pass or be waived with a reason. Rollback returns to the earlier version. All of it is in the audit log. | Met | `tests/test_registry.py` |
| PR-22 Batch scoring | Complete output or none. The same run key does not repeat work. | Met | `tests/test_scoring.py` |
| PR-23 HTTP service | `/v1/predict`, `/v1/explain`, `/v1/schema`, `/health`, `/metrics`. An API key is required beyond the local computer. | Met | `tests/test_scoring.py` covers the key, the limits and strange requests |
| PR-24 Drift | New rows are compared with the training rows (PSI). Fewer than 1,000 rows give no verdict. | Met | `tests/test_registry.py`; no alert for rows of the same kind in `tests/test_review.py` |
| PR-25 Data contracts | Types, missing share, row counts, unique keys and freshness are checked in one pass. | Met | `tests/test_check.py` |
| PR-26 Stream scoring | JSON lines from a growing file or standard input, in small batches, with the batch scoring code. At least once from a file, best effort from standard input. | Partly | `tests/test_scoring.py` covers resuming, rejects and strange records. Killing the process in the middle of a batch is not tested. No broker is included. |
| PR-27 Lineage | From a prediction file back to model, approval, split and source file. | Met | `tests/test_registry.py` |
| PR-28 Report | Saved findings become one HTML file that opens without the tool. | Met | `tests/test_ui.py` |
| PR-29 SQL | A query over the tables of a project, joins included, shows its rows or becomes a table that remembers the query and its inputs. It sees typed rows after the steps, never the locked test rows, and cannot read files or change anything. | Met | `tests/test_sql.py` tries to get out in 15 ways and compares the checksums of all data files. Browser: `tests/test_ui.py`. 10 million rows by 12 columns: a join with totals in 0.1 s after a first use of 1.7 s, the whole join sorted and saved in 3.1 s with 1.9 GB. |
| PR-30 Clustermaps | Correlations between columns, averages of groups, and SHAP values of rows, ordered so that alike ones sit together. Never from locked test rows. | Met | `tests/test_cluster.py` compares every pair with SciPy, also with missing values. Browser: `tests/test_ui.py`. |
| PR-31 Groups | Similar rows are put into groups, in any project and without a target: k-means or a Gaussian mixture. The number is given, or 2 to 10 are tried. The result shows what sets each group apart, how stable the groups are and whether shuffled data or one cloud without groups gives groups as clear. | Met | `tests/test_patterns.py`; browser in `tests/test_ui.py` |
| PR-32 Unusual rows | Rows are ranked by how unusual they are and a chosen share is flagged, with the columns that make each one stand out: Mahalanobis distance or an isolation forest. | Met | `tests/test_patterns.py` compares the forest with scikit-learn and the distance with SciPy. Rows that lie between two groups are not found by either method. |
| PR-33 Patterns downstream | Groups and unusual rows are stored like runs. Batch, stream and HTTP scoring, versions, gates, drift, lineage, the report and the export work with them. Test rows that were set aside stay out. | Met | `tests/test_patterns.py`. Not for groups: an explanation of one row. Not for either: grids, comparison and the final evaluation, which need a target. |
| PR-34 Forecasting | The next periods of one or many series, with a range around each value. Dates become regular periods, with a stated rule for gaps and repeated rows. The last periods are the locked test and earlier windows the validation. Models: last season, last value, exponential smoothing, ridge and boosted trees on past values and the calendar. Trend, season and autocorrelation can be seen before any model, and a season is only claimed when chance does not explain it. When most periods are empty, a longer one is chosen, or only the values are shown. | Met | `tests/test_forecasting.py`; browser in `tests/test_ui.py`. Past values and the calendar are the only inputs: no prices or promotions, and no ARIMA. |
| PR-35 Forecasts downstream | Tuning, comparison, one final evaluation, importance, report, versions, gates, batch and HTTP scoring, lineage and the export work with forecasts. Drift becomes a check of the accuracy on newer periods. | Met | `tests/test_forecasting.py` runs an export and a registered model. Not for forecasts: stream scoring, reasons per row and output contracts. |
| PR-36 AI assistants | An MCP server lets an assistant such as Claude do the work of the workbench in the same projects. Files come from approved folders only. Opening or unlocking the test rows, changing the live model, removing or replacing a table, and deleting files need the user's yes. Long work can be waited for and stopped. | Met | `tests/test_mcp.py` starts the real program and goes from a file to a live model, and tries each risky action with a no, without an answer and in an app without forms. Needs the `mcp` extra. Not offered: stream scoring, the HTTP service, `.lcml` files and charts as pictures. |
| PR-37 Cleaning without a formula | The Data page finds repeated rows, blanks, stand-ins for "unknown", different spellings and numbers kept as text, and has a form for each common fix. Blanks are drawn, grouped by columns that belong together, and each group says what removing its rows would cost. Models fill blanks by the average, the middle value, the most common value or an estimate from other columns; the app suggests one per column with measured errors, and typing a value comes last. The effect is shown before a fix is saved, and each fix can be removed. The preparation for models is chosen on the same page and kept with the table; it still learns from training rows only. | Met | `tests/test_clean.py`; browser in `tests/test_ui.py`. Tried by the developers only, not yet with a real beginner. |
| PR-38 Disk space | A project shows its size and the files that no table uses any more: removed or replaced imports, old typed copies, old splits and unfinished files. Each shows its size and what the runs that need it would lose. They are deleted only after a yes, and never while a job runs. A table is removed from the side menu or its details, after a question that names what used it. Scores, models, predictions and lineage stay. | Met | `tests/test_space.py`; `tests/test_mcp.py`; browser in `tests/test_ui.py`. Runs, models and exports are not offered for deletion. |
| PR-39 Combine tables | Without SQL, columns of other tables are added to a table, or tables are put under each other. The columns to match on are suggested from names and values. Before saving, the user sees how many rows match, are repeated or stay without a match, and the result for rows that they choose: the first, random ones or those with certain values, 100 to 10,000 of them. A diagram shows the tables as boxes. Several tables of different kinds can be linked to the first one or to each other, by dragging a line between two columns or by choosing both with the mouse, a finger or the keyboard. Several rows for one match can be summarized first. The result remembers its sources and can be updated. | Met | `tests/test_combine.py`; browser in `tests/test_ui.py`; assistants in `tests/test_mcp.py`. Three tables of 7.8 million rows by 12 columns, summarized per player and added to 510 players: shown in 5 s and saved in 3 s. All 23.4 million rows under each other: 9 s. Another sample of a table of 11.2 million rows: 0.3 to 3.6 s. Five tables of different kinds, the largest with 11.2 million rows, linked to 510 players: shown in 1 s and saved in 2 s. No match by nearest time. |
| PR-40 Models in use | The HTTP service, a stream and file scoring can keep a record of what a registered model is asked and answers. Real outcomes are added later from a table, a file or over HTTP. The Deploy page, the command line, Python and assistants then show rows, drift per column and accuracy per day, week or month, with a verdict. A record made on another computer can be brought in. | Met | `tests/test_watch.py` compares the three ways to answer with each other and with a drift check, and tests the range of a score on 200 samples; browser in `tests/test_ui.py`. One request takes about 9 ms with and without the record; a file of 1 million rows takes 8.1 s instead of 3.5 s. No messages are sent on an alert: the command ends with code 5. |
| PR-41 Working with charts | In every chart a pointer, touch or the keys read the values, and a click keeps a value beside its mark. Charts with an axis can be zoomed and moved. Axis ranges and names, logarithmic axes, colours, legend, order, text size and reference lines can be changed, and the picture or its numbers saved. Zooming into a chart that shows a sample loads rows of that area. Charts in the saved report show their values and zoom too. | Met | `tests/test_charts.py` tries every kind of chart in a real browser. Not offered: a histogram with finer bars after a zoom, and charts edited after they were added to the report. |
| PR-42 Scores | The usual scores for every kind of target, forecasts and groups. The user can add their own as costs of mistakes, a formula or a Python function, and train, tune, set the threshold, compare, test and watch by it. Earlier runs get a new score without training again. Models that can learn for a score offer it. Python runs only after the user allowed that exact file on this computer. | Met | `tests/test_scores.py` compares with scikit-learn and covers permission, exports and the service; browser in `tests/test_ui.py`. Not offered: formulas with other columns, other goals inside a stack, and choosing the class with the lowest cost for 3 or more classes |
| PR-43 Target, inputs and test rows in one place | One dialog on the Data page asks what to predict, which columns to learn from and how many test rows to set aside. It works with hundreds of columns: search, families of numbered columns, and actions on many columns at once. It guesses likely targets from names only and says so, says why a column cannot be predicted, points out inputs that may give the answer away or hold nothing, and asks which whole numbers are codes. | Met | `tests/test_data.py` for the guesses; browser with 60 columns in `tests/test_ui.py`. Tried by hand with 295 columns. Not yet tried by a real beginner. |

## 5. Quality requirements

Reference machine: 16 GB of memory, 8 cores, SSD, no GPU, Windows 11 or Ubuntu 24.04. **Nothing has been measured on it yet.** The numbers below come from the development machine, which has fewer cores. Repeat them with `uv run scripts/benchmark.py`.

| Id | Target | Status | Measured |
| --- | --- | --- | --- |
| NFR-01 Data size | 1 GB file, or 10 million rows by 50 columns | Partly | 10 million by 50 as Parquet (1.19 GB): import, profile, split, logistic regression and LightGBM all finish. The default of 5 folds is not measured at this size. |
| NFR-02 Import speed | 1 GB CSV in 60 s | Met | A 0.92 GB CSV of 2.5 million rows in 19 s. The 10 million rows as Parquet: 3 s. |
| NFR-03 Profile speed | 10 million by 50 in 60 s | Met | 24 s. The first look at a table measures it; later looks read what was found. |
| NFR-04 Interaction | Preview, role change and chart in 2 s on 10,000 rows | Met | 10,000 rows by 24 columns: preview, role change and first chart under 0.1 s each |
| NFR-05 Cold start | Usable in 30 s | Met | 2.1 s from the command to a usable page, from an installed package |
| NFR-06 Training speed | Logistic regression, 10 million by 50, in 5 minutes | Met | 82 s for 2 folds and the refit. LightGBM with 100 trees: 314 s with 3 of the 4 cores, 258 s with all. |
| NFR-07 Reproducibility | Identical output for the same package versions, operating system and processor type. Elsewhere, scores within 1e-9. | Partly | Same machine: identical, also with another number of threads or workers (`tests/test_folds.py`). Across machines: not tried. |
| NFR-08 Memory | At most 12 GB for the NFR-01 work, and a clear message before the system stops the process | Partly | Peak memory: import 0.9 GB, profile 1.0 GB, split 1.1 GB, logistic regression 7.4 GB, LightGBM 6.7 GB. Workers start only when the free memory allows it. The limit for background jobs counts them and is tested (`tests/test_jobs.py`). The command line has no limit. |
| NFR-09 Offline | No network after install, no telemetry | Met | No code opens an outside connection. An AI assistant that the user connects sends the results it reads to its own provider; the setup says so. |
| NFR-10 Accessibility | Keyboard only, WCAG 2.1 AA contrast, tables for charts | Partly | axe finds no WCAG 2.1 A or AA violation on the pages, light and dark, at the width of a laptop. On a phone, charts that move sideways cannot be reached with the keyboard yet. No full keyboard-only or screen reader run yet. |
| NFR-11 Pinned dependencies | Builds use the versions in `uv.lock` | Met | CI runs `uv sync --locked`. CI keeps a download cache, so an unchanged lock file normally downloads nothing. |

**GPU.** XGBoost can train on an NVIDIA GPU. The tool runs a small real fit first and records the device that was used, or the reason for using the CPU. The CPU path is tested by CI. Real fits on a GPU were timed once on Windows 11, with a GeForce RTX 5080 Laptop and a Core Ultra 9 285H (16 cores), 15 inputs, 5 folds and the refit, in seconds: 4.4 on the CPU and 5.5 on the GPU for 50,000 rows, 6.7 and 7.2 for 150,000, 14.9 and 10.4 for 500,000, 67 and 23 for 3 million. From 50,000 rows the log loss differs by less than 0.001. `device: auto` therefore takes the GPU from 100,000 rows to learn from. No test covers a real GPU.

**Windows.** CI runs the whole test suite, with one walk through the browser, on Windows and Linux. On the computer named above, 3 million rows by 16 columns take 1.9 s to import, 1.0 s to profile and 1.0 s to split. Memory has only been measured on Linux.

## 6. Architecture rules

- One Python package and one engine. The command line, the Python API, the HTTP API, the MCP server and the browser only call it.
- `portable.py` holds all calculations of a run, imports nothing from the package and is copied into every run and export. `portable_forecast.py` does the same for forecasts and uses only `portable.py`.
- Heavy work from the browser runs in its own process, so it can be cancelled and limited.
- SQL runs in DuckDB, inside the process. Only the parsed forms on a short list are run, with file access off except for the tables in the query.
- `project.toml` is the only file that changes by editing. A change made on an old revision is refused.
- The workbench listens on 127.0.0.1 only. Each call needs a random token, the exact host name and no foreign origin. The browser cannot add approved folders or write Python code. It can allow `steps.py` or `metrics.py` only by naming the exact file that was shown. Neither runs before that (`tests/test_own_code.py`).
- The MCP server uses standard input and output, never a port. What needs the user's yes is asked by the server, not left to the assistant.
- The CPU is always enough. A GPU is an option.

## 7. Not planned

Cloud service, accounts and roles, Kubernetes, a hosted broker, an extension store, a drag-and-drop pipeline canvas, rows with several labels at once, custom GPU kernels.

Possible later: data larger than memory, export to MLflow, an installer for Windows, a Kafka source.

## 8. Acceptance

The rewrite is accepted when Titanic and House Prices run end to end in the workbench, with no code typed, on the reference machine, within the targets above. Status: on the development machine, Titanic runs from import to predictions, drift check and report in the workbench, and House Prices runs from import to two compared models. The reference machine is open.
