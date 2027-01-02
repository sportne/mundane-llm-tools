// A selection is an unsent, tab-local draft for one message. The server only
// receives it on Send. Never infer a recipient from an agent's name or report.
import { copyButton, element, format } from "./format.js";
import { confirmDiscard, confirmRecipientRemoval } from "./sessions.js";

const $ = selector => document.querySelector(selector);
const opener = $("#agents");
const menu = $("#agentMenu");
const body = $("#agentBody");
const actions = $("#agentActions");
const limit = 4;
const verifySave = "Use Save to check the previous save before continuing.";
const privacy = "Agents make extra model requests. Saving this chat also saves their private conversations and read results in plaintext.";
let state, locked, request, submit, select, selection, chosen, sharingReset, readEditor, editorChanged, refreshPersonalities;

function button(text, click, style, disabled = false) {
  const control = element("button", text, style);
  control.type = "button";
  control.onclick = click;
  control.disabled = disabled;
  return control;
}

// Track only otherwise available actions. Reconnecting must not enable an
// action blocked by chat state or rebuild an open editor or confirmation.
function serverButton(text, click, style, disabled = false) {
  const control = button(text, () => {
    if (!locked && control.isConnected && !control.disabled) click();
  }, style, locked || disabled);
  if (!disabled) control.dataset.server = "";
  return control;
}

export function address(data, targets) {
  if (!targets.length) return;
  const {chatId, conversation, count} = data;
  return {targets, chatId, conversation, count, generation: data.agents.generation};
}

export function targetsForSend({targets}) {
  return targets.map(target => {
    const {id, personality, context, context_turns, model, reasoning_effort} = target;
    if (id) return {id, context, context_turns};
    if (personality) return {personality, context, context_turns, model, reasoning_effort};
    return target;
  });
}

function previousChat(draft) {
  return draft.chatId !== state.chatId || draft.conversation !== state.conversation;
}

function stale(draft) {
  return draft.generation !== state.agents.generation || draft.count !== state.count;
}

// "Recent 1" can now mean an entirely different exchange. Clear sharing on
// every recipient in the picker without mutating the original composer draft.
function resetSharing() {
  chosen = chosen.map(target => {
    if (target.context === "none") return target;
    sharingReset = true;
    return {...target, context: "none", context_turns: 0};
  });
}

function entry(id) {
  return state.agents.entries.find(a => a.id === id);
}

function short(id) {
  let n = 9;
  while (n < id.length && state.agents?.entries.some(a => a.id !== id && a.id.startsWith(id.slice(0, n)))) n++;
  return id.slice(0, n);
}

// New recipients have no server ID. Use their position in the outgoing
// group to distinguish identical names without changing the submitted name.
function selectionNumber(target, targets) {
  if (!target.id && targets.some(t => t !== target && !t.id && t.name === target.name))
    return " · Selection " + (targets.indexOf(target) + 1);
  return "";
}

function label(target, targets) {
  return target.id ? target.name + " " + short(target.id) : target.name + selectionNumber(target, targets) + " · New";
}

export function recipientName(target, targets) {
  return target.id && targets.some(t => t !== target && t.name === target.name) ?
    label(target, targets) : target.name + selectionNumber(target, targets);
}

function shared(target) {
  if (selection?.targets.includes(target) && previousChat(selection)) return "Previous chat";
  if (target.context === "none") return "No parent dialogue";
  const n = state.agents.exchanges;
  const count = target.context === "full" ? n : Math.min(target.context_turns, n);
  const prefix = target.context === "recent" && state.agents.compacted ? "up to " : "+";
  return prefix + count + (count === 1 ? " exchange" : " exchanges");
}

function explorerIssue() {
  if (state.uncertain) return "Verify the uncertain worker write first.";
  if (!state.agents.readers.length) return "Enable a workspace reader in Tools.";
  return "";
}

