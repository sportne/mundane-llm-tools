// Run the production modules and markup in a real browser without a model or workspace.
import { serialize } from "/conversation.js";
import { portControls, portPage } from "/port.js";
import { mergeApproval, mergeControls, mergePage } from "/merge.js";
import { format } from "/format.js";
import { clearReviewRequest, reviewPage, reviewControls, reviewText } from "/review.js";
import { approvalControls, permissions, showProposal } from "/approval.js";

const $ = selector => document.querySelector(selector);
const results = [];
let finished = false;
function check(value, label) {
  if (!value) throw Error(label);
  results.push("PASS  " + label);
}

function checkNotice(panel, tab) {
  const notice = $("#aiNotice");
  check(document.querySelectorAll("#aiNotice").length === 1 &&
    notice.innerText.trim() === "AI can make mistakes. Review its work.", tab + " shows one AI notice");
  const box = notice.getBoundingClientRect();
  check(parseFloat(getComputedStyle(notice).fontSize) >= 12 && notice.scrollHeight <= notice.clientHeight &&
    box.top >= $(panel).getBoundingClientRect().bottom - 1 && box.bottom <= innerHeight + 1 &&
    document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2) === notice,
    tab + " keeps the notice readable below its controls");
}

// Some buttons start work that finishes on a later poll. Yield to the browser between
// checks so it can handle queued events and update the page.
async function until(predicate) {
  const end = performance.now() + 5000;
  while (!predicate()) {
    if (performance.now() > end) throw Error("Timed out waiting for " + predicate);
    await new Promise(resolve => setTimeout(resolve, 20));
  }
}

// Exercise the real buttons without touching the user's clipboard.
async function checkCopy(button, expected) {
  const label = button.textContent;
  let written;
  const clipboard = {async writeText(text) { written = text; }};
  Object.defineProperty(navigator, "clipboard", {configurable: true, value: clipboard});
  try {
    button.click();
    await until(() => button.textContent === "Copied");
    check(written === expected, label + " copies the original text");
    let finish;
    clipboard.writeText = () => new Promise(resolve => { finish = resolve; });
    const earlier = button.onclick();
    clipboard.writeText = async () => { throw new DOMException("Blocked", "NotAllowedError"); };
    await button.onclick();
    check(button.textContent === "Copy unavailable", label + " reports denied clipboard access");
    finish();
    await earlier;
    check(button.textContent === "Copy unavailable", label + " ignores a late result from an earlier click");
  } finally {
    delete navigator.clipboard;
  }
}

async function copyFolder(expected, denied = false) {
  const button = $("#copyFolder");
  const prompt = window.prompt;
  let written, manual;
  Object.defineProperty(navigator, "clipboard", {configurable: true, value: {
    async writeText(text) {
      if (denied) throw new DOMException("Blocked", "NotAllowedError");
      written = text;
    }
  }});
  window.prompt = (_, path) => { manual = path; };
  try {
    button.click();
    await until(() => manual || written);
    if (denied) {
      check(manual === expected && button.querySelector("use").getAttribute("href") === "#copy",
        "Denied clipboard access offers the exact folder path for manual copying");
    } else {
      check(!button.hidden && written === expected && button.title === "Folder path copied",
        "Copy the folder path without the tooltip label and confirm success");
    }
  } finally {
    delete navigator.clipboard;
    window.prompt = prompt;
  }
}

