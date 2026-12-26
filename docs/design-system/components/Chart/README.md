A picture of an answer, always with its numbers as a table, a note on which rows it shows, and the same tools under it.

- The title says what is shown. The axis has its name at the top, not turned.
- Words in a chart are `--soft`, values `--ink`, grid `--line`, axis `--control`. Words never have the colour of a series.
- Bars start at zero and have round ends of 4 pixels; lines are 2 pixels; touching parts have a gap in `--bg`.
- The tools stay grey until the reader turns to the chart. Reading, zooming and moving also work with keys.
- A chart that can fill a height has the same lower edge as a table. It is drawn anew and never stretched. A chart with a line per thing never gets lower than its words need.
- One axis per direction. Two measures are two charts.
- In code: `chart({ title, svg, data, legend, keep, note })` with a drawing from `charts.js`.
