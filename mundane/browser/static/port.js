import { ask, hasAnswerDraft } from "./port-prompts.js";
import { element, reportActions } from "./format.js";
import { guardAction, guardActions } from "./live.js";

const $ = selector => document.querySelector(selector);
// migration holds the latest checkpoint summary from Python. The selected component and
// unsent instruction drafts belong to this page.
let migration, selected;
const migrationOwner = () => [migration?.name, migration?.updated];
guardActions($("#port .bar"), migrationOwner);
guardActions($("#portActions"), migrationOwner);
const drafts = new Map();

export function hasMigrationDraft() {
  return hasAnswerDraft() || Boolean($("#instructions").value.trim()) ||
    [...drafts.values()].some(text => text.trim());
}

// These are the report's current verification rows. Keep baseline and earlier results
// in the expandable history below, even when a command is no longer configured.
function verification() {
  const row = element("div", undefined, "verification");
  for (const {name, status, reason} of migration.verification) {
    const outcome = element("div");
    outcome.append(element("strong", name + " · " + (status === "unrun" ? "not run" : status.replace("_", " "))));
    if (!["passed", "unrun"].includes(status)) outcome.className = "error";
    if (reason) outcome.append(element("small", reason));
    row.append(outcome);
  }
  return row;
}

function components(parent) {
  const parts = migration.components;
  if (!parts.length) return;
  const included = parts.filter(p => !p.excluded);
  const done = included.filter(p => p.status === "complete").length;
  const meter = element("progress");
  meter.value = done / (included.length || 1);
  meter.setAttribute("aria-label", "Components completed");
  const review = migration.final === "review" ? "in progress" : migration.final || "pending";
  parent.append(element("h2", done + " / " + included.length + " components complete · Integration review " + review), meter);
  if (migration.approved && migration.verification?.length) parent.append(verification());
  const list = element("div", undefined, "componentList");
  const detail = element("div");
  const grid = element("div", undefined, "componentGrid");
  grid.append(list, detail);
  parent.append(grid);
  // Changing the selection only updates the details beside the list. Dependency buttons use
  // this same function to jump to a related component.
  function select(part) {
    selected = part.id;
    [...list.children].forEach((button, i) => button.setAttribute("aria-pressed", String(parts[i] === part)));
    detail.replaceChildren(element("strong", part.description));
    for (const [label, paths] of [["Source", part.sources], ["Destination", part.targets]]) {
      detail.append(element("p", label), element("code", paths.join("\n")));
    }
    if (part.depends.length) {
      detail.append(element("p", "Depends on"));
      for (const key of part.depends) {
        const jump = element("button", "↳ " + key);
        const dependency = parts.find(p => p.id === key);
        jump.disabled = !dependency;
        jump.onclick = () => select(dependency);
        detail.append(jump);
      }
    }
    if (part.summary || part.reason) detail.append(element("p", part.reason || part.summary));
  }
  for (const part of parts) {
    const button = element("button", part.id);
    button.append(element("small", part.excluded ? "excluded" : part.status));
    button.onclick = () => select(part);
    list.append(button);
  }
  select(parts.find(p => p.id === selected) || parts[0]);
}

// Keep details nodes alive while check statuses, output and reports change.
function updateText(node, value) {
  if (node.textContent !== value) node.textContent = value;
}

// The browser remembers whether a details element is open. Reuse it by key so a reader
// inspecting output can keep it expanded through later updates.
function checks(items) {
  const list = $("#migrationChecks");
  const old = new Map([...list.children].map(box => [box.dataset.key, box]));
  let index = 0;
  for (const [position, check] of items.entries()) {
    // Baselines are keyed by command. Subsequent checks are append-only.
    const key = check.baseline ? "baseline-" + check.name : String(index++);
    let box = old.get(key);
    if (!box) {
      box = element("details");
      box.dataset.key = key;
      box.append(element("summary"), element("pre"));
    }
    old.delete(key);
    if (list.children[position] !== box) list.insertBefore(box, list.children[position] || null);
    const label = check.baseline ? "Baseline" : check.current ? "Current" : "Earlier";
    updateText(box.firstChild, label + " · " + check.name + " · " + check.status);
    updateText(box.lastChild, [check.reason, check.comparison, check.output].filter(Boolean).join("\n") || "No output");
  }
  for (const box of old.values()) box.remove();
}

