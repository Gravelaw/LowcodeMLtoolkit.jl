# Statistical tests

Each result holds the question, the method, the estimate with a 95% interval, an effect size, the exact p-value, the row counts, the checks, one plain sentence and code to repeat it with SciPy or statsmodels.

| Question | Call | Method |
| --- | --- | --- |
| Do two groups differ? | `p.compare_groups("passengers", "Fare", "Survived")` | Welch's t-test |
| Do more than two groups differ? | `p.compare_groups("passengers", "Fare", "Pclass")` | Welch's ANOVA, Games-Howell pairs |
| Same people measured twice? | add `pair="person"`, or `pair=["site", "person"]` when both together name somebody | paired t-test, or Wilcoxon with `method="rank"` |
| Skewed values, or a few very large ones? | add `method="rank"`, for 2 to 20 groups | Brunner-Munzel for two groups; Kruskal-Wallis and Brunner-Munzel pairs (Bonferroni) for more |
| Fewer than 10 rows in a group? | add `method="rank", permutation=True` | the same, with up to 9,999 shuffles instead of the t distribution |
| Do two arms differ over several visits? | `p.compare_visits("trial", "pressure", "patient", "arm", "week", baseline="before")` | mixed model for repeated measures: own spread per visit, own correlation per pair of visits, REML, Satterthwaite |
| Do two labels go together? | `p.relate("passengers", "Sex", "Survived")` | chi-squared, or Fisher for small 2 by 2 tables |
| Do two numbers move together? | `p.relate("passengers", "Age", "Fare", method="spearman")` | Pearson, Spearman or Kendall |
| Effect of one factor, others held equal? | `p.regression("passengers", "Survived", ["Age", "Sex", "Pclass"])` | linear with HC3 errors, or logistic. A label is compared with placebo, control, none or no if it has one of these, else with its most common value. Choose another with `references={"Sex": "male"}` |
| How long until something happens? | `p.survival_curves("patients", "days", "died", group="arm")` | Kaplan-Meier curves, log-rank test, hazard ratio for two groups |
| The same as a table for a paper | `p.survival_table("patients", "days", "died", "arm")` | one row per group, with hazard ratios from Cox models |
| What makes it happen sooner, others held equal? | `p.survival_factors("patients", "days", "died", ["age", "arm"])` | Cox regression with Efron's ties. Add `within="hospital"` to compare only inside each hospital |
| Rows come in clusters? | add `cluster="ward"`, or several columns, to `regression` | cluster-robust errors |

## The first table of a study

On Explore, "How do the groups compare at a glance?" puts one row per column beside one figure per group: median and quartiles, mean and SD, or both, and for labels the number and share of the rows.

```python
p.describe_groups("patients", ["age", "sex", "pressure"], "arm")
p.describe_groups("patients", group="arm", one_row="visit", visit_column="week", visit="8", figures="mean")
```

- For two groups it adds the standardized difference: how many standard deviations lie between them. Unlike a p-value it does not grow with the number of rows.
- P-values are off. With `p_values=True` each column is tested as above, by rank for medians and with Welch's test for means, and each test goes into the log under one name.
- If a column with the use Group shows that people have several rows, each person counts once. Say which row stands for them: `"first"`, `"last"`, `"visit"`, or `"all"` to count every row. Until then the first one is shown, without p-values.
- Numbers under 5 are pointed out, because so few rows can identify a person.

On the command line: `ithax-ml describe patients age sex --by arm`, with `--one-row last` or `--visit week=8`.

## The same people at several visits

"Do two groups differ over several visits?" needs one row per patient and visit, two arms and 2 to 10 visits. If your table has one column per visit, turn those columns into rows first. Patients who miss a visit stay in: their other visits count. That is fair only if the values you have explain why a visit is missing.

- Choose the visit that counts before you look; the last one is used if you do not. Its p-value goes into the log. The ranges of the other visits are not adjusted.
- "Method, checks and code" gives the same model for the R package mmrm.
- With other factors, such as sex, the average of each arm holds them at their average in your table, so it describes the patients that you have. R's emmeans weighs each label the same unless you ask for `weights = "proportional"`, so its averages can differ. The differences between the arms do not.
- The model needs 10 patients per arm. If it does not settle on an answer, the app says so and never changes to a simpler model by itself.

On the command line: `ithax-ml test visits trial pressure --patient patient --arm arm --visit week --baseline before`.

- **The method never changes silently.** A failed check is reported. You choose what to do. The one exception is Fisher's test, which replaces chi-squared in small 2 by 2 tables, and the result names it.
- **Say what size matters first.** With `smallest_effect=5` the result says if the difference is large enough, too small to matter, or undecided.
- **Repeated ids are refused**, because the rows are not independent. When a column such as `video_id` has several rows per value, the checks say so, because the p-value can then be far too small. Test a table with one row per value, or use `cluster` in a regression.
- **Ranks answer in chances.** "A value from trt2 is larger than one from trt1 84% of the time." The range and the p-value come from the same calculation, so they cannot disagree. For the same people measured twice you get the typical difference and its range.
- **Several rows of one person.** Give the column that names the person the use Group. The comparison by rank then shows no p-value until you say which row stands for each person: `one_row="first"`, `"last"` or `"average"`.
- **Every test is logged** with all its settings, the statistic, the size of the effect, the versions and a fingerprint of the table. `p.test_log()` and the list of tests under the answer on Explore show them with p-values that allow for how many tests there were (Holm).
- **Tests that belong together.** Give them the same name under "Belongs to question", or `family="fares"` in Python. Their p-values are then adjusted among themselves. Once you have done all tests of a question, close its list. A closed list takes no more tests, and only then you can choose the false discovery rate instead: it finds more, and about one in twenty of its findings is chance. Holm keeps the chance of even one false finding at 5% or less. The log shows when a list was closed, opened again and adjusted in another way. "Do again" also works after a column got a new name.
- **Do it again.** "Do again" beside a test opens its form with the same settings. The answer says whether the numbers are the same, and whether the table has changed since. On changed data it counts as a new test.

```
ithax-ml test groups passengers Fare Pclass --rank --question fares
ithax-ml test columns passengers Age Fare --method spearman
ithax-ml test regression passengers Survived Age Sex Pclass
ithax-ml test log fares
ithax-ml test again 3
ithax-ml test question fares --close --adjust fdr
```