function personalityIssue(target) {
  if (!target.personality) return "";
  const preset = state.agents.personalities?.find(p => p.key === target.personality);
  if (!preset) return "Personality unavailable. Choose another personality or remove this recipient.";
  if (["name", "profile", "instructions"].some(field => preset[field] !== target[field]))
    return "Personality changed. Open Settings and select it again to review the new instructions.";
  return "";
}

function unavailable(target) {
  if (target.id) {
    const agent = entry(target.id);
    if (!agent) return "Agent closed. Remove it to continue.";
    if (agent.paused) return agent.paused;
    if (!state.tools.includes("followup_agent")) return "Enable followup_agent in Tools.";
  } else if (!state.tools.includes("spawn_agent")) return "Enable spawn_agent in Tools.";
  else if (target.model && !state.agents.models.includes(target.model)) return "Model unavailable. Choose a model in Settings.";
  return personalityIssue(target) || (target.profile === "explorer" ? explorerIssue() : "");
}

function nameError(name, profile, others) {
  // Match Python str.isprintable(): only ASCII space is allowed among
  // Unicode separators, and controls and format characters are excluded.
  if (!name.trim() || [...name].length > 48 || /[\p{C}\p{Z}]/u.test(name.replaceAll(" ", "")))
    return "Use 1 to 48 printable characters and ordinary spaces.";
  if (name === profile && others.some(t => !t.id && !t.personality && t.profile === profile && t.name === profile))
    return "Already selected Quick " + profile + ". Give this agent a different name.";
  return "";
}

function problem(targets) {
  const fresh = targets.filter(t => !t.id);
  if (fresh.length && fresh.length + state.agents.entries.length > state.agents.max) return "No room for these new agents. Close an agent or remove a recipient.";
  for (const target of fresh) {
    const error = target.personality ? "" : nameError(target.name, target.profile, fresh.filter(t => t !== target));
    if (error) return error;
  }
  for (const target of targets) {
    const reason = unavailable(target);
    if (reason) return target.name + " · " + reason;
  }
  return "";
}

function blocked() {
  if (state.agents?.unverified) return verifySave;
  if (state.agents?.saveBlocked) return "Save this chat before sending another message.";
  if (!selection) return "";
  if (previousChat(selection)) return "These recipients belong to a different chat. Clear them and choose again.";
  if (!state.agents?.enabled) return "Agents are off. Enable them or clear recipients to message the lead.";
  if (state.active) return "Your recipients are waiting. Clear them to message the lead instead.";
  if (!$("#attachments").hidden) return "Agents accept text only. Remove images or clear recipients.";
  if (stale(selection))
    return "The chat changed. Review recipients and sharing before sending.";
  return problem(selection.targets);
}

function removeRecipients(target) {
  const draft = selection;
  const removed = target ? [target] : draft.targets;
  const remove = () => {
    if (draft !== selection) return;
    const kept = draft.targets.filter(t => !removed.includes(t));
    select(kept.length ? {...draft, targets: kept} : undefined);
  };
  if (removed.some(t => !t.id && t.instructions))
    confirmRecipientRemoval(target && target.name + selectionNumber(target, draft.targets), remove);
  else remove();
}

function drawAddress() {
  const row = $("#recipients");
  row.hidden = !selection;
  row.replaceChildren();
  if (!selection) return;
  row.append(element("strong", "Next message to"));
  const {targets} = selection;
  for (const target of targets) {
    const name = recipientName(target, targets);
    const remove = button(name + (target.context !== "none" ? " " + shared(target) : "") + " ×",
      () => removeRecipients(target), "agentChip");
    remove.setAttribute("aria-label", "Remove " + label(target, targets));
    remove.title = label(target, targets) + " · " + shared(target);
    row.append(remove);
  }
  row.append(button(previousChat(selection) ? "View" : "Edit", () => opener.click(), "editAgents"), button("Clear", () => removeRecipients()));
}

