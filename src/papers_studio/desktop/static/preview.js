const previewPane = document.getElementById("previewPane");
const previewDivider = document.getElementById("previewDivider");
const previewTitle = document.getElementById("previewTitle");
const previewStatus = document.getElementById("previewStatus");
const previewClose = document.getElementById("previewClose");
const pdfControls = document.getElementById("pdfControls");
const pdfView = document.getElementById("pdfView");
const pdfNumber = document.getElementById("pdfNumber");
const markdownControls = document.getElementById("markdownControls");
const markdownEditor = document.getElementById("markdownEditor");
const markdownPreview = document.getElementById("markdownPreview");
const markdownToggle = document.getElementById("markdownToggle");
const markdownSave = document.getElementById("markdownSave");
let openDocument;
const chatPaperContext = document.getElementById("chatPaperContext");

function updateChatPaperContext() {
  const name = openDocument?.kind === "pdf" ? openDocument.path.split("/").pop() : "";
  chatPaperContext.textContent = name ? `当前论文 · ${name}` : "";
  chatPaperContext.title = name;
  chatPaperContext.hidden = !name;
}
let previewRequest = 0;
let savingMarkdown = false;
let pdfObserver;
let pdfScrollFrame = 0;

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
  pdfObserver?.disconnect();
  pdfView.replaceChildren();
}

function closeLibraryDocument() {
  previewRequest++;
  openDocument = undefined;
  updateChatPaperContext();
  workspace.classList.remove("preview-open");
  previewPane.hidden = true;
  previewDivider.hidden = true;
  clearPreviewViews();
}

async function openLibraryDocument(entry) {
  const alreadyOpen = openDocument?.path === entry.path;
  if (!alreadyOpen && !canClosePreview()) return;
  if (narrowLibrary.matches) {
    workspace.classList.remove("library-open");
    updateLibraryToggle();
  }
  if (alreadyOpen) return;
  const request = ++previewRequest;
  openDocument = undefined;
  updateChatPaperContext();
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
    updateChatPaperContext();
    previewStatus.textContent = "";
    if (data.kind === "pdf") {
      pdfControls.hidden = false;
      pdfView.hidden = false;
      document.getElementById("pdfTotal").textContent = `/ ${data.pages}`;
      pdfNumber.max = data.pages;
      renderPdfPages();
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

function renderPdfPages(initialPage = 1) {
  pdfObserver?.disconnect();
  const path = openDocument.path;
  const pages = document.createDocumentFragment();
  const observer = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting || !entry.target.isConnected) continue;
      const page = entry.target;
      observer.unobserve(page);
      const number = page.dataset.page;
      const image = new Image();
      image.alt = `PDF 第 ${number} 页`;
      image.decoding = "async";
      image.addEventListener("load", () => { page.querySelector("figcaption").hidden = true; });
      image.addEventListener("error", () => {
        image.remove();
        page.querySelector("figcaption").textContent = `第 ${number} 页无法预览`;
      });
      image.src = `/api/v1/library/document/page?path=${encodeURIComponent(path)}&page=${number}`;
      page.append(image);
    }
  }, { root: pdfView, rootMargin: "480px 0px" });
  pdfObserver = observer;

  for (const [index, [width, height]] of openDocument.page_sizes.entries()) {
    const page = document.createElement("figure");
    page.className = "pdf-page";
    page.dataset.page = index + 1;
    page.style.aspectRatio = `${width} / ${height}`;
    const caption = document.createElement("figcaption");
    caption.textContent = `第 ${index + 1} 页`;
    page.append(caption);
    pages.append(page);
    observer.observe(page);
  }
  pdfView.replaceChildren(pages);
  showPdfPage(initialPage);
}

function showPdfPage(number) {
  if (openDocument?.kind !== "pdf") return;
  const page = Math.min(openDocument.pages, Math.max(1, Math.trunc(number) || 1));
  const target = pdfView.children[page - 1];
  if (target) pdfView.scrollTop = target.offsetTop - pdfView.firstElementChild.offsetTop;
  openDocument.page = page;
  pdfNumber.value = page;
}

function syncPdfPageNumber() {
  pdfScrollFrame = 0;
  if (openDocument?.kind !== "pdf" || !pdfView.children.length) return;
  const pages = pdfView.children;
  const anchor = pdfView.scrollTop + pages[0].offsetTop + 24;
  let low = 0;
  let high = pages.length - 1;
  while (low < high) {
    const mid = Math.ceil((low + high) / 2);
    if (pages[mid].offsetTop <= anchor) low = mid;
    else high = mid - 1;
  }
  const atBottom = pdfView.scrollTop > 0 && pdfView.scrollTop + pdfView.clientHeight >= pdfView.scrollHeight - 2;
  const page = atBottom ? pages.length : low + 1;
  openDocument.page = page;
  if (document.activeElement !== pdfNumber) pdfNumber.value = page;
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
    if (openDocument.kind === "pdf") renderPdfPages(openDocument.page);
  }
}

previewClose.addEventListener("click", () => {
  if (canClosePreview()) {
    closeLibraryDocument();
    document.querySelector(".library-item[aria-pressed='true']")?.focus();
  }
});
pdfNumber.addEventListener("change", () => showPdfPage(pdfNumber.valueAsNumber));
pdfView.addEventListener("scroll", () => {
  if (!pdfScrollFrame) pdfScrollFrame = requestAnimationFrame(syncPdfPageNumber);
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
