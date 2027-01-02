import { renderPatch } from "./diff.js";
import { activityItem, element, format, reportActions } from "./format.js";
import { sceneRotation } from "./themes.js";
import { guardAction, guardActions, jobPage } from "./live.js";

const $ = selector => document.querySelector(selector);
// Compare pins evidence, Review requests model feedback, and Evidence loads a patch
// or cited source. All three actions share a comparison ID.
const choices = $("#compareMode");
const selectedMode = () => choices.querySelector("input:checked").value;
const local = value => value === "staged" || value === "uncommitted";
const targetName = value => value === "staged" ? "Index" : "Working tree";
const comparisonName = value => ({"merge-base": "Common ancestor", direct: "Branch tips",
  staged: "Staged changes (HEAD → index)", uncommitted: "Working-tree changes (HEAD → tracked working files)"})[value];
let current, action, request, rendered, lastResult;
const refs = () => [$("#base").value.trim(), $("#head").value.trim()];
guardActions($(".reviewBar"), () => [current?.id]);
guardActions($("#compare"), () => [selectedMode(), ...(local(selectedMode()) ? [] : refs())]);

const patch = $("#changes .patch");
const report = $("#report");
const art = $("#reviewScene");
const nextScene = sceneRotation(art);
let selected, pending, comparing, findingIndex = -1, locked;

// Clear local navigation intent on rejection, completion or a new comparison.
export function clearReviewRequest() {
  clearEvidence();
  comparing = false;
}

function clearEvidence() {
  pending?.button.removeAttribute("aria-busy");
  pending = null;
  $("#evidenceStatus").hidden = true;
}

function show(view) {
  clearEvidence();
  report.hidden = view !== report;
  $("#changes").hidden = view !== $("#changes");
  $("#source").hidden = view !== $("#source");
  $("#overviewTab").setAttribute("aria-pressed", String(!report.hidden));
  $("#changesTab").setAttribute("aria-pressed", String(!$("#changes").hidden));
  $("#reviewReady").hidden = !report.hidden || !current?.report;
}

function reveal(node) {
  node.focus({preventScroll: true});
  node.scrollIntoView({block: "center"});
}

function cite(index, title) {
  const link = element("button", undefined, "evidenceLink");
  link.append(element("code", title));
  link.dataset.reference = index;
  link.onclick = () => goTo(index, link);
  return link;
}

const label = ref => ref.side + ":" + ref.path + ":" + ref.line;

// After formatting the report, turn matching inline code such as head:stock.py:2 into a
// button. Leave examples inside preformatted code blocks alone.
function narrative(node, text, linked) {
  format(node, text);
  for (const code of node.querySelectorAll(":not(pre) > code")) {
    const index = rendered.citations.get(code.textContent);
    if (index === undefined) continue;
    code.replaceWith(cite(index, code.textContent));
    linked?.add(index);
  }
}

// Use the comparison stored with the report when exporting. The reader may already have
// entered new branch names or selected a different mode.
export function reviewText({mode, base, head, report}) {
  const title = local(mode) ? "Local changes review" : "Commit review";
  const sides = local(mode) ? "\nHEAD: " + base + "\nCaptured " + targetName(mode).toLowerCase() + ": " + head :
    "\nBase: " + base + "\nHead: " + head;
  return "# " + title + "\n\nComparison: " + comparisonName(mode) + sides + "\n\n" + report + "\n";
}

