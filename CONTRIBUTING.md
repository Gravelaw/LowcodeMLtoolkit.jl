# Contributing

## Set up

```
uv sync
uv run ithax-ml --version
```

## Before you push

```
uv run ruff check
uv run pytest
```

CI runs the same two commands. A pull request is tested on Linux with Python 3.13 and on Windows with 3.11. The tests on Windows keep their tables as DuckDB files, as new projects do, and those on Linux as Parquet files (`ITHAX_TEST_STORAGE`). Each system shares the tests out over eight computers, and a part that takes longer than 60 minutes is stopped. After the merge, main is tested on both systems with both versions; a failure there is repaired at once. When a pull request changes only files in `docs/` or Markdown files at the top, one short job runs instead: it builds the package, which reads the README, and runs `tests/test_design.py`. A test that reads a document belongs in that job, in `.github/workflows/ci.yml`. The check `all checks` gives the result of either way under one name, and is the one to require on GitHub.

## Rules that protect the results

- **`portable.py`, `portable_forecast.py`, `portable_network.py` and `portable_sources.py` import nothing else from lowcodeml.** They are copied into the runs and exports that need them. A change there must keep old exports meaningful, because each run keeps its own copy.
- **Nothing before the final evaluation may open the stored test rows (`test.duckdb` or `test.parquet`).** `tests/test_leakage.py` proves this by deleting the file.
- **Preparation learns from training rows only.** Table steps learn nothing from the data. `fill` with an average is the one exception, and only a project without models may use it.
- **SQL only reads.** Every query goes through `sql._check`. Add to its lists only what cannot write a file, open one or run hidden SQL.
- **An assistant never says yes for the user.** An MCP tool that cannot be undone asks through `ask`, and gets no argument that skips it. A new action for the workbench usually needs a tool too.
- **No pickle.** Models are JSON or booster text.
- **Numbers come from a computation.** Never write a placeholder score. Never show example data in a real project.
- **Statistics come from SciPy or statsmodels.** Test new ones against published reference values.
- **Do not weaken a test to make it pass.**

## Names

The app is **Ithax-ML**, its command and its name on PyPI are `ithax-ml`. The code is still in the package `lowcodeml`, and `ithax_ml` only passes its names on: saved scripts and connected assistants start it by the old name. Write the new name in everything a user reads.

## Pages and dialogs

In short: nothing typed is lost, nothing jumps, one main action, plain words first.

How a screen looks is decided by the design system, which the owner keeps outside this repository together with the specification and the decisions. What the code needs of it is here:

- `ui/tokens.css` is the only style sheet with colours, text sizes, distances, corners and shadows. The others use its names, and `tests/test_design.py` checks it.
- Use a part that exists. A new part needs an example, rules, and a word on what it replaces, in the design system.

## Where things are

