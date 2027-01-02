import { element } from "./format.js";
import { guardActions, jobPage, ownerOf, queueLabel, sessionLocation, sessionPath } from "./live.js";

const $ = selector => document.querySelector(selector);
const dialog = $("#dialog");
const input = $("#sessionName");
const confirm = $("#confirm");
let state, current, sendAction, switchChat, disabled = true, feedbackTimer, finishName;
const labels = { save: "Saving…", rename: "Renaming…", delete: "Deleting…", refresh: "Refreshing…",
  new: "Starting chat…", load: "Loading session…", compact: "Summarizing context…", models: "Discovering models…",
  model: "Switching model…", delegation: "Changing tool calling mode…" };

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
function ask(title, description, action, accept, value, danger = false, localDraft = false) {
  let revision = state.revision;
  const {chatId, conversation} = state;
  finishName = null;
  input.readOnly = confirm.disabled = false;
  dialog.classList.toggle("catalog", !action);
  $("#dialogTitle").textContent = title;
  $("#description").textContent = description;
  $("#modelList").replaceChildren();
  $("#modelPicker").hidden = true;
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
    // Local draft edits survive progress updates, but never a chat switch.
    if (!dialog.open || chatId !== state.chatId ||
        (localDraft ? conversation !== state.conversation : revision !== state.revision)) {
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
input.onkeydown = event => { if (event.key === "Enter" && !event.repeat && !event.isComposing) confirm.click(); };
$("#dismiss").onclick = () => dialog.close();

// Discovery is optional. Some endpoints accept a model ID but do not offer a catalog.
let role, restoreFocus;
const sessionOwner = () => [state?.chatId, state?.conversation, state?.selected, current?.name, current?.kept];
guardActions($("#newChat"), sessionOwner);
guardActions($("#chatbar"), sessionOwner);
guardActions($("#historyWarning"), sessionOwner);
guardActions($("#compact"), sessionOwner);
guardActions($("#modelPicker"), () => [...sessionOwner(), role, state?.model, state?.translator]);
const modelName = $("#modelName");
function selectedModel(data = state) {
  return role === "primary" ? data.model : data.translator;
}

function chooseRole(next) {
  role = next;
  for (const button of document.querySelectorAll("#modelRoles [data-role]")) {
    button.setAttribute("aria-pressed", String(button.dataset.role === role));
  }
  $("#modelList").replaceChildren();
  modelName.value = selectedModel() || "";
  modelName.focus();
  modelName.select();
  modelStatus();
  modelControls();
}

function modelStatus() {
  const fallback = role === "primary" ? state.defaultModel : state.defaultTranslator;
  $("#modelStatus").textContent = "Default · " + (fallback || selectedModel());
}

function modelControls() {
  if (!dialog.open || $("#modelPicker").hidden) return;
  for (const button of document.querySelectorAll("#modelPicker button")) button.disabled = disabled;
  $("#modelRoles").hidden = !state.canDelegate;
  $("#nativeMode").checked = !state.delegated;
  $("#translatedMode").checked = Boolean(state.delegated);
  const pending = role === "translator" && modelName.value.trim() !== selectedModel();
  $("#nativeMode").disabled = $("#translatedMode").disabled = disabled || !state.canDelegate || pending;
  const translator = state.translatorConfigured ? "the configured translator endpoint" : "the primary endpoint";
  $("#modeInfo").textContent = !state.canDelegate ? "The Responses API supports native mode only." :
    state.delegated ? "Primary replies and tool definitions go to " + state.translator + " on " + translator + "." :
    "Translation sends primary replies and tool definitions to " + state.translator + " on " + translator +
      ". Earlier tool calls stay as text even if you switch back.";
  if (state.delegated && !state.tools.length) {
    $("#modeInfo").textContent = "Translation paused in chat. Enabling a tool resumes translation with " +
      state.translator + " on " + translator + ".";
  }
  if (pending) {
    $("#modeInfo").textContent += " Choose Use model or restore the current ID before changing modes.";
  }
  $("#modelContext").hidden = role !== "primary";
  $("#applyModel").disabled = disabled || !modelName.value.trim() || modelName.value.trim() === selectedModel();
  $("#resetModel").disabled = disabled ||
    selectedModel() === (role === "primary" ? state.defaultModel : state.defaultTranslator);
}

function showModels(rows) {
  $("#modelList").replaceChildren();
  $("#modelStatus").textContent = rows.length ? "Choose an ID, then select Use model." : "No models listed. Enter an ID above.";
  if (!rows.length) return;
  const table = element("table");
  [["Model", "Context", "Tools", "Thinking", "Vision"], ...rows].forEach((row, i) => {
    const tr = element("tr");
    if (i && row[0] === selectedModel()) tr.className = "selected";
    for (const [column, value] of row.entries()) {
      const cell = element(i ? "td" : "th");
      if (i && column === 0) {
        const pick = element("button", value);
        pick.onclick = () => {
          modelName.value = value;
          modelName.focus();
          modelControls();
        };
        cell.append(pick);
      } else cell.textContent = value;
      tr.append(cell);
    }
    table.append(tr);
  });
  $("#modelList").append(table);
}

export function confirmDraft(replace) {
  ask("Replace your draft?", "Your unsent text, attachments and recipient choices will be lost.", "Replace draft", replace, undefined, true, true);
}

export function confirmDiscard(title, description, discard) {
  ask(title, description, "Discard", discard, undefined, true, true);
}

export function confirmRecipientRemoval(name, remove) {
  ask(name ? "Remove " + name + "?" : "Clear recipients?",
    "Unsent standing instructions for the removed agents will be lost.", "Remove", remove, undefined, true, true);
}

export function closeChat(primary, draft, close) {
  const loss = state.dirty && draft ? "Unsaved messages and drafts" : state.dirty ? "Unsaved messages" : "Drafts";
  const verb = primary ? "Clear" : "Close";
  const go = () => primary ? sendAction("new", {discard: state.dirty}) : close();
  if (draft || state.dirty) {
    ask(verb + " this chat?", loss + " will be lost. Saved sessions and files stay on disk.",
      "Discard and " + verb.toLowerCase(), go, undefined, true);
  } else go();
}

// Two kinds of work can be lost when switching chats. Python tracks unsaved messages in
// dirty. Only this tab knows about text still in the message box.
function leave(item) {
  const owner = item && ownerOf(item.id);
  if (owner && owner !== state.chatId) return switchChat(owner);
  const go = () => sendAction(item ? "load" : "new", { id: item?.id, discard: state.dirty });
  const draft = $("textarea").value.trim() || !$("#attachments").hidden || !$("#recipients").hidden || !$("#agentRetry").hidden;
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
    open.title = item.name + " · " + date.toLocaleString() + "\n" + sessionLocation(state, item.id);
    open.setAttribute("aria-current", String(active));
    open.disabled = disabled || (active && !state.agents?.unverified);
    if (active && state.agents?.unverified) open.prepend("Reload ");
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

let copyTimer;
function updateFolderButton(copied = false) {
  clearTimeout(copyTimer);
  const button = $("#copyFolder");
  button.hidden = !state.sessionRoot;
  button.title = copied ? "Folder path copied" :
    state.selected ? "Copy session folder path" : "Copy parent folder path for new sessions";
  button.setAttribute("aria-label", button.title);
  button.querySelector("use").setAttribute("href", copied ? "#tick" : "#copy");
  if (copied) copyTimer = setTimeout(updateFolderButton, 1800);
}

// app.js calls this once to attach handlers. action sends the chosen operation to Python,
// where the session files are managed.
export function setupSessions(data, action, change) {
  sendAction = action;
  switchChat = change;
  const storage = $("#storage");
  storage.append(element("strong", data.days ? "Automatic history" : "Saved chats"));
  storage.append(data.demo ? "Demo sessions disappear when the server stops." :
    data.days ? "Plaintext chat, agent conversations and tool results. Unkept sessions expire after " + data.days + " days." :
    "Save once to keep this chat and autosave future messages on this device.");
  $("#filter").oninput = list;
  $("#newChat").onclick = () => leave();
  $("#refreshList").onclick = () => action("refresh");
  $("#models").onclick = () => {
    const workflows = $("#switch").hidden ? "" : " Other workspace views use the primary chat's model.";
    ask("Models and tool calling", "Mode changes take effect immediately. Select Use model to apply an ID. " +
      "Both affect this chat across tabs." + workflows + " Your config stays unchanged.", "");
    $("#modelPicker").hidden = false;
    chooseRole("primary");
  };
  $("#toolMode").onchange = event => action("delegation", {enabled: event.target.value === "translated"});
  for (const button of document.querySelectorAll("#modelRoles [data-role]")) {
    button.onclick = () => chooseRole(button.dataset.role);
  }
  modelName.oninput = modelControls;
  modelName.onkeydown = event => {
    if (event.key === "Enter" && !event.repeat && !event.isComposing) $("#applyModel").click();
  };
  $("#discoverModels").onclick = () => action("models", {role});
  $("#applyModel").onclick = () => action("model", {role, name: modelName.value.trim()});
  $("#resetModel").onclick = () => action("model", {role, name: null});
  $("#historyWarning button").onclick = $("#compact").onclick = () => ask("Compact context?", "Ask the model to summarize this chat. The visible transcript stays here. " +
    (data.days || current?.kept ? "The summary will be saved automatically." : "After saving, reopening loads the summary and any later messages."),
    "Compact", () => action("compact"));
  $("#rename").onclick = () => ask("Rename session", "Use lowercase letters, digits and hyphens.",
    "Rename", name => action("rename", { name }), current.name);
  $("#copyFolder").onclick = async () => {
    const path = sessionPath(state, state.selected);
    let copied = false;
    try {
      await navigator.clipboard.writeText(path);
      copied = true;
    } catch {
      // The browser may deny clipboard access or omit the API altogether.
    }
    if (path !== sessionPath(state, state.selected)) return;
    updateFolderButton(copied);
    if (!copied) window.prompt("Clipboard unavailable. Copy the folder path manually.", path);
  };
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
      "This saves current and future messages, tool results and private agent conversations in plaintext until you delete the chat.",
      "Save", name => action("save", { name }), label);
  };
}

// Use each new snapshot to refresh the name and save status. Compare result IDs before
// announcing an outcome so later polls do not repeat it.
export function updateSessions(data) {
  const previous = state;
  state = data;
  const paused = data.delegated && !data.tools.length;
  $("#model").textContent = paused ? "Translation paused · " + data.model :
    data.delegated ? "Translated · " + data.model + " + " + data.translator : "Native · " + data.model;
  $("#models").title = "Choose models and tool calling mode · " + $("#model").textContent;
  const configured = data.window.toLocaleString() + " configured tokens";
  const mismatch = data.primaryContext && data.primaryContext !== data.window ?
    " Catalog reports " + data.primaryContext.toLocaleString() + " for " + data.model + "." : "";
  $("#tokens").textContent = data.used.toLocaleString() + " estimated / " + configured + "." + mismatch;
  $("#modelContext").textContent = "Context stays at " + configured + " when you switch." + mismatch;
  if (dialog.open && !$("#modelPicker").hidden) {
    // Another tab may change both the model and the mode between polls. The
    // latest action alone cannot tell us whether this field needs updating.
    const before = selectedModel(previous);
    const changed = before !== selectedModel();
    if (changed) {
      $("#modelList").replaceChildren();
      if (modelName.value.trim() === before) modelName.value = selectedModel();
    }
    const {active, result} = data;
    const status = $("#modelStatus");
    if (active) status.textContent = active.queued ? queueLabel(active) : labels[active.action] || "Workspace busy…";
    else if (changed || (result && result.id !== previous?.result?.id)) {
      if (result?.error && (result.action === "delegation" || result.role === role)) status.textContent = result.error;
      else if (result?.action === "models" && result.role === role) showModels(result.models);
      else if (changed && modelName.value.trim() !== selectedModel()) {
        status.textContent = "Now using " + selectedModel() + ". Your edit is still here.";
      } else modelStatus();
    }
  }
  current = data.sessions.find(item => item.id === data.selected);
  if (data.reset || data.chatId !== previous?.chatId) $("#filter").value = "";
  $("#chatName").textContent = current?.name || (data.completed || data.pendingSave ? "Untitled chat" : "New chat");
  $("#chatName").title = sessionLocation(data, data.selected);
  if (data.sessionRoot !== previous?.sessionRoot || data.selected !== previous?.selected ||
      data.chatId !== previous?.chatId) updateFolderButton();
  $("#rename").hidden = !current;
  $("#savedState").textContent = data.agents?.unverified ? "Check save" : data.dirty ? "Unsaved chat" : !current ? "" :
    current.kept ? "Chat saved" : data.days ? "Auto-saved" : "Keep to autosave";
  const save = $("#save");
  const action = current && !current.kept ? "Keep" : "Save";
  save.setAttribute("aria-label", action);
  save.title = action + " conversation";
  const job = data.active || data.result;
  if (data.chatId !== previous?.chatId || jobPage(job) !== "chat" || job?.action === "check") {
    feedback("");
  } else if (data.active) {
    feedback(labels[data.active.action]);
  } else if (data.result && data.result.id !== previous?.result?.id && previous) {
    const { error, message } = data.result;
    feedback(error || message, Boolean(error));
  }
  if (!previous || previous.chatId !== data.chatId || !data.active) list();
}

export function sessionControls(busy) {
  if (!state) return;
  if (!busy && finishName) {
    if (dialog.open) finishName();
    finishName = null;
  }
  $("#save").disabled = busy || !(state.completed || state.pendingSave) ||
    (current?.kept && !state.dirty && !state.agents?.cleanupPending && !state.agents?.unverified);
  busy = busy || Boolean(state.pendingInput);
  const changed = disabled !== busy;
  // Jobs started in another tab can disable the focused control too.
  if (changed && busy && $("#modelPicker").contains(document.activeElement)) restoreFocus = document.activeElement;
  disabled = busy;
  modelControls();
  if (!busy && restoreFocus) {
    if (dialog.open && !$("#modelPicker").hidden && [document.body, dialog, restoreFocus].includes(document.activeElement)) {
      (restoreFocus.disabled || !restoreFocus.isConnected ? modelName : restoreFocus).focus();
    }
    restoreFocus = null;
  }
  for (const id of ["newChat", "refreshList", "models", "rename"]) $("#" + id).disabled = busy;
  $("#historyWarning button").disabled = $("#compact").disabled = busy || !state.completed || Boolean(state.agents?.saveBlocked);
  if (!changed) return;
  for (const button of document.querySelectorAll("#sessionList button")) {
    button.disabled = busy || (button.getAttribute("aria-current") === "true" && !state.agents?.unverified);
  }
}