function overview(demo, reviewing) {
  report.replaceChildren();
  const intro = element("div", undefined, "intro");
  if (!current?.report) {
    intro.append(art);
    if (!current) {
      intro.append(element("h3", "Choose a comparison"),
        element("p", "Compare two commits, staged changes or tracked working files. Your chat stays separate."));
      if (demo) intro.append(element("p", "Try release → HEAD to review a stock regression. Choose Branch tips to see the release notes too. Model replies are scripted."));
    } else if (!current.files.length) intro.append(element("h3", "No changes in the permitted scope."));
    else if (reviewing) intro.append(element("h3", "Review in progress"),
      element("p", "You can inspect the changes while you wait. The report will appear here."));
    else intro.append(element("h3", "Ready for review"),
      element("p", "Inspect the changes or run a review to see the overall assessment, findings and coverage here."));
    report.append(intro);
    return;
  }
  const {head, references, report: answer} = current;
  const body = element("div", undefined, "answer");
  // Index once for the report and inline comments. Redaction can make
  // labels identical, so keep the first match and list the rest below.
  rendered.citations = new Map();
  references.forEach((ref, i) => {
    const title = label(ref);
    if (!rendered.citations.has(title)) rendered.citations.set(title, i);
  });
  const linked = new Set();
  narrative(body, answer, linked);
  // Match in report order. Titles can repeat and contain Markdown.
  let last = -1;
  for (const link of body.querySelectorAll("h5 [data-reference]")) {
    const primary = Number(link.dataset.reference);
    const heading = link.closest("h5").textContent;
    if (!heading.endsWith(" — " + link.textContent)) continue;
    const i = current.findings.findIndex((f, n) => n > last && f.primary === primary &&
      heading.startsWith(f.severity + " · "));
    if (i >= 0) {
      last = i;
      link.dataset.finding = i;
      link.onclick = () => goTo(primary, link, i);
    }
  }
  report.append(body);
  // Plain-text citations and markup too large to format still get a route to source.
  const links = element("div", undefined, "row");
  references.forEach((ref, i) => {
    if (!linked.has(i)) links.append(cite(i, label(ref)));
  });
  if (links.childElementCount) report.append(element("h2", "Cited lines"), links);
  reportActions(report, reviewText(current), "review-" + head.slice(0, 10) + ".md");
}

function referenceFile(index) {
  return current.referenceFiles?.[index] ?? current.files.findIndex(file => file.path === current.references[index].path);
}

function files() {
  const list = $("#files");
  // This assignment takes the named properties from current into local variables. Each file
  // button uses its position in files when asking Python for a patch.
  const {files, partial, findings} = current;
  const count = files.length + (partial ? "+" : "");
  $("#changesTab").textContent = "Changes (" + count + ")";
  list.replaceChildren(element("h2", count + (count === "1" ? " changed file" : " changed files")));
  files.forEach(({status, path}, i) => {
    const button = element("button", undefined, "evidenceLink");
    button.append(element("b", status, "status" + status), element("code", path));
    const total = findings.filter(f => referenceFile(f.primary) === i).length;
    if (total) {
      const badge = element("span", total);
      badge.title = total + (total === 1 ? " finding" : " findings");
      button.append(badge);
    }
    button.setAttribute("aria-current", String(i === selected));
    button.onclick = () => i === selected ? show($("#changes")) : load("files", i, button);
    list.append(button);
  });
  if (partial) list.append(element("small", "Showing the first page of changes."));
}

// diff.js puts the original and updated line numbers on the displayed rows. A line number
// alone is ambiguous, so match the filename and the side of the change too.
function lineFor(index) {
  const ref = current.references[index];
  if (selected === referenceFile(index)) return patch.querySelector('[data-' + ref.side + '="' + ref.line + '"]');
}

// Each finding points to one primary entry in the references list. Insert a collapsible
// note only when that exact line is on screen. Overview still holds the full report.
function comments() {
  for (const note of patch.querySelectorAll(".finding")) note.remove();
  current.findings.forEach(({primary, title, severity, body}, i) => {
    const ref = current.references[primary];
    const line = lineFor(primary);
    if (!line) return;
    const note = element("details", undefined, "finding");
    note.open = true;
    note.dataset.finding = i;
    const heading = element("summary");
    heading.append(element("span", severity, severity.toLowerCase()), title,
      element("small", ref.side + " · " + ref.line));
    const message = element("div", undefined, "answer");
    narrative(message, body);
    const back = element("button", "View in overview →");
    back.onclick = () => {
      show(report);
      const selector = '[data-reference="' + primary + '"]';
      reveal(report.querySelector('[data-finding="' + i + '"]') || report.querySelector(selector));
    };
    note.append(heading, message, back);
    // In split view place the comment below both columns so it spans the row.
    (line.closest(".diffPair") || line).after(note);
  });
}

// Replace the displayed page to bound the number of rows in the DOM. Remember only
// its starting lines. Going back re-reads the same pinned file through evidence().
function patchPages(index, starts, {next, clipped}) {
  const bar = $("#patchPages");
  bar.replaceChildren();
  bar.hidden = starts.length === 1 && !next && !clipped;
  if (bar.hidden) return;
  let message = "Partial diff · Page " + starts.length;
  if (!next && starts.length > 1) message += " (last)";
  if (clipped) message += " · Some long lines are omitted from this preview.";
  const status = element("span", message);
  status.setAttribute("role", "status");
  bar.append(status);
  function page(label, target) {
    const button = element("button", label);
    button.onclick = () => load("files", index, button, target);
    bar.append(button);
  }
  if (starts.length > 1) page("Previous", starts.slice(0, -1));
  if (next) page("Load more", [...starts, next]);
}

