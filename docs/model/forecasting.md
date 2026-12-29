# Forecasting

Use this when the question is "what comes next?" and one column holds dates.

```python
import ithax_ml as ix

p = ix.create("demand", task="forecasting")
p.add("sales.csv", "sales")
p.roles("sales", units="target", day="time", shop="group")  # one series per shop
p.split("sales", horizon=8, every="week", combine="sum")

a = p.train("ets")
b = p.train("lightgbm")
p.compare(a, b)
p.final_evaluation(a)
p.forecast(a, "sales")  # the 8 weeks after the last date
```

```
ithax-ml pattern sales units day --group shop     # trend, season
ithax-ml split sales --horizon 8 --every week --combine sum
ithax-ml train ets
ithax-ml backtest 1 --series Rome                 # what it said, beside what happened
```

In the browser, **Data** and **Model** lead through the same steps.

## Set the last periods aside

The last `horizon` periods are the locked test. Before them, the forecast is tried from several starts, each knowing only what came before.

A period is as long as the usual gap between your dates, unless you set another length. With one reading per second, `horizon=5` looks 5 seconds ahead, and `horizon=5, every="minute", combine="mean"` looks 5 minutes ahead. The app says this beside each number: "5 periods = 5 seconds". In Python, `p.split(...)["ahead"]` says it.

| Setting | Says |
| --- | --- |
| `every` | the length of a period, from a second to a year; found from the dates |
| `combine` | how to join rows of one period: `sum` for amounts, `mean` or `last` for prices |
| `gaps` | `zero` when no row means that nothing was sold |
| `delay` | how many periods late your data arrives |
| `level` | how many real values the range should hold, 0.8 unless you say otherwise |

## Pick a model

| Model | What it does |
| --- | --- |
| `baseline`, `last_value`, `season_average` | simple guesses that others have to beat |
| `ets` | smooths level, trend and season; a good first model |
| `arima` | past values and errors, a season, and columns known in advance |
| `ridge`, `lightgbm`, `xgboost`, `catboost`, `neural_network` | one model for all series, with other columns; `catboost` is an [optional part](../start/install.md#optional-parts) |
| `related` | 2 to 10 series together, such as income and spending |
| `past_network` | reads the past in order; for hundreds of series or long ones; needs [PyTorch](networks.md#install-pytorch) |
| `pretrained` | has learned from made-up series and needs no training; good for short histories |
| `average` | the average of two or three others, often steadier |

`pretrained` is Chronos-3 Synth by Amazon. The app asks before it downloads about 50 MB from huggingface.co, once. Your data stays on your computer. Without internet, get the file elsewhere and use `ithax-ml models add model.safetensors`.

## Columns you know in advance

Say for each column when its value is known:

| Use | Example |
| --- | --- |
| `ahead` | a promotion, a price you set, opening hours |
| `until_now` | visitors, or the weather |
| `fixed` | the size of a shop |

```
ithax-ml roles sales promo=ahead visitors=until_now size=fixed
```

To forecast, add rows for the coming periods with these columns filled in and the target blank. To see what another plan would bring, use **Try another plan** or `--plan promo=1`.

If you give measured weather the role `ahead`, scores look better than they will be, because a real forecast of the weather has errors too.

**Holidays** need no column. List a date and a name per line, with the same name every year: `--events days.txt`.

## Is it better, or chance?

The result says for example: "Tried from 10 starts between 2024-05-03 and 2024-08-20. By MAE: better, but this can be chance."

- `mase` below 1 means less error than the usual change from one season to the next.
- `wape` is the total error as a share of the total.
- When more than half of the values are 0, a forecast of 0 wins by most scores. Choose by `rmse`, or [give your costs](scores.md#make-your-own-score).
- When swings grow with the level, train with `--log-target`.

## Totals that add up

Name the columns above the series, such as the region of each shop: `ithax-ml split sales --levels region`. The forecasts of the shops then add up to those of the region. Only for amounts, not for averages or prices. The file marks totals in the column `sales_level`, so don't add up the whole file.

## Correct it by hand

You may know what the model can't: a trade fair, a strike, a large order. On **Deploy**, choose **Correct by hand** below a forecast. Your numbers stand beside the model's, each with a reason. Later, **Compare with what happened** says whether they helped.

```
ithax-ml corrections keep sales --run 3
ithax-ml corrections --help
```

## Use it

```
ithax-ml score --model demand@production --in sales.csv --out next.csv
```

The file is the history, and the answer is what follows. Over HTTP, the rows you send are the history.
