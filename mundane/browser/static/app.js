// This is the entry point loaded by index.html. Each import brings in functions from a
// neighboring file. To trace a message, start at the form handler at the bottom, then
// follow submit, poll and update.
import { updateTools } from "./tools.js";
import { setupImages, imageControls, images, setImages, encodeImages, readyToSend, destination, imageRecipient } from "./images.js";
import { updateConversation, currentPage, restorePage } from "./conversation.js";
import { clearReviewRequest, reviewPage, reviewControls } from "./review.js";
import { portPage, portControls, hasMigrationDraft } from "./port.js";
import { mergePage, mergeControls, mergeApproval, hasMergeDraft } from "./merge.js";
import { copyButton, element, format } from "./format.js";
import { sceneRotation, setupThemes } from "./themes.js";
import { setupSessions, updateSessions, sessionControls, confirmDraft, confirmDiscard, closeChat } from "./sessions.js";
import { openChats, primaryChat, liveControls, queueLabel, isOpen, jobPage, guardAction, guardActions } from "./live.js";
import { permissions, composerHint, approvalControls, showProposal, writeReceipts, recentWork } from "./approval.js";
import { chooseInput, inputControls } from "./chat-input.js";
import { setupOutput, updateOutput, updateActivity } from "./chat-output.js";
import { setupAgents, agentControls, pickerDraft, targetsForSend, renderReports, recipientName, viewRecipients } from "./agents.js";

// The browser turns HTML into a tree of objects called the DOM. Our $ shortcut finds the
// first element matching a CSS selector. For example, $("#send") finds the button with
// id="send".
const $ = selector => document.querySelector(selector);
const prompt = $("textarea");
const send = $("#send");
const stop = $("#stopChat");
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
  if (!open && target.contains(document.activeElement)) button.focus({preventScroll: true});
  target.hidden = !open;
  button.setAttribute("aria-expanded", String(open));
}

const left = $("#toggleSessions");
const right = $("#toggle");
const floatingSessions = matchMedia("(max-width: 799px)");
const floatingInspector = matchMedia("(max-width: 1109px)");
panel(left, !floatingSessions.matches);
panel(right, !floatingInspector.matches);
// Assigning a function to onclick tells the browser what to run later when someone
// activates this button. The window widths match the floating panels in sessions.css.
left.onclick = () => {
  if (floatingSessions.matches) panel(right, false);
  panel(left, $("#sessions").hidden);
};
right.onclick = () => {
  if (floatingSessions.matches) panel(left, false);
  panel(right, $("#inspector").hidden);
};
function closeFloatingPanels() {
  if (floatingInspector.matches) panel(right, false);
  if (floatingSessions.matches) panel(left, false);
}
for (const query of [floatingSessions, floatingInspector]) {
  query.addEventListener("change", event => {
    if (event.matches) closeFloatingPanels();
  });
}
$("main").addEventListener("pointerdown", closeFloatingPanels);
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && !$("dialog[open]")) closeFloatingPanels();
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
let recovered = [];
const parked = new Map();
let discardOnSwitch, lastUpload, unconfirmedInput;
let recipients, assignment, retry;

// Tab-local drafts and recipient selections keep their identity across polls.
const chatOwner = () => [state?.chatId, state?.conversation];
guardActions($("form"), chatOwner);
guardActions(send, () => [...chatOwner(), state?.active?.id, state?.primaryRevision ?? state?.model,
  state?.delegated && state.translator, recipients, images()]);
guardActions($("#allowImages"), () => [...chatOwner(), state?.primaryRevision ?? state?.model,
  state?.primaryVision === "No", images()]);
guardActions($("#draftRecovery"), () => [...chatOwner(), recovered.at(-1)]);
guardActions($("#agentRetry"), () => [...chatOwner(), retry, online]);
guardActions($("#agentMenu"), () => [...chatOwner(), state?.agents?.generation, state?.count]);
guardActions($("#backgroundJob"), () => [...chatOwner(), background?.id, state?.approval?.id, state?.pendingInput?.id]);

function hasDraft(item) {
  return item.text.trim() || item.files.length || item.recipients;
}

// Chat history lives on the server. These drafts exist only in this tab.
window.addEventListener("beforeunload", event => {
  if (hasDraft(currentDraft()) || pickerDraft() || retry || assignment || recovered.length || hasMigrationDraft() || hasMergeDraft() ||
      [...parked.values()].some(item => hasDraft(item) || item.assignment || item.retry || item.recovered.length)) {
    event.preventDefault();
    event.returnValue = true;
  }
});
setupImages(() => state, resize);
setupAgents(request, submit, chosen => {
  recipients = chosen;
  resize();
  prompt.focus();
});

function currentDraft() {
  return {text: prompt.value, files: images(), recipient: imageRecipient(), recipients};
}

