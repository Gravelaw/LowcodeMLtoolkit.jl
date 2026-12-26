Asks about a file before anything is imported: where the column names are, or what to do with values that do not fit the table before.

- It stands below the name of the file in "Add data", not in a second dialog. Several files can each have their own.
- The notice asks, says that nothing was imported yet, and shows what the answer depends on: the first rows of the file, or examples per column.
- The likely answer takes one press. The button says what happens: "Yes, import from row 4".
- One list per column when columns differ. From four columns on, a list above them sets all at once.
- A query or combination that is made again asks the same in a dialog, with the same lists.
- In code: `askHeader` in `pages-add.js`; `fitting(error)` in `core.js`, whose `read()` gives the settings to send again.
