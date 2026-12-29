# Charts

On **Explore**, choose **Make a chart** and say what goes across, and if you like what goes up and a colour. The chart that fits is drawn at once. **Kind of chart** lists the others.

| Chosen | You get | Also |
| --- | --- | --- |
| A date | A line of the number of rows | Bars, area, calendar |
| A date and a number | A line of the average | Bars, averages with their range, calendar |
| A date, with a colour | A line for each of the three largest groups | Area, slope |
| A number | A histogram | Density curve, cumulative curve, box plot, single rows |
| A label | Bars | Dots on a line, treemap, [map](maps.md) |
| A label and a number | A box plot | Violins, ridgelines, single rows, averages with their range, [map](maps.md) |
| Two numbers | Points, or a density grid from 20,000 rows | A straight or smooth line, hexagons, contour lines, bubbles |
| Two labels | Bars side by side, or a heatmap | Stacked, shares of 100%, treemap, answers around a middle |

Know a chart by another program's name? Type it under **Find a kind of chart**: boxenplot, px.violin and mark_rect all work.

## Read and zoom

| To do this | Mouse | Keys, after Tab to the chart |
| --- | --- | --- |
| Read a value | Point at it | Arrow keys |
| Keep the value in view | Click | Enter |
| Zoom | Drag over an area, or Ctrl and wheel | `+` and `-` |
| Move | Shift and drag | Shift and arrow keys |
| See everything again | Double-click | `0` |
| Read the notes | They stand on the chart | `N` goes from note to note |
| Hide or show a series | Click its name | Tab to the name, Enter |

**Adjust** changes axes, colours, order, names and titles. **Download** saves an image, a drawing (SVG) or the numbers.

## Notes on a chart

Under **Adjust**, write a note and say where it stands: at a bar, at a point, along a line, or over a stretch such as March to May. A note stays at its value when you zoom, and appears in images, in the report and on dashboards. When new data no longer has its place, the chart says so. A chart can have up to 20 notes.

```python
p.chart("trips", "start:month", notes=[{"text": "Strike", "x": "2024-03", "x_to": "2024-05"}])
```

```
ithax-ml chart trips --across start:month --note "x=2024-03: Strike"
```

## One chart for each group

Choose a label under **A chart for each**. Up to 12 charts appear side by side with the same axes, so you can compare lengths.

## Read them right

- Large tables draw a sample of 2,000 points. Zoom in to load all rows of that area.
- Curves and violins are smoothed. Change the smoothing before you trust a small peak.
- The band around a straight line is the range of the line, not of the points.
- Averages can't be stacked, because they don't add up.
- An unfinished first or last month is drawn hollow.

## Save and reuse

**Save this chart** keeps your choices, not the numbers. A saved chart always shows the table as it is now. Put it on a [dashboard](dashboards.md) or in the [report](report.md).

```python
c = p.chart("passengers", "Pclass", "Fare")  # c["kinds"] lists what else fits
p.chart("trips", "start:weekday", colour="start:hour")
p.chart("passengers", "Pclass", colour="Sex", kind="share")
p.save_chart("Fares by class", c)
```

```
ithax-ml chart passengers --across Pclass --up Fare --save "Fares by class"
ithax-ml chart --open "Fares by class"
```
