"use strict";

const state = {
  apiKey: sessionStorage.getItem("binance-chat-api-key") || "",
  status: null,
  chats: [],
  currentChat: null,
  messages: new Map(),
  cookieFileText: "",
  eventsAbort: null,
  eventsRetry: null,
  readPending: new Set(),
  toastTimer: null,
};

const el = Object.fromEntries(
  [
    "active-avatar",
    "active-meta",
    "active-name",
    "api-key",
    "api-key-form",
    "apply-api-key",
    "chat-count",
    "chat-list",
    "chat-search",
    "close-settings",
    "composer",
    "cookie-content",
    "cookie-file",
    "credential-message",
    "credential-notice",
    "empty-state",
    "file-label",
    "import-cookie",
    "import-progress",
    "live-badge",
    "message-input",
    "messages",
    "notice-import",
    "open-settings",
    "retry-client",
    "send-message",
    "settings-error",
    "settings-modal",
    "status-detail",
    "status-dot",
    "status-label",
    "toast",
  ].map((id) => [id, document.getElementById(id)]),
);

class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

function authHeaders(extra = {}) {
  const headers = new Headers(extra);
  if (state.apiKey) headers.set("X-API-Key", state.apiKey);
  return headers;
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: authHeaders(options.headers || {}),
  });
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    try {
      const payload = await response.json();
      message = payload.detail || message;
    } catch (_) {
      // Keep the status line when the server did not return JSON.
    }
    throw new ApiError(response.status, message);
  }
  if (response.status === 204) return null;
  return response.json();
}

function showToast(message, timeout = 3200) {
  window.clearTimeout(state.toastTimer);
  el.toast.textContent = message;
  el.toast.hidden = false;
  state.toastTimer = window.setTimeout(() => {
    el.toast.hidden = true;
  }, timeout);
}

function showSettings(error = "") {
  el["api-key"].value = state.apiKey;
  setSettingsError(error);
  el["settings-modal"].hidden = false;
}

function closeSettings() {
  if (credentialRequired()) return;
  el["settings-modal"].hidden = true;
}

function setSettingsError(message = "") {
  el["settings-error"].textContent = message;
  el["settings-error"].hidden = !message;
}

function credentialRequired() {
  return !state.status || ["NO_SESSION", "SESSION_EXPIRED"].includes(state.status.state);
}

function statusPresentation(status) {
  const key = status?.state || "UNKNOWN";
  const labels = {
    CONNECTED: ["已连接", "WebSocket 正常", "connected"],
    CONNECTING: ["正在连接", "正在建立 WebSocket", "pending"],
    DISCONNECTED: ["已加载凭证", "等待连接", "pending"],
    RECONNECTING: ["正在重连", `第 ${status?.reconnect_attempts || 1} 次尝试`, "pending"],
    NO_SESSION: ["需要 Cookie", "尚未建立 Binance 登录态", "error"],
    SESSION_EXPIRED: ["Cookie 已过期", "请重新导出并上传", "error"],
    RATE_LIMITED: ["请求受限", "稍后会自动重试", "pending"],
    ERROR: ["连接异常", status?.last_error || "请检查服务日志", "error"],
    STOPPED: ["客户端已停止", "点击重试重新启动", "error"],
    UNKNOWN: ["服务不可用", "无法读取状态", "error"],
  };
  return labels[key] || [key, status?.last_error || "", "pending"];
}

function renderStatus() {
  const [label, fallback, css] = statusPresentation(state.status);
  el["status-label"].textContent = label;
  el["status-detail"].textContent = state.status?.last_error || fallback;
  el["status-dot"].className = `status-dot ${css}`;
  const connected = Boolean(state.status?.connected);
  el["live-badge"].classList.toggle("active", connected);
  el["credential-notice"].hidden = !credentialRequired();
  if (credentialRequired()) {
    el["credential-message"].textContent =
      state.status?.last_error || "上传浏览器导出的 Netscape cookies.txt 后自动恢复连接。";
  }
  const canSend = connected && Boolean(state.currentChat);
  el["message-input"].disabled = !canSend;
  el["send-message"].disabled = !canSend;
  el["message-input"].placeholder = canSend ? "在此输入消息，Enter 发送" : "连接并选择会话后输入消息";
}

