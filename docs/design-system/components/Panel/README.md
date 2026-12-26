One part of a page on a white surface. The page behind it is `--page`, the panel `--bg` with a `--line` edge and no shadow.

- Inside `--space-20`, between panels `--space-20`, between its parts `--space-14`. Corner `--radius-12`.
- A panel never lies in a panel. A part of it gets a heading (`h3`) and room.
- Tools that do not fit go below the heading, at the left, never alone at the right.
- A panel with a large table or diagram has "Full screen" beside its arrow, in words. A chart has it among its own tools. Escape leads back.
- Panels keep their order, which follows the steps of the work.
- In code: `section(title, tools, ...body)`; `sizable` and `lowerEdge` for the lower edge, `fullScreen` for a head of your own.
