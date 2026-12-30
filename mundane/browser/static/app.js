// This is the entry point loaded by index.html. Each import brings in functions from a
// neighboring file. To trace a message, start at the form handler at the bottom, then
// follow submit, poll and update.
import { updateTools } from "./tools.js";
import { updateConversation } from "./conversation.js";
import { clearReviewRequest, reviewPage, reviewControls } from "./review.js";
import { portPage, portControls } from "./port.js";
import { element, format } from "./format.js";
import { setupSessions, updateSessions, sessionControls, confirmDraft } from "./sessions.js";
import { permissions, approvalControls, showProposal, writeReceipts } from "./approval.js";

// The browser turns HTML into a tree of objects called the DOM. Our $ shortcut finds the
// first element matching a CSS selector. For example, $("#send") finds the button with
// id="send".
const $ = selector => document.querySelector(selector);
const prompt = $("textarea");
const send = $("#send");
const transcript = $("#transcript");
const scroll = $("#scroll");

// The launcher puts the access token after # in the URL. Save it for reloads in this tab
// and remove it from the address bar. request() adds it to API calls below.
const token = location.hash.slice(1) || sessionStorage.getItem("access");
if (location.hash) {
  sessionStorage.setItem("access", token);
  history.replaceState(null, "", "/");
}

// A button names its panel with aria-controls in index.html. Change both visibility and the
// state reported to screen readers when it opens or closes.
function panel(button, open) {
  const target = document.getElementById(button.getAttribute("aria-controls"));
  target.hidden = !open;
  button.setAttribute("aria-expanded", String(open));
}

const left = $("#toggleSessions");
const right = $("#toggle");
panel(left, window.innerWidth >= 800);
panel(right, window.innerWidth >= 1110);
// Assigning a function to onclick tells the browser what to run later when someone
// activates this button. The window widths match the floating panels in sessions.css.
left.onclick = () => {
  if (window.innerWidth < 800) panel(right, false);
  panel(left, $("#sessions").hidden);
};
right.onclick = () => {
  if (window.innerWidth < 800) panel(left, false);
  panel(right, $("#inspector").hidden);
};
function closeFloatingPanels() {
  if (window.innerWidth < 1110) panel(right, false);
  if (window.innerWidth < 800) panel(left, false);
}
$("main").addEventListener("pointerdown", closeFloatingPanels);
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && !$("#dialog").open) closeFloatingPanels();
});
// Change one class on the top-level html element. The color variables in app.css then
// update the page, and the icon offers the opposite theme.
function theme(dark) {
  document.documentElement.classList.toggle("dark", dark);
  $("#theme use").setAttribute("href", dark ? "#sun" : "#moon");
}
theme(matchMedia("(prefers-color-scheme: dark)").matches);
$("#theme").onclick = () => theme(!document.documentElement.classList.contains("dark"));

let state, submitting = false, online = false, timer, generation = 0;
const suggestions = [
  "Give me a tour of this project. What are the main files and how do they fit together?",
  "Where does execution start? Trace the main workflow through the code.",
  "How are tests organized and what behaviors do they cover?"
];

// Unsent text belongs to this tab. Only the tab that agreed to discard
// a specific draft may clear it when a session switch succeeds.
const recovered = [];
let discardOnSwitch;
function recoveryControls() {
  const box = $("#draftRecovery");
  box.hidden = !recovered.length;
  if (box.hidden) return;
  const restore = $("#restoreDraft");
  restore.disabled = prompt.disabled || Boolean(prompt.value);
  restore.title = prompt.value ? "Clear the message box before restoring a draft." : "Restore into the current chat";
  const count = recovered.length === 1 ? "One draft" : recovered.length + " drafts";
  $("#draftRecovery span").textContent = "Chat changed. " + count + " set aside in this tab.";
}

$("#restoreDraft").onclick = () => draft(recovered.pop());
$("#discardDraft").onclick = () => {
  recovered.pop();
  recoveryControls();
};

function draft(text) {
  prompt.value = text;
  resize();
  prompt.focus();
}

