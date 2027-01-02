// Only the current turn has a live preview. The activity list describes
// what actually ran, and the completed answer comes from the transcript.
import { activityItem, element } from "./format.js";
import { queueLabel } from "./live.js";

const $ = selector => document.querySelector(selector);
const labels = {
  draft: "Draft answer · May change",
  commentary: "Commentary",
  summary: "Reasoning summary",
  thinking: "Thinking…"
};

function duration(start, end) {
  if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end)) return "";
  const seconds = Math.max(0, Math.floor((end - start) / 1000));
  return seconds < 60 ? seconds + "s" : Math.floor(seconds / 60) + "m " + seconds % 60 + "s";
}

export function setupOutput(answer) {
  const status = element("div", undefined, "status");
  const elapsed = element("time");
  elapsed.setAttribute("aria-live", "off");
  status.append(element("span"), elapsed);
  const preview = element("div", undefined, "preview");
  preview.setAttribute("aria-live", "off");
  preview.tabIndex = 0;
  preview.hidden = true;
  answer.append(status, preview);
}

export function updateOutput({active, approval, pendingInput}, online) {
  if (active?.action !== "chat") return;
  const status = $("#pending .status span");
  if (!status) return;
  const waiting = pendingInput?.kind === "steer" && !active.steerAfterTools;
  const phase = !online ? "Reconnecting…" : active.stopping ? "Stopping…" :
    active.queued ? queueLabel(active) : approval ? "Waiting for your approval" :
    waiting ? "Waiting to apply your direction…" : null;
  const show = !phase && active.cancellable && !active.steerAfterTools && !active.steerAgents && !active.direct;
  const {kind, text} = (show && active.preview) || {};
  const current = (Object.hasOwn(labels, kind) && labels[kind]) || active.events.at(-1)?.text || "Starting…";
  const saves = active.writes?.filter(item => item.write === "saved").length || 0;
  const label = phase || (saves ? saves + (saves === 1 ? " edit saved · " : " edits saved · ") + current : current);
  if (status.textContent !== label) status.textContent = label;
  const elapsed = $("#pending .status time");
  const time = duration(active.startedAt, Date.now());
  if (elapsed.textContent !== time) elapsed.textContent = time;

  // Treat the preview as plain text, including incomplete Markdown. Never
  // render private reasoning even if a status unexpectedly carries text.
  const preview = $("#pending .preview");
  const value = ["draft", "commentary", "summary"].includes(kind) ? text || "" : "";
  if (preview.textContent === value) return;
  const follow = preview.scrollHeight - preview.clientHeight - preview.scrollTop < 24;
  preview.textContent = value;
  preview.hidden = !value;
  if (follow) preview.scrollTop = preview.scrollHeight;
}

export function updateActivity({active, activity, approval, result, count}) {
  const log = $("#events");
  const latest = active || activity;
  const details = $("#activityDetails");
  const failed = !active && (activity?.error || result?.error);
  const key = active ? "active-" + active.id : !latest ? "empty" : failed ? "failed" : "idle";
  // Preview snapshots change frequently. Leave the timeline alone until
  // an event arrives or an approval or job changes.
  const cursor = active && [active.eventStart, active.events.length, approval?.id, active.queued, active.stopping].join("/");
  if (active && details.dataset.key === key && log.dataset.cursor === cursor) return;
  log.dataset.cursor = cursor || "";
  if (details.dataset.key !== key) {
    details.open = Boolean(!latest || active || failed);
    details.querySelector("summary").hidden = !latest;
    details.dataset.key = key;
  }
  const summary = active?.stopping ? "Stopping…" : active?.queued ? "Queued" : approval ? "Waiting for approval" :
    active ? "In progress" : failed ? "Review the outcome" : "Response complete";
  const time = !active && activity && duration(activity.startedAt, activity.finishedAt);
  details.querySelector("summary").textContent = time ? summary + " · " + time : summary;
  log.replaceChildren();
  if (!active) {
    if (result?.error) log.append(activityItem(result.action === "chat" ? result.error : "Operation failed", result.finishedAt, "failed"));
    else if (result?.message) log.append(activityItem(result.message, result.finishedAt));
    if (activity) log.append(activityItem(activity.error ? "Turn ended" : "Response complete",
      activity.finishedAt, activity.error ? "failed" : ""));
    else if (!log.childElementCount) log.append(activityItem(count ? "Session loaded" : "Ready for a question",
      result?.action === "load" ? result.finishedAt : undefined));
  }
  if (!latest) return;
  if (approval) log.append(activityItem("Waiting for approval", approval.waitingAt, "busy"));
  for (const event of latest.events.slice().reverse()) {
    log.append(activityItem(event.text, event.at, log.childElementCount ? "" : "busy"));
  }
  if (!active || active.action === "chat") log.append(activityItem("Question received", latest.startedAt));
}
