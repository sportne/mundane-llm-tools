// Render untrusted model text with DOM nodes. No HTML or automatic media loads.
export function element(tag, text, className) {
  // Create a page element in memory. textContent treats even a string like "<button>" as
  // visible text. The caller decides where to insert the element with append().
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

// Each start screen draws without replacement from its own local SVGs. Remember
// the last choice across reloads so the next cycle never starts with a repeat.
export function sceneRotation(art) {
  let remaining = [];
  return () => {
    if (!remaining.length) remaining = art.dataset.scenes.split(" ");
    const last = sessionStorage.getItem(art.id);
    const choices = remaining.filter(scene => scene !== last);
    const next = choices[Math.floor(Math.random() * choices.length)] || remaining[0];
    remaining = remaining.filter(scene => scene !== next);
    sessionStorage.setItem(art.id, next);
    art.src = next;
  };
}

// Use the time Python published the event, even after polling or reloading.
export function activityItem(text, at, className) {
  const item = element("li", text, className);
  const date = new Date(at);
  if (Number.isSafeInteger(at) && !Number.isNaN(date.valueOf())) {
    const clock = element("time", date.toTimeString().slice(0, 8));
    clock.dateTime = date.toISOString();
    clock.title = date.toLocaleString();
    item.prepend(clock, " ");
  }
  return item;
}

// A Blob holds the file contents in browser memory. Give it a temporary address, activate a
// download link and release the address once the browser has had time to start saving.
export function downloadText(text, filename, type) {
  const link = element("a");
  link.href = URL.createObjectURL(new Blob([text], {type: type + ";charset=utf-8"}));
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

export function copyButton(label, text, delay, className) {
  const button = element("button", label, className);
  let resetTimer, latest = 0;
  button.onclick = async () => {
    const request = ++latest;
    let status;
    try {
      await navigator.clipboard.writeText(text);
      status = "Copied";
    } catch {
      status = "Copy unavailable";
    }
    if (request !== latest) return;
    button.textContent = status;
    clearTimeout(resetTimer);
    resetTimer = setTimeout(() => { button.textContent = label; }, delay);
  };
  return button;
}

export function reportActions(parent, text, filename) {
  const row = element("div", undefined, "row");
  const download = element("button", "Download .md");
  download.onclick = () => downloadText(text, filename, "text/markdown");
  row.append(copyButton("Copy report", text, 1800), download);
  parent.append(row);
}

// Only turn ordinary web addresses without embedded credentials into clickable links.
// Opening a link in a new tab keeps the conversation here. Other input stays readable as
// text.
function link(label, href, raw) {
  try {
    const url = new URL(href);
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) return raw;
    const a = element("a", label);
    a.href = url.href;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    a.title = url.href;
    return a;
  } catch {
    return raw;
  }
}

// Read one paragraph or heading at a time. The pattern finds escapes, code, links and
// emphasis markers. Append the plain text between matches as we go.
function inline(node, text) {
  const tokens = /\\([\\*_~|!\[\]\x60])|\x60([^\x60\n]+)\x60|(!?)\[([^\[\]\n]+)\]\(([^\s()]+)\)|<(https?:\/\/[^\s<>]+)>|\*\*|__|~~|\*|_/g;
  // For nested emphasis, remember each opening marker and its parent element. A matching
  // closing marker finishes the inner element first.
  const stack = [];
  let parent = node, start = 0;
  for (const match of text.matchAll(tokens)) {
    const [token, escaped, code, image, label, href, address] = match;
    if (start < match.index) parent.append(text.slice(start, match.index));
    start = match.index + token.length;
    if (escaped) parent.append(escaped);
    else if (code) parent.append(element("code", code));
    else if (href) parent.append(image ? token : link(label, href, token));
    else if (address) parent.append(link(address, address, token));
    else {
      const before = text[match.index - 1] || "", after = text[start] || "";
      if (token.startsWith("_") && /\w/.test(before) && /\w/.test(after)) {
        parent.append(token);
      } else if (stack.at(-1)?.token === token && /\S/.test(before)) {
        const frame = stack.pop();
        frame.parent.append(parent);
        parent = frame.parent;
      } else if (/\S/.test(after) && stack.length < 8) {
        stack.push({token, parent});
        parent = element(token === "~~" ? "del" : token.length === 2 ? "strong" : "em");
      } else parent.append(token);
    }
  }
  if (start < text.length) parent.append(text.slice(start));
  // An opening marker without a partner belongs in the text. Unwrap the unfinished element
  // and put its marker back.
  while (stack.length) {
    const frame = stack.pop();
    frame.parent.append(frame.token);
    while (parent.firstChild) frame.parent.append(parent.firstChild);
    parent = frame.parent;
  }
  return node;
}

// Split table rows at vertical bars, keeping escaped bars and bars inside inline code in
// their original cell.
function cells(line) {
  const values = [""];
  for (const [part] of line.trim().matchAll(/\\.|[\x60][^\x60]*[\x60]|\||[^\\\x60|]+|./g)) {
    if (part === "|") values.push("");
    else values[values.length - 1] += part;
  }
  if (!values[0]) values.shift();
  if (!values.at(-1)) values.pop();
  return values.map(value => value.trim());
}

function table(node, lines, index) {
  const dividers = cells(lines[index + 1]);
  const headers = cells(lines[index]);
  if (!headers.length || headers.length !== dividers.length || !dividers.every(v => /^:?-+:?$/.test(v))) return 0;
  const align = dividers.map(v => v.endsWith(":") ? v.startsWith(":") ? "alignCenter" : "alignRight" : "alignLeft");
  const wrap = element("div", undefined, "table");
  const grid = element("table");
  function row(values, tag) {
    const tr = element("tr");
    values.forEach((value, n) => tr.append(inline(element(tag, undefined, align[n]), value)));
    grid.append(tr);
  }
  row(headers, "th");
  index += 2;
  while (lines[index]?.includes("|")) row(cells(lines[index++]), "td");
  wrap.append(grid);
  node.append(wrap);
  return index;
}

// Lines are already split on LF. Keep Unicode separators inside the line.
const listItem = /^(\s*)([-+*]|\d{1,9}[.)])\s+(.+)/s;
const fence = /^ {0,3}(\x60{3,}|~{3,})(.*)$/s;
const rule = /^ {0,3}(?:-{3,}|\*{3,}|_{3,})\s*$/;

