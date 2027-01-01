// A draft belongs to this tab. An accepted input belongs to the live chat
// until the server includes, starts, holds or removes it.
import { guardAction } from "./live.js";

const $ = selector => document.querySelector(selector);
const choice = $("#inputChoice");
const queue = $("#queueInput");
const steer = $("#steerInput");
const preview = $("#inputPreview");
const cancel = $("#cancelInput");
const remove = $("#removeInput");
const send = $("#sendHeld");
cancel.onclick = () => choice.close();
choice.onclose = () => {
  if (choice.open) return;
  $("#inputText").textContent = "";
  queue.onclick = steer.onclick = null;
};

export function chooseInput(state, text, submit) {
  const {conversation, active} = state;
  const turn = active.id;
  const send = action => {
    choice.close();
    const body = {action, id: crypto.randomUUID(), conversation, turn, text};
    if (action === "steer") {
      body.round = Number(choice.dataset.round);
      if (choice.dataset.stage === "tools") body.afterTools = true;
      if (choice.dataset.stage === "agents") body.duringAgents = true;
    }
    submit("input", body);
  };
  queue.onclick = () => send("queue");
  steer.onclick = () => send("steer");
  choice.dataset.turn = turn;
  choice.dataset.round = "";
  $("#inputText").textContent = text;
  configureChoice(state, false);
  choice.showModal();
  $("#inputText").scrollTop = 0;
}

function configureChoice({active, approval}, locked) {
  // A dialog can bind to the first opportunity to steer. Once bound,
  // never change what the choice means while the user is deciding.
  const stage = active.steerAgents ? "agents" : active.steerAfterTools ? "tools" : "model";
  if (!choice.dataset.round && active.steerRound) {
    choice.dataset.round = active.steerRound;
    choice.dataset.stage = stage;
  }
  queue.disabled = locked;
  $("#queueInput strong").textContent = active.direct ? "Queue for the lead" : "Queue next";
  $("#steerNote").textContent = active.direct ? "Stop this assignment to change its brief." :
    "Steering cannot undo edits or change permissions. Use Stop to interrupt work.";
  steer.hidden = Boolean(active.direct);
  const changed = active.steerRound && (String(active.steerRound) !== choice.dataset.round || stage !== choice.dataset.stage);
  steer.disabled = locked || steer.hidden || !active.steerRound || changed || Boolean(approval);
  $("#steerInput strong").textContent = active.steerAfterTools ? "Steer after tools" : "Steer";
  $("#steerHint").textContent = changed ? "Work has moved on. Reopen this dialog to steer the next request." :
    active.queued ? "Available once the model starts working." :
    approval ? "Approve or reject the pending request first." :
    !active.steerRound ? "Unavailable now. The final answer-only request cannot be steered." :
    active.steerAgents ? "Interrupt the active agent, skip waiting assignments and redirect the lead. " +
      (active.lastToolRound ? "Only the final answer can change." : "Completed work remains available to the lead.") :
    active.steerAfterTools ? "The current batch of tools will finish, including approved edits. " +
      (active.lastToolRound ? "Only the final answer can change." : "Apply this direction to the next model request.") :
    active.lastToolRound ? "Redirect this turn. Only the final answer can change. No more tools can run." :
    "Interrupt the current model request and ask again with this direction.";
}

export function inputControls(state, locked, submit, notice) {
  const {active, pendingInput: item, conversation, revision} = state;
  if (choice.open) {
    if (!active?.cancellable || String(active.id) !== choice.dataset.turn || active.stopping || item) {
      choice.close();
      notice("This turn changed. Your message is still a draft.");
    } else configureChoice(state, locked);
  }
  $("#pendingInput").hidden = !item;
  if (!item) {
    preview.textContent = "";
    remove.onclick = send.onclick = null;
    return;
  }
  const queued = item.kind === "queue";
  const status = item.held ? (queued ? "Next question held" : "Direction not applied") :
    queued ? "Queued for the next turn" : !item.removable ? "Applying direction" :
    active?.steerAfterTools || state.approval ? "Waiting for the current tools to finish" : "Waiting to steer this answer";
  if ($("#inputStatus").textContent !== status) $("#inputStatus").textContent = status;
  if (preview.textContent !== item.text) {
    preview.textContent = item.text;
    preview.scrollTop = 0;
  }
  $("#inputReason").textContent = item.reason || "";
  remove.disabled = locked || !item.removable;
  guardAction(remove, item.id, id => submit("input", {action: "remove", id, conversation}));
  send.hidden = !item.held || !queued;
  send.disabled = locked || !item.sendable;
  guardAction(send, item.id, id => submit("input", {action: "send", id, conversation, revision}));
}
