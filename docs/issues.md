# State of the old issues

The issues were written for the Julia version. This table maps the 27 open ones to the Python rewrite. "Done" means the behaviour exists and was checked on the development machine. No issue is accepted on the reference machine yet, so close them only after that check. Details are in [spec.md](spec.md).

| Issue | State | Why |
| --- | --- | --- |
| #71 PR-01 Project | Done | Projects are folders with `project.toml` |
| #72 PR-02 Import | Partly | All rows and checksums are done. The approved-folder check is written, not yet tested. |
| #73 PR-03 Roles and types | Done | Values that do not fit are listed. The target cannot be a feature. |
| #74 PR-04 Profile | Partly | The numbers are done. The charts need the workbench. |
| #75 PR-05 Leakage warnings | Done | Warnings come with evidence |
| #76 PR-06 Preparation | Done | Learned on training rows only, proven by a test |
| #77 PR-07 Splits | Done | Random, stratified, group, and time as an extra |
| #78 PR-08 Test lock | Done | Test rows are in a separate file |
| #79 PR-09 Training | Partly | Runs are recorded. Cancelling is built, not yet tested. |
| #80 PR-10 Models | Done | LightGBM takes the place of EvoTrees |
| #81 PR-11 Tuning | Done | Grid search with a trial table |
| #82 PR-12 Compare | Done | Includes an interval on the difference |
| #83 PR-13 Explain | Done | Computed from the fitted model |
| #84 PR-14 Predict and export | Done | The output contract is checked |
| #85 PR-15 Reproducible export | Done | A Python project takes the place of the Julia project |
| #86 PR-16 Honest states | Partly | Engine errors are clear. The screens are being built. |
| #87 NFR-08 Memory | Partly | A limit exists for background jobs. It is not tested. |
| #88 NFR-10 Accessibility | Not started | Needs the finished workbench |
| #89 NFR-11 Pinned dependencies | Done | `uv.lock` is committed and CI refuses a mismatch. EasyCI is not used. |
| #90 NFR benchmark harness | Partly | `scripts/benchmark.py` covers import, profile, split and training. Interaction and cold start are missing, and the reference machine is not measured. |
| #91 MVP acceptance | Partly | Titanic works from the command line. House Prices and the workbench run are open. |
| #92 UI design | Partly | The approved Revision 3 design is used. The owner has not reviewed the result. |
| #93 Split the gateway and tests | Dropped | Those files no longer exist |
| #94 PostgreSQL test cleanup bug | Dropped | PostgreSQL and LibPQ are gone |
| #95 GPU, Reactant, planner | Partly | XGBoost on NVIDIA with a reported fallback. Reactant and the planner are dropped. No GPU numbers yet. |
| #96 System image and installers | Dropped | Python needs no system image. `uv tool install` replaces the installer for now. |
| #97 Registry and drift | Done | Versions, gates, rollback, serving and drift work from the command line |