function setAsideRecipients(recipients) {
  if (recipients) recovered.push({text: "", files: [], recipients});
}

// Keep request data in the originating tab. A queued lead turn can replace
// state.result before this tab sees it, so reconcile by the original request.
function reconcileAssignment(data) {
  if (!assignment) return;
  const {requestId, uncertain, text, recipients: sent} = assignment;
  const receipt = data.agentReceipts?.find(item => item.requestId === requestId);
  if (uncertain && (receipt || data.active?.requestId === requestId)) {
    if (recipients === sent) {
      recipients = undefined;
      if (prompt.value === text) prompt.value = "";
      resize();
    }
    assignment.uncertain = false;
    notice();
  }
  if (!receipt && data.active?.requestId === requestId) return;
  assignment = undefined;
  if (!receipt) {
    if (!uncertain) recovered.push({text, files: [], recipients: sent});
    return notice("Assignment unconfirmed. Check the chat before sending again.");
  }
  if (!receipt.success) {
    // Only the failed turn itself can be added without changing the
    // meaning of the draft's request to share recent parent dialogue.
    const restore = data.count === sent.count + 1 ? {...sent, count: data.count} : sent;
    // Even an untouched picker owns its selection until the user closes it.
    // Restoring into the composer behind it could pair this brief with a new recipient.
    if ($("#agentMenu").open || hasDraft(currentDraft())) recovered.push({text, files: [], recipients: restore});
    else draft(text, [], "", undefined, restore);
  } else if (receipt.failed.length) {
    setAsideRecipients(retry);
    // Reusing "recent" could now disclose the successful sibling's answer.
    // Keep the original settings generation so a model change requires review.
    retry = {...sent, count: data.count,
      names: receipt.failed.map(i => recipientName(sent.targets[i], sent.targets)).join(", "),
      targets: receipt.failed.map(i => ({...sent.targets[i], context: "none", context_turns: 0}))};
  }
}

$("#selectFailed").onclick = () => {
  if (!online) return viewRecipients(retry);
  recipients = retry;
  retry = undefined;
  notice("Enter the brief again. No parent dialogue selected.");
  resize();
  prompt.focus();
};
$("#dismissRetry").onclick = () => {
  const pending = retry;
  const dismiss = () => {
    if (retry !== pending) return;
    retry = undefined;
    composerControls();
  };
  if (pending.targets.some(t => !t.id && t.instructions !== undefined)) {
    confirmDiscard("Discard failed recipients?", "The settings and standing instructions for " + pending.names + " will be lost.", dismiss);
  } else dismiss();
};

// A peer can close or replace a conversation before this tab observes
// completion. Keep the original binding so a recovered task cannot silently
// go to the new lead or share a different conversation.
function setAside(saved) {
  const {text, files, recipient, recipients, assignment, retry, picker} = saved;
  setAsideRecipients(retry);
  // A lost acknowledgement can leave the original brief in the composer.
  // Keep the copy with the request ID and warn only for that version.
  const same = assignment && assignment.text === text && assignment.recipients === recipients && !files.length;
  if (assignment && !same) recovered.push(assignment);
  if (recipients) setAsideRecipients(picker);
  if (same) recovered.push(assignment);
  else if (picker || hasDraft(saved)) recovered.push({text, files, recipient, recipients: recipients || picker});
}

function recoveryControls() {
  const box = $("#draftRecovery");
  box.hidden = !recovered.length;
  if (box.hidden) return;
  const restore = $("#restoreDraft");
  restore.disabled = prompt.disabled || submitting || Boolean(hasDraft(currentDraft()));
  restore.title = hasDraft(currentDraft()) ? "Clear the message box before restoring a draft." : "Restore into the current chat";
  const count = recovered.length === 1 ? "One draft" : recovered.length + " drafts";
  const warning = recovered.at(-1).requestId ? " Check whether the assignment completed before resending." : "";
  $("#draftRecovery span").textContent = count + " set aside in this tab." + warning;
}

$("#restoreDraft").onclick = () => {
  const saved = recovered.pop();
  draft(saved.text, saved.files, "", saved.recipient, saved.recipients);
};
$("#discardDraft").onclick = () => {
  const saved = recovered.at(-1);
  const discard = () => {
    if (saved !== recovered.at(-1)) return;
    recovered.pop();
    recoveryControls();
  };
  if (saved.recipients?.targets.some(t => !t.id && t.instructions !== undefined)) {
    confirmDiscard("Discard this draft?", "The message, agent settings and standing instructions will be lost.", discard);
  } else discard();
};

function draft(text, files = [], reminder = "", recipient, targets) {
  recipients = targets;
  prompt.value = text;
  setImages(files, recipient);
  if (reminder) notice(reminder);
  prompt.focus();
}

