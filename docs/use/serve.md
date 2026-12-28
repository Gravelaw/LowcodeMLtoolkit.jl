# Serve and stream

## Over HTTP

```
ithax-ml serve --model titanic@production --port 8080
curl -X POST localhost:8080/v1/predict -H "content-type: application/json" \
  -d '{"rows": [{"PassengerId": 1, "Pclass": "1", "Sex": "female", "Age": 30, "SibSp": 0, "Parch": 0, "Fare": 80, "Embarked": "C"}]}'
```

| Address | Gives |
| --- | --- |
| `/v1/predict` | predictions |
| `/v1/explain` | what pushed each one, for up to 1,000 rows |
| `/v1/schema` | the columns and their types |
| `/openapi.json` | a description from which other programs can make a client, with rows to try |
| `/health`, `/metrics` | state, and numbers for Prometheus |

- Send every column that `/v1/schema` lists, the id too.
- To listen beyond your own computer, set `ITHAX_ML_API_KEY` and add `--host 0.0.0.0`. Callers send `Authorization: Bearer <key>`.
- One bad row refuses the request. With `"on_error": "skip"`, the good rows get their answers, and `errors` names the others.
- Each error has a sentence (`message`), a `code`, the type that was `expected`, and more problems of the same row under `others`.
- `"strict": true` also refuses unknown columns, new labels and numbers far outside the training rows.

| `code` | What to do |
| --- | --- |
| `missing_column` | send the column; `null` stands for a blank |
| `not_a_value` | send text, a number, true, false or `null`, no list or object |
| `broken_text` | repair the text at its source: half of a character is missing |
| `wrong_type` | the value doesn't fit the type, such as "old" for a number |
| `unreadable` | a cleaning step can't read the value |
| `rule_broken` | the row breaks a [rule](../data/columns.md#rules) that stops |
| `new_label` | training never had this label: with `strict`, or where the preparation says `new_labels: refuse` |
| `far_outside`, `unused_column` | only with `strict` |

## On another computer

```
ithax-ml model package titanic@production --out titanic.lcml
ithax-ml model verify titanic.lcml        # on the other computer
ithax-ml serve --model titanic.lcml
ithax-ml model dockerfile --model titanic.lcml > Dockerfile
```

`verify` checks every file and 20 rows with known answers. These rows are mixed from real values, so the file can hold single real ids. Open models only from people you trust. A model with its own Python code runs only with `--allow-code`.

## As a Python project

On a run, choose **More**, **Export…**, or:

```
ithax-ml export 1 --out folder
```

The project repeats the training without Ithax-ML. **It holds your whole table, with ids and test rows.** To pass on only the model, package it as above. A drawn network can also go out [as PyTorch or ONNX](../model/networks.md#take-it-to-other-programs).

## Follow a stream

Records are JSON, one per line, from a growing file or from standard input.

```
ithax-ml stream --model titanic --in events.jsonl --out scored.jsonl
```

- It waits for more records. `--once` stops at the end of the file.
- After a crash, the last batch may appear twice. Drop duplicates by `source` and `offset`. From standard input, nothing can be repeated.
- Records that can't be scored go to `scored.jsonl.rejects.jsonl`, with the reason and its `code`.
- Blanks aren't filled from the record before, because the answer would depend on where a batch ends. If the records are a history in order, add `--fill-from-batch`.
- For Kafka or another broker, write a class like `FileSource` in `stream.py`. None is included.