async function sessions() {
  const state = {
    name: "Fixture", workspace: ".", roots: ["."], writable: [], policy: "disabled",
    setupWarnings: ["Using the local workspace. Pass --ssh for the remote workspace.", "Check <test>."],
    sessionRoot: "C:\\Chat data\\sessions\\",
    tools: ["read_file", "edit_file"], availableTools: ["read_file", "edit_file"], writeTools: ["edit_file"],
    descriptions: {read_file: "Read a file", edit_file: "Edit a file"}, configuredPolicy: "never",
    services: {jira: {tools: [], status: "unchecked"}, gitlab: {tools: [], status: "missing"}},
    sessions: [], model: "Offline", defaultModel: "Offline", primaryRevision: 0,
    withPort: true, withMerge: true, commands: ["build"], migrations: [], execution: "always",
    translator: "Helper", defaultTranslator: "Helper", delegated: true, canDelegate: true, window: 1000, used: 0,
    revision: 0, conversation: 0, turns: [], pageSize: 24, activity: null
  };
  function switchChat() {
    state.conversation = ++state.revision;
    state.turns = [];
    state.activity = null;
  }
  let decision, sent, cancelled, rejectImage = true;
  // Intercept the same requests app.js sends to Python. Update this in-memory workspace and
  // return browser Response objects, including deliberate delays and conflicts.
  window.fetch = async (url, options) => {
    if (finished) return new Promise(() => {}); // Leave the last scheduled poll idle.
    if (url === "/api/cancel") {
      const request = JSON.parse(options.body);
      if (request.id !== state.active?.id) return new Response(null, {status: 409});
      if (state.active.action === "check") {
        state.active.stopping = true;
        state.revision++;
        return new Response(null, {status: 202});
      }
      cancelled = request;
      state.result = state.portResult = {id: cancelled.id, action: "port", message: "Migrations paused."};
      state.active = null;
      state.revision++;
      return new Response(null, {status: 202});
    }
    if (url === "/api/chat") {
      sent = JSON.parse(options.body);
      if (rejectImage) return new Response(null, {status: 409});
      state.turns.push({question: sent.question + "\n\n[1 image attached, omitted from saved chat]",
        imageCount: 1, writes: [], answer: null, error: "Unsupported image"});
      state.revision++;
      return new Response(null, {status: 202});
    }
    if (url === "/api/action") {
      const {action, name, names, revision, role, enabled, service} = JSON.parse(options.body);
      if (action === "port") {
        const id = ++state.revision;
        state.active = {id, action, events: [{text: "Loading migrations"}], cancellable: true};
      } else if (action === "check") {
        state.active = {id: ++state.revision, action, service, events: [], cancellable: true};
        state.result = null;
      } else if (action === "tool") {
        state.tools = state.availableTools.filter(id => (names || [name]).includes(id) ? enabled : state.tools.includes(id));
        state.policy = state.tools.includes("edit_file") ? "never" : "disabled";
        state.writable = state.policy === "never" ? ["."] : [];
        state.result = {id: ++state.revision, action};
      } else if (action === "delegation") {
        state.delegated = enabled;
        state.result = {id: ++state.revision, action};
      } else if (action === "models") {
        state.result = {id: ++state.revision, action, role, models: [[role + "-choice", 2048, "Yes", "No", "No"]]};
      } else if (action === "model") {
        if (role === "primary") {
          state.model = name ?? state.defaultModel;
          state.primaryContext = name ? 2048 : null;
        }
        else state.translator = name ?? state.defaultTranslator;
        state.result = {id: ++state.revision, action, role};
      } else if (action === "new") {
        switchChat();
        // Simulate a response arriving after the next scheduled poll.
        if (state.conversation === 2) await new Promise(resolve => setTimeout(resolve, 1600));
      } else if (action === "save") {
        if (revision !== state.revision) return new Response(null, {status: 409});
        const id = ++state.revision;
        if (name === "stock-boundary") {
          state.active = {id, action, events: []};
          setTimeout(() => {
            state.revision++;
            state.active = null;
            state.result = {id, action, error: "Session name already in use."};
          }, 50);
        } else {
          state.selected = "new";
          state.dirty = false;
          state.sessions.push({name, id: state.selected, turns: 24, kept: true, updated: Date.now()});
          state.result = {id, action, message: "Session saved."};
        }
      }
      return new Response(null, {status: 202});
    }
    if (url === "/api/approval") {
      decision = JSON.parse(options.body);
      const {question, writes, events} = state.active;
      writes.push({write: "rejected", change: {path: state.approval.path}, text: "User declined."});
      const error = "Model request failed";
      state.turns.push({question, writes, error, answer: null});
      state.activity = {events, error, startedAt: state.active.startedAt, finishedAt: receivedAt};
      state.active = state.approval = null;
      state.revision++;
      return new Response(null, {status: 202});
    }
    const {pathname, searchParams} = new URL(url, location.href);
    if (pathname === "/api/transcript") {
      const start = Number(searchParams.get("start"));
      return Response.json(state.turns.slice(start, start + state.pageSize));
    }
    const after = Number(searchParams.get("after") ?? -1);
    if (after === state.revision) return new Response(null, {status: 204});
    const reset = after < state.conversation && state.conversation > 0;
    const count = state.turns.length;
    const start = Math.max(count - state.pageSize, reset ? 0 : Number(searchParams.get("seen")));
    return Response.json({...state, reset, count, start, turns: state.turns.slice(start)});
  };
  // Importing app.js runs its startup code immediately, so the replacement for fetch must
  // already be ready for the first poll.
  await import("/app.js");
  const input = $("form textarea");
  await until(() => !input.disabled);
  const warnings = $("#setupWarnings");
  check(warnings.open && !warnings.hidden && warnings.textContent.includes("--ssh") &&
    warnings.textContent.includes("<test>") && !warnings.querySelector("test"),
    "Startup warnings are visible as plain text without blocking chat");
  warnings.querySelector("summary").click();
  check(!warnings.open && $("#notice").hidden, "Collapse startup warnings independently of live notices");
  const warnsBeforeLeaving = () => !window.dispatchEvent(new Event("beforeunload", {cancelable: true}));
  check(!warnsBeforeLeaving(), "An empty composer needs no unload warning");
  permissions({...state, writable: ["."], policy: "never"});
  check($("#draftScope") && $("#composerHint").textContent.includes("Automatic writes"),
    "Automatic write warnings preserve the unsent draft indicator");
  const scene = () => $("#welcome img").src;
  const scenes = new Set([scene()]);
  input.value = "private draft";
  input.dispatchEvent(new Event("input"));
  check(warnsBeforeLeaving(), "Leaving a tab with a draft requests a browser warning");
  $(".suggestions button").click();
  check($("#dialog").open && input.value === "private draft", "A starter asks before replacing a draft");
  $("#dismiss").click();
  check(!$("#draftScope").hidden && input.value === "private draft", "Cancel keeps the draft and its scope visible");
  switchChat(); // Another tab switched the shared conversation.
  await until(() => !$("#draftRecovery").hidden);
  check(warnsBeforeLeaving(), "A set-aside draft still needs a warning");
  check(!input.value && $("#send").disabled, "A remote switch cannot send the old draft in the new chat");
  scenes.add(scene());
  input.value = "new text";
  input.dispatchEvent(new Event("input"));
  check($("#restoreDraft").disabled, "Restoring cannot overwrite newer text");
  input.value = "";
  input.dispatchEvent(new Event("input"));
  $("#restoreDraft").click();
  check(input.value === "private draft" && $("#draftRecovery").hidden, "Recover a draft from another conversation");
  $(".suggestions button").click();
  $("#confirm").click();
  check(input.value.startsWith("Give me a tour") && document.activeElement === input, "Confirm replaces the draft without sending");
  for (let i = 0; i < 2; i++) {
    const before = scene();
    $("#newChat").click();
    if (i === 0) {
      check($("#description").textContent.includes("draft") && !$("#description").textContent.includes("messages"),
        "A draft alone does not warn about losing sent messages");
      $("#confirm").click();
    }
    await until(() => scene() !== before && !$("#newChat").disabled);
    scenes.add(scene());
  }
  check(!input.value && $("#draftRecovery").hidden, "An explicit local discard clears the draft");
  check(scenes.size === 4, "Each welcome illustration appears once per cycle");
  switchChat();
  state.turns.push({retained: ["First", "Second"], question: null, answer: "Recap\n".repeat(150), writes: []});
  for (let i = 1; i <= 24; i++) state.turns.push({question: String(i), answer: "Done", writes: []});
  const sentAt = Date.UTC(2026, 1, 8, 18, 12), receivedAt = sentAt + 45000;
  Object.assign(state.turns[1], {sentAt, receivedAt});
  $("#refreshList").click();
  await until(() => $("#range").textContent === "2–25 of 25");
  check($("#events").textContent === "Session loaded", "Loaded sessions have no live activity");
  check($("#transcript .question").title === "Sent " + new Date(sentAt).toLocaleString() &&
    $("#transcript .answer").title === "Received " + new Date(receivedAt).toLocaleString() &&
    !$("#transcript article:last-child .answer").title, "Use each message's local hover time when known");
  $("#older").click();
  await until(() => $("#transcript .summary"));
  check($("#range").textContent === "1–1 of 25" && $("#transcript").textContent.includes("Saved summary") &&
    [...document.querySelectorAll("#transcript .question")].map(n => n.textContent).join() === "First,Second",
    "The short oldest page labels retained instructions separately from the summary");
  const scroll = $("#scroll");
  const atEnd = () => scroll.scrollTop > 0 && scroll.scrollHeight - scroll.clientHeight - scroll.scrollTop <= 2;
  check(atEnd(), "Older lands at the end of the preceding page");
  $("#newer").click();
  await until(() => $("#range").textContent === "2–25 of 25");
  check(scroll.scrollTop === 0 && !$("#latest").hidden, "Newer lands at the start and offers Latest on the newest page");
  const first = $("#transcript article");
  $("#latest").click();
  await until(() => $("#latest").hidden && atEnd());
  check(first === $("#transcript article"), "Latest on the current page scrolls without replacing entries");
  scroll.scrollTop = 0;
  await until(() => !$("#latest").hidden);
  state.active = {action: "chat", id: 7, question: "Edit", sentAt, startedAt: sentAt, cancellable: true,
    events: [{text: "Checking file", at: sentAt + 1000}],
    writes: [{write: "saved", change: {path: "first.py", added: 1, removed: 0}}]};
  state.approval = {turn: 7, id: "second", path: "second.py", added: 1, removed: 1, diff: "@@ -1 +1 @@\n-old\n+new"};
  state.approval.waitingAt = sentAt + 2000;
  state.revision++;
  $("#refreshList").click();
  await until(() => $("#approval").open);
  check([...document.querySelectorAll("#events time")].map(el => Date.parse(el.dateTime)).join() ===
    [sentAt + 2000, sentAt + 1000, sentAt].join(), "Approval, tool and question use original activity times");
  check($("#pending .question").title && !$("#pending .answer").title, "No received time before a reply");
  check($("#pending .receipt.saved code").textContent === "first.py", "Earlier writes stay visible during approval");
  $("#approval .diffModes button:last-child").click();
  check($("#diff .diffPair .minus") && $("#diff .diffPair .plus"), "Side-by-side preview shows both revisions");
  $("#hideEdit").click();
  $("#reviewTab").click();
  check(!$("#review").hidden && !$("#backgroundJob").hidden && $("#jobStatus").textContent.includes("Chat") &&
    $("#stopJob").textContent.includes("Stop"), "A pending chat edit keeps its owner and Stop action in Review");
  $("#returnJob").click();
  check(!$("#layout").hidden && $("#backgroundJob").hidden && !$("#reviewEdit").hidden && !decision,
    "Returning to Chat keeps the same edit pending without approving it");
  if ($("#approval").open) $("#hideEdit").click();
  input.value = "Review this later";
  input.dispatchEvent(new Event("input"));
  $("#send").click();
  check($("#inputChoice").open && $("#steerInput").disabled && !$("#queueInput").disabled && !decision,
    "A minimized approval allows queueing without releasing the pending edit");
  $("#cancelInput").click();
  input.value = "";
  input.dispatchEvent(new Event("input"));
  $("#tools").click();
  state.active.events.push({text: "Waiting"});
  state.revision++;
  await until(() => $("#events").textContent.includes("Checking file") && $("#events").children.length >= 4);
  check($("#toolMenu").open && $("#enableTools").disabled && $("#disableTools").disabled,
    "Tools stays open for inspection during a pending approval");
  $("#closeTools").click();
  $("#older").click();
  await until(() => $("#range").textContent === "1–1 of 25");
  $("#reviewEdit").click();
  $("#rejectEdit").click();
  await until(() => $("#range").textContent === "3–26 of 26");
  check(decision.turn === 7 && decision.id === "second" && decision.approved === false, "Reject the displayed proposal");
  check($("#events time").textContent === new Date(receivedAt).toTimeString().slice(0, 8), "Local completion time survives a failed turn");
  check($("#activityDetails").open && $("#events .failed") && $("#transcript .receipt.saved") &&
    $("#transcript .receipt.rejected") && $("#transcript .error"),
    "A failed turn retains receipts separately from progress");
  state.revision++;
  state.result = {action: "refresh", message: "Sessions refreshed."};
  $("#refreshList").click();
  await until(() => $("#events").textContent.includes("Sessions refreshed."));
  check($("#events").textContent.includes("Checking file") && $("#transcript").children.length === 24,
    "A poll without new turns retains the last activity and current page");

  state.completed = 24;
  state.dirty = true;
  state.sessions = [{id: "existing", name: "stock-boundary", kept: true, turns: 1, updated: Date.now()}];
  state.revision++;
  $("#refreshList").click();
  await until(() => !$("#save").disabled);
  check($("#chatName").title.includes("Not saved yet") && $("#chatName").title.endsWith(state.sessionRoot),
    "Unsaved chat shows the parent folder");
  check($("#copyFolder").title.includes("parent folder"), "Unsaved chat identifies the parent folder before copying");
  await copyFolder(state.sessionRoot);
  check($("#sessionList .openChat").title.endsWith(state.sessionRoot + "existing"),
    "Saved sidebar entry shows its own folder");
  $("#newChat").click();
  check($("#description").textContent.includes("messages") && !$("#description").textContent.includes("draft"),
    "Unsaved messages alone do not trigger a draft warning");
  $("#dismiss").click();
  input.value = "another draft";
  input.dispatchEvent(new Event("input"));
  $(".retry").click();
  check($("#dialog").open && input.value === "another draft", "Retry protects the unsent draft");
  $("#dismiss").click();
  $("#save").click();
  const name = $("#sessionName");
  name.value = "stock-boundary";
  $("#confirm").click();
  check($("#dialog").open, "Save keeps the name dialog open while the server checks");
  await until(() => !$("#nameError").hidden);
  check($("#dialog").open && document.activeElement === name && name.value === "stock-boundary" &&
    $("#nameError").textContent.includes("already in use"), "Duplicate name feedback stays inline and focuses the attempted name");
  name.value = "other";
  name.dispatchEvent(new Event("input"));
  $("#confirm").click();
  await until(() => !$("#dialog").open && $("#chatName").textContent === "other");
  check($("#chatName").title.endsWith(state.sessionRoot + state.selected) &&
    $("#sessionList .current .openChat").title.endsWith(state.sessionRoot + state.selected),
    "Saving updates the chat title and sidebar with the session folder");
  check($("#copyFolder").getAttribute("aria-label") === "Copy session folder path",
    "Saving changes the copy action to the session folder");
  await copyFolder(state.sessionRoot + state.selected);
  await copyFolder(state.sessionRoot + state.selected, true);
  check($("#savedState").textContent === "Chat saved" && !$("#draftScope").hidden && input.value === "another draft",
    "Saving under a corrected name keeps the draft separate from saved history");
  state.sessions.at(-1).kept = false;
  state.days = 0;
  state.revision++;
  $("#refreshList").click();
  await until(() => $("#savedState").textContent === "Keep to autosave");
  check($("#save span").textContent === "Keep", "An unkept chat with history off does not claim autosaving");
  $("#filter").value = " STOCK   Boundary ";
  $("#filter").dispatchEvent(new Event("input"));
  check(document.querySelectorAll(".openChat").length === 1 && $(".openChat strong").textContent === "stock-boundary",
    "A spaced search matches a hyphenated session name");

  switchChat();
  state.turns = [{question: "Explain", answer: "Long answer\n".repeat(150), writes: []}];
  $("#refreshList").click();
  await until(() => $("#range").textContent === "1–1 of 1");
  scroll.scrollTop = 0;
  await until(() => !$("#latest").hidden);
  check(!$("#paging").hidden, "Latest is available for one long answer without paging");
  $("#latest").click();
  await until(() => $("#paging").hidden && atEnd());

  $("#models").click();
  check($("#translatedMode").checked && !$("#nativeMode").checked && !warnings.open,
    "The selected mode and collapsed setup warnings survive chat updates");
  $("#modelName").value = "manual-id";
  $("#modelName").dispatchEvent(new Event("input"));
  $("#applyModel").click();
  await until(() => $("#model").textContent === "Translated · manual-id + Helper");
  check($("#tokens").textContent.includes("configured") && $("#tokens").textContent.includes("Catalog") &&
    $("#modelContext").textContent.includes((2048).toLocaleString()) && state.window === 1000,
    "A known catalog mismatch is visible without changing configured context");
  $("#resetModel").click();
  await until(() => $("#model").textContent === "Translated · Offline + Helper");
  check($("#modelName").value === "Offline", "Change and reset the primary without model discovery");
  $("#modelRoles [data-role=translator]").click();
  $("#discoverModels").focus();
  $("#discoverModels").click();
  await until(() => $("#modelList td button"));
  check(document.activeElement === $("#discoverModels"), "Model discovery restores keyboard focus");
  $("#modelList td button").click();
  check($("#nativeMode").disabled && $("#translatedMode").disabled && $("#modeInfo").textContent.includes("Use model"),
    "Resolve an unapplied translator ID before switching modes");
  check($("#modelName").value === "translator-choice" && state.translator === "Helper",
    "Catalog selection previews the translator before applying");
  $("#applyModel").focus();
  $("#applyModel").click();
  await until(() => $("#model").textContent === "Translated · Offline + translator-choice");
  check(document.activeElement === $("#modelName"), "Applying a model returns focus to its ID");
  check(state.model === "Offline", "Translator selection leaves the primary unchanged");
  $("#nativeMode").focus();
  $("#nativeMode").click();
  await until(() => $("#model").textContent === "Native · Offline");
  check($("#nativeMode").checked && document.activeElement === $("#nativeMode") && $("#modeInfo").textContent.includes("primary endpoint"),
    "Native mode makes the translator destination clear before enabling it");
  state.canDelegate = false;
  state.revision++;
  await until(() => $("#modelRoles").hidden);
  check($("#nativeMode").checked && $("#translatedMode").disabled && $("#modeInfo").textContent.includes("Responses"),
    "Native-only models explain unavailable translation");
  state.canDelegate = true;
  state.revision++;
  await until(() => !$("#translatedMode").disabled);
  $("#translatedMode").click();
  await until(() => $("#model").textContent === "Translated · Offline + translator-choice");
  check($("#translatedMode").checked, "Re-enabling delegation restores the selected translator");
  // A poll can skip the model action and see only the subsequent mode change.
  state.translator = "changed-in-another-tab";
  state.delegated = false;
  state.result = {id: ++state.revision, action: "delegation"};
  await until(() => $("#nativeMode").checked);
  check($("#modelName").value === state.translator && !$("#translatedMode").disabled && !$("#nativeMode").disabled,
    "A combined translator and mode change refreshes the ID and keeps both modes available");
  $("#nativeMode").focus();
  state.active = {id: ++state.revision, action: "models", events: [], queued: true, position: 2, cancellable: true};
  await until(() => $("#nativeMode").disabled);
  state.result = {id: state.active.id, action: "models", role: "translator", error: "Cancelled before starting."};
  state.active = null;
  state.revision++;
  await until(() => !$("#nativeMode").disabled);
  check(document.activeElement === $("#nativeMode"), "A job from another tab returns focus to the mode control");
  $("#modelName").value = "my-edit";
  $("#modelName").dispatchEvent(new Event("input"));
  state.translator = "translator-choice";
  state.delegated = true;
  state.result = {id: ++state.revision, action: "delegation"};
  await until(() => $("#translatedMode").checked);
  check($("#modelName").value === "my-edit" && $("#nativeMode").disabled &&
    $("#modelStatus").textContent.includes(state.translator), "Another tab's changes preserve an edited translator ID");
  state.active = {id: ++state.revision, action: "model", events: [], queued: true, position: 2, cancellable: true};
  state.result = null;
  await until(() => $("#modelStatus").textContent.includes("position 2"));
  state.result = {id: state.active.id, action: "model", role: "translator", error: "Cancelled before starting."};
  state.active = null;
  state.revision++;
  await until(() => $("#modelStatus").textContent === state.result.error);
  check($("#modelName").value === "my-edit" && !$("#applyModel").disabled,
    "A queued model cancellation is visible in the picker and leaves the edit available to retry");
  $("#dismiss").click();
  $("#tools").click();
  check($("#toolGroups").textContent.includes("services.gitlab.token_env") && !$("[data-check=gitlab]") &&
    $("#toolGroups").textContent.includes("Not checked"), "Missing tokens offer a setup hint without automatic checks");
  const jira = () => $("[data-check=jira]");
  jira().focus();
  jira().click();
  await until(() => jira().textContent === "Stop" && !jira().disabled);
  state.active.queued = true;
  state.active.position = 2;
  state.revision++;
  await until(() => $("#jira-status").textContent.includes("position 2"));
  state.active.queued = false;
  state.revision++;
  await until(() => $("#jira-status").textContent === "Checking…");
  check(document.activeElement === jira(), "A queued service check keeps focus as it starts");
  check(document.activeElement === jira() && jira().getAttribute("aria-label") === "Stop Jira check",
    "Starting a service check keeps keyboard focus on that service's Stop button");
  check(!jira().dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", repeat: true, cancelable: true})),
    "Holding Enter on Check cannot activate Stop when focus returns");
  jira().click();
  await until(() => state.active.stopping && jira().disabled);
  state.result = {id: state.active.id, action: "check", error: "Stopped."};
  state.active = null;
  state.revision++;
  await until(() => jira().textContent === "Check" && !jira().disabled);
  check(document.activeElement === jira() && jira().getAttribute("aria-label") === "Check Jira",
    "Stopping a check returns keyboard focus after the button was disabled");
  jira().click();
  await until(() => jira().textContent === "Stop");
  $("#toolSearch").focus();
  state.services.jira = {tools: [], status: "failed", hint: "Check the <certificate>."};
  state.result = {id: state.active.id, action: "check"};
  state.active = null;
  state.revision++;
  await until(() => $("#toolGroups").textContent.includes("<certificate>"));
  check(!$("#toolGroups certificate") && $("#tools").classList.contains("issue") &&
    jira().getAttribute("aria-describedby").split(" ").includes($(".serviceHint").id) && document.activeElement === $("#toolSearch"),
    "Service failure hints describe the Check button as plain text without stealing focus");
  $("#disableTools").click();
  await until(() => $("#toolBadge").textContent === "0");
  check($("#model").textContent.includes("paused"), "Disabling every chat tool visibly pauses translation");
  check(!$("#toolGroups [data-tool=read_file]").checked && !$("#enableTools").disabled, "Disabled tools remain available to restore");
  const filterTools = value => {
    $("#toolSearch").value = value;
    $("#toolSearch").dispatchEvent(new Event("input"));
  };
  filterTools("read_file");
  check($("#enableTools").textContent === "Enable 1 shown", "Bulk scope identifies the number of matches");
  $("#enableTools").click();
  await until(() => $("#toolBadge").textContent === "1" && !$("#disableTools").disabled);
  check(state.policy === "disabled" && !state.tools.includes("edit_file"), "Hidden writers stay disabled");
  $("#disableTools").click();
  await until(() => $("#toolBadge").textContent === "0" && !$("#enableTools").disabled);
  filterTools("");
  $("#enableTools").click();
  check($("#writerDialog").open && $("#writerInfo").textContent.includes("edit_file"), "Name automatic writers before bulk activation");
  $("#cancelWriters").click();
  check(!state.tools.length, "Cancelling writer activation leaves all tools disabled");
  $("#toolGroups [data-tool=edit_file]").click();
  $("#allowWriters").click();
  await until(() => $(".badge").classList.contains("automatic") && $("#toolBadge").textContent === "1");
  check($("#toolsList").textContent.includes("edit_file") && !$("#toolsList").textContent.includes("read_file"),
    "Enabling a write tool updates the workspace permissions and list");
  const writer = $("#toolGroups [data-tool=edit_file]");
  writer.focus();
  writer.click();
  await until(() => !$(".badge").classList.contains("automatic"));
  check(document.activeElement === writer, "Keyboard focus returns to the updated tool");
  check($("#policy").textContent === "Read only" && !$(".hint").classList.contains("automatic"),
    "Disabling the last write tool restores read-only indicators");
  $("#closeTools").click();
  const canvas = document.createElement("canvas");
  const png = await new Promise(resolve => canvas.toBlob(resolve));
  const photo = new File([png], "private-name.png", {type: "image/png"});
  function clipboard(file, count = 1) {
    const data = new DataTransfer();
    for (let i = 0; i < count; i++) data.items.add(file);
    return data;
  }
  function paste(file, count) {
    input.dispatchEvent(new ClipboardEvent("paste", {clipboardData: clipboard(file, count), cancelable: true}));
  }
  input.value = "";
  const cells = clipboard(photo);
  cells.setData("text/plain", "A1\tB1");
  check(input.dispatchEvent(new ClipboardEvent("paste", {clipboardData: cells, cancelable: true})) &&
    $("#attachments").hidden, "Mixed text and image clipboard leaves native text paste intact");
  paste(photo, 5);
  check($("#imageError").textContent.includes("four") && $("#attachments").hidden, "Too many images are rejected together");
  paste(new File(["bad"], "text.svg", {type: "image/svg+xml"}));
  check($("#imageError").textContent.includes("PNG") && $("#attachments").hidden, "Reject unsupported clipboard formats");
  paste(new File(["bad"], "text.png", {type: "image/png"}));
  await until(() => $("#imageError").textContent.includes("Cannot preview"));
  check($("#send").disabled, "Undecodable previews cannot be sent");
  $("#thumbnails button").click();
  const picker = $("#imageFiles");
  picker.addEventListener("click", event => event.preventDefault(), {once: true});
  $("#attach").click();
  picker.files = clipboard(photo).files;
  picker.dispatchEvent(new Event("change"));
  await until(() => $("#thumbnails img")?.naturalWidth && !$("#send").disabled);
  check($("#thumbnails img").src.startsWith("blob:") && $("#imageHint").textContent.includes(state.model),
    "File selection previews locally and names the receiving model");
  $("#newChat").click();
  check($("#dialog").open && $("#description").textContent.includes("draft"), "Image-only draft needs confirmation");
  $("#dismiss").click();
  switchChat();
  await until(() => !$("#draftRecovery").hidden && $("#attachments").hidden);
  check($("#attachments").hidden && $("#send").disabled, "A remote change sets attached files aside");
  $("#restoreDraft").click();
  await until(() => $("#thumbnails img")?.naturalWidth && !$("#send").disabled);
  state.primaryRevision++;
  state.primaryVision = "No";
  state.model = "Other";
  state.revision++;
  $("#refreshList").click();
  await until(() => !$("#allowImages").hidden && !$("#allowImages").disabled);
  check($("#send").disabled && $("#imageHint").textContent.includes("Other") &&
    $("#imageHint").textContent.includes("no vision"), "Changed recipient and negative vision need a deliberate choice");
  paste(photo);
  check($("#thumbnails").childElementCount === 2, "Paste adds to an existing selection");
  $("#thumbnails button").click();
  check($("#send").disabled && !$("#allowImages").hidden, "Removing a file cannot approve the new recipient");
  $("#allowImages").click();
  await until(() => !$("#send").disabled);
  $("#send").click();
  await until(() => sent && !$("#send").disabled);
  check(!$("#attachments").hidden && sent.images.length === 1 && sent.images[0].startsWith("data:image/png;base64,") &&
    !JSON.stringify(sent).includes(photo.name) && sent.question.trim(), "A rejected upload retains the draft and omits local names");
  rejectImage = false;
  $("#send").click();
  await until(() => $("#attachments").hidden && $("#transcript .retry"));
  check($("#send").disabled && !$("#thumbnails img"), "An accepted image-only turn clears the selection");
  $("#transcript .retry").click();
  check(input.value === sent.question && $("#thumbnails img") && $("#send").disabled,
    "Explicit retry restores the failed upload only to the draft and checks vision again");
  $("#thumbnails button").click();
  $("#transcript .retry").click();
  check(!$("#thumbnails img") && $("#notice").textContent.includes("again"), "A removed retry attachment stays removed");
  input.value = "Chat";
  $("#mergeTab").click();
  check(!$("#merge").hidden && $("#layout").hidden, "Local Merge opens without clearing the chat draft");
  checkNotice("#merge", "Merge");
  $("#portTab").click();
  check(!$("#port").hidden && $("#layout").hidden && $("#review").hidden &&
    $("#portScope").textContent.includes("build"), "Integrated migration shows configured commands");
  checkNotice("#port", "Migration");
  $("#portName").value = "Inventory";
  $("#reloadPorts").click();
  await until(() => $("#portLog").textContent.includes("Loading migrations"));
  const job = state.active.id;
  check(!$("#chatTab").disabled && !$("#reviewTab").disabled && !$("#pausePort").hidden && $("#backgroundJob").hidden,
    "Migration keeps its pause control and allows passive navigation");
  $("#chatTab").click();
  input.value += " draft";
  input.dispatchEvent(new Event("input"));
  state.active.events.push({text: "Reading checkpoints"});
  state.revision++;
  await until(() => $("#portLog").textContent.includes("Reading checkpoints"));
  check(!$("#layout").hidden && !input.disabled && $("#send").disabled && $("#newChat").disabled &&
    !$("#backgroundJob").hidden && $("#jobStatus").textContent.includes("Migration"),
    "A migration poll leaves Chat open for drafting without allowing a second job");
  $("#returnJob").click();
  check(!$("#port").hidden && $("#backgroundJob").hidden, "Return goes to the active migration");
  $("#reviewTab").click();
  check(!$("#review").hidden && $("#compare").disabled && !$("#backgroundJob").hidden &&
    $("#stopJob").textContent.includes("Pause"), "Review can pause a background migration");
  $("#stopJob").click();
  await until(() => cancelled && $("#backgroundJob").hidden && !$("#chatTab").disabled);
  check(cancelled.id === job && $("#portStatus").textContent.includes("Migrations paused."),
    "Pause targets the migration shown in the banner");
  $("#chatTab").click();
  check($("#port").hidden && input.value === "Chat draft" && $("#policy").textContent === "Read only" &&
    !$("#events").textContent.includes("Migrations"), "Chat keeps its draft, permissions and activity");
  state.active = {action: "port", id: ++state.revision, events: [], cancellable: true};
  await until(() => !$("#backgroundJob").hidden);
  $("#transcript .retry").click();
  state.active.events.push({text: "Planning"});
  state.revision++;
  await until(() => $("#jobStatus").textContent.includes("Planning"));
  $("#confirm").click();
  check(input.value !== "Chat draft", "Progress updates allow a confirmed local draft replacement");
  input.value = "Chat draft";
  state.result = state.portResult = {id: state.active.id, action: "port", error: "Plan failed"};
  state.active = null;
  state.revision++;
  await until(() => !$("#dismissJob").hidden);
  check($("#stopJob").hidden && $("#jobStatus").textContent.includes("Plan failed"),
    "Background failure stays visible without a stale Pause action");
  $("#dismissJob").click();
  check($("#backgroundJob").hidden, "The failure can be dismissed without changing screens");
  checkNotice("#layout", "Chat");
  $("#portTab").click();
  check($("#portName").value === "Inventory", "Migration draft survives a trip to chat");
  switchChat(); // Another tab resets the conversation while the composer is hidden.
  await until(() => !input.value && !$("#draftRecovery").hidden);
  $("#chatTab").click();
  await new Promise(requestAnimationFrame);
  check(input.clientHeight >= parseFloat(getComputedStyle(input).lineHeight) && !input.disabled,
    "Chat returns with a usable message box after a reset during migration");
  $("#restoreDraft").click();
  check(input.value === "Chat draft" && document.activeElement === input,
    "The hidden reset keeps the draft available for editing");
  await liveChats(state, input, () => paste(photo));
}