// The form rechecks validity after typing, file changes and each poll. Keep
// focused controls in place across unrelated status and streaming updates.
export function agentControls(data, draft, busy, offline) {
  const switched = state?.chatId !== data?.chatId || state?.conversation !== data?.conversation;
  const refresh = switched || state?.agents?.generation !== data?.agents?.generation || state?.count !== data?.count;
  const before = state?.agents?.personalities, after = data?.agents?.personalities;
  const personalitiesChanged = before !== after && JSON.stringify(before) !== JSON.stringify(after);
  const workChanged = personalitiesChanged || state?.active?.id !== data?.active?.id || state?.pendingInput?.id !== data?.pendingInput?.id ||
    state?.uncertain !== data?.uncertain || state?.agents?.readers?.length !== data?.agents?.readers?.length ||
    state?.agents?.toggleBlocked !== data?.agents?.toggleBlocked || state?.agents?.saveBlocked !== data?.agents?.saveBlocked ||
    state?.agents?.unverified !== data?.agents?.unverified;
  state = data;
  locked = busy || offline;
  if (menu.open && (refresh || workChanged)) {
    if (switched || !state.agents) menu.close();
    else if (chosen) {
      if (refresh) resetSharing();
      if (body.querySelector("textarea")) {
        if (personalitiesChanged) refreshPersonalities();
        updateEditor(refresh);
      } else roster();
    }
  }
  if (menu.open) {
    for (const control of menu.querySelectorAll("[data-server]")) control.disabled = locked;
  }
  opener.hidden = !state?.agents || Boolean(state.demo);
  opener.disabled = busy || (offline && !draft);
  if (!state) return {};
  const enabled = state.agents?.enabled;
  if (refresh || draft !== selection) {
    selection = draft;
    drawAddress();
  }
  for (const control of document.querySelectorAll("#recipients button")) {
    if (control.classList.contains("editAgents")) {
      control.disabled = busy;
      control.textContent = offline || !enabled || previousChat(selection) ? "View" : "Edit";
    } else control.disabled = locked;
  }
  opener.classList.toggle("enabled", enabled);
  $("#agents span").textContent = enabled ? selection?.targets.length || "" : "Off";
  const reason = blocked();
  const hint = reason || (selection && "One message only · Text only · Agents run one at a time");
  return {reason, hint};
}

function updateEditor(refresh) {
  // A peer may start working or switch models while we type a personality.
  const busy = state.active || state.pendingInput || state.agents.saveBlocked;
  $("#agentProfile").onchange();
  if (refresh) {
    const sharing = $("#agentSharing");
    if (sharing.value !== "none") sharingReset = true;
    sharing.value = "none";
    sharing.onchange();
    sharing.disabled = true;
    const model = $("#agentBody details select");
    setModels(model, model.value);
    model.onchange();
  }
  $("#agentCount").textContent = busy ? "Chat busy · You can still add to your draft" :
    !state.agents.enabled ? "Agents off · You can still add to your draft" :
    $("#agentSharing").disabled ? "Chat changed · Review sharing in Settings" : "Chat changed · Review recipients";
}

export function setupAgents(fetchData, dispatch, apply) {
  request = fetchData;
  submit = dispatch;
  select = apply;
  opener.onclick = () => {
    if (selection && (locked || previousChat(selection))) return viewRecipients(selection);
    menu.showModal();
    chosen = selection ? selection.targets.slice() : [];
    sharingReset = false;
    if (chosen.length && stale(selection)) resetSharing();
    roster();
  };
  $("#dismissAgents").onclick = dismiss;
  menu.oncancel = event => {
    event.preventDefault();
    dismiss();
  };
  menu.onclose = () => {
    if (menu.open) return;
    body.replaceChildren();
    actions.replaceChildren();
    chosen = readEditor = editorChanged = refreshPersonalities = undefined;
  };
}

function page(title, subtitle, ...controls) {
  readEditor = editorChanged = refreshPersonalities = undefined;
  $("#agentTitle").textContent = title;
  $("#agentCount").textContent = subtitle;
  body.replaceChildren();
  actions.replaceChildren(...controls);
  $("#agentTitle").focus();
}

function note(text, style) {
  body.append(element("p", text, style));
}