| File | What it does |
| --- | --- |
| `portable.py` | types, formulas, splits, preparation, models, metrics |
| `portable_forecast.py` | regular periods, windows, forecasting models, ranges |
| `portable_network.py` | drawn networks: the blocks, their sizes, training with PyTorch, answers without it |
| `portable_sources.py` | new files of the original tables: read with their fixes and put together by the query |
| `originals.py` | whether a model can take its original tables, the recipe beside it, and opening them for scoring |
| `networks.py` | saved networks and their versions, ready-made ones, blocks of one's own, checks against a table, PyTorch code |
| `library.py` | what a person keeps for all projects: kinds, versions, checksums, files for another computer |
| `reuse.py` | saved fixes, preparations and values to try in a project: what fits, other column names, newer versions |
| `as_shown.py` | a table of the project for a model: its own fixes, without making those of the model twice. Read a table for a model only through it |
| `prepared.py` | the table a model gets: the learning rows after the preparation, to look at and to save |
| `project.py` | the project folder, its manifest and the audit log |
| `store_files.py` | the stored rows of a project, in Parquet or DuckDB files: reading, writing, what makes two tables the same |
| `data.py`, `check.py` | import, types, roles, table steps, data contracts |
| `reading.py`, `look.py` | how a file is written and the questions where that is in doubt; a file as it would arrive, before it is added |
| `statfiles.py` | files from SAS, SPSS and Stata: rows, texts of columns, names for codes, marked blanks |
| `alone.py` | rows that find no match when tables are combined, and partners under nearly the same name |
| `parts.py` | sheets, tables of a database, packed files and folders: each part a table, or all of them one |
| `refresh.py`, `places.py` | reading the file or folder of a table again, and where it lay |
| `extras.py` | the optional parts, and the command that adds one the way the app was installed |
| `storage.py` | the choice between Parquet and DuckDB files, moving a project from one to the other, saving all tables as files |
| `space.py` | what can be deleted to free disk space, and what would be lost |
| `removal.py` | deleting a whole project: the files and folders that the app makes, what stays, and going on after a crash. Name every new place in a project there |
| `renaming.py` | another name for a project and its folder: what would notice, the move, and what follows the new folder |
| `clean.py` | what may need cleaning in a table, and what a step would change |
| `near.py` | rows that are nearly the same: which pairs are compared, how alike they are, the answers of a person |
| `texts.py` | one column of text as several: the usual mark, how many parts rows have, the formulas |
| `sql.py` | SQL over the project's tables, and what a query may do |
| `connections.py` | connections to databases, kept per computer: their fields, what an account may do, the yes per project |
| `passwords.py` | where passwords are looked for, and how they stay out of everything else |
| `sources.py` | the SQL for each kind of database, and how each of its types arrives here |
| `source_helper.py` | the process of its own that talks to a database. It gets the password over standard input and ends its query there when it ends |
| `source_base.py` | what the sources share: encryption, web requests, problems by a code, a DuckDB that downloads nothing |
| `source_oracle.py`, `source_influx.py`, `source_delta.py` | one source each, all inside the process of `source_helper.py` |
| `planner.py` | which columns and rows of each database table a query needs; imports nothing of the package |
| `across.py` | one query over databases and the project: fetches these parts, keeps them for the next time, hides test rows |
| `remote.py` | looking round in a database, and copying a table into the project |
| `draft.py` | several new tables made ready out of sight, and put in place in one step or not at all |
| `pipelines.py` | all that leads to a finished table, made again and replaced at once; its runs and earlier versions |
| `new_rows.py` | copying only what changed: how far to look back, the list of ids, and how old and new rows come together |
| `schedule.py` | the text that runs a pipeline every day, for Windows, systemd and cron |
| `sql_words.py` | mistakes in a query in plain words, with the place and the likely name; what each function does |
| `queries.py` | choices to SQL and back, suggested links, saved and recent queries |
| `combine.py` | putting tables together without SQL: suggested matches, honest counts, the query |
| `summaries.py` | the summaries beside average and total, which of them fit a column, and what is doubtful |
| `own_summary.py` | summaries that somebody writes in SQL: read by DuckDB's parser, let through piece by piece, written anew |
| `try_summary.py` | such a summary while it is written: mistakes, and its value for a few groups |
| `new_columns.py` | new columns of a combined table from equations, kept as steps of it |
| `matches.py` | the columns two tables were last matched on, and whether that still holds |
| `link_notes.py` | what is said about a match, short enough for the note beside its table, and how serious it is |
| `in_time.py` | rows that belong together in time: the last one known by then, the nearest, a period, a summary of the time before |
| `past_rows.py` | the earlier rows of the same table: figures that need to know which row came last |
| `past_answers.py` | which splits keep the answers of earlier rows apart, followed through copies, queries and combined tables |
| `from_base.py` | the change of many columns against one base column |
| `profile.py`, `explore.py`, `stats.py` | profile, summaries, change analysis, tests |
| `overview.py` | what stands out in a table: findings, their next steps, one open question, and the quick first look |
| `overview_again.py` | two overviews of a table beside each other: what is new, gone, changed or the same within chance |
| `inside.py` | whether a link is the same inside each group and over time |
| `blanks.py` | which columns are blank together, and what goes with their blanks |
| `about.py` | what stands below the chart of one or two columns |
| `standout.py` | what stands out for one number: its change, the group that moved it, its largest groups |
| `versus.py` | two tables beside each other: columns, and rows that are new, gone or changed |
| `testlog.py` | the record of all tests, their questions, the adjusted p-values and doing a test again. A new test gets `@logged` |
| `links.py` | how strongly two columns go together, on one scale for numbers and labels |
| `samples.py` | rows picked at random from a large table, without test rows, and more rows of a rare outcome |
| `charts.py` | the numbers behind the everyday charts: histogram, boxes, bars of two labels, density grid |
| `amounts.py` | areas, slopes, dumbbells, answers around a middle, bubbles, calendar, treemap, pie, scatter matrix; drawn by `ui/charts-amounts.js` |
| `borders.py`, `ui/charts-map.js`, `ui/pages-borders.js` | files with borders that a person brings, matching their names, and one colour for each place |
| `chartnotes.py`, `ui/chart-notes.js` | notes on charts: checking them, and where they stand |
| `ui/charts-panels.js` | the same chart for each group, side by side with the same axes; the counting is in `chartmaker.py` |
| `shapes.py` | density curves, violins, ridgelines, single rows, cumulative curves, trend and contour lines |
| `chartmaker.py` | the chart builder: which kind fits which columns, and saved charts |
| `dashboards.py` | dashboards: their choices, shared filters, drawing all their charts, one number |
| `chartkinds.py` | the kinds of chart, what each needs, their names in other programs, and what replaces a missing one |
| `ranks.py` | the numbers of the rank tests: p-values and ranges from one source, shuffling, typical difference |
| `survival.py` | time until something happens without a model: curves, tests, hazard ratios. The models are in `portable.py` |
| `tryrow.py` | a row that is changed by hand, beside its first answer |
| `side_by_side.py` | two runs: what was set otherwise, scores per fold, errors in common |
| `weak.py` | groups for which the answers of a run could be put right |
| `card.py` | what people say about a registered model: its use, its limits, whom to ask |
| `again.py` | next month's file in the place of the old one, and everything made from the table made again |
| `collected.py` | a live model trained again with the outcomes collected in use |
| `against.py` | whether a version is better than another one, on rows that neither learned from |
| `notes.py` | names, notes, tags and stars of runs |
| `summary.py` | what a run is worth in words, its cautions by weight, and the whole result for the report |
| `report.py` | the results kept for the report, from every door: their order, comments and requests, what they were made from, and whether that has changed |
| `report_page.py` | the report as one HTML file |
| `words.py` | numbers and lists as text, by the same rules as `num` and `pct` in the browser |
| `training.py` | splits, training, comparison, final evaluation |
| `scores.py` | which scores exist, the user's own scores, and whether `metrics.py` may run |
| `own_code.py` | which Python files of a project (`steps.py`, `metrics.py`) this user has allowed to run |
| `tuning.py` | where settings are searched, which trial comes next and when a search ends |
| `folds.py` | folds and trials side by side in worker processes, and how many cores to use |
| `answers.py` | what a model says when a few columns change, for importance |
| `forecasting.py` | forecasting runs, their charts, trend and season, the accuracy check |
| `patterns.py` | groups of similar rows and unusual rows, without a target |
| `describe.py` | the first table of a study: one row per column, one figure per group |
| `more_groups.py`, `adjusted.py` | one control, the same people at several times, a value from before; averages with the others held equal |
| `ab_tests.py`, `plans.py` | A/B tests: visitors as planned, too early, then the difference; how many rows a test needs |
| `kinds.py`, `families.py` | regressions for counts, ordered steps, far rows and rows in groups: their words, and the numbers behind them |
| `standalone.py` | labels, combinations and rows that a regression has nothing to compare with: left out and named |
| `agreement.py`, `layers.py` | whether raters or instruments agree; two answers compared inside layers such as sites |
| `surveys.py`, `fills.py` | what a sample with weights says about everybody; blanks filled 20 times for a regression |
| `over_time.py` | whether a number rises or falls over time |
| `trends.py` | whether a share or a number rises or falls from step to step |
| `verdicts.py`, `decide.py` | small enough to ignore, how sure that one is larger, shuffled averages; the numbers behind these, A/B tests and plans |
| `share_tests.py`, `shares.py` | one share against an expected one, and shares of the same people at several moments; the numbers behind all tests of shares and the ranges of effect sizes |
| `visits.py` | two arms over several visits: the mixed model (REML, Satterthwaite) and what it refuses |
| `cluster.py` | clustermaps, and which columns say much the same |
| `model_names.py` | the names of models in projects made before a name began with its library |
| `insight.py` | why a model gives its answers: SHAP values, importance, partial dependence |
| `features.py` | what the preparation did, as numbers for charts, and its preview |
| `scoring.py`, `stream.py`, `serve.py` | batch, stream and HTTP scoring, one code path |
| `each_row.py` | what is wrong with single new rows: values that do not fit, or lie far from the training rows |
| `described.py` | the description of a service for programmers (OpenAPI), with made-up rows to try |
| `watch.py`, `alerts.py` | the record of a model in use: drift, late outcomes, and telling about alerts once |
| `registry.py`, `export.py` | model versions, drift, lineage, standalone exports |
| `actions.py`, `jobs.py`, `api.py`, `ui/` | the workbench |
| `ui/tokens.css` | the design tokens: every colour, text size, distance, corner and shadow, with what it is for |
| `ui/pages-add.js`, `ui/pages-look.js` | adding data: choosing files and folders, and the preview of a file with its questions, types and settings |
| `ui/columns.js` | choosing among many columns, and naming many in a few words |
| `ui/pages-overview.js` | the first view of Explore; `ui/column-list.js` shows the values and blanks of a column there and on Clean |
| `ui/pages-rows.js` | rows chosen by a click on their values, one corrected value, the order of the columns |
| `ui/pages-connect.js` | "Add data" from a database: connections, tables, columns and rows |
| `ui/pages-pipelines.js` | pipelines on the Data page: how the table is made, runs, rules that stopped a run, settings |
| `ui/test-rows.js` | the question about test rows that a pipeline did not find again |
| `ui/pages-quality.js` | the page "Clean this table": the columns with their quality, and the chosen fix beside them; `pages-clean.js` has the forms of the fixes |
| `ui/chart-parts.js` | what several kinds of chart share: lanes, stacks, coloured fields, and the signs that tell groups apart without colour |
| `ui/pages-about.js`, `ui/pages-standout.js`, `ui/pages-versus.js`, `ui/test-log.js` | the pages of `about.py`, `standout.py`, `versus.py` and `testlog.py` |
| `ui/pages-charts.js` | one function per kind of chart, from its numbers to the page |
| `ui/pages-codes.js` | the dialogs that give codes a name; `codes.py` has the one function that puts names into rows, and all calculations keep the code |
| `not_in_data.py` | categories that somebody listed and no training row has: what a run, a live model and the page before a training say about them, and the trial on known steps; how they are answered is in `portable.py` (`expected_of`, `mix_answers`) |
| `measures.py` | several measures in one column: when to ask, the facts of each measure and results entered twice; the page is in `ui/pages-overview.js` |
| `locked.py` | finds test rows of a split in other tables by their values; `data.scoped_file` is the one place that leaves them out, or hides the target when they cannot be found |
| `ui/kind-tiles.js`, `ui/kind-pictures.js` | the field "Kind of chart": small pictures with names and a tooltip each; the drawings |
| `ui/pages-maker.js` | the chart builder on Explore: its form and the saved charts |
| `ui/pages-boards.js` | dashboards on Explore: filters, the charts and their menus |
| `ui/pages-tests.js` | agreement, surveys and a trend over time, on Explore |
| `ui/pages-survival.js` | time until something happens, on Explore and on Model |
| `ui/pages-fill.js` | how models fill blanks: suggestions, other ways, the effect |
| `ui/diagram.js` | the diagram of "Combine tables": boxes, lines, dragging and the keyboard |
| `ui/table-notes.js` | the note beside each added table in that diagram |
| `ui/summaries.js` | the list of summaries, one line per column, its menu and the box for one's own |
| `ui/equations.js` | the dialog and the chips for new columns from an equation |
| `ui/network-canvas.js` | the canvas for networks: boxes, arrows, moving, zoom, keys, and its picture |
| `ui/pages-network.js` | the page around the canvas, and what the Model page shows about a network |
| `ui/pages-sql.js` | "Query with SQL": `builder.js` has the choices, `pad.js` the text field, `sql-text.js` where names land, suggestions and layout |
| `ui/sources.js` | what the databases sent for a query |
| `ui/charts.js` | one function per kind of chart; `chart-plot.js` has the scales, `chart-view.js` zoom, keys and settings, `chart-file.js` images and the report |
| `mcp_server.py` | the tools for AI assistants; the only file that imports the `mcp` package |
| `cli.py` | the command line |