function displayPatch(item, index, starts = [1]) {
  const {path, hunk} = item;
  const text = item.side ? item.patch : item.text;
  selected = index;
  patchPages(index, starts, item);
  const isLocal = local(current.mode);
  $("#patchName").textContent = isLocal ? comparisonName(current.mode) + " · " + path : path;
  const base = isLocal ? "HEAD" : current.mode === "merge-base" ? "Base (common ancestor)" : "Base";
  renderPatch(patch, text, [base, isLocal ? targetName(current.mode) : "Head"], () => {
    // Keep Git headers available without pushing the first change below the fold.
    const first = patch.querySelector(".hunk");
    if (starts.length === 1 && first && patch.querySelector(".line") && !first.textContent.startsWith("@@")) {
      const info = element("details", undefined, "patchInfo");
      info.append(element("summary", first.textContent.startsWith("[Patch") ?
        "Patch headers · carriage returns and backslashes escaped" : "Patch headers"));
      first.before(info);
      while (info.nextSibling?.classList.contains("hunk") && !info.nextSibling.textContent.startsWith("@@")) {
        info.append(info.nextSibling);
      }
    }
    comments();
  }, hunk);
  patch.scrollTop = patch.scrollLeft = 0;
  document.querySelectorAll("#files button").forEach((button, i) =>
    button.setAttribute("aria-current", String(i === index)));
  show($("#changes"));
}

function countFindings() {
  const n = current.findings.length;
  $("#findingNav").hidden = !n;
  $("#findingNav span").textContent = findingIndex < 0 ? n + (n === 1 ? " finding" : " findings") :
    findingIndex + 1 + " of " + n;
}

function jump(index) {
  const line = lineFor(index);
  if (!line) return false;
  show($("#changes"));
  patch.querySelector(".focusLine")?.classList.remove("focusLine");
  line.classList.add("focusLine");
  line.tabIndex = -1;
  const note = patch.querySelector('[data-finding="' + findingIndex + '"]');
  if (note) note.open = true;
  reveal(note?.firstChild || line);
  return true;
}

// Jump immediately if this patch already shows the citation. Otherwise request evidence by
// index and remember where the reader came from for the Back button.
function goTo(index, button, finding = current.findings.findIndex(f => f.primary === index)) {
  findingIndex = finding;
  countFindings();
  if (!jump(index)) load("references", index, button);
}

function step(delta, button) {
  const n = current.findings.length;
  const i = ((findingIndex < 0 && delta < 0 ? 0 : findingIndex) + delta + n) % n;
  goTo(current.findings[i].primary, button, i);
}

// A read belongs to this tab, independently of the shared review job. Only the
// most recent navigation may change the view, even when two reads finish out of order.
async function load(kind, index, button, starts) {
  clearEvidence();
  const target = {kind, index, button, starts, expected: current[kind][index], from: report.hidden ? $("#changes") : report};
  pending = target;
  button.setAttribute("aria-busy", "true");
  const status = $("#evidenceStatus");
  status.hidden = false;
  status.textContent = "Loading " + target.expected.path + "…";
  try {
    const args = {comparison: current.id, kind, index};
    if (starts) args.start = starts.at(-1);
    const response = await request("evidence", args);
    if (target !== pending) return;
    if (!response.ok) {
      const message = {409: "Comparison changed. Select the file again.", 429: "Another file is loading. Try again shortly."};
      const detail = response.status === 422 ? (await response.json()).error : null;
      if (target === pending) status.textContent = detail || message[response.status] || "Could not load this file.";
      return;
    }
    const item = await response.json();
    if (target !== pending) return;
    status.hidden = true;
    evidence(item);
  } catch {
    if (target === pending) status.textContent = "Could not load this file. Check your connection and try again.";
  } finally {
    if (target === pending) {
      button.removeAttribute("aria-busy");
      pending = null;
    }
  }
}

