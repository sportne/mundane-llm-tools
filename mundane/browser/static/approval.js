import { renderPatch } from "./diff.js";
import { element } from "./format.js";
import { guardAction, guardActions } from "./live.js";

const $ = selector => document.querySelector(selector);
const modal = $("#approval");
const review = $("#reviewEdit");
const buttons = [$("#approveEdit"), $("#rejectEdit"), $("#stopEdit")];
let pending, available = false, sending = false;
for (const button of [review, $("#pendingPort"), $("#mergePending")]) {
  guardActions(button, () => [pending?.id]);
}

export const commandAccess = "Project commands can read and change files outside file grants. Output goes to the model.";
export const commandIntent = command => command.writes ? "Rewrites source files" : "No source rewrites declared";
export const commandScope = data => data.commandHost + " · " + data.commandDirectory;

export function immediateCommands(data, names = data.tools || []) {
  return names.filter(name => data.chatCommands?.[name]?.permission === "allow");
}

// The policy names describe when Python asks for approval. For example, "never" means that
// a permitted write can proceed automatically.
export function permissions(data) {
  const immediate = immediateCommands(data);
  const ask = data.tools.filter(name => data.chatCommands?.[name]?.permission === "ask");
  const commands = immediate.length + ask.length;
  const automatic = data.policy === "never" || Boolean(immediate.length);
  const details = [immediate.length && "Runs immediately · " + immediate.join(", "),
    ask.length && "Asks each time · " + ask.join(", "), commandScope(data), commandAccess].filter(Boolean).join("\n");
  const mode = { always: "Ask before writing", never: "Automatic writes",
    disabled: data.roots.length ? "Read only" : "No file access" };
  const filePolicy = data.policy === "disabled" && data.roots.length ? "File tools read only" : mode[data.policy];
  $("#policy").textContent = commands ?
    (immediate.length ? immediate.length + " automatic" + (ask.length ? " · " + ask.length + " ask" : "") :
      "Ask before running") : filePolicy;
  $(".badge").classList.toggle("automatic", automatic);
  $(".badge use").setAttribute("href", data.writable.length || commands ? "#pencil" : "#lock");
  $("#commandAccess").hidden = !commands;
  $("#commandAccess").textContent = commands ? details : "";
  $("#rootCount").textContent = data.roots.length;
  $("#roots").textContent = [data.roots.join("\n") || "No readable roots granted",
    ...(data.readGrantNotes || [])].join("\n");
  const writable = data.configuredWritable ?? data.writable;
  $("#writeCount").textContent = writable.length;
  $("#writable").textContent = [writable.join("\n") || "No writable roots granted",
    mode[data.policy], ...(data.writeGrantNotes || [])].join("\n");
  $(".badge").title = commands ? details + "\nFile tools · " + mode[data.policy] :
    automatic ? "The configured model can write in permitted directories without asking." : "";
  composerHint(data);
  $(".hint").classList.toggle("automatic", automatic);
}

export function composerHint(data, attachments, agentHint) {
  const {active, pendingInput, policy} = data;
  const running = active?.action === "chat";
  const hint = pendingInput ? "Resolve the pending message before sending another." :
    agentHint ? agentHint :
    running && attachments ? "Send attachments after this turn finishes." :
    running && active.direct ? "Enter to queue a question for the lead · Stop to change the brief" :
    running && active.cancellable && !active.stopping ? "Enter to choose Queue next or Steer · Shift + Enter for a new line" :
    active ? "Draft only while work is in progress" : "Enter to send · Shift + Enter for a new line";
  const immediate = immediateCommands(data);
  const warning = (immediate.length ? "Runs immediately · " + immediate.join(", ") + ". " + commandAccess + " " : "") +
    (policy === "never" ? "Automatic writes enabled. Files can change without a preview. " : "");
  $("#composerHint").textContent = warning + hint;
}

function show() {
  if (!pending || modal.open) return;
  modal.showModal();
  $("#diff").focus();
}

// Closing the dialog only hides the preview. The same pending proposal can be reopened
// until the server receives a decision or ends the turn.
review.onclick = show;
$("#hideEdit").onclick = () => modal.close();

export function approvalControls(online, busy) {
  available = online && !busy;
  for (const button of buttons) button.disabled = !pending || !available || sending;
  $("#approvalInfo").textContent = !online ? "Connection lost. Waiting for the current proposal…" :
    sending ? "Waiting for confirmation…" : approvalDescription();
}

function approvalDescription() {
  return pending?.dependency ? "Dependency request · " + pending.dependency :
      pending?.command ? commandAccess + " Approval applies once." :
      pending?.affectsSeries ? "Rejecting discards other unsaved drafts in this series and requires fresh analysis. Stop to keep the drafts." :
      pending?.mergeWorkspace ? "Approval saves only this file. Stop to keep the draft for later." :
      "Approval applies only to this change. Reject skips it and lets work continue.";
}

