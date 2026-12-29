// Short ways by keyboard: a list whose lines have something to use is one stop of the Tab key, and the arrow keys move
// inside it. Tables and the column picker use it by themselves (core.js, columns.js).

const USED = "a[href], button, input, select, textarea, summary";
const WRITTEN = "textarea, input:not([type=checkbox], [type=radio], [type=button], [type=range], [type=color], [type=file])";
/** Whether a browser can say that a list to choose from is open. Without that, Enter opens it until it is left. */
const SAYS_OPEN = CSS.supports("selector(select:open)");
const PAGE = 10, PAUSE = 900; // lines that Page Down goes on; milliseconds after which letters begin a new name

/** Where somebody was in each list, by its name: a list that is drawn again begins there. */
const places = new Map();
/** Read out with the control that has the focus: what it is used for, and its place in the list. */
const place = document.body.appendChild(Object.assign(document.createElement("div"), { id: "place-in-list", hidden: true }));
let pressed = null; // what the mouse is on, because a click into a text field is meant for writing
document.addEventListener("pointerdown", (e) => (pressed = e.target), true);
document.addEventListener("keydown", () => (pressed = null), true);

const nameOf = (control) => control.getAttribute("aria-label") ?? (control.closest("label") ?? control).textContent;
const describe = (control, on) => {
  const ids = (control.getAttribute("aria-describedby") ?? "").split(" ").filter((id) => id && id !== place.id);
  if (on) ids.push(place.id);
  ids.length ? control.setAttribute("aria-describedby", ids.join(" ")) : control.removeAttribute("aria-describedby");
};
/** The stop of a list that holds `node`, or nothing. */
export const stopIn = (node) => node?.closest("[data-one-stop]")?.querySelector('[data-stop="here"]');

/**
 * Make `root` one stop of the Tab key. More:
 *   lines(): its lines from top to bottom, also hidden ones; head(): the line of headings above them, if it has buttons;
 *   grid: the element that is the list for screen readers, once a line has something to use; label: the name of the list;
 *   each: what the lines are, such as "columns"; name(line): what letters go to;
 *   beside: the lines stand beside each other, so Left and Right go from one to the next, too.
 * Up and Down go from line to line, Left and Right through one line, Home and End to its ends, letters to a name. What
 * needs these keys itself is opened with Enter, or a text field by writing, so going past it never changes its value.
 * Escape brings back what stood in a text field.
 */