function offerDraft(text, reminder, upload) {
  if (prompt.disabled || submitting) return;
  const replace = () => {
    if (upload && lastUpload !== upload) return notice("This retry expired. Reattach images before sending.");
    draft(text, upload?.files, reminder, upload?.recipient);
    if (upload) lastUpload = undefined;
  };
  if (recipients || images().length || (prompt.value.trim() && prompt.value !== text)) confirmDraft(replace);
  else replace();
}

// Keep drafts, selected files and checkpoints in place when changing screens.
// The active job owns the workspace while waiting for approvals or cancellation.
const pages = {chat: "#layout", review: "#review", merge: "#merge", port: "#port"};
let followChat = true, background, previousChat;

// A secondary chat has no workflow state. Its tabs still lead to the
// workflows configured on the primary chat, including after a reload.
function navigation({withReview, withMerge, withPort}) {
  $("#reviewTab").hidden = !withReview;
  $("#mergeTab").hidden = !withMerge;
  $("#portTab").hidden = !withPort;
  $("#switch").hidden = !withReview && !withMerge && !withPort;
}

function focusPage() {
  const target = $("#layout").hidden ? $("#switch [aria-pressed=true]") : prompt;
  target.focus({preventScroll: true});
}

function guardStop(button, id) {
  guardAction(button, id, async job => {
    await submit("cancel", {id: job});
    // Focus can linger on a disappearing button until the next paint.
    const focused = document.activeElement;
    if (focused !== document.body && focused !== button) return;
    if (state.active?.id === job && !button.disabled && !button.closest("[hidden]")) {
      button.focus({preventScroll: true});
    } else focusPage();
  });
}

// Other screens can show existing data and accept local drafts. Keep the
// current decision and cancellation within reach without starting a second job.
function backgroundJob(data) {
  const {active, approval} = data;
  const bar = $("#backgroundJob");
  const held = !active && data.pendingInput?.held;
  if (active) background = {id: active.id, owner: jobPage(active)};
  if (held) background = {id: null, owner: "chat"};
  // Only announce failures observed while reading another screen. Never
  // resurrect old errors on reload, or offer to stop a finished job.
  const failure = !active && !held && background && data.result?.id === background.id &&
    (data.result.error || (data.result.action === "chat" && data.activity?.error));
  if (!background || (!active && !failure && !held) || (!active?.queued && !$(pages[background.owner]).hidden)) {
    bar.hidden = true;
    background = null;
    return;
  }
  bar.hidden = false;
  const {owner} = background;
  const name = $("#" + owner + "Tab").textContent.trim();
  const detail = held ? "Resolve the pending message before starting new work." :
    failure ? failure : active.queued ? queueLabel(active) : active.stopping ? "Stopping…" :
    approval?.path || approval?.command ? "Waiting for approval" :
    approval ? "Waiting for your answer" : active.events.at(-1)?.text || "Working…";
  const status = $("#jobStatus");
  const text = name + " · " + detail;
  if (status.textContent !== text) status.textContent = status.title = text;
  $("#returnJob").textContent = approval ? "Review request" : "Return";
  $("#returnJob").hidden = !$(pages[owner]).hidden;
  $("#returnJob").onclick = () => {
    showPage(owner, data);
    $("#" + owner + "Tab").focus();
    if (approval?.path || approval?.command) $("#reviewEdit").click();
    else if (approval?.prompt) $(owner === "merge" ? "#mergeConfirm" : "#portQuestion").focus();
  };
  const stop = $("#stopJob");
  $("#dismissJob").hidden = !failure;
  $("#dismissJob").onclick = () => {
    background = null;
    bar.hidden = true;
    focusPage();
  };
  stop.textContent = active?.queued ? "Cancel queued job" : owner === "port" ? "Pause" : "Stop";
  stop.hidden = !active?.cancellable;
  stop.disabled = !active || !online || submitting || Boolean(active.stopping);
  if (active) guardStop(stop, active.id);
}

function showPage(page, data) {
  if (data.primaryChat === false || !Object.hasOwn(pages, page) || $("#" + page + "Tab").hidden) page = "chat";
  if (page === "chat") previousChat = null;
  const revealingChat = page === "chat" && $("#layout").hidden;
  if (page !== "chat" && !$("#layout").hidden) {
    followChat = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 80;
  }
  for (const [name, screen] of Object.entries(pages)) {
    $(screen).hidden = name !== page;
    $("#" + name + "Tab").setAttribute("aria-pressed", String(name === page));
  }
  for (const el of document.querySelectorAll("#toggle, #toggleSessions, .badge")) el.hidden = page !== "chat";
  if (revealingChat) {
    fitPrompt();
    if (followChat) scroll.scrollTop = scroll.scrollHeight;
  }
  sessionStorage.setItem("page", page);
  backgroundJob(data);
  connection(data);
}

