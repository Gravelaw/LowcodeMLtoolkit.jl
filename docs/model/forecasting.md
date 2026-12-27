# Forecasting

Use this when the question is "what comes next?" and one column holds dates. The Model page does all of it too.

```python
import ithax_ml as ix

p = ix.create("demand", task="forecasting")
p.add("sales.csv", "sales")
p.roles("sales", units="target", day="time", shop="group")  # the group names the series and is optional
p.time_pattern(
    "sales", "units", "day", group="shop", every="week", combine="sum"
)  # trend, season, autocorrelation
p.split("sales", horizon=8, every="week", combine="sum")

a = p.train("ets")
b = p.tune("lightgbm", {"max_depth": [3, 5]})
p.compare(a, b)
p.backtest(a, "Rome")  # what it said for each window, beside what happened
p.final_evaluation(a)
p.forecast(a, "sales")  # the 8 weeks after the last date in the table
```

## Dates and gaps

The length of a period is found from the dates, or set it with `every`: 1 or 10 seconds, 1, 5, 10, 15 or 30 minutes, hour, day, weekday, week, month, quarter, year, or plain numbers. When several rows share a period, say how to combine them: `combine="sum"` for amounts, `"mean"` or `"last"` for prices and levels. Periods without rows count as unknown. Use `gaps="zero"` when no row means nothing was sold.

## The split

The split has no random part. The last `horizon` periods are the locked test. Before them, the forecast is tried from several starts, and each time it only knows what lay before that start.

- `folds` is the number of starts. Left out, it is as many as fit, up to 10. The first one has three seasons before it, or two in a short history.
- `step` is the distance between two starts. Left out, it is a little more than the forecast is long, such as 25 for 24 hours. So the starts move through the day, and not all of them are at midnight.
- `delay` says how many periods late your data arrives. With `delay=2`, the two periods just before a forecast count as not yet known, and a new forecast skips the two periods after the last value.
- `level` is the share of values that the range should hold, 0.8 unless you say otherwise. A high share needs many starts or series: 20 together for 0.95.

| Model | What it does |
| --- | --- |
| `baseline` | repeats the last season |
| `last_value` | repeats the last value |
| `season_average` | the average of the last `seasons` (4), such as this hour and weekday over four weeks; `periods` gives another season than that of the split, such as 168 for a week of hours |
| `ets` | exponential smoothing; level, trend and season are chosen per series |
| `arima` | past values and past errors, with a season and with columns known in advance; orders are chosen per series |
| `related` | 2 to 10 series together, each from the past of all of them (VAR) |
| `ridge`, `lightgbm`, `xgboost` | one model for all series, from past values, rolling averages, the same season before, the calendar and other columns |
| `neural_network` | the same table, read by a neural network; for many series or a long history |
| `past_network` | a neural network that reads the past of each series in order and gives all periods at once; for hundreds of series or long ones; needs PyTorch to train |
| `pretrained` | a model that learned from made-up series before it saw yours; good for short histories; nothing is trained; needs one download of 50 MB |
| `custom_network` | a [network that you draw](networks.md), over the same table or over the whole past; needs PyTorch to train |
| `average` | two or three of the others, each with the same share |

## Columns you know in advance

Say for each other column when its value is known, by the use you give it: `p.roles("sales", promo="ahead", visitors="until_now", size="fixed")`.

- `ahead`: you know it for the periods to forecast, such as a promotion, a price you set or opening hours. `ridge`, the boosted trees, the networks and `arima` use it.
- `until_now`: you only know it afterwards, such as visitors or the weather. The model sees the last known value and how old it is. Only `ridge`, the boosted trees, the networks and, for a single series, `related` use it.
- `fixed`: it never changes for a series, such as the size of a shop. Again only `ridge`, the boosted trees and the networks use it.

To forecast, add rows for the coming periods with these columns filled in and the target left blank. When one is missing, the app names the series and the dates and makes no forecast. `p.forecast(run, "sales", {"promo": 1})` asks what would come with another plan, as `--plan promo=1` does on the command line and "Try another plan" on the Deploy page. A difference between two plans does not prove that the plan is the cause.

Give a column with the measured weather the use `ahead` only if you will have a forecast of it. The scores then look better than they will be in use, because they were made with the weather that really came. The run says so.

## Holidays and events

Holidays and events need no column: `p.split("sales", horizon=14, events={"2024-12-25": "Christmas", "2025-12-25": "Christmas"}, before_events=2)`, or `--events days.txt` with a date and a name in each line. Give a day the same name every year, and list those to come too. `before_events` and `after_events` count the days around them apart.