async function refreshStatus({ prompt = true } = {}) {
  try {
    state.status = await api("/v1/status");
    renderStatus();
    if (credentialRequired() && prompt) showSettings(state.status.last_error || "需要录入 Cookie");
    return state.status;
  } catch (error) {
    state.status = null;
    renderStatus();
    if (error.status === 401) {
      if (prompt) showSettings("API Key 不正确，请填写 .env 中配置的值");
      return null;
    }
    if (prompt) showSettings(`无法连接本地 API：${error.message}`);
    return null;
  }
}

function chatId(chat) {
  return String(chat.sessionId || chat.session_id || chat.chatId || "");
}

function chatName(chat) {
  const detail = chat.userDetailVo || chat.userDetail || {};
  return String(
    chat.sessionName || detail.nickName || detail.nickname || chat.nickName || chatId(chat) || "未命名会话",
  );
}

function chatType(chat) {
  return String(chat.sessionType || chat.session_type || "PRIVATE").toUpperCase() === "GROUP"
    ? "GROUP"
    : "PRIVATE";
}

function unreadCount(chat) {
  const count = Number(chat?.unreadMessageCount ?? chat?.unread_count ?? 0);
  return Number.isFinite(count) && count > 0 ? Math.floor(count) : 0;
}

function setUnreadCount(chat, count) {
  chat.unreadMessageCount = Math.max(0, Number(count) || 0);
  if (Object.hasOwn(chat, "unread_count")) chat.unread_count = chat.unreadMessageCount;
}

function chatPreview(chat) {
  const last = chat.lastMessage || chat.lastMsg || {};
  const value =
    chat.lastMessageContent || chat.lastMsgContent || last.content || last.message || chat.content || "暂无消息";
  return renderContent(value);
}

function rawTimestamp(item) {
  const value =
    item.timestamp || item.time || item.createTime || item.updateTime || item.lastMessageTime || item.lastMsgTime || 0;
  const number = Number(value);
  if (!Number.isFinite(number) || number <= 0) return 0;
  return number < 1e12 ? number * 1000 : number;
}

function formatListTime(item) {
  const timestamp = rawTimestamp(item);
  if (!timestamp) return "";
  const date = new Date(timestamp);
  const now = new Date();
  if (date.toDateString() === now.toDateString()) {
    return date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
  }
  return date.toLocaleDateString("zh-CN", { month: "2-digit", day: "2-digit" });
}

function initials(name) {
  return Array.from(name.trim()).slice(0, 2).join("").toUpperCase() || "BN";
}

function renderChats() {
  const query = el["chat-search"].value.trim().toLocaleLowerCase();
  const visible = state.chats.filter((chat) => chatName(chat).toLocaleLowerCase().includes(query));
  el["chat-count"].textContent = String(visible.length);
  el["chat-list"].replaceChildren();
  if (!visible.length) {
    const placeholder = document.createElement("div");
    placeholder.className = "list-placeholder";
    placeholder.textContent = state.chats.length ? "没有匹配的会话" : "连接后将在这里显示聊天列表";
    el["chat-list"].append(placeholder);
    return;
  }
  for (const chat of visible) {
    const id = chatId(chat);
    if (!id) continue;
    const button = document.createElement("button");
    button.type = "button";
    button.className = `chat-item${chatId(state.currentChat || {}) === id ? " active" : ""}`;
    button.setAttribute("role", "option");
    button.setAttribute("aria-selected", String(chatId(state.currentChat || {}) === id));

    const avatar = document.createElement("span");
    avatar.className = "avatar";
    avatar.textContent = initials(chatName(chat));

    const copy = document.createElement("span");
    copy.className = "chat-copy";
    const name = document.createElement("span");
    name.className = "chat-name";
    name.textContent = chatName(chat);
    const preview = document.createElement("span");
    preview.className = "chat-preview";
    preview.textContent = chatPreview(chat);
    copy.append(name, preview);

    const meta = document.createElement("span");
    meta.className = "chat-meta";
    const time = document.createElement("span");
    time.className = "chat-time";
    time.textContent = formatListTime(chat);
    meta.append(time);
    const unread = unreadCount(chat);
    if (unread > 0) {
      const badge = document.createElement("span");
      badge.className = "unread-badge";
      badge.textContent = unread > 99 ? "99+" : String(unread);
      badge.setAttribute("aria-label", `${unread} 条未读消息`);
      meta.append(badge);
    }
    button.append(avatar, copy, meta);
    button.addEventListener("click", () => selectChat(chat));
    el["chat-list"].append(button);
  }
}

