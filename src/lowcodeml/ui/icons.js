// Line icons, drawn for this app on a 24 by 24 grid. They only repeat what the words next to them say.
import { s } from "./core.js";

const PATHS = {
  data: "M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3zM4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3",
  explore: "M4 20V4M4 20h16M8 16l4-5 3 3 5-7",
  model: "M12 3l8 4.5v9L12 21l-8-4.5v-9zM12 12l8-4.5M12 12v9M12 12L4 7.5",
  deploy: "M12 15V3M7 8l5-5 5 5M4 15v4a2 2 0 002 2h12a2 2 0 002-2v-4",
  report: "M6 3h9l4 4v14H6zM9 12h7M9 16h7M14 3v5h5",
  folder: "M3 6h6l2 2h10v11H3z",
  settings: "M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4",
  plus: "M12 5v14M5 12h14",
  clean: "M14 4l6 6M4 20l2-7L15 4l5 5-9 9zM13 6l5 5",
  join: "M9 6a6 6 0 100 12 6 6 0 000-12zM15 6a6 6 0 100 12 6 6 0 000-12z",
  sql: "M5 7l5 5-5 5M12 18h7",
  lock: "M6 11h12v9H6zM8.5 11V8a3.5 3.5 0 017 0v3",
  moon: "M20 14.5A8.5 8.5 0 119.5 4a7 7 0 0010.5 10.5z",
  sun: "M12 8a4 4 0 100 8 4 4 0 000-8zM12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.5 1.5M17.5 17.5L19 19M19 5l-1.5 1.5M6.5 17.5L5 19",
  search: "M11 4a7 7 0 100 14 7 7 0 000-14zM16 16l5 5",
  jobs: "M12 4a8 8 0 100 16 8 8 0 000-16zM12 8v4l3 2",
  bin: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5M14 11v5",
  menu: "M4 5h16v14H4zM10 5v14M16 10l-2 2 2 2",
  unfold: "M4 5h16v14H4zM10 5v14M14 10l2 2-2 2",
  table: "M4 5h16v14H4zM4 10h16M4 14.5h16M10 5v14",
  sheet: "M6 3h9l4 4v14H6zM14 3v5h5M9 12h7M9 16h7M12.5 12v5",
  stack: "M12 3l9 4.5-9 4.5-9-4.5zM3 12l9 4.5 9-4.5M3 16.5L12 21l9-4.5",
  upload: "M7 18a4.5 4.5 0 01-.6-9A6 6 0 0118 8.5a4.8 4.8 0 01-.5 9.5M12 20v-8M8.5 15L12 11.5l3.5 3.5",
  next: "M9 6l6 6-6 6",
  star: "M12 3.5l2.6 5.4 5.9.8-4.3 4.1 1 5.9-5.2-2.8-5.2 2.8 1-5.9-4.3-4.1 5.9-.8z",
  about: "M12 3a9 9 0 100 18 9 9 0 000-18zM12 11v5M12 7.6v.1",
  warn: "M12 4l9 16H3zM12 10v4.5M12 17.4v.1",
  disk: "M4 14h16v5H4zM6 5h12l2 9H4z",
};

export const icon = (name, size = 18) =>
  s("svg", { class: "icon", viewBox: "0 0 24 24", width: size, height: size, "aria-hidden": "true" }, s("path", { d: PATHS[name] }));
