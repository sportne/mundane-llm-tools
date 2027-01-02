import { element } from "./format.js";

// The only input is the server's unified patch. Keep the original hunk order,
// including no-newline markers and lines whose content looks like a header.
export function parsePatch(text, continuation) {
  const rows = [];
  // A Review page can start inside a hunk. Resume both counters until the next @@.
  let old = continuation?.base, next = continuation?.head, previous;
  for (const line of text.split("\n")) {
    // A line beginning with @@ starts a block of changes. Read its old and new starting
    // line numbers. Deletions advance only the old number, additions only the new one and
    // unchanged lines both.
    const hunk = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
    if (hunk) {
      old = Number(hunk[1]);
      next = Number(hunk[2]);
    } else if (previous && line.startsWith("\\")) {
      previous.note = line;
      continue;
    } else if (old !== undefined && /^[ +\-]/.test(line)) {
      previous = {sign: line[0], text: line.slice(1),
        left: line[0] === "+" ? "" : old++, right: line[0] === "-" ? "" : next++};
      rows.push(previous);
      continue;
    }
    previous = null;
    rows.push({text: line});
  }
  return rows;
}

function line(row, side) {
  if (!row) return element("div", undefined, "blank");
  const node = element("div", undefined, "line" + (row.sign === "+" ? " plus" : row.sign === "-" ? " minus" : ""));
  // dataset stores a value on the element as an HTML attribute. review.js can find a cited
  // line by data-base or data-head even after switching views.
  if (side !== "right" && row.left) node.dataset.base = row.left;
  if (side !== "left" && row.right) node.dataset.head = row.right;
  if (side !== "right") node.append(element("span", row.left));
  if (side !== "left") node.append(element("span", row.right));
  const code = element("code", row.text);
  if (row.note) code.append(element("em", row.note, "endnote"));
  node.append(element("b", row.sign), code);
  return node;
}

function pair(left, right) {
  const node = element("div", undefined, "diffPair");
  node.append(line(left, "left"), line(right, "right"));
  return node;
}

export function renderPatch(view, text, labels, afterDraw, continuation) {
  const panel = view.parentElement;
  const controls = panel.querySelector(".diffModes");
  // For very large patches, let the browser display one block of plain text to avoid
  // creating thousands of rows and line number elements.
  const large = text.length > 750000 || text.split("\n", 10001).length > 10000;
  controls.replaceChildren();
  controls.hidden = !text || large;
  panel.classList.remove("split");
  view.replaceChildren();
  if (controls.hidden) {
    if (large) view.append(element("p", "Large patch shown in unified view."), element("pre", text));
    else view.append(element("p", panel.id === "approval" ? "Create an empty file." : "No patch available."));
    return;
  }
  const rows = parsePatch(text, continuation);
  function draw(split) {
    panel.classList.toggle("split", split);
    for (const button of controls.children) {
      button.setAttribute("aria-pressed", String(split === (button === controls.lastChild)));
    }
    // A fragment is a temporary container. Assemble the rows off the page, then replace the
    // displayed patch in one operation.
    const fragment = document.createDocumentFragment();
    if (split) {
      const titles = element("div", undefined, "diffPair diffTitles");
      for (const label of labels) titles.append(element("strong", label));
      fragment.append(titles);
    }
    let i = 0;
    while (i < rows.length) {
      const row = rows[i++];
      if (!row.sign) fragment.append(element("div", row.text, "hunk"));
      else if (!split) fragment.append(line(row));
      else if (row.sign === " ") fragment.append(pair(row, row));
      else {
        // In split view, pair consecutive deletions with the additions that follow. Pass
        // null for any missing partner to keep the next unchanged line aligned.
        let from = i - 1, middle = from;
        while (rows[middle]?.sign === "-") middle++;
        i = middle;
        while (rows[i]?.sign === "+") i++;
        for (let j = 0; j < Math.max(middle - from, i - middle); j++) {
          fragment.append(pair(from + j < middle ? rows[from + j] : null, middle + j < i ? rows[middle + j] : null));
        }
      }
    }
    view.replaceChildren(fragment);
    // If the caller supplied a function, let it attach comments to the newly created rows.
    // Approval previews need no extra step.
    afterDraw?.();
  }
  for (const label of ["Unified", "Side by side"]) {
    const button = element("button", label);
    button.onclick = () => {
      sessionStorage.setItem("diffMode", label);
      draw(label === "Side by side");
    };
    controls.append(button);
  }
  draw(sessionStorage.getItem("diffMode") === "Side by side");
}
