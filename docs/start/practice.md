# The practice data

3,000 made-up customers of a shop and their 9,000 orders, the same on every computer. Nothing is downloaded.

| Column | Know this |
| --- | --- |
| `left` | whether the customer has left; the one to predict, yes for about one in seven |
| `support_calls`, `contract` | they help to predict it |
| `age` | blank in some rows |
| `closing_fee` | only known once a customer has left, so a model must not use it |

Open it with **Try it with practice data**, `ithax-ml practice` or `ix.practice()`. It makes the folder `practice`; delete the folder to remove it.

[Your first project](first-project.md) uses this data.
