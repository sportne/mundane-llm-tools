import { renderPatch } from "./diff.js";
import { downloadText, element, format } from "./format.js";

const $ = selector => document.querySelector(selector);
const actions = ["compare", "review", "evidence"];
let current, action, rendered, lastResult, open;
const refs = () => [$("#base").value.trim(), $("#head").value.trim()];

function switchTo(review) {
  open = review;
  $("#layout").hidden = review;
  $("#review").hidden = !review;
  for (const el of document.querySelectorAll("#toggle, #toggleSessions, .badge")) el.hidden = review;
  $("#reviewTab").setAttribute("aria-pressed", String(review));
  $("#chatTab").setAttribute("aria-pressed", String(!review));
  sessionStorage.setItem("page", review ? "review" : "chat");
}

export function reportActions(parent, text, filename) {
  const row = element("div", undefined, "row");
  const copy = element("button", "Copy report");
  copy.onclick = async () => {
    try {
      await navigator.clipboard.writeText(text);
      copy.textContent = "Copied";
    } catch {
      copy.textContent = "Copy unavailable";
    }
    setTimeout(() => { copy.textContent = "Copy report"; }, 1800);
  };
  const download = element("button", "Download .md");
  download.onclick = () => downloadText(text, filename, "text/markdown");
  row.append(copy, download);
  parent.append(row);
}

function evidenceLink(kind, index, title, status) {
  const button = element("button", undefined, "evidenceLink");
  if (status) button.append(element("b", status, "status" + status));
  button.append(element("code", title));
  button.onclick = () => action("evidence", {comparison: current.id, kind, index});
  return button;
}

function draw(data) {
  const files = $("#files");
  const report = $("#report");
  files.replaceChildren();
  report.replaceChildren();
  const intro = element("div", undefined, "intro");
  if (!current) {
    intro.append(element("h3", "Choose two commits"),
      element("p", "Compare local branches, tags or commit IDs to see which files changed. " +
        "The review uses committed files only. Your chat stays separate."));
    if (data.demo) intro.append(element("p", "Try baseline → HEAD. This disposable repository has a stock regression. The model replies are scripted."));
    report.append(intro);
    return;
  }
  const {base, head, files: rows, partial, references, report: answer} = current;
  const count = rows.length + (partial ? "+" : "") + (rows.length === 1 && !partial ? " changed file" : " changed files");
  files.append(element("h2", count));
  rows.forEach((row, i) => files.append(evidenceLink("files", i, row.path, row.status)));
  if (partial) files.append(element("small", "Showing the first page of changes."));
  const pair = element("div", undefined, "pair");
  [base, head].forEach((sha, i) => {
    if (i) pair.append(" → ");
    const chip = element("code", current.refs[i] + " · " + sha.slice(0, 10));
    chip.title = sha;
    pair.append(chip);
  });
  report.append(pair);
  if (!rows.length) {
    report.append(element("h3", "No changes in the permitted scope."));
    return;
  }
  if (!answer) {
    intro.append(element("h3", count + " ready for review"),
      element("p", "Select a file to inspect its committed patch. Run review to send this comparison to " + data.model + "."));
    report.append(intro);
    return;
  }
  const body = element("div", undefined, "answer");
  format(body, answer);
  for (const code of body.querySelectorAll(":not(pre) > code")) {
    const index = references.findIndex(r => r.side + ":" + r.path + ":" + r.line === code.textContent);
    if (index >= 0) code.replaceWith(evidenceLink("references", index, code.textContent));
  }
  report.append(body);
  if (references.length) {
    report.append(element("h2", "Cited lines"));
    const links = element("div", undefined, "row");
    references.forEach((ref, i) => links.append(evidenceLink("references", i,
      ref.side + ":" + ref.path + ":" + ref.line)));
    report.append(links);
  }
  const text = "# Commit review\n\nBase: " + base + "\nHead: " + head + "\n\n" + answer + "\n";
  reportActions(report, text, "review-" + head.slice(0, 10) + ".md");
}