async function loadChats() {
  if (!state.status || credentialRequired()) return;
  try {
    const payload = await api("/v1/chats?rows=100");
    state.chats = Array.isArray(payload.chats) ? payload.chats : [];
    renderChats();
  } catch (error) {
    if (error.status === 401) showSettings("API Key 已失效或不正确");
    else showToast(`读取会话失败：${error.message}`);
  }
}

async function selectChat(chat) {
  state.currentChat = chat;
  state.messages.clear();
  renderChats();
  el["active-name"].textContent = chatName(chat);
  el["active-meta"].textContent = `${chatType(chat)} · ${chatId(chat)}`;
  el["active-avatar"].textContent = initials(chatName(chat));
  renderStatus();
  renderMessages();
  try {
    const params = new URLSearchParams({ rows: "100", direction: "down", session_type: chatType(chat) });
    const payload = await api(
      `/v1/chats/${encodeURIComponent(chatId(chat))}/messages?${params.toString()}`,
    );
    for (const message of payload.messages || []) upsertMessage(message);
    renderMessages(true);
    await markChatRead(chat);
  } catch (error) {
    showToast(`读取历史失败：${error.message}`);
  }
}

async function markChatRead(chat, { quiet = false } = {}) {
  const sessionId = chatId(chat);
  if (!sessionId || unreadCount(chat) === 0 || state.readPending.has(sessionId)) return;
  state.readPending.add(sessionId);
  try {
    await api(`/v1/chats/${encodeURIComponent(sessionId)}/read`, { method: "POST" });
    setUnreadCount(chat, 0);
    renderChats();
  } catch (error) {
    if (!quiet) showToast(`标记已读失败：${error.message}`);
  } finally {
    state.readPending.delete(sessionId);
  }
}

function renderContent(value) {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value;
  try {
    return JSON.stringify(value, null, 2);
  } catch (_) {
    return String(value);
  }
}

function messageContent(message) {
  return renderContent(message.content ?? message.message ?? message.text ?? message.body ?? "");
}

function messageKey(message) {
  return String(
    message.msgId || message.messageId || message.localId || message.uuid ||
      `${rawTimestamp(message)}:${message.self}:${messageContent(message)}`,
  );
}

function isSelfMessage(message) {
  if (typeof message.self === "boolean") return message.self;
  const sender = message.senderUid || message.fromUid || message.userId;
  return sender !== undefined && state.status?.uid !== undefined && String(sender) === String(state.status.uid);
}

function upsertMessage(message) {
  if (!message || typeof message !== "object") return;
  state.messages.set(messageKey(message), message);
}

