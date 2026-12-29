# Raters, surveys and trends

| Question | In Python | Method |
| --- | --- | --- |
| Do raters or instruments agree? | `p.check_agreement("scans", ["reader_one", "reader_two"])` | Cohen's or Fleiss' kappa; Bland-Altman limits for numbers |
| What does a survey say about everybody? | `p.survey_estimates("answers", "smokes", weight="w", layers="region", units="village")` | weighted estimates with linearised errors |
| Does it rise or fall over time? | `p.time_trend("sales", "sold", "day")` | Mann-Kendall with Sen's slope |
| Is a link the same inside each site? | `p.relate("stays", "arm", "healed", within="site")` | Mantel-Haenszel, Breslow-Day |

```
ithax-ml test agreement scans reader_one reader_two
ithax-ml test survey answers smokes --weight w --layers region --units village
ithax-ml test trend sales sold day
ithax-ml test columns stays arm healed --within site
```

## Raters and instruments

You need one column for each rater and one row for each thing that was rated.

- **Labels** give kappa: 0 is no better than chance, 1 is always the same. For grades, **Labels further apart count more** treats mild and severe as further apart than mild and moderate.
- **Two columns of numbers** give the average difference and the limits that hold 95% of single differences. Decide before you look how close is close enough. A high correlation is not agreement: two scales that always differ by 5 kg correlate perfectly.

## Surveys

- The **weight** says how many people each row stands for.
- Name the **layers** (strata) and the **first units drawn**, such as villages, if the sample was drawn that way. Without the units the ranges are usually too narrow.
- Use the filter here instead of removing rows first: the other rows still count for the ranges.

## Trends over time

Periods often resemble the ones before them, which makes chance look like a trend. The test allows for that, and takes out the season from two full rounds on. With fewer than 30 such periods, about one series in ten without a trend still seems to have one. The app says so.

## Inside each site

Rows are only compared with rows of the same site, so a difference between sites isn't taken for one between groups. A check says when the sites differ too much for one number.