function offerDraft(text) {
  if (prompt.disabled) return;
  if (prompt.value.trim() && prompt.value !== text) confirmDraft(() => draft(text));
  else draft(text);
}

// The first server reply describes this workspace. Fill in the stable parts of the page
// once and connect the controls to their handlers.
function configure(data) {
  document.title = data.name + " · Mundane";
  $("#workspace").textContent = data.name;
  $("#path").textContent = data.workspace;
  if (data.port) return;
  permissions(data);
  setupSessions(data, action);
  $("#model").textContent = data.model;
  $("#rootCount").textContent = data.roots.length;
  $("#roots").textContent = data.roots.join("\n") || "No file access";
  $("#toolCount").textContent = data.tools.length;
  for (const name of data.tools) {
    $("#toolsList").append(element("code", name), data.descriptions[name]);
  }
  if (data.demo) {
    $("#intro").textContent = "Review real edits in a disposable inventory project. Replies are scripted.";
    if (data.demoGit === false) $("#intro").textContent += " Install Git to try commit review.";
    suggestions[0] = "Why does an order for the last five units fail?";
    suggestions[1] = "Fix the comparison in stock.py so an exact match succeeds.";
    suggestions[2] = "Create inventory.md with a short note about the stock check.";
    $(".suggestions button:nth-child(1) span").textContent = "Trace a stock issue";
    $(".suggestions button:nth-child(2) span").textContent = "Fix the comparison";
    $(".suggestions button:nth-child(2) use").setAttribute("href", "#pencil");
    $(".suggestions button:nth-child(3) span").textContent = "Create a file";
    $(".suggestions button:nth-child(3) use").setAttribute("href", "#file");
  }
  document.querySelectorAll(".suggestions button").forEach((button, i) => {
    button.onclick = () => offerDraft(suggestions[i]);
  });
}

// Refresh button availability together. submitting covers the short wait for Python to
// acknowledge a request. active describes a job that may run much longer.
function controls() {
  // Below, ?. stops at a missing value. Before the first reply, state?.active gives
  // undefined so controls can draw without a job.
  approvalControls(online, submitting);
  const active = state?.active;
  const locked = !online || submitting;
  if (state?.port) return portControls(state, locked);
  if (state) {
    reviewControls(state, locked);
    updateTools(state, locked, action, submit);
  }
  prompt.disabled = !state || ["new", "load"].includes(active?.action);
  sessionControls(locked || Boolean(active));
  send.title = active?.cancellable ? (active.action === "chat" ? "Stop response" : "Stop operation") : "Send message";
  send.setAttribute("aria-label", send.title);
  $("#send use").setAttribute("href", active?.cancellable ? "#stop" : "#up");
  composerControls();
}

function composerControls() {
  const active = state?.active;
  recoveryControls();
  send.disabled = !online || submitting || (active ? active.stopping || !active.cancellable : !prompt.value.trim());
}

// Let the message box shrink first, then measure the height its text needs. Typing only
// updates the composer so the rest of the page stays in place.
function resize() {
  prompt.style.height = "auto";
  prompt.style.height = prompt.scrollHeight + "px";
  $("#draftScope").hidden = !prompt.value.trim();
  composerControls();
}
prompt.oninput = resize;
// Keep Shift+Enter for a newline and let an input method finish composing characters.
// Ordinary Enter takes the same form submission path as clicking Send.
prompt.onkeydown = e => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    if (!state?.active && !send.disabled) $("form").requestSubmit();
  }
};