function evidence(item) {
  const dialog = $("#evidence");
  $("#sourceName").textContent = item.side ? item.side + ":" + item.path + ":" + item.line : item.path;
  const pre = $("#evidence pre");
  const patch = $("#evidence .patch");
  const modes = dialog.querySelector(".diffModes");
  pre.hidden = !item.line;
  patch.hidden = modes.hidden = Boolean(item.line);
  pre.replaceChildren();
  if (item.line) {
    dialog.classList.remove("split");
    for (const line of item.text.split("\n")) {
      pre.append(element("div", line || " ", line.startsWith(item.line + ":") ? "focusLine" : ""));
    }
  } else renderPatch(patch, item.text, ["Base", "Head"]);
  if (!dialog.open) dialog.showModal();
  const view = item.line ? pre : patch;
  view.scrollTop = view.scrollLeft = 0;
  view.focus();
  if (item.line) pre.querySelector(".focusLine")?.scrollIntoView({block: "center"});
}

export function reviewPage(data, dispatch, submit) {
  if (data.demoGit === false) return;
  action = dispatch;
  current = data.comparison;
  const running = actions.includes(data.active?.action);
  if (open === undefined) {
    $("#switch").hidden = false;
    $("#chatTab").onclick = () => switchTo(false);
    $("#reviewTab").onclick = () => switchTo(true);
    $("#closeSource").onclick = () => $("#evidence").close();
    $("#base").value = current?.refs[0] || (data.demo ? "baseline" : "");
    $("#head").value = current?.refs[1] || "HEAD";
    $("#compare").onclick = () => action("compare", {base: refs()[0], head: refs()[1]});
    $("#runReview").onclick = () => action("review", {comparison: current.id});
    $("#base").oninput = $("#head").oninput = matchPair;
    const scope = data.roots.includes(".") ? "repository" : data.roots.join(", ") || "no readable roots";
    $("#scope").textContent = "Read only · " + scope + " · " + data.model;
    switchTo(sessionStorage.getItem("page") === "review" || running);
  }
  if (data.active && running !== open) switchTo(running);
  $("#stopReview").onclick = () => submit("cancel", {id: data.active.id});
  const renderedBefore = rendered !== undefined;
  if (!rendered || rendered.id !== current?.id || rendered.report !== current?.report) {
    if (current && !data.active && data.result?.action === "compare") {
      $("#base").value = current.refs[0];
      $("#head").value = current.refs[1];
    }
    rendered = {id: current?.id, report: current?.report};
    draw(data);
  }
  const result = actions.includes(data.result?.action) ? data.result : null;
  const status = $("#reviewStatus");
  status.replaceChildren();
  if (running) {
    status.append(element("p", data.active.stopping ? "Stopping…" :
      data.active.events.at(-1)?.text || "Checking revisions…", "status"));
    const steps = data.active.events.filter(event => event.tool);
    if (steps.length) status.append(element("small", steps.map(event => event.tool).join(" → ")));
  } else if (result && result.id !== lastResult) {
    lastResult = result.id;
    if (result.evidence && open && renderedBefore) evidence(result.evidence);
  }
  if (result?.error) status.append(element("p", result.error, "error"));
}

let locked;
function matchPair() {
  const pair = refs();
  $("#compare").disabled = locked || !pair.every(Boolean);
  $("#runReview").disabled = locked || !current?.files.length || current.refs.some((v, i) => v !== pair[i]);
  $("#runReview").textContent = current?.report ? "Run again" : "Run review";
}

export function reviewControls(data, busy) {
  locked = busy || Boolean(data.active);
  for (const el of document.querySelectorAll("#switch button, #review input, .evidenceLink")) el.disabled = locked;
  $("#stopReview").hidden = !actions.includes(data.active?.action);
  $("#stopReview").disabled = busy || !data.active?.cancellable || data.active.stopping;
  $("#runReview").hidden = !$("#stopReview").hidden;
  matchPair();
}
