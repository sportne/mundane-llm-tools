// A draft belongs to this tab. An accepted input belongs to the live chat
// until the server includes, starts, holds or removes it.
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

// A poll can replace a job or pending message between pressing and
// releasing a button. Never apply that click to its successor.
export function guardAction(button, id, action) {
  button.onpointerdown = () => { button.dataset.pressed = id; };
  button.onclick = event => {
    if (event.detail > 1 || (event.detail && button.dataset.pressed !== String(id))) {
      event.preventDefault();
      return;
    }
    action?.();
  };
}

export function chooseInput(state, text, submit) {
  const {conversation, active} = state;
  const turn = active.id;
  const send = action => {
    choice.close();
    const body = {action, id: crypto.randomUUID(), conversation, turn, text};
    if (action === "steer") body.round = Number(choice.dataset.round);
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
  // A dialog opened during tools can bind to the first available round.
  // Once bound, never retarget it while the user is deciding.
  if (!choice.dataset.round && active.steerRound) choice.dataset.round = active.steerRound;
  queue.disabled = locked;
  const changed = active.steerRound && String(active.steerRound) !== choice.dataset.round;
  steer.disabled = locked || !active.steerRound || changed || Boolean(approval);
  $("#steerHint").textContent = changed ? "The model started another round. Reopen this dialog to steer it." :
    active.queued ? "Available once the model starts working." :
    approval ? "Approve or reject the pending edit first." :
    !active.steerRound ? "Unavailable during tool use and the final answer-only request." :
    active.lastToolRound ? "Revise this answer after the current request. No more tools can run." :
    "Revise the current question. Mundane will wait for the model request to finish and try again.";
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
    queued ? "Queued for the next turn" : item.removable ? "Waiting to steer this answer" : "Applying direction";
  if ($("#inputStatus").textContent !== status) $("#inputStatus").textContent = status;
  if (preview.textContent !== item.text) {
    preview.textContent = item.text;
    preview.scrollTop = 0;
  }
  $("#inputReason").textContent = item.reason || "";
  remove.disabled = locked || !item.removable;
  guardAction(remove, item.id, () => submit("input", {action: "remove", id: item.id, conversation}));
  send.hidden = !item.held || !queued;
  send.disabled = locked || !item.sendable;
  guardAction(send, item.id, () => submit("input", {action: "send", id: item.id, conversation, revision}));
}
