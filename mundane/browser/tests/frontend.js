// Run the production modules and markup in a real browser without a model or workspace.
import { serialize } from "/conversation.js";
import { portControls, portPage } from "/port.js";
import { mergeApproval, mergeControls, mergePage } from "/merge.js";
import { format } from "/format.js";
import { clearReviewRequest, reviewPage, reviewControls, reviewText } from "/review.js";
import { approvalControls, permissions, showProposal, writeReceipts, recentWork } from "/approval.js";
import { liveControls, openChats } from "/live.js";

const $ = selector => document.querySelector(selector);
const pageButtons = [...document.querySelectorAll("button")];
const results = [];
let finished = false;
function check(value, label) {
  if (!value) throw Error(label);
  results.push("PASS  " + label);
}

function description(control) {
  return control.getAttribute("aria-describedby").split(" ").map(id => document.getElementById(id).textContent).join(" ");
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

async function commandApprovals() {
  const sent = [];
  function render(id) {
    showProposal({id, turn: 1, name: id, command: {argv: ["echo", id], timeout_seconds: 30, output_limit: 1024},
      destination: "Worker /workspace", directory: "src"},
      (path, body) => sent.push({path, ...body}));
    approvalControls(true, false);
  }
  const approve = $("#approveEdit");
  const keyAllowed = (type, key, repeat = false) =>
    approve.dispatchEvent(new KeyboardEvent(type, {key, repeat, cancelable: true}));
  render("first");
  keyAllowed("keydown", " ");
  render("replacement");
  check(!keyAllowed("keyup", " "), "Releasing Space cannot approve a replacement command");
  check(keyAllowed("keydown", "Enter") && !keyAllowed("keydown", "Enter", true),
    "Enter activates a command decision only once per press");
  keyAllowed("keydown", " ");
  render("replacement");
  check(keyAllowed("keyup", " "), "Polling preserves Space on the same command");

  const pointer = (type, pointerId) => approve.dispatchEvent(new PointerEvent(type, {pointerId, detail: 1}));
  pointer("pointerdown", 1);
  render("next");
  pointer("pointerdown", 2);
  pointer("click", 1);
  check(!sent.length, "An earlier pointer cannot borrow another press to approve a new command");
  pointer("pointercancel", 1);
  pointer("click", 2);
  check(sent.shift()?.id === "next", "Cancelling another pointer preserves the current approval press");
  await until(() => !approve.disabled);

  for (const button of [approve, $("#rejectEdit"), $("#stopEdit")]) {
    const id = button.id;
    render("previous-" + id);
    button.dispatchEvent(new PointerEvent("pointerdown"));
    render(id);
    button.dispatchEvent(new MouseEvent("click", {detail: 1}));
    check(!sent.length, "A stale click cannot act on a replacement command via " + id);
    button.dispatchEvent(new PointerEvent("pointerdown"));
    render(id);
    button.dispatchEvent(new MouseEvent("click", {detail: 1}));
    await until(() => sent.length);
    const reply = sent.shift();
    check(id === "stopEdit" ? reply.path === "cancel" && reply.id === 1 :
      reply.path === "approval" && reply.id === id && reply.turn === 1 && reply.approved === (button === approve),
      "Polling preserves a click on the same command via " + id);
  }
  showProposal(null);
}

function checkCompactThemes(frame) {
  frame.style.cssText = "position: fixed; width: 480px; height: 340px";
  frame.hidden = false;
  const doc = frame.contentDocument;
  const find = selector => doc.querySelector(selector);
  if (find("#sessions").hidden) find("#toggleSessions").click();
  find("#artTheme").click();
  const selected = find("#artChoices [aria-pressed=true]");
  for (const control of [find("#closeArt"), selected]) {
    const box = control.getBoundingClientRect();
    check(control.contains(doc.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2)),
      "The short theme picker keeps the selected option and Close visible");
  }
  selected.dispatchEvent(new KeyboardEvent("keydown", {key: "Escape", bubbles: true}));
  check(!find("#sessions").hidden, "Escape in a dialog leaves the floating sessions panel open");
  find("#closeArt").click();
  doc.dispatchEvent(new KeyboardEvent("keydown", {key: "Escape"}));
  check(find("#sessions").hidden, "Escape outside a dialog closes the floating panel");
}

function checkCompactTools(frame) {
  frame.style.cssText = "position: fixed; width: 512px; height: 300px";
  frame.hidden = false;
  const doc = frame.contentDocument;
  const warning = doc.querySelector("#toolIssue");
  check(warning.offsetWidth && warning.textContent === "!" && !doc.querySelector("#toolBadge").offsetWidth,
    "A service warning stays visible when the tool count is hidden");
  doc.querySelector("#tools").click();
  const boxes = doc.querySelectorAll("#toolGroups [data-tool]");
  for (const box of [boxes[0], boxes[boxes.length - 1]]) {
    box.scrollIntoView({block: "center"});
    const rect = box.getBoundingClientRect();
    check(doc.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2) === box,
      "A short Tools dialog can scroll to " + box.dataset.tool);
  }
}

// Start the real app in a fresh document for each configuration. The frames
// share sessionStorage with this tab, just like reloading a saved page.
async function navigation(state) {
  localStorage.setItem("illustrationTheme", "unknown");
  const markup = document.documentElement.cloneNode(true);
  markup.querySelector("script").remove();
  const off = {withReview: false, withMerge: false, withPort: false};
  for (const [page, flags, secondary, blocked] of [
    ["chat", {}, false, true],
    ["chat", {}], ["review", {withReview: true}], ["merge", {withMerge: true}],
    ["port", {withPort: true}], ["review", {withReview: true}, true]
  ]) {
    const frame = document.createElement("iframe");
    frame.hidden = true;
    frame.srcdoc = markup.outerHTML;
    const loaded = new Promise(resolve => { frame.onload = resolve; });
    document.body.append(frame);
    await loaded;
    const doc = frame.contentDocument;
    const find = selector => doc.querySelector(selector);
    let storageError;
    if (blocked) {
      Object.defineProperty(frame.contentWindow, "localStorage", {
        get() { throw new DOMException("Storage blocked", "SecurityError"); }
      });
      frame.contentWindow.addEventListener("error", event => { storageError = event.error; });
    }
    const primary = {...state, ...off, ...flags, chatId: "first", primaryChat: true, count: 0, start: 0,
      illustrationTheme: "tech"};
    const other = {...primary, ...off, chatId: "second", primaryChat: false};
    sessionStorage.setItem("chat", secondary ? "second" : "first");
    sessionStorage.setItem("page", secondary || page === "chat" ? "review" : "chat");
    frame.contentWindow.fetch = async (url, options) => Response.json(url === "/api/chats" ?
      {...off, ...flags, primary: "first", chats: [{id: "first"}, {id: "second"}], limit: 2} :
      options.headers["X-Mundane-Chat"] === "second" ? other : primary);
    const script = doc.createElement("script");
    script.type = "module";
    script.src = "/app.js";
    doc.head.append(script);
    await until(() => !find("form textarea").disabled && find("#chatTab").getAttribute("aria-pressed") === "true");
    const tabs = [...doc.querySelectorAll("#switch button:not([hidden])")].map(button => button.id);
    check(find("#switch").hidden === (page === "chat") && !find("#layout").hidden &&
      tabs.join() === (page === "chat" ? "chatTab" : "chatTab," + page + "Tab"),
      (secondary ? "Reloaded secondary chat" : "Chat") + " shows only configured navigation for " + page);
    if (page === "chat" || secondary) {
      check(!find("#compare").onclick && !find("#compareHelp").textContent && !find("#reloadPorts").onclick &&
        !find("#mergeScope").textContent && sessionStorage.getItem("page") === "chat",
        "A stale page cannot initialize unavailable workflows");
    }
    if (blocked) {
      check(find("#artChoices [aria-pressed=true]").value === "tech" &&
        find("#artChoices").children.length === 5, "Chat starts with the configured theme when storage is blocked");
      find("#artTheme").click();
      find("#artChoices [value=office]").click();
      check(!storageError && find("#welcomeScene").src.includes("/office.svg#welcomeScene"),
        "A blocked preference write still changes the theme in this tab");
      checkCompactThemes(frame);
    } else if (page === "chat") {
      check([...doc.querySelectorAll("#artChoices button")].map(button => button.textContent).join() ===
        "Animals,Nature,Naval,Tech,The Office", "Illustration themes appear alphabetically by display name");
      check(find("#artChoices [aria-pressed=true]").value === "tech" &&
        find("#welcomeScene").src.includes("/tech.svg#welcomeScene"),
        "Unknown saved choices fall back to the configured illustration theme");
      find("#artTheme").click();
      find("#artChoices [value=animals]").click();
      frame.contentWindow.dispatchEvent(new StorageEvent("storage", {key: "illustrationTheme", newValue: "tech"}));
      check(find("#artChoices [aria-pressed=true]").value === "animals",
        "A delayed storage event cannot undo a newer selection");
      checkCompactTools(frame);
    } else {
      check(find("#welcomeScene").src.includes("/animals.svg#welcomeScene"),
        "A fresh document restores the illustration theme");
      find("#" + page + "Tab").click();
      await until(() => !find("#" + page).hidden && !find("#chatTab").disabled);
      check(find("#" + page + "Scene").src.includes("/animals.svg#" + page + "Scene"),
        "The first visit to " + page + " uses the selected theme");
      check(find("#layout").hidden && sessionStorage.getItem("chat") === "first", page + " opens on the primary chat");
    }
    frame.remove();
  }
  sessionStorage.removeItem("chat");
  sessionStorage.removeItem("page");
  localStorage.removeItem("illustrationTheme");
}

async function illustrationThemes() {
  const counts = {welcomeScene: 5, reviewScene: 3, mergeScene: 2, portScene: 1};
  const expected = Object.entries(counts).flatMap(([id, size]) =>
    Array.from({length: size}, (_, i) => id + (i + 1)));
  for (const theme of ["nature", "animals", "tech", "office"]) {
    const response = await fetch("/" + theme + ".svg");
    const svg = new DOMParser().parseFromString(await response.text(), "image/svg+xml");
    const views = expected.map(id => svg.getElementById(id));
    check(views.every(view => view?.localName === "view") &&
      new Set(views.map(view => view.getAttribute("viewBox"))).size === expected.length,
      theme + " has a distinct SVG view for every workflow illustration");
  }
}

