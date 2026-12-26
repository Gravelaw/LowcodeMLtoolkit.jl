Rows to compare. Numbers stand at the right under their heading, with figures of equal width, and every row is a hairline apart.

- The chosen row has `--tint`, the row under the pointer `--panel`. No stripes.
- Better and worse are words in `--bad` or `--warn`, never colour alone.
- A wide table scrolls inside its panel; its first column and its heads stay. A shadow at the edge shows that there is more.
- A table of more than 320 pixels has a lower edge, a short bar in `--control`, to make it higher or lower. Its height is remembered.
- In code: `table(columns, rows, { picked, label, more, order })`. Give it an `order`, so that it stays sorted.