// Dismiss only this warning in this tab. A later uncertain write can target the
// same path, even if the intervening verification happened between polls.
let warningKey;
function writeWarning(data) {
  const key = data.uncertain && JSON.stringify([data.chatId, data.conversation, data.uncertainId, data.uncertain]);
  if (key === warningKey) return;
  warningKey = key;
  const banner = $("#uncertain");
  banner.hidden = !key;
  if (!key) return;
  banner.querySelector("span").textContent =
    "Remote write outcome unknown. Ask to read " + data.uncertain + " before editing again.";
  guardAction($("#dismissUncertain"), key, () => { banner.hidden = true; });
}

function connection(data) {
  if (!data.host) return;
  const reviewing = !$("#review").hidden;
  const status = reviewing ? "Review connects on demand" :
    data.withPort && !$("#port").hidden ? data.portConnection : data.connection;
  $("#remote").hidden = false;
  const destination = data.workerSource ? "Worker · " + data.workerSource : "SSH · " + data.host;
  $("#remote").textContent = destination + " · " + status;
  $("#remote").classList.toggle("error", !reviewing && status !== "Connected");
}

// The first server reply describes this workspace. Fill in the stable parts of the page
// once and connect the controls to their handlers.
function configure(data) {
  setupThemes(data.illustrationTheme);
  document.title = data.name + " · Mundane";
  $("#workspace").textContent = data.name;
  $("#path").textContent = data.workspace;
  if (data.setupWarnings?.length) {
    $("#setupWarnings ul").replaceChildren(...data.setupWarnings.map(text => element("li", text)));
    $("#setupWarnings").hidden = false;
  }
  for (const name of Object.keys(pages)) $("#" + name + "Tab").onclick = () => {
    if ($("#" + name + "Tab").hidden) return;
    if (name !== "chat" && state.primaryChat === false) {
      previousChat = state.chatId;
      return changeChat(primaryChat(), name);
    }
    if (name === "chat" && $("#layout").hidden && isOpen(previousChat)) return changeChat(previousChat);
    showPage(name, state);
  };
  showPage(data.active ? jobPage(data.active) : sessionStorage.getItem("page"), data);
  setupSessions(data, action, changeChat);
  document.querySelectorAll(".suggestions button").forEach((button, i) => {
    button.onclick = () => offerDraft(suggestions[i]);
  });
}

