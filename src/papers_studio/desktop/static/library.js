const libraryRootButton = document.getElementById("libraryRoot");
const libraryTree = document.getElementById("libraryTree");
const libraryStatus = document.getElementById("libraryStatus");
const libraryButtons = [...document.querySelectorAll("[data-library-action]")];
const libraryDialog = document.getElementById("libraryDialog");
const libraryName = document.getElementById("libraryName");
const libraryDestination = document.getElementById("libraryDestination");
const libraryDialogStatus = document.getElementById("libraryDialogStatus");
const libraryConfirm = document.getElementById("libraryConfirm");
const openedLibraryFolders = new Set();
const libraryBranches = new Map();
let libraryRoot = "";
let librarySelected = { path: "", kind: "folder" };
let libraryAction;
let libraryRequestVersion = 0;

async function libraryRequest(query = "", change) {
  const options = change ? {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Papers-Studio": "library" },
    body: JSON.stringify(change),
  } : undefined;
  const response = await fetch(`/api/v1/library${query}`, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || "无法访问论文库。");
  return data;
}

function libraryParent(path) {
  return path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "";
}

function selectLibraryItem(entry) {
  librarySelected = entry;
  libraryRootButton.setAttribute("aria-pressed", String(!entry.path));
  for (const button of libraryTree.querySelectorAll("[data-entry]")) {
    button.setAttribute("aria-pressed", String(button.dataset.entry === entry.path));
  }
  for (const button of libraryButtons) {
    const needsEntry = ["move", "trash"].includes(button.dataset.libraryAction);
    button.disabled = !libraryRoot || (needsEntry && (!entry.path || entry.kind === "link"));
  }
}

function libraryIcon(entry) {
  const icon = document.createElement("span");
  icon.className = "library-icon";
  icon.setAttribute("aria-hidden", "true");
  if (entry.kind === "folder") {
    icon.classList.add("folder");
    return icon;
  }
  const type = entry.kind === "link" ? "link"
    : /\.pdf$/i.test(entry.name) ? "pdf"
    : /\.(md|markdown)$/i.test(entry.name) ? "markdown"
    : /\.(png|jpe?g|gif|webp|svg|heic)$/i.test(entry.name) ? "image" : "file";
  icon.classList.add(type);
  const marks = {
    pdf: '<path fill="currentColor" stroke="none" d="M2 2h9l5 5v11H2z"/><path stroke="white" d="M11 3v4h4M4 14v-4h2v2H4m4 2v-4h1l1 1v2l-1 1H8m4 0v-4h2m-2 2h1.5"/>',
    markdown: '<path stroke-width="2" d="M1 15V5l4 6 4-6v10m5-10v10m-3-3 3 3 3-3"/>',
    image: '<rect x="1" y="3" width="16" height="14" rx="3"/><circle cx="6" cy="8" r="1.5"/><path d="m2 15 4-4 2 2 4-5 5 6"/>',
    link: '<path d="m6 8-3 3a4 4 0 0 0 6 6l3-3M6 6l3-3a4 4 0 0 1 6 6l-3 3M6 13l6-6"/>',
    file: '<path d="M3 2h8l5 5v11H3zM11 2v5h5M6 11h7m-7 3h5"/>',
  };
  icon.innerHTML = `<svg viewBox="0 0 18 20" width="16" height="18" fill="none" stroke="currentColor"
    stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round">${marks[type]}</svg>`;
  return icon;
}

function renderLibraryBranch(path) {
  const list = document.createElement("ul");
  for (const entry of libraryBranches.get(path) || []) {
    const item = document.createElement("li");
    const button = document.createElement("button");
    const folder = entry.kind === "folder";
    button.type = "button";
    button.className = "library-item";
    button.dataset.entry = entry.path;
    button.libraryEntry = entry;
    button.draggable = entry.kind === "file" || folder;
    button.title = entry.path;
    if (folder) button.setAttribute("aria-expanded", String(openedLibraryFolders.has(entry.path)));
    const arrow = document.createElement("span");
    arrow.className = "library-arrow";
    arrow.setAttribute("aria-hidden", "true");
    arrow.textContent = folder ? (openedLibraryFolders.has(entry.path) ? "▾" : "▸") : "";
    const icon = libraryIcon(entry);
    const label = document.createElement("span");
    label.textContent = entry.name;
    button.append(arrow, icon, label);
    item.append(button);
    if (folder && openedLibraryFolders.has(entry.path)) item.append(renderLibraryBranch(entry.path));
    button.addEventListener("click", async () => {
      selectLibraryItem(entry);
      if (!folder) {
        if (entry.kind === "file" && /\.(pdf|md|markdown)$/i.test(entry.name)) openLibraryDocument(entry);
        return;
      }
      if (openedLibraryFolders.has(entry.path)) {
        openedLibraryFolders.delete(entry.path);
        item.querySelector("ul")?.remove();
        button.setAttribute("aria-expanded", "false");
        arrow.textContent = "▸";
      } else {
        try {
          const data = await libraryRequest(`?path=${encodeURIComponent(entry.path)}`);
          if (!item.isConnected) return;
          libraryBranches.set(entry.path, data.entries);
          if (!openedLibraryFolders.has(entry.path)) item.append(renderLibraryBranch(entry.path));
          openedLibraryFolders.add(entry.path);
          button.setAttribute("aria-expanded", "true");
          arrow.textContent = "▾";
        } catch (error) {
          libraryStatus.textContent = error.message;
        }
      }
    });
    list.append(item);
  }
  return list;
}

