import { activityItem, downloadText, element, format } from "./format.js";
import { sceneRotation } from "./themes.js";
import { renderPatch } from "./diff.js";
import { guardAction, guardActions } from "./live.js";

const $ = selector => document.querySelector(selector);
const form = $("#mergeForm"), mode = $("#mergeMode"), question = $("#mergeQuestion");
const start = $("#mergeStart"), detail = $("#mergeDetail");
const art = $("#mergeScene");
const nextScene = sceneRotation(art);
const questions = new Map(), inputs = new Map(), drafts = new Map();
const target = $("#mergeTarget"), notes = $("#mergeNotes");
const strategy = $("#mergeStrategy input");
const instructions = $("#mergeInstructions");
const sizeError = $("#mergeSizeError");
$("#merge").addEventListener("input", () => { sizeError.hidden = true; });
export function hasMergeDraft() {
  return drafts.size > 0 || [...questions.values()].some(text => text.trim()) ||
    [instructions, ...inputs.values()].some(field => field.value.trim() && field.value !== field.defaultValue);
}

let record, index = 0, busy, dispatch, catalog, readOnly, completion, lastResult;
const planOwner = () => [record?.id, record?.updated];
const itemOwner = () => [...planOwner(), index];
guardActions($("#merge .bar"), planOwner);
guardActions($("#mergeProgress"), planOwner);
guardActions($("#mergeEdit"), itemOwner);
guardActions($("#mergeAskBox"), itemOwner);
const shortTitle = title => title.replace(/\b(?:[0-9a-f]{40}|[0-9a-f]{64})\b/g, id => id.slice(0, 10));
const workspace = (data, directory = data.workspace) => (data.workerSource ? "Worker · " + data.workerSource :
  data.host ? "SSH · " + data.host : "Local") + " · " + directory;

function affectsSeries(plan) {
  return plan?.mode === "series" &&
    plan.items.filter(item => !["saved", "skipped", "rejected"].includes(item.status)).length > 1;
}

// A poll can omit an unchanged plan. Its selected item may also differ from
// the file awaiting approval if the reader has moved to the next change.
export function mergeApproval(data) {
  return {...data.approval, mergeWorkspace: workspace(data), affectsSeries: affectsSeries(data.merge ?? record)};
}

// Keep the Git direction explicit. A series starts at the first included commit,
// whereas a net comparison starts at the snapshot before the change.
const git = [
  ["active", "Merge in progress", "Inspect the current merge, including any manual resolutions."],
  ["branches", "Before merging", "Look for interactions since the common ancestor. Git mergeability remains unknown."],
  ["simulate", "Simulate in a private repository", "Trusted full repository only. This approximation ignores working changes and configured merge drivers."],
  ["merged", "Completed merge", "Review the committed result against both parents."]
];
const transfer = [
  ["text", "Paste a patch or description", "Include the original and desired behavior. Partial evidence may need clarification."],
  ["patch", "Patch file", "Read a patch from the workspace."],
  ["files", "Before and after files", "Compare two workspace files, even outside Git."],
  ["commit", "Single commit", "Compare one commit with its parent. Specify the parent number for a merge commit."],
  ["series", "Consecutive commits", "Include every commit from first to last, in order."],
  ["compare", "Net change between revisions", "Compare the two snapshots. Changes reversed in between may disappear."]
];