function draw(planning, changed) {
  const area = $("#migrationSummary");
  const paths = $("#migrationPaths");
  const report = $("#migrationReport");
  const downloads = $("#migrationDownloads");
  if (changed) {
    paths.open = report.open = false;
    $("#migrationChecks").replaceChildren();
  }
  const m = migration;
  const showReport = m && (m.components.length || m.approved);
  paths.hidden = !m;
  report.hidden = downloads.hidden = !showReport;
  area.replaceChildren();
  $("#portTitle").textContent = m?.name || "Migration dashboard";
  if (!m) {
    area.append(element("p", "Choose a saved migration or enter two existing, separate directories inside the workspace."));
    return;
  }
  updateText(paths.querySelector("pre"), m.source + "\n→ " + m.target);
  area.append(element("p", m.objective || "Start a plan to describe the migration and choose a test strategy."));
  if (m.approved) area.append(element("p", "Mode · " + m.mode + "   /   Write approval · " + m.policy));
  if (["pending", "unknown"].includes(m.checkpoint)) {
    const hint = m.needsReapproval ? "Use Change approvals to reconcile this unattended command." :
      "Port checks this operation first and may continue automatically.";
    area.append(element("p", "Unconfirmed operation · " + m.operation + ". " + hint, "error"));
  }
  if (!planning) components(area);
  checks(showReport ? m.checks : []);
  if (!showReport) return;
  const text = report.querySelector("pre");
  if (changed || text.textContent !== m.report || !downloads.childElementCount) {
    updateText(text, m.report);
    downloads.replaceChildren();
    reportActions(downloads, m.report, "migration.md");
  }
}

let logId, logSize = 0, planning;
// Python keeps a limited list of recent events. eventStart counts entries already dropped.
// Use that offset to add just the new events, newest first.
function activity(last) {
  const log = $("#portLog");
  if (logId !== last?.id) {
    logId = last?.id;
    logSize = 0;
    log.replaceChildren();
  }
  const events = last?.events || [];
  if (!events.length) return;
  if (!logSize) log.append(element("h2", "Activity"));
  const start = last.eventStart || 0;
  logSize = Math.max(logSize, start);
  while (logSize < start + events.length) {
    log.firstChild.after(element("pre", events[logSize++ - start].text));
  }
  while (log.childElementCount > events.length + 1) log.lastChild.remove();
  log.firstChild.textContent = start ? "Recent activity" : "Activity";
}

function commandScope(data, record) {
  const commands = Object.entries(data.commands);
  const baseline = record?.baseline ?? data.baseline ?? [];
  if (!commands.length && !baseline.length) return "";
  const host = data.workerSource ? "Worker · " + data.workerSource : data.host ? "SSH · " + data.host : "Local";
  const labels = {allow: "Runs immediately", ask: "Asks for this migration", approved: "Approved for this migration"};
  const lines = commands.map(([name, cmd]) => {
    const policy = record?.commandPolicy?.[name] ?? cmd.permission;
    return name + " · " + (labels[policy] ?? policy) + (cmd.writes ? " · Rewrites source files" : "");
  });
  return [host + " · " + (record?.target || "Migration destination"), "Baseline · " + (baseline.join(" → ") || "None"),
    ...lines, "Project code can access files outside directory grants."].join("\n");
}

