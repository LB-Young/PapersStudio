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

const profileSelect = document.getElementById("cfgModelProfile");
const languageSelect = document.getElementById("cfgLanguageModel");
const visionSelect = document.getElementById("cfgVisionModel");
const profileStatus = document.getElementById("modelProfileStatus");
const roleStatus = document.getElementById("modelRoleStatus");

function modelOptions() {
  return cachedModels.map((m) => new Option(
    `${m.label} (${m.model})${m.has_key ? "" : " [未配Key]"}`, m.id
  ));
}

function editModelProfile() {
  const profile = cachedModels.find((m) => m.id === profileSelect.value);
  document.getElementById("cfgModelLabel").value = profile?.label || "";
  document.getElementById("cfgModelName").value = profile?.model || "";
  document.getElementById("cfgModelBaseUrl").value = profile?.base_url || "";
  document.getElementById("cfgModelContext").value = profile?.context_window || 64000;
  document.getElementById("cfgModelApiKey").value = "";
  profileStatus.textContent = profile && !profile.has_key ? "此连接缺少 API Key。" : "";
}

profileSelect.addEventListener("change", editModelProfile);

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

function roleOptions(data, current, { vision = false } = {}) {
  const capabilities = data.ollama_capabilities || {};
  const server = (url) => url.replace(/\/+$/, "").replace(/\/chat\/completions$/, "").replace(/\/v1$/, "");
  const sameServer = (m) => m.provider === "ollama" && server(m.base_url) === server(data.ollama_base_url);
  const names = Object.keys(capabilities).sort().filter((name) => {
    const abilities = capabilities[name];
    const supportsLanguage = abilities.includes("completion") && abilities.includes("tools");
    return supportsLanguage || (vision && abilities.includes("vision"));
  });
  const configured = cachedModels.filter((m) =>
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
  return names.length ? [...options, installed] : options;
}

function fillModelProfiles(profileId) {
  const remote = cachedModels.filter((m) => m.provider !== "ollama");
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
  languageSelect.replaceChildren(...roleOptions(data, modelSelect.value));
  languageSelect.value = modelSelect.value;
  visionSelect.replaceChildren(new Option("未配置", ""), ...roleOptions(data, data.vision_model, { vision: true }));
  visionSelect.value = cachedModels.some((m) => m.id === data.vision_model) ? data.vision_model : "";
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

btnSettings.addEventListener("click", async () => {
  if (settingsModal.open || btnSettings.disabled) return;
  btnSettings.disabled = true;
  try {
    const [cfg, models] = await Promise.all([modelRequest("/api/v1/config", "GET"), loadModels(true)]);
    document.getElementById("cfgProxy").value = cfg.network.proxy_url || "";
    document.getElementById("cfgDailyTime").value = cfg.schedule.daily_time || "21:30";
    document.getElementById("scheduleTimezone").textContent = cfg.schedule.timezone || "Asia/Shanghai";
    document.getElementById("cfgParserEngine").value = cfg.parser.engine || "paddle";
    document.getElementById("cfgScheduleEnabled").checked = Boolean(cfg.schedule.enabled);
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
      !Number.isInteger(profile.context_window) || profile.context_window < 512) {
    profileStatus.textContent = "请填写 Base URL、平台模型、别名和有效的上下文长度。";
    return;
  }
  const pendingRoles = { active_model: languageSelect.value, vision_model: visionSelect.value };
  try {
    const saved = await modelRequest("/api/v1/models/connections", "POST", profile);
    fillModelSettings(await loadModels(true), saved.id);
    languageSelect.value = pendingRoles.active_model;
    visionSelect.value = pendingRoles.vision_model;
    profileStatus.textContent = "连接已保存，可在「模型分工」中选择。";
  } catch (error) {
    profileStatus.textContent = `保存失败：${error.message}`;
  }
});

document.getElementById("btnSaveModelRoles").addEventListener("click", async () => {
  try {
    await modelRequest("/api/v1/models/roles", "PUT", {
      active_model: languageSelect.value,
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
  button.disabled = true;
  try {
    const data = await loadModels(true);
    fillModelRoles(data);
    if ([...languageSelect.options].some((option) => option.value === language)) languageSelect.value = language;
    if ([...visionSelect.options].some((option) => option.value === vision)) visionSelect.value = vision;
    const available = Object.values(data.ollama_capabilities).filter((caps) => caps.includes("vision")).length;
    roleStatus.textContent = available ? `发现 ${available} 个 Ollama 视觉模型。` : "未发现 Ollama 视觉模型，请确认模型已安装并更新 Ollama。";
  } catch (error) {
    roleStatus.textContent = `刷新失败：${error.message}`;
  } finally {
    button.disabled = false;
  }
});

document.getElementById("btnSaveSystem").addEventListener("click", async () => {
  const status = document.getElementById("systemStatus");
  try {
    await modelRequest("/api/v1/config", "PATCH", {
      network: { proxy_url: document.getElementById("cfgProxy").value.trim() },
      schedule: {
        daily_time: document.getElementById("cfgDailyTime").value.trim(),
        enabled: document.getElementById("cfgScheduleEnabled").checked,
      },
      parser: { engine: document.getElementById("cfgParserEngine").value },
    });
    status.textContent = "系统设置已保存。";
  } catch (error) {
    status.textContent = `保存失败：${error.message}`;
  }
});

// Listen for in-app 21:30 scheduled digests while GUI is open
const evtSource = new EventSource("/api/v1/events");
evtSource.addEventListener("digest_pushed", () => {
  loadMessages();
});

loadMessages();
loadModels();
