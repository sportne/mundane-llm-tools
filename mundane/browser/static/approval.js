import { renderPatch } from "./diff.js";
import { element } from "./format.js";

const $ = selector => document.querySelector(selector);
const modal = $("#approval");
const review = $("#reviewEdit");
const buttons = [$("#approveEdit"), $("#rejectEdit"), $("#stopEdit")];
let pending, available = false, sending = false;

// The policy names describe when Python asks for approval. For example, "never" means that
// a permitted write can proceed automatically.
export function permissions(data) {
  const automatic = data.policy === "never";
  const mode = { always: "Ask before writing", never: "Automatic writes", disabled: "Read only" };
  $("#policy").textContent = mode[data.policy];
  $(".badge").classList.toggle("automatic", automatic);
  $(".badge use").setAttribute("href", data.writable.length ? "#pencil" : "#lock");
  $("#writeCount").textContent = data.writable.length;
  $("#writable").textContent = data.writable.join("\n") || "No write access";
  $(".badge").title = automatic ? "The configured model can write in permitted directories without asking." : "";
  composerHint(data);
  $(".hint").classList.toggle("automatic", automatic);
}

export function composerHint({active, pendingInput, policy}, attachments, agentHint) {
  const running = active?.action === "chat";
  const hint = pendingInput ? "Resolve the pending message before sending another." :
    agentHint ? agentHint :
    running && attachments ? "Send attachments after this turn finishes." :
    running && active.direct ? "Enter to queue a question for the lead · Stop to change the brief" :
    running && active.cancellable && !active.stopping ? "Enter to choose Queue next or Steer · Shift + Enter for a new line" :
    active ? "Draft only while work is in progress" : "Enter to send · Shift + Enter for a new line";
  const warning = policy === "never" ? "Automatic writes enabled. Files can change without a preview. " : "";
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
    sending ? "Waiting for confirmation…" : pending?.dependency ? "Dependency request · " + pending.dependency :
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
  $("#approveEdit").lastChild.textContent = change.dependency ? "Approve dependency" : "Approve and save";
  $("#approvalTitle").textContent = change.dependency ? "Review dependency change" : change.create ? "Review new file" : "Review file change";
  $("#editPath").textContent = change.path;
  $("#editType").textContent = (change.create ? "New file" : "Modified") + (change.crlf ? " · CRLF" : "");
  $("#added").textContent = "+" + change.added;
  $("#removed").textContent = "−" + change.removed;
  renderPatch($("#diff"), change.diff, ["Original", "Proposed"]);
  for (const button of buttons) {
    // The handler remembers the proposal that created it. Guard against a second click or a
    // replaced proposal. Only the IDs and the decision go back to Python.
    button.onclick = async event => {
      if (!available || sending || change.id !== pending?.id || event.detail > 1) return;
      sending = true;
      try {
        if (button.id === "stopEdit") await submit("cancel", {id: change.turn});
        else await submit("approval", {turn: change.turn, id: change.id, approved: button.id === "approveEdit"});
      } finally {
        sending = false;
        approvalControls(available, false);
      }
    };
  }
  if (visible) show();
  $("#diff").scrollTop = 0;
  $("#diff").scrollLeft = 0;
}

export function writeLabel(status) {
  return { saved: "Saved", rejected: "Rejected", failed: "Write failed",
    expired: "Expired", unchanged: "Unchanged" }[status] || status;
}

// An approval grants permission. The tool can still fail, so show the outcome Python
// recorded for each attempted change.
export function writeReceipts(answer, writes, collapse = false) {
  if (collapse && writes.length && writes.every(item => ["saved", "unchanged", "rejected"].includes(item.write))) {
    const details = element("details", undefined, "writeDetails");
    details.append(element("summary", writes.length === 1 ? "1 file operation" : writes.length + " file operations"));
    answer.append(details);
    answer = details;
  }
  for (const {write, change, text} of writes) {
    const box = element("div", undefined, "receipt " + write);
    box.append(element("strong", writeLabel(write)));
    if (change) box.append(element("code", change.path));
    if (change && write === "saved") {
      box.append(element("span", "+" + change.added + "  −" + change.removed));
    }
    if (!change || write === "failed") box.append(element("div", text));
    answer.append(box);
  }
}