// A read-only chat can still walk through the bug and its test.
function demoSuggestions({tools, demoGit}) {
  const cards = [
    ["read_file", "Trace a stock issue", "#map", "Why does an order for the last five units fail?"],
    ["edit_file", "Fix the comparison", "#pencil", "Fix the comparison in stock.py so an exact match succeeds."],
    ["write_file", "Create a file", "#file", "Create inventory.md with a short note about the stock check."],
    ["read_file", "Explain the test", "#code", "What does the test cover?"],
    ["list_directory", "List files", "#file", "List the files in this project."]
  ].filter(([name]) => tools.includes(name));
  const intro = tools.includes("edit_file") || tools.includes("write_file") ?
    "Review real edits in a disposable inventory project." : "Explore a sample inventory project.";
  $("#intro").textContent = intro + " Replies are scripted." + (demoGit === false ? " Install Git to try commit review." : "");
  document.querySelectorAll(".suggestions button").forEach((button, i) => {
    button.hidden = !cards[i];
    if (button.hidden) return;
    const [, label, icon, question] = cards[i];
    button.querySelector("span").textContent = label;
    button.querySelector("use").setAttribute("href", icon);
    suggestions[i] = question;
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
  if (state) {
    for (const button of document.querySelectorAll("#switch button")) button.disabled = submitting;
    backgroundJob(state);
    const busy = locked || Boolean(state.pendingInput?.held);
    if (state.withPort) portControls(state, busy);
    if (state.withMerge) mergeControls(state, busy);
    if (state.withReview) reviewControls(state, busy);
    updateTools(state, busy, action, submit);
    inputControls(state, locked, submit, notice);
    updateOutput(state, online);
  }
  prompt.disabled = !state || ["new", "load"].includes(active?.action);
  sessionControls(locked || Boolean(active));
  if (state) liveControls(state, locked, changeChat, primary =>
    closeChat(primary, hasDraft(currentDraft()) || retry || recovered.length, () => changeChat(primaryChat(), "chat", true)));
  stop.hidden = !active?.cancellable || jobPage(active) !== "chat";
  stop.disabled = locked || Boolean(active?.stopping);
  stop.title = active?.queued ? "Cancel queued job" : active?.action === "chat" ? "Stop response" : "Stop operation";
  stop.setAttribute("aria-label", stop.title);
  if (active) guardStop(stop, active.id);
  composerControls();
}

function composerControls() {
  const active = state?.active;
  recoveryControls();
  imageControls(prompt.disabled || submitting);
  const {reason, hint} = agentControls(state, recipients, prompt.disabled || submitting, !online);
  $("#agentRetry").hidden = !retry;
  if (retry) {
    const changed = state.agents?.generation !== retry.generation;
    const summary = retry.names + " did not finish. " +
      (changed ? "Settings changed. Select and review recipients before retrying." : "Select again and enter a new brief to retry.");
    if ($("#agentRetry span").textContent !== summary) $("#agentRetry span").textContent = summary;
  }
  $("#selectFailed").textContent = online ? "Select failed recipients" : "View failed recipients";
  $("#selectFailed").disabled = submitting || Boolean(online && (active || hasDraft(currentDraft()) || state?.pendingInput));
  const running = active?.action === "chat";
  const valid = running ? prompt.value.trim() && !images().length && active.cancellable && !active.stopping :
    !active && (prompt.value.trim() || images().length) && readyToSend();
  send.disabled = !online || submitting || Boolean(state?.pendingInput || reason) || !valid;
  send.title = reason || (recipients ? "Send to " + recipients.targets.map(t => t.name).join(", ") :
    active?.direct ? "Queue for the lead" : running ? "Choose Queue next or Steer" : "Send message");
  send.setAttribute("aria-label", send.title);
  send.setAttribute("aria-haspopup", running ? "dialog" : "false");
  if (state) composerHint(state, images().length, hint);
}

// Let the message box shrink first, then measure the height its text needs. Typing only
// updates the composer so the rest of the page stays in place.
function fitPrompt() {
  if (!prompt.clientWidth) return; // A hidden conversation has no measurable text height.
  prompt.style.height = "auto";
  prompt.style.height = prompt.scrollHeight + "px";
}

// Sidebar and window changes can rewrap a draft. Ignore height changes from fitting it.
let formWidth;
new ResizeObserver(([entry]) => {
  const width = entry.contentRect.width;
  if (width && width !== formWidth) fitPrompt();
  formWidth = width;
}).observe(prompt.form);

function resize() {
  fitPrompt();
  $("#draftScope").hidden = !hasDraft(currentDraft());
  composerControls();
}
prompt.oninput = resize;
// Keep Shift+Enter for a newline and let an input method finish composing characters.
// Ordinary Enter takes the same form submission path as clicking Send.
prompt.onkeydown = e => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    if (!send.disabled && !e.repeat) $("form").requestSubmit();
  }
};

// Older sessions can lack message times. Never substitute the time the chat was opened.
function timestamp(node, label, millis) {
  if (!Number.isSafeInteger(millis)) return;
  const date = new Date(millis);
  if (Number.isNaN(date.valueOf())) return;
  node.title = label + " " + date.toLocaleString();
  node.setAttribute("aria-description", node.title);
}

// Build one article in memory. conversation.js inserts completed turns in the transcript.
// update() also uses this function for the temporary progress row.
function renderTurn(turn, active, index) {
  const article = element("article");
  if (turn.retained?.length) {
    article.append(element("div", "Retained instructions", "summary"));
    turn.retained.forEach((request, i) => {
      const retained = element("div", request, "question");
      timestamp(retained, "Sent", turn.retainedAt?.[i]);
      article.append(retained);
    });
  }
  if (turn.question !== null) {
    const question = element("div", turn.originalQuestion ?? turn.question, "question");
    timestamp(question, "Sent", turn.sentAt);
    for (const {text, sentAt} of turn.directions || []) {
      const direction = element("div", undefined, "direction");
      direction.append(element("strong", "Added direction"), text);
      timestamp(direction, "Sent", sentAt);
      question.append(direction);
    }
    article.append(question);
  } else article.append(element("div", "Saved summary", "summary"));
  const byline = element("div", undefined, "byline");
  const logo = element("img");
  logo.src = "/mark.svg";
  logo.alt = "";
  byline.append(logo, turn.direct ? "Agent reports" : "Mundane");
  if (turn.model && !turn.direct && !turn.error && turn.question !== null) {
    byline.append(element("span", turn.model, "replyModel"));
  }
  const answer = element("div", undefined, "answer");
  if (!active && !turn.error) {
    timestamp(byline, "Received", turn.receivedAt);
    timestamp(answer, "Received", turn.receivedAt);
  }
  article.append(byline, answer);
  if (active || turn.error) writeReceipts(answer, turn.writes);
  if (active) {
    article.id = "pending";
    setupOutput(answer);
  } else if (turn.error) {
    answer.append(element("div", turn.error, "error"));
    if (!turn.direct) renderReports(answer, turn);
    // Saved text can include a prior assignment, but cannot safely identify
    // its recipients. Never turn it into a one-click retry for the lead.
    if (turn.direct || turn.question?.startsWith("[Agents ")) {
      answer.append(element("p", "Check the recipients in Agents before sending again."));
      return article;
    }
    const retry = element("button", "Edit and retry", "retry");
    retry.onclick = () => {
      if (!turn.imageCount) return offerDraft(turn.question);
      const original = turn.question.replace(/\n\n\[\d+ images? attached, omitted from saved chat\]$/, "");
      if (lastUpload?.index === index && lastUpload.recipient === destination(state)) {
        return offerDraft(original, "Images restored for review. Check for file changes before sending again.", lastUpload);
      }
      offerDraft(original, "Attach the images again before retrying. Only the question was kept.");
    };
    answer.append(retry);
  } else {
    if (!turn.direct || !turn.agentReports?.length) format(answer, turn.answer);
    renderReports(answer, turn);
    writeReceipts(answer, turn.writes, true);
    answer.append(copyButton("Copy response", turn.answer, 2000, "copy"));
  }
  return article;
}

