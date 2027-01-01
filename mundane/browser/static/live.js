// This list uses summary data only. Inspecting another chat's status must
// never count as reading that chat's pending file or command approval.
import { element } from "./format.js";

const $ = selector => document.querySelector(selector);
const seen = new Map();
let directory, signature;

// A running job and its eventual result belong on the same screen.
export function jobPage(job) {
  const action = job?.action;
  if (action === "port" || action === "merge") return action;
  if (["compare", "review", "evidence"].includes(action)) return "review";
  return "chat";
}

// Buttons inherit the nearest action area's owner. Read stable IDs at both ends
// of a press: either a poll or a local selection can change the target.
const owners = new WeakMap();
export function guardActions(area, read) {
  owners.set(area, read);
}

export function guardAction(button, id, action) {
  guardActions(button, () => [id]);
  button.onclick = () => action?.(id);
}

let pointer, space;
function guardPress(event) {
  const button = event.target.closest?.("button");
  let area = button;
  while (area && !owners.has(area)) area = area.parentElement;
  if (!area) return;
  const owner = [button, area, ...owners.get(area)()];
  const matches = press => press?.length === owner.length && owner.every((value, i) => value === press[i]);
  if (event.type === "pointerdown") {
    pointer = {id: event.pointerId, owner};
    return;
  }
  if (event.type === "click") {
    // Keyboard and assistive activation have no preceding pointer press.
    if (!event.detail) return;
    // Only the most recent pointer can complete its press. Older browsers
    // expose click as a MouseEvent without a pointer ID.
    const same = event.pointerId === undefined || event.pointerId === pointer?.id;
    const valid = same && event.detail === 1 && matches(pointer?.owner);
    if (same) pointer = null;
    if (valid) return;
  } else if (event.type === "keydown") {
    if (!event.repeat && event.key === " ") space = owner;
    if (!event.repeat || ![" ", "Enter"].includes(event.key)) return;
  } else {
    if (event.key !== " ") return;
    const valid = matches(space);
    space = null;
    if (valid) return;
  }
  // Cancel native submission and stop the event before the button's handler.
  event.preventDefault();
  event.stopImmediatePropagation();
}
for (const type of ["pointerdown", "click", "keydown", "keyup"]) {
  document.addEventListener(type, guardPress, true);
}
document.addEventListener("pointercancel", event => {
  if (pointer?.id === event.pointerId) pointer = null;
}, true);

export function primaryChat() {
  return directory?.primary;
}

export function isOpen(id) {
  return directory?.chats.some(row => row.id === id);
}

export function queueLabel(job) {
  return "Queued · position " + job.position;
}

export function ownerOf(session) {
  return directory?.chats.find(row => row.selected === session)?.id;
}

export function sessionPath(state, id) {
  return state.sessionRoot + (id || "");
}

export function sessionLocation(state, id) {
  const label = id ? "Local session folder" : "Not saved yet. Local sessions folder";
  return label + "\n" + sessionPath(state, id);
}

export function openChats(data) {
  directory = data;
  for (const id of seen.keys()) {
    if (!data.chats.some(row => row.id === id)) seen.delete(id);
  }
}

function status(row) {
  if (row.status === "queued") return queueLabel(row);
  if (row.status === "waiting") return "Needs your attention";
  if (row.status === "stopping") return "Stopping…";
  if (row.status === "running") return "Working…";
  if (seen.has(row.id) && seen.get(row.id) < row.count) return "New reply";
  return row.dirty ? "Unsaved" : row.count + (row.count === 1 ? " turn" : " turns");
}

function label(row) {
  return status(row) + (row.pendingInput ? " · Pending input" : "");
}

export function liveControls(state, busy, change, close) {
  if (!directory || directory.limit < 2) return;
  const {chats, primary, limit, mode, parallelLimit} = directory;
  const selected = state.chatId;
  seen.set(selected, state.count);
  $("#openChats").hidden = false;
  $("#capacity").textContent = chats.length + " / " + limit;
  $("#chatMode").textContent = mode !== "parallel" ? "Jobs run in order" : parallelLimit === 1 ?
    "Jobs run in order under the token limit" : "Up to two read-only chats at once";
  const full = chats.length >= limit;
  $("#newChat").disabled = busy || full;
  $("#newChat").title = full ? "Close an idle chat to make room." : mode === "parallel" ?
    "Start a read-only chat with the configured defaults" : "Start another chat with the configured defaults";
  $("#newChat").onclick = () => change(null);
  const current = chats.find(row => row.id === selected);
  if (current && !state.selected) $("#chatName").textContent = current.name;

  const other = chats.find(row => row.id !== selected && row.status === "waiting");
  $("#otherChat").hidden = !other;
  if (other) {
    const text = other.name + " needs your attention";
    if ($("#otherChat span").textContent !== text) $("#otherChat span").textContent = text;
    guardActions($("#otherChat"), () => [other.id, jobPage(other)]);
    $("#otherChat button").onclick = () => change(other.id, jobPage(other));
    $("#otherChat button").disabled = busy;
  }
  // Keep keyboard focus and scroll position as activity events arrive.
  const list = $("#liveList");
  const key = JSON.stringify([selected, chats.map(row =>
    [row.id, row.selected, row.name, row.status, row.readonly, label(row)])]);
  if (key !== signature) {
    signature = key;
    const focus = list.contains(document.activeElement) ? document.activeElement.dataset.chat : null;
    list.replaceChildren();
    for (const row of chats) {
      const active = row.id === selected;
      const entry = element("div", undefined, active ? "entry current" : "entry");
      const button = element("button", undefined, "openChat");
      button.dataset.chat = row.id;
      button.setAttribute("aria-current", String(active));
      const title = element("span");
      const detail = label(row);
      const role = row.id === primary ? "Primary · " : mode === "parallel" && row.readonly ? "Read only · " : "";
      button.title = row.name + " · " + role + detail + "\n" + sessionLocation(state, row.selected);
      title.append(element("strong", row.name), element("small",
        role + detail, row.status !== "idle" || detail === "New reply" ? "liveStatus" : ""));
      button.append(title);
      button.onclick = () => change(row.id);
      entry.append(button);
      if (active && row.status === "idle") {
        const end = element("button", row.id === primary ? "Clear" : "Close", "endChat");
        end.title = end.textContent + " " + row.name;
        end.setAttribute("aria-label", end.title);
        end.onclick = () => close(row.id === primary);
        entry.append(end);
      }
      list.append(entry);
    }
    if (focus) [...list.querySelectorAll("[data-chat]")].find(button => button.dataset.chat === focus)?.focus({preventScroll: true});
  }
  for (const button of list.querySelectorAll("button")) {
    button.disabled = busy || button.dataset.chat === selected || (!button.dataset.chat && Boolean(state.active || state.pendingInput));
  }
}
