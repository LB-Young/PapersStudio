const timeline = document.getElementById("chatTimeline");
const emptyState = document.getElementById("emptyState");
const chatInput = document.getElementById("chatInput");
const btnSend = document.getElementById("btnSend");
const btnDigest = document.getElementById("btnDigest");
const btnClear = document.getElementById("btnClear");
const btnSettings = document.getElementById("btnSettings");
const modelSelect = document.getElementById("modelSelect");
const chkWebSearch = document.getElementById("chkWebSearch");
const statusBar = document.getElementById("statusBar");
const statusText = document.getElementById("statusText");
const settingsModal = document.getElementById("settingsModal");

let isBusy = false;
let cachedModels = [];

function escapeHtml(str) {
  return str
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

function renderMarkdown(md) {
  const lines = escapeHtml(md).split("\n");
  const out = [];
  let inList = false;

  for (const raw of lines) {
    let line = raw
      .replace(/!\[([^\]]*)\]\(([^)]+)\)/g, '<img class="paper-img" src="$2" alt="$1" />')
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/(^|[^"'])(https?:\/\/[^\s<]+)/g, '$1<a href="$2" target="_blank" rel="noopener">$2</a>');

    if (line.startsWith("### ")) {
      if (inList) { out.push("</ul>"); inList = false; }
      out.push(`<h3>${line.slice(4)}</h3>`);
    } else if (line.startsWith("## ")) {
      if (inList) { out.push("</ul>"); inList = false; }
      out.push(`<h2>${line.slice(3)}</h2>`);
    } else if (line.startsWith("- ")) {
      if (!inList) { out.push("<ul>"); inList = true; }
      out.push(`<li>${line.slice(2)}</li>`);
    } else if (line.trim() === "") {
      if (inList) { out.push("</ul>"); inList = false; }
    } else {
      if (inList) { out.push("</ul>"); inList = false; }
      out.push(`<p>${line}</p>`);
    }
  }
  if (inList) out.push("</ul>");
  return out.join("");
}

function setStatus(text) {
  if (!text) {
    statusBar.classList.add("hidden");
    return;
  }
  statusText.textContent = text;
  statusBar.classList.remove("hidden");
}

function appendMessageElement(msg) {
  emptyState.classList.add("hidden");
  const div = document.createElement("div");
  const kindClass = msg.kind && msg.kind !== "chat" ? ` msg-${msg.kind}` : "";
  div.className = `msg msg-${msg.role}${kindClass}`;

  const meta = document.createElement("div");
  meta.className = "msg-meta";
  const label = msg.role === "user" ? "我" : msg.kind === "digest" ? "每日论文推荐" : msg.kind === "supplement" ? "论文补漏" : "PapersStudio";
  const timeStr = msg.created_at ? msg.created_at.slice(11, 19) : "";
  meta.textContent = `${label}${timeStr ? " · " + timeStr : ""}`;

  const body = document.createElement("div");
  body.className = "msg-body";
  body.innerHTML = renderMarkdown(msg.content || "");

  div.appendChild(meta);
  div.appendChild(body);
  timeline.appendChild(div);
  timeline.scrollTop = timeline.scrollHeight;
  return body;
}

async function loadMessages() {
  const res = await fetch("/api/v1/session/messages");
  const data = await res.json();
  timeline.innerHTML = "";
  timeline.appendChild(emptyState);
  if (data.messages && data.messages.length > 0) {
    emptyState.classList.add("hidden");
    for (const m of data.messages) appendMessageElement(m);
  } else {
    emptyState.classList.remove("hidden");
  }
}

async function loadModels() {
  const res = await fetch("/api/v1/models");
  const data = await res.json();
  cachedModels = data.models || [];
  modelSelect.innerHTML = "";
  for (const m of cachedModels) {
    const opt = document.createElement("option");
    opt.value = m.id;
    const keyTag = m.has_key ? "" : " [未配Key]";
    opt.textContent = `${m.label} (${m.model})${keyTag}`;
    if (m.id === data.active_model) opt.selected = true;
    modelSelect.appendChild(opt);
  }
  const activeObj = cachedModels.find((m) => m.id === data.active_model) || cachedModels[0];
  if (activeObj) {
    document.getElementById("cfgModelId").value = activeObj.id || "";
    document.getElementById("cfgModelLabel").value = activeObj.label || "";
    document.getElementById("cfgModelProvider").value = activeObj.provider || "deepseek";
    document.getElementById("cfgModelName").value = activeObj.model || "";
    document.getElementById("cfgModelBaseUrl").value = activeObj.base_url || "";
    document.getElementById("cfgModelKeyEnv").value = activeObj.api_key_env || "";
    document.getElementById("cfgModelApiKey").value = "";
    const keyHint = document.getElementById("keyStatusHint");
    if (keyHint) {
      keyHint.textContent = activeObj.has_key
        ? `当前模型 (${activeObj.id}) 密钥状态：已配置 ✓`
        : `当前模型 (${activeObj.id}) 密钥状态：未配置 ✗（请在下方「API Key」填入真实密钥并保存）`;
    }
  }
  const hint = document.getElementById("ollamaHint");
  if (data.discovered_ollama && data.discovered_ollama.length > 0) {
    hint.textContent = `检测到本机 Ollama 模型：${data.discovered_ollama.join(", ")}`;
  } else {
    hint.textContent = "未检测到运行中的本机 Ollama（默认地址 http://127.0.0.1:11434/v1）。";
  }
}

modelSelect.addEventListener("change", async () => {
  await fetch("/api/v1/models/active", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ model_id: modelSelect.value }),
  });
});

