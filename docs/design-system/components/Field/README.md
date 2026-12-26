One question with its answer: the label above, the control, and a hint under it.

- The label is a few plain words. The technical name goes in the hint.
- A default is a sound answer and is named by its real value ("Log loss"), never "Default".
- Label to field `--space-6`, field to field `--space-14`. The edge is `--control`, never `--line`.
- A list with more than 30 entries gets a search by itself.
- In code: `field(label, control, hint)`, `select`, `input` in `core.js`. A wrong value is marked by `blame`.
