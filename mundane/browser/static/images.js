// Keep files in the composing tab. Only the Send action reads them as data URLs.
const $ = selector => document.querySelector(selector);
const picker = $("#imageFiles");
const previews = $("#thumbnails");
const attach = $("#attach");
const error = $("#imageError");
const formats = ["image/png", "image/jpeg", "image/webp"];
let files = [], changed, getState, pickedIn, recipient, visionAccepted = false;

export function destination(state) {
  return JSON.stringify([state.chatId, state.primaryRevision ?? state.model]);
}

export function imageRecipient() {
  return recipient;
}

function needsConfirmation() {
  if (!files.length) return false;
  const state = getState();
  return recipient !== destination(state) || (state.primaryVision === "No" && !visionAccepted);
}

export function images() {
  return files;
}

export function readyToSend() {
  return !needsConfirmation() && [...previews.querySelectorAll("img")].every(img => img.complete && img.naturalWidth);
}

function warn(message = "") {
  error.textContent = message;
  error.hidden = !message;
}

export function setImages(next, target) {
  warn();
  recipient = target;
  visionAccepted = false;
  for (const img of previews.querySelectorAll("img")) URL.revokeObjectURL(img.src);
  previews.replaceChildren();
  files = next;
  $("#attachments").hidden = !files.length;
  for (const [index, file] of files.entries()) {
    const tile = document.createElement("div");
    const img = document.createElement("img");
    img.alt = file.name;
    img.src = URL.createObjectURL(file);
    img.onload = () => { if (img.isConnected) changed(); };
    img.onerror = () => {
      if (img.isConnected) warn("Cannot preview " + file.name + ". Remove it and choose a valid image.");
    };
    const remove = document.createElement("button");
    remove.type = "button";
    remove.title = "Remove " + file.name;
    remove.setAttribute("aria-label", remove.title);
    remove.textContent = "×";
    remove.onclick = () => {
      setImages(files.filter((_, i) => i !== index), recipient);
      $("form textarea").focus();
    };
    tile.append(img, remove);
    previews.append(tile);
  }
  changed();
}

function add(selection) {
  if (!selection.length || attach.disabled) return;
  const next = [...files, ...selection];
  if (next.length > 4) return warn("Attach up to four images per message.");
  if (next.some(file => !file.size || !formats.includes(file.type))) return warn("Choose PNG, JPEG or WebP images.");
  if (next.reduce((sum, file) => sum + file.size, 0) > 6 * 1024 * 1024) return warn("Images must total 6 MiB or less.");
  setImages(next, files.length ? recipient : destination(getState()));
}

export function setupImages(state, onChange) {
  changed = onChange;
  getState = state;
  attach.onclick = () => {
    pickedIn = state();
    picker.click();
  };
  picker.onchange = () => {
    if (pickedIn?.conversation === state().conversation && destination(pickedIn) === destination(state())) add(picker.files);
    else warn("The chat or model changed. Choose the images again.");
    pickedIn = null;
    picker.value = "";
    $("form textarea").focus();
  };
  $("form textarea").addEventListener("paste", event => {
    const pasted = event.clipboardData?.files;
    // Spreadsheets may include both the selected text and a rendered picture.
    if (!pasted?.length || event.clipboardData.getData("text/plain")) return;
    event.preventDefault();
    add(pasted);
  });
}

export function imageControls(disabled) {
  attach.disabled = disabled;
  for (const button of previews.querySelectorAll("button")) button.disabled = disabled;
  const confirm = $("#allowImages");
  confirm.hidden = !needsConfirmation();
  confirm.disabled = disabled;
  if (files.length) {
    const state = getState();
    const target = destination(state);
    const warning = state.primaryVision === "No" ? "The catalog reports no vision support. " : "";
    const message = (target !== recipient ? "Model changed. " : "") + warning +
      files.length + (files.length === 1 ? " image" : " images") + " with metadata for " + state.model + ". " +
      (state.demo ? "The demo cannot analyze images." : "This turn only.");
    if ($("#imageHint").textContent !== message) $("#imageHint").textContent = message;
    confirm.onclick = () => {
      recipient = target;
      visionAccepted = state.primaryVision === "No";
      changed();
      $("form textarea").focus();
    };
  }
}

export function encodeImages(selection) {
  return Promise.all(selection.map(file => new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = reader.onabort = () => reject(new Error("Image unavailable"));
    reader.readAsDataURL(file);
  })));
}
