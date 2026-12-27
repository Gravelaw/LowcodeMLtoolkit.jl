# Versions and going live

A **run** is one training. A **version** is a run that you registered under a name. The version in use is live, and commands call it `name@production`.

```
ithax-ml evaluate 1 --by you
ithax-ml model register 1 titanic --meant-for "teaching" --not-meant-for "decisions about people" --contact "Ada"
ithax-ml model check titanic@1
ithax-ml model promote titanic@1 --by you --reason "first release"
```

In the browser, the same is on **Deploy**. A name stands for one question; a run that predicts something else needs a new name.

## What is checked

- The files are intact, and the card says what the model is for and whom to ask.
- The test rows were scored once, and nobody used them before.
- It is better than the average, by more than chance.
- It isn't worse than the version in use.
- No column is suspected of giving the answer away.
- Questions about time and repeated ids are answered.
- It doesn't give nearly every row the same answer. If yes is rare, [choose where yes begins](../model/scores.md#when-yes-is-rare) before you score the test rows.

A failed check stops the promotion. `--waive` promotes anyway, and the log says so. Models for groups and unusual rows have no test score, so their checks ask whether the result is stable.

## Go back

```
ithax-ml model rollback titanic --by you --reason "wrong prices"
```

A service started with `--model titanic` changes to the new version within seconds, and no request is lost. Started with `titanic@3`, it never changes.

## Is a new version better?

Both versions answer the same rows:

```
ithax-ml model compare titanic@3 titanic@production --in march.csv
```

The answer is "clearly better", "clearly worse", "no clear difference" or "not known", with the difference and its range. Rows that one of them learned from are left out. It needs 30 rows with their outcome.

## The model card

`ithax-ml model card titanic@1` shows what a version is for and not for, its scores and its known limits. Complete it with `--meant-for`, `--not-meant-for` and `--contact`.