async function refreshLibrary() {
  const generation = ++libraryRequestVersion;
  try {
    const data = await libraryRequest();
    if (generation !== libraryRequestVersion) return;
    if (libraryRoot !== data.root) {
      openedLibraryFolders.clear();
      librarySelected = { path: "", kind: "folder" };
    }
    libraryRoot = data.root;
    libraryRootButton.textContent = libraryRoot ? libraryRoot.split("/").filter(Boolean).pop() : "请在设置中配置论文库";
    libraryRootButton.title = libraryRoot;
    const branches = await Promise.allSettled([...openedLibraryFolders].map(async (path) => {
      const branch = await libraryRequest(`?path=${encodeURIComponent(path)}`);
      return [path, branch.entries];
    }));
    if (generation !== libraryRequestVersion) return;
    libraryBranches.clear();
    libraryBranches.set("", data.entries);
    for (const branch of branches) {
      if (branch.status === "fulfilled") libraryBranches.set(...branch.value);
    }
    for (const path of openedLibraryFolders) {
      if (!libraryBranches.has(path)) openedLibraryFolders.delete(path);
    }
    libraryTree.replaceChildren(renderLibraryBranch(""));
    if (!data.entries.length && libraryRoot) libraryStatus.textContent = "论文库为空。";
    else libraryStatus.textContent = "";
    const entry = [...libraryBranches.values()].flat().find((item) => item.path === librarySelected.path);
    selectLibraryItem(entry || { path: "", kind: "folder" });
  } catch (error) {
    if (generation === libraryRequestVersion) libraryStatus.textContent = error.message;
  }
}

libraryRootButton.addEventListener("click", () => selectLibraryItem({ path: "", kind: "folder" }));
document.getElementById("libraryRefresh").addEventListener("click", refreshLibrary);

for (const button of libraryButtons) {
  button.addEventListener("click", async () => {
    closeLibraryMenu();
    const action = button.dataset.libraryAction;
    const entry = librarySelected;
    const creating = action === "file" || action === "folder";
    libraryAction = { action, entry };
    document.getElementById("libraryDialogTitle").textContent = button.textContent;
    document.getElementById("libraryDialogDescription").textContent = action === "trash"
      ? `将「${entry.path}」移到系统废纸篓？`
      : creating ? "" : entry.path;
    document.getElementById("libraryNameField").hidden = !creating;
    document.getElementById("libraryDestinationField").hidden = action !== "move";
    libraryName.required = creating;
    libraryName.value = "";
    libraryDialogStatus.textContent = "";
    libraryConfirm.textContent = action === "trash" ? "移到废纸篓" : "确认";
    if (action === "move") {
      try {
        const data = await libraryRequest("?folders=true");
        const folders = data.folders.filter((folder) => entry.kind !== "folder" ||
          (folder !== entry.path && !folder.startsWith(`${entry.path}/`)));
        libraryDestination.replaceChildren(new Option("论文库根目录", ""),
          ...folders.map((folder) => new Option(folder, folder)));
        libraryDestination.value = libraryParent(entry.path);
      } catch (error) {
        libraryStatus.textContent = error.message;
        return;
      }
    }
    if (!libraryDialog.open) libraryDialog.showModal();
    if (creating) libraryName.focus();
  });
}

document.getElementById("libraryDialogClose").addEventListener("click", () => libraryDialog.close());
document.getElementById("libraryForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const { action, entry } = libraryAction;
  const change = { action, path: entry.path };
  if (action === "move") change.destination = libraryDestination.value;
  if (action === "file" || action === "folder") {
    const name = libraryName.value.trim();
    if (!name || name === "." || name === ".." || /[/\\]/.test(name)) {
      libraryDialogStatus.textContent = "请输入单个文件或文件夹名称。";
      return;
    }
    const parent = entry.kind === "folder" ? entry.path : libraryParent(entry.path);
    change.path = parent ? `${parent}/${name}` : name;
    if (parent) openedLibraryFolders.add(parent);
  }
  if (action === "trash" && !preparePreviewTrash(entry.path)) return;
  libraryConfirm.disabled = true;
  try {
    await applyLibraryChange(change);
    libraryDialog.close();
  } catch (error) {
    libraryDialogStatus.textContent = error.message;
  } finally {
    libraryConfirm.disabled = false;
  }
});

