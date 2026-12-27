# Watch a model in use

Notice when new rows differ from the training rows, or when the answers get worse.

## Check drift

`ithax-ml drift --model survival --in new.csv` compares new rows with the training rows. It needs 1,000 rows, because smaller samples give false alarms. Change that with `--min-rows`. With fewer rows there is no verdict, and the command still ends with code 0. `--model survival.lcml` checks with a packaged model, without its project.

## Watch a model in use

Add `--watch` to `serve`, `stream` or `score`. The model then keeps a record in its project, and Deploy shows it on the tab Watch:

```
ithax-ml serve --model survival@production --watch
ithax-ml live --model survival@production --outcomes what_happened.csv
```

- *Drift.* Each day, week or month with 1,000 rows is compared with the training rows: the answers and every column.
- *Ranges.* The web service, the stream and the record always hold the range of a predicted number. Once outcomes are known, you see how many lay inside, beside how many were promised.
- *Accuracy.* Add what really happened when you know it: a table with the id of each row and the outcome, on Deploy, with `--outcomes`, or over HTTP as `{"outcomes": [{"id": 1, "actual": 1}]}` to `/v1/outcomes`. From 30 outcomes in a period you see the score with the range that chance allows, next to validation. One period clearly worse is a warning, two in a row are an alert.
- *Outcomes that arrive late.* The first outcomes are often not like the rest: a customer who leaves is known at once, one who stays only later. So there is no verdict until 95% of the outcomes of a period are known, unless the missing ones cannot change it. Until then the page says how many are known, and the chart draws a ring. Under "How do outcomes arrive?" you can say that only rows picked at random are checked (then 30 are enough), or only some rows (then there is a score but no verdict). On the command line: `ithax-ml live --model survival --arrive random`.
- *Silence.* Often nobody reports that nothing happened. When some outcomes came and nothing more for 30 days, the page asks once whether it did not happen for the others or whether you do not know. `--silence no --after 30` says it on the command line.
- *Time until something happens.* A model of the time until something happens is not scored row by row, because the rows where it happened first are known first. Instead, the page sets what the model said beside what happened, for all rows and in three groups by risk: "Said 37%, happened 37% (36% to 38%) by 365 days." Add a table with the id, how long it took and what happened; rows where nothing happened yet can be left out. Then say until which day this table is complete, with "Complete until" or `ithax-ml live --model leavers --outcomes gone.csv --complete-until 2025-01-31`. Rows without news count as still going until that day. Set it too late, when events of the last weeks have not been reported yet, and a good model looks wrong. A verdict needs that day and 50 rows where it happened. With outcomes for only some rows there is none. Over HTTP, send the time as `after`: `{"id": 1, "actual": "yes", "after": 12.5}`. For rows that were already under way, the time counts from their start, as in training. A model that only ranks rows gives no chances, so this is not possible for it.
- *Alerts.* The menu shows "Deploy (1 alert)", and so does the list of projects. For a message, run `ithax-ml live --model survival@production --on-alert "python tell.py"` every night. It starts your command with the verdict as JSON on its standard input, once per alert. An alert is told again only after it was over. A command that fails is started again the next time. With `--quiet-days 2` you also hear when nobody has asked the model for two days. The app itself sends nothing.
- *No id column?* Each answer of the service and the stream comes with a prediction id. Send it back with the outcome, and name the columns with `--key` and `--actual`. A scored file needs an id column.
- *Forecasts.* Add the history again once it holds the new periods. Each forecast is compared with what happened. There is no drift.
- *After a change of version.* Each version has its own record, also when a running service changed. Outcomes sent to the service count for the version that gave the answer. With `--watch use/`, each further version writes to a folder inside, such as `use/0004`.
- *Another computer.* A packaged model writes to a folder: `--watch use/`. Bring it in with `ithax-ml live --model survival@1 --collect use/`. Doing it twice does no harm.

The record holds counts, the answers, the outcomes and checksums of ids, not the values of new rows. "Free up disk space" can delete it. `ithax-ml live` ends with code 5 on an alert.

## Train again with collected outcomes

Once the record of use knows what happened to many rows, the live model can learn from them. The record keeps no values, so give the table or file with the rows that were asked about:

```
ithax-ml model renew survival --rows march.csv
```

The outcomes find their rows by the id. The new rows go under those that the live version learned from, in a table of their own, and rows that it knows already are not added twice. New test rows are set aside, a run with the same settings follows, and it becomes the next version. It does not go live. If the outcome is known mostly for rows where the model said yes, a warning says so: such a sample was picked by the model. This needs an id column, and it is for models that predict a class or a number. A network that you drew needs PyTorch here, as in its first training. On Deploy, this is under Watch; in Python, `p.renew("survival", "march.csv")`.

## All of it every month

Put these lines into a file, `monthly.sh` on Linux or a Mac, `monthly.cmd` on Windows:

```
ithax-ml score -p shop --model survival --in new.csv --out predictions.csv --watch
ithax-ml live -p shop --model survival --outcomes outcomes.csv
ithax-ml drift -p shop --model survival --in new.csv
ithax-ml model renew -p shop survival --rows new.csv --compare
```

Give full paths, also for `ithax-ml` itself, because a schedule starts in another folder. On Linux, `crontab -e` and the line `0 2 1 * * sh /path/monthly.sh` start it on the first of each month at two. On Windows: `schtasks /Create /TN monthly /SC MONTHLY /D 1 /ST 02:00 /TR C:\path\monthly.cmd`. The last line opens the test rows that were just set aside, and ends with code 4 when the new version is clearly worse or nothing can be said. Whether it goes live is decided by a person.
