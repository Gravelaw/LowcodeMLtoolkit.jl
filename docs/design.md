# Design rules of the workbench

These are the reasons. What follows for colours, sizes, words and parts is in the [design system](design-system/README.md), which can also be [looked at in Claude](https://claude.ai/artifact/AQKSErgM32CB7xFBmpJij4).

The owner asked on 2026-12-25 to look at the design from the collection on [principles.adactio.com](https://principles.adactio.com/). It holds dozens of lists that contradict each other, written for posters, streets and web standards too. We use five of them in full, because they are about what this app is: a tool for people who are not programmers, with their own data, in which a wrong conclusion is easy to reach.

| List | Why it fits here |
| --- | --- |
| Bruce Tognazzini, First Principles of Interaction Design | A tool for long work: do not lose it, remember where people were, answer at once |
| Joshua Porter, Principles of User Interface Design | Many functions on few pages: one main action, details on request, a natural next step |
| Josh Clark, Design in the era of the algorithm | Models can be wrong: say how sure the answer is, and leave the decision to a person |
| Lou Downe, 15 principles of good service design | A beginner has to reach the end: no dead ends, no earlier knowledge needed |
| Inclusive Design Principles, with WCAG 2.1 AA | Keyboard, screen reader, large text and strong contrast are ways of working, not extras |

A second review on 2026-12-25 tried to prove that the app breaks the whole collection. It found that none of the five takes anything away, and added three single principles:

| Principle | From | Rule |
| --- | --- | --- |
| Do less | Government Digital Service, Dieter Rams | A new control or notice names the one it replaces |
| Decide, then let people change it | Medium, Android | A default is a sound answer that can be used as it is, and it is named by its real value. It is never a first item of a list by accident |
| Say it once, and let it travel | MOO, Josh Clark | A caution stands beside the result it is about and goes with it into the report, not on another page |

Left out on purpose: lists that ask for surprise and delight (Android, Mapbox). Surprises cost trust in a tool for numbers.

## What follows from them

| Principle | Rule | How |
| --- | --- | --- |
| Protect users' work | What somebody typed or chose stays until they save it or throw it away | `kept` in `core.js` for a form with its answer; `unsaved` in `pages-data.js`; Escape asks once in a filled dialog |
| Track state | A page that is drawn again keeps the scroll place, the order of a table and the keyboard focus. Back returns to the same place | Draw through `steady`, which keeps the place; `mend` in `core.js` gives the focus back by itself; give a table an `order` |
| Visible state | After every save the page says what was saved, in which table, how many rows are left and how to undo it. A table shows its size before and after its fixes | `savedWords`, `changesList` and `whereDialog` in `pages-saved.js` |
| Latency reduction | A click shows within a tenth of a second. Change only the line that changed | `again(row)` of a table |
| Keep users in control | When the app is gone, say so and say what to do. Work in another tab can be followed in the title of the tab | `connection` in `core.js` |
| Provide a natural next step | The next step is good advice. It never sends somebody to the test rows with a model that is no use | `nextStep` in `strip.js`, `beatsSimple` |
| One primary action | One filled button per part. It is not used for a step that should wait | `class: "main"` |
| Progressive disclosure | Settings with good usual values are folded. They open by themselves when they were changed | `fold` |
| Require no prior knowledge | Plain words lead, the technical name is below for those who look it up. An empty value is a "blank" everywhere | `SETTINGS` in `pages-model.js` |
| Highlight, don't determine, with colour | Gold is for the target, blanks and test rows. Better and worse are words too | `tokens.css` |
| Fewer things to choose from | At the head of a page or panel are three buttons at most. What is seldom needed goes under More | `more` in `core.js` |
| Consistency | The same thing looks and works the same everywhere, because it is the same part with the same tokens | `docs/design-system/`, checked by `tests/test_design.py` |
| Visibility | The panel at the left stays in sight while the answer moves. Its button is always on the screen, also with every setting open. What concerns the whole page, such as the table, is at the top right | `split` in `core.js`, `--below` in `style.css` |
| Users set their own workspace | The menu and the left panel are as wide as somebody drags them, also with the arrow keys, and stay so. So are the side panes of the network builder. Diagrams, charts, tables and the query are as high as somebody makes them, and open on the full screen. Every pane folds and stays folded: the menu, the left panel, its steps and the parts of an answer. Folding is never needed to reach the main button | `edge` in `core.js` is the edge to drag, `lowerEdge` and `sizable` the one below, `fullScreen` the button. `split`, `step` and `section` bring both along; a folded step says what was chosen (third argument of `step`) |
| Conserve attention | Buttons of a chart are quiet until the reader turns to it | `charts.css` |
| Smart organization reduces cognitive load | Nobody scrolls through 295 names. A long list has a search, many columns have the column picker. A choice in the left panel shows what is chosen and opens the rest as cards; `picks` is for a few cards in a dialog | `select` and `choice` in `core.js`, `columnPicker` in `columns.js` |
| Everything by keyboard | What can be dragged can also be done with keys, and the page says how. On the canvas for networks the arrow keys go from block to block and C begins an arrow | `diagram.js`, `network-canvas.js` |
| Everybody hears the outcome | The end of a long step, an error and a changed answer are said in one short sentence. Charts and tables are never read out by themselves | `tell` in `core.js`; no `aria-live` around answers |
| Great design is invisible | Movement is short, only shows where something came from, and is off for people who ask their computer for less movement | the end of `style.css` |
