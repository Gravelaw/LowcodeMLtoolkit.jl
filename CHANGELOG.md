# Changelog

What is new for people who use Ithax-ML, the newest version first. "Do again" says what to repeat after an update, because an older version gave a worse or a wrong answer.

A project made with one version opens in every later one. It may not open in an earlier one, and the app then says so.

## 0.2.0b2 (soon)

- Without a mouse: a list or table is one stop of the Tab key, however many columns it has. The arrow keys move inside it, and letters go to a name. After "Save" and "Set aside", Enter goes on to the next step.
- The pattern of a report can be saved for other projects. Titles and texts that hold a number or a label stay in the project unless you tick them.
- Tables of a report show the unit in the heading.

## 0.2.0b1

The first beta.

- From a data file to a cleaned table, a chart, a test, a model or a forecast, in the browser, on the command line or in Python.
- Test rows are set aside before a model learns, and stay closed until you open them.
- Models can be compared, explained, registered, served and exported as a project that runs without the app.
- AI assistants that speak MCP can do the same work, within the limits you set.

**Came from GitHub before?** Run `uv tool uninstall lowcodeml` once, then install `ithax-ml` as the [README](https://github.com/Gravelaw/LowcodeMLtoolkit.jl#install) says. If you had extras, name them again, such as `ithax-ml[mcp]`. If an AI assistant is connected, run `ithax-ml mcp my-projects --setup` and paste the new text. Projects, saved models and scripts with `import lowcodeml` work as they are; `import ithax_ml` is the same thing under the new name. A folder that was packed to repeat a report may ask for Ithax-ML 0.1.0, which was only on GitHub: install this version instead.

**Do again:** add Excel files again that hold numbers with more than 9 decimals, if you added them before 27 December 2026. Earlier versions cut those numbers. Then make again what you built on them; the app marks it as out of date.