// All migration tasks use the same action route. Only migration jobs may
// update the dashboard's progress or prompt for a decision.
export function portPage(data, dispatch, submit) {
  // The three dots copy the fields from options into a new object alongside task. For
  // example, opening a migration also supplies its name.
  const send = (task, options = {}) => dispatch("port", {task, ...options});
  if (!data.migrations.length) $("#newMigration").open = true;
  $("#createPort").onclick = () => send("create", {name: $("#portName").value.trim(),
    source: $("#fromDir").value.trim(), target: $("#toDir").value.trim()});
  $("#reloadPorts").onclick = () => send("list");
  // An omitted field means the checkpoint has not changed since our last request. An
  // explicit null clears the selection. Keep those cases distinct.
  const next = "migration" in data ? data.migration : migration;
  const scope = commandScope(data, next);
  $("#portScope").textContent = data.workspace + "\nModel · " + data.model +
    "\n\n" + (scope || "No configured checks.");
  const changed = migration?.name !== next?.name;
  if (changed) {
    if (data.migration) $("#newMigration").open = false;
    selected = null;
    const field = $("#instructions");
    if (migration) drafts.set(migration.name, field.value);
    field.value = drafts.get(next?.name) || "";
    drafts.delete(next?.name);
  }
  const isPlan = ["dryRun", "plan"].includes(data.approval?.kind);
  if (next !== migration || planning !== isPlan) {
    migration = next;
    planning = isPlan;
    draw(planning, changed);
  }
  const list = $("#migrationList");
  list.replaceChildren();
  for (const row of data.migrations) {
    const button = element("button", row.name);
    const parts = row.name === migration?.name ? migration.components.filter(p => !p.excluded) : null;
    const done = parts ? parts.filter(p => p.status === "complete").length : row.done;
    const total = parts ? parts.length : row.total;
    button.append(element("small", total ? done + "/" + total : "New"));
    button.setAttribute("aria-pressed", String(row.name === migration?.name));
    button.onclick = () => send("open", {name: row.name});
    list.append(button);
  }
  const status = $("#portStatus");
  const last = data.active || data.result;
  status.hidden = Boolean(data.approval?.prompt);
  const paused = data.result?.pausedTask;
  // A plain resume starts conversion if no repair was saved. Unsubmitted text
  // belongs to the originating tab and must be reviewed before retrying.
  const draftTask = paused === "instruct" || (paused === "repair" && !migration?.repairPending);
  if (data.demo && migration?.name === "Inventory" && !data.active && !paused && !last?.error && !migration.approved) {
    status.replaceChildren(element("p", "Scripted demo · " + (migration.components.length ?
      "Review the saved plan to try file approvals." :
      "Start with “Build and review plan” to try file approvals. The demo uses disposable files.")));
  } else status.replaceChildren(element("p", data.active ? data.active.stopping ? "Pausing…" :
    data.approval?.path ? "Waiting for approval · " + data.approval.path : last.events.at(-1)?.text.slice(0, 140) || "Loading…" :
    last?.error || last?.message || "", data.active ? "status" : last?.error ? "error" : ""));
  if (draftTask) status.append(element("p", paused === "instruct" ?
    "Review your instructions and choose Assess instructions to retry." :
    "Review your diagnostics and choose Repair from diagnostics to retry."));
  // Workflow questions appear here in the dashboard. File proposals use the shared preview
  // that app.js already sent to approval.js.
  ask(data.approval?.prompt ? {...data.approval, scope} : null, migration, submit);
  $("#pausePort").hidden = !data.active;
  if (data.active) guardAction($("#pausePort"), data.active.id, id => {
    $("#portTitle").focus();
    submit("cancel", {id});
  });
  $("#pendingPort").hidden = !data.approval?.path;
  if (data.approval?.path) $("#stopEdit").textContent = "Pause migration";
  $("#pendingPort").onclick = () => $("#reviewEdit").click();
  const ready = migration && data.model && !data.active;
  $("#portActions").hidden = !ready || !migration.approved;
  $("#plan").hidden = !ready || migration.approved || Boolean(paused);
  const hasPlan = migration?.components.length > 0;
  $("#portScene").hidden = Boolean(data.active || data.approval || paused || hasPlan || migration?.approved);
  $("#plan").textContent = hasPlan ? "Edit plan only" : "Plan only";
  const resume = $("#resume");
  const resumeTask = migration?.needsReapproval ? "reapprove" : draftTask ? "draft" :
    ["plan", "reapprove"].includes(paused) ? paused : "resume";
  resume.hidden = !ready || (!paused && !migration.needsReapproval && migration.final === "complete" &&
    migration.components.every(p => p.excluded || p.status === "complete"));
  if (resumeTask === "reapprove") {
    resume.textContent = "Change approvals";
    resume.title = migration?.needsReapproval ?
      "Review permissions and reconcile the unknown command outcome before continuing." :
      "Choose new approvals and retry deferred components.";
  } else if (resumeTask === "draft") {
    resume.textContent = "Return to draft";
    resume.title = "Return to your draft without running the migration.";
  } else if (resumeTask === "plan") {
    resume.textContent = "Continue planning";
    resume.title = "Continue planning without running the migration.";
  } else if (migration?.approved) {
    resume.textContent = migration.repairPending ? "Continue repair" : "Run with saved approvals";
    resume.title = "Continue from the saved checkpoint using existing approvals.";
  } else {
    resume.textContent = hasPlan ? "Review and start" : "Build and review plan";
    resume.title = "Review the plan, then choose how to run it and approve file changes.";
  }
  const name = migration?.name;
  guardActions(resume, () => [...migrationOwner(), resumeTask]);
  resume.onclick = () => {
    if (resume.hidden) return;
    if (resumeTask === "draft") return $("#instructions").focus();
    send(resumeTask, {name});
  };
  $("#reapprove").hidden = resumeTask === "reapprove";
  for (const task of ["plan", "reapprove", "instruct", "repair"]) {
    $("#" + task).onclick = () => {
      const args = {name: migration.name};
      if (["instruct", "repair"].includes(task)) args.text = $("#instructions").value.trim();
      send(task, args);
    };
  }
  activity(last);
}

// Disable the question box as a group using its fieldset. Answering a pending prompt must
// remain possible while the job is waiting for that answer.
export function portControls(data, busy) {
  for (const button of document.querySelectorAll("#port .rail button, #portActions button, #plan, #resume")) {
    button.disabled = busy || Boolean(data.active);
  }
  $("#questionBox").disabled = busy || !data.approval?.prompt || data.active?.stopping === true;
  $("#pausePort").disabled = busy || !data.active?.cancellable || data.active.stopping;
}
