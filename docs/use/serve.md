# Serve and stream

## Over HTTP

```
ithax-ml serve --model survival@production --port 8080
curl -X POST localhost:8080/v1/predict -H "content-type: application/json" \
  -d '{"rows": [{"Pclass": "1", "Sex": "female", "Age": 30, "SibSp": 0, "Parch": 0, "Fare": 80, "Embarked": "C"}]}'
```

| Address | Gives |
| --- | --- |
| `/v1/predict` | predictions |
| `/v1/explain` | what pushed each one, for up to 1,000 rows |
| `/v1/schema` | the columns and their types |
| `/openapi.json` | a description from which other programs can make a client, with rows to try |
| `/health`, `/metrics` | state, and numbers for Prometheus |

- To listen beyond your own computer, set `ITHAX_ML_API_KEY` first.
- One bad row refuses the request. With `"on_error": "skip"`, the good rows get their answers, and `errors` names the others.
- `"strict": true` also refuses unknown columns, new labels and numbers far outside the training rows.

## On another computer

```
ithax-ml model package survival@production --out survival.lcml
ithax-ml model verify survival.lcml        # on the other computer
ithax-ml serve --model survival.lcml
ithax-ml model dockerfile --model survival.lcml > Dockerfile
```

`verify` checks every file and 20 rows with known answers. Open models only from people you trust. A model with its own Python code runs only with `--allow-code`.

## Follow a stream

Records are JSON, one per line, from a growing file or from standard input.

```
ithax-ml stream --model survival --in events.jsonl --out scored.jsonl
```

- After a crash, the last batch may appear twice. Drop duplicates by `source` and `offset`. From standard input, nothing can be repeated.
- Records that can't be scored go to `scored.jsonl.rejects.jsonl`, with the reason.
- Blanks aren't filled from the record before, because the answer would depend on where a batch ends. If the records are a history in order, add `--fill-from-batch`.
- For Kafka or another broker, write a class like `FileSource` in `stream.py`. None is included.
