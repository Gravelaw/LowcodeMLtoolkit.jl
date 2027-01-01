# Versions and going live

A **run** is one training. A **version** is a run that you registered under a name. The version in use is live, and commands call it `name@production`.

```
ithax-ml evaluate 1 --by you
ithax-ml model register 1 titanic --meant-for "teaching" --not-meant-for "decisions about people" --contact "Ada"
ithax-ml model check titanic@1
ithax-ml model promote titanic@1 --by you --reason "first release"
```

In the browser:

1. On **Model**, open the run, press **Score test rows…** and then **Register…**. Give it a name, and say what it is for and whom to ask.
2. On **Deploy**, **Versions**, read what is checked, and promote the version.

A name stands for one question; a run that predicts something else needs a new name.

## What is checked

- The files are intact, and the card says what the model is for and whom to ask.
- The test rows were scored once, and nobody used them before.
- It is better than the average, by more than chance.
- It isn't worse than the version in use.
- No column is suspected of giving the answer away.
- Questions about time and repeated ids are answered.
- It doesn't give nearly every row the same answer. If yes is rare, [choose where yes begins](../model/scores.md#when-yes-is-rare) before you score the test rows.

A failed check stops the promotion. `--waive-check "final evaluation"` lets that one pass and no other; `--waive` lets all pass. The log says so either way. Models for groups and unusual rows have no test score, so their checks ask whether the result is stable.

In a script, say which version you think is live. If somebody promoted another one meanwhile, nothing changes and the exit code is 8:

```
ithax-ml model promote titanic@4 --from 3 --by you --reason "monthly training"
```

`rollback` and `withdraw` take `--from` too. `--from 0` means that none is live.

## Go back

```
ithax-ml model rollback titanic --by you --reason "wrong prices"
```

A service started with `--model titanic` changes to the new version within seconds, and no request is lost. Started with `titanic@3`, it never changes.

## Take a version out of use

When a version must not answer any more, choose **More**, **Take out of use…** on **Deploy**, or:

```
ithax-ml model withdraw titanic@3 --by you --reason "wrong prices in the training file"
ithax-ml model putback titanic@3 --by you --reason "the prices were right"
```

Services and streams that use this project stop answering with it within seconds. Nothing takes its place by itself: promote another version or go back. A service then answers with error 503 and the code `withdrawn`, but still takes outcomes. A stream stops and keeps its place.

- Packaged files on other computers are not reached.
- **Free up disk space** can delete the files of a version that isn't live. Its number is never used again.

## Bring in a model from another project

Package it there with `ithax-ml model package titanic@production --out titanic.lcml`. Then press **Add a model file…** on **Deploy**, **Versions**, or run:

```
ithax-ml model add titanic.lcml
```

It becomes the next version and does not go live by itself. Its test rows and training rows stay behind, so `check` says "not known" for what needs them, and you decide with `--waive`. It also can't be compared with your other versions.

A model with its own Python code comes in on the command line only, with `--allow-code`. Read its `steps.py` first.

## Is a new version better?

Both versions answer the same rows:

```
ithax-ml model compare titanic@3 titanic@production --in march.csv
```

The answer is "clearly better", "clearly worse", "no clear difference" or "not known", with the difference and its range. Rows that one of them learned from are left out. So are the locked test rows of both, which the answer counts apart: to use them, compare without `--in`. That is recorded. It needs 30 rows with their outcome.

## The model card

`ithax-ml model card titanic@1` shows what a version is for and not for, its scores and its known limits. Complete it with `--meant-for`, `--not-meant-for` and `--contact`.