// Build one article in memory. conversation.js inserts completed turns in the transcript.
// update() also uses this function for the temporary progress row.
function renderTurn(turn, active) {
  const article = element("article");
  if (turn.retained?.length) {
    article.append(element("div", "Retained instructions", "summary"));
    for (const request of turn.retained) article.append(element("div", request, "question"));
  }
  if (turn.question !== null) article.append(element("div", turn.question, "question"));
  else article.append(element("div", "Saved summary", "summary"));
  const byline = element("div", undefined, "byline");
  const logo = element("img");
  logo.src = "/mark.svg";
  logo.alt = "";
  byline.append(logo, "Mundane");
  const answer = element("div", undefined, "answer");
  article.append(byline, answer);
  writeReceipts(answer, turn.writes);
  if (active) {
    article.id = "pending";
    const status = turn.stopping ? "Stopping…" : turn.review ? "Waiting for your approval" :
      turn.events.at(-1)?.text || "Starting…";
    answer.append(element("div", status, "status"));
  } else if (turn.error) {
    answer.append(element("div", turn.error, "error"));
    const retry = element("button", "Edit and retry", "retry");
    retry.onclick = () => offerDraft(turn.question);
    answer.append(retry);
  } else {
    format(answer, turn.answer);
    const copy = element("button", "Copy response", "copy");
    copy.onclick = async () => {
      try {
        await navigator.clipboard.writeText(turn.answer);
        copy.textContent = "Copied";
      } catch {
        copy.textContent = "Copy unavailable";
      }
      setTimeout(() => { copy.textContent = "Copy response"; }, 2000);
    };
    answer.append(copy);
  }
  return article;
}

// The revision tells Python which version of the workspace the user was looking at. A
// change from another tab can make this action stale.
function action(action, options) {
  return submit("action", {action, ...options, revision: state.revision});
}

// Draw without replacement so every illustration gets a turn.
let remainingScenes = [];
function welcomeScene() {
  const art = $("#welcome .art");
  if (!remainingScenes.length) remainingScenes = art.dataset.scenes.split(" ");
  const last = sessionStorage.getItem("welcomeScene");
  const choices = remainingScenes.filter(scene => scene !== last);
  const next = choices[Math.floor(Math.random() * choices.length)] || remainingScenes[0];
  remainingScenes = remainingScenes.filter(scene => scene !== next);
  sessionStorage.setItem("welcomeScene", next);
  art.src = next;
}

function updateActivity({active, activity, approval, result, count}) {
  const log = $("#events");
  const latest = active || activity;
  log.replaceChildren();
  if (!active) {
    if (result?.error && result.action !== "chat") log.append(element("li", "Operation failed", "failed"));
    else if (result?.message) log.append(element("li", result.message));
    if (activity) log.append(element("li", activity.error ? "Turn ended" : "Response complete", activity.error ? "failed" : ""));
    else if (!log.childElementCount) log.append(element("li", count ? "Session loaded" : "Ready for a question"));
  }
  if (!latest) return;
  if (approval) log.append(element("li", "Waiting for approval", "busy"));
  for (const event of latest.events.slice().reverse()) {
    log.append(element("li", event.text, log.childElementCount ? "" : "busy"));
  }
  if (!active || active.action === "chat") log.append(element("li", "Question received"));
}

// Apply one snapshot from Python. Measure the distance from the bottom before changing the
// page so new activity can follow the conversation without moving someone reading older
// replies.
function update(data) {
  const pinned = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 80;
  const chat = data.active?.action === "chat" ? data.active : null;
  const starting = chat && !state?.active;
  if (!state) configure(data);
  if (data.host) {
    $("#remote").hidden = false;
    $("#remote").textContent = "SSH · " + data.host + " · " + data.connection;
    $("#remote").classList.toggle("error", data.connection !== "Connected");
  }
  $("#uncertain").hidden = !data.uncertain;
  if (data.uncertain) $("#uncertain").textContent =
    "Remote write outcome unknown. Ask to read " + data.uncertain + " before editing again.";
  showProposal(data.approval?.path ? data.approval : null, submit);
  if (data.port) {
    portPage(data, action, submit);
    state = data;
    return;
  }
  reviewPage(data, action, submit);
  if (data.reset) {
    closeFloatingPanels();
    if (prompt.value.trim() && prompt.value !== discardOnSwitch) recovered.push(prompt.value);
    prompt.value = "";
    resize();
  }
  if (data.reset || !data.active) discardOnSwitch = undefined;
  updateSessions(data);
  $("#pending")?.remove();
  const welcome = !data.count && !chat;
  $("#welcome").hidden = !welcome;
  if (welcome && (!state || data.reset)) welcomeScene();
  updateConversation(data, request, renderTurn, notice);
  if (chat) transcript.append(renderTurn({...chat, review: Boolean(data.approval)}, true));
  updateActivity(data);
  const percent = Math.round(100 * data.used / data.window);
  $("progress").value = percent;
  $("#percent").textContent = percent + "%";
  $("#tokens").textContent = data.used.toLocaleString() + " / " + data.window.toLocaleString() + " tokens (est.)";
  if (welcome) {
    if (!state || data.reset) scroll.scrollTop = 0;
  } else if (starting || pinned || !state || data.reset) {
    // Keep the beginning of long answers in view when they arrive.
    const last = transcript.lastElementChild;
    if (last && !data.active && state && last.offsetHeight > scroll.clientHeight) {
      last.querySelector(".byline").scrollIntoView({block: "start"});
    } else scroll.scrollTop = scroll.scrollHeight;
  }
  state = data;
}

