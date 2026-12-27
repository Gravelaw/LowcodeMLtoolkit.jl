# Dashboards

## Dashboards

Under Explore, "Dashboards" shows up to eight charts side by side. Press "Add to dashboard" under any chart, or make a dashboard first and add charts and single numbers there.

- Filters stand above the charts and act on all of them: ticks for labels, from and to for numbers and dates. A chart whose table does not have the column says "Not filtered by city". Click a bar or a box to keep its value, and the button "Show only Rome" below it sets the filter.
- "Add a number" makes a tile such as "Rows in May 2024: 1,204, 6% fewer than in Apr 2024". It takes the last complete month, week or other period.
- Drag the lower edge of a chart, or press the arrow keys on it, to make its row higher or lower. Two charts side by side share one height. A double click or Enter brings back the usual one. Heights stay in this browser.
- "More" on a chart has Edit, Up, Down, its width, Copy and Remove, "Add to report", and a test that fits it. "Full screen" shows the other tools of the chart, such as zoom, Table and Download.
- A dashboard keeps choices, never numbers, in `dashboards/` in the project. It always shows the tables as they are now, so a cleaning step changes its charts the next time it is opened. A chart that takes longer than 5 seconds is not drawn again by itself: it says what changed and has a button "Update". If a column is gone, its chart says which one.
- "Save as a page" makes one HTML file with the pictures and the numbers behind them. Filters do not work in it.

```python
p.add_to_dashboard("Fares", p.chart("passengers", "Pclass", "Fare"))
p.add_to_dashboard("Trips", p.one_number("trips", across="start:month"), width="full")
p.dashboard("Fares", [{"column": "Sex", "values": ["female"]}])
```

`ithax-ml dashboard Fares --filter Sex=female --filter Age=18..65` prints the sentences. `--add "Fares by class"` puts a saved chart on it.

Each kind can also be called by itself: `p.histogram`, `p.boxes`, `p.averages`, `p.grouped_bars`, `p.density` and `p.summarize`.

A sentence above each chart says what it shows, and the note below it which rows are left out. The width of the bars follows the rule of Freedman and Diaconis, rounded to a width that people count in. You can also set the number of bars. Three groups get a colour, and a dash, a shape or a line in the bar that says the same without colour. The others are named in the note, or make one grey part in stacked bars. Averages cannot be stacked, because they do not add up.