## ARIMA

ARIMA finds its orders by itself, or you give them: `params={"orders": "1,1,1,0,1,1"}`, which are past values, differences and past errors, then the same for the season. It learns from the last 5,000 periods of each series, and the run says so when there were more.

- It says what a column does: "Each day with promo raises sales by 110 (99.7 to 121)." The brackets hold the true value in 95 of 100 cases if the model is right. With `log_target=True` it is a percentage.
- A season of more than 24 periods, or two seasons at once, is drawn with waves. A season needs three repeats in the history.
- On newer data the orders stay and the weights are learned again. A history that is shorter than in training uses the saved weights, and a new series gets orders of its own. Both are noted.
- It needs ten known periods for each column, and at most 10% of the periods may be unknown. A series for which that does not hold repeats its last season and is named. With too few periods for every holiday, all listed days share one weight.
- It learns each series alone, which takes about a quarter of a second for each series and start.

## Totals that add up

Say which columns lie above the series, such as the region of each shop: "Also show totals by" when you set the last periods aside, `p.split("sales", horizon=14, levels=["region"])` or `ithax-ml split sales --levels region`. Each shop is forecast and added up, so the shops of a region always give its total, and the total of all comes along. The range is made for each total from the errors of that total: adding up the ends of the ranges of the shops would make it far too wide, because not all are wrong in the same direction. In a forecast, the column `sales_level` says whether a row is a shop, a region or `all`, so do not add up the whole file. Choose a total under "Series" to see its chart. This works with every model, and only for amounts: averages, prices and rates do not add up. A shop that changed its region is refused.

## Related series

`p.train("related")` forecasts 2 to 10 series together, such as income, spending and unemployment: each follows from the last values of all. With a single series, up to nine columns of numbers with the use `until_now` take the place of the others. They are forecast along, but not scored. `lags` is the number of past values, 1 to 6, chosen by itself. When most levels drift, it learns from the changes between periods. It needs every value up to the same period, and five known periods for each weight, and it knows no season. That one series helps to forecast another does not prove that it is the cause.

## A neural network

A neural network in the place of the trees needs no other step: blanks become 0 with a column that marks them, and columns are scaled, both learned anew at each start. It learns until the error on the latest eighth of the starts no longer falls, so it never stops by what comes later. Its answer is the middle unless you choose another goal. On 100 public hourly series its error was 12% lower than that of LightGBM, and on 200 monthly ones 2% lower; on a single short series, smoothing or ARIMA is the better start. The range comes from the errors at the starts, as for every model. In the network builder, the columns of the forecast stand beside your drawing.

## A network over the whole past

`p.train("past_network")` does not read a table of past values and averages. It reads the last two or three seasons of a series in order, up to 512 values, together with what is known in advance about each period to forecast, and says all periods at once. On 100 public hourly series its `mase` was 0.73, and on 200 monthly ones 0.92. Learning takes one to three minutes for each start on long data, so the page says how long to expect. It needs at least 200 stretches of the past to learn from; with fewer, use smoothing. `lags` sets how many past values it reads, and `seeds` averages up to 5 networks. Known as TiDE.

## A pretrained model

`p.train("pretrained")` uses Chronos-3 Synth (tiny), made by Amazon, licence Apache 2.0. It learned from made-up series only, and learns nothing from your data: it reads the past of each series, the columns you know in advance and those you know only afterwards, and answers. In our trials it was clearly better than LightGBM on 3 of 4 sets of series and never clearly worse. The app has its own code for it. With the real weights it gives the same middle as the official package (chronos-forecasting 3.0.0, without its extra passes) in 21 trials on made-up series, to within 0.001% of the spread. The levels farthest out can differ by rounding when the numbers of a series are very large or very small. Its weights are not part of the app. The Model page asks before it downloads them, once for all projects: about 50 MB from huggingface.co. Your data stays on your computer, and afterwards it works without the internet. Elsewhere: `ithax-ml models get`, or `from lowcodeml import pretrained; pretrained.get(yes=True)`. If this computer has no internet, get `model.safetensors` on another one and use "I have the file" or `ithax-ml models add model.safetensors`. The app checks the file against a checksum it holds and refuses any other. An assistant can use the model, but never downloads it. Registered versions and exports take a copy of the weights and the licence along. It gives the middle or a level (`objective="quantile"`), not the average, and at most 1,024 periods. There is nothing to tune, and no importance to show. 100 series take about 3 seconds per start. `lags` sets how many past values it reads: 2,048 unless you say otherwise. `ithax-ml models remove` deletes the download.