function notice(message = "") {
  $("#notice").textContent = message;
  $("#notice").hidden = !message;
}

// fetch sends an HTTP request to server.py. A GET reads data. A POST carries a command
// encoded as JSON text. The returned promise represents a response that may arrive later.
function request(path, body) {
  return fetch("/api/" + path, {
    method: body ? "POST" : "GET",
    headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
    signal: AbortSignal.timeout(path.startsWith("transcript?") ? 60000 : 10000)
  });
}

// Polling means asking for changes repeatedly. await pauses this function while the browser
// stays free to draw the page and handle clicks. Ignore replies from superseded polls.
async function poll() {
  clearTimeout(timer);
  // A submission may start a fresh poll while an older request is in flight.
  const current = ++generation;
  try {
    const query = state ? "?after=" + state.revision + "&seen=" + (state.count ?? 0) : "";
    const result = await request("state" + query);
    if (current !== generation) return;
    if (result.status === 403) {
      online = false;
      notice("Access expired. Open the full link printed by Mundane.");
      controls();
      return;
    }
    if (!result.ok) throw Error();
    // A 204 reply has no body. Otherwise decode the JSON into a JavaScript object and apply
    // it only if it advances our view of the server.
    if (result.status !== 204) {
      const data = await result.json();
      if (current !== generation) return;
      if (!state || data.revision > state.revision) update(data);
    }
    if (!online) notice();
    online = true;
  } catch {
    if (current !== generation) return;
    online = false;
    notice("Connection lost. Retrying… Check that Mundane is running.");
  }
  controls();
  timer = setTimeout(poll, !online ? 2200 : state.active ? 300 : 1400);
}

// Wait for acknowledgement, then read the latest state. If contact is lost, Python may
// still have accepted the command, so retry only the read.
async function submit(path, body) {
  if (submitting || !online) return;
  const leaving = path === "action" && ["new", "load"].includes(body.action);
  const originalDraft = prompt.value;
  // The POST must resolve before a poll can process its conversation switch.
  clearTimeout(timer);
  generation++;
  submitting = true;
  controls();
  notice();
  try {
    const response = await request(path, body);
    if (response.ok) {
      if (leaving) discardOnSwitch = originalDraft;
      if (path === "chat" && prompt.value === body.question) draft("");
    } else {
      clearReviewRequest();
      notice(response.status === 409 ? "The workspace changed. Check the latest state." :
        "Request rejected. Check your message and try again.");
    }
  } catch {
    notice("Request unconfirmed. Check the current state before resending.");
  }
  await poll();
  submitting = false;
  controls();
}

// The default form action would navigate away. Keep the page open and send the question or
// stop request through the shared API instead.
$("form").onsubmit = e => {
  e.preventDefault();
  if (send.disabled) return;
  if (state.active) submit("cancel", { id: state.active.id });
  else submit("chat", { question: prompt.value, revision: state.revision });
};
// Start the first read now that the page handlers are in place. Each poll schedules the
// next one, more frequently while work is active.
poll();