function evidence(item) {
  const {index, expected, button, from, starts} = pending;
  // Another tab can win a simultaneous request. Only open our own target.
  if (item.path !== expected.path || item.side !== expected.side || item.line !== expected.line) return;
  if (!item.side) {
    findingIndex = -1;
    countFindings();
    displayPatch(item, index, starts);
    if (starts) patch.focus({preventScroll: true});
    return;
  }
  if (item.patch && referenceFile(index) !== selected) displayPatch(item, referenceFile(index));
  if (jump(index)) return;
  // Unchanged files and lines outside a bounded patch are source evidence.
  const pre = $("#source pre");
  const sourceLabel = local(current.mode) ? comparisonName(current.mode) + " · " : "";
  $("#sourceName").textContent = sourceLabel + "Read-only source · " + label(item);
  pre.replaceChildren();
  for (const line of item.text.split("\n")) {
    pre.append(element("div", line || " ", line.startsWith(item.line + ":") ? "focusLine" : ""));
  }
  $("#backToReview").onclick = () => {
    show(from);
    if (button.isConnected) reveal(button);
  };
  show($("#source"));
  pre.focus();
  pre.querySelector(".focusLine")?.scrollIntoView({block: "center"});
}

function comparisonError(error = "", field) {
  const message = $("#compareError");
  message.textContent = error;
  message.hidden = !error;
  for (const input of [$("#base"), $("#head")]) {
    input.setAttribute("aria-invalid", String(field === input.id));
    if (field === input.id) input.after(message);
  }
  if (!field) $("#compare").before(message);
}

// The form holds the next request. current holds the last successful comparison. If they
// disagree, keep the old results readable and require a fresh comparison before running a
// review.
function matchPair() {
  const pair = refs();
  const mode = selectedMode();
  const stale = current && (current.mode !== mode || current.refs.some((v, i) => v !== pair[i]) ||
    !$("#compareError").hidden);
  const isLocal = local(mode);
  $("#base").parentElement.hidden = $("#head").parentElement.hidden = isLocal;
  $("#compareHelp").textContent = isLocal ? comparisonName(mode) + ". Untracked files are excluded." :
    mode === "merge-base" ? "Show changes on Head since it diverged from Base." :
      "Compare both commits directly, including changes unique to Base.";
  $("#previousReview").hidden = !stale;
  $("#compare").textContent = isLocal ? "Compare changes" : "Compare commits";
  $("#compare").disabled = locked || (!isLocal && !pair.every(Boolean));
  $("#runReview").disabled = locked || !current?.files.length || stale;
  $("#runReview").textContent = current?.report ? "Run again" : "Run review";
}

function newComparison(demo) {
  selected = undefined;
  comparisonError();
  if (!local(current?.mode)) {
    $("#base").value = current?.refs[0] || (demo ? "release" : "");
    $("#head").value = current?.refs[1] || "HEAD";
  }
  const mode = current?.mode || "merge-base";
  for (const input of choices.elements) input.checked = input.value === mode;
  $("#overviewTab").hidden = $("#changesTab").hidden = !current?.files.length;
  if (!current) return;
  const pair = $("#review .pair");
  pair.replaceChildren(comparisonName(current.mode));
  [current.base, current.head].forEach((sha, i) => {
    if (i) pair.append("→");
    const ancestor = !i && current.mode === "merge-base";
    const side = local(current.mode) ? (i ? targetName(current.mode) : "HEAD") : current.refs[i];
    const chip = element("code", (ancestor ? "" : side + " · ") + sha.slice(0, 10));
    chip.title = ancestor ? "Common ancestor of " + current.refs.join(" and ") + " · " + sha : sha;
    pair.append(chip);
  });
  $("#source pre").replaceChildren();
  $("#backToReview").onclick = null;
  $("#patchName").textContent = "Select a file to inspect its changes";
  $("#patchPages").hidden = true;
  $("#patchPages").replaceChildren();
  $("#changes .diffModes").replaceChildren();
  patch.replaceChildren();
  show(report);
}