function choose(choices) {
  art.hidden = true;
  $("#mergeGit").setAttribute("aria-pressed", String(choices === git));
  $("#mergeTransfer").setAttribute("aria-pressed", String(choices === transfer));
  form.hidden = false;
  mode.replaceChildren();
  for (const [value, label] of choices) mode.add(new Option(label, value));
  mode.onchange = () => {
    sizeError.hidden = true;
    const name = mode.value;
    const trust = $("#mergeTrust input");
    trust.checked = false;
    trust.required = name === "simulate";
    $("#mergeTrust").hidden = !trust.required;
    $("#mergeHelp").textContent = choices.find(row => row[0] === name)[2] + " Paths are relative to the workspace.";
    const fields = $("#mergeFields");
    fields.replaceChildren();
    function field(key, caption, hint, optional = false) {
      const id = name + "." + key;
      const label = element("label", caption);
      const input = inputs.get(id) || element(key === "text" ? "textarea" : "input");
      inputs.set(id, input);
      input.name = key;
      input.spellcheck = false;
      input.placeholder = hint;
      input.required = !optional;
      if (key === "text") {
        label.className = "wide";
        input.rows = 6;
      }
      label.append(input);
      fields.append(label);
    }
    if (name === "text") field("text", "Change to transfer", "Paste a diff, snippet or description…");
    else if (name === "patch") field("patch", "Patch file", "changes.patch");
    else if (name === "files") {
      field("before", "Before", "old/stock.py");
      field("after", "After", "new/stock.py");
    } else {
      if (name === "branches" || name === "simulate") {
        field("base", "Current branch", "main");
        field("head", "Incoming branch", "feature");
      } else if (name === "compare" || name === "series") {
        field("base", name === "series" ? "First commit (included)" : "Before revision", "Tag, branch or commit");
        field("head", name === "series" ? "Last commit (included)" : "After revision", "HEAD");
      } else if (name !== "active") {
        field("head", name === "merged" ? "Merge commit" : "Commit", "HEAD");
        if (name === "commit") field("parent", "Parent number (merge only)", "1 or 2", true);
      }
      field("source", "Repository directory (optional)", ".", true);
    }
    if (choices === transfer) {
      field("destination", "Destination directory (optional)", ".", true);
      field("target", "Target for a single file (optional)", "stock.py", true);
    }
  };
  mode.onchange();
  mode.focus();
}

$("#mergeGit").onclick = () => choose(git);
$("#mergeTransfer").onclick = () => choose(transfer);
function send(request, onSuccess) {
  if (!busy) dispatch(request, onSuccess);
}
form.onsubmit = event => {
  event.preventDefault();
  const options = {mode: mode.value === "patch" ? "text" : mode.value};
  for (const [key, value] of new FormData(form)) {
    if (value.trim()) options[key] = key === "text" ? value : value.trim();
  }
  if (instructions.value.trim()) options.instructions = instructions.value.trim();
  const submitted = [instructions, ...$("#mergeFields").querySelectorAll("input, textarea")].map(field => [field, field.value]);
  send({action: "plan", options}, () => {
    for (const [field, text] of submitted) if (field.value === text) field.value = "";
    $("#mergeTrust input").checked = false;
  });
};
$("#refreshMerge").onclick = () => send({action: "list"});
$("#reopenMerge").onclick = () => send({action: "open", id: record.id});
$("#resumeMerge").onclick = () => send({action: "resume", id: record.id});
const key = () => record.id + "/" + index;
question.oninput = () => {
  questions.set(key(), question.value);
  $("#askMerge").disabled = busy || !question.value.trim();
};
$("#askMerge").onclick = () => {
  const id = key(), text = question.value;
  send({action: "ask", id: record.id, index, question: text.trim()}, () => {
    if (questions.get(id) !== text) return;
    questions.delete(id);
    if (key() === id) question.value = "";
  });
};
$("#mergeExport").onclick = () => downloadText(JSON.stringify(record, null, 2), "merge-" + record.id + ".json", "application/json");
$("#mergePending").onclick = () => $("#reviewEdit").click();
const replan = $("#mergeReplanDialog");
$("#cancelReplan").onclick = () => replan.close();
$("#mergeReplan").onclick = () => {
  const request = {action: "replan", id: record.id, updated: record.updated};
  $("#doReplan").onclick = () => {
    replan.close();
    send(request);
  };
  replan.showModal();
};

// The browser selects a checkpoint and an item. Neither the patch nor a
// proposed file's bytes return from this page as authority for a write.
function edit(action, extra, onSuccess) {
  send({action, id: record.id, updated: record.updated, index, ...extra}, onSuccess);
}
$("#mergeApply").onclick = () => edit("apply");
$("#mergeSkip").onclick = () => edit("skip");
$("#mergeDraft").onclick = () => {
  const extra = {};
  if (record.items[index].kind === "transfer" && target.value.trim()) extra.target = target.value.trim();
  if (notes.value.trim()) extra.instructions = notes.value.trim();
  if (strategy.checked) extra.strategy = "reimplement";
  const id = key(), draft = drafts.get(id);
  edit("draft", extra, () => {
    if (drafts.get(id) !== draft) return;
    drafts.delete(id);
    if (key() === id) proposal(record.items[index]);
  });
};
function editControls() {
  const change = record && drafts.has(key());
  const pending = record?.mode === "series" && record.items.some(item => item.status === "pending");
  const missing = record?.items[index].kind === "transfer" && !target.value.trim();
  $("#mergeApply").disabled = busy || readOnly || change || pending || missing;
  $("#mergeGuidance").hidden = !strategy.checked;
  $("#mergeDraft").disabled = busy || pending || missing || (strategy.checked && !notes.value.trim());
  $("#mergePolicy").textContent = missing ? "Enter a target file in the workspace to draft this change." :
    readOnly ? "Saving is disabled. You can still review and export a draft." :
    change ? "Draft again to use the new destination or instructions." : "Review each file before saving. Git staging stays with you.";
}
strategy.onchange = notes.oninput = target.oninput = () => {
  if (target.value === record.items[index].target && !notes.value.trim() && !strategy.checked) drafts.delete(key());
  else drafts.set(key(), {target: target.value, notes: notes.value, reimplement: strategy.checked});
  editControls();
};

