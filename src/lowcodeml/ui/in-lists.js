// Rows put in order within lists, such as the products of one search: the choices on the Model page and the picture of a run.
import { chain, field, fold, input, isType, pct, plural } from "./core.js";
import { legendOf, lines } from "./charts.js";

export const LIST_SCORES = ["ndcg", "first_right", "hit_rate"];

/** Which column names the lists, and how many first places count. `changed(on, start)` is called at the start and when lists are chosen or taken away. */
export function listChoices(now, info, spec, changed) {
  const names = Object.keys(info.types).filter((c) => c !== now.target && isType(info.types[c], "label", "text", "yes or no", "whole", "date"));
  const within = chain("Lists", names, [spec?.within ?? []].flat(), { none: "No lists", words: (c) => `Lists with the same ${c}`, then: "And the same", hint: "For questions such as which horse of a race or which product of a search comes first. It adds scores for the order, and predictions tell the place of each row." });
  const top = input(spec?.top ?? 5, { type: "number", min: 1, max: 1000, step: 1 }), first = field("First places that count", top, "The scores look at so many places at the top of each list.");
  const node = fold("Put rows in order within lists", within.node, first);
  node.open = within.chosen.length > 0;
  const show = (start) => {
    first.hidden = !within.chosen.length;
    changed(within.chosen.length > 0, start === true);
  };
  within.node.addEventListener("change", show);
  return { node, show, read: () => (within.chosen.length ? { within: within.chosen, top: Number(top.value) } : {}) };
}

/** In how many lists a right row is among the first places, next to lists in any order. */
export function placesPart(run, keep) {
  const found = run.curves.places, names = [run.spec.within].flat().join(" and "), title = "Is a right row near the top of its list?";
  const series = [["The model", "--c2", found.share], ["Shuffled lists", "--c1", found.chance]].map(([name, tone, shares]) => ({ name, tone, points: shares.map((y, i) => ({ x: i + 1, y, said: pct(y) })) }));
  const note = `${plural(found.lists, "list")} (${names}) of the validation rows, usually with ${plural(found.rows, "row")}. A right row is one with the ${run.task === "regression" ? `highest ${run.spec.target}` : "wanted outcome"} of its list.`;
  return [title, { keep: keep(title, note), svg: lines(title, series, { x: "First places looked at", y: "Share of lists" }), legend: legendOf(series.map((s) => [s.name, s.tone])), note,
    data: { columns: [{ key: "places", label: "First places", num: true }, { key: "model", label: "The model", num: true, render: (r) => pct(r.model) }, { key: "chance", label: "Shuffled lists", num: true, render: (r) => pct(r.chance) }], rows: found.share.map((model, i) => ({ places: i + 1, model, chance: found.chance[i] })) } }];
}
