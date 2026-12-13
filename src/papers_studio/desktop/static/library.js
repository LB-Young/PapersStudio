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

function renderLibraryBranch(path) {
  const list = document.createElement("ul");
  for (const entry of libraryBranches.get(path) || []) {
    const item = document.createElement("li");
    const button = document.createElement("button");
    const folder = entry.kind === "folder";
    button.type = "button";
    button.className = "library-item";
    button.dataset.entry = entry.path;
    button.title = entry.path;
    if (folder) button.setAttribute("aria-expanded", String(openedLibraryFolders.has(entry.path)));
    const arrow = document.createElement("span");
    arrow.className = "library-arrow";
    arrow.setAttribute("aria-hidden", "true");
    arrow.textContent = folder ? (openedLibraryFolders.has(entry.path) ? "▾" : "▸") : "";
    const icon = document.createElement("span");
    icon.className = folder ? "library-icon folder" : "library-icon";
    icon.setAttribute("aria-hidden", "true");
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
    await libraryRequest("", change);
    updatePreviewAfterChange(change);
    if (change.destination) openedLibraryFolders.add(change.destination);
    libraryDialog.close();
    await refreshLibrary();
  } catch (error) {
    libraryDialogStatus.textContent = error.message;
  } finally {
    libraryConfirm.disabled = false;
  }
});

const workspace = document.querySelector(".workspace");
const libraryPane = document.getElementById("libraryPane");
const libraryDivider = document.getElementById("libraryDivider");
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
const libraryCollapse = document.getElementById("libraryCollapse");
const narrowLibrary = matchMedia("(max-width: 740px)");
const libraryCollapseKey = "papersstudio.library-collapsed";

function setLibraryCollapsed(collapsed, persist = false) {
  workspace.classList.toggle("library-collapsed", collapsed);
  const expanded = narrowLibrary.matches ? workspace.classList.contains("library-open") : !collapsed;
  libraryToggle.setAttribute("aria-expanded", String(expanded));
  libraryCollapse.setAttribute("aria-expanded", String(expanded));
  if (persist) {
    try { localStorage.setItem(libraryCollapseKey, String(collapsed)); } catch { /* Storage is optional. */ }
  }
}

try {
  setLibraryCollapsed(localStorage.getItem(libraryCollapseKey) === "true");
} catch { setLibraryCollapsed(false); }

narrowLibrary.addEventListener("change", () => {
  workspace.classList.remove("library-open");
  setLibraryCollapsed(workspace.classList.contains("library-collapsed"));
});

libraryCollapse.addEventListener("click", () => {
  setLibraryCollapsed(true, true);
  libraryToggle.focus();
});
libraryToggle.addEventListener("click", () => {
  if (!narrowLibrary.matches) {
    setLibraryCollapsed(false, true);
    libraryCollapse.focus();
    return;
  }
  workspace.classList.add("library-open");
  libraryToggle.setAttribute("aria-expanded", "true");
  document.getElementById("libraryBack").focus();
});
document.getElementById("libraryBack").addEventListener("click", () => {
  workspace.classList.remove("library-open");
  libraryToggle.setAttribute("aria-expanded", "false");
  libraryToggle.focus();
});

selectLibraryItem(librarySelected);
refreshLibrary();
