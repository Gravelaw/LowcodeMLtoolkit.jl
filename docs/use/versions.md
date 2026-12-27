# Versions and going live

Register a run as a version, have it checked, and put it to use.

```
ithax-ml evaluate 1 --by you
ithax-ml model register 1 survival --meant-for "teaching" --not-meant-for "decisions about people" --contact "Ada"
ithax-ml model check survival@1
ithax-ml model promote survival@1 --by you --reason "first release"
```

`check` shows what must hold: files intact, one final evaluation on untouched rows, no input that may give the answer away, better than the average in validation and, by more than chance, on the test rows, and not worse than production. A failed check stops the promotion. `--waive` promotes anyway and writes that in the audit log. `ithax-ml model rollback survival --by you --reason "..."` returns to the version before. Rolling back again goes one version further; on the first version the command ends with code 4.

A name stands for one question: a run that predicts something else needs a new name.

## Groups and unusual rows as a model

Register, promote, score, serve, stream, export and check drift with the same commands. There is no test score, so the gates differ: stable when learned from other rows, with every group coming back by at least 60%, clearer than in shuffled data and than in one cloud without groups (groups), and a warning that a new version gives the group numbers or scores a new meaning. The output has the group with `group_probability` or `group_distance`, or `unusual` with `unusual_score`. The limit stays the one that was learned, so more flagged rows than before is itself a signal.

## What is running goes along with production

`serve` and `stream` started with `--model survival` or `--model survival@production` change to the new version within seconds after a promotion or a roll back. No answer is lost: the old version answers until the new one is opened and checked. When it cannot be opened, the old one goes on, the service says so in its window, and `/health` has `could_not_open_version`. Started with `--model survival@3` or a packaged file, they never change. Every answer names its version. Because a promotion reaches everybody who sends rows, `check` also says when the new version needs a column that the live one does not. `ithax-ml model rollback survival --from 3` does nothing when version 3 is not in production any more.

## The model card

The model card says what a version is for and not for, whom to ask, its scores and its known limits. `ithax-ml model card survival@1` shows it, and with `--meant-for`, `--not-meant-for` or `--contact` it is completed later; on the Deploy page, choose "Read" beside the version. An empty answer is a failed check before production, which `--waive` can set aside. The next version starts with the answers of the last one.

## Is a new version better than the live one?

Two scores from different rows cannot say it, and neither can a tiny gap on the same rows. So both versions answer the same rows, and the difference comes with its 95% range:

```
ithax-ml model compare survival@3
ithax-ml model compare survival@3 survival@production --in march.csv
```

It answers "clearly better", "clearly worse", "no clear difference" or "not known", such as "survival@3 is clearly better than survival@production: log loss lower by 0.021, between 0.008 and 0.034, on 1,800 rows". Without `--in` the locked test rows of the new version are opened for both, which the log records. With `--in`, give rows with their outcome. Rows that one of the versions learned from are left out and counted, by the id or by a date. Without an id or a date nobody can tell, and the answer is "not known". So is it with fewer than 30 rows. The check "not worse than production" before a promotion uses the same comparison. On Deploy, choose "Compare" beside the version; in Python, `p.compare_versions("survival@3")`.