const workspace = document.querySelector(".workspace");
const libraryPane = document.getElementById("libraryPane");
const libraryDivider = document.getElementById("libraryDivider");
const libraryMenu = document.getElementById("libraryMenu");
let menuAnchor;
function closeLibraryMenu() {
  libraryMenu.hidden = true;
}

function showLibraryMenu(event, keyboard = false) {
  if (!libraryRoot || !event.target.closest("#libraryTree, #libraryRoot")) return;
  event.preventDefault();
  menuAnchor = event.target.closest("[data-entry]") || libraryRootButton;
  selectLibraryItem(menuAnchor.libraryEntry || { path: "", kind: "folder" });
  const rect = menuAnchor.getBoundingClientRect();
  libraryMenu.hidden = false;
  const x = keyboard ? rect.left + 12 : event.clientX;
  const y = keyboard ? rect.bottom : event.clientY;
  libraryMenu.style.left = Math.max(4, Math.min(x, innerWidth - libraryMenu.offsetWidth - 4)) + "px";
  libraryMenu.style.top = Math.max(4, Math.min(y, innerHeight - libraryMenu.offsetHeight - 4)) + "px";
  libraryButtons[0].focus({ preventScroll: true });
}

libraryPane.addEventListener("contextmenu", event => showLibraryMenu(event));
libraryPane.addEventListener("keydown", event => {
  if (event.key === "ContextMenu" || (event.shiftKey && event.key === "F10")) showLibraryMenu(event, true);
});
libraryMenu.addEventListener("keydown", event => {
  if (event.key === "Escape") {
    closeLibraryMenu();
    menuAnchor.focus();
  } else if (["ArrowUp", "ArrowDown"].includes(event.key)) {
    event.preventDefault();
    const items = libraryButtons.filter(button => !button.disabled);
    const step = event.key === "ArrowUp" ? -1 : 1;
    items[(items.indexOf(document.activeElement) + step + items.length) % items.length].focus();
  }
});
document.addEventListener("pointerdown", event => {
  if (!libraryMenu.contains(event.target)) closeLibraryMenu();
});
// Safari can blur the focused item before dispatching a mouse click.
libraryMenu.addEventListener("mousedown", event => event.preventDefault());
libraryMenu.addEventListener("focusout", event => {
  if (!libraryMenu.contains(event.relatedTarget)) closeLibraryMenu();
});
libraryTree.addEventListener("scroll", closeLibraryMenu);
window.addEventListener("resize", closeLibraryMenu);
window.addEventListener("blur", closeLibraryMenu);

let draggedEntry;
let dropHighlight;
function highlightDrop(target) {
  if (dropHighlight === target) return;
  dropHighlight?.classList.remove("library-drop");
  dropHighlight = target;
  target?.classList.add("library-drop");
}
function endLibraryDrag() {
  draggedEntry = null;
  highlightDrop(null);
}
libraryTree.addEventListener("dragstart", event => {
  const row = event.target.closest("[data-entry]");
  if (!row?.draggable || libraryConfirm.disabled) return event.preventDefault();
  draggedEntry = row.libraryEntry;
  selectLibraryItem(draggedEntry);
  event.dataTransfer.effectAllowed = "move";
  event.dataTransfer.setData("application/x-papers-studio-entry", draggedEntry.path);
});
libraryPane.addEventListener("dragover", event => {
  if (!draggedEntry) return;
  const target = event.target.closest("[data-entry], #libraryRoot");
  const destination = target?.dataset.entry || "";
  if (!target || (destination && target.libraryEntry.kind !== "folder") ||
      destination === libraryParent(draggedEntry.path) || destination === draggedEntry.path ||
      destination.startsWith(draggedEntry.path + "/")) {
    highlightDrop(null);
    return;
  }
  event.preventDefault();
  event.dataTransfer.dropEffect = "move";
  highlightDrop(target);
});
libraryPane.addEventListener("dragleave", event => {
  if (!libraryPane.contains(event.relatedTarget)) highlightDrop(null);
});
document.addEventListener("dragend", endLibraryDrag);
libraryPane.addEventListener("drop", async event => {
  if (!draggedEntry) return;
  event.preventDefault();
  const entry = draggedEntry;
  const target = dropHighlight;
  endLibraryDrag();
  if (!target?.contains(event.target)) return;
  libraryConfirm.disabled = true;
  try {
    await applyLibraryChange({ action: "move", path: entry.path, destination: target.dataset.entry || "" });
  } catch (error) {
    libraryStatus.textContent = error.message;
  } finally {
    libraryConfirm.disabled = false;
  }
});

