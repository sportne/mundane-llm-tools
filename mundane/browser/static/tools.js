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
let state, action, submit, previous, checking;

// Search the tool descriptions already in the latest state. Group remote tools by service
// and keep them out of the separate workspace list.
function draw() {
  const groups = $("#toolGroups");
  const query = $("#toolSearch").value.trim().toLowerCase();
  groups.replaceChildren();
  const services = Object.entries(state.services);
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
      } else section.append(element("small", "Set the configured token in the launch environment and restart Mundane."));
      if (service.checked) {
        section.append(element("small", "Last result · " + new Date(service.checked).toLocaleString() +
          (service.status === "reachable" ? " · Access to private projects is unverified." : "")));
      }
    }
    for (const name of matches) {
      const row = element("div");
      row.append(element("code", name), element("span", state.descriptions[name]));
      section.append(row);
    }
    groups.append(section);
  }
  for (const [key, service] of services) {
    group(names[key] + (state.simulated ? " · simulated" : ""), service.tools, key, service);
  }
  group(state.host ? "SSH workspace" : "Workspace", state.tools.filter(t => !remote.has(t) && t !== "search_history"));
  if (state.tools.includes("search_history")) group("Session history", ["search_history"]);
  if (!groups.childElementCount) groups.append(element("p", "No tools match your filter."));
  $("#serviceInfo").textContent = !services.length ? "No external services configured for chat." :
    state.simulated ? "Offline demo. Jira requests and checks use scripted responses." :
    "Checks use the configured credentials. Results reflect the last request and can change.";
  lockButtons();
}

let locked;
function lockButtons() {
  for (const button of menu.querySelectorAll("[data-check]")) {
    button.disabled = locked || Boolean(state.active && (checking !== button.dataset.check || state.active.stopping));
  }
}

$("#tools").onclick = () => {
  $("#toolSearch").value = "";
  draw();
  menu.showModal();
  $("#toolGroups").scrollTop = 0;
};
$("#closeTools").onclick = () => menu.close();
$("#toolSearch").oninput = draw;

export function updateTools(data, busy, dispatch, send) {
  action = dispatch;
  submit = send;
  state = data;
  locked = busy;
  checking = data.active?.action === "check" ? data.active.service : null;
  $("#tools").disabled = false;
  // Compare the values inside the latest service data. Each JSON response creates new
  // objects even if the contents are identical. Avoid rebuilding an open menu on every
  // poll.
  const key = JSON.stringify([checking, data.services]);
  if (key !== previous) {
    previous = key;
    $("#toolBadge").textContent = data.tools.length;
    const states = Object.values(data.services);
    $("#tools").classList.toggle("issue", states.some(s => !good.includes(s.status) && s.status !== "unchecked"));
    if (menu.open) draw();
  }
  if (menu.open && data.approval) menu.close();
  if (menu.open) lockButtons();
}
