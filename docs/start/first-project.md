# Your first project

A shop wants to know which customers are about to leave. You will choose what to predict, train two models, find out which is better, and check the winner on rows it has never seen. It takes about fifteen minutes, and the customers are made up.

You need Ithax-ML [installed](install.md).

## 1. Open the practice project

In a [terminal](install.md#install-and-open), go to an empty folder for your projects and open the workbench:

```
ithax-ml ui
```

Press **Try it with practice data**. (The button shows only in a folder without projects.) A project opens with two tables: 3,000 customers and their 9,000 orders. You are on the page **Data**, looking at the columns of `customers`.

Each line is a column: its type, how its values are spread, and how many are blank. These matter here:

| Column | Know this |
| --- | --- |
| `left` | whether the customer has left, yes for about one in seven; the one to predict |
| `support_calls`, `contract` | they help to predict it |
| `age` | blank in some rows |
| `closing_fee` | known only once a customer has left |

## 2. Choose what to predict

Press **Choose what to predict**. Beside *Perhaps left?*, press **Choose it**, then **Next**. The second step asks what the model may learn from:

![The dialog asks whether you know closing_fee before a customer leaves, and lists the columns to learn from.](../images/learn-light.png)

The first question matters most: **Do you know closing_fee before left?** The shop charges this fee when somebody leaves. A model that sees it would be right almost every time in this table, and useless for customers who are still here. Press **No, leave it out**.

The app also asks whether the model will be used on later rows. For this first project, press **No, the order does not matter**. Leave the other questions as they are.

## 3. Set test rows aside

Press **Next**, leave the settings as they are, and press **Set aside**. The app locks away 600 rows, one in five. From now on, no chart, test or model sees them. The bar at the top shows them in gold.

The other 2,400 are split into five parts, called **folds**. Each part is predicted by a model that learned from the other four. These predictions are on **validation rows**: rows that the model didn't learn from.

![The table customers after the split: 2,400 rows to learn from in 5 folds, and 600 locked test rows.](../images/data-light.png)

## 4. Look before you train

Open **Explore**. Under **Worth a look** the app lists what stands out, in words. The first line says that customers with three or more support calls leave far more often than those who never called. Press **See the chart** to look closer.

![The page Explore lists findings about the customers.](../images/explore-light.png)

## 5. Train two models

Open **Model**. **Ithax-ML - Logistic regression** is already chosen: it is simple and fast, and a good first model. Press **Train**.

Then press the field under **Model**, choose **LightGBM - Gradient-boosted trees**, and press **Train** again. It builds many small decision trees, and is often stronger on large tables.

## 6. Compare them

![The two runs side by side, with the difference and its range.](../images/model-light.png)

**Log loss** measures how far the predicted chances are from what happened. Lower is better. The last line, *Always the average*, is what you would get without any model: both models beat it.

Logistic regression comes first, but beside the other run it says *could be chance*. The line shows the range of the difference, and zero lies inside it. The app's advice for such a case is to prefer the simpler model, so you keep run 0001.

## 7. Score the test rows, once

Open run 0001 and press **Score test rows**.

![The app asks for your name before it opens the test rows.](../images/ask-light.png)

The app asks for your name and whether you are done choosing. That is on purpose: if you went back and forth between models and test rows, you would pick the model that happened to suit those rows. Tick the box and press **Score test rows**.

Scroll down to the run. The log loss on the test rows is about 0.33, close to the 0.34 from before: the chances are as good for customers the model has never seen.

The page also says that the model finds only 11% of those who leave. It says yes only from a chance of 50%, and few customers reach that. Under **Rows you can handle**, choose how many customers you can call, and see how many leavers that finds.

## What next?

- Try the model on one customer: press **Predict new rows** and choose **Type a row by hand**
- Use it on a file: [Predict](../use/predict.md)
- Ask what the model relies on: [Explain a model](../model/explain.md)
- Try to beat it: [Find good settings](../model/tune.md)
- Bring your own file: [Add files](../data/import.md)
- Delete the folder `practice` when you no longer need it.

## The same on the command line

```
ithax-ml practice
cd practice
ithax-ml overview customers
ithax-ml roles customers left=target customer_id=id closing_fee=ignore
ithax-ml split customers
ithax-ml train logistic
ithax-ml train lightgbm
ithax-ml compare 1 2
ithax-ml evaluate 1
```

`compare` answers in one line for each run:

```
0001  Ithax-ML - Logistic regression       log_loss 0.3422 ± 0.018
0002  LightGBM - Gradient-boosted trees    log_loss 0.3567 ± 0.012  difference +0.01449, better in 1 of 5, within noise
```

Every command takes `--help`, and with `--json` it prints the full result for a script. If you did the steps in the browser first, use another folder: a project remembers its split and its runs, whichever way you made them.