function proposal(item) {
  const saved = item.status === "saved";
  const conflict = item.kind === "conflict";
  const editable = conflict || item.kind === "transfer";
  $("#mergeEdit").hidden = !editable || saved || item.status === "pending";
  $("#mergeProposal").hidden = !item.diff;
  if (item.diff) renderPatch($("#mergeProposal .patch"), item.diff, ["Original", saved ? "Saved" : "Proposed"]);
  $("#mergeTargetLabel").hidden = conflict;
  $("#mergeStrategy").hidden = conflict;
  $("#mergeOptions summary").textContent = conflict ? "Adjust instructions" : "Adjust destination or instructions";
  const draft = drafts.get(key());
  strategy.checked = Boolean(draft?.reimplement) && !conflict;
  target.value = draft?.target ?? item.target ?? "";
  notes.value = draft?.notes || "";
  $("#mergeOptions").open = Boolean(draft) || (!conflict && !item.target);
  const proposed = item.status === "proposed";
  $("#mergeDraft").textContent = proposed ? "Revise draft" : "Draft change";
  $("#mergeDraft").classList.toggle("primary", !proposed);
  $("#mergeSkip").hidden = item.status === "skipped";
  $("#mergeApply").hidden = !proposed;
  editControls();
}

function checks(data) {
  const commands = Object.entries(data.mergeCommands || {});
  const buttons = $("#mergeCommands"), runs = $("#mergeRuns");
  buttons.replaceChildren();
  runs.replaceChildren();
  const {id, updated, directory} = record;
  if (commands.length) {
    const scope = element("small", workspace(data, directory) + " · Project code can change files outside file grants.");
    scope.id = "mergeCommandScope";
    buttons.append(scope);
  }
  for (const [name, permission] of commands) {
    const button = element("button", "Run " + name + (permission === "allow" ? " · Runs immediately" : " · Asks first"));
    button.setAttribute("aria-describedby", "mergeCommandScope");
    guardAction(button, updated, () => send({action: "check", name, id, updated}));
    buttons.append(button);
  }
  if (record.checks?.length) {
    runs.append(element("small", "Check history records earlier runs. Run a new check to test the current files."));
  }
  for (const run of (record.checks || []).slice().reverse()) {
    const box = element("details");
    box.append(element("summary", [run.name, run.status, run.started, run.stale && "Before a later save or replan",
      run.returncode != null && "Exit " + run.returncode, run.seconds != null && run.seconds + " s",
      run.truncated && "Truncated"].filter(Boolean).join(" · ")));
    if (run.command) box.append(element("pre", [run.directory, run.command].filter(Boolean).join("\n")));
    box.append(element("small", run.files?.length ? "Saved at check time · " + run.files.join(", ") : "No files saved by this plan at check time."));
    box.append(element("pre", run.output || run.reason || "No output."));
    runs.append(box);
  }
  if (!runs.childElementCount) runs.append(element("small", "No checks run."));
  if (!commands.length) buttons.append(element("small", "No checks available. Configure a nonwriting Merge command in a trusted --config."));
}

function view(open) {
  sizeError.hidden = true;
  if (!open) $("#reopenMerge").hidden = $("#mergeReplan").hidden = $("#resumeMerge").hidden = true;
  $("#mergeExport").hidden = !open;
  start.hidden = open;
  detail.hidden = $("#mergeChangeList").hidden = !open;
  $("#mergeTitle").textContent = open ? shortTitle(record.title) : "Merge";
  $("#merge .desk").scrollTop = 0;
  $("#merge .rail").scrollTop = 0;
}
$("#newMerge").onclick = () => {
  view(false);
  nextScene();
  art.hidden = false;
  $("#mergeGit").focus();
};

