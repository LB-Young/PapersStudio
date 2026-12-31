const timeline = document.getElementById("chatTimeline");
const emptyState = document.getElementById("emptyState");
const chatInput = document.getElementById("chatInput");
emptyState.querySelectorAll("[data-prompt]").forEach(button => {
  button.addEventListener("click", () => {
    const prefix = button.dataset.prompt;
    const draft = chatInput.value;
    const previous = [...emptyState.querySelectorAll("[data-prompt]")]
      .find(option => draft.startsWith(option.dataset.prompt));
    chatInput.value = prefix + (previous ? draft.slice(previous.dataset.prompt.length) : draft);
    chatInput.focus();
    chatInput.setSelectionRange(chatInput.value.length, chatInput.value.length);
    chatInput.dispatchEvent(new Event("input", { bubbles: true }));
  });
});
const btnSend = document.getElementById("btnSend");
const btnDigest = document.getElementById("btnDigest");
const chatView = document.getElementById("chatView");
const btnCompact = document.getElementById("btnCompact");
const contextUsage = document.getElementById("contextUsage");
chatView.value = localStorage.getItem("papers.chatView") || "all";
if (!chatView.value) chatView.value = "all";
let compacting = false;
let loadVersion = 0;
const btnClear = document.getElementById("btnClear");
const btnSettings = document.getElementById("btnSettings");
const modelSelect = document.getElementById("modelSelect");
const chkWebSearch = document.getElementById("chkWebSearch");
const statusBar = document.getElementById("statusBar");
const statusText = document.getElementById("statusText");
const settingsModal = document.getElementById("settingsModal");

let activeChat = null;
function setActiveChat(controller) {
  activeChat = controller;
  const label = controller ? "停止回答" : "发送";
  btnSend.title = label;
  btnSend.setAttribute("aria-label", label);
  btnSend.classList.toggle("stopping", Boolean(controller));
  btnClear.disabled = chatView.disabled = btnCompact.disabled = Boolean(controller) || compacting;
}
let cachedModels = [];

const markdown = window.markdownit({ html: false, linkify: true, breaks: true });
markdown.use(paperMath);
const safeMarkdownLink = markdown.validateLink;
markdown.validateLink = (url) => {
  if (!safeMarkdownLink(url)) return false;
  try {
    const protocol = new URL(url, window.location.href).protocol;
    return protocol === "http:" || protocol === "https:";
  } catch {
    return false;
  }
};
markdown.renderer.rules.link_open = (tokens, index, options, _env, renderer) => {
  tokens[index].attrSet("target", "_blank");
  tokens[index].attrSet("rel", "noopener noreferrer");
  return renderer.renderToken(tokens, index, options);
};
const renderImage = markdown.renderer.rules.image;
markdown.renderer.rules.image = (tokens, index, options, env, renderer) => {
  const token = tokens[index];
  token.attrSet("class", "paper-img");
  token.attrSet("tabindex", "0");
  token.attrSet("role", "button");
  token.attrSet("aria-haspopup", "dialog");
  token.attrSet("aria-label", "放大查看图片 " + token.content);
  token.attrSet("loading", "lazy");
  token.attrSet("decoding", "async");
  token.attrSet("referrerpolicy", "no-referrer");
  return renderImage(tokens, index, options, env, renderer);
};
markdown.renderer.rules.table_open = () => '<div class="markdown-table"><table>';
markdown.renderer.rules.table_close = () => "</table></div>";

async function copyMessageText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return;
  } catch {
    // Some embedded WebViews require the native Copy command instead.
  }

  const input = document.createElement("textarea");
  input.className = "clipboard-buffer";
  input.value = text;
  input.readOnly = true;
  const previousFocus = document.activeElement;
  document.body.append(input);
  try {
    input.select();
    if (!document.execCommand("copy")) throw new Error("Clipboard unavailable");
  } finally {
    input.remove();
    previousFocus?.focus({ preventScroll: true });
  }
}

let statusTimer;
function setStatus(text, transient = false, failed = false) {
  clearTimeout(statusTimer);
  statusBar.querySelector(".spinner").hidden = transient || failed;
  statusBar.classList.toggle("over-budget", failed);
  if (transient) statusTimer = setTimeout(() => setStatus(""), 4500);
  if (!text) {
    statusBar.classList.add("hidden");
    return;
  }
  statusText.textContent = text;
  statusBar.classList.remove("hidden");
}

