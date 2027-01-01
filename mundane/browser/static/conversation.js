import { downloadText } from "./format.js";
import { writeLabel } from "./approval.js";

// Only the visible page is formatted. Exports fetch every public turn on demand.
const $ = selector => document.querySelector(selector);
const transcript = $("#transcript");
const scroll = $("#scroll");
const latest = $("#latest");
const menu = $("#exportMenu");
let state, request, render, notice, start = 0, end = 0, generation = 0, loading = false;

// start is the first displayed turn number counting from zero. end is just past the last.
// Even on the newest page the reader can scroll up and need a way back down.
function latestControl() {
  if (!state) return;
  const single = state.count <= state.pageSize;
  latest.hidden = !state.count || (end >= state.count && scroll.scrollHeight - scroll.clientHeight - scroll.scrollTop <= 2);
  $("#paging").hidden = single && latest.hidden;
  $("#paging").classList.toggle("single", single);
}

scroll.addEventListener("scroll", latestControl);
// A ResizeObserver asks the browser to call us when the visible area or its contents change
// size, even if the user never touched the scroll bar.
const resize = new ResizeObserver(latestControl);
resize.observe(scroll);
resize.observe(transcript);

function pageControls() {
  latestControl();
  latest.disabled = loading;
  $("#older").disabled = loading || !start;
  $("#newer").disabled = loading || end >= state.count;
  $("#range").textContent = loading ? "Loading…" : (start + 1) + "–" + end + " of " + state.count;
}

function show(startAt, turns) {
  const fragment = document.createDocumentFragment();
  turns.forEach((turn, i) => fragment.append(render(turn, false, startAt + i)));
  start = startAt;
  end = start + turns.length;
  const pending = $("#pending");
  transcript.replaceChildren(fragment);
  if (pending) transcript.append(pending);
}

// URLSearchParams encodes the values after the question mark. Supplying a start position
// requests one page. Leaving it out requests the full transcript for export.
async function fetchTurns(data, offset) {
  const query = new URLSearchParams({conversation: data.conversation, count: data.count});
  if (offset !== undefined) query.set("start", offset);
  const result = await request("transcript?" + query, undefined, data.chatId);
  if (!result.ok) throw Error();
  return result.json();
}

export function currentPage() {
  return start;
}

export function restorePage(offset, top) {
  if (offset === start) scroll.scrollTop = top;
  else navigate(offset, false, top);
}

async function navigate(offset, atEnd, top) {
  // Remember which navigation this is. A newer navigation or conversation update can arrive
  // before the server responds and make these turns obsolete.
  const id = ++generation;
  loading = true;
  pageControls();
  try {
    const turns = await fetchTurns(state, offset);
    if (id !== generation) return;
    // Align pages to the newest entry. Only the oldest page can be short.
    const remainder = state.count % state.pageSize;
    show(offset, !offset && remainder ? turns.slice(0, remainder) : turns);
    // A live request is pinned after every page, outside its numbered entries.
    const pending = $("#pending");
    if (end < state.count && atEnd && pending) pending.previousElementSibling.scrollIntoView({block: "end"});
    else scroll.scrollTop = atEnd ? scroll.scrollHeight : top ?? 0;
    if (top === undefined) notice();
  } catch {
    if (id === generation) notice("Could not load this page. Check the latest chat and try again.");
  } finally {
    if (id === generation) {
      loading = false;
      pageControls();
    }
  }
}

$("#older").onclick = () => navigate(Math.max(0, start - state.pageSize), true);
$("#newer").onclick = () => navigate(end, false);
latest.onclick = () => {
  if (end < state.count) navigate(Math.max(0, state.count - state.pageSize), true);
  else scroll.scrollTop = scroll.scrollHeight;
};

// app.js passes in the latest state and the functions for requests, rendering and notices.
// Usually only the new turns need to be appended to the current page.
export function updateConversation(data, get, renderTurn, notify) {
  const reset = !state || data.reset || state.chatId !== data.chatId;
  state = data;
  request = get;
  render = renderTurn;
  notice = notify;
  if (reset || data.turns.length) {
    ++generation;
    loading = false;
    if (menu.open) menu.close();
    if (reset || data.turns.length === data.pageSize) {
      show(data.start, data.turns);
    } else if (data.start !== end) {
      // A new turn arrived while reading an older page. Fetch the missing context.
      navigate(Math.max(0, data.count - data.pageSize), true);
    } else {
      for (const turn of data.turns) {
        if (end - start === data.pageSize) {
          transcript.firstElementChild.remove();
          start++;
        }
        transcript.append(render(turn, false, end));
        end++;
      }
    }
  }
  pageControls();
  $("#exportChat").disabled = !data.count || Boolean(data.active);
}

// Build a download from the public turns supplied by Python. The visible page may contain
// only a small part of the conversation.
export function serialize(turns, format) {
  if (format === "json") return JSON.stringify({turns}, null, 2) + "\n";
  const md = format === "md";
  const rows = [md ? "# Conversation" : "Conversation"];
  function section(label, text) {
    rows.push((md ? "## " : "") + label, text);
  }
  for (const turn of turns) {
    for (const request of turn.retained || []) section("Retained instruction", request);
    if (turn.question !== null) section("You", turn.question);
    for (const {write, change, text} of turn.writes) {
      let detail = writeLabel(write);
      if (change) {
        detail += " " + change.path;
        if (write === "saved") detail += " (+" + change.added + " / -" + change.removed + ")";
      }
      if (!change || write === "failed") detail += "\n" + text;
      section("File activity", detail);
    }
    if (turn.error) section("Turn ended", turn.error);
    else section(turn.question === null ? "Saved summary" : turn.direct ? "Agent reports" : "Mundane", turn.answer);
  }
  return rows.join("\n\n") + "\n";
}

$("#closeExport").onclick = () => menu.close();
$("#exportChat").onclick = () => {
  const data = state;
  const name = data.sessions.find(item => item.id === data.selected)?.name || "conversation";
  $("#exportScope").textContent = "Download all " + data.count + " transcript " +
    (data.count === 1 ? "entry" : "entries") + " across pages, including summaries and file activity. " +
    "The file may contain private project content.";
  const status = $("#exportStatus");
  status.textContent = "";
  // Each export button declares a data-format attribute in index.html. JavaScript reads it
  // as button.dataset.format to select the file contents and extension.
  const buttons = menu.querySelectorAll("[data-format]");
  for (const button of buttons) {
    button.disabled = false;
    button.onclick = async () => {
      for (const item of buttons) item.disabled = true;
      status.textContent = "Preparing download…";
      try {
        const turns = await fetchTurns(data);
        if (!menu.open || data.chatId !== state.chatId || data.conversation !== state.conversation || data.count !== state.count) return;
        const format = button.dataset.format;
        const type = {md: "text/markdown", txt: "text/plain", json: "application/json"}[format];
        downloadText(serialize(turns, format), name + "." + format, type);
        menu.close();
      } catch {
        status.textContent = "Export failed. Check the current chat and try again.";
      } finally {
        for (const item of buttons) item.disabled = false;
      }
    };
  }
  menu.showModal();
};