// Snapshot the editor before a peer replaces or closes its chat. Incomplete
// fields are fine here. A different conversation can only view this draft.
export function pickerDraft() {
  if (!menu.open || !chosen) return;
  const targets = chosen.slice();
  if (editorChanged?.()) readEditor(targets);
  if (targets.some(target => !selection?.targets.includes(target))) return address(state, targets);
}

function showInstructions(targets) {
  for (const target of targets) {
    body.append(element("h3", label(target, targets)));
    note([target.profile, target.model, target.reasoning_effort].filter(Boolean).join(" · "));
    if (target.instructions) {
      note(target.instructions, "agentText");
      body.append(copyButton("Copy instructions", target.instructions, 2000));
    }
  }
}

export function viewRecipients(draft) {
  chosen = undefined;
  menu.showModal();
  const previous = previousChat(draft);
  page(previous ? "Previous recipients" : "Draft recipients", "Read only", button("Done", () => menu.close()));
  if (previous) {
    note("These recipients belong to a different chat. Copy any instructions you want to reuse before clearing the selection.");
    if (!locked) actions.append(button("Clear selection", () => { menu.close(); removeRecipients(); }));
  }
  showInstructions(draft.targets);
}

function unapplied() {
  return chosen.some(t => !t.id && t.instructions !== undefined && !selection?.targets.includes(t));
}

function dismiss() {
  const close = () => menu.close();
  if (editorChanged?.() || (chosen && unapplied())) {
    confirmDiscard("Discard agent changes?", "Unapplied settings and standing instructions will be lost.", close);
  } else close();
}

function applySelection() {
  menu.close();
  // Reapplying an unchanged draft must preserve its link to an unconfirmed request.
  const unchanged = selection && !stale(selection) && chosen.length === selection.targets.length &&
    chosen.every((target, i) => target === selection.targets[i]);
  select(unchanged ? selection : address(state, chosen));
}

function manage(action, options) {
  const proceed = () => {
    menu.close();
    submit("action", {action, ...options, revision: state.revision, conversation: state.conversation});
  };
  if (unapplied()) {
    page("Discard unapplied changes?", "", button("Cancel", roster), serverButton("Discard and continue", proceed, "primary"));
    note("Unapplied agent settings and standing instructions will be lost. Your message and previously applied recipients will stay.");
  } else proceed();
}