function formatMessageTime(message) {
  const timestamp = rawTimestamp(message);
  if (!timestamp) return "";
  return new Date(timestamp).toLocaleTimeString("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

function formatDay(timestamp) {
  return new Date(timestamp).toLocaleDateString("zh-CN", {
    month: "long",
    day: "numeric",
    weekday: "short",
  });
}

function renderMessages(scrollToBottom = false) {
  el.messages.replaceChildren();
  if (!state.currentChat) {
    el.messages.append(el["empty-state"]);
    return;
  }
  const messages = Array.from(state.messages.values()).sort(
    (left, right) => rawTimestamp(left) - rawTimestamp(right),
  );
  if (!messages.length) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = "这个会话暂时没有可显示的消息";
    el.messages.append(empty);
    return;
  }
  let previousDay = "";
  for (const message of messages) {
    const timestamp = rawTimestamp(message);
    const day = timestamp ? new Date(timestamp).toDateString() : "";
    if (day && day !== previousDay) {
      const divider = document.createElement("div");
      divider.className = "day-divider";
      divider.textContent = formatDay(timestamp);
      el.messages.append(divider);
      previousDay = day;
    }
    const row = document.createElement("article");
    row.className = `message-row${isSelfMessage(message) ? " self" : ""}`;
    const bubble = document.createElement("div");
    bubble.className = "message-bubble";
    bubble.textContent = messageContent(message) || `[${message.msgType || "事件"}]`;
    const meta = document.createElement("div");
    meta.className = "message-meta";
    const statusText = isSelfMessage(message) && message.__pending ? " · 发送中" : "";
    meta.textContent = `${formatMessageTime(message)}${statusText}`;
    row.append(bubble, meta);
    el.messages.append(row);
  }
  if (scrollToBottom) requestAnimationFrame(() => el.messages.scrollTo({ top: el.messages.scrollHeight }));
}

function eventSessionId(event) {
  return String(event.sessionId || event.session_id || "");
}

function handleEvent(event) {
  if (!event || typeof event !== "object") return;
  const sessionId = eventSessionId(event);
  const incomingText = event.msgType === "U_TEXT" && event.self === false;
  if (event.msgType === "U_TEXT" && sessionId) {
    const chat =
      state.chats.find((item) => chatId(item) === sessionId) ||
      (state.currentChat && chatId(state.currentChat) === sessionId ? state.currentChat : null);
    if (chat) {
      chat.lastMessageContent = messageContent(event);
      chat.lastMessageTime = rawTimestamp(event);
      if (incomingText) setUnreadCount(chat, unreadCount(chat) + 1);
      renderChats();
    } else if (incomingText) {
      void loadChats();
    }
  }
  if (state.currentChat && sessionId === chatId(state.currentChat)) {
    upsertMessage(event);
    renderMessages(true);
    if (incomingText) void markChatRead(state.currentChat, { quiet: true });
  }
}

function stopEventStream() {
  window.clearTimeout(state.eventsRetry);
  if (state.eventsAbort) state.eventsAbort.abort();
  state.eventsAbort = null;
  el["live-badge"].classList.remove("active");
}

async function connectEventStream() {
  stopEventStream();
  if (!state.status?.connected) return;
  const controller = new AbortController();
  state.eventsAbort = controller;
  try {
    const response = await fetch("/v1/events", {
      headers: authHeaders({ Accept: "text/event-stream" }),
      signal: controller.signal,
    });
    if (!response.ok || !response.body) {
      throw new ApiError(response.status, `事件流连接失败 (${response.status})`);
    }
    el["live-badge"].classList.add("active");
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true }).replaceAll("\r\n", "\n");
      let boundary = buffer.indexOf("\n\n");
      while (boundary >= 0) {
        const block = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        const data = block
          .split("\n")
          .filter((line) => line.startsWith("data:"))
          .map((line) => line.slice(5).trimStart())
          .join("\n");
        if (data) {
          try {
            handleEvent(JSON.parse(data));
          } catch (_) {
            // Ignore a malformed private-protocol event and keep the stream alive.
          }
        }
        boundary = buffer.indexOf("\n\n");
      }
    }
  } catch (error) {
    if (error.name !== "AbortError") {
      el["live-badge"].classList.remove("active");
      void loadChats();
    }
  } finally {
    if (state.eventsAbort === controller && !controller.signal.aborted) {
      state.eventsRetry = window.setTimeout(connectEventStream, 3000);
    }
  }
}

async function restartClient() {
  el["retry-client"].disabled = true;
  try {
    state.status = await api("/v1/client/restart", { method: "POST" });
    renderStatus();
    if (credentialRequired()) showSettings(state.status.last_error || "需要重新上传 Cookie");
    else {
      await waitForConnection();
      await loadChats();
      connectEventStream();
    }
  } catch (error) {
    if (error.status === 401) showSettings("API Key 不正确");
    else showToast(`重启失败：${error.message}`);
  } finally {
    el["retry-client"].disabled = false;
  }
}

async function waitForConnection() {
  for (let attempt = 0; attempt < 12; attempt += 1) {
    const current = await refreshStatus({ prompt: false });
    if (!current || current.connected || credentialRequired() || current.state === "ERROR") return current;
    await new Promise((resolve) => window.setTimeout(resolve, 1000));
  }
  return state.status;
}

async function applyApiKey() {
  state.apiKey = el["api-key"].value.trim();
  if (state.apiKey) sessionStorage.setItem("binance-chat-api-key", state.apiKey);
  else sessionStorage.removeItem("binance-chat-api-key");
  setSettingsError();
  const current = await refreshStatus({ prompt: false });
  if (!current) {
    setSettingsError("API Key 不正确，或本地服务无法访问");
    return;
  }
  showToast("API Key 已应用到当前标签页");
  if (!credentialRequired()) {
    el["settings-modal"].hidden = true;
    await loadChats();
    connectEventStream();
  }
}