function createExecutionDetails() {
  const detailed = chatView.value === "trace";
  const element = document.createElement("details");
  element.className = detailed ? "execution-details full-trace" : "execution-details";
  const summary = document.createElement("summary");
  summary.textContent = detailed ? "执行步骤" : "处理过程";
  const empty = document.createElement("p");
  empty.textContent = "这条回复没有可用的执行记录。";
  const list = document.createElement("ol");
  element.append(summary, empty, list);

  function field(item, label, value, folded = false) {
    const block = document.createElement(folded ? "details" : "section");
    block.className = "trace-field";
    const heading = document.createElement(folded ? "summary" : "b");
    heading.textContent = label;
    block.append(heading);
    function render() {
      const body = document.createElement("div");
      body.textContent = typeof value === "string" ? value : JSON.stringify(value, null, 2);
      block.append(body);
    }
    if (folded) block.addEventListener("toggle", render, {once: true});
    else render();
    item.append(block);
  }

  function append(entry) {
    const item = document.createElement("li");
    const title = document.createElement("strong");
    if (entry.kind === "context") {
      title.textContent = "加载上下文";
    } else if (entry.kind === "model") {
      title.textContent = entry.model ? `模型 · ${entry.model}` : "模型";
    } else if (entry.kind === "decision") {
      title.textContent = "步骤摘要";
    } else if (entry.kind === "result") {
      const status = entry.repeated ? "复用上次结果" : entry.success ? "成功" : "未成功";
      title.textContent = `工具结果 · ${entry.name} · ${status}`;
    } else {
      title.textContent = `${entry.kind === "skill" ? "加载 Skill" : "调用工具"} · ${entry.name}`;
    }
    item.append(title);
    let description = entry.preview ?? entry.summary ??
      (entry.arguments && Object.keys(entry.arguments).length ? JSON.stringify(entry.arguments) : "");
    if (detailed) {
      if (entry.kind === "context") {
        field(item, "历史摘要", entry.history_summary || "未加载摘要");
        field(item, "历史消息 · " + entry.messages.length + " 条", entry.messages);
        description = "";
      } else if (entry.output) {
        const {content, calls, finish_reason, reasoning_content} = entry.output;
        const label = entry.kind === "model" ? title.textContent + " · " : "";
        title.textContent = label + (entry.summary || "模型返回") + (finish_reason ? " · " + finish_reason : "");
        if (entry.attempts?.length) field(item, "重试前的请求与响应", entry.attempts, true);
        if (entry.input) field(item, "模型输入 · 完整请求 JSON", entry.input, true);
        field(item, "思考 · reasoning_content", reasoning_content ||
          (entry.input ? "接口未返回思考内容" : "历史记录未保存思考内容"));
        field(item, "回答 · content", content || "（空）");
        field(item, "工具请求 · tool_calls", calls || []);
        if (entry.response) field(item, "模型输出 · 完整响应 JSON", entry.response, true);
        description = "";
      } else if (entry.inputs !== undefined) {
        description = JSON.stringify(entry.inputs, null, 2);
      } else if (entry.result) {
        description = entry.result.content + (entry.result.truncated ? "\n…（仅显示前 500 字符）" : "");
      }
      if (entry.call_id) title.textContent += " · " + entry.call_id;
    }
    if (description) {
      const detail = document.createElement("div");
      detail.textContent = description;
      item.append(detail);
    }
    list.append(item);
    empty.hidden = true;
  }

  function load(metadata, answer) {
    list.replaceChildren();
    empty.hidden = false;
    summary.textContent = detailed ? "执行步骤" : "处理过程";
    if (detailed && !metadata?.execution_trace?.some(step => step.output) && metadata) {
      summary.textContent = "执行步骤（仅有历史记录）";
    }
    if (Array.isArray(metadata?.execution_trace)) {
      for (const step of metadata.execution_trace) append(step);
    } else if (Array.isArray(metadata?.tool_trace)) {
      for (const entry of metadata.tool_trace) {
        append({ kind: "result", name: entry.name, success: entry.success });
      }
    }
  }

  return { element, append, load };
}