function roster() {
  const {enabled, entries, max, readers, saveBlocked, toggleBlocked, unverified} = state.agents;
  const busy = Boolean(state.active || state.pendingInput || saveBlocked);
  const count = entries.length + " of " + max + " open";
  page("Agents", count, button(enabled && !busy ? "Cancel" : "Done", dismiss));
  const setting = element("div", undefined, "agentSetting");
  const status = element("div");
  status.append(element("strong", enabled ? "Agents on" : "Agents off"),
    element("small", unverified ? verifySave : toggleBlocked ? "Save the chat before changing settings." :
      busy ? "Finish active work and resolve pending messages first." : "Applies to this chat across tabs."));
  setting.append(status, serverButton(enabled ? "Disable agents" : "Enable agents",
    () => manage("agents", {enabled: !enabled}), enabled ? "" : "primary", busy || toggleBlocked));
  body.append(setting);
  if (sharingReset) note("Parent dialogue was reset when the chat changed. Review each recipient’s current sharing in Settings.", "error");
  if ((!enabled || busy) && unapplied()) {
    note("Keep the selected recipients with your draft. You can review them before sending.");
    actions.firstChild.textContent = "Discard draft changes";
    actions.append(button("Keep draft", applySelection, "primary"));
  }
  if (!enabled) {
    showInstructions(chosen);
    note("Enable agents to ask for independent reports or let the lead delegate. Switching off preserves existing agents and their history.");
    note(privacy);
    return;
  }
  const creating = chosen.filter(t => !t.id);
  const full = creating.length + entries.length >= max;
  const cannotAdd = full || chosen.length >= limit || !state.tools.includes("spawn_agent");
  if (!busy) note("Send one brief to up to four agents. They answer independently, one at a time.");
  const quick = element("div", undefined, "agentQuick");
  quick.append(button("+ New agent", () => edit({profile: "opinion", context: "none"}), "", cannotAdd));
  body.append(quick);
  if (!busy) {
    for (const profile of ["opinion", "explorer"]) {
      const fresh = {name: profile, profile, context: "none"};
      quick.append(button("Quick " + profile, () => {
        chosen.push(fresh);
        roster();
      }, "", cannotAdd || Boolean(unavailable(fresh)) || Boolean(nameError(profile, profile, creating))));
    }
    if (full) note("All slots are in use or selected. Existing agents can still take follow-ups.");
    if (!state.tools.includes("spawn_agent")) note("Enable spawn_agent in Tools to create agents.");
    if (!readers.length || state.uncertain) note(explorerIssue());
    else note("Opinion uses text only. Explorer can also read the workspace.");
  }
  const list = [...entries, ...chosen.filter(t => !t.id || !entry(t.id))];
  if (list.length) {
    const line = element("div", undefined, "agentHeader");
    line.append(element("strong", "In this chat"));
    if (entries.length && !busy) line.append(serverButton("Close all", () => confirmClose(), "link"));
    body.append(line);
  }
  for (const agent of list) {
    const {id, name, profile} = agent;
    const number = selectionNumber(agent, chosen);
    const target = chosen.find(t => id ? t.id === id : t === agent);
    const row = element("div", undefined, "agentRow");
    const choice = element("label");
    const box = element("input");
    box.type = "checkbox";
    const reason = unavailable(agent);
    box.checked = Boolean(target);
    box.disabled = busy || (!target && (chosen.length >= limit || Boolean(reason)));
    box.onchange = () => {
      if (target?.instructions && !id) {
        box.checked = true;
        page("Remove " + name + number + "?", "", button("Cancel", roster), button("Remove", () => {
          chosen = chosen.filter(t => t !== target);
          roster();
        }, "primary"));
        note("This draft and its standing instructions will be discarded.");
        return;
      }
      if (target) chosen = chosen.filter(t => t !== target);
      else chosen.push({id, name, profile, context: "none"});
      const index = list.indexOf(agent);
      const top = body.scrollTop;
      roster();
      body.querySelectorAll("input")[index]?.focus({preventScroll: true});
      body.scrollTop = top;
    };
    const info = element("span");
    const heading = element("strong", name + number);
    const existing = id && entry(id);
    const role = existing ? short(id) + " · " + (agent.owner === "user" ? "You" : "Lead") : id ? "Closed" : "New";
    heading.append(element("small", role));
    const saved = agent.unloaded ? "Saved, unloaded" : agent.saved ? "Saved" : "In memory";
    const route = id ? agent.model : agent.model || "Inherit " + state.model;
    const description = target ? [route, shared(target)].join(" · ") :
      [route, agent.effort || "Provider default", saved].join(" · ");
    info.append(heading, element("small", profile + " · " + description));
    if (reason || agent.lastFailure) info.append(element("small", reason || "Last attempt " + agent.lastFailure, "error"));
    choice.append(box, info);
    row.append(choice);
    if (!id || (!state.active && existing)) {
      const title = target ? "Settings" + number : "Details";
      const control = id ? serverButton(title, () => inspect(agent, target), "link") : button(title, () => edit(target), "link");
      control.setAttribute("aria-label", control.textContent + " for " + (id ? label(agent) : name));
      row.append(control);
    }
    body.append(row);
  }
  if (!busy) {
    const issue = problem(chosen);
    if (issue) note(issue, "error");
    if (entries.length) note("You and the lead can both follow up and replace an agent’s latest report. After your first successful assignment, only you can close that agent.");
    if (state.agents.compacted) note("Earlier dialogue was compacted and cannot be shared.");
    actions.prepend(element("span", chosen.length + " of " + limit + " selected"));
    actions.append(button(chosen.length ? "Use for next message" : "Clear selection", applySelection,
      "primary", Boolean(issue) || (!chosen.length && !selection)));
  }
  note(privacy);
}