export function oneStop(root, { lines, head = () => null, grid, label, each = "lines", name, beside: inARow = false }) {
  const hint = Object.assign(document.createElement("p"), { className: "keys", id: `keys-${(count += 1)}` });
  let at = null, wish = null, writing = false, before = "", byLine = false, typed = "", last = 0, open = null;
  root.dataset.oneStop = "";

  const controls = (line) => (line ? [...line.querySelectorAll(USED)].filter((n) => n.type !== "hidden" && !line.contains(n.closest("[popover]"))) : []);
  const seen = (n) => {
    if (n.disabled) return false;
    if (root.checkVisibility()) return n.checkVisibility();
    for (let up = n; up && up !== root; up = up.parentElement) if (up.hidden) return false; // not on the page yet
    return true;
  };
  const usable = (line) => controls(line).filter(seen);
  /** The lines with something to use. Looked up once, until the list changes: with hundreds of lines it takes a while. */
  const inUse = () => (open ??= lines().filter((line) => usable(line).length));
  /** The place of a control in its line: the column of a table, then its order in the cell. */
  const slot = (line, n) => {
    const cell = n.closest("td, th");
    return cell && line.contains(cell) ? 100 * cell.cellIndex + controls(cell).indexOf(n) : controls(line).indexOf(n);
  };
  const beside = (line) => {
    const all = usable(line);
    return all.find((n) => slot(line, n) === wish) ?? all.findLast((n) => slot(line, n) <= wish) ?? all[0];
  };
  const first = () => {
    for (const line of lines()) {
      const all = usable(line);
      if (all.length) return all.find((n) => n.closest("th")) ?? all[0];
    }
    return usable(head())[0];
  };
  const chosen = () => lines().flatMap(controls).find((n) => n.type === "radio" && n.checked && seen(n));
  /** Exactly one control can be reached with the Tab key. Runs again whenever the list changes. */
  function settle() {
    open = null;
    const body = lines().flatMap(controls), all = [...controls(head()), ...body];
    if (grid) {
      body.length ? grid.setAttribute("role", "grid") : grid.removeAttribute("role");
      if (label && body.length) grid.setAttribute("aria-label", label);
      body.length ? grid.setAttribute("aria-describedby", hint.id) : grid.removeAttribute("aria-describedby");
    }
    const across = lines().some((line) => controls(line).length > 1);
    hint.textContent = body.length ? `${inARow ? "Left and Right" : "Up and Down"} for ${each}, ${across ? "Left and Right in a line, " : ""}letters for a name, Enter to change, Tab to go on` : "Left and Right for the headings, Tab to go on";
    if (!all.length) return void (at = null);
    const here = new Set(all), was = places.get(label);
    if (!here.has(at) || !seen(at)) at = chosen() ?? (was && all.find((n) => nameOf(n) === was && seen(n))) ?? first() ?? all[0];
    for (const n of all) {
      const mine = n === at;
      if (n.tabIndex !== (mine ? 0 : -1)) n.tabIndex = mine ? 0 : -1;
      if (mine) n.dataset.stop = "here";
      else if (n.dataset.stop) delete n.dataset.stop;
    }
  }
  /** The stop goes from one control to another, and nothing else is touched. */
  function moveTo(next) {
    if (next === at) return;
    if (at) {
      at.tabIndex = -1;
      delete at.dataset.stop;
    }
    at = next;
    at.tabIndex = 0;
    at.dataset.stop = "here";
  }
  /** Something that sticks to the edge of the screen, such as a panel or a row of buttons, may lie over the control. Or a list
   * that was drawn again has scrolled it out of its own box. */
  function uncover(n) {
    for (const block of ["center", "start"]) {
      const { left, top, width, height } = n.getBoundingClientRect(), over = document.elementFromPoint(left + width / 2, top + height / 2);
      if (over && (n.contains(over) || (over.contains(n) && over.closest(".scroll") === n.closest(".scroll")))) return;
      n.scrollIntoView({ block, inline: "nearest" });
    }
  }
  /** `line` is where the keyboard is, or null. The room for the words about the keys stays, so that nothing moves away from the mouse. */
  let marked = null;
  function mark(line) {
    marked?.classList.remove("here");
    marked = line;
    line?.classList.add("here");
    hint.classList.toggle("on", Boolean(line));
    if (line) hint.classList.add("room");
  }
  const lineOf = (n) => [head(), ...lines()].find((line) => line?.contains(n));

  root.addEventListener("focusin", ({ target }) => {
    const line = lineOf(target);
    if (!line || !controls(line).includes(target)) return;
    if (!byLine) wish = slot(line, target);
    writing = target.matches(WRITTEN) && pressed !== null && (pressed === target || pressed.closest?.("label")?.contains(target) === true);
    before = target.value;
    moveTo(target);
    if (pressed === null) {
      mark(line);
      if (!byLine) requestAnimationFrame(() => document.activeElement === target && uncover(target));
    }
    places.set(label, nameOf(target));
    const all = inUse(), number = all.indexOf(line) + 1;
    place.textContent = [target.getAttribute("aria-description"), number && `${number} of ${all.length}`].filter(Boolean).join(", ");
    describe(target, true);
  });
  root.addEventListener("focusout", ({ target, relatedTarget }) => {
    if (target.matches(USED)) describe(target, false);
    writing = false;
    mark(null);
    const back = at?.type === "radio" && !root.contains(relatedTarget) && chosen(); // browsers only stop at the round button that is chosen
    if (back) moveTo(back);
  });

  function go(line) {
    const to = beside(line);
    if (!to) return;
    moveTo(to); // the styles keep the stop clear of the headings when it is scrolled to
    byLine = true;
    to.focus();
    byLine = false;
    uncover(to);
  }
  root.addEventListener("keydown", (e) => {
    const { target, key } = e, line = lineOf(target);
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || !line || !controls(line).includes(target)) return;
    const text = target.matches(WRITTEN), list = target.matches("select"), done = () => e.preventDefault();
    if (list && SAYS_OPEN ? target.matches(":open") : writing) {
      if (list && SAYS_OPEN) return;
      if (key === "Escape" || (key === "Enter" && !target.matches("textarea"))) {
        writing = false;
        done();
        if (key === "Escape") {
          e.stopPropagation(); // it leaves the field, not the dialog around it
          if (text && target.value !== before) { // and brings back what stood there
            target.value = before;
            target.dispatchEvent(new Event("input", { bubbles: true }));
          }
        }
        before = target.value;
        return;
      }
      if (list || target.matches("textarea") || !["ArrowUp", "ArrowDown"].includes(key)) return;
    }
    if (key === "Enter") {
      if (text) writing = true;
      else if (list) {
        writing = !SAYS_OPEN;
        try {
          target.showPicker();
        } catch {
          writing = true; // the arrow keys then choose without opening it
        }
      } else if (target.matches("[type=checkbox], [type=radio]")) target.click();
      else return;
      return done();
    }
    if (key === " " || key === "Backspace" || key === "Delete") {
      if (text || (list && !SAYS_OPEN)) writing = true;
      return;
    }
    if (key.length === 1) {
      if (text) return void (writing = true);
      done();
      const now = performance.now(), all = inUse(), begin = all.indexOf(line);
      typed = now - last > PAUSE ? key : typed + key;
      last = now;
      const one = [...typed].every((c) => c === typed[0]) ? typed[0] : typed; // the same letter again: the next one with it
      const from = one.length === 1 ? begin + 1 : Math.max(0, begin), hit = [...all.slice(from), ...all.slice(0, from)].find((l) => name(l).toLowerCase().startsWith(one.toLowerCase()));
      return void (hit && go(hit));
    }
    if (key === "ArrowLeft" || key === "ArrowRight") {
      const all = usable(line), next = all[all.indexOf(target) + (key === "ArrowLeft" ? -1 : 1)];
      if (next || list || text || target.type === "radio") done(); // past the end, the keys move a wide table
      if (!next && inARow) {
        const on = inUse(), to = on[on.indexOf(line) + (key === "ArrowLeft" ? -1 : 1)];
        return void (to && go(to));
      }
      if (!next) return;
      moveTo(next);
      next.focus();
      return uncover(next);
    }
    const step = { ArrowUp: -1, ArrowDown: 1, PageUp: -PAGE, PageDown: PAGE }[key];
    if (!step && key !== "Home" && key !== "End") return;
    done();
    writing = false;
    const all = inUse(), now = all.indexOf(line);
    if (!all.length) return;
    const to = step ? now + step : key === "Home" ? 0 : all.length - 1;
    if (step === -1 && now <= 0) return usable(head()).length && line !== head() ? go(head()) : undefined;
    go(all[Math.min(all.length - 1, Math.max(0, to))]);
  });
  new MutationObserver(() => settle()).observe(root, { childList: true, subtree: true, attributes: true, attributeFilter: ["hidden", "disabled"] });
  settle();
  return hint;
}
let count = 0;

/**
 * For a button whose answer is saved, so that it has nothing left to do: the function that is returned brings the focus
 * to the button of the next step. It does nothing when the focus was not inside `from`, or once somebody pressed a key or
 * used the mouse in the meantime.
 */
export function thenNext(from) {
  let theirs = !document.activeElement?.closest(from);
  const stop = () => (theirs = true);
  for (const kind of ["keydown", "pointerdown"]) addEventListener(kind, stop, { capture: true, once: true });
  return (where = "main .next a") => {
    for (const kind of ["keydown", "pointerdown"]) removeEventListener(kind, stop, { capture: true });
    if (!theirs) document.querySelector(where)?.focus();
  };
}