async function readCookieFile() {
  const file = el["cookie-file"].files?.[0];
  state.cookieFileText = "";
  if (!file) {
    el["file-label"].textContent = "Netscape 格式，最大 10 MiB";
    return;
  }
  if (file.size > 10 * 1024 * 1024) {
    setSettingsError("Cookie 文件不能超过 10 MiB");
    el["cookie-file"].value = "";
    return;
  }
  state.cookieFileText = await file.text();
  el["file-label"].textContent = `${file.name} · ${(file.size / 1024).toFixed(1)} KiB`;
  setSettingsError();
}

async function importCookies() {
  const text = el["cookie-content"].value.trim() || state.cookieFileText;
  if (!text.trim()) {
    setSettingsError("请选择 cookies.txt，或粘贴完整文件内容");
    return;
  }
  el["import-cookie"].disabled = true;
  el["apply-api-key"].disabled = true;
  el["import-progress"].textContent = "正在校验 Cookie 并生成会话指纹，可能需要约一分钟…";
  setSettingsError();
  try {
    const payload = await api("/v1/session/cookies", {
      method: "PUT",
      headers: { "Content-Type": "text/plain;charset=utf-8" },
      body: text,
    });
    state.status = payload.status;
    renderStatus();
    el["cookie-content"].value = "";
    el["cookie-file"].value = "";
    state.cookieFileText = "";
    el["file-label"].textContent = "Netscape 格式，最大 10 MiB";
    if (credentialRequired()) {
      setSettingsError(state.status.last_error || "Cookie 无法通过 Binance 验证，请重新导出");
      return;
    }
    await waitForConnection();
    if (!state.status?.connected) {
      setSettingsError(state.status?.last_error || "Cookie 已保存，但 WebSocket 尚未连接，请稍后重试");
      return;
    }
    el["settings-modal"].hidden = true;
    showToast(`已保存 ${payload.cookie_count} 个 Cookie，连接成功`);
    await loadChats();
    connectEventStream();
  } catch (error) {
    if (error.status === 401) setSettingsError("API Key 不正确");
    else setSettingsError(error.message);
  } finally {
    el["import-cookie"].disabled = false;
    el["apply-api-key"].disabled = false;
    el["import-progress"].textContent = "缺少或过期时可随时重新上传";
  }
}

async function sendMessage(event) {
  event.preventDefault();
  const text = el["message-input"].value.trim();
  if (!text || !state.currentChat || !state.status?.connected) return;
  el["send-message"].disabled = true;
  try {
    const result = await api("/v1/messages", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        session_id: chatId(state.currentChat),
        session_type: chatType(state.currentChat),
        text,
      }),
    });
    upsertMessage({
      msgType: "U_TEXT",
      content: text,
      localId: result.local_id,
      msgId: result.message_id,
      self: true,
      sessionId: result.session_id,
      sessionType: result.session_type,
      timestamp: result.timestamp,
    });
    el["message-input"].value = "";
    resizeComposer();
    renderMessages(true);
  } catch (error) {
    showToast(`发送失败：${error.message}`, 5200);
  } finally {
    el["send-message"].disabled = !state.status?.connected;
    el["message-input"].focus();
  }
}

function resizeComposer() {
  el["message-input"].style.height = "auto";
  el["message-input"].style.height = `${Math.min(el["message-input"].scrollHeight, 150)}px`;
}

async function initialize() {
  renderChats();
  renderStatus();
  const current = await refreshStatus();
  if (!current || credentialRequired()) return;
  await loadChats();
  connectEventStream();
}

el["open-settings"].addEventListener("click", () => showSettings());
el["notice-import"].addEventListener("click", () => showSettings());
el["close-settings"].addEventListener("click", closeSettings);
el["api-key-form"].addEventListener("submit", (event) => {
  event.preventDefault();
  applyApiKey();
});
el["import-cookie"].addEventListener("click", importCookies);
el["cookie-file"].addEventListener("change", readCookieFile);
el["retry-client"].addEventListener("click", restartClient);
el["chat-search"].addEventListener("input", renderChats);
el.composer.addEventListener("submit", sendMessage);
el["message-input"].addEventListener("input", resizeComposer);
el["message-input"].addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    el.composer.requestSubmit();
  }
});
el["settings-modal"].addEventListener("click", (event) => {
  if (event.target === el["settings-modal"]) closeSettings();
});
window.addEventListener("beforeunload", stopEventStream);

initialize();