async function liveChats(main, input, pasteImage) {
  const original = window.fetch;
  Object.assign(main, {chatId: "first", primaryChat: true, selected: null, result: null, revision: main.revision + 1,
    demo: true, tools: ["read_file", "edit_file", "write_file"]});
  const other = {...main, chatId: "second", primaryChat: false, withPort: false, model: "Other model",
    revision: 0, turns: [{question: "Other question", answer: "Another answer", writes: []}]};
  const chats = [main];
  let stopped, mode = "queue", parallelLimit = 1;
  window.fetch = async (url, options) => {
    const id = options.headers["X-Mundane-Chat"];
    if (id && !chats.some(item => item.chatId === id)) return new Response(null, {status: 404});
    const active = chats.find(item => item.chatId === id) || main;
    if (url === "/api/chats") {
      if (options.method === "POST") {
        const {action} = JSON.parse(options.body);
        if (action === "open") chats.push(other);
        else if (action === "close" && id === other.chatId) chats.pop();
        return Response.json({id: other.chatId});
      }
      return Response.json({primary: main.chatId, limit: 3, withPort: true, mode, parallelLimit,
        chats: chats.map(item => ({id: item.chatId, name: item.chatId, selected: item.selected, count: item.turns.length,
          readonly: item === other, status: item.active?.queued ? "queued" : item.active ? "running" : "idle",
          position: item.active?.position, pendingInput: Boolean(item.pendingInput)}))});
    }
    if (url === "/api/cancel") {
      stopped = id;
      active.active = null;
      active.revision++;
      return new Response(null, {status: 202});
    }
    if (url.startsWith("/api/state")) {
      return Response.json({...active, start: 0, count: active.turns.length, reset: false});
    }
    return original(url, options);
  };
  $("#refreshList").click();
  await until(() => $("#liveList [data-chat=first]") && !$("#newChat").disabled);
  pasteImage();
  $("#allowImages").click();
  await until(() => !$("#send").disabled);
  $("#send").click();
  await until(() => $("#transcript .retry") && !$("#newChat").disabled);
  input.value = "Chat draft";
  input.dispatchEvent(new Event("input"));
  const pending = {action: "chat", id: 42, question: "Still working", writes: [], events: [], cancellable: true};
  main.selected = "autosaved";
  main.active = pending;
  main.revision++;
  await until(() => $("#pending"));
  $("#newChat").click();
  await until(() => $("#chatName").textContent === "second" && !$("#newChat").disabled);
  check($("#chatName").title.endsWith(main.sessionRoot) &&
    $("#liveList [data-chat=second]").title.endsWith(main.sessionRoot) &&
    $("#liveList [data-chat=first]").title.endsWith(main.sessionRoot + main.selected),
    "Switching to an unsaved chat keeps the saved folder on the first chat only");
  main.selected = null;
  check(!input.value && !$("#pending") && $("#model").textContent.includes("Other model") &&
    $("#transcript").textContent.includes("Another answer"), "New chat opens independently while the first chat runs");
  other.active = {...pending, id: 43, question: "Waiting my turn", queued: true, position: 1};
  other.revision++;
  await until(() => $("#pending") && !$("#backgroundJob").hidden);
  check($("#pending").textContent.includes("Queued") && $("#jobStatus").textContent.includes("position 1") &&
    $("#stopChat").title.includes("Cancel queued"), "A waiting chat shows its place and cancellation action");
  $("#stopJob").click();
  await until(() => stopped === "second" && !$("#pending") && !$("#newChat").disabled);
  check(main.active === pending, "Cancelling the queue entry leaves the running chat alone");
  stopped = null;
  input.value = "Other draft";
  input.dispatchEvent(new Event("input"));
  $("#liveList [data-chat=first]").click();
  await until(() => $("#pending") && !$("#send").disabled);
  check(input.value === "Chat draft" && !$("#transcript").textContent.includes("Another answer"),
    "Switching back restores only the first chat's draft and pending question");
  $("#transcript .retry").click();
  check(!$("#thumbnails img") && $("#notice").textContent.includes("again"),
    "Switching chats releases a failed upload even when returning to the original model");
  $("#stopChat").click();
  await until(() => stopped && !$("#pending") && !$("#newChat").disabled);
  check(stopped === "first", "Stop carries the selected live chat ID");
  $("#liveList [data-chat=second]").click();
  await until(() => input.value === "Other draft" && !$("#liveList .endChat")?.disabled);
  $("#liveList .endChat").click();
  check($("#dialog").open && chats.length === 2, "Closing a chat protects its unsent draft");
  $("#confirm").click();
  check(input.disabled, "A confirmed close cannot silently drop more typing while waiting for the server");
  await until(() => chats.length === 1 && input.value === "Chat draft" && !$("#newChat").disabled);
  check(!$("#liveList [data-chat=second]"), "Closing one chat leaves the other open");
  const primaryLabel = $("#model").textContent;
  mode = "parallel";
  parallelLimit = 2;
  other.tools = ["read_file", "list_directory"];
  $("#newChat").click();
  await until(() => $("#chatName").textContent === "second" && !$("#models").disabled);
  check($("#chatMode").textContent.includes("two read-only") && $("#liveList [data-chat=second]").textContent.includes("Read only"),
    "Parallel mode explains the secondary chat's read-only access");
  check($(".suggestions").textContent.includes("Explain the test") && $(".suggestions").textContent.includes("List files") &&
    !$("#intro").textContent.includes("edits"), "Read-only demo chats suggest available tools");
  $("#models").click();
  $("#modelName").value = "not-for-primary";
  chats.pop(); // Another tab closed this chat while its settings were open.
  parallelLimit = 1;
  await until(() => !$("#dialog").open && input.value === "Chat draft");
  check($("#model").textContent === primaryLabel && $("#chatName").textContent === "first",
    "A peer close dismisses stale controls and restores the primary settings");
  check($("#chatMode").textContent.includes("token limit"), "The list explains serialized token budgeting");
  check($(".suggestions").textContent.includes("Fix the comparison") && $(".suggestions").textContent.includes("Create a file"),
    "Returning to the writable demo restores editing suggestions");
  await chatInputs(main, input, pasteImage);
}