function formatMessageTimestamp(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const pad = n => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ` +
    `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

// Remember the visible block, since opening a preview reflows all earlier messages.
let readingPosition = null;
let timelineWidth, timelineHeight, restoredTop;
const readingBlocks = ".msg-body :is(p, li, pre, h1, h2, h3, h4, tr, hr)";

function firstVisibleIndex(nodes, top) {
  let low = 0, high = nodes.length;
  while (low < high) {
    const mid = Math.floor((low + high) / 2);
    if (nodes[mid].getBoundingClientRect().bottom <= top) low = mid + 1;
    else high = mid;
  }
  return low;
}

function rememberReadingPosition() {
  if (!timeline.clientHeight) return;
  timelineWidth = timeline.clientWidth;
  timelineHeight = timeline.clientHeight;
  restoredTop = timeline.scrollTop;
  readingPosition = null;
  if (timeline.scrollHeight - timelineHeight - restoredTop <= 3) return;

  const top = timeline.getBoundingClientRect().top;
  const index = firstVisibleIndex(timeline.children, top);
  const message = timeline.children[index];
  if (!message) return;
  readingPosition = { message, index, offset: message.getBoundingClientRect().top - top };
}

// Long replies have their own viewport. Only track replies that have been scrolled.
const replyPositions = new Map();
function rememberReply(scroll) {
  if (!scroll.clientHeight) return;
  const previous = replyPositions.get(scroll);
  if (previous && (previous.width !== scroll.clientWidth || previous.top === scroll.scrollTop)) return;
  if (!scroll.scrollTop) {
    replyPositions.delete(scroll);
    return;
  }
  const top = scroll.getBoundingClientRect().top;
  const blocks = scroll.querySelectorAll(readingBlocks);
  const block = firstVisibleIndex(blocks, top);
  const rect = blocks[block]?.getBoundingClientRect();
  replyPositions.set(scroll, {
    block, offset: rect ? rect.top - top : 0, height: rect?.height,
    width: scroll.clientWidth, top: scroll.scrollTop,
    bottom: scroll.scrollHeight - scroll.clientHeight - scroll.scrollTop < 2,
  });
}

function restoreReadingPosition() {
  if (!timeline.clientHeight) return;
  for (const [scroll, saved] of replyPositions) {
    if (!scroll.clientHeight || (saved.width === scroll.clientWidth && saved.top === scroll.scrollTop)) continue;
    const rect = scroll.querySelectorAll(readingBlocks)[saved.block]?.getBoundingClientRect();
    if (saved.bottom) scroll.scrollTop = scroll.scrollHeight;
    else if (rect && saved.height) {
      const offset = saved.offset < 0 ? saved.offset * rect.height / saved.height : saved.offset;
      scroll.scrollTop += rect.top - scroll.getBoundingClientRect().top - offset;
    } else scroll.scrollTop = saved.top;
    saved.top = scroll.scrollTop;
    saved.width = scroll.clientWidth;
  }
  const pos = readingPosition;
  if (!pos) {
    timeline.scrollTop = timeline.scrollHeight;
  } else {
    timeline.scrollTop += pos.message.getBoundingClientRect().top - timeline.getBoundingClientRect().top - pos.offset;
  }
  timelineWidth = timeline.clientWidth;
  timelineHeight = timeline.clientHeight;
  restoredTop = timeline.scrollTop;
}

timeline.addEventListener("scroll", () => {
  // A resize can clamp scrollTop before ResizeObserver runs.
  if (timeline.clientWidth === timelineWidth && timeline.clientHeight === timelineHeight &&
      timeline.scrollTop !== restoredTop) rememberReadingPosition();
});
const chatResize = new ResizeObserver(restoreReadingPosition);
chatResize.observe(timeline);

function appendMessageElement(msg) {
  emptyState.classList.add("hidden");
  const div = document.createElement("div");
  if (msg.id != null) div.dataset.messageId = msg.id;
  const kindClass = msg.kind && msg.kind !== "chat" ? ` msg-${msg.kind}` : "";
  div.className = `msg msg-${msg.role}${kindClass}`;

  const meta = document.createElement("div");
  meta.className = "msg-meta";
  const label = msg.summaryLabel || (msg.role === "user" ? "我" : msg.kind === "digest" ? "每日论文推荐" : msg.kind === "supplement" ? "论文补漏" : "PapersStudio");
  const timeStr = formatMessageTimestamp(msg.created_at);
  const byline = document.createElement("span");
  byline.textContent = `${label}${timeStr ? " · " + timeStr : ""}`;
  const copy = document.createElement("button");
  copy.type = "button";
  copy.className = "msg-copy";
  copy.textContent = "复制";
  copy.title = "复制整条消息（Markdown）";
  copy.setAttribute("aria-label", copy.title);
  let source = msg.content || "";
  let copyTimer;
  copy.addEventListener("click", async () => {
    if (!source) return;
    clearTimeout(copyTimer);
    try {
      await copyMessageText(source);
      copy.textContent = "已复制";
    } catch {
      copy.textContent = "复制失败";
    }
    copy.setAttribute("aria-label", copy.textContent);
    copyTimer = setTimeout(() => {
      copy.textContent = "复制";
      copy.setAttribute("aria-label", copy.title);
    }, 1800);
  });
  meta.append(byline, copy);

  const scroll = document.createElement("div");
  scroll.className = "msg-scroll";
  scroll.addEventListener("scroll", () => rememberReply(scroll));
  const body = document.createElement("div");
  body.className = "msg-body";
  const render = () => {
    const selection = window.getSelection();
    if (body.isConnected && selection && !selection.isCollapsed &&
        selection.rangeCount && selection.getRangeAt(0).intersectsNode(body)) {
      document.addEventListener("selectionchange", render);
      return;
    }
    document.removeEventListener("selectionchange", render);
    // Follow streamed text only while the reader is at the end.
    const follow = scroll.isConnected && scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 2;
    renderPaperMarkdown(body, source);
    if (follow) scroll.scrollTop = scroll.scrollHeight;
  };
  const updateContent = (text) => {
    source = text;
    copy.disabled = !source;
    render();
  };
  updateContent(source);

  const execution = msg.role === "assistant" && !msg.summaryLabel ? createExecutionDetails() : null;
  let resume;
  const updateMetadata = (metadata) => {
    execution?.load(metadata, source);
    if (resume) resume.hidden = !metadata?.reading_checkpoint?.length;
  };
  div.append(meta, scroll);
  if (execution) {
    resume = document.createElement("button");
    resume.type = "button";
    resume.className = "btn btn-ghost resume-reading";
    resume.textContent = "继续研读";
    resume.addEventListener("click", () => sendMessage("从上次中断的位置继续研读，保留已核对的证据。", { resume: true }));
    scroll.append(execution.element, resume);
    updateMetadata(msg.metadata);
  }
  scroll.append(body);
  if (msg.kind === "digest" || msg.kind === "supplement") {
    // Older reports may have been delivered days after the requested date.
    const saved = msg.metadata?.execution_trace?.find(step => step.name === "save_daily_digest" && step.arguments?.date);
    const date = msg.metadata?.digest_date || saved?.arguments.date ||
      source.match(/(?:每日论文(?:推荐)?|论文日报|论文补漏)[^\n\d]{0,20}(\d{4}-\d{2}-\d{2})/)?.[1] ||
      timeStr.slice(0, 10);
    const details = document.createElement("details");
    details.className = "daily-report";
    details.open = chatView.value === "trace";
    const summary = document.createElement("summary");
    summary.textContent = date ? `${date} · ${label}` : label;
    details.append(summary, ...div.childNodes);
    details.addEventListener("toggle", () => {
      if (details.open && details.contains(document.activeElement)) details.scrollIntoView({ block: "nearest" });
    });
    div.append(details);
  }
  timeline.appendChild(div);
  chatResize.observe(div);
  if (!msg.batch && msg.role === "user") {
    readingPosition = null;
    restoreReadingPosition();
  }
  return { updateContent, execution, updateMetadata };
}

async function readContext() {
  const res = await fetch("/api/v1/session/context");
  if (!res.ok) throw new Error("无法读取上下文");
  const ctx = await res.json();
  const percent = Math.round(ctx.tokens * 100 / ctx.window);
  contextUsage.classList.toggle("over-budget", ctx.tokens > ctx.window);
  contextUsage.textContent = (ctx.tokens > ctx.window ? "待压缩 · 预计占用 " : "估算 ") +
    percent + "% · " + (ctx.active ? "摘要 #" + ctx.active : "无有效摘要");
  contextUsage.title = `系统提示与对话估算（不含工具） ${ctx.tokens.toLocaleString()} / ${ctx.window.toLocaleString()} tokens · 自动压缩 ${ctx.threshold}% · 已压缩 ${ctx.summaries.length} 次`;
  return ctx;
}

function showSummary(item) {
  const mode = {turn_end: "轮后", auto: "自动", manual: "手动", tool: "工具"}[item.trigger] || "历史";
  const stats = item.tokens_before ? ` · ≈ ${item.tokens_before} → ${item.tokens_after} tokens` : "";
  appendMessageElement({
    kind: "summary", role: "assistant", content: item.summary, batch: true,
    summaryLabel: `${mode}压缩 #${item.id}${stats}`,
    created_at: item.created_at.replace(" ", "T") + "Z",
  });
  timeline.lastElementChild.dataset.checkpoint = item.id;
}

async function loadMessages({locate = true} = {}) {
  const version = ++loadVersion;
  const [res, ctx] = await Promise.all([fetch("/api/v1/session/messages?limit=-1"), readContext()]);
  if (!res.ok) throw new Error("无法读取对话");
  const data = await res.json();
  if (version !== loadVersion || activeChat) return;
  const savedReplies = new Map();
  if (!locate) {
    for (const [scroll, saved] of replyPositions) {
      const id = scroll.closest(".msg").dataset.messageId;
      if (id) savedReplies.set(id, saved);
    }
  }
  replyPositions.clear();
  chatResize.disconnect();
  chatResize.observe(timeline);
  timeline.replaceChildren(emptyState);
  emptyState.classList.remove("hidden");
  const ids = new Set(ctx.history);
  const checkpoints = new Map();
  const summaryView = ["current", "history"].includes(chatView.value);
  if (summaryView && (chatView.value === "current" ? !ctx.active : !ctx.summaries.length)) {
    const notice = document.createElement("p");
    notice.className = "context-notice";
    notice.textContent = chatView.value === "history"
      ? "尚无成功保存的压缩记录。压缩成功后，摘要会展示在对应的原始消息之后。"
      : "当前没有可用摘要，以下为尚未压缩的对话。点击「压缩上下文」生成摘要。";
    timeline.append(notice);
    emptyState.classList.add("hidden");
  }
  for (const item of ctx.summaries) {
    if (chatView.value === "current" && item.id === ctx.active) showSummary(item);
    if (!checkpoints.has(item.through_id)) checkpoints.set(item.through_id, []);
    checkpoints.get(item.through_id).push(item);
  }
  // Reports belong to the visible timeline but do not consume model history.
  const boundary = ctx.summaries.find(item => item.id === ctx.active)?.through_id;
  let afterSummary = !boundary;
  for (const m of data.messages) {
    if (m.id === boundary) afterSummary = true;
    const report = afterSummary && (m.kind === "digest" || m.kind === "supplement");
    if (chatView.value === "current" && !ids.has(m.id) && !report) continue;
    appendMessageElement({...m, batch: true});
    const saved = savedReplies.get(String(m.id));
    if (saved) replyPositions.set(timeline.lastElementChild.querySelector(".msg-scroll"), saved);
    if (["history", "trace"].includes(chatView.value)) checkpoints.get(m.id)?.forEach(showSummary);
  }
  const target = locate && summaryView && (
    timeline.querySelector('[data-checkpoint="' + ctx.active + '"]') ||
    timeline.querySelector(".context-notice") || timeline.querySelector(".msg-summary")
  );
  if (!locate && readingPosition) {
    const {messageId, checkpoint} = readingPosition.message.dataset;
    const match = Array.from(timeline.children).find(node =>
      (messageId && node.dataset.messageId === messageId) ||
      (checkpoint && node.dataset.checkpoint === checkpoint));
    readingPosition.message = match || timeline.children[readingPosition.index];
    if (!readingPosition.message) readingPosition = null;
  } else {
    readingPosition = null;
  }
  if (target) {
    target.scrollIntoView({block: "start"});
    rememberReadingPosition();
  } else {
    restoreReadingPosition();
  }
}

chatView.addEventListener("change", () => {
  localStorage.setItem("papers.chatView", chatView.value);
  loadMessages();
});

btnCompact.addEventListener("click", async () => {
  if (activeChat || compacting) return;
  compacting = true;
  btnSend.disabled = true;
  setActiveChat(null);
  setStatus("正在压缩已完成的对话…");
  try {
    const res = await fetch("/api/v1/session/compact", {method: "POST"});
    const result = await res.json();
    if (result.success) {
      chatView.value = "current";
      localStorage.setItem("papers.chatView", chatView.value);
      await loadMessages();
    }
    setStatus(result.message || result.detail || "压缩失败", Boolean(result.success), !result.success);
  } catch (error) {
    setStatus("无法确认压缩结果，请刷新查看。", false, true);
  } finally {
    compacting = false;
    btnSend.disabled = false;
    setActiveChat(null);
  }
});

const profileSelect = document.getElementById("cfgModelProfile");
const languageSelect = document.getElementById("cfgLanguageModel");
const digestSelect = document.getElementById("cfgDigestModel");
const visionSelect = document.getElementById("cfgVisionModel");
const profileStatus = document.getElementById("modelProfileStatus");
const roleStatus = document.getElementById("modelRoleStatus");

function modelOptions() {
  return cachedModels.map((m) => new Option(
    m.provider === "lmstudio" ? `LM Studio · ${m.model}` : `${m.label} (${m.model})${m.has_key ? "" : " [未配Key]"}`, m.id
  ));
}

function editModelProfile() {
  const profile = cachedModels.find((m) => m.id === profileSelect.value);
  document.getElementById("cfgModelLabel").value = profile?.label || "";
  document.getElementById("cfgModelName").value = profile?.model || "";
  document.getElementById("cfgModelBaseUrl").value = profile?.base_url || "";
  document.getElementById("cfgModelContext").value = profile?.context_window || 32768;
  document.getElementById("cfgModelApiKey").value = "";
  profileStatus.textContent = profile && !profile.has_key ? "此连接缺少 API Key。" : "";
}

profileSelect.addEventListener("change", editModelProfile);

document.querySelectorAll("[data-zhongkey-path]").forEach((button) => {
  button.addEventListener("click", () => {
    profileSelect.value = "";
    editModelProfile();
    document.getElementById("cfgModelBaseUrl").value = "https://www.zhongkey.com" + button.dataset.zhongkeyPath;
    const model = document.getElementById("cfgModelName");
    model.value = button.dataset.model;
    document.getElementById("cfgModelLabel").value = "中科云 · " + button.textContent;
    profileStatus.textContent = "已填入示例模型，请核对令牌可用的模型 ID 和接口类型，填写中科云 API Key。";
    model.select();
  });
});

async function modelRequest(url, method, payload) {
  const response = await fetch(url, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await response.json();
  if (!response.ok) {
    const message = typeof data.detail === "string" ? data.detail : `HTTP ${response.status}`;
    throw new Error(message);
  }
  return data;
}

async function loadModels(includeCapabilities = false) {
  const url = includeCapabilities ? "/api/v1/models?include_capabilities=true" : "/api/v1/models";
  const res = await fetch(url);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const data = await res.json();
  cachedModels = data.models || [];
  modelSelect.replaceChildren(...modelOptions());
  if (cachedModels.some((m) => m.id === data.active_model)) modelSelect.value = data.active_model;
  return data;
}

let studioModels = {};
function showVisionBudget() {
  const model = cachedModels.find(m => m.id === visionSelect.value)
    || (visionSelect.value.startsWith("lmstudio:") && studioModels[visionSelect.value.slice(9)]);
  const note = document.getElementById("visionBudget");
  if (!model && !visionSelect.value.startsWith("ollama:")) {
    note.textContent = "";
    return;
  }
  // Newly discovered Ollama models use the role API defaults until saved.
  const windowSize = model?.context_window ?? 32768;
  const output = model?.max_tokens ?? 8192;
  note.textContent = `上下文 ${windowSize.toLocaleString()} tokens · 最大输出 ${output.toLocaleString()} tokens。预留完整输出后，图文输入最多 ${(windowSize - output).toLocaleString()} tokens（含图片和提示词）。`;
}
visionSelect.addEventListener("change", showVisionBudget);

function roleOptions(data, current, { vision = false } = {}) {
  const capabilities = data.ollama_capabilities || {};
  const server = (url) => url.replace(/\/+$/, "").replace(/\/chat\/completions$/, "").replace(/\/v1$/, "");
  const sameServer = (m) => m.provider === "ollama" && server(m.base_url) === server(data.ollama_base_url);
  const names = Object.keys(capabilities).sort().filter((name) => {
    const abilities = capabilities[name];
    const supportsLanguage = abilities.includes("completion") && abilities.includes("tools");
    return supportsLanguage || (vision && abilities.includes("vision"));
  });
  const studio = document.createElement("optgroup");
  studio.label = "LM Studio";
  for (const [name, info] of Object.entries(studioModels)) {
    const profile = cachedModels.find(m => m.provider === "lmstudio" && m.model === name &&
      server(m.base_url) === server(data.lmstudio_base_url));
    const supported = info.capabilities.includes(vision ? "vision" : "tools");
    const state = supported ? (info.loaded ? "已加载" : "未加载") : (vision ? "仅文本" : "不支持工具");
    const option = new Option(`${name} · ${state}`, profile?.id || `lmstudio:${name}`);
    option.disabled = !supported;
    studio.append(option);
  }
  const configured = cachedModels.filter(m => m.provider !== "lmstudio" ||
    (m.id === current && ![...studio.children].some(o => o.value === current))).filter((m) =>
    !sameServer(m) || (m.id === current && !names.includes(m.model))
  );
  const installed = document.createElement("optgroup");
  installed.label = "Ollama 已安装";
  for (const name of names) {
    const matches = cachedModels.filter((m) => sameServer(m) && m.model === name);
    const profile = matches.find((m) => m.id === current) || matches[0];
    const label = profile && profile.label !== name ? `${profile.label} (${name})` : name;
    const textOnly = vision && !capabilities[name].includes("vision");
    const option = new Option(textOnly ? `${label} · 仅文本` : label, profile?.id || `ollama:${name}`);
    option.disabled = textOnly;
    installed.append(option);
  }
  const options = configured.map((m) => new Option(
    m.label === m.model ? m.label : `${m.label} (${m.model})`, m.id
  ));
  if (names.length) options.push(installed);
  if (studio.children.length) options.push(studio);
  return options;
}

function fillModelProfiles(profileId) {
  const remote = cachedModels.filter((m) => !["ollama", "lmstudio"].includes(m.provider));
  profileSelect.replaceChildren(new Option("新增远程连接", ""),
    ...remote.map((m) => new Option(m.label, m.id)));
  profileSelect.value = remote.some((m) => m.id === profileId) ? profileId : "";
}

function fillModelSettings(data, profileId) {
  fillModelProfiles(profileId);
  editModelProfile();
  fillModelRoles(data);
}

function fillModelRoles(data) {
  studioModels = data.lmstudio_models || {};
  generationModel.replaceChildren(...modelOptions());
  generationModel.value = data.active_model;
  showGeneration();
  languageSelect.replaceChildren(...roleOptions(data, modelSelect.value));
  languageSelect.value = modelSelect.value;
  digestSelect.replaceChildren(new Option("跟随语言模型", ""), ...roleOptions(data, data.digest_model));
  digestSelect.value = data.digest_model || "";
  visionSelect.replaceChildren(new Option("未配置", ""), ...roleOptions(data, data.vision_model, { vision: true }));
  visionSelect.value = cachedModels.some((m) => m.id === data.vision_model) ? data.vision_model : "";
  showVisionBudget();
}

modelSelect.addEventListener("change", async () => {
  await fetch("/api/v1/models/active", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ model_id: modelSelect.value }),
  });
  await readContext();
});