function select(i) {
  index = i;
  sizeError.hidden = true;
  for (const [n, button] of [...$("#mergeItems").children].entries()) {
    button.setAttribute("aria-current", String(i === n));
  }
  const item = record.items[i];
  $("#mergeAskBox").hidden = !item;
  $("#mergePath").textContent = item ? item.path || "Change " + (i + 1) : "No changes found";
  const evidence = $("#mergeEvidence"), advice = $("#mergeAdvice"), reply = $("#mergeResponse");
  evidence.replaceChildren();
  advice.replaceChildren();
  reply.replaceChildren();
  $("#mergeSummary").textContent = "";
  if (!item) return;
  const saved = item.status === "saved";
  const status = item.changedSinceSave ? "Changed since save" : item.status;
  $("#mergeSummary").textContent = [item.kind, item.method, status, item.target && "Target · " + item.target, item.reason].filter(Boolean).join(" · ");
  $("#mergeHistory").hidden = !item.previous;
  $("#mergeHistory").textContent = item.previous ? "Previous transfer · " + item.previous + " Verify the current destination." : "";
  proposal(item);
  for (const [name, caption] of Object.entries({evidence: "Source evidence",
    current: saved ? "Last destination excerpt" : "Destination excerpt",
    base: "Common base", ours: "Current side", theirs: "Incoming side", working: "Working file at analysis"})) {
    if (!(name in item) || (name === "current" && !saved && (!item.current || "working" in item))) continue;
    const panel = element("section");
    const code = element("pre", item[name] ?? "Absent");
    code.tabIndex = 0;
    code.setAttribute("aria-label", caption);
    panel.append(element("h3", caption), code);
    evidence.append(panel);
  }
  advice.append(element("h3", "Model analysis"));
  format(advice, item.analysis || (item.status === "pending" ? "Awaiting analysis." :
    "The destination changed. Ask a question for a fresh analysis."));
  if (item.answer) {
    reply.append(element("h3", item.question || "Model reply"));
    format(reply, item.answer);
  }
  question.value = questions.get(key()) || "";
  $("#askMerge").disabled = busy || !question.value.trim();
}

function showRecord(next) {
  const changed = record?.id !== next.id;
  const redraw = changed || JSON.stringify(record.items[index]) !== JSON.stringify(next.items[index]);
  record = next;
  const dependencies = $("#mergeDependencies");
  const pending = record.items.filter(item => item.status === "pending");
  dependencies.textContent = pending.length + (pending.length === 1 ? " change needs" : " changes need") +
    " analysis. Resume to check dependencies before drafting or saving.";
  $("#mergeIdentity p").textContent = record.title + " · Plan " + record.id +
    (record.instructions ? "\nInstructions\n" + record.instructions : "");
  const list = $("#mergeItems");
  $("#mergeCount").textContent = "Changes · " + record.items.length;
  if (changed) list.replaceChildren();
  record.items.forEach((item, i) => {
    const button = list.children[i] || element("button");
    if (!button.isConnected) {
      button.onclick = () => {
        select(i);
        $("#merge .desk").scrollTop = 0;
      };
      list.append(button);
    }
    button.replaceChildren(element("span", item.path || "Change " + (i + 1)), element("small", item.status));
  });
  if (changed || detail.hidden) view(true);
  if (redraw) select(changed || !record.items[index] ? 0 : index);
  $("#mergeSkipWarning").hidden = !affectsSeries(record);
  if ($("#mergeSkipWarning").hidden) $("#mergeSkip").removeAttribute("aria-describedby");
  else $("#mergeSkip").setAttribute("aria-describedby", "mergeSkipWarning");
}