async function chatInputs(state, input, pasteImage) {
  const original = window.fetch;
  const posts = [];
  let respond;
  window.fetch = async (url, options) => {
    if (url !== "/api/input") return original(url, options);
    const body = JSON.parse(options.body);
    posts.push({...body, chat: options.headers["X-Mundane-Chat"]});
    return respond(body);
  };
  const type = text => {
    input.value = text;
    input.dispatchEvent(new Event("input"));
  };
  const enter = options => input.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", ...options}));
  const chooser = $("#inputChoice");
  const active = {action: "chat", id: 52, question: "Question A", writes: [], events: [], cancellable: true,
    startedAt: Date.now() - 9000, preview: {kind: "thinking", text: "Private reasoning"}};
  state.active = active;
  state.revision++;
  await until(() => $("#pending .question")?.textContent === active.question);
  const preview = $("#pending .preview");
  check(preview.hidden && !$("#pending").textContent.includes("Private reasoning") &&
    $("#pending .status").textContent.includes("Thinking") && $("#pending .status time").textContent,
    "Thinking shows elapsed time without rendering private text");
  for (const [kind, label] of [["summary", "Reasoning summary"], ["commentary", "Commentary"], ["draft", "Draft answer"]]) {
    active.preview = {kind, text: kind + " <img src=bad> [test](https://example.org)"};
    state.revision++;
    await until(() => $("#pending .status").textContent.includes(label));
    check(preview.isConnected && !preview.hidden && preview.textContent === active.preview.text &&
      !preview.children.length && !$("#pending .copy") && !$("#events").textContent.includes(active.preview.text),
      label + " replaces the plain preview without adding an activity or copying an unfinished answer");
  }
  type("Use <b>plain text</b>");
  pasteImage();
  enter();
  check($("#send").disabled && !chooser.open && $("#thumbnails img"), "Queue and Steer leave attached drafts intact");
  $("#thumbnails button").click();
  enter({shiftKey: true});
  enter({isComposing: true});
  check(!chooser.open, "Newlines and composition never submit directions");
  enter();
  check(chooser.open && document.activeElement === $("#cancelInput") && !$("#inputText b") &&
    $("#steerInput").disabled && !$("#queueInput").disabled, "Enter offers Queue next and Steer with no default submission");
  check(chooser.scrollWidth <= chooser.clientWidth && $("#stopChat").getBoundingClientRect().right <=
    $("#send").getBoundingClientRect().left && $("#send").getBoundingClientRect().right <= innerWidth,
    "The chooser fits the window and Stop stays separate from Send");
  state.approval = {turn: 52, id: "late", path: "new.py", added: 1, removed: 1, diff: "@@ -1 +1 @@\n-old\n+new"};
  state.revision++;
  await until(() => $("#approval").open);
  check(chooser.open && $("#approval").contains(document.activeElement) && $("#steerInput").disabled &&
    preview.hidden && !preview.textContent,
    "A new approval takes focus over the chooser without accepting a decision");
  $("#hideEdit").click();
  check(chooser.open && !$("#queueInput").disabled && $("#steerInput").disabled && !posts.length,
    "Minimizing a new proposal returns to the original choice");
  state.approval = null;
  active.steerRound = 1;
  state.revision++;
  await until(() => !$("#steerInput").disabled);
  check(chooser.open, "A chooser opened during tools can steer the first available round");
  active.steerRound++;
  state.revision++;
  await until(() => $("#steerInput").disabled);
  check(chooser.open && !$("#queueInput").disabled, "Steer cannot silently target a new model round");
  $("#cancelInput").click();
  $("#send").click();
  active.steerAfterTools = true;
  active.lastToolRound = true;
  state.revision++;
  await until(() => $("#steerInput").disabled);
  check(chooser.open && preview.hidden && !$("#queueInput").disabled,
    "A switch from inference to tools in the same round invalidates the original choice");
  $("#cancelInput").click();
  $("#send").click();
  check(!$("#steerInput").disabled && $("#steerHint").textContent.includes("Only the final answer"),
    "Tool-time steering explains the batch and the last answer-only round");
  respond = body => {
    state.pendingInput = {kind: "steer", id: body.id, text: "[redacted]", removable: true};
    state.inputReceipts = [{id: body.id, status: "waiting", job: active.id}];
    state.revision++;
    throw Error("Lost acknowledgement");
  };
  $("#steerInput").click();
  await until(() => !$("#pendingInput").hidden && !input.value && !$("#removeInput").disabled);
  check(posts.length === 1 && posts[0].action === "steer" && posts[0].turn === active.id && posts[0].round === 2 &&
    posts[0].afterTools && posts[0].chat === state.chatId && posts[0].conversation === state.conversation &&
    $("#inputPreview").textContent === "[redacted]",
    "Lost steer acknowledgement reconciles by ID and displays only the server preview");
  type("Question B");
  enter();
  $("#send").click();
  check(!chooser.open && $("#send").disabled && !$("#stopChat").disabled && posts.length === 1,
    "A pending direction blocks another submission while preserving Stop");
  respond = () => {
    state.pendingInput = null;
    state.revision++;
    return new Response(null, {status: 202});
  };
  $("#removeInput").click();
  await until(() => !$("#send").disabled);
  check(posts[1].action === "remove" && posts[1].id === posts[0].id && input.value === "Question B",
    "Remove targets only the pending item and preserves a newer draft");
  respond = () => {
    state.pendingInput = {kind: "queue", id: "peer", text: "Other tab", removable: true};
    state.revision++;
    return new Response(null, {status: 409});
  };
  enter();
  $("#queueInput").click();
  await until(() => $("#inputPreview").textContent === "Other tab" && !$("#removeInput").disabled);
  check($("#send").disabled && input.value === "Question B", "A peer winning the shared slot cannot erase this tab's draft");
  state.pendingInput = null;
  active.originalQuestion = active.question;
  active.directions = [{text: "Check the tests", sentAt: Date.now()}];
  active.question += "\n\nUpdated user request (overrides conflicting parts above)\nCheck the tests";
  delete active.steerAfterTools;
  delete active.steerRound;
  active.preview = {kind: "draft", text: "Superseded draft"};
  state.revision++;
  await until(() => !$("#send").disabled);
  check($("#pending .direction").title && $("#pending .question").textContent.includes("Check the tests") &&
    !$("#pending .question").textContent.includes("overrides conflicting parts"),
    "A steered request groups timestamped directions with the original question");
  enter();
  check($("#steerInput").disabled && !$("#queueInput").disabled, "The final request accepts Queue next only");
  respond = body => {
    $("#stopChat").dispatchEvent(new PointerEvent("pointerdown"));
    state.turns.push({question: active.question, originalQuestion: active.originalQuestion, directions: active.directions, answer: "Answer A",
      writes: [{write: "saved", change: {path: "a.py", added: 1, removed: 0}}]});
    state.active = {action: "chat", id: 53, question: body.text, events: [], writes: [], cancellable: true};
    state.inputReceipts = [{id: body.id, status: "sent", job: 53}];
    state.revision++;
    throw Error("Lost acknowledgement");
  };
  $("#queueInput").click();
  await until(() => $("#pending .question")?.textContent === "Question B" && !input.value && !$("#stopChat").disabled);
  $("#stopChat").dispatchEvent(new MouseEvent("click", {detail: 1}));
  check(posts.length === 4 && posts[3].action === "queue" && !("round" in posts[3]) &&
    state.active?.id === 53 && $("#transcript").textContent.includes("Answer A") && $("#transcript .receipt.saved code")?.textContent === "a.py",
    "Direct handoff to a queued question preserves the answer and write receipt without resending");
  check(!$("#transcript").textContent.includes("Superseded draft") && !$(".writeDetails").open &&
    $("#transcript .direction") && serialize(state.turns, "md").includes(active.question),
    "Completed turns drop the preview, collapse successful receipts and export the combined request");
  await checkCopy($("#pending").previousElementSibling.querySelector(".copy"), "Answer A");
  type("Separate draft");
  respond = () => { throw Error("No receipt"); };
  enter();
  $("#queueInput").click();
  await until(() => !$("#send").disabled && $("#notice").textContent.includes("unconfirmed"));
  check(input.value === "Separate draft" && posts.length === 5,
    "An unconfirmed submission without a matching receipt stays in the composer");
  $("#send").dispatchEvent(new PointerEvent("pointerdown"));
  state.active = null;
  state.activity = {startedAt: active.startedAt, finishedAt: Date.now(), events: [{text: "Read 'stock.py'"}]};
  state.revision++;
  await until(() => $("#send").getAttribute("aria-haspopup") === "false");
  check(!$("#pending") && !$("#activityDetails").open && $("#activityDetails summary").textContent.includes("Response complete") &&
    $("#events").textContent.includes("stock.py"), "Successful activity collapses without losing the timeline");
  const click = new MouseEvent("click", {detail: 1, cancelable: true});
  $("#send").dispatchEvent(click);
  check(click.defaultPrevented && posts.length === 5 && input.value === "Separate draft",
    "Releasing Send after a turn ends cannot send the draft as a separate question");
  state.active = {...active, id: 54};
  state.revision++;
  await until(() => $("#send").getAttribute("aria-haspopup") === "dialog");
  enter();
  state.active = null;
  state.dirty = true;
  state.completed = 1;
  state.result = {id: 54, action: "chat", error: "Automatic save failed.", finishedAt: Date.now()};
  state.pendingInput = {kind: "queue", id: "held", text: "Review this", removable: true, held: true,
    reason: "Save the previous answer first.", sendable: false};
  state.revision++;
  await until(() => !chooser.open && !$("#sendHeld").hidden);
  check($("#sendHeld").disabled && !$("#save").disabled && $("#send").disabled && $("#models").disabled,
    "A held queue after failed autosave leaves Save available");
  check($("#activityDetails").open && $("#events .failed")?.textContent.includes("Automatic save failed"),
    "An error after generation remains visible in Activity");
  check($("#pendingInput").scrollWidth <= $("#pendingInput").clientWidth &&
    $("#removeInput").getBoundingClientRect().right <= innerWidth, "Held message controls fit beside the preview");
  $("#portTab").click();
  check(!$("#backgroundJob").hidden && $("#jobStatus").textContent.includes("pending message") && $("#plan").disabled,
    "A held message explains why migration is blocked and provides a way back");
  $("#returnJob").click();
  state.result = null;
  state.pendingInput.sendable = true;
  state.revision++;
  await until(() => !$("#sendHeld").disabled);
  const revision = state.revision;
  respond = () => {
    state.pendingInput = null;
    state.revision++;
    return new Response(null, {status: 202});
  };
  $("#sendHeld").click();
  await until(() => !$("#send").disabled);
  check(posts[5].action === "send" && posts[5].id === "held" && posts[5].revision === revision && input.value === "Separate draft",
    "Sending a held question checks the revision and preserves the composer");
  window.fetch = original;
}

