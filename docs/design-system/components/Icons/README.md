The icons of the app: thin lines on a grid of 24, all with the same stroke, in the colour of the words beside them.

- An icon stands in front of a word and repeats it. Alone it is used only for closing, folding, zooming and the star of a favourite, and then it has a name for screen readers.
- Only a switch may be filled, and only while it is on. In code: `star(app, run)` in `run-notes.js`, 28 pixels wide, with `aria-pressed`.
- 18 pixels in the menu and headings, 16 in a button.
- A new icon is drawn on the same grid with one path and round ends, and added to `icons.js`. No pictures from other sets.
- In code: `icon(name, size)` in `icons.js`.
