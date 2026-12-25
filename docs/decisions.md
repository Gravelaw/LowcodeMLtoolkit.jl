# Decisions

On 2026-12-24 a council of 14 agent roles reviewed the draft design: nine engineering and design roles and five user roles (data analyst, data engineer, MLOps engineer, data scientist, statistician). This page keeps the outcomes. A role is named only where the record says who raised the point.

| # | Decision | Reason | Rejected | Raised by |
| --- | --- | --- | --- | --- |
| 1 | Rewrite in Python as one package | The old code needed Julia, Node and several services for one local user | Keeping the monorepo; porting module by module | Owner |
| 2 | Rewrite the model logic, do not port it | The old code made up tuning scores and a final score with fixed formulas (`1.0/(index+metric_index)`, `0.92 - ...`) | Translating the Julia functions | Principal engineer |
| 3 | One engine behind the browser, command line, Python and HTTP | Four doors that give the same answer | Separate gateway, worker and frontend services | Council |
| 4 | `portable.py` is stored with each run and copied into exports | App and export cannot drift apart | Generating a separate script for exports | Council |
| 5 | Test rows live in their own file | Training cannot open them by accident, and a test can prove it | A flag column that code must respect | Council |
| 6 | The final evaluation is written to the log before the rows are opened | A crash cannot hide a look | Logging afterwards; blocking a second look | Council |
| 7 | No pickle. Models are JSON or booster text | Opening a pickle can run code | joblib | Council |
| 8 | LightGBM is the CPU booster, XGBoost the GPU option | LightGBM gave the same result with 1 to 8 threads and handled 10 million by 49 in 2.96 GiB. XGBoost has solid CUDA support. | Two boosters for the CPU; own GPU kernels | Council, with measurements |
| 9 | GPU use is proven by a real fit and reported | XGBoost falls back to the CPU with only a warning | Trusting the setting | Council |
| 10 | Heavy browser jobs run in a subprocess | Cancel really stops the work, and running out of memory cannot take the app down | Threads; a job queue service | Council |
| 11 | Statistics use SciPy and statsmodels | The Julia tests returned only the statistic, with no p-value, interval or effect size | Porting the Julia statistics | Tool comparison thread |
| 12 | A statistical method is never swapped silently | Choosing the test after seeing a check changes what the p-value means | Automatic switch to a rank test | Council |
| 13 | Every test is logged | Many tests give false alarms | Showing one p-value at a time | Council |
| 14 | Comparisons use the Nadeau-Bengio interval | Folds share training rows, so a plain t-test is too confident | Ranking by the average score alone | Tool comparison thread asked for uncertainty; council chose the method |
| 15 | Leakage warnings show evidence and remove nothing | Some strong columns are honest | Dropping suspicious columns | Council |
| 16 | A small model registry in the project folder | Promote, gates and rollback must work offline | MLflow as a requirement. An MLflow export may come later. | MLOps engineer. The comparison thread preferred MLflow export only. |
| 17 | Stream scoring is a thin loop over batch scoring, with "at least once" delivery | One scoring path. "Exactly once" could not be promised honestly. | A Kafka broker, a stream engine | Council and comparison thread |
| 18 | No join editor. Joins are written in SQL (see 30). | People know SQL | A join editor | Council |
| 19 | Approved folders apply to the workbench's HTTP API only | A web page could reach a local port. A command line user already has a shell. | The same check on every door | Council |
| 20 | Token, exact host name and origin check for the workbench | Any page in the same browser can call a local port | Trusting 127.0.0.1 | Council |
| 21 | Plain JavaScript files, no build step | The package installs and runs without Node | React, bundlers | Council |
| 22 | A new browser design: five pages, decisions on the left, evidence on the right, the locked test rows always in view | The owner asked for a rewrite without the old redundancy, and allowed a redesign, on 2026-12-24. Nine pages repeated the same facts. | The Revision 3 design of 2026-09-20 | Owner, design council |
| 23 | An analyst can finish without meeting a model | The task `analysis` hides what is not needed | One flow for everyone | Council |
| 24 | Identical output is promised only for the same versions, system and processor type | Math libraries round differently elsewhere | A promise for every machine | Council |
| 25 | Test looks are counted per source file | A new split of the same file does not make its rows unseen again | Counting per split | Data scientist review |
| 26 | LightGBM model text is checked before LightGBM reads it | LightGBM up to 4.7.0 trusts positions in the file and can write outside its memory (CVE-2026-92786). No fixed version exists yet. | Trusting checksums, which the sender of a file also controls | Security alert after the merge |
| 27 | Targets may have 3 to 100 classes. The task stays `classification`, and runs with two classes keep their exact form. | The owner asked for it on 2026-12-24. One task keeps one path through training, scoring and export. | A separate `multiclass` task; one yes/no model per class | Owner |
| 28 | Scores for many classes have their own names (`f1_macro`, `roc_auc_macro`) | A macro average is not the two-class score, and one name for both would hide that | Reusing `f1` and `roc_auc` | Multiclass work |
| 29 | A class that a fold never saw gets a probability of 0, with a warning at the split | Group and time splits cause this, and it also happens in real use | Refusing the split; an invented small probability | Multiclass work |
| 30 | SQL over the project's tables with DuckDB | The owner asked for it. It joins tables of any file type, without a server, and reads the Parquet files the project already has. | Queries only while importing a SQLite file | Owner |
| 31 | A query is parsed and checked against a list of allowed forms before it runs | DuckDB 2.0 calls `WITH x AS (COPY ... TO file) SELECT` a SELECT. In a trial it overwrote a data file of the project. | Trusting the statement type; a list of forbidden words | Security check while building |
| 32 | A saved query keeps the checksums of the files behind it | A look at test rows must also count for a table that SQL made from the same file | Treating it as a new, unseen file | Review while building |
| 33 | SQLite files are still read by Python's own SQLite | DuckDB would have to download an extension, and the tool works offline | One reader for both | Review while building |
| 34 | SHAP values come from LightGBM and XGBoost themselves, and from the weights for linear models | They are fast, need no new dependency, and must add up to the prediction or the tool refuses to show them | The `shap` package, which brings numba and more | Owner asked for explanations of single predictions |
| 35 | Pushes are shown in log-odds for two classes, in scores for more, and in logarithms for a log target | Only there do the parts add up. The starting point and the prediction are shown as chances or in units of the target. | Rescaling the parts to percentages, which gives numbers that depend on the order | Owner asked for explanations of single predictions |
| 36 | Importance is shown in several measures side by side, and columns related at 0.7 or more are also shuffled together | Each measure misleads alone. Shuffling one of two near-copies shows almost nothing, because the other fills in. | One blended score, which hides that the measures disagree | Owner asked for feature importance and explainability |
| 37 | Clustermaps use SciPy's average linkage, with a distance of 1 minus the size of the relation. Relations with labels use bias-corrected Cramér's V and epsilon squared of ranks. | A strong negative relation is also a relation. The corrected measures stay near 0 for unrelated columns with many labels. | seaborn, which brings pandas and matplotlib | Owner asked for clustermaps |
| 38 | A clustermap gives no p-values and is not logged as a test | It shows hundreds of pairs at once. A pair worth testing goes to "Do two things go together?", which logs it. | Stars for significance | Follows from 13 |
| 39 | Groups and unusual rows are questions on Explore, not project tasks, and are stored as runs | They need no target, so any table in any project can be searched. As runs they reuse scoring, versions, drift and export. | Two more project tasks; a store of their own | Owner asked for clustering and anomaly detection |
| 40 | Groups are always checked twice: learned again from random halves, and compared with shuffled columns | k-means finds groups in any data, also in noise. Without a target nothing else would show that. | Showing the silhouette alone | Clustering work |
| 41 | The share of unusual rows is asked for, never estimated | No method can tell how many rows are wrong | An automatic share | Anomaly work |
| 42 | Distance from the average is the standard method for unusual rows, the isolation forest the second | In tables made with 1% planted errors, distance found all extreme values, broken links and rare labels, and 76% in skewed data. The forest found 34%, 2%, 43% and 30%, because yes/no and label columns use up its splits. Neither finds rows between two groups. | The isolation forest as standard, as in other tools; a nearest-neighbour method, which would store real rows in the model | Anomaly work |
| 43 | Clustering without a model for new rows (DBSCAN, hierarchical) is left out | A group must mean the same for tomorrow's rows | Assigning new rows by a rule the method does not have | Clustering work |
| 44 | Outlier limits, curves, target averages, products, selection and PCA are part of the preparation, not table steps | They learn from the data, so they must be learned again in every fold. Table steps learn nothing. | Doing them once on the whole table, which leaks | Owner asked for wider feature engineering |
| 45 | During training a row gets the average target of its label over other rows. With a group split, whole groups are left out. | A plain average holds the answer of the row itself. In a test with labels that say nothing, it still followed the target. | Averages over all training rows; a smoothing setting | Feature engineering work |
| 46 | A column is dropped when it cannot beat a shuffled copy of itself in small LightGBM models | It sees curves and combinations, and the chart can show the level of luck. Members of an added product are kept. | Correlation or F tests, which miss combinations | Feature engineering work |
| 47 | Automatic preparation is a choice, not the default | A plain model is the honest first comparison, and older settings keep their meaning | Switching it on for everyone | Feature engineering work |
| 48 | Explanations credit the input columns: half of a product to each, and a component by squared weight | People know their columns, not the components. The parts still add up. The share is a convention, not an exact value. | Listing products and components as if they were inputs | Feature engineering work |
| 54 | The random forest is grown by LightGBM, and the overall average counts as one more tree | No pickle and no new format: the same text file, checks and speed as the boosted trees. The extra tree keeps chances away from 0 and 1. | scikit-learn's forest, about as accurate in our trials (LightGBM was 5% worse on one data set) but large and stored as pickle | Owner asked for random forest |
| 55 | SVM scores become chances with a logistic curve fitted on inner folds, and a curved SVM takes at most 20,000 rows | Scores of rows the SVM learned from are too sure of themselves. Beyond that size training takes hours. | scikit-learn's `probability=True`; a silent sample of the rows | Owner asked for SVM |
| 56 | The neural network is scikit-learn's, stops by left-out rows that follow the split, and is then trained again on all rows | Two layers of 64 are enough for tables of this size, and nothing new has to be installed. Groups and time order also hold inside training. | PyTorch, a very large install; scikit-learn's own early stopping, which ignores groups and time | Owner asked for neural networks |
| 57 | A stack is a weighted average: shares are zero or more, add up to one, and are learned from inner folds | People can read a share. A bad model gets nothing, and the answer stays between those of its models. | A second model on top of the answers, which can overfit and is hard to read | Owner asked for a stack of chosen models |
| 58 | Where no exact SHAP is available, it is estimated from pairs of opposite orders against 24 stored typical rows | It works for any model, gives the same answer every time and always adds up | No explanations for these models; the shap package | Owner asked that every stage supports new features |

## Dropped from the old project

The 150-node library, the extension Hub, Kubernetes and ArgoCD files, MinIO, PostgreSQL, separate services, Reactant and custom GPU kernels. All of it is still in the git history of `main` before the rewrite.

## Overruled

- **MLflow instead of a registry.** The comparison thread suggested it. The MLOps role needs gates and rollback without a server, so a small registry stays.
- **Streaming as a non-goal.** Version 1.1 of the spec excluded it. The owner asked for streaming integration, so a minimal form is in.
