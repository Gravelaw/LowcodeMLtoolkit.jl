# The practice data

## No file at hand?

On the page of an empty workspace, press "Try it with practice data". It opens a project with 3,000 made-up customers of a shop and their 9,000 orders, the same on every computer. Nothing is downloaded. About one in seven customers has left, and the question is who will be next. Two columns help with that, others do not, some ages are blank, and `closing_fee` is only known once a customer has left: the app asks you about it when you choose what to predict. `ithax-ml practice` and `ix.practice()` make the same project, or open it if it is there. To remove it, delete its folder `practice`.

```
ithax-ml practice
cd practice
ithax-ml overview customers                       # what stands out
ithax-ml roles customers left=target closing_fee=ignore
ithax-ml split customers
ithax-ml train lightgbm
```