function confirmClose(agent) {
  const name = agent ? label(agent) : "all " + state.agents.entries.length + " agents";
  page("Close " + name + "?", "", button("Cancel", roster),
    serverButton(agent ? "Close agent" : "Close all", () => manage("agentClose", {id: agent?.id || "all", confirm: true}), "primary"));
  note("Remove private history when the chat is saved. Published reports remain. This cannot be undone.");
}

async function inspect(agent, target) {
  const {chatId, conversation, revision} = state;
  const close = serverButton("Close agent", () => confirmClose(agent), "link",
    Boolean(state.agents.unverified || (state.pendingInput && (!state.agents.saveBlocked || agent.saved))));
  const back = button("Back", roster);
  page(agent.name, short(agent.id), back, close);
  note("Loading the last successful assignment…");
  try {
    const response = await request("agent-detail", {conversation, revision, id: agent.id});
    const detail = await response.json();
    // An unloaded checkpoint can reveal a pause even when its scope
    // prevents reading the report. A conflict (409) says nothing about it.
    if ((response.ok || response.status === 422) && state?.chatId === chatId &&
        state.revision === revision && state.conversation === conversation && entry(agent.id)) {
      const row = entry(agent.id);
      if (response.ok) row.unloaded = false;
      row.paused = response.ok ? detail.paused : detail.error;
      if (selection?.targets.some(t => t.id === agent.id)) select(selection);
      if (menu.open && body.querySelector(".agentSetting")) roster();
    }
    if (!menu.open || !back.isConnected) return;
    if (!response.ok) {
      if (!detail.error) throw Error();
      body.replaceChildren(element("p", detail.error, "error"));
      return;
    }
    edit(target || {id: agent.id, name: agent.name, profile: agent.profile, context: "none"}, detail, close);
  } catch {
    if (menu.open && back.isConnected) body.replaceChildren(element("p", "Details unavailable. Check the chat and workspace permissions, then reopen this agent.", "error"));
  }
}

function field(title, control) {
  const wrapper = element("label", title, "agentField");
  wrapper.append(control);
  return wrapper;
}

function options(items, selected) {
  const list = element("select");
  for (const [value, text] of items) list.add(new Option(text, value, false, value === selected));
  return list;
}

function setModels(list, selected) {
  list.replaceChildren(new Option("Inherit · " + state.model, ""));
  for (const id of state.agents.models) list.add(new Option(id, id));
  if (selected && !state.agents.models.includes(selected)) {
    list.add(new Option(selected + " · Unavailable", selected));
  }
  list.value = selected || "";
}