async function applyLibraryChange(change) {
  await libraryRequest("", change);
  updatePreviewAfterChange(change);
  if (change.action === "move") {
    const { path, destination } = change;
    const next = (destination ? destination + "/" : "") + path.split("/").pop();
    for (const folder of [...openedLibraryFolders]) {
      if (folder === path || folder.startsWith(path + "/")) {
        openedLibraryFolders.delete(folder);
        openedLibraryFolders.add(next + folder.slice(path.length));
      }
    }
    if (destination) openedLibraryFolders.add(destination);
    librarySelected = { ...librarySelected, path: next };
  }
  await refreshLibrary();
}

function setupWorkspaceDivider({ divider, pane, property, storageKey, limits, direction }) {
  const setWidth = (width, persist = false) => {
    const { min, max } = limits();
    const constrained = Math.round(Math.min(max, Math.max(min, width)));
    workspace.style.setProperty(property, `${constrained}px`);
    if (persist) {
      try { localStorage.setItem(storageKey, String(constrained)); } catch { /* Storage is optional. */ }
    }
  };
  try {
    const saved = Number(localStorage.getItem(storageKey));
    if (saved > 0) workspace.style.setProperty(property, `${Math.max(limits().min, saved)}px`);
  } catch { /* The default layout also works without storage. */ }

  const updateRange = () => {
    if (!pane.offsetWidth || !divider.offsetWidth) return;
    const { min, max } = limits();
    divider.setAttribute("aria-valuemin", min);
    divider.setAttribute("aria-valuemax", max);
    divider.setAttribute("aria-valuenow", pane.offsetWidth);
  };
  const observer = new ResizeObserver(updateRange);
  observer.observe(pane);
  observer.observe(workspace);
  updateRange();

  let drag;
  divider.addEventListener("pointerdown", (event) => {
    if (!event.isPrimary || event.button !== 0) return;
    event.preventDefault();
    divider.focus({ preventScroll: true });
    divider.setPointerCapture(event.pointerId);
    drag = { pointerId: event.pointerId, x: event.clientX, width: pane.offsetWidth };
    workspace.classList.add("library-resizing");
  });
  divider.addEventListener("pointermove", (event) => {
    if (drag?.pointerId === event.pointerId) setWidth(drag.width + direction * (event.clientX - drag.x));
  });
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
    divider.addEventListener(type, (event) => {
      if (drag?.pointerId !== event.pointerId) return;
      drag = undefined;
      workspace.classList.remove("library-resizing");
      setWidth(pane.offsetWidth, true);
    });
  }
  divider.addEventListener("keydown", (event) => {
    const { min, max } = limits();
    const step = (event.shiftKey ? 40 : 12) * direction;
    const widths = { ArrowLeft: pane.offsetWidth - step, ArrowRight: pane.offsetWidth + step, Home: min, End: max };
    if (!Object.hasOwn(widths, event.key)) return;
    event.preventDefault();
    setWidth(widths[event.key], true);
  });
}

setupWorkspaceDivider({
  divider: libraryDivider, pane: libraryPane, property: "--library-width",
  storageKey: "papersstudio.library-width", direction: 1,
  limits: () => {
    const width = workspace.clientWidth;
    const preview = workspace.classList.contains("preview-open") ? document.getElementById("previewPane").offsetWidth + 8 : 0;
    return { min: 180, max: Math.max(180, Math.floor(Math.min(width * 0.55, width - 348 - preview))) };
  },
});

const libraryToggle = document.getElementById("libraryToggle");
const narrowLibrary = matchMedia("(max-width: 740px)");
const libraryCollapseKey = "papersstudio.library-collapsed";

function updateLibraryToggle() {
  const expanded = narrowLibrary.matches
    ? workspace.classList.contains("library-open")
    : !workspace.classList.contains("library-collapsed");
  const label = expanded ? "收起论文库" : "展开论文库";
  libraryToggle.setAttribute("aria-expanded", String(expanded));
  libraryToggle.setAttribute("aria-label", label);
  libraryToggle.title = label;
}

try {
  workspace.classList.toggle("library-collapsed", localStorage.getItem(libraryCollapseKey) === "true");
} catch { /* Storage is optional. */ }
updateLibraryToggle();

narrowLibrary.addEventListener("change", () => {
  workspace.classList.remove("library-open");
  updateLibraryToggle();
});

libraryToggle.addEventListener("click", () => {
  if (narrowLibrary.matches) {
    workspace.classList.toggle("library-open");
  } else {
    const collapsed = workspace.classList.toggle("library-collapsed");
    try { localStorage.setItem(libraryCollapseKey, String(collapsed)); } catch { /* Storage is optional. */ }
  }
  updateLibraryToggle();
});

selectLibraryItem(librarySelected);
refreshLibrary();