async function sendMessage() {
  const text = chatInput.value.trim();
  if (!text || isBusy) return;
  isBusy = true;
  btnSend.disabled = true;
  chatInput.value = "";

  appendMessageElement({ role: "user", content: text, kind: "chat", created_at: new Date().toISOString() });
  const assistantBody = appendMessageElement({ role: "assistant", content: "...", kind: "chat", created_at: new Date().toISOString() });
  let buffer = "";

  try {
    const resp = await fetch("/api/v1/session/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message: text,
        use_web_search: chkWebSearch.checked,
        model_id: modelSelect.value,
      }),
    });

    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let pending = "";
    while (true) {
      const { value, done } = await reader.read();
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
        } else if (ev === "delta") {
          buffer += payload.text;
          assistantBody.innerHTML = renderMarkdown(buffer);
          timeline.scrollTop = timeline.scrollHeight;
        } else if (ev === "error") {
          assistantBody.innerHTML = renderMarkdown(payload.message);
        }
      }
    }
  } catch (err) {
    assistantBody.innerHTML = renderMarkdown(`⚠️ 请求失败：${err}`);
  } finally {
    setStatus("");
    isBusy = false;
    btnSend.disabled = false;
  }
}

btnSend.addEventListener("click", sendMessage);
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

btnDigest.addEventListener("click", async () => {
  if (isBusy) return;
  isBusy = true;
  btnDigest.disabled = true;
  setStatus("正在抓取今日 Hugging Face 论文并生成中文摘要...");
  try {
    const res = await fetch("/api/v1/digests/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    const data = await res.json();
    if (data.message) {
      appendMessageElement(data.message);
    }
  } catch (err) {
    appendMessageElement({ role: "assistant", content: `⚠️ 抓取失败：${err}`, kind: "error" });
  } finally {
    setStatus("");
    isBusy = false;
    btnDigest.disabled = false;
  }
});

btnClear.addEventListener("click", async () => {
  await fetch("/api/v1/session/clear", { method: "POST" });
  await loadMessages();
});

btnSettings.addEventListener("click", async () => {
  const res = await fetch("/api/v1/config");
  const cfg = await res.json();
  document.getElementById("cfgProxy").value = cfg.network.proxy_url || "";
  document.getElementById("cfgDailyTime").value = cfg.schedule.daily_time || "21:30";
  document.getElementById("cfgParserEngine").value = cfg.parser.engine || "paddle";
  document.getElementById("cfgScheduleEnabled").checked = Boolean(cfg.schedule.enabled);
  await loadModels();
  const visionSelect = document.getElementById("cfgVisionModel");
  visionSelect.replaceChildren(new Option("未配置（仍可提取表格文本）", ""));
  for (const model of cachedModels) {
    visionSelect.add(new Option(model.label, model.id));
  }
  visionSelect.value = cfg.vision_model || "";
  if (visionSelect.selectedIndex === -1) visionSelect.value = "";
  settingsModal.classList.remove("hidden");
});

document.getElementById("btnCloseModal").addEventListener("click", () => {
  settingsModal.classList.add("hidden");
});

document.getElementById("btnSaveModel").addEventListener("click", async () => {
  const profile = {
    id: document.getElementById("cfgModelId").value.trim(),
    label: document.getElementById("cfgModelLabel").value.trim() || document.getElementById("cfgModelId").value.trim(),
    provider: document.getElementById("cfgModelProvider").value,
    model: document.getElementById("cfgModelName").value.trim(),
    base_url: document.getElementById("cfgModelBaseUrl").value.trim(),
    api_key_env: document.getElementById("cfgModelKeyEnv").value.trim(),
    api_key: document.getElementById("cfgModelApiKey").value.trim(),
  };
  if (!profile.id || !profile.model || !profile.base_url) return;
  await fetch("/api/v1/models?set_active=true", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(profile),
  });
  await loadModels();
  settingsModal.classList.add("hidden");
});

document.getElementById("btnSaveSystem").addEventListener("click", async () => {
  await fetch("/api/v1/config", {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      vision_model: document.getElementById("cfgVisionModel").value,
      network: { proxy_url: document.getElementById("cfgProxy").value.trim() },
      schedule: {
        daily_time: document.getElementById("cfgDailyTime").value.trim(),
        enabled: document.getElementById("cfgScheduleEnabled").checked,
      },
      parser: { engine: document.getElementById("cfgParserEngine").value },
    }),
  });
  settingsModal.classList.add("hidden");
});

// Listen for in-app 21:30 scheduled digests while GUI is open
const evtSource = new EventSource("/api/v1/events");
evtSource.addEventListener("digest_pushed", () => {
  loadMessages();
});

loadMessages();
loadModels();