## Errors

Raise `PipelineError` for a problem the user can fix. Say what is wrong and what to do next. Everything else is a bug and may end in a traceback.

## Dependencies

Add one only if it replaces a real amount of code. Run `uv lock` and commit `uv.lock`. Measure speed with `uv run scripts/benchmark.py --help`.

Write commits in plain English and say why.

## Docs

One short page for each task in `docs/`: what to do, one example, the traps. Name buttons in **bold** and commands as they are typed; `tests/test_docs.py` checks that they exist. The lists of commands, Python methods and assistant tools are made from the code. `uv run scripts/docs.py --serve` shows the site.

## Releases

`CHANGELOG.md` gets a line with every change that people notice, under the version that comes next. "Do again" says what to repeat if an older version answered wrongly.

The version is in `pyproject.toml`. After `uv run scripts/pictures.py` and a merge with the new version, the owner tags that commit on `main`, such as `v0.2.0b1`, for example by publishing a release with this tag on GitHub. `.github/workflows/release.yml` then checks the tag and the tests, tries the package on Linux, Windows and a Mac, and publishes it. It waits for an approval only if the environment `pypi` names a reviewer, so try TestPyPI before you tag. Started by hand, it sends a trial to TestPyPI. A version can be uploaded only once, so the first pull request after a release gives `main` a higher number, such as `0.2.0b2`.