async function sendMessage(resumeText = "", { resume = false } = {}) {
  const text = typeof resumeText === "string" && resumeText ? resumeText : chatInput.value.trim();
  if (!text || activeChat || compacting) return;
  const controller = new AbortController();
  setActiveChat(controller);
  if (!resume) chatInput.value = "";

  appendMessageElement({ role: "user", content: text, kind: "chat", created_at: new Date().toISOString() });
  const { updateContent: updateAssistant, execution, updateMetadata } = appendMessageElement({ role: "assistant", content: "", kind: "chat", created_at: new Date().toISOString() });
  let compressionFailure = "";
  let buffer = "";

  try {
    const resp = await fetch("/api/v1/session/chat/stream", {
      signal: controller.signal,
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message: text,
        use_web_search: chkWebSearch.checked,
        model_id: modelSelect.value,
        library_path: !resume && openDocument?.kind === "pdf" ? openDocument.path : "",
      }),
    });

    if (!resp.ok) throw new Error("HTTP " + resp.status);
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let pending = "";
    while (true) {
      const { value, done } = await reader.read();
      if (controller.signal.aborted) throw new Error("cancelled");
      if (done) break;
      pending += decoder.decode(value, { stream: true });
      const parts = pending.split("\n\n");
      pending = parts.pop() || "";
      for (const block of parts) {
        const evMatch = block.match(/^event:\s*(.+)$/m);
        const dataMatch = block.match(/^data:\s*(.+)$/m);
        if (!evMatch || !dataMatch) continue;
        const ev = evMatch[1].trim();
        const payload = JSON.parse(dataMatch[1]);
        if (ev === "status") {
          setStatus(payload.message);
        } else if (ev === "context_usage") {
          const {tokens_before, tokens_after, window: limit, output_budget, tool_results, tool_definitions} = payload;
          contextUsage.classList.toggle("over-budget", payload.trigger === "emergency");
          contextUsage.textContent = "本轮估算 " + Math.round(tokens_after * 100 / limit) + "%";
          contextUsage.title = `请求估算 ${tokens_before} → ${tokens_after} / ${limit} tokens · 模型中间消息 ${payload.assistant_steps} · 工具定义 ${tool_definitions} · 工具结果 ${tool_results} · 输出上限 ${output_budget}`;
        } else if (ev === "trace") {
          execution.append(payload);
          if (payload.summary?.startsWith("摘要生成失败")) compressionFailure = payload.summary;
        } else if (ev === "delta") {
          buffer += payload.text;
          updateAssistant(buffer);
        } else if (ev === "done" && typeof payload.content === "string") {
          updateAssistant(payload.content);
          updateMetadata(payload.metadata);
        } else if (ev === "error") {
          if (payload.metadata) updateMetadata(payload.metadata);
          updateAssistant(payload.message);
        }
      }
    }
  } catch (err) {
    updateAssistant(controller.signal.aborted
      ? (buffer ? buffer + "\n\n已停止回答" : "已停止回答")
      : `⚠️ 请求失败：${err}`);
  } finally {
    setStatus(compressionFailure, false, Boolean(compressionFailure));
    setActiveChat(null);
    if (!controller.signal.aborted && chatView.value !== "all") {
      await loadMessages({locate: false});
    } else {
      await readContext();
    }
    refreshLibrary();
  }
}

