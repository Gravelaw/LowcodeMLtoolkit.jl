// Runs before the first paint, so the page never flashes in the wrong theme.
const chosen = localStorage.getItem("theme");
const dark = chosen ? chosen === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
// The same width as in style.css: there the menu is folded, and opened it lies over the page. The choice for a wide window stays.
const tight = matchMedia("(width < 1100px)");
if (tight.matches || localStorage.getItem("menu") === "folded") document.documentElement.dataset.menu = "folded";
for (const pane of ["menu", "panel", "blocks", "block"]) if (Number(localStorage.getItem(`${pane}-width`))) document.documentElement.style.setProperty(`--${pane}-width`, `${Number(localStorage.getItem(`${pane}-width`))}px`);
document.documentElement.dataset.theme = dark ? "dark" : "light";
