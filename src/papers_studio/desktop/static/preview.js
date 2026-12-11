const previewPane = document.getElementById("previewPane");
const previewDivider = document.getElementById("previewDivider");
const previewTitle = document.getElementById("previewTitle");
const previewStatus = document.getElementById("previewStatus");
const previewClose = document.getElementById("previewClose");
const pdfControls = document.getElementById("pdfControls");
const pdfView = document.getElementById("pdfView");
const pdfImage = document.getElementById("pdfImage");
const pdfNumber = document.getElementById("pdfNumber");
const pdfPrev = document.getElementById("pdfPrev");
const pdfNext = document.getElementById("pdfNext");
const markdownControls = document.getElementById("markdownControls");
const markdownEditor = document.getElementById("markdownEditor");
const markdownPreview = document.getElementById("markdownPreview");
const markdownToggle = document.getElementById("markdownToggle");
const markdownSave = document.getElementById("markdownSave");
let openDocument;
let previewRequest = 0;
let savingMarkdown = false;

setupWorkspaceDivider({
  divider: previewDivider, pane: previewPane, property: "--preview-width",
  storageKey: "papersstudio.preview-width", direction: -1,
  limits: () => ({ min: 240, max: Math.max(240, workspace.clientWidth - libraryPane.offsetWidth - 336) }),
});

function previewIsDirty() {
  return openDocument?.kind === "markdown" && openDocument.content !== markdownEditor.value;
}

function canClosePreview() {
  return !savingMarkdown && (!previewIsDirty() || window.confirm("Markdown 有未保存的修改。要放弃这些修改吗？"));
}

function clearPreviewViews() {
  for (const element of [pdfControls, pdfView, markdownControls, markdownEditor, markdownPreview]) {
    element.hidden = true;
  }
  pdfImage.removeAttribute("src");
}

function closeLibraryDocument() {
  previewRequest++;
  openDocument = undefined;
  workspace.classList.remove("preview-open");
  previewPane.hidden = true;
  previewDivider.hidden = true;
  clearPreviewViews();
}

async function openLibraryDocument(entry) {
  if (openDocument?.path === entry.path || !canClosePreview()) return;
  const request = ++previewRequest;
  openDocument = undefined;
  libraryStatus.textContent = "";
  previewStatus.textContent = "正在打开文件…";
  previewTitle.textContent = entry.name;
  previewTitle.title = entry.path;
  clearPreviewViews();
  previewPane.hidden = false;
  previewDivider.hidden = false;
  workspace.classList.add("preview-open");
  if (matchMedia("(max-width: 850px)").matches) previewClose.focus();
  try {
    const response = await fetch(`/api/v1/library/document?path=${encodeURIComponent(entry.path)}`);
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "无法打开这个文件。");
    if (request !== previewRequest) return;
    openDocument = { ...data, path: entry.path };
    previewStatus.textContent = "";
    if (data.kind === "pdf") {
      pdfControls.hidden = false;
      pdfView.hidden = false;
      document.getElementById("pdfTotal").textContent = `/ ${data.pages}`;
      pdfNumber.max = data.pages;
      showPdfPage(1);
    } else {
      markdownControls.hidden = false;
      markdownEditor.value = data.content;
      markdownSave.disabled = true;
      showMarkdownPreview(false);
    }
  } catch (error) {
    if (request === previewRequest) previewStatus.textContent = error.message;
  }
}

function showPdfPage(number) {
  if (openDocument?.kind !== "pdf") return;
  const page = Math.min(openDocument.pages, Math.max(1, Math.trunc(number) || 1));
  openDocument.page = page;
  pdfNumber.value = page;
  pdfPrev.disabled = page <= 1;
  pdfNext.disabled = page >= openDocument.pages;
  pdfView.scrollTop = 0;
  previewStatus.textContent = "正在渲染页面…";
  pdfImage.alt = `PDF 第 ${page} 页`;
  pdfImage.src = `/api/v1/library/document/page?path=${encodeURIComponent(openDocument.path)}&page=${page}`;
}

function showMarkdownPreview(show) {
  markdownEditor.hidden = show;
  markdownPreview.hidden = !show;
  markdownToggle.setAttribute("aria-pressed", String(show));
  markdownToggle.textContent = show ? "编辑正文" : "预览排版";
  if (show) markdownPreview.innerHTML = markdown.render(markdownEditor.value);
}

async function saveMarkdown() {
  if (!previewIsDirty() || savingMarkdown) return;
  const content = markdownEditor.value;
  savingMarkdown = true;
  markdownSave.disabled = true;
  previewStatus.textContent = "正在保存…";
  try {
    const response = await fetch("/api/v1/library/document", {
      method: "PUT",
      headers: { "Content-Type": "application/json", "X-Papers-Studio": "library" },
      body: JSON.stringify({ path: openDocument.path, revision: openDocument.revision, content }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "保存失败。");
    openDocument.content = content;
    openDocument.revision = data.revision;
    previewStatus.textContent = previewIsDirty() ? "还有未保存的修改。" : "已保存。";
  } catch (error) {
    previewStatus.textContent = error.message;
  } finally {
    savingMarkdown = false;
    markdownSave.disabled = !previewIsDirty();
  }
}

function previewAffected(path) {
  return openDocument && (openDocument.path === path || openDocument.path.startsWith(`${path}/`));
}

function preparePreviewTrash(path) {
  return !previewAffected(path) || canClosePreview();
}

function updatePreviewAfterChange(change) {
  if (!previewAffected(change.path)) return;
  if (change.action === "trash") closeLibraryDocument();
  if (change.action === "move") {
    const name = change.path.split("/").pop();
    const parent = change.destination ? `${change.destination}/` : "";
    openDocument.path = parent + name + openDocument.path.slice(change.path.length);
    previewTitle.title = openDocument.path;
    if (openDocument.kind === "pdf") showPdfPage(openDocument.page);
  }
}

previewClose.addEventListener("click", () => {
  if (canClosePreview()) {
    closeLibraryDocument();
    document.querySelector(".library-item[aria-pressed='true']")?.focus();
  }
});
pdfPrev.addEventListener("click", () => showPdfPage(openDocument.page - 1));
pdfNext.addEventListener("click", () => showPdfPage(openDocument.page + 1));
pdfNumber.addEventListener("change", () => showPdfPage(pdfNumber.valueAsNumber));
pdfImage.addEventListener("load", () => { if (openDocument?.kind === "pdf") previewStatus.textContent = ""; });
pdfImage.addEventListener("error", () => {
  if (openDocument?.kind === "pdf") previewStatus.textContent = "这一页无法预览。";
});
markdownToggle.addEventListener("click", () => showMarkdownPreview(markdownPreview.hidden));
markdownSave.addEventListener("click", saveMarkdown);
markdownEditor.addEventListener("input", () => {
  markdownSave.disabled = savingMarkdown || !previewIsDirty();
  if (!savingMarkdown) previewStatus.textContent = previewIsDirty() ? "未保存" : "";
});
previewPane.addEventListener("keydown", (event) => {
  if (openDocument?.kind !== "markdown" || !(event.metaKey || event.ctrlKey) || event.key.toLowerCase() !== "s") return;
  event.preventDefault();
  saveMarkdown();
});
window.addEventListener("beforeunload", (event) => {
  if (!previewIsDirty()) return;
  event.preventDefault();
  event.returnValue = "";
});