// Feed successive snapshots directly to the review screen. Capture what its buttons would
// submit and inspect the resulting page after each state change.
async function reviews() {
  $("#reviewTab").click();
  function checkReadingArea(selector, label) {
    const area = $(selector);
    area.focus();
    check(area.tabIndex === 0 && document.activeElement === area && area.clientHeight > 48,
      label + " stays keyboard accessible with room to read after review");
  }
  const mode = $("#compareMode");
  check(mode.value === "merge-base", "Commit review defaults to the common ancestor");
  function choose(value) {
    mode.value = value;
    mode.dispatchEvent(new Event("change"));
  }
  const file = {path: "one.py", status: "M"};
  const evidence = {...file, text: "diff --git a/one.py b/one.py\n@@ -1 +1 @@\n-before\n+after"};
  const comparison = {id: 9, mode: "direct", base: "a", head: "b", refs: ["release", "HEAD"],
    files: [file, {path: "two.py", status: "D"}], references: [], findings: []};
  let requested, respond, reviewActivity;
  const read = (path, args) => {
    requested = {path, ...args};
    return new Promise(resolve => { respond = item => resolve(Response.json(item)); });
  };
  function update(result, active, previousReport) {
    const data = {comparison, result, active, previousReport, reviewActivity};
    reviewPage(data, (_, args) => { requested = args; }, null, read);
    reviewControls(data, false);
  }
  update({id: 9, action: "compare", evidence});
  checkNotice("#review", "Review");
  check(!$("#changes").hidden && $("#changes .plus") && $("#files").children.length === 3,
    "Comparison opens the first patch in place");
  check(mode.value === "direct" && $("#review .pair").textContent.includes("release · a"),
    "A shared branch tips comparison restores the mode and base ref");
  const at = Date.UTC(2026, 1, 8, 18, 12);
  const running = {action: "review", startedAt: at - 1000, events: [{text: "Reading one.py", at}], cancellable: true};
  update(null, running);
  const panel = $("#reviewActivity");
  const latest = $("#latestReviewEvent");
  check(!panel.open && latest.getBoundingClientRect().height && latest.textContent.includes("Reading one.py") &&
    Date.parse(latest.querySelector("time").dateTime) === at, "Compact review activity shows the latest event and time");
  update(null, {...running, events: [{text: "Reading " + "path/".repeat(120), at}]});
  check(latest.scrollWidth > latest.clientWidth && panel.scrollWidth <= panel.clientWidth,
    "A long activity path stays within the collapsed summary");
  panel.querySelector("summary").click();
  update(null, running);
  check(panel.open && !$("#latestReviewEvent").getBoundingClientRect().height && $("#reviewEvents").clientHeight,
    "Polling keeps expanded review activity open without duplicating the latest event");
  panel.querySelector("summary").click();
  $("#files button:last-child").click();
  check(requested.path === "evidence" && requested.index === 1 && !$("#reviewActivity").hidden &&
    $("#reviewEvents").textContent.includes("Reading one.py"), "Open a second file alongside live review activity");
  check(Date.parse($("#reviewEvents time").dateTime) === at, "Review activity shows original event times");
  const delayed = respond;
  $("#files button:first-of-type").click();
  delayed({...comparison.files[1], text: "stale"});
  await new Promise(resolve => setTimeout(resolve, 10));
  check($("#patchName").textContent === "one.py", "A late read cannot replace the current selection");
  $("#files button:last-child").click();
  update(null, running);
  respond({...comparison.files[1], text: "deleted"});
  await until(() => $("#patchName").textContent === "two.py");
  check(!$("#stopReview").disabled && mode.disabled, "Inspecting another patch leaves the review running");
  update();
  reviewControls({comparison}, true);
  check(mode.disabled, "Busy reviews lock the comparison mode");
  reviewControls({comparison}, false);
  choose("merge-base");
  check(!$("#previousReview").hidden && $("#runReview").disabled, "A mode change marks the old comparison stale");
  $("#compare").click();
  check(requested.mode === "merge-base" && requested.base === "release" && requested.head === "HEAD",
    "Compare sends the selected mode and both refs");
  update(null, {action: "compare", events: []});
  check(!$("#previousReview").hidden && !$("#previousReview").innerText.includes("Compare again"),
    "An active comparison labels previous results without prompting a second request");
  comparison.files.pop();
  comparison.id++;
  comparison.mode = "merge-base";
  comparison.base = "c".repeat(40);
  update({id: 10, action: "compare", evidence});
  check($("#files").children.length === 2 && !$("#changes").hidden, "A smaller comparison replaces the prior file list");
  check($("#review .pair").textContent.includes("Common ancestor") &&
    $("#review .pair code").textContent === comparison.base.slice(0, 10),
    "The common ancestor hash is distinct from the base ref");
  $("#overviewTab").click();
  update(null, {action: "review", events: []});
  check($("#report").innerText.includes("Review in progress"), "Overview reflects the pending first review");
  update({id: 11, action: "review", error: "Stopped."});
  check($("#report").innerText.includes("Ready for review"), "Stopping restores the review prompt");
  $("#changesTab").click();
  const source = {side: "head", path: "test.py", line: 3};
  comparison.references = [source, {side: "base", path: "one.py", line: 1}, {side: "head", path: "one.py", line: 1}];
  comparison.findings = ["Outside", "Before", "After"].map((title, primary) =>
    ({title, primary, severity: "High", body: "Check this line."}));
  comparison.report = "Overall.\n### High · Before — `base:one.py:1`\nSee `head:test.py:3` and `head:one.py:1`";
  reviewActivity = {startedAt: running.startedAt, finishedAt: at + 1000, events: running.events};
  update({id: 12, action: "review"});
  checkReadingArea("#changes .patch", "The committed patch");
  const answer = $("#report .answer");
  await checkCopy($("#report .row:last-child button"), reviewText(comparison));
  update(null, {action: "review", events: []});
  check(answer.isConnected, "A repeat review keeps the previous report in place");
  update(null, null, {mode: "direct", base: "old-a", head: "old-b", report: "Earlier `head:one.py:1`"});
  $("#openPreviousReport").click();
  check($("#previousReport").open && $("#previousReport pre").textContent.includes("Head: old-b") &&
    !$("#previousReport .evidenceLink") && $("#previousDownloads").querySelectorAll("button").length === 2 &&
    $("#report .answer") === answer, "Previous review exports its own pins without mixing old citations into the new report");
  $("#closePreviousReport").click();
  update();
  choose("direct");
  check(reviewText(comparison).includes("Comparison: Common ancestor\nBase: " + comparison.base + "\nHead: b"),
    "The exported report keeps the pinned mode and full effective IDs after a mode change");
  choose("merge-base");
  check($("#previousReview").hidden && !$("#runReview").disabled, "Restoring the pinned mode re-enables review");
  $("#changes .diffModes button:first-child").click();
  check(!$("#changes").hidden && !$("#reviewReady").hidden &&
    $("#changes .minus + .finding").textContent.includes("Before") &&
    $("#changes .plus + .finding").textContent.includes("After"), "Comments distinguish deleted and added lines");
  $("#changes .diffModes button:last-child").click();
  check(document.querySelectorAll(".diffPair ~ .finding").length === 2, "Split mode keeps both inline comments");
  check($("#changes .patchInfo .hunk") && $("#changes .patch > .hunk").textContent.startsWith("@@"),
    "Split mode groups file headers without hiding the hunk");
  $("#nextFinding").click();
  check(requested.kind === "references" && requested.index === 0, "An out-of-patch finding requests committed evidence");
  respond({...source, text: "test.py\n3: test"});
  await until(() => !$("#source").hidden);
  check(!$("#source").hidden && $("#source .focusLine"), "Supporting source opens in place");
  checkReadingArea("#source pre", "Committed source");
  $("#backToReview").click();
  check(document.activeElement === $("#nextFinding") && $("#nextFinding").getBoundingClientRect().top >= 0,
    "Back to review restores the visible finding control");
  $("#nextFinding").click();
  check($("#changes .minus.focusLine") && $("#findingNav span").textContent === "2 of 3",
    "Navigation continues past out-of-patch findings");
  $("#changes [data-finding='1'] > button").click();
  check(!$("#report").hidden && document.activeElement.textContent === "base:one.py:1", "Backlink focuses the cited finding");
  checkReadingArea("#report", "Overview");
  $("#head").value = "unknown";
  $("#head").dispatchEvent(new Event("input"));
  $("#compare").click();
  update({id: 14, action: "compare", error: "Cannot resolve Head.", field: "head"});
  $("#report [data-reference='0']").click();
  respond({...source, path: "unrelated.py", text: "other"});
  await until(() => $("#evidenceStatus").hidden);
  check(!$("#report").hidden && $("#source").hidden, "An unrelated tab's response cannot open the wrong source");
  $("#report [data-reference='2']").click();
  check(!$("#changes").hidden && !$("#previousReview").hidden && $("#runReview").disabled &&
    $("#head").getAttribute("aria-invalid") === "true" && !$("#compareError").hidden,
    "Opening a citation preserves comparison errors and the previous review label");
  $("#head").value = "HEAD";
  $("#head").dispatchEvent(new Event("input"));
  $("#compare").click();
  clearReviewRequest(); // A simultaneous request from another tab won.
  update({id: 16, action: "compare", error: "Cannot resolve Head.", field: "head"});
  check($("#compareError").hidden && !$("#runReview").disabled, "A rejected submission ignores another tab's error");
  comparison.findings.push({...comparison.findings[1], title: "Second `concern`"});
  comparison.report += "\n### High · Second `concern` — `base:one.py:1`\nA different problem.";
  update({id: 17, action: "review"});
  $("#changes [data-finding='3'] > button").click();
  check(document.activeElement.closest("h5").textContent.includes("Second concern"),
    "Findings sharing a line return to their own heading even with formatted titles");
  document.activeElement.click();
  check(document.activeElement.closest(".finding").dataset.finding === "3", "Repeated anchors navigate both ways");
  comparison.references.push({...source}, {side: "head", path: "plain.py", line: 4});
  comparison.report += "\nAlso see head:plain.py:4.";
  update({id: 18, action: "review"});
  check($("#report .answer [data-reference='0']") && $("#report .row [data-reference='3']") &&
    $("#report .row [data-reference='4']") && !$("#report .row [data-reference='0']"),
    "Plain citations and repeated display labels stay reachable without duplicating inline links");
  $("#chatTab").click();
}

