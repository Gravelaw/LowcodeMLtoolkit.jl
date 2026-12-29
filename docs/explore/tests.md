# Statistical tests

On **Explore**, choose a question such as **Is a difference real?**. Each answer has one plain sentence, the estimate with a 95% range, an effect size, the exact p-value, the checks, and code to repeat it with SciPy or statsmodels.

| Question | In Python | Method |
| --- | --- | --- |
| Do two groups differ? | `p.compare_groups("passengers", "Fare", "Survived")` | Welch's t-test |
| Do several groups differ? | `p.compare_groups("passengers", "Fare", "Pclass")` | Welch's ANOVA, Games-Howell pairs |
| Do several groups differ from one control? | add `control="placebo"` | Dunnett's comparisons, with the own spread of each group |
| Do groups differ, given the value from before? | add `baseline="pressure_before"` | analysis of covariance (ANCOVA) with HC3 errors |
| Same people measured twice? | add `pair="person"` | paired t-test |
| Same people measured three times or more? | add `pair="person", method="rank"` | Friedman, with Wilcoxon pairs |
| Skewed values, or a few very large ones? | add `method="rank"` | Brunner-Munzel; Wilcoxon for pairs; Kruskal-Wallis for several groups |
| Fewer than 10 rows in a group? | add `permutation=True` | the same, by shuffling the groups |
| Is a difference small enough to ignore? | add `equal_within=5` | two one-sided t-tests (TOST) |
| How sure is it that one average is larger? | add `chances=True` | Bayes' rule with weak assumptions |
| Does it rise or fall from step to step? | `p.compare_steps("stays", "healed", "dose")` | Cochran-Armitage for a share, Jonckheere-Terpstra for a number |
| Is a share different? Which version is better? How many rows do I need? | see [Shares and A/B tests](ab-tests.md) | Wilson, McNemar, chi-squared |
| Do two labels go together? | `p.relate("passengers", "Sex", "Survived")` | chi-squared. Add `exact=True` for Fisher's exact test |
| Do two numbers move together? | `p.relate("passengers", "Age", "Fare", method="spearman")` | Pearson, Spearman or Kendall |
| The same, others held equal? | add `factors=["Pclass", "Sex"]` | partial correlation (Pearson) |
| What goes with an outcome, others held equal? | see [Regression](regression.md) | linear, logistic, counts, steps, robust |
| Do raters agree? What does a survey say? Is there a trend over time? | see [Raters, surveys and trends](special-tests.md) | kappa, Bland-Altman, weighted estimates, Mann-Kendall |
| Do two arms differ over several visits? | `p.compare_visits("trial", "pressure", "patient", "arm", "week", baseline="before")` | mixed model for repeated measures |
| How long until something happens? | see [Time until something happens](../model/survival.md) | Kaplan-Meier, log-rank, Cox |

```
ithax-ml test groups passengers Fare Pclass --rank
ithax-ml test groups trial pressure arm --control placebo
ithax-ml test columns passengers Age Fare --equal Pclass,Sex
ithax-ml test steps stays severity dose --order low,middle,high
```

## Compare groups

- **One control group.** When only the comparisons with one group matter, name it. There are fewer comparisons, so smaller differences show. The app never guesses which group it is.
- **A value from before.** The answer compares people who started alike, which is more exact than comparing the change. Use a value from before the groups began to differ. A check warns you when one difference doesn't fit all.
- **Small enough to ignore.** "Not different" doesn't mean "equal". Give the largest difference that doesn't matter to you, in the unit of the column. The answer is yes only when the whole 90% range lies inside it.
- **How sure is it?** You get a chance and how much larger, but no p-value, so nobody picks the nicer of the two.
- **From step to step.** The order of the steps finds a steady trend with fewer rows. For words the app asks for the order, unless you gave it on the Data page.

## Before you believe a result

- **Say what size matters.** With `smallest_effect=5`, a comparison of averages says whether the difference is large enough, too small to matter, or undecided.
- **One row per person.** If people have several rows, a comparison of averages counts each row and only warns you: its p-value can be far too small. Use a table with one row per person, or `regression` with `cluster`. A comparison by rank gives no p-value until you say which row counts: `one_row="first"`, `"last"` or `"average"`. For both, say which column names the person: `ithax-ml roles trial patient=group`.
- **A group in which nobody, or everybody, has the outcome** stops a logistic regression. Join it with another label or leave its rows out.
- **Read the checks.** The app never changes the method silently. With few rows, for example, chi-squared stays and a check proposes the exact test.
- **Held equal is not a cause.** A partial correlation, or a regression, can't hold equal what your table doesn't have.

## Many tests

Each test is logged with its settings. `p.test_log()`, or `ithax-ml test log`, shows them with p-values that allow for how many there were (Holm).

Give tests that belong together the same name, and they are adjusted among themselves:

```
ithax-ml test groups passengers Fare Pclass --question fares
ithax-ml test question fares --close --adjust fdr
```

Closing the list ends it. Only then can you choose the false discovery rate, which finds more; on average, at most one in twenty of its findings is chance.

**Do again** repeats a test with the same settings and says whether the numbers or the table changed.

## The first table of a study

**How do the groups compare at a glance?** puts one row per column beside one figure per group: median and quartiles, mean and SD, or number and share.

```
ithax-ml describe patients age sex --by arm --one-row last
```

- For two groups you also get the standardized difference. Unlike a p-value, it doesn't grow with the number of rows.
- P-values are off. `p_values=True` in `p.describe_groups` adds them, and each goes into the log.
- Numbers under 5 are pointed out, because so few rows can identify a person.

## Two arms over several visits

You need one row per patient and visit, two arms with at least 10 patients each, and 2 to 10 visits. If your table has one column per visit, [turn columns into rows](../data/reshape.md) first.

- Choose the visit that counts before you look. Otherwise the last one is used.
- Patients who miss a visit stay in. That is fair only if the values you have explain why it is missing.
- **Method, checks and code** gives the same model for the R package mmrm. Averages per arm can differ from R's emmeans, which weighs labels equally; differences between the arms don't.

```
ithax-ml test visits trial pressure --patient patient --arm arm --visit week --baseline before
```
