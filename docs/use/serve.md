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
- Without a key, it only answers programs on your own computer that ask for `localhost` or `127.0.0.1`.
- To listen beyond your own computer, see [for other computers](#for-other-computers).
- If another program already uses the port, the command says so. Choose another with `--port`.
- One bad row refuses the request. With `"on_error": "skip"`, the good rows get their answers, and `errors` names the others.
- Each error has a sentence (`message`), a `code`, the type that was `expected`, and more problems of the same row under `others`.
- A request has to arrive within 60 seconds. Then the connection is closed.
- An id beyond 9,007,199,254,740,991 comes back as text, because browsers round larger numbers.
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
| `expected_label` | the list of the column has this category, training had no row of it, and somebody chose to [refuse](../data/columns.md#categories-that-no-row-has) such rows |
| `far_outside`, `unused_column` | only with `strict` |

## For other computers

```
ITHAX_ML_API_KEY=... ithax-ml serve --model titanic@production --host 0.0.0.0 \
  --certificate fullchain.pem --certificate-key privkey.pem
curl https://models.example.com:8080/v1/schema -H "Authorization: Bearer $ITHAX_ML_API_KEY"
```

- Callers send the key as `Authorization: Bearer <key>`. Without a key, the service doesn't start on such an address.
- The certificate has to be made out to the name that callers use, and its key may not have a password. After you renew it, start the service again.
- **Without a certificate the service answers over HTTP, and warns you.** Whoever is on the way can then read the key, the rows and the answers.

If a proxy such as Caddy, nginx or a cloud load balancer already has the certificate, let only the proxy reach the service. On the same computer, leave `--host` out and keep the key. With Caddy, this is the whole `Caddyfile`:

```
models.example.com {
    reverse_proxy 127.0.0.1:8080
}
```

With Docker, publish the port to the proxy alone: `docker run -p 127.0.0.1:8080:8080 …`.

## On another computer

```
ithax-ml model package titanic@production --out titanic.lcml
ithax-ml model verify titanic.lcml        # on the other computer
ithax-ml serve --model titanic.lcml
ithax-ml model dockerfile > Dockerfile
```

To take the file into another project instead, see [versions](versions.md#bring-in-a-model-from-another-project).

`verify` checks every file and 20 rows with known answers. They are mixed from real values, so the file can hold single real ids. Open models only from people you trust. A model with its own Python code runs only with `--allow-code`.

## Keep it running

A service that you start by hand ends with its window. On **Deploy**, under **For programmers**, "Always, on this computer" shows a file that starts the model with the computer and again after a fault, with the commands to install it and take it away. The same on the command line:

```
ithax-ml model autostart titanic
ithax-ml model autostart titanic --stream --in "events-*.jsonl" --out scored.jsonl
```

For other computers, add what `serve` needs too. The commands then also say how to make the key, which is never in the text:

```
ithax-ml model autostart titanic --host 0.0.0.0 --certificate fullchain.pem --certificate-key privkey.pem
```

The service is named after the project and the model, so two projects can each have a model called `titanic`. A service that is already installed under its old name keeps it on Linux. On Windows, take the old one away first, and give the folders of two projects different names: `north/shop` and `south/shop` would share one service there.

The text fits your system. `--system` chooses another: `systemd` for Linux, `task` for the Windows Task Scheduler, or `winsw` for a Windows service. Ithax-ML only writes the text; installing it needs an administrator. Make it on the computer that runs the model, and for WSL inside WSL.

**The Windows task** needs no password and also runs when nobody is signed in.

- It asks for one only if files are on another computer or encrypted, or if it runs as another user. A PIN is not that password. If the right one is refused, sign in to Windows with it once and try again.
- While the model runs, "Last Result" can be 2147946720 (0x800710E0). That is no fault.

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
- For a new file every day, give a pattern in quotes: `--in "events-*.jsonl"`. The files are read in the order of their names, and a file is finished when a later one exists. Don't add to or rename finished files.
- `--out` has to be a new file or one that `stream` wrote before. Others are refused, so nothing of yours is cut off.
- Empty lines are left out.
- Records that can't be scored go to `scored.jsonl.rejects.jsonl`, with the reason and its `code`.
- Blanks aren't filled from the record before, because the answer would depend on where a batch ends. If the records are a history in order, add `--fill-from-batch`.
- A model for the order within lists gives its score, but no place: a stream doesn't get all rows of a list together. Score a file for the places.
- For Kafka or another broker, write a class like `FileSource` in `stream.py`. None is included.