function exportsAndFormatting() {
  const turns = [
    {question: null, retained: ["First", "Second"], answer: "Recap", writes: []},
    {question: "Edit", answer: "Done", writes: [
      {write: "rejected", change: {path: "one.py"}, text: "User declined."},
      {write: "saved", change: {path: "two.py", added: 3, removed: 2}, text: "Saved two.py."},
      {write: "failed", change: null, text: "Permission denied."}
    ]}
  ];
  for (const type of ["txt", "md"]) {
    const text = serialize(turns, type);
    check(["First", "Second", "Saved summary", "Rejected one.py", "Saved two.py (+3 / -2)",
      "Permission denied."].every(s => text.includes(s)), "Retained requests and file outcomes in " + type);
  }
  check(JSON.stringify(JSON.parse(serialize(turns, "json")).turns) === JSON.stringify(turns), "JSON preserves all fields");
  const answer = document.createElement("div");
  format(answer, "**Hello** [guide](https://example.invalid) <img src=x> [bad](file:///local)");
  check(answer.querySelector("strong") && !answer.querySelector("img") && answer.querySelectorAll("a").length === 1,
    "Markdown keeps raw HTML and non-web links inert");
  format(answer, "- Configure access\n never send tokens\n\n1. Always check\n x > 0");
  check(answer.textContent.includes("never send tokens") && answer.textContent.includes("x > 0"),
    "A short list indent cannot remove the first character");
}