async function sessions() {
  const state = {
    name: "Fixture", workspace: ".", roots: ["."], writable: [], policy: "disabled",
    setupWarnings: ["Using the local workspace. Pass --worker for the remote workspace.", "Check <test>."],
    sessionRoot: "C:\\Chat data\\sessions\\",
    tools: ["read_file", "edit_file"], availableTools: ["read_file", "edit_file", "lint", "format", "suite"], writeTools: ["edit_file"],
    descriptions: {read_file: "Read a file", edit_file: "Edit a file", lint: "Check style", format: "Fix style", suite: "Run tests"},
    configuredPolicy: "never", commandHost: "Local", commandDirectory: "/project",
    chatCommands: {lint: {permission: "allow"}, format: {permission: "allow", writes: true}, suite: {permission: "ask"}},
    unavailableCommands: {compile: "Select the trusted workspace."},
    services: {jira: {tools: [], status: "unchecked"}, gitlab: {tools: [], status: "missing"}},
    sessions: [], model: "Offline", defaultModel: "Offline", primaryRevision: 0,
    withReview: true, withPort: true, withMerge: true, commands: {build: {permission: "ask"}}, baseline: ["build"], migrations: [],
    translator: "Helper", defaultTranslator: "Helper", delegated: true, canDelegate: true, window: 1000, used: 0,
    revision: 0, conversation: 0, turns: [], pageSize: 24, activity: null
  };
  await navigation(state);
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
  check($("#artChoices [aria-pressed=true]").value === "office" &&
    $("#welcomeScene").src.includes("/office.svg#welcomeScene"),
    "The Office is the default without a configured theme or saved choice");
  // Exercise the individual Naval files in the rotation checks below.
  $("#artTheme").click();
  $("#artChoices [value=naval]").click();
  const warnings = $("#setupWarnings");
  check(warnings.open && !warnings.hidden && warnings.textContent.includes("--worker") &&
    warnings.textContent.includes("<test>") && !warnings.querySelector("test"),
    "Startup warnings are visible as plain text without blocking chat");
  warnings.querySelector("summary").click();
  check(!warnings.open && $("#notice").hidden, "Collapse startup warnings independently of live notices");
  const banner = $("#uncertain"), close = $("#dismissUncertain");
  state.uncertain = "sample.py";
  state.uncertainId = 1;
  state.revision++;
  await until(() => !banner.hidden);
  const beforeDismiss = $("#layout").clientHeight;
  close.click();
  check(banner.hidden && $("#layout").clientHeight > beforeDismiss && state.uncertain === "sample.py",
    "Dismiss recovers transcript space without clearing remote write uncertainty");
  state.used = 100;
  state.revision++;
  await until(() => $("#percent").textContent === "10%");
  check(banner.hidden, "An unrelated update keeps the warning dismissed");
  state.uncertainId++;
  state.revision++;
  await until(() => !banner.hidden);
  check(banner.textContent.includes("sample.py"), "A new unknown save at the same path restores its warning");
  state.uncertain = null;
  state.used = 0;
  state.revision++;
  await until(() => banner.hidden);
  const warnsBeforeLeaving = () => !window.dispatchEvent(new Event("beforeunload", {cancelable: true}));
  check(!warnsBeforeLeaving(), "An empty composer needs no unload warning");
  permissions({...state, writable: ["."], policy: "never"});
  check($("#draftScope") && $("#composerHint").textContent.includes("Automatic writes"),
    "Automatic write warnings preserve the unsent draft indicator");
  const explainsCommands = text => text.includes("read and change files") && text.includes("outside file grants") &&
    text.includes("to the model");
  permissions({...state, roots: [], tools: []});
  check($("#policy").textContent === "No file access" && $("#writable").textContent.includes("No file access"),
    "A model-only workspace does not promise file reads");
  permissions({...state, roots: [], tools: ["suite"]});
  check($("#policy").textContent === "Ask before running" && $("#roots").textContent.includes("No readable roots") &&
    $("#rootCount").textContent === "0" && !$("#commandAccess").hidden && explainsCommands($("#commandAccess").textContent),
    "A worker without file grants still discloses project commands");
  const command = {argv: ["echo", "<tag>", "second\nline"], writes: true, timeout_seconds: 79, output_limit: 512};
  const preview = {id: "cmd", turn: 1, name: "format", command, destination: "Worker /workspace", directory: "src"};
  let reply, guidance;
  $("#diff").addEventListener("focus", () => { guidance = $("#approvalInfo").textContent; }, {once: true});
  showProposal(preview, (path, body) => { reply = body; });
  check(guidance?.includes("Approval applies once") && explainsCommands(guidance),
    "Command access and output guidance are available at initial focus");
  approvalControls(true, false);
  check($("#approval").open && $("#editPath").textContent.includes("/workspace") &&
    $("#approval").getAttribute("aria-describedby").split(" ").includes("editType") &&
    ["src", "79 s", "512 bytes", "Rewrites source files"].every(v => $("#editType").textContent.includes(v)) &&
    $("#diff pre").textContent === JSON.stringify(command.argv) && $("#approvalTitle").textContent.includes("format") &&
    !$("#diff tag") && !$("#approval .diffModes button") && $("#approveEdit").textContent.includes("Run once"),
    "Preview exact worker command as plain text, with target and directory");
  $("#hideEdit").click();
  $("#reviewEdit").click();
  $("#approveEdit").click();
  await until(() => reply);
  check(reply.id === "cmd" && reply.turn === 1 && reply.approved && !reply.command,
    "A reopened command approval sends just the decision and proposal identity");
  showProposal(null);
  permissions(state);
  const scene = () => $("#welcome img").src;
  const scenes = new Set([scene()]);
  input.value = "private draft";
  input.dispatchEvent(new Event("input"));
  check(warnsBeforeLeaving(), "Leaving a tab with a draft requests a browser warning");
  $(".suggestions button").click();
  check($("#dialog").open && input.value === "private draft", "A starter asks before replacing a draft");
  $("#dismiss").click();
  check(!$("#draftScope").hidden && input.value === "private draft", "Cancel keeps the draft and its scope visible");
  $("#send svg").dispatchEvent(new PointerEvent("pointerdown"));
  $("#newChat").dispatchEvent(new KeyboardEvent("keydown", {key: " "}));
  switchChat(); // Another tab switched the shared conversation.
  await until(() => !$("#draftRecovery").hidden);
  check(!$("#newChat").dispatchEvent(new KeyboardEvent("keyup", {key: " ", cancelable: true})),
    "New chat cannot clear a replacement conversation");
  check(warnsBeforeLeaving(), "A set-aside draft still needs a warning");
  check(!input.value && $("#send").disabled, "A remote switch cannot send the old draft in the new chat");
  scenes.add(scene());
  input.value = "new text";
  input.dispatchEvent(new Event("input"));
  check(!$("#send").dispatchEvent(new MouseEvent("click", {detail: 1, cancelable: true})) && !sent,
    "A send press on the icon cannot submit a replacement conversation's draft");
  check($("#restoreDraft").disabled, "Restoring cannot overwrite newer text");
  input.value = "";
  input.dispatchEvent(new Event("input"));
  $("#restoreDraft").click();
  check(input.value === "private draft" && $("#draftRecovery").hidden, "Recover a draft from another conversation");
  $(".suggestions button").click();
  $("#confirm").click();
  check(input.value.startsWith("Give me a tour") && document.activeElement === input, "Confirm replaces the draft without sending");
  for (let i = 0; i < 3; i++) {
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
  check(scenes.size === 5 && [...scenes].some(url => url.endsWith("/charting.svg")),
    "Each of the five Chat illustrations appears once per cycle");
  switchChat();
  state.turns.push({retained: ["First", "Second"], question: null, answer: "Recap\n".repeat(150), writes: []});
  for (let i = 1; i <= 24; i++) state.turns.push({question: String(i), answer: "Done", writes: []});
  const sentAt = Date.UTC(2026, 1, 8, 18, 12), receivedAt = sentAt + 45000;
  Object.assign(state.turns[1], {sentAt, receivedAt, model: "previous-model"});
  $("#refreshList").click();
  await until(() => $("#range").textContent === "2–25 of 25");
  check($("#events").textContent === "Session loaded", "Loaded sessions have no live activity");
  check($("#transcript .byline .replyModel")?.textContent === "previous-model" &&
    document.querySelectorAll("#transcript .replyModel").length === 1,
    "Show the recorded model beside Mundane without guessing the model of older replies");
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
  name.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", repeat: true}));
  check($("#dialog").open && !name.readOnly, "Holding Enter on Save cannot confirm the suggested name");
  name.value = "stock-boundary";
  $("#confirm").click();
  check($("#dialog").open, "Save keeps the name dialog open while the server checks");
  await until(() => !$("#nameError").hidden);
  check($("#dialog").open && document.activeElement === name && name.value === "stock-boundary" &&
    $("#nameError").textContent.includes("already in use"), "Duplicate name feedback stays inline and focuses the attempted name");
  name.value = "other";
  name.dispatchEvent(new Event("input"));
  $("#save").dispatchEvent(new KeyboardEvent("keydown", {key: " "}));
  $("#confirm").click();
  await until(() => !$("#dialog").open && $("#chatName").textContent === "other");
  check(!$("#save").dispatchEvent(new KeyboardEvent("keyup", {key: " ", cancelable: true})),
    "A press to name a chat cannot turn into a direct save");
  check($("#chatName").title.endsWith(state.sessionRoot + state.selected) &&
    $("#sessionList .current .openChat").title.endsWith(state.sessionRoot + state.selected),
    "Saving updates the chat title and sidebar with the session folder");
  check($("#copyFolder").getAttribute("aria-label") === "Copy session folder path",
    "Saving changes the copy action to the session folder");
  await copyFolder(state.sessionRoot + state.selected);
  await copyFolder(state.sessionRoot + state.selected, true);
  check($("#savedState").textContent === "Chat saved" && !$("#draftScope").hidden && input.value === "another draft",
    "Saving under a corrected name keeps the draft separate from saved history");
  state.agents = {enabled: false, cleanupPending: true};
  state.revision++;
  await until(() => !$("#agentCleanup").hidden);
  check(!$("#save").disabled, "A clean kept chat can retry deferred private file cleanup with Save");
  state.agents = {enabled: false, unverified: true, saveBlocked: true, toggleBlocked: true};
  state.revision++;
  await until(() => $("#savedState").textContent === "Check save");
  check(!$("#save").disabled && !$("#sessionList .current .openChat").disabled,
    "An uncertain publication enables Save and Reload even in a clean kept chat");
  $("#sessionList .current .openChat").click();
  check($("#dialog").open && input.value === "another draft", "Reload protects the unsent draft");
  $("#dismiss").click();
  delete state.agents;
  state.revision++;
  await until(() => $("#agentCleanup").hidden && $("#savedState").textContent === "Chat saved");
  check($("#save").disabled, "After deferred cleanup a clean kept chat no longer needs Save");
  check($("#save").getAttribute("aria-label") === "Save" && $("#save").title === "Save conversation",
    "The save icon names its action for screen readers and on hover");
  state.sessions.at(-1).kept = false;
  state.days = 0;
  state.revision++;
  $("#refreshList").click();
  await until(() => $("#savedState").textContent === "Keep to autosave");
  check($("#save").getAttribute("aria-label") === "Keep" && $("#save").title === "Keep conversation",
    "The save icon offers to keep an unkept chat with history off");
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
  check(!spaceAcross($("#discoverModels"), () => $("#modelRoles [data-role=translator]").click()),
    "A held discovery request cannot switch model roles");
  $("#discoverModels").focus();
  $("#discoverModels").click();
  await until(() => $("#modelList td button"));
  check(document.activeElement === $("#discoverModels"), "Model discovery restores keyboard focus");
  $("#modelList td button").click();
  $("#modelName").dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", repeat: true}));
  check($("#nativeMode").disabled && $("#translatedMode").disabled && $("#modeInfo").textContent.includes("Use model"),
    "Resolve an unapplied translator ID before switching modes");
  check($("#modelName").value === "translator-choice" && state.translator === "Helper",
    "Catalog selection previews the translator before applying");
  $("#applyModel").focus();
  $("#send").dispatchEvent(new KeyboardEvent("keydown", {key: " "}));
  $("#applyModel").click();
  await until(() => $("#model").textContent === "Translated · Offline + translator-choice");
  check(!$("#send").dispatchEvent(new KeyboardEvent("keyup", {key: " ", cancelable: true})),
    "A held Send cannot follow a change of translator");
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
  const toolCount = $("#toolBadge").textContent;
  state.services.gitlab.status = "verified";
  state.revision++;
  await until(() => $("#gitlab-status").textContent === "Connected");
  check(!$("#toolIssue").offsetWidth, "The Tools warning clears when no service has an issue");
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
  check($("#toolIssue").offsetWidth && $("#toolBadge").textContent === toolCount,
    "A failed check shows a warning even when the tool count stays the same");
  check(!$("#toolGroups certificate") &&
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
  check(!spaceAcross($("#enableTools"), () => filterTools("read_file")),
    "A held bulk tool action cannot affect a different set of tools");
  check($("#enableTools").textContent === "Enable 1 shown", "Bulk scope identifies the number of matches");
  $("#enableTools").click();
  await until(() => $("#toolBadge").textContent === "1" && !$("#disableTools").disabled);
  check(state.policy === "disabled" && !state.tools.includes("edit_file"), "Hidden writers stay disabled");
  $("#disableTools").click();
  await until(() => $("#toolBadge").textContent === "0" && !$("#enableTools").disabled);
  filterTools("");
  $("#enableTools").click();
  check($("#writerDialog").open && ["edit_file", "lint", "format", "/project", "Rewrites source"].every(
    v => $("#writerInfo").textContent.includes(v)) && !$("#writerInfo").textContent.includes("suite"),
    "Name all automatic writers and commands before bulk activation");
  check(["Project commands", "Check style", "Asks each time", "Runs immediately", "Rewrites source files",
    "Unavailable project commands", "Select the trusted workspace."].every(v => $("#toolGroups").textContent.includes(v)) &&
    !$("#toolGroups [data-tool=compile]"), "Display per-command permissions and separate unavailable commands");
  const formatHelp = description($("#toolGroups [data-tool=format]"));
  check(["Fix style", "/project", "Runs immediately", "Rewrites source files", "outside file grants"].every(
    text => formatHelp.includes(text)), "Command toggles announce scope, description, permission and rewrite intent");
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
  check($("#policy").textContent === "File tools read only" && !$(".hint").classList.contains("automatic"),
    "Disabling the last write tool restores read-only indicators");
  const lint = $("#toolGroups [data-tool=lint]");
  lint.click();
  check($("#writerDialog").open && explainsCommands($("#writerInfo").textContent),
    "Enabling automatic commands explains worker access and output sharing");
  $("#allowWriters").click();
  await until(() => $("#policy").textContent === "1 automatic" && !lint.disabled);
  check(!$("#commandAccess").hidden && explainsCommands($("#commandAccess").textContent) &&
    explainsCommands($("#composerHint").textContent), "Command access is visible with read-only file tools");
  $("#toolGroups [data-tool=suite]").click();
  await until(() => $("#policy").textContent === "1 automatic · 1 ask" && !lint.disabled);
  check($("#composerHint").textContent.includes("lint") && !$("#composerHint").textContent.includes("suite"),
    "The composer identifies only the enabled immediate commands");
  $("#disableTools").click();
  await until(() => $("#policy").textContent === "File tools read only");
  check($("#commandAccess").hidden && !$("#composerHint").textContent.includes("outside file grants") &&
    $("#roots").textContent === ".", "Disabling commands clears command guidance and retains file roots");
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
  state.model = "Other";
  state.revision++;
  $("#refreshList").click();
  await until(() => !$("#allowImages").hidden && !$("#allowImages").disabled);
  $("#allowImages").dispatchEvent(new PointerEvent("pointerdown"));
  state.primaryVision = "No";
  state.revision++;
  await until(() => $("#imageHint").textContent.includes("no vision"));
  $("#allowImages").dispatchEvent(new MouseEvent("click", {detail: 1}));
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
  check($("#port").hidden && input.value === "Chat draft" && $("#policy").textContent === "File tools read only" &&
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
  const other = {...main, chatId: "second", primaryChat: false, withReview: false, withMerge: false, withPort: false, model: "Other model",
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
      return Response.json({primary: main.chatId, limit: 3, withReview: true, withMerge: true, withPort: true, mode, parallelLimit,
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
      return Response.json({...active, start: 0, count: active.turns.length, reset: Boolean(active.reset)});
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
  for (const [id, button] of [[43, $("#stopJob")], [44, $("#stopChat")]]) {
    other.active = {...pending, id, question: "Waiting my turn", queued: true, position: 1};
    other.revision++;
    await until(() => $("#pending") && !$("#backgroundJob").hidden);
    check($("#pending").textContent.includes("Queued") && $("#jobStatus").textContent.includes("position 1") &&
      $("#stopChat").title.includes("Cancel queued"), "A waiting chat shows its place and cancellation action");
    button.focus();
    check(document.activeElement === button, button.id + " accepts keyboard focus");
    button.click();
    await until(() => stopped === "second" && !$("#pending") && !$("#newChat").disabled);
    check(document.activeElement === input, button.id + " returns focus to the composer after queue cancellation");
    check(main.active === pending, "Cancelling the queue entry leaves the running chat alone");
    stopped = null;
  }
  input.value = "Other draft";
  input.dispatchEvent(new Event("input"));
  $("#reviewTab").click();
  await until(() => !$("#review").hidden && !$("#chatTab").disabled);
  check($("#scope").textContent.endsWith(" · " + main.model) && input.value === "Chat draft",
    "Review uses the primary model and leaves the secondary draft in its chat");
  $("#chatTab").click();
  await until(() => !$("#layout").hidden && !$("#newChat").disabled);
  check(input.value === "Other draft", "Returning from review restores the originating secondary chat and its draft");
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
  await agentDialogs(main, input, pasteImage, chats);
}

async function agentDialogs(state, input, pasteImage, chats) {
  const original = window.fetch;
  const id = "#" + "a".repeat(32);
  const entry = {id, name: "Ada", profile: "explorer", owner: "lead", model: "Other", effort: "high", saved: true};
  const qa = {key: "qa", name: "Kim", profile: "opinion", instructions: "Question assumptions."};
  const agents = {enabled: false, toggleBlocked: true, generation: 0, exchanges: 2, entries: [entry], readers: ["read_file"],
    personalities: [qa, {...qa, key: "blank", instructions: ""}], models: [state.model, "Other"], max: 8};
  Object.assign(state, {agents, demo: false, dirty: false, tools: [...state.tools, "spawn_agent", "followup_agent"]});
  const active = {action: "chat", id: 81, question: "Question", events: [], writes: [], cancellable: true};
  const menu = $("#agentMenu");
  const apply = () => $("#agentActions .primary").click();
  const type = text => {
    input.value = text;
    input.dispatchEvent(new Event("input"));
  };
  let sent, direction, deferredDetail, disconnected = false, paused = "Restore the original model.";
  window.fetch = async (url, options) => {
    if (disconnected && url.startsWith("/api/state")) throw Error("Disconnected");
    if (!["/api/action", "/api/agent-detail", "/api/chat", "/api/input"].includes(url)) return original(url, options);
    const body = JSON.parse(options.body);
    if (url === "/api/chat" && !body.targets) {
      state.turns.push({question: body.question, answer: "Lead answer", writes: []});
      state.revision++;
      return Response.json({id: active.id}, {status: 202});
    }
    if (body.conversation !== state.conversation || options.headers["X-Mundane-Chat"] !== state.chatId) throw Error("Missing owner");
    if (url === "/api/agent-detail" && deferredDetail) return deferredDetail;
    if (url === "/api/agent-detail") return Response.json({instructions: "<b>Check</b>", report: "Report", allowed: ["read_file"],
      mode: "native", api: "ollama", paused});
    state.revision++;
    if (body.action === "agents") {
      agents.enabled = body.enabled;
      agents.generation++;
    } else if (body.action === "remove" && body.id === state.pendingInput?.id) {
      state.pendingInput = null;
    } else if (body.action === "steer") {
      direction = body;
      state.active = null;
    } else {
      sent = body;
      state.active = {...active, direct: true, requestId: sent.requestId};
      throw Error("Lost response after acceptance");
    }
    return Response.json({id: active.id}, {status: 202});
  };
  state.revision++;
  await until(() => !$("#agents").hidden);
  // Start the assignment recovery checks with an empty stack.
  if (!$("#draftRecovery").hidden) $("#discardDraft").click();
  $("#agents").click();
  check(menu.open && $("#agentCount").textContent.includes("1 of 8") && !$(".agentQuick"),
    "Disabled agents explain retained capacity and can be enabled without restarting");
  check($(".agentSetting button").disabled && !$("#send").disabled && $(".agentSetting").textContent.includes("Save the chat"),
    "An ordinary failed save can block enabling agents without blocking the lead");
  agents.toggleBlocked = false;
  state.revision++;
  await until(() => !$(".agentSetting button").disabled);
  check(menu.open, "A peer save unblocks Enable while the picker stays open");
  $("#dismissAgents").click();
  state.model = "SavedModel";
  agents.models = [state.model, "Other"];
  state.revision++;
  await until(() => $("#model").textContent.includes("SavedModel"));
  $("#agents").click();
  $(".agentSetting button").click();
  await until(() => !$("#agents").disabled && $("#agents").classList.contains("enabled"));
  $("#agents").click();
  $(".agentRow button").click();
  await until(() => $(".agentText"));
  check($(".agentText").textContent === "<b>Check</b>" && !$(".agentText b"), "Agent instructions are plain text");
  $("#agentActions button").click();
  check($(".agentRow input").disabled && $(".agentRow").textContent.includes(paused),
    "Back from Details immediately blocks a paused recipient without waiting for another revision");
  let resolveDetail;
  deferredDetail = new Promise(resolve => resolveDetail = resolve);
  $(".agentRow button").click();
  $("#agentActions button").click();
  resolveDetail(Response.json({error: "Restore original workspace."}, {status: 422}));
  await until(() => $(".agentRow")?.textContent.includes("Restore original workspace."));
  check($(".agentRow input").disabled, "A delayed scope error updates the visible roster after Back");
  deferredDetail = Response.json({error: "Agent unavailable."}, {status: 422});
  $(".agentRow button").click();
  await until(() => $("#agentBody").textContent.includes("Agent unavailable."));
  $("#agentActions button").click();
  check($(".agentRow input").disabled && $(".agentRow").textContent.includes("Agent unavailable."),
    "An unreadable checkpoint cannot be selected after Details");
  deferredDetail = undefined;
  $(".agentRow button").click();
  await until(() => $(".agentText"));
  $("#agentActions button:last-child").click();
  check($("#agentTitle").textContent.includes("Close Ada"), "A paused agent can still be closed");
  $("#dismissAgents").click();
  paused = "";
  state.model = "AvailableModel";
  agents.models = [state.model, "Other"];
  agents.generation++;
  state.revision++;
  await until(() => $("#model").textContent.includes("AvailableModel"));
  $("#agents").click();
  $(".agentQuick button:nth-child(2)").click();
  $(".agentQuick button").click();
  const recipientName = $(".agentField input");
  recipientName.value = "Kim\u00a0Tester";
  apply();
  check(recipientName.isConnected && recipientName.validationMessage.includes("ordinary spaces"),
    "The name field explains a pasted nonbreaking space before submission");
  recipientName.value = "opinion";
  apply();
  check(recipientName.isConnected && recipientName.validationMessage.includes("Quick opinion") && !sent,
    "A custom agent cannot duplicate a quick profile's default name");
  recipientName.value = "Kim Tester";
  apply();
  check($("#agentBody").textContent.includes("Kim Tester") && $("#agentBody").textContent.includes("both follow up"),
    "Correcting the name allows selection and the roster explains shared follow-ups");
  $(".agentRow:last-of-type button").click();
  $(".agentField textarea").value = "Keep this instruction.";
  $("#agentActions button").click();
  check($("#dialog").open && menu.open, "Back asks before losing edits to a personality");
  $("#dismiss").click();
  check($(".agentField textarea").value === "Keep this instruction.", "Cancelling Back preserves the edited text");
  apply();
  $("#dismissAgents").click();
  check($("#dialog").open && menu.open, "Dismissing a roster protects an unapplied custom recipient");
  $("#dismiss").click();
  menu.dispatchEvent(new Event("cancel", {cancelable: true}));
  check($("#dialog").open && menu.open, "Escape also protects an unapplied custom recipient");
  $("#confirm").click();
  check(!menu.open && $("#recipients").hidden, "Confirmed dismissal discards only the picker changes");
  for (const blocker of ["held message", "failed save"]) {
    $("#agents").click();
    $(".agentQuick button").click();
    $(".agentField input").value = "June";
    $(".agentField textarea").value = "Check edge cases.";
    if (blocker === "held message") {
      state.pendingInput = {kind: "queue", id: "held-edit", text: "Separate question", held: true, removable: true};
    } else agents.saveBlocked = agents.toggleBlocked = true;
    state.revision++;
    await until(() => $("#agentCount").textContent.includes("add to your draft"));
    apply();
    check($("#agentActions .primary").textContent === "Keep draft", "A " + blocker + " allows local edits to be kept");
    apply();
    check(!menu.open && $("#send").disabled && $(".agentChip").textContent.includes("June") && !sent,
      "Keeping a draft during a " + blocker + " cannot send it");
    if (state.pendingInput) $("#removeInput").click();
    else {
      agents.saveBlocked = agents.toggleBlocked = false;
      state.revision++;
    }
    await until(() => !$("#send").disabled);
    $(".editAgents").click();
    $(".agentRow:last-of-type button").click();
    check(input.value === "Separate draft" && $(".agentField input").value === "June" &&
      $(".agentField textarea").value === "Check edge cases.", "Resolving a " + blocker + " preserves the full assignment");
    $("#dismissAgents").click();
    $(".agentChip").click();
    $("#confirm").click();
  }
  agents.unverified = agents.saveBlocked = agents.toggleBlocked = true;
  state.revision++;
  await until(() => $("#composerHint").textContent.includes("Use Save"));
  $("#agents").click();
  check($("#send").disabled && $("#compact").disabled && !$("#save").disabled &&
    $(".agentSetting button").disabled && !$(".agentHeader button"),
    "An unverified first save allows checking Save and blocks sending, compacting, toggling and closing all agents");
  $(".agentRow button").click();
  await until(() => $(".agentText"));
  check($("#agentActions button:last-child").disabled && $("#agentBody").textContent.includes("Use Save"),
    "An unverified first save also blocks closing from Details and explains how to check it");
  $("#dismissAgents").click();
  agents.unverified = agents.saveBlocked = agents.toggleBlocked = false;
  state.revision++;
  await until(() => !$("#send").disabled);
  $("#agents").click();
  $(".agentRow button").click();
  await until(() => $(".agentText") && $("#agentSharing"));
  $("#agentSharing").value = "full";
  $("#agentSharing").onchange();
  apply();
  $(".agentQuick button").click();
  $(".agentField input").value = "Kim";
  $(".agentField textarea").value = "Question assumptions.";
  state.active = {...active, id: 79};
  state.revision++;
  await until(() => $("#agentCount").textContent.includes("add to your draft"));
  check(!$("#agentActions .primary").disabled, "A peer starting work leaves local edits available");
  state.active = null;
  state.revision++;
  await until(() => !$("#pending"));
  check(menu.open && $(".agentField textarea").value === "Question assumptions.",
    "The persona being edited survives a peer's turn");
  const profile = $("#agentProfile");
  profile.value = "explorer";
  profile.onchange();
  agents.readers = [];
  agents.generation++;
  state.revision++;
  await until(() => profile.options[1].disabled);
  check(profile.value === "explorer" && profile.options[1].text.includes("Enable a workspace reader") &&
    $("#agentActions .primary").disabled && $(".agentField textarea").value === "Question assumptions.",
    "A peer revoking readers pauses the selected Explorer without silently changing its profile or instructions");
  agents.readers = ["read_file"];
  agents.generation++;
  state.revision++;
  await until(() => !profile.options[1].disabled);
  check(!$("#agentActions .primary").disabled && profile.value === "explorer",
    "Restoring workspace access re-enables Explorer in the open editor");
  profile.value = "opinion";
  profile.onchange();
  const share = $("#agentSharing");
  share.value = "recent";
  share.onchange();
  state.model = "Updated";
  agents.models = [state.model, "Other"];
  agents.generation++;
  state.revision++;
  await until(() => $("#agentBody summary")?.textContent.includes("Updated"));
  check(share.value === "none" && $("#agentBody details select option").textContent.includes("Updated") &&
    $(".agentField textarea").value === "Question assumptions.", "An open editor refreshes model inheritance and preserves instructions");
  apply();
  check(!$("#agentBody").textContent.includes("+2 exchanges") && $("#agentBody").textContent.includes("Parent dialogue was reset"),
    "A peer change during editing resets sharing for the other recipients too");
  $(".agentSetting button").click();
  check($("#agentTitle").textContent.includes("Discard unapplied") && agents.enabled,
    "Disabling from the picker confirms loss of unapplied standing instructions");
  const discard = $("#agentActions .primary");
  disconnected = true;
  await until(() => $("#agents").disabled);
  discard.onclick();
  check(discard.disabled && menu.open && agents.enabled && $("#draftRecovery").hidden,
    "An offline confirmation cannot discard the selection or dispatch a change");
  disconnected = false;
  await until(() => !$("#agents").disabled);
  check(discard.isConnected && !discard.disabled, "Reconnecting re-enables the original confirmation");
  $("#agentActions button").click();
  $(".agentRow:last-of-type button").click();
  check($(".agentField textarea").value === "Question assumptions.", "Cancelling after reconnect keeps unapplied instructions");
  agents.enabled = false;
  agents.generation++;
  state.revision++;
  await until(() => $("#agentCount").textContent.includes("Agents off"));
  check(!$("#agentActions .primary").disabled && $(".agentField textarea").value === "Question assumptions.",
    "A peer disabling agents allows a personalized editor to finish locally");
  apply();
  check($("#agentActions .primary").textContent === "Keep draft", "A paused picker offers to keep unapplied rows");
  apply();
  check($("#send").disabled && document.querySelectorAll(".agentChip").length === 2,
    "Keeping recipients while disabled preserves the draft without sending");
  $(".editAgents").click();
  check($(".agentText").textContent === "Question assumptions." && !$(".agentField"),
    "A peer disabling agents leaves local instructions available to read");
  await checkCopy($("#agentBody .agentText + button"), "Question assumptions.");
  $("#dismissAgents").click();
  agents.enabled = true;
  agents.generation++;
  state.revision++;
  await until(() => $("#agents").classList.contains("enabled"));
  $("#agents").click();
  $(".agentRow:last-of-type button").click();
  $("#agentSharing").value = "recent";
  $("#agentSharing").onchange();
  apply();
  state.turns.push({question: "Peer", answer: "New exchange", writes: []});
  agents.exchanges++;
  state.revision++;
  await until(() => !$("#agentBody").textContent.includes("+1 exchange"));
  check($("#agentBody").textContent.includes("Parent dialogue was reset") && $(".agentRow:last-of-type").textContent.includes("Kim"),
    "A peer exchange while the roster is open cannot substitute a different recent exchange");
  $(".agentRow:last-of-type button").click();
  $("#agentSharing").value = "recent";
  $("#agentSharing").onchange();
  apply();
  $(".agentRow:last-of-type input").click();
  check($("#agentTitle").textContent.includes("Remove Kim"), "Discarding standing instructions needs confirmation");
  $("#agentActions button").click();
  apply();
  check(document.querySelectorAll(".agentChip").length === 2 && !sent && input.value === "Separate draft",
    "Applying a mixed group keeps the brief and sends nothing");
  state.model = "Replacement";
  agents.models = [state.model, "Other"];
  agents.generation++;
  state.revision++;
  await until(() => $("#send").disabled);
  $("#agents").click();
  check($("#agentBody").textContent.includes("Inherit Replacement"), "New agents follow the current model after review");
  check($("#agentBody").textContent.includes("Parent dialogue was reset") && !$("#agentBody").textContent.includes("+1 exchange"),
    "Reopening a stale selection resets sharing and explains how to choose it again");
  $(".agentRow:last-of-type button").click();
  const models = $("#agentBody details select");
  models.value = "Other";
  apply();
  apply();
  agents.models = [state.model];
  agents.generation++;
  state.revision++;
  await until(() => $("#send").disabled);
  $("#agents").click();
  check($("#agentActions .primary").disabled && $("#agentBody").textContent.includes("Model unavailable"),
    "Explicit agent model cannot silently change when it becomes unavailable");
  $(".agentRow:last-of-type button").click();
  const personality = $("#agentPersonality");
  const choose = key => {
    personality.value = key;
    personality.onchange();
  };
  $(".agentField textarea").value = "Unapplied ad hoc instructions";
  choose("blank");
  check($(".agentField textarea").readOnly && !$(".agentField textarea").value &&
    $(".agentField textarea").placeholder === "No standing instructions",
    "An empty personality does not preview the ad hoc example");
  choose("qa");
  check($(".agentField input").value === "Kim" && $(".agentField input").readOnly &&
    $("#agentProfile").disabled && $("#agentProfile").value === "opinion" &&
    $(".agentField textarea").readOnly && $(".agentField textarea").value === qa.instructions && !sent,
    "Choosing a personality previews the read-only role without submitting work");
  choose("");
  check(!$(".agentField textarea").readOnly && $(".agentField textarea").value === "Unapplied ad hoc instructions",
    "Returning to ad hoc restores the local draft");
  choose("qa");
  $("#agentBody details select").value = "";
  $("#agentSharing").value = "recent";
  $("#agentSharing").onchange();
  apply();
  apply();
  pasteImage();
  check($("#send").disabled && $("#thumbnails img"), "Recipient and image conflict preserves both until resolved");
  $("#thumbnails button").click();
  state.active = {...active, id: 80, steerRound: 1};
  state.revision++;
  await until(() => $("#pending") && $("#send").disabled);
  $("form").requestSubmit();
  check(!$("#inputChoice").open && !sent, "A draft addressed to agents cannot become a queued lead question");
  state.active = null;
  state.revision++;
  await until(() => !$("#send").disabled);
  $("#send").click();
  await until(() => !input.value && $("#pending") && $("#recipients").hidden);
  check(sent.targets[0].id === id && !sent.targets[0].name && sent.targets[0].context === "none" && sent.targets[1].context_turns === 1 &&
    sent.targets[1].model === "" && sent.targets[1].personality === "qa" &&
    ["name", "profile", "instructions"].every(field => !(field in sent.targets[1])) && Boolean(sent.requestId),
    "A matching job reconciles a lost acknowledgement and the preset sends only its key and assignment options");
  type("Lead follow-up");
  $("#send").click();
  check($("#inputChoice").open && $("#steerInput").hidden && !$("#queueInput").disabled,
    "Direct assignments accept a queued lead question without steering");
  $("#cancelInput").click();
  type("");
  state.agentReceipts = [{id: active.id, requestId: sent.requestId, success: true, failed: [1]}];
  state.turns.push({question: sent.question, answer: "Combined", direct: true, writes: [], agentReports: [
    {...entry, status: "completed", report: "Answer"}, {name: "Kim", profile: "opinion", status: "failed", report: "Busy"}]});
  state.active = null;
  state.historyBudget = 700;
  state.used = 710;
  state.revision++;
  await until(() => !$("#agentRetry").hidden && !$("#selectFailed").disabled);
  $("#historyWarning button").click();
  check(!$("#historyWarning").hidden && $("#dialog").open && $("#dialogTitle").textContent.includes("Compact"),
    "Over-budget direct reports offer compaction only with confirmation");
  $("#dismiss").click();
  state.used = 700;
  state.model = "New lead";
  agents.models = [state.model];
  agents.generation++;
  state.revision++;
  await until(() => $("#model").textContent.includes("New lead"));
  check($("#historyWarning").hidden && !$("#agentRetry").hidden && $("#agentRetry").textContent.includes("Settings changed"),
    "Changing models preserves failed recipients for review and the budget notice clears at the limit");
  $("#selectFailed").click();
  check($(".agentReports").textContent.includes("1 of 2") && $(".agentReports").textContent.includes("Busy") &&
    $(".agentChip").textContent.includes("Kim") && !$("#recipients").textContent.includes("exchange") && !input.value,
    "Host outcomes survive partial failure and retry selects only the failed agent without shared dialogue");
  type("Retry");
  check($("#send").disabled && $("#composerHint").textContent.includes("Review recipients"),
    "A retry after a model change requires deliberate review");
  agents.personalities = [];
  state.revision++;
  $("#agents").click();
  await until(() => $("#agentBody").textContent.includes("Personality unavailable"));
  check($("#agentActions .primary").disabled, "A retry cannot send a removed personality");
  $(".agentRow:last-of-type button").click();
  check($("#agentPersonality").value !== "" && $(".agentField textarea").value === qa.instructions &&
    $(".agentField textarea").readOnly && $("#agentActions .primary").disabled,
    "Editing a removed personality preserves the old preview without silently becoming ad hoc");
  const retryPersonality = $("#agentPersonality");
  const revisedQA = {...qa, instructions: "Check the revised design."};
  agents.personalities = [revisedQA];
  state.revision++;
  await until(() => Array.from(retryPersonality.options).some(option => option.value === "qa"));
  check($("#agentPersonality") === retryPersonality && $(".agentField textarea").value === qa.instructions &&
    $("#agentActions .primary").disabled, "Refreshing an open editor offers the new definition without adopting it");
  retryPersonality.value = "qa";
  retryPersonality.onchange();
  check($(".agentField textarea").value === revisedQA.instructions && !$("#agentActions .primary").disabled,
    "Deliberate reselection previews the current definition and unblocks Apply");
  agents.personalities = [qa];
  state.revision++;
  await until(() => $("#agentActions .primary").disabled);
  retryPersonality.value = "qa";
  retryPersonality.onchange();
  check($("#agentPersonality").value === "qa" && $(".agentField textarea").value === "Question assumptions." &&
    $("#agentSharing").value === "none",
    "Standing instructions survive a model change without carrying shared dialogue into the retry");
  $("#agentActions button").click();
  $(".agentSetting button").click();
  type("Next");
  await until(() => !$("#agents").disabled && !$("#agents").classList.contains("enabled"));
  check($("#send").disabled && $(".agentChip"), "Disabling agents preserves an addressed draft without retargeting");
  $("#agents").click();
  $(".agentSetting button").click();
  await until(() => !$("#agents").disabled && $("#agents").classList.contains("enabled"));
  check($("#send").disabled && $("#composerHint").textContent.includes("Review recipients"),
    "Re-enabling agents requires review of the existing recipients");
  $("#agents").click();
  apply();
  for (const editing of [false, true]) {
    $("#send").click();
    await until(() => !input.value && $("#pending") && !$("#agents").disabled);
    $("#agents").click();
    if (editing) {
      $(".agentQuick button").click();
      $(".agentField input").value = "Sam";
      $(".agentField textarea").value = "Check totals.";
    }
    state.agentReceipts.push({id: active.id, requestId: sent.requestId, success: false, failed: []});
    state.turns.push({question: "[Agents Kim]\nNext", answer: null, direct: true, writes: [], error: "Failed"});
    state.active = null;
    state.revision++;
    await until(() => !$("#pending"));
    check(menu.open && !input.value && $("#recipients").hidden && !$("#draftRecovery").hidden &&
      $("#draftRecovery span").textContent.includes("One draft"), "A failed assignment is set aside with an open " +
      (editing ? "editor" : "picker"));
    if (editing) {
      check($(".agentField textarea").value === "Check totals.", "Assignment failure leaves a second personality intact");
      apply();
    } else $(".agentQuick button:nth-child(2)").click();
    apply();
    check(!input.value && $("#send").disabled && $(".agentChip").textContent.includes(editing ? "Sam" : "opinion") &&
      $("#restoreDraft").disabled, "Applying another selection cannot redirect a failed brief");
    $(".agentChip").click();
    if (editing) $("#confirm").click();
    $("#restoreDraft").click();
    $(".editAgents").click();
    $(".agentRow:last-of-type button").click();
    check(input.value === "Next" && $("#agentPersonality").value === "qa" && $(".agentField input").value === "Kim" &&
      $(".agentField textarea").value === "Question assumptions." && $("#draftRecovery").hidden,
      "Restoring the failed brief recovers the original personality and instructions exactly once");
    $("#dismissAgents").click();
    if (editing) {
      agents.personalities = [];
      state.revision++;
      await until(() => $("#send").disabled && $("#composerHint").textContent.includes("Personality unavailable"));
      check(input.value === "Next" && $(".agentChip").textContent.includes("Kim"),
        "A restored draft with a removed personality cannot be sent as ad hoc or to the lead");
      agents.personalities = [qa];
      state.revision++;
      await until(() => !$("#send").disabled);
    }
  }
  $("#send").click();
  await until(() => !input.value && $("#pending") && $("#recipients").hidden);
  state.agentReceipts.push({id: active.id, requestId: sent.requestId, success: false, failed: []});
  state.turns.push({question: "[Agents Kim]\nNext", answer: null, direct: true, writes: [], error: "Stopped",
    agentReports: [{name: "Kim", profile: "opinion", status: "interrupted", report: "Incomplete report"}]});
  state.active = null;
  state.pendingInput = {kind: "queue", id: "held-next", text: "Follow up", held: true, removable: true, sendable: true};
  state.revision++;
  await until(() => !$("#sendHeld").hidden && input.value === "Next");
  check($("#send").disabled && $(".agentChip").textContent.includes("Kim") && !$("#transcript article:last-child .retry"),
    "A stopped group restores its brief and selection separately from the held lead question");
  check(!$("#transcript article:last-child .agentReports") && $("#transcript article:last-child .error").textContent === "Stopped",
    "A stopped direct group keeps the original error without presenting unfinished reports");
  state.pendingInput = null;
  state.revision++;
  await until(() => !$("#send").disabled);
  $(".agentChip").click();
  check($("#dialog").open && $("#dialogTitle").textContent.includes("Remove Kim"),
    "Removing a custom recipient from the composer requires confirmation");
  $("#dismiss").click();
  $("#recipients button:last-child").click();
  check($("#dialog").open && $(".agentChip") && input.value === "Next",
    "Cancelling preserves the draft and Clear also confirms discarding instructions");
  $("#dismiss").click();
  $(".editAgents").click();
  $(".agentRow:last-of-type input").click();
  check($("#agentTitle").textContent.includes("Remove Kim"), "The picker confirms removal of the last custom recipient");
  apply();
  apply();
  check(!menu.open && !$("#dialog").open && $("#recipients").hidden && input.value === "Next",
    "Clearing the selection applies the confirmed removal without asking twice or losing the brief");
  state.active = {...active, id: 82, steerRound: 2, steerAfterTools: true};
  state.revision++;
  await until(() => $("#pending") && !$("#send").disabled);
  $("#send").click();
  delete state.active.steerAfterTools;
  state.active.steerAgents = true;
  state.revision++;
  await until(() => $("#steerInput").disabled);
  check($("#steerHint").textContent.includes("moved on"), "A steer choice for ordinary tools cannot interrupt agents in the same round");
  $("#cancelInput").click();
  $("#send").click();
  $("#steerInput").click();
  await until(() => direction && !$("#pending"));
  check(direction.duringAgents && !direction.afterTools && direction.round === 2, "Steering binds to the current agent phase");

  agents.compacted = true;
  agents.generation++;
  state.turns.push({question: "Lead with helpers", answer: null, writes: [], error: "Lead failed", agentReports: [
    {...entry, status: "completed", report: "Discarded report"},
    {name: "<b>Kim</b>", profile: "opinion", status: "failed"}]});
  state.model = "After summary";
  agents.models = [state.model];
  state.revision++;
  await until(() => $("#model").textContent.includes("After summary"));
  const failed = $("#transcript article:last-child");
  const activity = failed.querySelector(".agentReports");
  check(failed.querySelector(".error").textContent === "Lead failed" && failed.querySelector(".retry") &&
    activity.querySelector("summary").textContent.includes("not kept"),
    "A failed lead turn retains its retry and labels discarded agent work");
  check(["Ada", "explorer", "completed", "<b>Kim</b>", "opinion", "failed"].every(t => activity.textContent.includes(t)) &&
    !activity.querySelector("b") && !activity.textContent.includes("Discarded report") && !activity.textContent.includes(id.slice(0, 9)),
    "Discarded agent activity shows plain names, profiles and outcomes without reports or IDs");
  $("#agents").click();
  for (const instructions of ["Check timing", "Check counts"]) {
    $(".agentQuick button").click();
    $(".agentField input").value = "Ada";
    $(".agentField textarea").value = instructions;
    $("#agentSharing").value = "recent";
    $("#agentSharing").onchange();
    apply();
  }
  const settings = [...document.querySelectorAll(".agentRow button")].slice(-2);
  check(settings.every((b, i) => b.textContent.includes("Selection " + (i + 1)) &&
    b.getAttribute("aria-label").includes("Selection " + (i + 1)) && b.getAttribute("aria-label").includes("Ada")),
    "Same-name new recipients have distinct visible and accessible Settings buttons");
  settings[1].click();
  check($(".agentField textarea").value === "Check counts", "The second Settings button opens the second Ada");
  $("#agentActions button").click();
  check($(".agentRow:last-of-type").textContent.includes("up to 1 exchange"),
    "Compacted history shows an upper bound on recent sharing in the roster");
  apply();
  const chips = [...document.querySelectorAll(".agentChip")];
  check(chips.length === 2 && chips.every((chip, i) => chip.textContent.includes("Selection " + (i + 1)) &&
    chip.getAttribute("aria-label").includes("Selection " + (i + 1)) && chip.textContent.includes("up to 1 exchange")),
    "Duplicate recipient chips identify positions and show the sharing limit");
  chips[1].click();
  check($("#dialogTitle").textContent.includes("Selection 2"), "Removal confirms which Ada will be discarded");
  $("#dismiss").click();
  async function partialFailure(brief) {
    type(brief);
    $("#send").click();
    await until(() => !input.value && $("#pending"));
    state.agentReceipts.push({id: active.id, requestId: sent.requestId, success: true, failed: [1]});
    state.turns.push({question: brief, answer: "One response", direct: true, writes: []});
    state.active = null;
    state.revision++;
    await until(() => !$("#pending") && !$("#agentRetry").hidden && !$("#selectFailed").disabled);
  }
  await partialFailure("Two checks");
  check(sent.targets.every(t => t.name === "Ada") && sent.targets[1].instructions === "Check counts",
    "Selection numbers do not change names or reorder recipients in the request");
  check($("#agentRetry").textContent.includes("Ada · Selection 2"), "Retry identifies the original same-name selection");
  $("#dismissRetry").click();
  check($("#dialog").open && $("#description").textContent.includes("Selection 2"),
    "Dismissing a personalized retry first confirms which instructions would be lost");
  $("#dismiss").click();
  disconnected = true;
  await until(() => $("#selectFailed").textContent.includes("View"));
  $("#selectFailed").click();
  check(menu.open && $(".agentText").textContent === "Check counts" && $("#recipients").hidden,
    "An offline retry can be read without selecting the recipient");
  $("#dismissAgents").click();
  disconnected = false;
  await until(() => $("#selectFailed").textContent.includes("Select"));
  type("Unrelated lead question");
  $("#send").click();
  await until(() => !input.value && $("#transcript").textContent.includes("Lead answer") && !$("#agents").disabled);
  check(!$("#agentRetry").hidden && $("#agentRetry").textContent.includes("Ada"),
    "A successful unrelated lead question keeps failed recipients available");
  $("#agents").click();
  $(".agentQuick button:nth-child(2)").click();
  $(".agentQuick button:nth-child(3)").click();
  apply();
  await partialFailure("Other pair");
  check($("#agentRetry").textContent.includes("explorer") && !$("#draftRecovery").hidden,
    "A later partial failure sets aside the earlier retry");
  $("#dismissRetry").click();
  $("#discardDraft").click();
  check($("#dialog").open && !$("#draftRecovery").hidden, "Discarding a recovered personality requires confirmation");
  $("#dismiss").click();
  $("#restoreDraft").click();
  $(".editAgents").click();
  $(".agentRow:last-of-type button").click();
  check($(".agentField textarea").value === "Check counts" && $("#agentSharing").value === "none",
    "Restoring the superseded retry recovers the correct Ada and clears sharing");
  $("#agentActions button").click();
  apply();
  type("Check the totals");
  $("#send").click();
  check(sent.question === "Check the totals" && sent.targets[0].instructions === "Check counts",
    "The recovered recipient is reviewed before resubmission");
  disconnected = true;
  await until(() => $("#notice").textContent.includes("Connection lost") && !$("#agents").disabled);
  type("My next question");
  $(".editAgents").click();
  check(menu.open && $(".agentText").textContent === "Check counts" && !$("#agentActions .primary") &&
    !$(".agentSetting") && $("#send").disabled, "Offline Edit opens a read-only view of the local recipient");
  await checkCopy($("#agentBody button"), "Check counts");
  $("#dismissAgents").click();
  state.agentReceipts.push({id: active.id, requestId: sent.requestId, success: true, failed: []});
  state.turns.push({question: sent.question, answer: "Done", direct: true, writes: []});
  state.active = null;
  state.revision++;
  disconnected = false;
  await until(() => !$("#send").disabled);
  check(input.value === "My next question" && $("#recipients").hidden && $("#draftRecovery").hidden,
    "A late receipt clears the sent recipients while preserving edits made offline");

  for (const stage of ["editing", "added", "applied"]) {
    type("Keep this brief");
    $("#agents").click();
    $(".agentQuick button").click();
    if (stage !== "editing") $(".agentField input").value = "Kim";
    const instructions = "Keep <b>this</b> while " + stage;
    $(".agentField textarea").value = instructions;
    if (stage !== "editing") apply();
    if (stage === "applied") apply();
    check(!window.dispatchEvent(new Event("beforeunload", {cancelable: true})), "Warn before leaving a draft while " + stage);
    state.turns = [];
    state.conversation = ++state.revision;
    state.reset = true;
    await until(() => !menu.open && !$("#draftRecovery").hidden && !$("#restoreDraft").disabled);
    state.reset = false;
    $("#restoreDraft").click();
    check(input.value === "Keep this brief" && $("#send").disabled && $(".editAgents").textContent === "View",
      "A peer switch keeps a read-only recipient with the brief while " + stage);
    $(".editAgents").click();
    check(menu.open && $(".agentText").textContent === instructions && !$(".agentText b") && !$("#agentActions .primary"),
      "Old instructions are readable as text without authorizing a new assignment while " + stage);
    if (stage === "editing") await checkCopy($("#agentBody button"), instructions);
    $("#agentActions button:last-child").click();
    check($("#dialog").open && $("#dialogTitle").textContent.includes("Clear recipients") && $(".agentChip"),
      "Clearing recovered instructions in the picker requires confirmation while " + stage);
    $("#confirm").click();
    type("");
  }

  // The other tab can switch sessions before we see a completion receipt.
  type("Keep the brief");
  $("#agents").click();
  $(".agentQuick button:nth-child(2)").click();
  apply();
  $("#send").click();
  await until(() => !input.value && $("#pending"));
  state.active = null;
  state.turns = [];
  state.conversation = ++state.revision;
  state.reset = true;
  await until(() => !$("#pending") && $("#draftRecovery span").textContent.includes("assignment") && !$("#restoreDraft").disabled);
  state.reset = false;
  $("#restoreDraft").click();
  check(input.value === "Keep the brief" && $(".agentChip") && $("#send").disabled &&
    $("#composerHint").textContent.includes("different chat"), "Unresolved assignment stays bound to the previous chat");
  $(".agentChip").click();
  type("");

  // Lose the response and get unchanged state until another tab replaces
  // the conversation or closes the chat we switched away from.
  let attempts = 0;
  window.fetch = async (url, options) => {
    if (url !== "/api/chat") return original(url, options);
    attempts++;
    throw Error("No acknowledgement");
  };
  const scenarios = ["reset", "edited", "reapplied", "untouched", "settings", "parked"];
  for (const scenario of scenarios) {
    if (scenario === "parked") {
      chats.push({...state, chatId: "third", primaryChat: false});
      await until(() => $("#liveList [data-chat=third]"));
      $("#liveList [data-chat=third]").click();
      await until(() => $("#chatName").textContent === "third" && !$("#agents").disabled);
    }
    type("Unconfirmed brief");
    $("#agents").click();
    $(".agentQuick button:nth-child(2)").click();
    apply();
    $("#send").click();
    await until(() => $("#notice").textContent.includes("unconfirmed") && !$("#send").disabled);
    if (scenario === "edited") type("New edit");
    if (["reapplied", "untouched", "settings"].includes(scenario)) {
      $(".editAgents").click();
      if (scenario === "reapplied") {
        apply();
        check(document.activeElement === input, "Reapplying the same selection focuses the message box");
      } else {
        [...document.querySelectorAll(".agentRow button")].at(-1).click();
        check($("#agentBody textarea")?.value === "", "An untouched editor previews the selected opinion agent");
        if (scenario === "settings") {
          apply();
          apply();
        }
      }
    }
    if (scenario === "parked") {
      $("#liveList [data-chat=first]").click();
      await until(() => $("#chatName").textContent === "first" && !$("#newChat").disabled);
      chats.pop();
    } else {
      state.conversation = ++state.revision;
      state.reset = true;
    }
    await until(() => !$("#draftRecovery").hidden && !$("#restoreDraft").disabled);
    state.reset = false;
    const recovery = $("#draftRecovery span");
    if (scenario === "edited") {
      check(recovery.textContent.includes("2 drafts") && !recovery.textContent.includes("assignment"),
        "A distinct edit is recovered separately from the uncertain request");
      $("#restoreDraft").click();
      check(input.value === "New edit" && $(".agentChip") && $("#send").disabled, "The edit keeps the original recipients");
      $(".agentChip").click();
      type("");
    }
    check(recovery.textContent.includes("One draft") && recovery.textContent.includes("Check whether the assignment completed"),
      "The unconfirmed assignment keeps its warning exactly once after " + scenario);
    $("#restoreDraft").click();
    check(input.value === "Unconfirmed brief" && $("#draftRecovery").hidden && $("#send").disabled &&
      $("#composerHint").textContent.includes("different chat"), "Unconfirmed recipients keep their original chat after " + scenario);
    $(".agentChip").click();
    type("");
  }
  check(attempts === scenarios.length, "Recovery never resends an unconfirmed assignment");
  window.fetch = original;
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
  const active = {action: "chat", id: 52, question: "Question A", writes: [{write: "saved", text: "Saved a.py"},
    {write: "failed", text: "Could not save b.py"}], events: [], cancellable: true,
    startedAt: Date.now() - 9000, preview: {kind: "thinking", text: "Private reasoning"}};
  state.active = active;
  state.revision++;
  await until(() => $("#pending .question")?.textContent === active.question);
  const preview = $("#pending .preview");
  check(preview.hidden && !$("#pending").textContent.includes("Private reasoning") &&
    $("#pending .status").textContent.includes("Thinking") && $("#pending .status time").textContent,
    "Thinking shows elapsed time without rendering private text");
  active.preview = null;
  active.events.push({text: "Summarizing earlier exchanges"});
  state.revision++;
  await until(() => $("#pending .status").textContent.includes("1 edit saved · Summarizing earlier exchanges"));
  active.events.push({text: "Waiting for model (round 4/20)"});
  state.revision++;
  await until(() => $("#pending .status").textContent.includes("1 edit saved · Waiting for model"));
  check($("#events").textContent.includes("Summarizing earlier exchanges"),
    "Progress keeps completed saves visible through compaction and the next round");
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
  // The new pending question can render before the preceding transcript page arrives.
  await until(() => $("#transcript").textContent.includes("Answer A"));
  check(posts.length === 4 && posts[3].action === "queue" && !("round" in posts[3]) &&
    state.active?.id === 53 && $("#pending").previousElementSibling.querySelector(".receipt.saved code")?.textContent === "a.py",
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
  const options = [...document.querySelectorAll("#compareMode input[type=radio]")];
  const selected = () => $("#compareMode input:checked").value;
  check($("#reviewTab").textContent.trim() === "Review" && $("#review h1").textContent === "Review" &&
    selected() === "merge-base", "Review defaults to the common ancestor");
  check(options.length === 4 && options.every(input => input.name === "comparison" &&
    input.labels[0].offsetHeight >= 24 && input.labels[0].clientWidth <= $("#compareMode").clientWidth),
    "All four modes have visible, directly selectable labels in one keyboard group");
  function choose(value) {
    options.find(input => input.value === value).labels[0].click();
    check(selected() === value, "Choose " + value + " directly from its label");
  }
  const file = {path: "one.py", status: "M"};
  const evidence = {...file, text: "diff --git a/one.py b/one.py\n@@ -1 +1 @@\n-before\n+after"};
  const comparison = {id: 9, mode: "direct", base: "a", head: "b", refs: ["release", "HEAD"],
    files: [file, {path: "two.py", status: "D"}], references: [], findings: []};
  let requested, respond, reviewActivity;
  const read = (path, args) => {
    requested = {path, ...args};
    return new Promise(resolve => { respond = (item, status = 200) => resolve(Response.json(item, {status})); });
  };
  function update(result, active, previousReport) {
    const data = {comparison, result, active, previousReport, reviewActivity};
    reviewPage(data, (_, args) => { requested = args; }, null, read);
    reviewControls(data, false);
  }
  const scene = () => $("#report .intro img").getAttribute("src");
  const firstScene = scene();
  const art = [$("#welcomeScene"), $("#reviewScene"), $("#mergeScene"), $("#portScene")];
  const original = art.map(img => img.src);
  const dark = document.documentElement.classList.contains("dark");
  for (const theme of ["animals", "nature", "tech", "office", "naval"]) {
    $("#artTheme").click();
    check($("#artMenu").open && document.activeElement.matches("#artChoices [aria-pressed=true]"),
      "The picker focuses the selected illustration theme");
    $("#artChoices [value=" + theme + "]").click();
    check(!$("#artMenu").open && $("#artChoices [aria-pressed=true]").value === theme &&
      dark === document.documentElement.classList.contains("dark") &&
      art.every((img, i) => theme === "naval" ? img.src === original[i] :
        !original[i] || img.src.includes("/" + theme + ".svg#" + img.id)),
      theme + " updates initialized artwork together without advancing rotations or changing dark mode");
  }
  update({id: 9, action: "compare", evidence});
  check(scene() === firstScene, "The initial review illustration stays through the first comparison");
  const scenes = new Set([firstScene]);
  clickAcross($("#runReview"), () => {
    comparison.id = 8;
    update({id: 8, action: "compare", evidence});
    scenes.add(scene());
  });
  check(!requested, "Run review cannot switch to another comparison during a press");
  comparison.id = 9;
  update({id: 9, action: "compare", evidence});
  const thirdScene = scene();
  scenes.add(thirdScene);
  check(["/lookout.svg", "/inspection-leak.svg", "/sweep.svg"].every(path => scenes.has(path)),
    "New comparisons rotate through the three review illustrations");
  clickAcross($("#runReview"), () => update());
  check(scene() === thirdScene, "Polling the same comparison keeps its illustration");
  check(requested?.comparison === 9, "Run review survives a poll for the same comparison");
  checkNotice("#review", "Review");
  check(!$("#changes").hidden && $("#changes .plus") && $("#files").children.length === 3,
    "Comparison opens the first patch in place");
  check(selected() === "direct" && $("#review .pair").textContent.includes("release · a"),
    "A shared branch tips comparison restores the mode and base ref");
  for (const value of ["staged", "uncommitted"]) {
    choose(value);
    update();
    check(selected() === value, value + " survives a poll");
    check($("#base").parentElement.hidden && $("#head").parentElement.hidden,
      value + " hides commit inputs");
    check($("#compareHelp").textContent.includes("Untracked files are excluded"), value + " explains scope");
    check(!$("#previousReview").hidden && $("#runReview").disabled,
      value + " disables review of a previous comparison");
    check(!$("#compare").disabled, value + " allows a new comparison");
    $("#compare").click();
    check(requested.mode === value && !("base" in requested) && !("head" in requested),
      value + " sends only the local comparison choice");
    clearReviewRequest();
    const text = reviewText({...comparison, mode: value, report: "Checked."});
    check(text.includes(value === "staged" ? "Captured index: b" : "Captured working tree: b"),
      value + " identifies the captured evidence on export");
  }
  choose("direct");
  check(!$("#base").parentElement.hidden && $("#base").value === "release" && !$("#runReview").disabled,
    "Switching back to branch tips restores the pinned refs");
  const at = Date.UTC(2026, 1, 8, 18, 12);
  const running = {action: "review", startedAt: at - 1000, events: [{text: "Reading one.py", at}], cancellable: true};
  update(null, running);
  check(scene() === thirdScene, "Starting the review keeps the comparison illustration");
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
  check(!$("#stopReview").disabled && options.every(input => input.disabled),
    "Inspecting another patch leaves the review running");
  update();
  reviewControls({comparison}, true);
  $("#compareStaged").labels[0].click();
  check(options.every(input => input.disabled) && selected() === "direct", "Busy reviews lock every comparison mode");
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
  check(!$("#report img"), "A completed report replaces the review illustration");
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
  const path = "stock\u2028check.py";
  const citation = "head:" + path + ":1";
  comparison.references.push({side: "head", path, line: 1});
  comparison.findings.push({severity: "Low", title: "Missing argument", primary: 5, body: "Pass a quantity."});
  comparison.report += "\n### Low · Missing argument — `" + citation + "`\n- See `" + citation + "`";
  update({id: 19, action: "review"});
  check($("#report h5 [data-finding='4']")?.textContent === citation &&
    $("#report li [data-reference='5']")?.textContent === citation,
    "Unicode line separators in filenames stay inside heading and list citations");

  // A full page ends mid-hunk. Changing pages must release the old rows while
  // preserving the pinned comparison, both line counters and any matching comments.
  $("#changes .diffModes button:first-child").click();
  const large = {...file, text: "@@ -1,5000 +1,2 @@\n" + ("-" + "x".repeat(97) + "\n").repeat(4999).trimEnd(), next: 5001};
  const tail = {...file, text: " same\n+[Line too long to preview]\n\\ No newline at end of file",
    hunk: {base: 5000, head: 1}, clipped: true};
  Object.assign(comparison, {id: 20, report: null, files: [file, {path: "other.py", status: "A"}],
    references: [], findings: []});
  update({id: 20, action: "compare", evidence: large});
  const pages = $("#patchPages");
  check(pages.clientHeight && pages.textContent.includes("Partial diff") &&
    pages.querySelector("button").textContent === "Load more" && $("#changes [data-base='4999']"),
    "A 5,000-line page offers a visible continuation");
  pages.querySelector("button").click();
  check(requested.start === 5001 && requested.comparison === 20 && requested.kind === "files" && requested.index === 0,
    "Load more uses the server's next patch line in the same file");
  respond({error: "Compare again."}, 422);
  await until(() => $("#evidenceStatus").textContent === "Compare again.");
  check($("#changes [data-base='4999']") && !pages.querySelector("[aria-busy]"),
    "A failed read leaves the previous page available for retry");
  pages.querySelector("button").click();
  comparison.report = "Check `head:one.py:2`.";
  comparison.references = [{side: "head", path: file.path, line: 2}];
  comparison.findings = [{title: "Tail", primary: 0, severity: "High", body: "Check the new line."}];
  update({id: 21, action: "review"});
  respond(tail);
  await until(() => $("#changes [data-base='5000']"));
  check(!$("#changes .minus") && $("#changes [data-head='2'] .endnote") && $("#changes .plus + .finding") &&
    pages.textContent.includes("omitted") && pages.querySelector("button").textContent === "Previous" &&
    pages.querySelectorAll("button").length === 1, "The last page replaces earlier rows and warns about clipped lines");
  $("#changes .diffModes button:last-child").click();
  check($("#changes [data-base='5000']") && $("#changes [data-head='1']") && $("#changes .diffPair + .finding"),
    "Split mode preserves continuation coordinates and inline findings");
  pages.querySelector("button").click();
  check(requested.start === 1, "Previous requests the original page");
  $("#nextFinding").click();
  respond(large);
  await new Promise(resolve => setTimeout(resolve, 10));
  check($("#changes [data-head='2'].focusLine"), "A late page cannot replace the newly focused finding");
  pages.querySelector("button").click();
  respond(large);
  await until(() => $("#changes [data-base='4999']"));
  check(!$("#changes .finding") && !pages.textContent.includes("omitted"), "Previous restores the first page");
  $("#files button:last-child").click();
  check(!("start" in requested), "Selecting another file resets the page");
  respond({...comparison.files[1], text: "@@ -0,0 +1 @@\n+other"});
  await until(() => pages.hidden);
  check(!pages.children.length && $("#changes .plus code").textContent === "other",
    "A complete file needs no page controls");
  $("#chatTab").click();
}

function exportsAndFormatting() {
  const declined = {write: "rejected", change: null, text: "User declined command."};
  recentWork([{name: "sample.py", outcome: "unknown", at: 1234, state: "interrupted"}]);
  check(!$("#recentWork").hidden && $("#recentWork li").textContent.includes("Save outcome unknown") &&
    $("#recentWork code").textContent === "sample.py", "Recent operations distinguish an uncertain save");
  recentWork([]);
  check($("#recentWork").hidden && !$("#recentWork li"), "Switching away clears previous operations");
  const receipts = document.createElement("div");
  const historical = document.createElement("div");
  writeReceipts(historical, [{write: "saved", at: 1234, text: "sample.py", historical: true}]);
  check(historical.textContent.includes("Recorded") && historical.textContent.includes("sample.py"),
    "Restored receipts identify historical results");
  writeReceipts(receipts, [declined], true);
  check(receipts.querySelector("summary").textContent === "1 operation" && receipts.textContent.includes(declined.text),
    "A declined command is listed without suggesting a file operation");
  const warning = {write: "commandFailed", change: null, text: "Command outcome uncertain. Inspect the workspace before retrying."};
  writeReceipts(receipts, [warning], true);
  writeReceipts(receipts, [{write: "cleanup", text: "Worker abc cleanup failed."}], true);
  check(receipts.querySelector(":scope > .cleanup").textContent.includes("Worker abc"), "Cleanup warning stays visible");
  check(receipts.querySelector(":scope > .commandFailed").textContent.includes(warning.text) &&
    !receipts.textContent.includes("Command failed"), "An uncertain result stays visible without claiming the command failed");
  const turns = [
    {question: null, retained: ["First", "Second"], answer: "Recap", writes: []},
    {question: "Run", answer: "Skipped", writes: [declined]},
    {question: "Edit", answer: "Done", writes: [
      {write: "rejected", change: {path: "one.py"}, text: "User declined."},
      {write: "saved", change: {path: "two.py", added: 3, removed: 2}, text: "Saved two.py."},
      {write: "failed", change: null, text: "Permission denied."}
    ]},
    {question: "Check", answer: "Independent findings", direct: true, writes: []}
  ];
  for (const type of ["txt", "md"]) {
    const text = serialize(turns, type);
    check(["First", "Second", "Saved summary", "Rejected one.py", "Saved two.py (+3 / -2)",
      "Permission denied."].every(s => text.includes(s)), "Retained requests and file outcomes in " + type);
    check(text.includes("Tool activity\n\nRejected\n" + declined.text), "Command decision in " + type);
    check(text.includes("Agent reports\n\nIndependent findings") && text.includes("Mundane\n\nDone"),
      "Live direct reports and lead answers have distinct headings in " + type);
  }
  check(JSON.stringify(JSON.parse(serialize(turns, "json")).turns) === JSON.stringify(turns), "JSON preserves all fields");
  const answer = document.createElement("div");
  format(answer, "**Hello** [guide](https://example.invalid) <img src=x> [bad](file:///local)");
  check(answer.querySelector("strong") && !answer.querySelector("img") && answer.querySelectorAll("a").length === 1,
    "Markdown keeps raw HTML and non-web links inert");
  format(answer, "- Configure access\n never send tokens\n\n1. Always check\n x > 0");
  check(answer.textContent.includes("never send tokens") && answer.textContent.includes("x > 0"),
    "A short list indent cannot remove the first character");
  format(answer, "~~~py\u2029example\n### Example\n~~~");
  check(answer.querySelector("pre code")?.textContent === "### Example",
    "A Unicode separator in the fence label keeps example headings inside code");
}

function clickAcross(button, refresh) {
  button.dispatchEvent(new PointerEvent("pointerdown"));
  refresh();
  button.dispatchEvent(new MouseEvent("click", {detail: 1, bubbles: true, cancelable: true}));
}

function spaceAcross(button, refresh) {
  button.dispatchEvent(new KeyboardEvent("keydown", {key: " "}));
  refresh();
  return button.dispatchEvent(new KeyboardEvent("keyup", {key: " ", cancelable: true}));
}

// Check the original markup after the fixtures have exercised conditional
// bindings. Guarded actions suppress repeated Enter before any handler runs.
function actionCoverage() {
  const exempt = new Set([
    // Navigation, local views and commands with no replaceable target.
    "refreshList", "older", "newer", "latest", "openPreviousReport",
    "overviewTab", "changesTab", "reviewReady", "prevFinding", "nextFinding", "backToReview",
    "reloadPorts", "createPort", "newMerge", "refreshMerge", "mergeGit", "mergeTransfer", "startMerge",
    // Dialog controls close a view or use the target pinned when it opened.
    "cancelReplan", "doReplan", "closePreviousReport", "closeTools", "cancelWriters", "allowWriters",
    "cancelInput", "queueInput", "steerInput", "dismiss", "confirm", "hideEdit", "closeArt"
  ]);
  for (const button of pageButtons) {
    if (exempt.has(button.id) || button.closest("header, .suggestions, #exportMenu")) continue;
    check(!button.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", repeat: true, cancelable: true})),
      "Action has an owner or an explicit exemption: " + (button.id || button.textContent.trim()));
  }
}

// Hold on to the original page elements. Checking isConnected tells us whether a refresh
// kept the same expanded controls or replaced them with new ones.
function migration() {
  $("#portTab").click();
  const active = {id: 1, events: [{text: "Starting"}]};
  const data = {workspace: ".", commands: {unit: {permission: "ask"}, lint: {permission: "allow"}},
    baseline: ["lint", "unit"], migrations: [], active, model: "Fixture"};
  const saved = {task: "resume", label: "Run with saved approvals"};
  const first = {name: "Sample", components: [], approved: true, report: "Original", recovery: saved,
    checks: [{name: "build", current: true, status: "passed", output: "Original output"}]};
  portPage({...data, active: null, migration: null});
  check(!$("#portScene").hidden && $("#portScene").getAttribute("src") === "/dry-dock.svg",
    "The empty migration dashboard shows the dry dock");
  portPage({...data, active: null, migration: {name: "New", components: [], approved: false}});
  check(!$("#portScene").hidden, "A new migration keeps the dry dock until planning starts");
  portPage({...data, migration: first});
  check($("#portScene").hidden, "The migration illustration clears for work in progress");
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
  const complete = {...first, final: "complete", recovery: {task: "none"}, components: [part], checks: [
    {name: "build", current: true, status: "failed"}, first.checks[0],
    {name: "test", baseline: true, status: "passed"}, {name: "test", current: false, status: "passed"}]};
  complete.verification = [{name: "lint", status: "passed", label: "Current: passed"},
    {name: "unit", status: "unrun", label: "Stale", reason: "Earlier result no longer applies."}];
  portPage({...data, active: null, migration: complete});
  check($("#portScene").hidden, "A completed migration leaves the report free of welcome art");
  const summary = $("#migrationSummary");
  check(summary.textContent.includes("Integration review complete") && summary.textContent.includes("lint · Current: passed") &&
    summary.textContent.includes("unit · Stale") && summary.textContent.includes("Earlier result") &&
    !summary.textContent.includes("build") && $("#migrationChecks").textContent.includes("build"),
    "The report's verification rows are separate from historical checks");
  portPage({...data, migration: {...complete, verification: [
    {name: "lint", status: "unrun", label: "Not run", reason: "Developer declined execution."}]}});
  check(summary.textContent.includes("Developer declined execution.") && !summary.textContent.includes("unit"),
    "Unrun checks explain why next to integration status");
  portPage({...data, active: null, migration: {...complete, verification: []}});
  check(summary.textContent.includes("Verification") && summary.textContent.includes("No checks configured"),
    "Completed integration does not imply verification when no checks are configured");

  const plan = {...complete, target: "/target", approved: false, final: null, recommendations: [], gaps: ["Move stock before tests."]};
  const resumedPlan = {...complete, baseline: ["unit", "lint"],
    commandPolicy: {unit: "approved", lint: "Requires destination approval."}};
  portPage({...data, migration: resumedPlan});
  check(["unit → lint", "unit · Approved for this migration", "lint · Requires destination approval."].every(
    text => $("#portScope").textContent.includes(text)), "Reopening a migration shows its saved order, grants and restrictions");
  portPage({...data, migration: {...resumedPlan, baseline: []}});
  check($("#portScope").textContent.includes("Baseline · None"), "An empty saved baseline stays empty");
  const prompt = {kind: "plan", id: "invalid", prompt: "Plan", errors: plan.gaps};
  portPage({...data, migration: plan, approval: prompt});
  check(["Local · /target", "lint → unit", "unit · Asks for this migration", "lint · Runs immediately"].every(
    v => $("#replyChoices").textContent.includes(v)), "Plan approval shows ordered baseline, permissions and actual destination");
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
  portPage({...data, migration: plan, active: null, result: {pausedTask: "plan", message: "Paused · plan editing",
      recovery: {task: "plan", label: "Continue planning"}}},
    (_, args) => { resumed = args; });
  check($("#pausePort").hidden && !$("#resume").hidden && $("#resume").parentNode === $("#pausePort").parentNode &&
    $("#resume").textContent === "Continue planning" && $("#portStatus").textContent.includes("plan editing"),
    "A paused dry run offers planning only");
  $("#resume").click();
  check(resumed.task === "plan", "Resume keeps a paused dry run read-only");
  portPage({...data, migration: {...complete, checkpoint: "unknown",
    recovery: {task: "reconcile", label: "Reconcile command"}}, active: null},
    (_, args) => { resumed = args; });
  $("#resume").click();
  check(resumed.task === "reconcile" && $("#resume").textContent === "Reconcile command",
    "Unknown commands need reconciliation before resuming");
  for (const pausedTask of ["instruct", "repair"]) {
    resumed = null;
    portPage({...data, migration: complete, active: null, result: {pausedTask,
      recovery: {task: "draft", label: "Return to draft", reason: "Review before submitting to retry."}}},
      (_, args) => { resumed = args; });
    $("#resume").click();
    check($("#resume").textContent === "Return to draft" && !resumed &&
      document.activeElement === $("#instructions") && $("#portStatus").textContent.includes("retry"),
      "Paused " + pausedTask + " returns to the draft without starting conversion");
  }
  portPage({...data, migration: {...complete, repairPending: true,
    recovery: {task: "resume", label: "Continue repair"}}, active: null},
    (_, args) => { resumed = args; });
  $("#resume").click();
  check($("#resume").textContent === "Continue repair" && resumed.task === "resume",
    "A saved repair continues from its checkpoint");
  resumed = null;
  portPage({...data, active: null, migration: {...complete, repairPending: true,
    recovery: {task: "replace", label: "Replace diagnostics", reason: "Context budget exceeded", retry: true}}},
    (_, args) => { resumed = args; });
  $("#resume").click();
  check($("#resume").textContent === "Replace diagnostics" && !resumed && !$("#retryPort").hidden &&
    document.activeElement === $("#instructions"), "Opening replacement leaves a rejected repair paused");
  $("#retryPort").click();
  check(resumed.task === "resume", "Retry is explicit and reuses saved diagnostics");
  $("#instructions").value = "short diagnostics";
  $("#repair").click();
  check(resumed.task === "repair" && resumed.text === "short diagnostics", "Replacement requires submission");

  const resume = $("#resume");
  function showResume(name, updated, pausedTask) {
    const recovery = pausedTask === "reapprove" ? {task: "reapprove", label: "Change approvals"} :
      pausedTask === "instruct" ? {task: "draft", label: "Return to draft"} : saved;
    portPage({...data, active: null, migration: {...first, name, updated}, result: {pausedTask, recovery}},
      (_, args) => { resumed = args; });
  }
  showResume("Sample", 1, "reapprove");
  resume.click();
  check(resume.textContent === "Change approvals" && $("#reapprove").hidden && resumed.task === "reapprove",
    "A paused approval change offers one action to restart it");
  showResume("Other", 1);
  showResume("Sample", 1);
  resumed = null;
  resume.click();
  check(resume.textContent === "Run with saved approvals" && !$("#reapprove").hidden &&
    resumed.task === "resume" && resumed.name === "Sample",
    "Reopening the same checkpoint distinguishes running with saved approvals from changing them");
  resumed = null;
  showResume("Sample", 1);
  clickAcross($("#reapprove"), () => showResume("Other", 1));
  check(!resumed, "Change approvals cannot switch migrations during a press");
  showResume("Sample", 1);
  clickAcross(resume, () => showResume("Other", 1));
  check(!resumed, "A held Resume cannot start another migration");
  showResume("Other", 1, "instruct");
  clickAcross(resume, () => showResume("Other", 1));
  check(!resumed, "A press to review a draft cannot turn into conversion");
  check(!spaceAcross(resume, () => showResume("Other", 2)),
    "Held Space cannot resume a newer checkpoint");
  clickAcross(resume, () => showResume("Other", 2));
  check(resumed?.name === "Other" && resumed.task === "resume", "Polling preserves Resume on the same checkpoint");

  // A new action in a guarded area needs no special click handler.
  const extra = document.createElement("button");
  extra.append(document.createElement("span"));
  $("#portActions").append(extra);
  let clicks = 0;
  extra.onclick = () => clicks++;
  clickAcross(extra.firstChild, () => showResume("Other", 3));
  check(!clicks, "Nested clicks on a new button inherit the action area's checkpoint");
  clickAcross(extra.firstChild, () => showResume("Other", 3));
  check(clicks === 1, "An unchanged area permits a nested click exactly once");
  extra.remove();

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

  for (const [label, answer] of [["Pause here", "no"], ["Accept inspected file", "yes"]]) {
    const approval = {kind: "recover", id: "recover-" + answer, turn: active.id, prompt: "Inspect target/stock.js"};
    const snapshot = {...data, migration: complete, approval};
    portPage(snapshot, null, submit);
    portControls(snapshot, false);
    clickChoice(label);
    const reply = replies.pop();
    check($("#replyChoices").textContent.includes(approval.prompt) && reply.path === "reply" &&
      reply.id === approval.id && reply.turn === active.id && reply.answer === answer,
      "Interrupted save shows the file and sends the right answer for " + label);
  }
}

function merge() {
  let request, answer, acceptedId = 1;
  const state = {workspace: ".", model: "Demo", configuredPolicy: "always", mergePlans: [], mergeCommands: {unit: "allow", lint: "ask"},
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
  const art = $("#mergeScene");
  const firstScene = art.getAttribute("src");
  update();
  check(!art.hidden && art.getAttribute("src") === firstScene, "Polling preserves Merge start art");
  $("#newMerge").click();
  const scenes = new Set([firstScene, art.getAttribute("src")]);
  check(scenes.has("/formation.svg") && scenes.has("/replenishment.svg"), "New plans alternate Merge illustrations");
  $("#newMerge").click();
  check(art.getAttribute("src") === firstScene, "Merge avoids repeats across cycles");
  $("#mergeTransfer").click();
  check(art.hidden, "Choosing a merge workflow leaves space for its form");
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
  state.merge = {id: "a".repeat(32), title: "Example", updated: 2, directory: "/target", items: [item, {...item, path: "b"}]};
  update();
  check(["Local · /target", "Run unit · Runs immediately", "Run lint · Asks first"].every(
    v => $("#mergeCommands").textContent.includes(v)), "Merge displays the target and permission before running a check");
  check([...document.querySelectorAll("#mergeCommands button")].every(button =>
    description(button).includes("/target") && description(button).includes("outside file grants")),
    "Merge check buttons announce the resolved directory and command scope");
  $("#mergeCommands button").click();
  check(request.action === "check" && request.name === "unit" && request.updated === 2, "Merge requests just the named check and plan version");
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

  const skip = $("#mergeSkip");
  function showPlan(id, updated) {
    state.merge = {...state.merge, id, updated};
    state.mergeRevision++;
    update();
  }
  request = null;
  const apply = $("#mergeApply");
  state.merge = {...state.merge, items: [item, {...item, path: "b"}].map(change => ({...change, status: "proposed"}))};
  showPlan("first", 1);
  clickAcross(apply, () => showPlan("second", 1));
  check(!request, "Review and save cannot target another plan");
  clickAcross($("#mergeDraft"), () => $("#mergeItems button:last-child").click());
  check(!request, "Draft cannot follow a local selection change without a poll");
  clickAcross(apply, () => showPlan("second", 2));
  check(!request, "Review and save cannot follow a newer checkpoint without a redraw");
  clickAcross(apply, () => showPlan("second", 2));
  check(request?.action === "apply" && request.index === 1 && request.updated === 2,
    "A fresh press after a rejected click still applies the selected change");
  request = null;
  showPlan("first", 1);
  clickAcross(skip, () => showPlan("second", 1));
  check(!request, "A held Skip cannot skip a change in another plan");
  check(!spaceAcross(skip, () => $("#mergeItems button:last-child").click()),
    "Held Space cannot skip a newly selected change");
  clickAcross(skip, () => showPlan("second", 2));
  check(!request, "A held Skip cannot discard newer drafts even when the selected change looks identical");
  clickAcross(skip, () => showPlan("second", 2));
  check(request?.action === "skip" && request.id === "second" && request.index === 1 && request.updated === 2,
    "Polling preserves Skip on the same plan, change and checkpoint");
}

// Press on one job, then release on the next after a poll refreshes the same button.
function workflowCancellation() {
  let opened;
  function waiting(id) {
    openChats({limit: 3, chats: [{id, name: id, status: "waiting"}]});
    liveControls({chatId: "current"}, false, target => { opened = target; });
  }
  waiting("first");
  clickAcross($("#otherChat button"), () => waiting("second"));
  check(!opened, "A held Go to chat cannot open another chat's approval");
  clickAcross($("#otherChat button"), () => waiting("second"));
  check(opened === "second", "Go to chat still opens the same waiting chat");

  const screens = [
    ["review", "#stopReview", reviewPage, reviewControls],
    ["merge", "#stopMerge", (data, _, submit) => mergePage(data, submit), mergeControls],
    ["port", "#pausePort", portPage, portControls]
  ];
  for (const [action, selector, page, controls] of screens) {
    $("#" + action + "Tab").click();
    const button = $(selector);
    const sent = [];
    const submit = (path, body) => sent.push({path, id: body.id});
    function render(id) {
      const active = {id, action, events: [], cancellable: true, startedAt: Date.now()};
      const data = {active, workspace: ".", commands: {}, migrations: []};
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
  await illustrationThemes();
  await commandApprovals();
  await sessions();
  await reviews();
  exportsAndFormatting();
  migration();
  merge();
  workflowCancellation();
  actionCoverage();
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
