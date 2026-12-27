# Versions and going live

Register a run as a version, have it checked, and make it the one in use.

```
ithax-ml evaluate 1 --by you
ithax-ml model register 1 survival --meant-for "teaching" --not-meant-for "decisions about people" --contact "Ada"
ithax-ml model check survival@1
ithax-ml model promote survival@1 --by you --reason "first release"
```

In the browser, the same is on **Deploy**. A name stands for one question; a run that predicts something else needs a new name.

## What is checked

- The files are intact, and the card says what the model is for and whom to ask.
- The test rows were scored once, and nobody used them before.
- It is better than the average, by more than chance.
- It isn't worse than the version in use.
- No input may give the answer away.

A failed check stops the promotion. `--waive` promotes anyway, and the log says so. Models for groups and unusual rows have no test score, so their checks ask whether the result is stable.

## Go back

```
ithax-ml model rollback survival --by you --reason "wrong prices"
```

A service started with `--model survival` changes to the new version within seconds, and no request is lost. Started with `survival@3`, it never changes.

## Is a new version better?

Both versions answer the same rows:

```
ithax-ml model compare survival@3 survival@production --in march.csv
```

The answer is "clearly better", "clearly worse", "no clear difference" or "not known", with the difference and its range. Rows that one of them learned from are left out. It needs 30 rows with their outcome.

## The model card

`ithax-ml model card survival@1` shows what a version is for and not for, its scores and its known limits. Complete it with `--meant-for`, `--not-meant-for` and `--contact`.