function edit(target, detail, close) {
  const {effort, exchanges, readers} = state.agents;
  const agent = entry(target.id);
  const index = chosen.indexOf(target);
  const back = button("Back", () => {
    if (editorChanged?.()) confirmDiscard("Discard these edits?", "Changes since opening this agent will be lost.", roster);
    else roster();
  });
  page(agent ? agent.name : index >= 0 ? "Edit agent" : "New agent", agent ? short(agent.id) : "For the next message", back);
  const name = element("input");
  const profile = options([["opinion", "Opinion · supplied text only"], ["explorer", "Explorer · includes workspace readers"]], target.profile);
  const instructions = element("textarea");
  const model = element("select");
  const inherited = effort || "Provider default";
  const levels = ["none", "minimal", "low", "medium", "high", "xhigh"];
  const reasoning = options([["", "Inherit · " + inherited], ...levels.map(level => [level, level])], target.reasoning_effort);
  const advanced = element("details");
  const oldPreset = ":previous:"; // Not a valid configured key.
  const personality = element("select");
  personality.id = "agentPersonality";
  let preview = target.personality ? {...target, key: target.personality} : undefined;
  const previewIssue = () => preview && personalityIssue({...preview, personality: preview.key});
  const customFields = () => {
    const role = preview ? {personality: preview.key, name: preview.name, profile: preview.profile, instructions: preview.instructions} :
      {name: name.value || "Unnamed agent", profile: profile.value, instructions: instructions.value};
    return {...role, model: model.value, reasoning_effort: reasoning.value};
  };
  if (detail) {
    actions.append(close);
    note([agent.profile, agent.model, "Requested effort " + (agent.effort || "provider default"), detail.mode, detail.api].join(" · "));
    if (detail.translator) note("Translator " + detail.translator + " · " + (detail.translatorEffort || "provider default"));
    note("Initial access · " + (detail.allowed.join(", ") || "Text only"));
    if (detail.allowed.length) note("Current readers · " + (detail.allowed.filter(r => readers.includes(r)).join(", ") || "None"));
    body.append(element("h3", "Standing instructions"), element("p", detail.instructions || "None", "agentText"),
      element("h3", "Last successful assignment"), element("p", detail.report || "None", "agentText"));
    note("You and the lead can both follow up and replace the latest report. " +
      (agent.owner === "lead" ? "The lead can close this agent until your first successful assignment." : "Only you can close this agent."));
    if (detail.paused || unavailable(target) || state.pendingInput || state.agents.saveBlocked) {
      note(state.agents.unverified ? verifySave : detail.paused || unavailable(target) || "Resolve pending work before selecting agents.", "error");
      return;
    }
  } else {
    name.value = target.name || "";
    name.required = true;
    name.placeholder = "Kim";
    name.autocomplete = "off";
    instructions.value = target.instructions || "";
    instructions.rows = 3;
    profile.id = "agentProfile";
    const personalityStatus = element("p", "", "error");
    profile.onchange = () => {
      const reason = explorerIssue();
      profile.options[1].disabled = Boolean(reason);
      profile.options[1].text = "Explorer · " + (reason || "includes workspace readers");
      const issue = previewIssue();
      personalityStatus.textContent = issue || "";
      personalityStatus.hidden = !issue;
      actions.querySelector(".primary").disabled = Boolean(issue || (profile.value === "explorer" && reason) ||
        (index < 0 && chosen.length >= limit));
    };
    let adHoc = target.personality ? ["", "opinion", ""] : [name.value, profile.value, instructions.value];
    const instructionLabel = field("Standing instructions · Optional", instructions);
    const personalityLabel = field("Personality", personality);
    refreshPersonalities = () => {
      const catalog = state.agents.personalities || [];
      const previous = previewIssue();
      personality.replaceChildren(new Option("Ad hoc", ""),
        ...catalog.map(p => new Option(p.name + " (" + p.key + ")", p.key)));
      if (previous) personality.add(new Option(preview.key + " · Previous selection", oldPreset));
      personality.value = previous ? oldPreset : preview?.key || "";
      personalityLabel.hidden = !catalog.length && !preview;
    };
    personality.onchange = () => {
      if (!preview) adHoc = [name.value, profile.value, instructions.value];
      if (personality.value !== oldPreset)
        preview = state.agents.personalities?.find(p => p.key === personality.value);
      [name.value, profile.value, instructions.value] = preview ? [preview.name, preview.profile, preview.instructions] : adHoc;
      name.readOnly = instructions.readOnly = profile.disabled = Boolean(preview);
      instructions.placeholder = preview ? "No standing instructions" :
        "You’re a skeptical tester. Find a case the proposed fix misses.";
      refreshPersonalities();
      profile.onchange();
    };
    body.append(personalityLabel);
    body.append(personalityStatus);
    body.append(field("Name", name), field("Profile", profile), instructionLabel);
    const summary = element("summary");
    setModels(model, target.model);
    model.onchange = reasoning.onchange = () => {
      summary.textContent = "Model and reasoning · " + (model.value || state.model) + " · " + (reasoning.value || inherited);
    };
    model.onchange();
    advanced.append(summary, field("Model", model), field("Requested effort", reasoning));
    readEditor = targets => {
      if (index < 0 && !preview && !name.value && !instructions.value && !model.value && !reasoning.value && profile.value === "opinion") return;
      targets[index < 0 ? targets.length : index] = {...customFields(), context: "none"};
    };
    name.focus();
  }
  const share = options([["none", "None"], ["recent", "Recent exchanges"], ["full", "All retained dialogue"]], target.context);
  share.id = "agentSharing";
  const turns = element("input");
  turns.type = "number";
  turns.min = 1;
  turns.max = Math.max(1, exchanges);
  turns.required = true;
  turns.value = Math.min(target.context_turns || 1, Number(turns.max));
  const count = field(state.agents.compacted ? "Maximum number of exchanges" : "Number of exchanges", turns);
  const hint = element("p");
  share.options[1].disabled = share.options[2].disabled = !exchanges;
  if (!exchanges) share.value = "none";
  share.onchange = () => {
    count.hidden = share.value !== "recent";
    hint.textContent = (agent ? "Keeps its own history. " : "Starts with your brief and instructions. ") +
      (share.value === "none" ? "No parent dialogue added." : "Includes parent questions and answers, which may contain prior reports.") +
      (state.agents.compacted ? " Earlier compacted dialogue omitted." : "");
  };
  share.onchange();
  body.append(field("Parent dialogue · " + exchanges + " available", share), count, hint);
  const fields = agent ? [share, turns] : [name, profile, instructions, model, reasoning, share, turns];
  // A catalog refresh changes the dropdown value, not the staged role.
  const values = () => [preview?.key, preview?.instructions, ...fields.map(field => field.value)];
  const initial = values();
  const changed = () => values().some((value, i) => value !== initial[i]);
  if (!agent) {
    body.append(advanced);
    editorChanged = changed;
  }
  note(privacy);
  actions.append(button(index >= 0 ? "Apply settings" : "Add to selection", () => {
    if (index >= 0 && !changed()) return roster();
    if (!count.hidden && !turns.reportValidity()) return;
    let updated = {context: share.value};
    if (!count.hidden) updated.context_turns = turns.valueAsNumber;
    if (agent) {
      updated = {...updated, id: target.id, name: target.name, profile: target.profile};
    } else {
      if (!preview) {
        name.value = name.value.trim();
        name.setCustomValidity(nameError(name.value, profile.value, chosen.filter(t => t !== target)));
        instructions.setCustomValidity(new TextEncoder().encode(instructions.value).length > 8192 ? "Use up to 8 KiB of instructions." : "");
        if (!name.reportValidity() || !instructions.reportValidity()) return;
      }
      updated = {...updated, ...customFields()};
    }
    if (index < 0) chosen.push(updated);
    else chosen[index] = updated;
    roster();
  }, "primary", index < 0 && chosen.length >= limit));
  if (!agent) {
    refreshPersonalities();
    personality.onchange();
  }
}

// Only structured, host-supplied outcomes can label a report or attribute
// work. A transcript loaded from disk can always fall back to plain text.
export function renderReports(answer, turn) {
  const reports = turn.agentReports || [];
  if (!reports.length) return;
  const done = reports.filter(r => ["completed", "limited"].includes(r.status)).length;
  const summary = done + " of " + reports.length + " completed" +
    (turn.error ? " · Results not kept because the lead turn did not finish" : "");
  const list = turn.direct ? element("section") : element("details");
  list.className = "agentReports";
  list.append(element(turn.direct ? "strong" : "summary", (turn.direct ? "" : "Agent activity · ") + summary));
  for (const {id, name, profile, status, report} of reports) {
    const item = element("section");
    // A failed lead turn discards its working roster. Show only what ran.
    const details = turn.error ? [profile, status] : [id?.slice(0, 9), profile, status];
    item.append(element("strong", name), element("small", details.filter(Boolean).join(" · ")));
    if (report && !turn.error) {
      const content = element("div");
      format(content, report);
      item.append(content);
    }
    list.append(item);
  }
  answer.append(list);
}
