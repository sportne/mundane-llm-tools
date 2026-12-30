import { element } from "./format.js";

const $ = selector => document.querySelector(selector);
const menu = $("#toolMenu");
const names = {jira: "Jira", bitbucket: "Bitbucket", gitlab: "GitLab", confluence: "Confluence", sonarqube: "SonarQube"};
// services.py returns short status codes. "reachable" means the service responded, while
// "verified" means the check also confirmed the account.
const labels = {
  missing: "Missing token", unchecked: "Not checked", verified: "Connected",
  reachable: "API reachable", denied: "Access denied", unexpected: "Unexpected response",
  success: "Last request succeeded", failed: "Request failed"
};
const good = ["verified", "reachable", "success"];
const writerDialog = $("#writerDialog");
let state, action, submit, previous, checking, restoreFocus;

// Search the tool descriptions already in the latest state. Group remote tools by service
// and keep them out of the separate workspace list.
function draw() {
  const groups = $("#toolGroups");
  const query = $("#toolSearch").value.trim().toLowerCase();
  groups.replaceChildren();
  const services = Object.entries(state.services);
  const available = state.availableTools || state.tools;
  $("#writeWarning").hidden = state.configuredPolicy !== "never" || !state.writeTools?.length;
  const remote = new Set(services.flatMap(([, service]) => service.tools));
  function group(label, tools, key, service) {
    const matches = tools.filter(name =>
      (label + " " + name + " " + state.descriptions[name]).toLowerCase().includes(query));
    if (!matches.length && (!service || !label.toLowerCase().includes(query))) return;
    const section = element("section");
    const heading = element("h3", label);
    section.append(heading);
    if (service) {
      const status = checking === key ? "Checking…" : labels[service.status] || service.status;
      const color = checking === key || service.status === "unchecked" ? "" :
        good.includes(service.status) ? "ok" : "issue";
      const badge = element("span", status, color);
      badge.setAttribute("role", "status");
      heading.append(badge);
      if (service.status !== "missing") {
        const button = element("button", checking === key ? "Stop" : "Check");
        button.title = checking === key ? "Cancel the check" : "Test the configured service from Python";
        // The button remembers which service it belongs to. Python runs the check with the
        // configured credentials. The page sends just the service name with the action.
        button.dataset.check = key;
        button.onclick = () => {
          if (checking === key) submit("cancel", {id: state.active.id});
          else action("check", {service: key});
        };
        heading.append(button);
      } else section.append(element("small", "Save your chat first. Set the token in the launch environment and restart Mundane."));
      if (service.checked) {
        section.append(element("small", "Last result · " + new Date(service.checked).toLocaleString() +
          (service.status === "reachable" ? " · Access to private projects is unverified." : "")));
      }
    }
    for (const name of matches) {
      const row = element("div");
      const toggle = element("input");
      toggle.type = "checkbox";
      toggle.dataset.tool = name;
      toggle.setAttribute("aria-label", name);
      toggle.checked = state.tools.includes(name);
      toggle.onchange = () => change([name], toggle.checked, toggle);
      const label = element("label");
      label.append(toggle, element("code", name));
      const description = element("span", state.descriptions[name]);
      if (state.writeTools?.includes(name)) description.append(element("small", "Can write files"));
      row.append(label, description);
      section.append(row);
    }
    groups.append(section);
  }
  for (const [key, service] of services) {
    group(names[key] + (state.simulated ? " · simulated" : ""), service.tools, key, service);
  }
  group(state.host ? "SSH workspace" : "Workspace", available.filter(t => !remote.has(t) && t !== "search_history"));
  if (available.includes("search_history")) group("Session history", ["search_history"]);
  if (!groups.childElementCount) groups.append(element("p", "No tools match your filter."));
  $("#serviceInfo").textContent = !services.length ? "No external services configured for chat." :
    state.simulated ? "Offline demo. Jira requests and checks use scripted responses." :
    "Checks use the configured credentials. Results reflect the last request and can change.";
  lockButtons();
}

let locked;
function visibleTools() {
  return [...menu.querySelectorAll("[data-tool]")].map(box => box.dataset.tool);
}

function change(targets, enabled, control) {
  const writers = targets.filter(name => state.writeTools?.includes(name) && !state.tools.includes(name));
  const {chatId, revision} = state;
  const apply = () => {
    if (chatId !== state.chatId || revision !== state.revision || locked || state.active) return;
    restoreFocus = control;
    action("tool", {names: targets, enabled});
  };
  if (!enabled || state.configuredPolicy !== "never" || !writers.length) return apply();
  lockButtons();
  $("#writerInfo").textContent = writers.join(", ") +
    " can change files in permitted directories without asking. This applies to this chat across tabs.";
  $("#cancelWriters").onclick = () => writerDialog.close();
  $("#allowWriters").onclick = () => {
    writerDialog.close();
    apply();
  };
  writerDialog.showModal();
}

function lockButtons() {
  const total = (state.availableTools || state.tools).length;
  const busy = locked || Boolean(state.active);
  const shown = visibleTools();
  const count = shown.filter(name => state.tools.includes(name)).length;
  const scope = $("#toolSearch").value.trim() ? shown.length + " shown" : "all " + total;
  $("#enableTools").textContent = "Enable " + scope;
  $("#disableTools").textContent = "Disable " + scope;
  $("#enableTools").disabled = busy || count === shown.length;
  $("#disableTools").disabled = busy || !count;
  const error = state.result?.action === "tool" && state.result.error;
  $("#toolSummary").textContent = error || (state.tools.length + " of " + total + " enabled for chat");
  for (const box of menu.querySelectorAll("[data-tool]")) {
    box.disabled = busy;
    box.checked = state.tools.includes(box.dataset.tool);
  }
  for (const button of menu.querySelectorAll("[data-check]")) {
    button.disabled = locked || Boolean(state.active && (checking !== button.dataset.check || state.active.stopping));
  }
  if (!busy && restoreFocus) {
    if (document.activeElement === document.body || document.activeElement === menu) {
      const target = restoreFocus.disabled || !restoreFocus.isConnected ? $("#toolSearch") : restoreFocus;
      target.focus({preventScroll: true});
    }
    restoreFocus = null;
  }
}

$("#tools").onclick = () => {
  $("#toolSearch").value = "";
  draw();
  menu.showModal();
  $("#toolGroups").scrollTop = 0;
};
$("#closeTools").onclick = () => menu.close();
$("#enableTools").onclick = event => change(visibleTools(), true, event.currentTarget);
$("#disableTools").onclick = event => change(visibleTools(), false, event.currentTarget);
$("#toolSearch").oninput = draw;

export function updateTools(data, busy, dispatch, send) {
  if (writerDialog.open && data.revision !== state.revision) writerDialog.close();
  if (!menu.open) restoreFocus = null;
  action = dispatch;
  submit = send;
  state = data;
  locked = busy;
  checking = data.active?.action === "check" ? data.active.service : null;
  $("#tools").disabled = false;
  $("#toolBadge").textContent = data.tools.length;
  // Compare the values inside the latest service data. Each JSON response creates new
  // objects even if the contents are identical. Avoid rebuilding an open menu on every
  // poll.
  const key = JSON.stringify([checking, data.services]);
  if (key !== previous) {
    previous = key;
    const states = Object.values(data.services);
    $("#tools").classList.toggle("issue", states.some(s => !good.includes(s.status) && s.status !== "unchecked"));
    if (menu.open) draw();
  }
  if (menu.open) lockButtons();
}