btnSend.addEventListener("click", () => {
  if (activeChat) activeChat.abort();
  else sendMessage();
});
let composingChatInput = false;
let chatCompositionEndedAt = -Infinity;
chatInput.addEventListener("compositionstart", () => {
  composingChatInput = true;
});
chatInput.addEventListener("compositionend", (event) => {
  composingChatInput = false;
  chatCompositionEndedAt = event.timeStamp;
});
chatInput.addEventListener("blur", () => {
  composingChatInput = false;
  chatCompositionEndedAt = -Infinity;
});
chatInput.addEventListener("keydown", (e) => {
  if (e.key !== "Enter" || e.shiftKey || e.repeat || e.defaultPrevented) return;
  // WebKit can end composition before delivering the Enter that confirmed it.
  const justCommitted = e.timeStamp - chatCompositionEndedAt <= 50;
  if (composingChatInput || e.isComposing || e.keyCode === 229 || justCommitted) return;
  e.preventDefault();
  sendMessage();
});
chatInput.addEventListener("keyup", (e) => {
  if (e.key === "Enter" || e.code === "Enter" || e.code === "NumpadEnter") {
    chatCompositionEndedAt = -Infinity;
  }
});

const digestDialog = document.getElementById("digestDialog");
const digestDate = document.getElementById("digestDate");
const digestRun = document.getElementById("digestRun");
const digestJobStatus = document.getElementById("digestJobStatus");
let digestStatusRequest = 0;

