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
      if (!folder) return;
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
  libraryConfirm.disabled = true;
  try {
    await libraryRequest("", change);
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
const libraryWidthKey = "papersstudio.library-width";

function libraryWidthLimits() {
  const width = workspace.clientWidth;
  return { min: 180, max: Math.max(180, Math.floor(Math.min(width * 0.55, width - 348))) };
}

function setLibraryWidth(width, persist = false) {
  const { min, max } = libraryWidthLimits();
  const constrained = Math.round(Math.min(max, Math.max(min, width)));
  workspace.style.setProperty("--library-width", `${constrained}px`);
  if (persist) {
    try { localStorage.setItem(libraryWidthKey, String(constrained)); } catch { /* Storage can be unavailable. */ }
  }
}

try {
  const saved = Number(localStorage.getItem(libraryWidthKey));
  if (saved > 0) workspace.style.setProperty("--library-width", `${Math.max(180, saved)}px`);
} catch { /* The default layout also works without storage. */ }

function updateDividerRange() {
  if (!libraryPane.offsetWidth || !libraryDivider.offsetWidth) return;
  const { min, max } = libraryWidthLimits();
  libraryDivider.setAttribute("aria-valuemin", min);
  libraryDivider.setAttribute("aria-valuemax", max);
  libraryDivider.setAttribute("aria-valuenow", libraryPane.offsetWidth);
}

const libraryResizeObserver = new ResizeObserver(updateDividerRange);
libraryResizeObserver.observe(libraryPane);
libraryResizeObserver.observe(workspace);
updateDividerRange();

let dividerDrag;
libraryDivider.addEventListener("pointerdown", (event) => {
  if (!event.isPrimary || event.button !== 0) return;
  event.preventDefault();
  libraryDivider.focus({ preventScroll: true });
  libraryDivider.setPointerCapture(event.pointerId);
  dividerDrag = { pointerId: event.pointerId, x: event.clientX, width: libraryPane.offsetWidth };
  workspace.classList.add("library-resizing");
});
libraryDivider.addEventListener("pointermove", (event) => {
  if (dividerDrag?.pointerId === event.pointerId) {
    setLibraryWidth(dividerDrag.width + event.clientX - dividerDrag.x);
  }
});
for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
  libraryDivider.addEventListener(type, (event) => {
    if (dividerDrag?.pointerId !== event.pointerId) return;
    dividerDrag = undefined;
    workspace.classList.remove("library-resizing");
    setLibraryWidth(libraryPane.offsetWidth, true);
  });
}
libraryDivider.addEventListener("keydown", (event) => {
  const { min, max } = libraryWidthLimits();
  const step = event.shiftKey ? 40 : 12;
  const widths = { ArrowLeft: libraryPane.offsetWidth - step, ArrowRight: libraryPane.offsetWidth + step, Home: min, End: max };
  if (!Object.hasOwn(widths, event.key)) return;
  event.preventDefault();
  setLibraryWidth(widths[event.key], true);
});

const libraryToggle = document.getElementById("libraryToggle");
libraryToggle.addEventListener("click", () => {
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