function list(node, lines, index, depth) {
  const [, indent, marker] = lines[index].match(listItem);
  const ordered = /^\d/.test(marker);
  const root = element(ordered ? "ol" : "ul");
  if (ordered) root.start = parseInt(marker, 10);
  while (index < lines.length) {
    const match = lines[index].match(listItem);
    if (!match || indent !== match[1] || ordered !== /^\d/.test(match[2]) || rule.test(lines[index])) break;
    const item = element("li");
    const task = match[3].match(/^\[([ xX])\]\s+/);
    if (task) {
      item.className = "task";
      const check = element("input");
      check.type = "checkbox";
      check.checked = task[1] !== " ";
      check.disabled = true;
      item.append(check);
    }
    inline(item, match[3].slice(task?.[0].length || 0));
    const nested = [];
    index++;
    while (index < lines.length) {
      const line = lines[index];
      const first = line.search(/\S/);
      if (first >= 0 && first <= indent.length) break;
      nested.push(first < 0 ? "" : line.slice(Math.min(first, indent.length + 2)));
      index++;
    }
    if (nested.length) blocks(item, nested, depth + 1);
    root.append(item);
  }
  node.append(root);
  return index;
}

// Read whole lines to identify blocks such as lists, quotations and fenced code. Lists and
// quotations can contain other blocks, so limit how deeply we call this function.
function blocks(node, lines, depth) {
  if (depth > 10) {
    node.append(element("pre", lines.join("\n")));
    return;
  }
  let paragraph = [];
  // Collect ordinary lines until a blank line or a new block ends the paragraph. Then apply
  // inline formatting to the collected text.
  function flush() {
    if (paragraph.length) node.append(inline(element("p"), paragraph.join("\n")));
    paragraph = [];
  }
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const opening = line.match(fence);
    const heading = line.match(/^ {0,3}(#{1,6})\s+(.+)/s);
    if (opening) {
      flush();
      const code = [];
      const label = opening[2].trim().split(/\s+/, 1)[0];
      if (/^[\w+.#-]{1,32}$/.test(label)) node.append(element("div", label, "language"));
      i++;
      while (i < lines.length) {
        const closing = lines[i].trim();
        if (closing.startsWith(opening[1]) && [...closing].every(c => c === opening[1][0])) break;
        code.push(lines[i++]);
      }
      const pre = element("pre");
      pre.append(element("code", code.join("\n")));
      node.append(pre);
    } else if (!line.trim()) flush();
    else if (rule.test(line)) {
      flush();
      node.append(element("hr"));
    } else if (heading) {
      flush();
      node.append(inline(element("h" + Math.min(6, 2 + heading[1].length)), heading[2]));
    } else if (/^ {0,3}>/.test(line)) {
      flush();
      const quote = element("blockquote"), body = [];
      while (i < lines.length && /^ {0,3}>/.test(lines[i])) body.push(lines[i++].replace(/^ {0,3}> ?/, ""));
      blocks(quote, body, depth + 1);
      node.append(quote);
      continue;
    } else if (listItem.test(line)) {
      flush();
      i = list(node, lines, i, depth);
      continue;
    } else if (line.includes("|") && lines[i + 1]?.includes("|") && /^[\s|:-]+$/.test(lines[i + 1])) {
      flush();
      const next = table(node, lines, i);
      if (next) {
        i = next;
        continue;
      }
      paragraph.push(line);
    } else paragraph.push(line);
    i++;
  }
  flush();
}

// Start here for a model answer. For unusually long or markup-heavy answers, preserve the
// text and line breaks in one preformatted element to bound the work of drawing it.
export function format(node, text) {
  if (text.length > 500000 || text.split("\n", 10001).length > 10000 ||
      (text.match(/[*_\x60~|]/g)?.length || 0) > 30000) {
    node.append(element("pre", text));
    return;
  }
  blocks(node, text.replaceAll("\r\n", "\n").split("\n"), 0);
}