function showDigestStatus(job) {
  const state = { ok: "已完成", empty: "已完成，当天没有论文", running: "正在生成", pending: "尚未生成", failed: "生成失败" };
  const details = [state[job.status]];
  if (job.attempted_at) details.push(`最近尝试 ${new Date(job.attempted_at).toLocaleTimeString()}`);
  if (job.error) details.push(job.error);
  digestJobStatus.textContent = details.filter(Boolean).join(" · ");
}

async function loadDigestStatus() {
  const request = ++digestStatusRequest;
  const query = digestDate.value ? `?date=${encodeURIComponent(digestDate.value)}` : "";
  try {
    const job = await modelRequest(`/api/v1/digests/status${query}`);
    if (request !== digestStatusRequest) return;
    if (!digestDate.value) digestDate.value = job.date;
    showDigestStatus(job);
  } catch (err) {
    if (request === digestStatusRequest) digestJobStatus.textContent = err.message;
  }
}

btnDigest.addEventListener("click", () => {
  digestDialog.showModal();
  loadDigestStatus();
});
document.getElementById("digestDialogClose").addEventListener("click", () => digestDialog.close());
digestDate.addEventListener("change", loadDigestStatus);
digestRun.addEventListener("click", async () => {
  if (digestRun.disabled) return;
  digestStatusRequest++;
  digestRun.disabled = true;
  digestDate.disabled = true;
  digestJobStatus.textContent = "正在处理日报…";
  try {
    const data = await modelRequest("/api/v1/digests/run", "POST", { date: digestDate.value || null });
    showDigestStatus(data.job);
    if (data.message) appendMessageElement(data.message);
  } catch (err) {
    digestJobStatus.textContent = err.message;
  } finally {
    digestRun.disabled = false;
    digestDate.disabled = false;
  }
});

