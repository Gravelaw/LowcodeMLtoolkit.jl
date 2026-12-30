// "Learn the target as" on the Model page: the target of numbers on another scale, with pictures of before and after.
import { button, field, fold, h, num, select, tick, checkbox } from "./core.js";
import { histogram } from "./charts.js";

export const SCALES = { none: "As it is", log: "Logarithm (values above 0)", both_sides: "Both sides of 0", share: "Share between 0 and 1", lists: "Differences within each list" };
const OLDER = "older"; // runs from before there was a choice took the logarithm of 1 + the value
const HELP = {
  none: "", log: "Errors count as a share of the value, not as an amount. Helps with prices, sales and views.",
  both_sides: "Like the logarithm for large values, and also for zeros and values below 0, such as profits and losses.",
  share: "Answers always stay between 0 and 1.",
  lists: "For when whole lists are high or low for reasons that no column tells. Read the order of the answers, not their size.",
};

/** The fields. `tried`: the scales that a run before tried. `read()` and `grid()` give the settings as the engine wants them. */
export function targetScale(app, now, spec, tried = []) {
  const start = spec?.log_target ? OLDER : spec?.target_scale?.scale ?? "none", own = spec?.target_scale;
  const scale = select([...Object.entries(SCALES), ...(start === OLDER ? [[OLDER, "Logarithm of 1 + the value, as in that run"]] : [])], start);
  const answer = select([["", "What suits the score"], ["average", "The average, so sums are right"], ["middle", "The middle, so half are above"]], own?.answer ?? "");
  const both = checkbox(tried.length > 1 && tried.includes("none")), also = tick("Also train without it, and keep what is better", both);
  const help = h("small"), wrong = h("p", { class: "warn", role: "status" }), pictures = h("div", { class: "form" }), hint = h("div", { class: "form" });
  const answers = field("The answers stand for", answer, "Errors above are larger than errors below, so the middle adds up to too little. What suits the score: the average for RMSE and R², else the middle.");
  const chosen = () => scale.value !== "none" && scale.value !== OLDER;
  let seen = null;
  const picture = (title, part) => h("div", null, h("small", null, title), h("div", null, histogram(title, part, "", true)));
  const draw = () => {
    help.textContent = HELP[scale.value] ?? "It answers with the middle.";
    also.hidden = !chosen();
    answers.hidden = scale.value === OLDER || scale.value === "lists";
    const on = seen?.scales[scale.value];
    wrong.textContent = on?.why ?? "";
    wrong.hidden = !on?.why;
    pictures.replaceChildren(...(on?.fits && node.open ? [h("div", { class: "row" }, picture("Before", seen.as_it_is), picture("After", on.after)),
      h("small", null, `Skewness went from ${num(seen.skewness, 2)} to ${num(on.skewness, 2)}; 0 is symmetric. These are the rows to learn from.`)] : []));
  };
  const node = fold(`Learn ${now.target} on another scale`, field("Learn the target as", scale), help, wrong, pictures, answers, also);
  const told = () => node.dispatchEvent(new Event("change", { bubbles: true }));
  node.open = start !== "none" || tried.length > 1;
  scale.addEventListener("change", draw);
  node.addEventListener("toggle", draw);
  draw();
  app.act("look_at_target", { split_id: now.id }).then((found) => {
    seen = found;
    if (found.words) hint.replaceChildren(h("small", null, `${found.words}${found.suggested ? " Learning its logarithm often helps." : ""}`), ...(found.suggested && scale.value === "none" ? [button("Try both", () => {
      scale.value = found.suggested;
      both.checked = true;
      node.open = true;
      hint.querySelector("button")?.remove();
      draw();
      told();
    })] : []));
    draw();
  }).catch(() => {}); // only a hint: training says what is wrong with the table
  /** Learning the differences within lists needs lists. */
  const lists = (on) => {
    scale.querySelector('[value="lists"]').disabled = !on;
    if (on || scale.value !== "lists") return;
    scale.value = "none";
    draw();
  };
  return {
    node, hint, lists,
    read: () => (scale.value === OLDER ? { log_target: true } : chosen() || (answer.value && !answers.hidden) ? { target_scale: { scale: scale.value, ...(answer.value && !answers.hidden ? { answer: answer.value } : {}) } } : {}),
    grid: () => (chosen() && both.checked ? { "target.scale": ["none", scale.value] } : {}),
  };
}

/** What a run did with its target, in a few words, to tell runs apart. */
export const scaleWords = ({ log_target, target_scale: t }) => (log_target ? "the logarithm of 1 + the target" : t?.scale === "lists" ? "the differences within each list" : !t || t.scale === "none" ? (t?.answer === "average" ? "the target as it is, corrected to its average" : "the target as it is") : `the target as ${{ log: "logarithm", both_sides: "both sides of 0", share: "share" }[t.scale]}, answering with the ${t.answer}`);
