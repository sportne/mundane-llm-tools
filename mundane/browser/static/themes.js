import { element } from "./format.js";

const $ = selector => document.querySelector(selector);
const themes = {animals: "Animals", nature: "Nature", naval: "Naval", tech: "Tech", office: "The Office"};

// Naval has individual files. Each other theme packs the same slots into
// one SVG with named views, so scenes can share scenery and characters.
const slots = {
  welcomeScene: ["launch", "carrier", "submarine", "rescue", "charting"],
  reviewScene: ["lookout", "inspection-leak", "sweep"],
  mergeScene: ["replenishment", "formation"],
  portScene: ["dry-dock"]
};
function source(theme, id, index) {
  if (theme === "naval") return "/" + slots[id][index] + ".svg";
  return "/" + theme + ".svg#" + id + (index + 1);
}

const preference = "illustrationTheme";
const fallback = "office";
let current = fallback;

// Some browsers allow session storage but disable persistent storage.
// A missing preference is null. An inaccessible store returns undefined.
function savedTheme() {
  try {
    return localStorage?.getItem(preference);
  } catch {
    return undefined;
  }
}

// Keep the actual image even while Review has replaced it with a report.
const showing = new Map();

function show(art, index) {
  showing.set(art, index);
  art.src = source(current, art.id, index);
}

// Rotate positions independently of the artwork. Switching sets preserves
// the current scene and the remaining draws in each workflow.
export function sceneRotation(art) {
  let remaining = [];
  return () => {
    if (!remaining.length) remaining = slots[art.id].map((_, i) => i);
    const last = sessionStorage.getItem(art.id);
    const choices = remaining.filter(i => String(i) !== last);
    const next = choices[Math.floor(Math.random() * choices.length)] ?? remaining[0];
    remaining = remaining.filter(i => i !== next);
    sessionStorage.setItem(art.id, next);
    show(art, next);
  };
}

export function setupThemes(defaultTheme = fallback) {
  const menu = $("#artMenu");
  const choices = $("#artChoices");
  const opener = $("#artTheme");
  function select(theme) {
    if (theme === "navy") theme = "naval"; // Saved before the rename.
    current = Object.hasOwn(themes, theme) ? theme : defaultTheme;
    opener.title = "Illustration theme · " + themes[current];
    for (const button of choices.children) button.setAttribute("aria-pressed", button.value === current);
    for (const [art, index] of showing) art.src = source(current, art.id, index);
  }
  for (const [key, name] of Object.entries(themes)) {
    const button = element("button");
    button.value = key;
    const preview = element("img");
    preview.alt = "";
    preview.loading = "lazy";
    preview.src = source(key, "welcomeScene", 0);
    button.append(preview, name);
    button.onclick = () => {
      select(key);
      menu.close();
      try {
        localStorage?.setItem(preference, key);
      } catch {
        // Keep the selection in this tab if storage is blocked or full.
      }
    };
    choices.append(button);
  }
  select(savedTheme());
  show($("#portScene"), 0);
  window.addEventListener("storage", event => {
    // Another tab may already have overwritten the queued event's value.
    if (event.key !== preference && event.key !== null) return;
    const saved = savedTheme();
    if (saved !== undefined && saved !== current) select(saved);
  });
  opener.onclick = () => {
    menu.showModal();
    choices.querySelector("[aria-pressed=true]").focus();
  };
  $("#closeArt").onclick = () => menu.close();
}
