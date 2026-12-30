// Run the production modules and markup in a real browser without a model or workspace.
import { serialize } from "/conversation.js";
import { portPage } from "/port.js";
import { format } from "/format.js";

const $ = selector => document.querySelector(selector);
const results = [];
let finished = false;
function check(value, label) {
  if (!value) throw Error(label);
  results.push("PASS  " + label);
}

async function until(predicate) {
  const end = performance.now() + 5000;
  while (!predicate()) {
    if (performance.now() > end) throw Error("Timed out waiting for " + predicate);
    await new Promise(resolve => setTimeout(resolve, 20));
  }
}

async function sessions() {
  const state = {
    name: "Fixture", workspace: ".", roots: ["."], writable: [], policy: "disabled",
    tools: [], services: {}, sessions: [], model: "Offline", window: 1000, used: 0,
    revision: 0, conversation: 0, turns: [], pageSize: 24, activity: null
  };
  function switchChat() {
    state.conversation = ++state.revision;
    state.turns = [];
    state.activity = null;
  }
  let decision;
  window.fetch = async (url, options) => {
    if (finished) return new Promise(() => {}); // Leave the last scheduled poll idle.
    if (url === "/api/action") {
      if (JSON.parse(options.body).action === "new") {
        switchChat();
        // Simulate a response arriving after the next scheduled poll.
        if (state.conversation === 2) await new Promise(resolve => setTimeout(resolve, 1600));
      }
      return new Response(null, {status: 202});
    }
    if (url === "/api/approval") {
      decision = JSON.parse(options.body);
      const {question, writes, events} = state.active;
      writes.push({write: "rejected", change: {path: state.approval.path}, text: "User declined."});
      const error = "Model request failed";
      state.turns.push({question, writes, error, answer: null});
      state.activity = {events, error};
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
  await import("/app.js");
  const input = $("form textarea");
  await until(() => !input.disabled);
  const scene = () => $("#welcome img").src;
  const scenes = new Set([scene()]);
  input.value = "private draft";
  input.dispatchEvent(new Event("input"));
  switchChat(); // Another tab switched the shared conversation.
  await until(() => !$("#draftRecovery").hidden);
  check(!input.value && $("#send").disabled, "A remote switch cannot send the old draft in the new chat");
  scenes.add(scene());
  input.value = "new text";
  input.dispatchEvent(new Event("input"));
  check($("#restoreDraft").disabled, "Restoring cannot overwrite newer text");
  input.value = "";
  input.dispatchEvent(new Event("input"));
  $("#restoreDraft").click();
  check(input.value === "private draft" && $("#draftRecovery").hidden, "Recover a draft from another conversation");
  for (let i = 0; i < 2; i++) {
    const before = scene();
    $("#newChat").click();
    if (i === 0) $("#confirm").click();
    await until(() => scene() !== before && !$("#newChat").disabled);
    scenes.add(scene());
  }
  check(!input.value && $("#draftRecovery").hidden, "An explicit local discard clears the draft");
  check(scenes.size === 4, "Each welcome illustration appears once per cycle");
  switchChat();
  state.turns.push({retained: ["First", "Second"], question: null, answer: "Recap", writes: []});
  for (let i = 1; i <= 24; i++) state.turns.push({question: String(i), answer: "Done", writes: []});
  $("#refreshList").click();
  await until(() => $("#range").textContent === "2–25 of 25");
  check($("#events").textContent === "Session loaded", "Loaded sessions have no live activity");
  $("#older").click();
  await until(() => $("#transcript .summary"));
  check($("#range").textContent === "1–1 of 25" && $("#transcript").textContent.includes("Saved summary") &&
    [...document.querySelectorAll("#transcript .question")].map(n => n.textContent).join() === "First,Second",
    "The short oldest page labels retained instructions separately from the summary");
  $("#newer").click();
  await until(() => $("#range").textContent === "2–25 of 25");
  state.active = {action: "chat", id: 7, question: "Edit", cancellable: true, events: [{text: "Checking file"}],
    writes: [{write: "saved", change: {path: "first.py", added: 1, removed: 0}}]};
  state.approval = {turn: 7, id: "second", path: "second.py", added: 1, removed: 1, diff: "@@ -1 +1 @@\n-old\n+new"};
  state.revision++;
  $("#refreshList").click();
  await until(() => $("#approval").open);
  check($("#pending .receipt.saved code").textContent === "first.py", "Earlier writes stay visible during approval");
  $("#approval .diffModes button:last-child").click();
  check($("#diff .diffPair .minus") && $("#diff .diffPair .plus"), "Side-by-side preview shows both revisions");
  $("#hideEdit").click();
  $("#older").click();
  await until(() => $("#range").textContent === "1–1 of 25");
  $("#reviewEdit").click();
  $("#rejectEdit").click();
  await until(() => $("#range").textContent === "3–26 of 26");
  check(decision.turn === 7 && decision.id === "second" && decision.approved === false, "Reject the displayed proposal");
  check($("#events .failed") && $("#transcript .receipt.saved") && $("#transcript .receipt.rejected") && $("#transcript .error"),
    "A failed turn retains receipts separately from progress");
  state.revision++;
  state.result = {action: "refresh", message: "Sessions refreshed."};
  $("#refreshList").click();
  await until(() => $("#events").textContent.includes("Sessions refreshed."));
  check($("#events").textContent.includes("Checking file") && $("#transcript").children.length === 24,
    "A poll without new turns retains the last activity and current page");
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
}

try {
  await sessions();
  exportsAndFormatting();
  migration();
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
