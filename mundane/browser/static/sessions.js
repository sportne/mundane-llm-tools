import { element } from "./format.js";

const $ = selector => document.querySelector(selector);
const dialog = $("#dialog");
const input = $("#sessionName");
const confirm = $("#confirm");
let state, current, sendAction, disabled = true, feedbackTimer, finishName;
const labels = { save: "Saving…", rename: "Renaming…", delete: "Deleting…", refresh: "Refreshing…",
  new: "Starting chat…", load: "Loading session…", compact: "Summarizing context…", models: "Discovering models…" };

// SVG is a drawing language inside the HTML page. createElementNS identifies these as SVG
// elements. The namespace string names the language and triggers no download.
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", "#" + name);
  svg.append(use);
  return svg;
}

function nameError(message = "") {
  input.setCustomValidity(message);
  $("#nameError").hidden = !message;
  $("#nameError").textContent = message;
  if (message) input.focus();
}

// Reuse the dialog in index.html for several tasks. The caller supplies a function named
// accept here, which runs later if the user confirms the choice.
function ask(title, description, action, accept, value, danger = false) {
  let revision = state.revision;
  finishName = null;
  input.readOnly = confirm.disabled = false;
  dialog.classList.toggle("catalog", !action);
  $("#dialogTitle").textContent = title;
  $("#description").textContent = description;
  $("#modelList").replaceChildren();
  $("#dismiss").textContent = action ? "Cancel" : "Close";
  confirm.hidden = !action;
  confirm.textContent = action;
  confirm.classList.toggle("danger", danger);
  input.hidden = value === undefined;
  input.value = value ?? "";
  nameError();
  confirm.onclick = () => {
    // The confirmation belongs to what the user saw when this dialog opened. A different
    // tab may have changed the session in the meantime.
    if (revision !== state.revision) {
      dialog.close();
      feedback("The conversation changed. Check the current session and try again.", true);
      return;
    }
    if (!input.hidden) {
      input.value = input.value.trim();
      if (!/^[a-z0-9][a-z0-9-]{0,63}$/.test(input.value)) {
        nameError("Start with a lowercase letter or digit. Use only lowercase letters, digits and hyphens.");
        return;
      }
      // A successful POST only queues the save. Wait for its result before closing.
      const before = state.result?.id;
      const conversation = state.conversation;
      const operation = action.toLowerCase();
      input.readOnly = confirm.disabled = true;
      confirm.textContent = labels[operation];
      $("#dismiss").textContent = "Close";
      // Remember this attempt until sessionControls sees that work has finished. A naming
      // error leaves the input open for correction.
      finishName = () => {
        const result = state.result;
        if (state.conversation !== conversation || !result?.error || result.message ||
            result.id === before || result.action !== operation) {
          dialog.close();
          return;
        }
        revision = state.revision;
        input.readOnly = confirm.disabled = false;
        confirm.textContent = action;
        $("#dismiss").textContent = "Cancel";
        feedback("");
        nameError(result.error);
      };
      accept(input.value);
      return;
    }
    dialog.close();
    accept(input.value);
  };
  dialog.showModal();
  if (!input.hidden) input.select();
}

input.oninput = () => nameError();
input.onkeydown = event => { if (event.key === "Enter" && !event.isComposing) confirm.click(); };
$("#dismiss").onclick = () => dialog.close();

function showModels(rows) {
  ask("Available models", rows.length ? "Capabilities reported by the configured endpoint. The active model stays the same." :
    "The endpoint returned no models.", "");
  if (!rows.length) return;
  const table = element("table");
  [["Model", "Context", "Tools", "Thinking", "Vision"], ...rows].forEach((row, i) => {
    const tr = element("tr");
    if (i && row[0] === state.model) tr.className = "selected";
    for (const value of row) tr.append(element(i ? "td" : "th", value));
    table.append(tr);
  });
  $("#modelList").append(table);
}

export function confirmDraft(replace) {
  ask("Replace your draft?", "Your unsent text will be lost.", "Replace draft", replace, undefined, true);
}

// Two kinds of work can be lost when switching chats. Python tracks unsaved messages in
// dirty. Only this tab knows about text still in the message box.
function leave(item) {
  const go = () => sendAction(item ? "load" : "new", { id: item?.id, discard: state.dirty });
  const draft = $("textarea").value.trim();
  if (state.dirty || draft) {
    const loss = state.dirty ? (draft ? "Unsaved messages and your draft" : "Unsaved messages") : "Your unsent draft";
    ask("Leave this chat?", loss + " will be lost. Files already written stay on disk.",
        "Discard and continue", go, undefined, true);
  } else go();
}

function searchKey(name) {
  return name.toLowerCase().trim().replace(/[\s-]+/g, "-");
}