// The revision tells Python which version of the workspace the user was looking at. A
// change from another tab can make this action stale.
function action(action, options) {
  return submit("action", {action, ...options, revision: state.revision});
}

const welcomeScene = sceneRotation($("#welcomeScene"));

// Apply one snapshot from Python. Measure the distance from the bottom before changing the
// page so new activity can follow the conversation without moving someone reading older
// replies.
function update(data) {
  const pinned = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 80;
  const chat = data.active?.action === "chat" ? data.active : null;
  const starting = chat && chat.id !== state?.active?.id;
  if (!state) configure(data);
  const owner = jobPage(data.active);
  const migrating = owner === "port";
  const merging = owner === "merge";
  connection(data);
  writeWarning(data);
  $("#stopEdit").textContent = migrating ? "Pause migration" : merging ? "Stop merge task" : "Stop turn";
  const closingPreview = $("#approval").open && !data.approval;
  const preview = data.approval?.path || data.approval?.command ? data.approval : null;
  showProposal(preview && merging ? mergeApproval(data) : preview, submit, !$(pages[owner]).hidden);
  $("#reviewEdit").hidden = migrating || merging || !preview;
  // Closing the preview can restore focus to a button that is about to disappear.
  if (closingPreview && [document.body, $("#reviewEdit"), $("#pendingPort")].includes(document.activeElement)) {
    if (!$("#merge").hidden) $("#mergeTitle").focus();
    else if (!$("#port").hidden) $("#portTitle").focus();
    else if (!$("#layout").hidden) prompt.focus();
  }
  // Retain at most one failed upload, only in the submitting tab and only
  // while that turn is the last one in this conversation with this model.
  if (lastUpload) {
    const {conversation, index, recipient} = lastUpload;
    const completed = data.turns[index - data.start];
    if (data.conversation !== conversation || destination(data) !== recipient || data.count > index + 1 ||
        (completed && !completed.imageCount)) lastUpload = undefined;
  }
  if (data.withPort) {
    portPage({...data, active: migrating ? data.active : null, approval: migrating ? data.approval : null,
      result: data.portResult}, action, submit);
  }
  const toolsChanged = !state || JSON.stringify(state.tools) !== JSON.stringify(data.tools);
  if (toolsChanged || state.chatId !== data.chatId || state.policy !== data.policy ||
      state.active?.action !== data.active?.action) permissions(data);
  if (toolsChanged) {
    if (data.demo) demoSuggestions(data);
    $("#toolCount").textContent = data.tools.length;
    $("#toolsList").replaceChildren();
    for (const name of data.tools) {
      $("#toolsList").append(element("code", name), data.descriptions[name]);
    }
    if (!data.tools.length) $("#toolsList").textContent = "All chat tools are off.";
  }
  if (data.withReview) reviewPage(data, action, submit, request);
  if (data.withMerge) mergePage(data, submit);
  if (data.reset) {
    closeFloatingPanels();
    if (prompt.value !== discardOnSwitch?.text || images() !== discardOnSwitch?.files ||
        recipients !== discardOnSwitch?.recipients) setAside({...currentDraft(), assignment, retry, picker: pickerDraft()});
    recipients = assignment = retry = undefined;
    prompt.value = "";
    setImages([]);
  }
  if (data.reset || !data.active) discardOnSwitch = undefined;
  reconcileAssignment(data);
  $("#agentCleanup").hidden = !data.agents?.cleanupPending;
  if (!state || data.reset || state.chatId !== data.chatId || !data.active) recentWork(data.recentWork);
  $("#historyWarning").hidden = !(data.completed && data.used > data.historyBudget);
  updateSessions(data);
  // Reuse the live row across preview updates to preserve scroll and focus.
  if (!chat || starting || data.reset || data.chatId !== state?.chatId ||
      chat.question !== state.active.question || chat.writes.length !== state.active.writes.length) {
    $("#pending")?.remove();
  }
  const welcome = !data.count && !chat;
  $("#welcome").hidden = !welcome;
  if (welcome && (!state || data.reset || state.chatId !== data.chatId)) welcomeScene();
  updateConversation(data, request, renderTurn, notice);
  if (chat && !$("#pending")) transcript.append(renderTurn({...chat, model: data.model}, true));
  updateOutput(data, true);
  if (owner === "chat") {
    const result = jobPage(data.result) === "chat" ? data.result : null;
    updateActivity({...data, result});
  }
  const percent = Math.round(100 * data.used / data.window);
  $("progress").value = percent;
  $("#percent").textContent = percent + "%";
  if ($("#layout").hidden) {
    if (data.reset || starting) followChat = true;
  } else if (welcome) {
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
function request(path, body, id = state?.chatId) {
  const headers = { Authorization: "Bearer " + token, "Content-Type": "application/json" };
  if (id) headers["X-Mundane-Chat"] = id;
  return fetch("/api/" + path, {
    method: body ? "POST" : "GET",
    headers,
    body: body ? JSON.stringify(body) : undefined,
    signal: AbortSignal.timeout(path === "evidence" || path.startsWith("transcript?") ? 60000 : 10000)
  });
}

// A draft (including local File objects) belongs to one live chat in this
// tab. A load or clear in another tab must not redirect it to a new session.
function selectChat(data, page, closing) {
  const old = state.chatId;
  const picker = pickerDraft();
  // Another tab can close this chat while a model picker or confirmation is
  // open. No control in that dialog should target the replacement chat.
  for (const dialog of document.querySelectorAll("dialog[open]")) dialog.close();
  if (!closing) parked.set(old, {...currentDraft(), assignment, retry, picker, conversation: state.conversation,
    recovered, top: scroll.scrollTop, start: currentPage(), count: state.count});
  const saved = parked.get(data.chatId);
  parked.delete(data.chatId);
  recovered = saved?.recovered || [];
  const same = saved && saved.conversation === data.conversation;
  if (saved && !same) setAside(saved);
  lastUpload = discardOnSwitch = background = undefined;
  clearReviewRequest();
  closeFloatingPanels();
  sessionStorage.setItem("chat", data.chatId);
  showPage(page, data);
  recipients = same ? saved.recipients : undefined;
  assignment = same ? saved.assignment : undefined;
  retry = same ? saved.retry : undefined;
  prompt.value = same ? saved.text : "";
  setImages(same ? saved.files : [], same ? saved.recipient : undefined);
  update({...data, reset: false});
  if (same && saved.count === data.count) restorePage(saved.start, saved.top);
  else scroll.scrollTop = scroll.scrollHeight;
}

async function changeChat(id, page = "chat", closing = false) {
  if (submitting || !online) return;
  clearTimeout(timer);
  generation++;
  submitting = true;
  controls();
  // A confirmed close discards the outgoing draft instead of parking it.
  // Do not accept more typing until we know whether the close succeeded.
  if (closing) prompt.disabled = true;
  notice();
  try {
    if (!id || closing) {
      const response = await request("chats", closing ?
        {action: "close", revision: state.revision, discard: state.dirty} : {action: "open"});
      if (!response.ok) throw Error();
      if (!closing) id = (await response.json()).id;
    }
    const result = await request("state", undefined, id);
    if (!result.ok) throw Error();
    selectChat(await result.json(), page, closing);
  } catch {
    notice("Could not switch chats. Check the open chats and try again.");
  }
  await poll();
  submitting = false;
  controls();
  if (!document.querySelector("dialog[open]")) focusPage();
}

async function directory() {
  const result = await request("chats", undefined, null);
  if (!result.ok) throw Error();
  return result.json();
}

// Polling means asking for changes repeatedly. await pauses this function while the browser
// stays free to draw the page and handle clicks. Ignore replies from superseded polls.
async function poll() {
  clearTimeout(timer);
  // A submission may start a fresh poll while an older request is in flight.
  const current = ++generation;
  try {
    const query = state ? "?after=" + state.revision + "&seen=" + (state.count ?? 0) : "";
    const id = state ? state.chatId : sessionStorage.getItem("chat");
    let result = await request("state" + query, undefined, id);
    if (current !== generation) return;
    const closed = id && result.status === 404;
    if (closed) {
      result = await request("state", undefined, null);
      if (current !== generation) return;
    }
    if (result.status === 403) {
      online = false;
      notice("Access expired. Open the full link printed by Mundane.");
      controls();
      return;
    }
    if (!result.ok) throw Error();
    // A 204 reply has no body. Otherwise decode the JSON into a JavaScript object and apply
    // it only if it advances our view of the server.
    const data = result.status !== 204 ? await result.json() : null;
    const owner = data || state;
    const list = owner?.chatId ? await directory() : null;
    if (current !== generation) return;
    navigation(list || owner);
    if (list) {
      openChats(list);
      if (!state) sessionStorage.setItem("chat", data.chatId);
    }
    if (closed && state) {
      selectChat(data, "chat", false);
      notice("This chat closed in another tab. Returned to the primary chat.");
    } else if (data && (!state || data.revision > state.revision)) {
      update(data);
    }
    if (list) {
      for (const [key, saved] of parked) {
        if (list.chats.some(row => row.id === key)) continue;
        // A peer closed the owner. Require explicit recovery and reconfirm
        // image recipients before those files can be sent to a different chat.
        parked.delete(key);
        recovered.push(...saved.recovered);
        setAside(saved);
      }
    }
    if (!online) notice();
    online = true;
    if (unconfirmedInput) {
      // A turn can finish and its successor start before the first poll.
      // A matching receipt proves acceptance even if no preview was seen.
      const {body, chatId} = unconfirmedInput;
      unconfirmedInput = undefined;
      const receipt = state.inputReceipts?.find(entry => entry.id === body.id);
      const confirmed = body.action === "send" ? receipt?.status === "sent" :
        body.action === "remove" ? receipt?.status === "removed" : Boolean(receipt);
      if (confirmed && chatId === state.chatId && body.conversation === state.conversation) {
        clearInputDraft(body);
        notice();
      } else notice("Request unconfirmed. Check the chat before trying again.");
    }
  } catch {
    if (current !== generation) return;
    online = false;
    notice("Connection lost. Retrying… If you restarted Mundane, copy your draft and open the new link.");
  }
  controls();
  timer = setTimeout(poll, !online ? 2200 : state.active ? 300 : 1400);
}

function clearInputDraft(body) {
  if (body.text === prompt.value && !images().length && !recipients) draft("");
}

// Wait for acknowledgement, then read the latest state. If contact is lost, Python may
// still have accepted the command, so retry only the read.
async function submit(path, body, accepted) {
  if (submitting || !online) return;
  const leaving = path === "action" && ["new", "load"].includes(body.action);
  const originalDraft = currentDraft();
  // The POST must resolve before a poll can process its conversation switch.
  clearTimeout(timer);
  generation++;
  submitting = true;
  controls();
  notice();
  try {
    if (path === "chat" && originalDraft.files.length) {
      body.images = await encodeImages(originalDraft.files);
      if (!body.question.trim()) body.question = "Describe the attached " + (body.images.length === 1 ? "image." : "images.");
    }
    const response = await request(path, body);
    if (response.ok) {
      accepted?.(path === "action" ? (await response.json()).id : undefined);
      if (path === "input") clearInputDraft(body);
      if (leaving) discardOnSwitch = originalDraft;
      if (path === "chat") {
        if (body.targets) assignment = {...originalDraft, requestId: body.requestId};
        lastUpload = originalDraft.files.length ? {files: originalDraft.files, recipient: originalDraft.recipient,
          index: state.count, conversation: state.conversation} : undefined;
        draft(prompt.value === originalDraft.text ? "" : prompt.value);
      }
    } else {
      clearReviewRequest();
      notice(path === "input" && response.status === 409 ? "The turn or pending message changed. Check the latest chat before trying again." :
        response.status === 409 ? "The workspace changed. Check the latest state." :
        response.status === 413 ? "Message too large. Reduce the text or image size." :
        response.status === 400 && body.images ? "Check your images. Choose valid PNG, JPEG or WebP files." :
        "Request rejected. Check your message and try again.");
    }
  } catch {
    if (path === "input") unconfirmedInput = {body, chatId: state.chatId};
    if (body.targets) assignment = {...originalDraft, requestId: body.requestId, uncertain: true};
    notice(path === "chat" && originalDraft.files.length && !body.images ?
      "Cannot read an attachment. Remove it and choose the file again." :
      "Request unconfirmed. Check the current state before resending.");
  }
  await poll();
  submitting = false;
  controls();
}

// Submitting while a chat is running opens a choice. Only Stop cancels a turn.
$("form").onsubmit = e => {
  e.preventDefault();
  if (send.disabled) return;
  if (state.active) chooseInput(state, prompt.value, submit);
  else if (recipients) submit("chat", {question: prompt.value, revision: state.revision, conversation: state.conversation,
    targets: targetsForSend(recipients), requestId: crypto.randomUUID()});
  else submit("chat", { question: prompt.value, revision: state.revision });
};
// Start the first read now that the page handlers are in place. Each poll schedules the
// next one, more frequently while work is active.
poll();
