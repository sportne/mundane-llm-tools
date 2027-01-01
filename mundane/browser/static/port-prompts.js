import { element } from "./format.js";

const box = document.querySelector("#questionBox");
const heading = document.querySelector("#portQuestion");
const content = document.querySelector("#replyChoices");
let current;
// Keep one unsent answer per migration in this tab. A resume creates a fresh
// prompt ID, so match the displayed question and plan instead of the ID.
const drafts = new Map();

export function hasAnswerDraft() {
  return drafts.size > 0;
}

function questionKey(migration, item) {
  const {source, target, objective, tests, components, recommendations, gaps} = migration;
  return JSON.stringify([source, target, objective, tests, components, recommendations, gaps,
    item.kind, item.prompt, item.errors]);
}

// Each choice has three parts in order. The first is the answer Python expects, the second
// is the button label and the third explains what will happen.
const tests = [
  ["extend", "Extend coverage", "Port existing tests and add tests for missing cases."],
  ["port", "Port existing tests", "Translate the current tests without adding new cases."],
  ["none", "Skip test creation", "Leave test writing to you. Configured checks can still run."]
];
const modes = [
  ["guided", "Guided", "Pause after each component and ask before correcting findings."],
  ["automatic", "Automatic", "Continue between components and attempt corrections. Keep your approval rules."],
  ["unattended", "Unattended", "Run without prompts after setup. Defer work that still needs approval."]
];
const writes = [
  ["file", "Review every file", "Inspect each diff before saving. Unattended runs defer these edits."],
  ["destination", "Approve by directory", "Choose whether to allow writes across the destination in the next step."]
];

// run is a function supplied by the caller. Wait until activation to call it and ignore
// extra clicks in a double-click so they cannot advance a second prompt.
function button(label, hint, run, style) {
  const control = element("button", label, style);
  control.type = "button";
  control.title = hint;
  control.onclick = event => {
    if (event.detail <= 1) run();
  };
  return control;
}

function row(...buttons) {
  const group = element("div", undefined, "row");
  group.append(...buttons);
  content.append(group);
  return group;
}

function options(title, choices, answer) {
  heading.textContent = title;
  const group = element("div", undefined, "portOptions");
  for (const [value, label, description] of choices) {
    const choice = button(label, description, () => answer(value));
    choice.append(element("small", description));
    group.append(choice);
  }
  content.append(group);
}

// Free-form questions get a text box tied to the heading for screen readers. Enable
// submission only after the user types something besides whitespace.
function textAnswer(title, placeholder, label, answer, draft) {
  heading.textContent = title;
  const input = element("textarea");
  input.rows = 3;
  input.placeholder = placeholder;
  input.setAttribute("aria-labelledby", "portQuestion");
  const send = button(label, label, () => answer(input.value.trim()), "primary");
  const saved = drafts.get(draft.name);
  if (saved?.key === draft.key) input.value = saved.text;
  send.disabled = !input.value.trim();
  input.oninput = () => {
    send.disabled = !input.value.trim();
    if (input.value) drafts.set(draft.name, {...draft, text: input.value});
    else drafts.delete(draft.name);
  };
  content.append(input);
  return row(send);
}

function plan(migration, item, answer, draft) {
  const parts = migration.components;
  const dryRun = item.kind === "dryRun";
  const errors = item.errors || [];
  heading.textContent = dryRun ? "Edit the plan" : "Review the plan";
  const strategy = tests.find(([key]) => key === migration.tests);
  content.append(element("p", (strategy?.[1] || "Tests") + " · Changes to this plan are saved as you go."));
  if (!dryRun && item.scope) content.append(element("p", item.scope));
  const list = element("div", undefined, "planList");
  // Translate an arrow click into the order command understood by the workflow. Rearrange a
  // copy of the IDs and let Python publish the updated plan.
  function move(index, direction) {
    const ids = parts.map(part => part.id);
    const [id] = ids.splice(index, 1);
    ids.splice(index + direction, 0, id);
    answer("order " + ids.join(" "));
  }
  parts.forEach((part, i) => {
    const line = element("div", undefined, "planRow");
    const info = element("div");
    info.append(element("strong", part.id), " · " + part.description);
    info.append(element("small", part.sources.join(", ") + " → " + part.targets.join(", ")));
    if (part.depends.length) info.append(element("small", "Requires " + part.depends.join(", ")));
    if (part.excluded) info.append(element("small", "Excluded from conversion"));
    const up = button("↑", "Move " + part.id + " earlier", () => move(i, -1));
    const down = button("↓", "Move " + part.id + " later", () => move(i, 1));
    up.setAttribute("aria-label", up.title);
    down.setAttribute("aria-label", down.title);
    up.disabled = i === 0;
    down.disabled = i === parts.length - 1;
    const label = part.excluded ? "Include" : "Exclude";
    const toggle = button(label, part.excluded ? "Restore this component to the plan." :
      "Skip this component. Other components may depend on it.",
      () => answer(label.toLowerCase() + " " + part.id));
    toggle.setAttribute("aria-label", label + " " + part.id);
    line.append(info, up, down, toggle);
    list.append(line);
  });
  content.append(list);
  for (const note of migration.recommendations) content.append(element("p", "Proposed decision · " + note));
  for (const gap of migration.gaps) {
    if (!errors.includes(gap)) content.append(element("p", gap, "error"));
  }
  // Test selection and revision requests temporarily replace the plan controls. Back
  // rebuilds the same question without sending an answer.
  const back = () => {
    content.replaceChildren();
    plan(migration, item, answer, draft);
    heading.focus();
  };
  const cancel = button("Back to plan", "Return without changing the plan.", back);
  const changeTests = button("Change tests", "Choose which tests to include and regenerate the plan.", () => {
    content.replaceChildren();
    options("Which tests should the plan include?", tests, value => answer("tests " + value));
    row(cancel);
    heading.focus();
  });
  const revise = button("Request changes", "Describe how the model should revise the plan.", () => {
    content.replaceChildren();
    textAnswer("What should change?", "Describe the changes to the plan…", "Revise plan",
      value => answer("revise " + value), draft).append(cancel);
    content.querySelector("textarea").focus();
  });
  const accept = dryRun
    ? button("Finish planning", "Keep the plan and return without running it.", () => answer("save"), "primary")
    : button("Approve plan", "Accept this plan and choose how to run it. No files are written yet.",
      () => answer("approve"), "primary");
  if (errors.length) {
    const reason = element("p", "Approval blocked. " + errors.join(" "), "error");
    reason.id = "planErrors";
    reason.setAttribute("role", "alert");
    content.append(reason);
    accept.disabled = true;
    accept.setAttribute("aria-describedby", reason.id);
  }
  row(changeTests, revise, accept);
}