// Filter the saved session descriptions in this tab. Each row gets its own buttons that
// remember the ID of the matching session on the server.
function list() {
  const target = $("#sessionList");
  const query = searchKey($("#filter").value);
  target.replaceChildren();
  for (const item of state.sessions) {
    if (!searchKey(item.name).includes(query)) continue;
    const active = item.id === current?.id;
    const row = element("div", undefined, active ? "entry current" : "entry");
    const open = element("button", undefined, "openChat");
    const text = element("span");
    const date = new Date(item.updated);
    const stamp = date.toDateString() === new Date().toDateString() ? "Today" :
      date.toLocaleDateString(undefined, { month: "short", day: "numeric" });
    const count = item.turns + (item.turns === 1 ? " turn" : " turns");
    text.append(element("strong", item.name), element("small", stamp + " · " + count + (item.kept ? "" : " · Auto")));
    open.append(icon("chat"), text);
    open.title = item.name + " · " + date.toLocaleString();
    open.setAttribute("aria-current", String(active));
    open.disabled = disabled || active;
    open.onclick = () => leave(item);
    row.append(open);
    if (!active) {
      const remove = element("button", undefined, "remove");
      remove.title = "Delete " + item.name;
      remove.setAttribute("aria-label", remove.title);
      remove.append(icon("trash"));
      remove.disabled = disabled;
      remove.onclick = () => ask("Delete session?", "This permanently deletes “" + item.name +
        "” and its recorded history from disk.", "Delete", () =>
        sendAction("delete", { id: item.id, confirm: item.name }), undefined, true);
      row.append(remove);
    }
    target.append(row);
  }
  if (!target.childElementCount) {
    target.append(element("p", query ? "No matching sessions." : "Saved chats for this workspace will appear here."));
  }
}

function feedback(message, error = false) {
  clearTimeout(feedbackTimer);
  const bar = $("#feedback");
  bar.classList.toggle("error", error);
  bar.textContent = message || "";
  bar.hidden = !message;
  if (!error && !state.active) feedbackTimer = setTimeout(() => { bar.hidden = true; }, 4800);
}

// app.js calls this once to attach handlers. action sends the chosen operation to Python,
// where the session files are managed.
export function setupSessions(data, action) {
  sendAction = action;
  const storage = $("#storage");
  storage.append(element("strong", data.days ? "Automatic history" : "Manual saves"));
  storage.append(data.demo ? "Demo sessions disappear when the server stops." :
    data.days ? "Plaintext chat and tool results. Unkept sessions expire after " + data.days + " days." :
    "Save to keep a conversation on this device.");
  $("#filter").oninput = list;
  $("#newChat").onclick = () => leave();
  $("#refreshList").onclick = () => action("refresh");
  $("#models").onclick = () => action("models");
  $("#compact").onclick = () => ask("Compact context?", "Ask the model to summarize this chat. The visible transcript stays here. " +
    (data.days ? "The summary will be saved automatically." : "After saving, reopening loads the summary and any later messages."),
    "Compact", () => action("compact"));
  $("#rename").onclick = () => ask("Rename session", "Use lowercase letters, digits and hyphens.",
    "Rename", name => action("rename", { name }), current.name);
  $("#save").onclick = () => {
    if (current?.kept) return action("save", { name: current.name });
    const words = state.first?.toLowerCase().match(/[a-z0-9]+/g) || [];
    let label = current?.name || words.shift()?.slice(0, 40) || "chat";
    if (!current) {
      for (const word of words) {
        if (label.length + word.length >= 40) break;
        label += "-" + word;
      }
    }
    ask("Save session", "Choose a name using lowercase letters, digits and hyphens. " +
      "This keeps the context, including tool results, in plaintext until you delete it.",
      "Save", name => action("save", { name }), label);
  };
}

// Use each new snapshot to refresh the name and save status. Compare result IDs before
// announcing an outcome so later polls do not repeat it.
export function updateSessions(data) {
  const previous = state;
  state = data;
  current = data.sessions.find(item => item.id === data.selected);
  if (data.reset) $("#filter").value = "";
  $("#chatName").textContent = current?.name || (data.completed ? "Untitled chat" : "New chat");
  $("#rename").hidden = !current;
  $("#savedState").textContent = data.dirty ? "Unsaved chat" : current ? (current.kept ? "Chat saved" : "Auto-saved") : "";
  $("#save span").textContent = current && !current.kept ? "Keep" : "Save";
  if (["review", "compare", "evidence", "check"].includes((data.active || data.result)?.action)) {
    feedback("");
  } else if (data.active) {
    feedback(labels[data.active.action]);
  } else if (data.result && data.result.id !== previous?.result?.id && previous) {
    const { error, message, models } = data.result;
    feedback(error || message, Boolean(error));
    if (models && !error && !dialog.open) showModels(models);
  }
  if (!previous || !data.active) list();
}

export function sessionControls(busy) {
  if (!state) return;
  if (!busy && finishName) {
    if (dialog.open) finishName();
    finishName = null;
  }
  const changed = disabled !== busy;
  disabled = busy;
  for (const id of ["newChat", "refreshList", "models", "rename"]) $("#" + id).disabled = busy;
  $("#compact").disabled = busy || !state.completed;
  $("#save").disabled = busy || !state.completed || (current?.kept && !state.dirty);
  if (!changed) return;
  for (const button of document.querySelectorAll("#sessionList button")) {
    button.disabled = busy || button.getAttribute("aria-current") === "true";
  }
}