export function mergePage(data, submit) {
  if (!data.merge && !record && !art.src) nextScene();
  dispatch = (request, onSuccess) => {
    const body = {action: "merge", request, revision: data.revision};
    // Count the same UTF-8 JSON sent by fetch, including escaping and metadata.
    const bytes = new TextEncoder().encode(JSON.stringify(body)).byteLength;
    sizeError.hidden = bytes <= data.maxActionBytes;
    if (!sizeError.hidden) {
      sizeError.textContent = "This request is " + bytes + " bytes. The limit is " + data.maxActionBytes +
        " bytes. Your draft is intact. " + (request.options?.text ?
          "Save the change in the workspace and select Patch file, or shorten the input." : "Shorten the input and try again.");
      $("#merge .desk").scrollTop = 0;
      return;
    }
    // Match the exact job. Another tab can finish the same action
    // between polls, hiding an earlier failure in this tab.
    submit("action", body, id => { completion = {id, onSuccess}; });
  };
  $("#mergeScope").textContent = workspace(data) + "\nPrimary model · " + data.model;
  const plans = JSON.stringify(data.mergePlans);
  if (catalog !== plans) {
    catalog = plans;
    const list = $("#mergePlans");
    list.replaceChildren();
    for (const row of data.mergePlans || []) {
      const button = element("button", shortTitle(row.title));
      button.title = row.title;
      button.append(element("small", new Date(row.updated * 1000).toLocaleString() + " · " + row.id.slice(0, 6)));
      button.onclick = () => send({action: "open", id: row.id});
      list.append(button);
    }
    if (!list.childElementCount) list.append(element("p", "Your plans will appear here."));
  }
  const active = data.active?.action === "merge" ? data.active : null;
  const result = data.mergeResult;
  const fresh = result && result.id !== lastResult;
  if (fresh) {
    lastResult = result.id;
    if (!result.error && completion?.id === result.id) completion.onSuccess?.();
    if (completion && completion.id <= result.id) completion = null;
    if (result.error || (!active && ["skip", "apply", "draft"].includes(result.task) &&
        data.merge?.mode === "series" && data.merge.items.some(item => item.status === "pending"))) {
      $("#merge .desk").scrollTop = 0;
    }
  }
  const pending = active && data.approval;
  const confirm = $("#mergeConfirm");
  $("#mergePending").hidden = !pending?.path;
  confirm.hidden = pending?.kind !== "mergeCheck";
  if (!confirm.hidden) {
    confirm.querySelector("pre").textContent = pending.prompt;
    const answer = value => submit("reply", {turn: pending.turn, id: pending.id, answer: value});
    guardAction($("#allowMergeCheck"), pending.id, () => answer("yes"));
    guardAction($("#declineMergeCheck"), pending.id, () => answer("no"));
    if (confirm.dataset.prompt !== pending.id) {
      confirm.dataset.prompt = pending.id;
      $("#merge .desk").scrollTop = 0;
      if (!$("#merge").hidden) confirm.focus();
    }
  }
  if (data.merge && data.mergeRevision !== record?.revision) {
    if (replan.open) replan.close();
    showRecord({...data.merge, revision: data.mergeRevision});
    checks(data);
  } else if (record && detail.hidden && fresh && result.task === "open" && !result.error) {
    view(true);
  }
  const status = $("#mergeStatus");
  const events = active?.events || data.mergeActivity?.events || [];
  const text = active ? active.stopping ? "Stopping…" : active.queued ? "Waiting for workspace" :
    pending ? "Waiting for approval" : events.at(-1)?.text || "Reading changes…" : result?.error || "";
  if (status.textContent !== text) status.textContent = text;
  status.classList.toggle("error", !active && Boolean(result?.error));
  $("#mergeActivity").hidden = !events.length;
  $("#mergeActivity ol").replaceChildren(...events.slice().reverse().map(e => activityItem(e.text, e.at)));
  if (active) guardAction($("#stopMerge"), active.id, id => submit("cancel", {id}));
}

export function mergeControls(data, locked) {
  busy = locked || Boolean(data.active);
  const active = data.active?.action === "merge" ? data.active : null;
  const job = active || data.mergeResult;
  $("#reopenMerge").hidden = detail.hidden || busy || !job?.error || job.task === "open";
  $("#resumeMerge").hidden = detail.hidden || Boolean(active) || !record.items.some(item => item.status === "pending");
  $("#mergeDependencies").hidden = $("#resumeMerge").hidden || record?.mode !== "series";
  $("#mergeReplan").hidden = detail.hidden || !record.items.some(item => item.kind === "transfer" && item.status !== "saved");
  $("#mergeReplan").disabled = busy;
  $("#doReplan").disabled = busy;
  $("#mergeTime").textContent = job ? Math.max(0, ((job.finishedAt ?? Date.now()) - job.startedAt) / 1000).toFixed(1) + " s" : "";
  const stop = $("#stopMerge");
  stop.hidden = !active;
  stop.disabled = locked || !active?.cancellable || active.stopping;
  stop.textContent = active?.queued ? "Cancel queued job" : "Stop";
  for (const button of document.querySelectorAll("#mergePlans button, #startMerge, #refreshMerge, #resumeMerge, #mergeCommands button, #mergeEdit button")) {
    button.disabled = busy;
  }
  $("#mergeConfirm").disabled = locked || !active || active.stopping;
  readOnly = data.configuredPolicy === "disabled";
  editControls();
  $("#newMerge").disabled = Boolean(active);
  $("#askMerge").disabled = busy || !question.value.trim();
}
