import { ask } from "./port-prompts.js";
import { element } from "./format.js";
import { reportActions } from "./review.js";

const $ = selector => document.querySelector(selector);
let migration, selected;
const drafts = new Map();

function components(parent) {
  const parts = migration.components;
  if (!parts.length) return;
  const included = parts.filter(p => !p.excluded);
  const done = included.filter(p => p.status === "complete").length;
  const meter = element("progress");
  meter.value = done / (included.length || 1);
  meter.setAttribute("aria-label", "Components completed");
  parent.append(element("h2", done + " / " + included.length + " complete · Integration " + (migration.final || "pending")), meter);
  const list = element("div", undefined, "componentList");
  const detail = element("div");
  const grid = element("div", undefined, "componentGrid");
  grid.append(list, detail);
  parent.append(grid);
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
    area.append(element("p", "Unconfirmed operation · " + m.operation + ". Resume to reconcile before continuing.", "error"));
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

export function portPage(data, dispatch, submit) {
  const send = (task, options = {}) => dispatch("port", {task, ...options});
  $("#layout").hidden = $("#toggle").hidden = $("#toggleSessions").hidden = true;
  $("#port").hidden = false;
  $("#policy").textContent = "Migration · " + (data.model || "Setup only");
  $("#portScope").textContent = data.workspace + "\n\nConfigured checks · " + (data.commands.join(", ") || "None") +
    "\nCommand approval · " + data.execution + (data.commands.length ? "\nProject code can access files outside directory grants." : "");
  if (!data.migrations.length) $("#newMigration").open = true;
  $("#createPort").onclick = () => send("create", {name: $("#portName").value.trim(),
    source: $("#fromDir").value.trim(), target: $("#toDir").value.trim()});
  $("#reloadPorts").onclick = () => send("list");
  const next = "migration" in data ? data.migration : migration;
  const changed = migration?.name !== next?.name;
  if (changed) {
    if (data.migration) $("#newMigration").open = false;
    selected = null;
    const field = $("#instructions");
    if (migration) drafts.set(migration.name, field.value);
    field.value = drafts.get(next?.name) || "";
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
  if (data.demo && migration?.name === "Inventory" && !data.active && !last?.error && !migration.approved) {
    status.replaceChildren(element("p", "Scripted demo · " + (migration.components.length ?
      "Review the saved plan to try file approvals." :
      "Start with “Build and review plan” to try file approvals. The demo uses disposable files.")));
  } else status.replaceChildren(element("p", data.active ? data.active.stopping ? "Pausing…" :
    data.approval ? "Waiting for your response" : last.events.at(-1)?.text.slice(0, 140) || "Loading…" :
    last?.error || last?.message || "", data.active ? "status" : last?.error ? "error" : ""));
  ask(data.approval?.prompt ? data.approval : null, migration, submit);
  $("#pausePort").onclick = () => submit("cancel", {id: data.active.id});
  $("#pendingPort").hidden = !data.approval?.path;
  $("#pendingPort").onclick = () => $("#reviewEdit").click();
  $("#portActions").hidden = !migration || !data.model || Boolean(data.active);
  $("#repairs").hidden = $("#reapprove").hidden = !migration?.approved;
  $("#plan").hidden = Boolean(migration?.approved);
  const hasPlan = migration?.components.length > 0;
  $("#plan").textContent = hasPlan ? "Edit plan only" : "Plan only";
  $("#resume").textContent = migration?.approved ? "Resume" : hasPlan ? "Review and start" : "Build and review plan";
  $("#resume").title = migration?.approved ? "Continue from the saved checkpoint using existing approvals." :
    "Review the plan, then choose how to run it and approve file changes.";
  $("#resume").hidden = migration?.final === "complete" &&
    migration.components.every(p => p.excluded || p.status === "complete");
  for (const task of ["plan", "resume", "reapprove", "instruct", "repair"]) {
    $("#" + task).onclick = () => {
      const args = {name: migration.name};
      if (["instruct", "repair"].includes(task)) args.text = $("#instructions").value.trim();
      send(task, args);
    };
  }
  activity(last);
}

export function portControls(data, busy) {
  for (const button of document.querySelectorAll("#port .rail button, #portActions button")) {
    button.disabled = busy || Boolean(data.active);
  }
  $("#questionBox").disabled = busy || !data.approval?.prompt || data.active?.stopping === true;
  $("#pausePort").hidden = !data.active;
  $("#pausePort").disabled = busy || !data.active?.cancellable || data.active.stopping;
}