// Repeated state updates can contain the same proposal. Only rebuild the preview for a new
// ID so the reader keeps their place while inspecting a file.
export function showProposal(change, submit, visible = true) {
  if (change?.id === pending?.id) return;
  modal.close();
  pending = change;
  review.hidden = !pending;
  $("#editWorkspace").hidden = !change?.mergeWorkspace;
  $("#editWorkspace").textContent = change?.mergeWorkspace || "";
  if (!pending) {
    $("#diff").replaceChildren();
    modal.querySelector(".diffModes").replaceChildren();
    return;
  }
  review.lastChild.textContent = change.command ? "Review pending command" : "Review pending change";
  $("#diff").setAttribute("aria-label", change.command ? "Command to run" : "Proposed file changes");
  if (change.command) {
    const command = change.command;
    $("#approveEdit").lastChild.textContent = "Run once";
    $("#approvalTitle").textContent = "Run " + change.name + "?";
    $("#editPath").textContent = change.destination;
    $("#editType").textContent = "Directory · " + change.directory + "\nTimeout · " + command.timeout_seconds +
      " s · Output limit · " + command.output_limit + " bytes · " + commandIntent(command);
    $("#added").textContent = $("#removed").textContent = "";
    modal.querySelector(".diffModes").replaceChildren();
    modal.classList.remove("split");
    $("#diff").replaceChildren(element("pre", JSON.stringify(command.argv)));
  } else {
    $("#approveEdit").lastChild.textContent = change.dependency ? "Approve dependency" : "Approve and save";
    $("#approvalTitle").textContent = change.dependency ? "Review dependency change" : change.create ? "Review new file" : "Review file change";
    $("#editPath").textContent = change.path;
    $("#editType").textContent = (change.create ? "New file" : "Modified") + (change.crlf ? " · CRLF" : "");
    $("#added").textContent = "+" + change.added;
    $("#removed").textContent = "−" + change.removed;
    renderPatch($("#diff"), change.diff, ["Original", "Proposed"]);
  }
  for (const button of buttons) {
    // Another tab can resolve this proposal between pressing and releasing the button.
    guardAction(button, change.id, async id => {
      if (!available || sending || id !== pending?.id) return;
      sending = true;
      try {
        if (button.id === "stopEdit") await submit("cancel", {id: change.turn});
        else await submit("approval", {turn: change.turn, id, approved: button.id === "approveEdit"});
      } finally {
        sending = false;
        approvalControls(available, false);
      }
    });
  }
  $("#approvalInfo").textContent = approvalDescription();
  if (visible) show();
  $("#diff").scrollTop = 0;
  $("#diff").scrollLeft = 0;
}

export function writeLabel(status) {
  // A stopped command can have an unknown outcome even if it already changed files.
  return { saved: "Saved", rejected: "Rejected", failed: "Write failed",
    command: "Command", commandFailed: "Command warning", cleanup: "Cleanup warning",
    unknown: "Save outcome unknown", commandUnknown: "Command outcome unknown",
    expired: "Expired", unchanged: "Unchanged" }[status] || status;
}

export function recentWork(items = []) {
  const panel = $("#recentWork");
  panel.hidden = !items.length;
  const list = panel.querySelector("ol");
  list.replaceChildren();
  if (!items.length) return;
  panel.querySelector("summary").textContent = items.length === 1 ? "1 operation" : items.length + " operations";
  for (const item of [...items].reverse()) {
    const row = element("li");
    const time = new Date(item.at).toLocaleString();
    const label = recordedLabel(item.outcome);
    row.append(element("strong", label), " ", element("code", item.name),
      element("small", time + (item.state === "answered" ? "" : " · Turn interrupted")));
    list.append(row);
  }
}

function recordedLabel(status) {
  return {command: "Command passed", commandFailed: "Command did not pass"}[status] || writeLabel(status);
}

// An approval grants permission. The tool can still fail, so show the outcome Python
// recorded for each attempted change.
export function writeReceipts(answer, writes, collapse = false) {
  if (collapse && writes.length && writes.every(item => ["saved", "unchanged", "rejected"].includes(item.write))) {
    const details = element("details", undefined, "writeDetails");
    details.append(element("summary", writes.length === 1 ? "1 operation" : writes.length + " operations"));
    answer.append(details);
    answer = details;
  }
  for (const {write, change, text, historical, at} of writes) {
    const box = element("div", undefined, "receipt " + write);
    const label = historical ? recordedLabel(write) : writeLabel(write);
    box.append(element("strong", label));
    if (historical) box.append(element("small", "Recorded " + new Date(at).toLocaleString()));
    if (change) box.append(element("code", change.path));
    if (change && write === "saved") {
      box.append(element("span", "+" + change.added + "  −" + change.removed));
    }
    if (!change || write === "failed") box.append(element("div", text));
    answer.append(box);
  }
}
