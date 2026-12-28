# Changelog

What is new for people who use Ithax-ML, the newest version first. "Do again" says what to repeat after an update, because an older version gave a worse or a wrong answer.

A project made with one version opens in every later one. It may not open in an earlier one, and the app then says so.

## Not released yet

- "Is a share different?" on Explore: how large a share is, whether it differs from the one you expected, and whether the same people changed their answers.
- "Do two things go together?" can hold up to 10 other columns equal, and always shows the points of two numbers. For labels you can choose the exact test.
- "Do groups differ?" can compare all groups with one control, hold a value from before equal, and compare the same people at three or more times.
- "Which of two versions is better?" on Explore reads an A/B test: whether the visitors were shared out as planned, whether it is too early to decide, and how large the difference is.
- "How many rows do I need?" plans a test before you collect data, or says what your rows can show.
- "Do groups differ?" can also say whether a difference is small enough to ignore, and how sure it is that one average is larger. Averages can be compared by shuffling the groups when there are few rows.
- A regression can give the average of each group with the other factors held equal, and let the effect of one factor depend on another.
- A regression also takes counts, steps in an order such as mild to severe, amounts with a few rows far from the rest, and rows in groups that resemble each other.
- "Does it rise or fall from step to step?" on Explore looks for a trend over doses, grades or other steps in an order.
- "Do raters or instruments agree?" gives kappa for labels, and the limits of Bland and Altman for two instruments.
- "What does a survey say about everybody?" gives averages, shares and regressions with weights, layers and first units.
- "Is there a trend or a season?" can test whether the trend is more than chance.
- Two columns with two labels each can be compared inside layers, such as sites, and a regression can fill blanks 20 times instead of leaving rows out.
- A chart can be a map, with your own file of borders. Nothing is loaded from the internet.
- Notes on a chart, at a bar, a point, a line or a stretch. They move with zoom and appear in images, reports and dashboards. They replace the line at a value of your own.
- A regression leaves out a label that has a single row, or whose rows all lie in one cluster, and names it. Nobody can say how sure a number for it would be.
- Omega squared, Cramér's V and Cohen's dz for pairs now come with a 95% range.

**Do again:** tests of two labels with two values each and few rows. Until now the app changed to Fisher's exact test by itself. It now keeps chi-squared and warns you, so choose the exact test if you want it. Also regressions with a label that has a single row, or that lies in one cluster only: its p-value could be far too small.

## 0.2.0b1

The first beta.

- From a data file to a cleaned table, a chart, a test, a model or a forecast, in the browser, on the command line or in Python.
- Test rows are set aside before a model learns, and stay closed until you open them.
- Models can be compared, explained, registered, served and exported as a project that runs without the app.
- AI assistants that speak MCP can do the same work, within the limits you set.

**Came from GitHub before?** Run `uv tool uninstall lowcodeml` once, then install `ithax-ml` as the [README](https://github.com/Gravelaw/LowcodeMLtoolkit.jl#install) says. If you had extras, name them again, such as `ithax-ml[mcp]`. If an AI assistant is connected, run `ithax-ml mcp my-projects --setup` and paste the new text. Projects, saved models and scripts with `import lowcodeml` work as they are; `import ithax_ml` is the same thing under the new name. A folder that was packed to repeat a report may ask for Ithax-ML 0.1.0, which was only on GitHub: install this version instead.

**Do again:** add Excel files again that hold numbers with more than 9 decimals, if you added them before 27 December 2026. Earlier versions cut those numbers. Then make again what you built on them; the app marks it as out of date.
