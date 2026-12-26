The way through the app: the project, five pages in the order of the work, and the tables. It is dark in both themes, so the work stays the brightest part.

- Only the `--side-…` tokens are used on it, also for the focus ring.
- Five pages and no more. Something new gets a place on one of them, or an entry in the search.
- It folds to 64 pixels, can be made wider, and becomes a bar at the top below 1000 pixels.
- The table that the page is about looks like the open page, on Data, Explore and Model.
- Below a table stand the words for what uses it: Explore, model, test rows, live model. They are a button of their own, at least 24 pixels high, that opens a menu with whole sentences and links. A table that nothing uses has no such line.
- A table that is being worked on has a word in place of its row count, such as "Training", and a thin bar for how far it is. The bar never stands without the word, and gold is not used for it.
- A table made from another one stands below it, `--space-14` further in. A copy of a copy stands no deeper and says "from" with the name.
- A long name takes a second line, because copies differ at the end of their names.
- In code: `bar()` in `app.js`, and `menu-tables.js` for the tables.