// Hold on to the original page elements. Checking isConnected tells us whether a refresh
// kept the same expanded controls or replaced them with new ones.
function migration() {
  const active = {id: 1, events: [{text: "Starting"}]};
  const data = {workspace: ".", commands: [], migrations: [], active, model: "Fixture"};
  const first = {name: "Sample", components: [], approved: true, report: "Original",
    checks: [{name: "build", current: true, status: "passed", output: "Original output"}]};
  portPage({...data, migration: first});
  const box = $("#migrationChecks details");
  const log = $("#portLog pre");
  const report = $("#migrationReport");
  box.open = report.open = true;
  active.events.push({text: "Next"});
  portPage(data); // Progress without a replacement checkpoint.
  check(box.isConnected && box.open && report.open, "Progress preserves expanded check and report");
  check(log.isConnected && $("#portLog pre").textContent === "Next", "Progress prepends only new activity");
  const updated = {...first, report: "Updated", checks: [{...first.checks[0], current: false}, {name: "test"}]};
  portPage({...data, migration: updated});
  check(box.isConnected && box.open && box.textContent.includes("Earlier") && report.open &&
    report.textContent.includes("Updated"), "Changed checkpoint updates expanded details in place");
  $("#instructions").value = "private diagnostics";
  portPage({...data, migration: {...updated, name: "Other"}});
  check(!box.isConnected && !report.open, "Expansion state is scoped to one migration");
  check(!$("#instructions").value, "Diagnostics cannot follow a migration switch");
  portPage({...data, migration: updated, active: {...active, eventStart: 73, events: [{text: "Latest"}]}});
  check($("#instructions").value === "private diagnostics", "Restore the right migration draft");
  check($("#portLog pre").textContent === "Latest" && !log.isConnected, "Catch up after a gap in activity");

  const part = {id: "stock", description: "Convert stock", sources: [], targets: [], depends: [], status: "complete"};
  const complete = {...first, final: "complete", components: [part], checks: [
    {name: "build", current: true, status: "failed"}, first.checks[0],
    {name: "test", baseline: true, status: "passed"}, {name: "test", current: false, status: "passed"}]};
  portPage({...data, active: null, commands: ["build", "test"], migration: complete});
  const summary = $("#migrationSummary");
  check(summary.textContent.includes("Integration review complete") && summary.textContent.includes("Build · passed") &&
    summary.textContent.includes("Test · not run") && summary.textContent.includes("Earlier result"),
    "Only the latest current results verify completed work");
  portPage({...data, migration: {...complete, checks: [
    {name: "build", current: true, status: "unrun", reason: "Developer declined execution."}]}});
  check(summary.textContent.includes("Developer declined execution.") && summary.textContent.includes("No configured command."),
    "Unrun checks explain why next to integration status");

  const plan = {...complete, approved: false, final: null, recommendations: [], gaps: ["Move stock before tests."]};
  const prompt = {kind: "plan", id: "invalid", prompt: "Plan", errors: plan.gaps};
  portPage({...data, migration: plan, approval: prompt});
  check($("#replyChoices .primary").disabled && $("#planErrors").textContent.includes(plan.gaps[0]),
    "Plan approval is disabled with the blocking reason");
  portPage({...data, approval: {...prompt, errors: [], id: "warning"}});
  check(!$("#replyChoices .primary").disabled, "A nonblocking gap permits approval");
  for (const next of ["tests", null]) {
    portPage({...data, migration: complete, approval: {kind: "continue", prompt: "Continue", id: String(next), next}});
    check($("#replyChoices .primary").textContent === "Continue to " + (next || "final review"),
      "Guided continuation names its destination");
  }
  check(!$("#pausePort").hidden && $("#resume").hidden, "An active migration can be paused");
  let resumed;
  portPage({...data, migration: plan, active: null, result: {pausedTask: "plan", message: "Paused · plan editing"}},
    (_, args) => { resumed = args; });
  check($("#pausePort").hidden && !$("#resume").hidden && $("#resume").parentNode === $("#pausePort").parentNode &&
    $("#resume").textContent === "Resume" && $("#portStatus").textContent.includes("plan editing"),
    "Resume replaces Pause beside the paused step");
  $("#resume").click();
  check(resumed.task === "plan", "Resume keeps a paused dry run read-only");
  portPage({...data, migration: {...complete, checkpoint: "unknown", needsReapproval: true}, active: null},
    (_, args) => { resumed = args; });
  $("#resume").click();
  check(resumed.task === "reapprove" && $("#resume").textContent === "Change approvals",
    "Unattended commands with unknown outcomes need interactive reconciliation");
  for (const pausedTask of ["instruct", "repair"]) {
    resumed = null;
    portPage({...data, migration: complete, active: null, result: {pausedTask}},
      (_, args) => { resumed = args; });
    $("#resume").click();
    check(!resumed && document.activeElement === $("#instructions") && $("#portStatus").textContent.includes("retry"),
      "Paused " + pausedTask + " returns to the draft without starting conversion");
  }
  portPage({...data, migration: {...complete, repairPending: true}, active: null, result: {pausedTask: "repair"}},
    (_, args) => { resumed = args; });
  $("#resume").click();
  check(resumed.task === "resume", "A saved repair continues from its checkpoint");

  // Only an accepted reply gets the acknowledgement callback before the next poll.
  const replies = [];
  let accept = false;
  function submit(path, body, accepted) {
    replies.push({path, ...body});
    if (accept) accepted();
  }
  function clickChoice(label) {
    [...document.querySelectorAll("#replyChoices button")].find(button => button.textContent === label).click();
  }
  function openRevision(turn, migration = plan) {
    const approval = {...prompt, id: "plan-" + turn, turn, errors: []};
    const snapshot = {...data, active: {...active, id: turn}, migration, approval};
    portPage(snapshot, null, submit);
    portControls(snapshot, false);
    clickChoice("Request changes");
    return $("#replyChoices textarea");
  }
  const draft = "Keep the stock boundary test.";
  const editor = openRevision(21);
  editor.value = draft;
  editor.dispatchEvent(new Event("input"));
  clickChoice("Back to plan");
  clickChoice("Request changes");
  check($("#replyChoices textarea").value === draft && !replies.length, "Back keeps plan edits without submitting");
  portPage({...data, migration: plan, active: null, result: {pausedTask: "plan"}});
  check(openRevision(22).value === draft && !$("#replyChoices .primary").disabled && !replies.length,
    "Resuming the same plan restores the draft under its new prompt ID without replying");
  check(!openRevision(23, {...plan, name: "Other"}).value, "Drafts stay with their own migration");
  check(!openRevision(24, {...plan, components: [{...part, description: "New scope"}]}).value,
    "A different plan cannot inherit an earlier draft");
  openRevision(25);
  clickChoice("Revise plan");
  check(replies.length === 1 && replies[0].path === "reply" && replies[0].id === "plan-25" &&
    replies[0].turn === 25 && replies[0].answer === "revise " + draft && openRevision(26).value === draft,
    "A rejected revision keeps the draft for the matching prompt");
  accept = true;
  clickChoice("Revise plan");
  check(replies.length === 2 && !openRevision(27).value && $("#replyChoices .primary").disabled,
    "An accepted revision clears the submitted draft");
}

