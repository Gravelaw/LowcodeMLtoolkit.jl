# Charts

Every chart in the workbench works the same way.

| To do this | Mouse | Keys (after Tab to the chart) |
| --- | --- | --- |
| Read a value | Point at it | Arrow keys |
| Keep the value beside its mark, also in images | Click. Click again to take it away | Enter |
| Zoom into an area | Drag over it. A flat or narrow area changes one axis only | `+` and `-` |
| Zoom at the pointer | Ctrl and wheel. After a click on the chart, the wheel alone | |
| Move the part that is shown | Shift and drag, or press **Move** first | Shift and arrow keys |
| See everything again | Double-click, or **Reset zoom** | `0` |
| Hide or show a series | Click its name in the legend. Double-click shows only that one | Tab to the name, Enter |

On a touch screen, tap to read a value, tap it again to keep it, and use two fingers to zoom and move. In a chart with several lines one label names the value of each.

**Adjust** opens the settings: the range and name of each axis, logarithmic axes, colours, names in the legend, the order and number of bars, the size of dots and text, a line at a value of your own, and a title for images. "Use these colours and text for all charts" keeps your look in this browser.

**Download** saves an image (PNG), a drawing (SVG) or the numbers (Excel or CSV). **Copy** copies the picture, or the numbers while the table is shown.

A chart of a large table draws 2,000 of its points. Zoom in, and the workbench loads the rows of that area. Charts in the saved report also show their values and zoom.

## Make a chart

Under "Ask a question", choose "Make a chart". Choose what goes across, and if you like what goes up, a summary and a colour. The chart that fits is drawn at once, and "Kind of chart" lists the others that the same columns can be.

| Chosen | You get | Also |
| --- | --- | --- |
| A date | A line of the number of rows | Bars; area; calendar |
| A date and a number | A line of the average | Bars; averages with their range; calendar |
| A date and a label as colour | A line for each of the three largest groups | Area, with the parts on top of each other; slope, from the first to the last whole period |
| A number | A histogram. Zoom in for finer bars | Density curve; cumulative curve; box plot; single rows. With a colour, the two curves compare up to three groups |
| A label | Bars | Dots on a line from zero, for many labels; treemap |
| A label and a number | A box plot. With a summary: bars | Box with many steps; violins; ridgelines; single rows; averages with their range; two dots with their distance |
| Two numbers | Points; from 20,000 rows a density grid | Points with a straight or a smooth line; distance from the straight line; hexagons; contour lines; bubbles, with a third number as their size |
| Two labels | Bars beside each other; above 6 by 6 a heatmap with like groups side by side | Stacked; shares of 100%; treemap in two levels; answers around a middle; two dots with their distance |

A date has "By" beside it: from each day to each year, or its weekday or hour. A chart by weekday puts all Mondays together, and an hour without rows keeps its place. "Columns that move together", "Groups compared on many columns" and "Every pair of numbers" (three to five) take a list of columns instead, under Options.

## One chart for each group

Under "A chart for each", choose a label. The same chart is then drawn for its largest values, up to 12, side by side and with the same axes, so a longer bar is a larger number everywhere. Zooming in one panel zooms all. "Its own in every panel" under Axes shows the shape of small groups better, but lengths can no longer be compared. Page up and Page down go to the same place in another panel. This works for lines, bars, histograms, box plots, averages, curves and points. All panels together draw at most 2,700 single rows, chosen at random.

If you know a chart by the name another program gives it, open "Find a kind of chart" and type it: boxenplot, px.violin and mark_rect all work. For a kind that is not drawn here it says what to use instead, and why.

Density curves, violins and ridgelines are smoothed. Under Options, less smoothing shows peaks that lie close together, and more hides accidents. They end at the lowest and the highest value, because no row lies beyond. A group with fewer than 20 rows shows its rows instead of a shape. Pointing at a curve says which share of the rows lies below that value; its height alone means nothing. Single rows come in two forms: a strip shakes them a little, a swarm sets them side by side and becomes a strip when there is no room. Both draw at most 200 rows per group, and fewer when there are many groups. A straight line has a band, the 95% range of the line and not of the points. A smooth line has none. "Distance from the line" puts the straight line at zero and shows how far each row lies above or below it. A line through these points that bends away from zero says that a straight line does not fit. Contour lines hold 50%, 80% and 95% of the rows.

Areas and treemaps show parts of a whole, so they take the number of rows or a total and refuse averages. "Answers around a middle" is for scales such as unhappy to happy, with up to seven answers. It knows the usual words and puts the middle answer on both sides of zero; with other words, name it under "Answer in the middle". A slope leaves out a first or last month that is not complete. On a calendar a day without rows is empty, which is not the same as zero. Bubbles are single rows, at most 200.

"Save this chart" keeps your choices under a name, in `charts.json` in the project. No numbers are saved, so a saved chart always shows the table as it is now, after cleaning too.

```python
c = p.chart("passengers", "Pclass", "Fare")  # c["kind"] is "box", c["kinds"] lists what else fits
p.chart("trips", "start:weekday", colour="start:hour")
p.chart("passengers", "Pclass", colour="Sex", kind="share", options={"order": "name"})
p.save_chart("Fares by class", c)
p.open_chart("Fares by class")["result"]["sentence"]
```

`options` are `order` ("size" or "name"), `groups` (at most 30), `bars` of a histogram, `shows` ("range" or "spread") of averages, `method` of a clustermap, `parts` ("share" makes each period of an area 100%), `middle` of a scale of answers, and `week` ("sunday") of a calendar. `also="weight"` names the second number of bubbles and of two dots. `panels="region"` draws the chart for each region, and the option `axes="own"` gives each its own axes. On the command line: `ithax-ml chart passengers --across Pclass --up Fare --save "Fares by class"`, then `ithax-ml chart --open "Fares by class"`. `--list` and `--find boxenplot` do what they say.
