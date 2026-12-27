# Serve and stream

Answer over HTTP, follow a stream of records, or take a model to another computer.

## Serve over HTTP

```
ithax-ml serve --model survival.lcml --port 8080
curl -X POST localhost:8080/v1/predict -H "content-type: application/json" \
  -d '{"rows": [{"Pclass": "1", "Sex": "female", "Age": 30, "SibSp": 0, "Parch": 0, "Fare": 80, "Embarked": "C", "PassengerId": 1}]}'
```

`/v1/explain` takes the same rows and returns the push of every column, up to 1,000 rows at a time. Add `"outcome": "gold"` to choose a class. A model for unusual rows returns its reasons here; groups have none, because their profile is the explanation. A linear model registered before explanations existed must be registered again.

## A description for programs

`/openapi.json` lists every column with its type and whether it was ever blank, the shape of the answers and errors, and made-up rows that can be sent as they are. Tools such as openapi-python-client make a client from it. `ithax-ml model describe survival@3` prints the same without a service.

There are also `/v1/schema`, `/health` and `/metrics` (Prometheus text). To listen beyond your own computer, set `ITHAX_ML_API_KEY`. `ithax-ml model dockerfile --model churn.lcml` prints a Dockerfile that installs what this model needs, such as XGBoost.

## Move a model

`ithax-ml model package survival@production --out survival.lcml` writes one file. On the other machine, `ithax-ml model verify survival.lcml` checks every checksum and 20 rows with known answers. Models are JSON or booster text, never pickle. LightGBM models are also checked line by line before LightGBM reads them. Still, open models only from people you trust: XGBoost models do not get that check. A model with its own `steps.py` runs only with `--allow-code`.

## Follow a stream

`ithax-ml stream` ends with its totals. `unseen_values` counts, per column, the labels that the model never saw in training, and blanks where training had none: a rising number means that the source changed. The HTTP service counts the same under `/metrics`.

## Score a stream

Records are JSON, one per line, from a growing file or from standard input.

```
ithax-ml stream --model survival --in events.jsonl --out scored.jsonl
```

- From a file, delivery is *at least once*. After a crash the last batch may appear twice. Drop duplicates by `source` and `offset`.
- From standard input there is no replay, so delivery is best effort.
- Each record is answered on its own. If the table fills blanks from the row before or after, this is left out here, and the blanks are counted, because the answer would depend on where a batch ends. For records that are a history in order, add `--fill-from-batch`. Over HTTP it is `"fill_from_rows": true`. A file is always filled.
- Records that cannot be scored go to `scored.jsonl.rejects.jsonl` with the reason and the original bytes.
- Stop it with Ctrl+C or the usual stop signal of systemd and Docker: the batch at hand is finished, and the position and the record of use are saved. If the file is replaced by another one while the stream runs, it stops with exit code 3 before the first new row. Two streams cannot write to the same output.
- To read from Kafka or another broker, write a class with `poll` and `commit` like `FileSource` in `stream.py`. None is included.