function merge() {
  let request, answer, acceptedId = 1;
  const state = {workspace: ".", model: "Demo", configuredPolicy: "always", mergePlans: [], mergeCommands: ["test"],
    revision: 43, maxActionBytes: 256 * 1024};
  function update() {
    mergePage(state, (path, body, accepted) => {
      if (path === "action") request = body.request;
      else answer = body;
      if (acceptedId) accepted?.(acceptedId);
    });
    mergeControls(state, false);
  }
  update();
  $("#mergeTransfer").click();
  $("#mergeFields textarea").value = "Use the inclusive comparison.\n";
  $("#mergeForm").requestSubmit();
  check(request.action === "plan" && request.options.mode === "text" && request.options.text.endsWith("\n"),
    "Merge preserves pasted text including the last newline");
  const paste = $("#mergeFields textarea");
  const sample = 'é"\n'.repeat(40000);
  const body = {action: "merge", request: {action: "plan", options: {mode: "text", text: sample}}, revision: state.revision};
  paste.value = sample + "x".repeat(state.maxActionBytes - new Blob([JSON.stringify(body)]).size);
  $("#mergeForm").requestSubmit();
  check(paste.maxLength === -1 && request.options.text === paste.value && paste.value.length > 60000,
    "Pasting more than 60,000 characters preserves every character up to the exact JSON byte limit");
  const oversized = paste.value + "x";
  paste.value = oversized;
  request = undefined;
  $("#mergeForm").requestSubmit();
  check(!request && !$("#mergeSizeError").hidden && $("#mergeSizeError").textContent.includes("Patch file") &&
    $("#mergeSizeError").textContent.includes(String(state.maxActionBytes + 1)) && paste.value === oversized,
    "One byte over the limit retains the draft and explains how to submit a patch file");
  $("#mergeMode").value = "patch";
  $("#mergeMode").dispatchEvent(new Event("change"));
  $("#mergeFields [name=patch]").value = "large.patch";
  $("#mergeForm").requestSubmit();
  check(request.options.patch === "large.patch" && !request.options.text && $("#mergeSizeError").hidden,
    "Patch file sends just the path after an oversized paste");
  $("#mergeTransfer").click();
  check($("#mergeFields textarea").value === oversized, "Switching back restores the complete oversized paste");
  $("#mergeGit").click();
  $("#mergeMode").value = "simulate";
  $("#mergeMode").dispatchEvent(new Event("change"));
  $("#mergeFields [name=base]").value = "main";
  $("#mergeFields [name=head]").value = "release";
  check(!$("#mergeForm").checkValidity(), "Simulation first requires explicit repository trust");
  $("#mergeTrust input").click();
  $("#mergeInstructions").value = "Keep the incoming deadline.";
  $("#mergeForm").requestSubmit();
  check(request.options.mode === "simulate" && request.options.head === "release",
    "Simulation identifies the incoming branch");
  $("#mergeFields [name=head]").value = "next";
  state.mergeResult = {id: 1, task: "plan", startedAt: 1000, finishedAt: 2100};
  update();
  check(!$("#mergeInstructions").value && !$("#mergeFields [name=base]").value &&
    $("#mergeFields [name=head]").value === "next" && paste.value === oversized,
    "A completed plan clears submitted fields while keeping later edits and other drafts");
  acceptedId = null;
  $("#mergeTransfer").click();
  paste.value = "Keep this draft.";
  $("#mergeInstructions").value = "Local notes";
  $("#mergeForm").requestSubmit();
  state.mergeResult = {id: 2, task: "plan"};
  update();
  check(paste.value === "Keep this draft." && $("#mergeInstructions").value === "Local notes",
    "Another tab's completed plan cannot discard this tab's rejected request");
  acceptedId = 3;
  $("#mergeForm").requestSubmit();
  // The tab missed its own failure while another tab submitted and completed a plan.
  state.mergeResult = {id: 4, task: "plan"};
  update();
  check(paste.value === "Keep this draft." && $("#mergeInstructions").value === "Local notes",
    "Another tab's successful plan cannot clear a failed draft between polls");
  acceptedId = null;
  const item = {path: "a", target: "a", kind: "transfer", evidence: "<img src=x>", analysis: "<script>", status: "planned"};
  state.mergeRevision = 2;
  state.merge = {id: "a".repeat(32), title: "Example", updated: 2, items: [item, {...item, path: "b"}]};
  update();
  check(!$("#mergeEvidence img") && !$("#mergeAdvice script") && $("#mergeEvidence").textContent.includes("<img"),
    "Untrusted merge evidence and analysis remain text");
  $("#mergeQuestion").value = "Why?";
  $("#mergeQuestion").dispatchEvent(new Event("input"));
  $("#mergeItems button:last-child").click();
  check(!$("#mergeQuestion").value, "Merge questions stay with the selected change");
  $("#mergeTarget").value = " ";
  $("#mergeTarget").dispatchEvent(new Event("input"));
  check($("#mergeDraft").disabled && $("#mergePolicy").textContent.includes("target file"),
    "Clearing the target prevents silently reusing the old destination");
  $("#mergeTarget").value = "destination";
  $("#mergeTarget").dispatchEvent(new Event("input"));
  $("#mergeDraft").click();
  check(request.action === "draft" && request.index === 1 && request.updated === 2, "Draft pins the saved plan version and index");
  state.mergeResult = {id: 5, task: "draft"};
  update();
  check($("#mergeTarget").value === "destination", "A rejected draft keeps its target after another draft completes");
  acceptedId = 6;
  $("#mergeItems button").click();
  $("#mergeStrategy input").click();
  check($("#mergeDraft").disabled && !$("#mergeGuidance").hidden, "Reimplementation requires instructions");
  $("#mergeNotes").value = "Accept exact stock.";
  $("#mergeNotes").dispatchEvent(new Event("input"));
  $("#mergeDraft").click();
  check(request.strategy === "reimplement" && request.instructions === "Accept exact stock.",
    "The reimplementation request includes the selected guidance");
  $("#askMerge").click();
  check(request.question === "Why?" && request.index === 0, "Returning to a change restores its draft question");
  state.active = {id: 6, action: "merge", startedAt: Date.now(), cancellable: true, events: []};
  state.approval = {id: "once", kind: "mergeCheck", turn: 6, prompt: "Run a configured command?"};
  update();
  check(!$("#mergeConfirm").hidden && $("#mergeDraft").disabled && !$("#mergeItems button").disabled,
    "Merge inspection stays available while a command waits for approval");
  $("#declineMergeCheck").click();
  check(answer.id === "once" && answer.turn === 6 && answer.answer === "no", "Check approval replies to the matching prompt");
  state.active = state.approval = null;
  state.mergeRevision++;
  state.merge = {...state.merge, mode: "series", updated: 4,
    items: [{...item, status: "rejected"}, {...item, path: "b", status: "pending", reason: "Review again."}],
    checks: [{name: "test", status: "ok", started: "2026-01-01T12:00:00Z", command: "<img src=x>", stale: true}]};
  update();
  check(!$("#resumeMerge").hidden && !$("#mergeDependencies").hidden && $("#mergeDraft").disabled,
    "Series dependencies require fresh analysis after a rejected change");
  check($("#mergeRuns").textContent.includes("2026-01-01") && $("#mergeRuns").textContent.includes("<img") &&
    !$("#mergeRuns img"), "Historical checks show the time and command as text");
  $("#mergeItems button:last-child").click();
  check($("#mergeSummary").textContent.includes("Review again."), "Pending changes explain why analysis is needed");
  $("#mergeReplan").click();
  check($("#mergeReplanDialog").open && request.action !== "replan", "Replanning requires confirmation before discarding drafts");
  $("#doReplan").click();
  check(request.action === "replan" && request.updated === 4, "Replanning pins the revision shown at confirmation");

  $("#layout").hidden = $("#review").hidden = $("#port").hidden = true;
  $("#merge").hidden = false;
  state.mergeRevision++;
  state.merge = {...state.merge, items: [{...item, status: "proposed"}, {...item, path: "b", target: "b"}]};
  state.active = {id: 8, action: "merge", startedAt: Date.now(), cancellable: true, events: [{text: "Waiting for model"}]};
  update();
  const desk = $("#merge .desk");
  desk.style.maxHeight = "360px";
  desk.scrollTop = desk.scrollHeight;
  const stop = $("#stopMerge").getBoundingClientRect();
  check(desk.scrollTop > 0 && $("#mergeStatus").textContent.includes("Waiting for model") &&
    document.elementFromPoint(stop.x + stop.width / 2, stop.y + stop.height / 2) === $("#stopMerge"),
    "Merge status and Stop stay in reach at the bottom of a long change");
  desk.style.maxHeight = "";
  state.workspace = "/home/developer/source";
  state.approval = {id: "file", turn: 8, path: "a", added: 1, removed: 1, diff: "@@ -1 +1 @@\n-old\n+new"};
  update();
  check(mergeApproval(state).mergeWorkspace === "Local · " + state.workspace && !$("#mergeSkipWarning").hidden,
    "Series skip warns of discarded drafts and local approvals identify the workspace");
  state.host = "build-host";
  showProposal(mergeApproval({...state, merge: undefined}), () => {});
  approvalControls(true, false);
  check($("#editWorkspace").textContent === "SSH · build-host · " + state.workspace &&
    $("#editPath").textContent === "a" && $("#approvalInfo").textContent.includes("Rejecting discards"),
    "Remote approval identifies its file, host, workspace and series consequences on an incremental poll");
  $("#hideEdit").click();
  $("#mergeItems button:last-child").click();
  $("#mergePending").click();
  check($("#approval").open && $("#editPath").textContent === "a",
    "A minimized approval stays bound to its own file while browsing other changes");
  showProposal(null);
  state.active = state.approval = null;
  state.mergeRevision++;
  const rail = $("#merge .rail");
  rail.style.maxHeight = "120px";
  rail.scrollTop = rail.scrollHeight;
  check(rail.scrollTop > 0, "Saved plan list can scroll");
  state.merge = {id: "active", title: "Active merge", instructions: "Keep <b>these</b> notes.", mode: "active", items: [{...item, status: "saved",
    kind: "conflict", working: "<<<<<<< HEAD", current: "resolved", changedSinceSave: true}]};
  update();
  check(rail.scrollTop === 0 && $("#mergeIdentity p").textContent.includes(state.merge.instructions) && !$("#mergeIdentity b"),
    "Opening another plan reveals its first change and displays original instructions as text");
  rail.style.maxHeight = "";
  state.mergeResult = {id: 9, task: "open", error: "Plan unavailable."};
  update();
  check($("#reopenMerge").hidden, "A failed open never offers to reopen the previous plan");
  check($("#mergeEvidence").textContent.includes("Working file at analysis") &&
    $("#mergeEvidence").textContent.includes("Last destination excerpt") &&
    $("#mergeEvidence").textContent.includes("resolved") && $("#mergeSummary").textContent.includes("Changed since save"),
    "Saved conflicts distinguish earlier markers and the latest snapshot without claiming live Git status");

  const followup = $("#mergeQuestion");
  const answered = {...item, question: "Why?", answer: "Earlier answer"};
  state.merge = {id: "repeat", title: "Repeated questions", items: [answered, {...item, path: "b"}]};
  state.mergeRevision++;
  update();
  followup.value = " Why? ";
  followup.dispatchEvent(new Event("input"));
  $("#mergeItems button:last-child").click();
  $("#mergeItems button").click();
  check(followup.value === " Why? ", "An earlier answer cannot clear an unsent repeat question on navigation");
  acceptedId = 10;
  $("#askMerge").click();
  state.mergeResult = {id: 11, task: "ask"};
  state.merge.items = [{...answered, answer: "Another tab's answer"}, state.merge.items[1]];
  state.mergeRevision++;
  update();
  check(followup.value === " Why? ", "Another tab's matching answer cannot clear a failed question");
  acceptedId = 12;
  $("#askMerge").click();
  followup.value = "Why again?";
  followup.dispatchEvent(new Event("input"));
  state.mergeResult = {id: 12, task: "ask"};
  update();
  check(followup.value === "Why again?", "A successful question preserves later edits");
  acceptedId = 13;
  $("#askMerge").click();
  state.mergeResult = {id: 13, task: "ask"};
  state.merge.items = [{...answered, question: "[redacted]"}, state.merge.items[1]];
  state.mergeRevision++;
  update();
  check(!followup.value && $("#askMerge").disabled, "A matching success clears the question even after redaction");
}

// Press on one job, then release on the next after a poll refreshes the same button.
function workflowCancellation() {
  const screens = [
    ["review", "#stopReview", reviewPage, reviewControls],
    ["merge", "#stopMerge", (data, _, submit) => mergePage(data, submit), mergeControls],
    ["port", "#pausePort", portPage, portControls]
  ];
  for (const [action, selector, page, controls] of screens) {
    const button = $(selector);
    const sent = [];
    const submit = (path, body) => sent.push({path, id: body.id});
    function render(id) {
      const active = {id, action, events: [], cancellable: true, startedAt: Date.now()};
      const data = {active, workspace: ".", commands: [], migrations: []};
      page(data, null, submit);
      controls(data, false);
    }
    const keyAllowed = (type, key, repeat = false) =>
      button.dispatchEvent(new KeyboardEvent(type, {key, repeat, cancelable: true}));
    render(49);
    keyAllowed("keydown", " ");
    render(50);
    check(!keyAllowed("keydown", " ", true) && !keyAllowed("keyup", " "),
      "Held Space cannot cancel a new " + action + " job");
    check(keyAllowed("keydown", "Enter") && !keyAllowed("keydown", "Enter", true),
      "Enter activates only once per press for " + action);
    keyAllowed("keydown", " ");
    render(50);
    check(keyAllowed("keyup", " "), "Polling preserves Space on the same " + action + " job");
    button.dispatchEvent(new PointerEvent("pointerdown"));
    render(51);
    button.dispatchEvent(new MouseEvent("click", {detail: 1}));
    check(!sent.length, "A stale click cannot cancel a new " + action + " job");
    button.click(); // Keyboard activation has no preceding pointerdown.
    check(sent.length === 1 && sent[0].path === "cancel" && sent[0].id === 51,
      "Keyboard activation cancels the current " + action + " job");
    if (action === "port") check(document.activeElement === $("#portTitle"), "Pause focuses the migration title");
    button.dispatchEvent(new PointerEvent("pointerdown"));
    render(51);
    button.dispatchEvent(new MouseEvent("click", {detail: 1}));
    check(sent.length === 2 && sent[1].id === 51, "Polling preserves a click on the same " + action + " job");
  }
}

try {
  await sessions();
  await reviews();
  exportsAndFormatting();
  migration();
  merge();
  workflowCancellation();
  document.title = "Passed " + results.length + " browser checks";
} catch (error) {
  document.title = "Browser checks failed";
  results.push("FAIL  " + error.message, error.stack);
} finally {
  const output = document.createElement("pre");
  output.textContent = [document.title, ...results].join("\n");
  finished = true;
  for (const child of document.body.children) child.hidden = true;
  document.body.prepend(output);
}