// app.js calls this for each new state. Register handlers once. The server shares
// comparison results across tabs, while each tab tracks which file and view it has open.
export function reviewPage(data, dispatch, submit, read) {
  action = dispatch;
  request = read;
  const running = jobPage(data.active) === "review";
  // Export the old report with its own commit IDs. Its citations must
  // never become links into a different comparison's files.
  const previous = data.previousReport;
  const dialog = $("#previousReport");
  $("#openPreviousReport").hidden = !previous;
  $("#openPreviousReport").onclick = () => {
    const text = reviewText(previous);
    const downloads = $("#previousDownloads");
    downloads.replaceChildren();
    reportActions(downloads, text, "previous-review-" + previous.head.slice(0, 10) + ".md");
    dialog.querySelector("pre").textContent = text;
    dialog.showModal();
    dialog.querySelector("pre").scrollTop = 0;
  };
  $("#closePreviousReport").onclick = () => dialog.close();
  if (!rendered) {
    $("#overviewTab").onclick = $("#reviewReady").onclick = () => show(report);
    $("#changesTab").onclick = () => {
      show($("#changes"));
      if (selected === undefined) $("#files button")?.click();
    };
    $("#prevFinding").onclick = e => step(-1, e.currentTarget);
    $("#nextFinding").onclick = e => step(1, e.currentTarget);
    $("#compare").onclick = () => {
      comparing = true;
      const [base, head] = refs();
      const mode = selectedMode();
      action("compare", local(mode) ? {mode} : {base, head, mode});
    };
    $("#runReview").onclick = () => action("review", {comparison: current.id});
    $("#base").oninput = $("#head").oninput = choices.onchange = () => { comparisonError(); matchPair(); };
  }
  if (data.roots) {
    const scope = data.roots.includes(".") ? "repository" : data.roots.join(", ") || "no readable roots";
    $("#scope").textContent = "Read only · " + scope + " · " + data.model;
  }
  if (running) guardAction($("#stopReview"), data.active.id, id => submit("cancel", {id}));
  const result = jobPage(data.result) === "review" ? data.result : null;
  const changed = !rendered || rendered.id !== data.comparison?.id;
  current = data.comparison;
  // Redrawing the entire patch would lose the scroll position and open comments. During the
  // first review we can update just the Overview message.
  const updated = changed || rendered.report !== current?.report;
  const firstReview = data.active?.action === "review" && !current?.report;
  if (updated || rendered.firstReview !== firstReview) {
    if (changed) clearReviewRequest();
    else if (updated && pending?.kind === "references") clearEvidence();
    if (changed) {
      // Carry the initial illustration through the first comparison and its review.
      if (!current?.report && (!art.src || rendered?.id != null)) nextScene();
      newComparison(data.demo);
    }
    rendered = {id: current?.id, report: current?.report, firstReview};
    overview(data.demo, firstReview);
    if (current && updated) {
      files();
      findingIndex = -1;
      countFindings();
      if (changed && result?.action === "compare" && result.evidence && !current.report) {
        displayPatch(result.evidence, 0);
      } else if (!changed) comments();
    }
  }
  const status = $("#reviewStatus");
  const reviewingNow = data.active?.action === "review";
  const activity = reviewingNow ? data.active : data.reviewActivity;
  const panel = $("#reviewActivity");
  panel.hidden = !activity;
  panel.classList.toggle("running", reviewingNow);
  if (activity) {
    const events = $("#reviewEvents");
    events.replaceChildren();
    if (!reviewingNow) events.append(activityItem(activity.error || "Review complete", activity.finishedAt, activity.error ? "failed" : ""));
    for (const event of activity.events.slice().reverse()) events.append(activityItem(event.text, event.at));
    events.append(activityItem("Review started", activity.startedAt));
    const latest = events.firstElementChild;
    $("#latestReviewEvent").replaceChildren(...latest.cloneNode(true).childNodes);
    $("#latestReviewEvent").title = latest.textContent;
  }
  status.classList.toggle("reviewing", reviewingNow);
  $("#reviewNav").hidden = !current?.files.length && !running;
  status.textContent = "";
  status.title = "";
  if (running) {
    const {action, events, stopping} = data.active;
    status.textContent = stopping ? "Stopping…" : action === "evidence" ? "Loading code…" :
      events.at(-1)?.text || "Checking revisions…";
    status.title = events.filter(e => e.tool).map(e => e.tool).join(" → ");
  } else if (result) {
    if (result.id !== lastResult) {
      lastResult = result.id;
      if (comparing && result.action === "compare" && result.error) comparisonError(result.error, result.field);
    }
    if (result.error && result.action !== "compare") status.append(element("span", result.error, "error"));
  }
  if (!running) comparing = false;
  $("#reviewReady").hidden = !report.hidden || !current?.report || running || !!status.textContent;
}

export function reviewControls(data, busy) {
  locked = busy || Boolean(data.active);
  const controls = "#review input, #review select";
  for (const el of document.querySelectorAll(controls)) el.disabled = locked;
  for (const el of document.querySelectorAll(".evidenceLink, #findingNav button, #patchPages button")) {
    el.disabled = busy || data.active?.action === "compare";
  }
  $("#previousReview span").hidden = data.active?.action === "compare";
  const stop = $("#stopReview");
  stop.hidden = jobPage(data.active) !== "review";
  stop.disabled = busy || !data.active?.cancellable || data.active.stopping;
  stop.textContent = data.active?.action === "evidence" ? "Cancel loading" : "Stop";
  $("#runReview").hidden = !stop.hidden;
  matchPair();
}