btnClear.addEventListener("click", async () => {
  const response = await fetch("/api/v1/session/clear", { method: "POST" });
  if (!response.ok) return setStatus("对话处理中，请稍后再清空。", true);
  setStatus("");
  await loadMessages();
});

const settingsTabs = [...settingsModal.querySelectorAll('[role="tab"]')];

function showSettingsTab(selectedTab) {
  for (const tab of settingsTabs) {
    const active = tab === selectedTab;
    tab.setAttribute("aria-selected", String(active));
    tab.tabIndex = active ? 0 : -1;
    document.getElementById(tab.getAttribute("aria-controls")).hidden = !active;
  }
  settingsModal.querySelector(".modal-body").scrollTop = 0;
}

for (const [index, tab] of settingsTabs.entries()) {
  tab.addEventListener("click", () => showSettingsTab(tab));
  tab.addEventListener("keydown", (event) => {
    const keys = {
      ArrowLeft: index - 1, ArrowUp: index - 1,
      ArrowRight: index + 1, ArrowDown: index + 1,
      Home: 0, End: settingsTabs.length - 1,
    };
    if (!Object.hasOwn(keys, event.key)) return;
    event.preventDefault();
    const next = settingsTabs[(keys[event.key] + settingsTabs.length) % settingsTabs.length];
    showSettingsTab(next);
    next.focus();
  });
}

const memoryFields = {
  focus_topics: document.getElementById("cfgFocusTopics"),
  excluded_topics: document.getElementById("cfgExcludedTopics"),
  reading_notes: document.getElementById("cfgReadingNotes"),
  download_directory: document.getElementById("cfgDownloadDirectory"),
  discussion_files_enabled: document.getElementById("cfgDiscussionFiles"),
};
const memoryStatus = document.getElementById("memoryStatus");
let memorySnapshot = {};

function fillReaderPreferences(preferences = {}) {
  memorySnapshot = {};
  for (const [key, field] of Object.entries(memoryFields)) {
    const value = preferences[key];
    if (field.type === "checkbox") {
      field.checked = Boolean(value);
      memorySnapshot[key] = field.checked;
      continue;
    }
    field.value = Array.isArray(value) ? value.join("\n") : (value || "");
    memorySnapshot[key] = field.value;
  }
}

document.getElementById("btnSaveMemory").addEventListener("click", async () => {
  const changes = {};
  for (const [key, field] of Object.entries(memoryFields)) {
    if (field.type === "checkbox") {
      if (field.checked !== memorySnapshot[key]) changes[key] = field.checked;
      continue;
    }
    if (field.value === memorySnapshot[key]) continue;
    changes[key] = key === "download_directory"
      ? field.value.trim()
      : field.value.split("\n").map((line) => line.trim()).filter(Boolean);
  }
  if (!Object.keys(changes).length) {
    memoryStatus.textContent = "没有需要保存的修改。";
    return;
  }
  if (Object.hasOwn(changes, "download_directory") && !canClosePreview()) return;
  try {
    const config = await modelRequest("/api/v1/config", "PATCH", { reader_preferences: changes });
    if (Object.hasOwn(changes, "download_directory")) closeLibraryDocument();
    fillReaderPreferences(config.reader_preferences);
    memoryStatus.textContent = "长期记忆已保存。";
    refreshLibrary();
  } catch (error) {
    memoryStatus.textContent = `保存失败：${error.message}`;
  }
});

btnSettings.addEventListener("click", async () => {
  if (settingsModal.open || btnSettings.disabled) return;
  btnSettings.disabled = true;
  try {
    const [cfg, models] = await Promise.all([modelRequest("/api/v1/config", "GET"), loadModels(true)]);
    fillReaderPreferences(cfg.reader_preferences);
    memoryStatus.textContent = "";
    fillSystemSettings(cfg);
    fillModelSettings(models, models.active_model);
    roleStatus.textContent = "";
    document.getElementById("systemStatus").textContent = "";
    showSettingsTab(settingsTabs[0]);
    settingsModal.showModal();
    settingsTabs[0].focus();
  } catch (error) {
    window.alert(`无法加载设置：${error.message}`);
  } finally {
    btnSettings.disabled = false;
  }
});

document.getElementById("btnCloseModal").addEventListener("click", () => settingsModal.close());
settingsModal.addEventListener("close", () => btnSettings.focus());

document.getElementById("btnSaveModel").addEventListener("click", async () => {
  const profile = {
    profile_id: profileSelect.value,
    label: document.getElementById("cfgModelLabel").value.trim(),
    model: document.getElementById("cfgModelName").value.trim(),
    base_url: document.getElementById("cfgModelBaseUrl").value.trim(),
    context_window: document.getElementById("cfgModelContext").valueAsNumber,
    api_key: document.getElementById("cfgModelApiKey").value.trim(),
  };
  if (!profile.label || !profile.model || !profile.base_url ||
      !Number.isInteger(profile.context_window) || profile.context_window < 32768) {
    profileStatus.textContent = "请填写 Base URL、平台模型、别名，上下文窗口至少为 32,768 tokens。";
    return;
  }
  const pendingRoles = { digest_model: digestSelect.value, active_model: languageSelect.value, vision_model: visionSelect.value };
  try {
    const saved = await modelRequest("/api/v1/models/connections", "POST", profile);
    fillModelSettings(await loadModels(true), saved.id);
    languageSelect.value = pendingRoles.active_model;
    visionSelect.value = pendingRoles.vision_model;
    showVisionBudget();
    digestSelect.value = pendingRoles.digest_model;
    profileStatus.textContent = "连接已保存，可在「模型分工」中选择。";
  } catch (error) {
    profileStatus.textContent = `保存失败：${error.message}`;
  }
});

