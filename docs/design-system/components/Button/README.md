Starts something. The filled button is the one thing to do next, and a part has at most one.

- `main`: `--accent` with `--on-accent`. Leave it out when the step should wait: a filled button is advice.
- Plain: every other action. `text`: quiet actions beside a heading or under a field.
- The word is a verb and names the result: "Train", "Set aside", not "OK". An ellipsis (…) says that something is asked first.
- 38 pixels high, 40 on a phone, 24 for a text button. Corner `--radius-8`.
- In code: `button(label, onclick, "main" | "text" | "")` in `core.js`. It shows errors and takes no second click while it works.
