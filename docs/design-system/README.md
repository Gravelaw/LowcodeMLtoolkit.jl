Ithax-ML is a workbench for tables and models. It is made for people who are not programmers and work with their own data. Everything looks quiet, so that the data and the answer stand out, and one colour, gold, marks the three things that decide whether an answer can be trusted: what is predicted, what is blank, and which rows are locked for the test.

Four values decide every question that is not answered here: simplicity, reusability, traceability and accessibility.

## Before you add or change a screen

1. Look for the part you need among the components, and use it with the function that its page names. A new part is the last choice, and it replaces one.
2. Take every colour, text size, distance, corner and shadow from a token. `src/lowcodeml/ui/tokens.css` is the only file with values; all other style sheets use `var(--…)`. `tests/test_design.py` fails otherwise.
3. If a value is missing, first try the nearest token. If the need is real, add a token with a note that says what it is for, in both themes.
4. Write the words by the rules below, with the technical name in the hint.
5. Look at the screen in light, in dark and on a phone (390 pixels), and go through it once with the keyboard only.
6. When a token or a part has changed, run `python scripts/design_system.py <folder>` and publish the folder to the design system, so that both say the same.

## Words

- Speak to the person as "you", in short sentences and present tense. The app never says "I" or "we".
- Sentence case everywhere, also on buttons and headings: "Score the test rows", not "Score Test Rows".
- Plain words lead and the technical name follows in the hint: "Choose by: Log loss. How far the predicted chances are from what happened; lower is better."
- A button is a verb and its object: "Set rows aside", "Delete 3 files". An ellipsis (…) means that something is asked first.
- One word for one thing: *blank* (not missing, null or NaN), *test rows* (not holdout), *target* (not label), *run* (not experiment), *table* (not dataset), *column* (not feature).
- Give the number, the unit and what it was measured on: "right in 71% of the cases, on validation rows".
- An error says what is wrong, what it means and what to do. It never blames and never shows a code alone.
- No exclamation marks, no emoji, no jokes. "Trained in 0.9 s" is enough.

## Colour

- The page is `page`, a panel on it `bg`, a quiet fill on a panel `panel`. Text is `ink`, second words are `soft`.
- `accent` is the only colour for doing: the main button (with `on-accent`), links, the focus ring, the chosen edge. What is chosen is filled with `tint`.
- `gold` means the target, blanks or test rows, and nothing else. It is a fill with `on-gold` on it. The quiet kind is `gold-bg` with `gold-ink`.
- `warn` on `warn-bg` is for care, `bad` on `bad-bg` for trouble. Both always come with words. There is no colour for success.
- `line` only divides. The edge of anything that can be used is `control`, which stands out 3 to 1.
- On the dark menu use only the `side-…` tokens.
- Series in a chart take `c1`, `c2`, `c3` in this order, and `c-rest` for all others. Never use them for text or for the state of something.
- Every pair that a note names holds at least 4.5 to 1 for text, and 3 to 1 for edges, icons and marks, in both themes.

## Type

- One family, Hanken Grotesk, shipped with the app. Code, queries and commands are in the monospaced face of the computer.
- Weights: 400 for text, 500 for buttons and tabs, 600 for names and headings, 700 for the title of a page. No others, and no italics.
- One `text-title` per page, `text-heading` per panel, `text-subheading` inside it. The answer in words is `text-large`. Everything that is read is `text-body`; tables are `text-table`, hints `text-small`. Nothing is smaller than `text-tiny`.
- Numbers in tables have figures of equal width and stand at the right.
- A line of text is at most about 75 letters wide.

## Room and shape

- Related things are closer together than unrelated ones: `space-6` from a label to its field, `space-14` between fields, `space-20` between panels and inside them, `space-32` from the edge of the page.
- The smaller the thing, the smaller its corner: `radius-12` for panels and dialogs, `radius-8` for buttons, fields and cards, `radius-6` for something inside them, `radius-4` for bars, `radius-round` for tags.
- Panels have an edge and no shadow. Only what lies over the page has one: `shadow-low` for something that sticks, `shadow-float` for a menu, `shadow-dialog` with `veil` for a dialog.
- No gradients, no pictures as decoration, no coloured stripes at the side of a card. The one exception is a NetworkBlock, where the stripe names its kind.

## Layout

- A page is the menu, a head with title, one line and at most three buttons, the strip with the rows, and panels. A fourth action goes under More.
- With settings: left what you decide, right what the data says (SplitPane). The main button stays on the screen.
- Below 1000 pixels the menu becomes a bar at the top and panels stand under each other. Below 640 pixels fields and the main button take the full width and controls are 40 pixels high. Nothing makes the page itself move sideways; a wide table scrolls inside its panel.
- In front of each other, from the back: page, sticky heads and bars, menus, dialogs, messages.

## States

Every part that can be used has all of these before it is finished:

- **Under the pointer**: `tint` for a button, `panel` for a row, `side-hover` in the menu.
- **Focus**: a solid ring of 2 pixels in `accent` (in the menu `side-accent`), never removed.
- **Chosen**: `tint` and a double `accent` edge, or `side-on` in the menu, and always `aria-current`, `aria-pressed` or a control that is checked.
- **Cannot be used**: faded, and the reason in words beside it.
- **Working**: the button takes no second click; from about a second on, a bar with words and Cancel.
- **Nothing yet**: the first step, in an EmptyState.
- **Went wrong**: a sentence and a way on, beside the thing it is about.

## Motion

Movement only shows where something came from. Colours change in 0.12 seconds, a menu or message appears in 0.16, with `ease-out`. Nothing bounces, loops or moves by itself except the bar of a running step. For people who ask their computer for less movement there is none.

## Icons

- Line icons on a grid of 24, drawn for this app in `icons.js`: strokes of 1.8 with round ends, in the colour of the words beside them. Shown at 18 pixels, 16 inside a button.
- An icon repeats the word next to it and never stands alone, except for closing (×), folding, the buttons that zoom, and the star that marks a favourite in a table. Each of these has a name for screen readers.
- Icons are outlines. Only a switch may be filled, and only while it is on: the star is `soft` when off, and filled in `accent` when on.
- The arrow for "there is more" is one drawing everywhere: down for a list or an open part, right for a part that is shut.
- No emoji and no icon font.

## The mark

Three bars in `gold` on `side`, the middle one the tallest, the last one of medium height. Beside it stands the name "Ithax-ML" in weight 700. Keep room of one bar around it, do not change its colours, and do not place it on `gold`.