document.getElementById("btnSaveModelRoles").addEventListener("click", async () => {
  try {
    await modelRequest("/api/v1/models/roles", "PUT", {
      active_model: languageSelect.value,
      digest_model: digestSelect.value,
      vision_model: visionSelect.value,
    });
    const profileId = profileSelect.value;
    const models = await loadModels(true);
    fillModelProfiles(profileId);
    fillModelRoles(models);
    roleStatus.textContent = "模型分工已保存。";
  } catch (error) {
    roleStatus.textContent = `保存失败：${error.message}`;
  }
});

document.getElementById("btnRefreshModelRoles").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const language = languageSelect.value;
  const vision = visionSelect.value;
  const digest = digestSelect.value;
  button.disabled = true;
  try {
    const data = await loadModels(true);
    fillModelRoles(data);
    if ([...languageSelect.options].some((option) => option.value === language)) languageSelect.value = language;
    if ([...digestSelect.options].some(option => option.value === digest)) digestSelect.value = digest;
    if ([...visionSelect.options].some((option) => option.value === vision)) visionSelect.value = vision;
    showVisionBudget();
    const count = Object.keys(studioModels).length;
    roleStatus.textContent = `Ollama 发现 ${data.discovered_ollama.length} 个模型。` +
      (data.lmstudio_error || `LM Studio 发现 ${count} 个生成模型。`);
  } catch (error) {
    roleStatus.textContent = `刷新失败：${error.message}`;
  } finally {
    button.disabled = false;
  }
});

const generationModel = document.getElementById("generationModel");
const generationStatus = document.getElementById("generationStatus");
const generationFields = {
  context_window: document.getElementById("generationContext"),
  max_tokens: document.getElementById("generationTokens"),
  temperature: document.getElementById("generationTemperature"),
  timeout_seconds: document.getElementById("generationTimeout"),
};

function showGeneration() {
  const profile = cachedModels.find(m => m.id === generationModel.value);
  if (!profile) return;
  generationFields.max_tokens.max = profile.context_window - 1;
  for (const [key, field] of Object.entries(generationFields)) field.value = profile[key];
  generationStatus.textContent = "";
}

generationFields.context_window.addEventListener("input", () => {
  generationFields.max_tokens.max = generationFields.context_window.valueAsNumber - 1;
});
generationModel.addEventListener("change", showGeneration);
document.getElementById("saveGeneration").addEventListener("click", async () => {
  const profile = cachedModels.find(m => m.id === generationModel.value);
  if (!profile) return;
  if (!(generationFields.context_window.valueAsNumber >= 32768) ||
      !(generationFields.max_tokens.valueAsNumber >= 8192)) {
    generationStatus.textContent = "未保存。上下文窗口至少为 32,768 tokens，最大输出至少为 8,192 tokens。";
    return;
  }
  const values = {};
  for (const [key, field] of Object.entries(generationFields)) {
    if (!field.reportValidity()) return;
    values[key] = field.valueAsNumber;
  }
  try {
    const saved = await modelRequest(`/api/v1/models/${encodeURIComponent(profile.id)}/generation`, "PUT", values);
    Object.assign(profile, saved);
    showVisionBudget();
    if (profileSelect.value === profile.id) document.getElementById("cfgModelContext").value = profile.context_window;
    generationStatus.textContent = "模型参数已保存。";
  } catch (error) {
    generationStatus.textContent = `保存失败：${error.message}`;
  }
});

const systemFields = document.querySelectorAll("#panelSystem [data-setting]");
const systemStatus = document.getElementById("systemStatus");

function fillSystemSettings(config) {
  for (const field of systemFields) {
    const [group, key] = field.dataset.setting.split(".");
    const value = key === "enable_ocr" && config[group][key] === "true" ? "auto" : config[group][key];
    if (field.type === "checkbox") field.checked = value;
    else if (key === "preserve_turns") field.value = Math.min(value, 3);
    else field.value = value;
  }
}

document.getElementById("btnResetSystem").addEventListener("click", async () => {
  try {
    fillSystemSettings(await modelRequest("/api/v1/config/defaults", "GET"));
    systemStatus.textContent = "已填入系统默认值，点击保存后生效。";
  } catch (error) {
    systemStatus.textContent = error.message;
  }
});

document.getElementById("btnSaveSystem").addEventListener("click", async () => {
  const patch = {};
  for (const field of systemFields) {
    if (!field.checkValidity() || (field.required && !field.value.trim())) {
      const section = field.closest("details");
      if (section) section.open = true;
      field.focus();
      field.reportValidity();
      systemStatus.textContent = "请检查输入值。";
      return;
    }
    const [group, key] = field.dataset.setting.split(".");
    patch[group] ??= {};
    patch[group][key] = field.type === "checkbox" ? field.checked
      : field.type === "number" ? field.valueAsNumber : field.value.trim();
  }
  try {
    fillSystemSettings(await modelRequest("/api/v1/config", "PATCH", patch));
    systemStatus.textContent = "系统设置已保存。";
  } catch (error) {
    systemStatus.textContent = `保存失败：${error.message}`;
  }
});

// Listen for in-app 21:30 scheduled digests while GUI is open
const evtSource = new EventSource("/api/v1/events");
evtSource.addEventListener("digest_pushed", (event) => {
  appendMessageElement(JSON.parse(event.data));
  if (digestDialog.open) loadDigestStatus();
});

document.getElementById("settingsModal").addEventListener("close", () => {
  if (!activeChat) loadMessages({locate: false});
});
loadMessages();
loadModels();