To change it, open the network builder and begin with "Whole past", "Straight lines" or "Trend and rest". The block "Readings over time" gives the past or the periods ahead, "A line per period ahead" gives each period numbers of its own, "Cut into lines" makes pieces such as weeks, and "Average of neighbours" finds the trend. A drawing that reads the whole past only works in a forecasting project.

## An average

An average is often steadier than one model: `p.train("average", params={"models": ["ets", "arima"]})`. Settings of a member have its name in front, such as `arima.orders`. A member that is worse than the simple guess is left out and named. The range and the verdict come from the errors of the average itself. `p.tune(stack=True)` also tries the average of the best kinds.

## A day and a week

With hours, both seasons count when the history before the first start holds two weeks: `season="24, 168"`, found by itself. Minutes follow the hour and the day (`"60, 1440"`), seconds the minute and the hour. A season can hold up to 10,080 periods, a week of minutes. `time_pattern` then shows the usual day and the usual week. `ets` keeps only the first season and says so.

## Things that rarely sell

When more than half of the values are 0, a forecast of 0 wins by `mae`, `wape`, `mase` and `smape`. The split and the run say so. Choose by `rmse`, or give your costs. Each run also compares the sum of its forecasts with what really came, and a promotion checks that the first is neither under half nor over twice the second.

## The simple guess

Every model is compared with the best of a few guesses that need no model: the last value, the last season, and the average of the last four seasons. With hours, both the day and the week count as a season. The same guess is used on the test rows and before a promotion.

## Better, or chance?

The result says for example: "Tried from 10 starts between 2024-05-03 and 2024-08-20. By MAE: better, but this can be chance." Starts that lie within one forecast length count as one, because they saw nearly the same values. With fewer than five separate starts there is no verdict, and the split says so before you train. When one start makes up more than a quarter of the whole error, the result names its day.

## Read the scores

`mase` below 1 means the forecast is off by less than the usual change from one season to the next. `wape` is the total error as a share of the total. The shaded range is made to hold the real value 8 times in 10; its width comes from the errors in the validation windows. It is called wrong only when chance does not explain the difference.

- `time_pattern` calls something a season only when it repeats more than chance alone would. Averages per month of three years of noise also differ.
- `time_pattern` averages the rows of one period, which suits prices, levels and positions. Use `combine="sum"` for amounts.
- Data can come in bursts, such as games on some days. When fewer than half of the periods have rows, `time_pattern` takes a longer period and says so. If you set `every` yourself, it shows the values but no trend or season, because those would only describe the gaps.
- A short history, or one series that stops before the others, gives a note with the forecast.
- When swings grow with the level, train with `log_target=True`.
- A column with no use, or with the use `feature`, is left out, and the run names it.
- Table steps also apply to a new history, so a formula may use the target here.

## Corrections by hand

You may know what the model cannot: a trade fair, a strike, a large order. On Deploy, make the forecast and choose "Correct by hand" below it. The forecast is kept as it is, and your numbers stand beside it, each with a reason and a name. Once the periods are over, "Compare with what happened" reads the new table and says, for example: "Your 14 corrections lowered the error from 12% to 9%. 10 came closer to what happened, and 4 ended further away." It also says when this can still be chance: that is a sign test, how often a coin would be as uneven. With several people or reasons, it shows each of them. The error is the total error as a share of the total (`wape`) over the corrected periods. Models never learn from corrections, and locked test rows stay out until the final evaluation.

```python
kept = p.keep_forecast(run, "sales")
p.correct_forecast(
    kept, [{"time": "2024-05-01", "series": "Oslo", "value": 120, "reason": "a fair"}], by="Ann"
)
p.write_forecast(kept, "plan.csv")  # or fill in your_number and reason with Excel,
p.correct_forecast(kept, "plan.csv", by="Ann")  # and take it over
p.compare_forecast(kept, "sales_until_june")["result"]["words"]
```

On the command line: `ithax-ml corrections keep sales --run 3`, then `set`, `write`, `read`, `compare` and `list`.

## In use

Give the model a history and it forecasts what follows: `ithax-ml score --model demand@production --in sales.csv --out next.csv`. Over HTTP, the rows you send are that history. `ithax-ml drift` works differently for a forecaster: it forecasts the last periods of the new rows from the rows before them, and compares the error with validation. Streams, reasons per row and output contracts do not apply.

On the command line: `ithax-ml pattern sales units day --group shop`, `ithax-ml split sales --horizon 8 --every week --combine sum`, `ithax-ml train ets` and `ithax-ml backtest 1 --series Rome`.