const decisions = {
  correction: ["Apply a correction?", "Attempt a fix for the review findings under the current write policy.", "Try correction", "Leave unresolved"],
  failures: ["Baseline checks failed", "Inspect the failures below before deciding whether to continue.", "Continue anyway", "Pause here"],
  destination: ["Allow directory writes?", "", "Allow writes for this migration", "Decline"],
  command: ["Allow this configured command?", "", "Approve for this migration", "Decline"],
  recover: ["Inspect an interrupted save", "", "Accept inspected file", "Pause here"],
  reconcile: ["Verify an interrupted command", "", "Verified safe to continue", "Pause here"]
};

// Build controls from the prompt kind supplied by migrations.py. Later polls can repeat the
// question, so keep the existing controls and any partially typed answer until its ID
// changes.
export function ask(item, migration, submit) {
  if (current?.id === item?.id) return;
  current = item;
  box.hidden = !item;
  content.replaceChildren();
  if (!item) return;
  const draft = {name: migration.name, key: questionKey(migration, item)};
  // All choices return a text answer for one specific prompt. Check that it is still active
  // before passing it to the common request code in app.js.
  function answer(value) {
    if (current?.id === item.id && !box.disabled) {
      const saved = drafts.get(draft.name);
      submit("reply", {turn: item.turn, id: item.id, answer: value}, () => {
        if (saved?.key === draft.key && drafts.get(draft.name) === saved) drafts.delete(draft.name);
      });
    }
  }
  switch (item.kind) {
    case "tests": options("Which tests should the plan include?", tests, answer); break;
    case "mode": options("How should the migration run?", modes, answer); break;
    case "writes": options("How should file changes be approved?", writes, answer); break;
    case "plan":
    case "dryRun": plan(migration, item, answer, draft); break;
    case "goal":
      textAnswer("What would you like to migrate?", "Describe the source, destination and intended behavior…", "Choose test strategy", answer, draft);
      break;
    case "continue": {
      heading.textContent = "Component reviewed";
      const label = "Continue to " + (item.next || "final review");
      row(button("Pause here", "Save this checkpoint.", () => answer("no")),
        button(label, label, () => answer("yes"), "primary"));
      break;
    }
    case "retry":
      textAnswer("How should this component be retried?", "Give the model additional instructions…", "Retry", answer, draft)
        .append(button("Defer component", "Mark it as blocked and continue with other work.", () => answer("defer")));
      break;
    case "reopen": {
      heading.textContent = "Which components should be reopened?";
      content.append(element("p", "Unselected components will stay closed."));
      // The workflow determines which components can reopen. Create a checkbox only for
      // those IDs and send the checked values together.
      for (const id of item.eligible) {
        const label = element("label");
        const check = element("input");
        check.type = "checkbox";
        check.value = id;
        label.append(check, id);
        content.append(label);
      }
      row(button("Confirm selection", "Reopen only the checked components.",
        () => answer([...content.querySelectorAll(":checked")].map(el => el.value).join(" ")), "primary"));
      break;
    }
    default: {
      const decision = decisions[item.kind];
      if (!decision) {
        textAnswer(item.prompt, "Your answer…", "Send answer", answer, draft);
        break;
      }
      const [title, help, yes, no] = decision;
      heading.textContent = title;
      const message = item.kind === "reconcile" ? item.prompt + " Confirm it is safe to continue without replaying the command." :
        help || item.prompt;
      content.append(element("p", message));
      row(button(no, no, () => answer("no")), button(yes, message, () => answer("yes"), "primary"));
    }
  }
  document.querySelector("#port .desk").scrollTop = 0;
  heading.focus({preventScroll: true});
}
