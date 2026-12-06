import { icon, hydrateIcons } from "./icons.js";

/* ------------------------------------------------------------------ */
/* 基础工具                                                            */
/* ------------------------------------------------------------------ */

const $ = (id) => document.getElementById(id);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

const SPEEDS = [25, 50, 75, 100, 150];
// 名称与 Bambu Studio 的打印板下拉选项保持一致；
// 提交给打印机的仍是局域网 project_file 使用的内部标识。
const BED_TYPES = {
  auto: "自动识别",
  cool_plate: "低温打印板",
  engineering_plate: "工程材料打印板",
  hot_plate: "光面PEI打印板 / 高温打印板",
  textured_plate: "纹理PEI打印板",
  supertack_plate: "增稳低温打印板",
};
const PAGE_NAMES = ["home", "ams", "print", "maintenance", "settings"];
const CAMERA_MODE_LABEL = {
  mjpeg6000: "局域网画面 · 6000",
  rtsp322: "X1 局域网画面 · 322",
  none: "",
};

const S = {
  session: null,
  data: null,
  page: "home",
  polling: false,
  pollTimer: null,
  webOnline: true,
  lastPrinterConnected: null,
  hmsInitialized: false,
  lastHmsCodes: new Set(),
  lastStatus: null,
  lightOptimistic: null,
  fanOptimistic: null,
  selectedSpeed: 100,
  speedTouched: false,
  speedSending: false,
  camera: {
    running: false,
    paused: false,
    timer: null,
    hasFrame: false,
    error: "",
    generation: 0,
  },
  queueSignature: "",
  queueRendering: false,
  amsSignature: "",
  maintenanceSignature: "",
  settingsSignature: "",
  hmsSignature: "",
  uploading: false,
  uploadHideTimer: null,
  historyLoading: false,
  historyTimer: null,
  logTab: "app",
  logsLoaded: false,
  jobPollTimer: null,
  modalOnClose: null,
  history: [],
};

/* ------------------------------------------------------------------ */
/* 通用格式化                                                          */
/* ------------------------------------------------------------------ */

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[ch]));
}

function safeColor(value) {
  const text = String(value || "");
  return /^#[0-9a-fA-F]{6}$/.test(text) ? text : "#6b7280";
}

function setText(id, value) {
  const node = $(id);
  if (node) node.textContent = value;
}

function fmtTemp(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return "--";
  return Number.isInteger(n) ? String(n) : n.toFixed(1);
}

function fmtMinutes(minutes) {
  const value = Number(minutes);
  if (!Number.isFinite(value) || value < 0) return "--";
  if (value < 1) return "不到 1 分钟";
  const total = Math.round(value);
  if (total < 60) return `${total} 分钟`;
  const hours = Math.floor(total / 60);
  const mins = total % 60;
  return mins ? `${hours} 小时 ${mins} 分钟` : `${hours} 小时`;
}

function fmtTime(iso) {
  if (!iso) return "--";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "--";
  return date.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

function fmtFullTime(iso) {
  if (!iso) return "--";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "--";
  return date.toLocaleString("zh-CN", { hour12: false });
}

function fmtPercent(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return "--";
  return `${Math.round(number)}%`;
}

function statusTone(tone) {
  return ["green", "orange", "red", "blue", "neutral"].includes(tone) ? tone : "neutral";
}

function historyTone(status) {
  if (status === "已完成") return "green";
  if (status === "失败") return "red";
  if (status === "已停止" || status === "未启动") return "orange";
  return "blue";
}

function activePageFromHash() {
  const raw = (window.location.hash || "").replace(/^#/, "");
  return PAGE_NAMES.includes(raw) ? raw : "home";
}

/* ------------------------------------------------------------------ */
/* API / 登录                                                           */
/* ------------------------------------------------------------------ */

class ApiError extends Error {
  constructor(message, status = 0) {
    super(message);
    this.status = status;
  }
}

async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  headers.set("X-Requested-With", "BambuPanel");
  let body = options.body;
  if (body && !(body instanceof FormData) && typeof body !== "string") {
    headers.set("Content-Type", "application/json");
    body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(path, {
      ...options,
      headers,
      body,
      credentials: "same-origin",
      cache: "no-store",
    });
  } catch (error) {
    throw new ApiError("连接不上控制面板，请确认容器还在运行、Wi-Fi 没有断开", 0);
  }
  let data = null;
  const contentType = response.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    try {
      data = await response.json();
    } catch {
      data = null;
    }
  }
  if (!response.ok) {
    const message = data?.message || data?.detail || `操作失败（${response.status}）`;
    throw new ApiError(message, response.status);
  }
  return data;
}

function showLogin(message = "") {
  S.session = { authenticated: false };
  S.data = null;
  S.history = [];
  S.queueSignature = "";
  S.amsSignature = "";
  S.maintenanceSignature = "";
  S.settingsSignature = "";
  S.hmsSignature = "";
  S.lastHmsCodes = new Set();
  S.hmsInitialized = false;
  S.lastStatus = null;
  S.lightOptimistic = null;
  S.fanOptimistic = null;
  S.speedTouched = false;
  S.speedSending = false;
  S.selectedSpeed = 100;
  S.camera.hasFrame = false;
  S.camera.paused = false;
  S.camera.error = "";
  S.webOnline = true;
  clearTimeout(S.pollTimer);
  stopHistoryPolling();
  stopCamera();
  closeModal();
  const canvas = $("cameraCanvas");
  const context = canvas?.getContext("2d");
  if (context) context.clearRect(0, 0, canvas.width, canvas.height);
  $("uploadPanel")?.classList.add("hidden");
  const app = $("appShell");
  if (app) app.classList.add("hidden");
  $("loginScreen").classList.remove("hidden");
  $("loginError").textContent = message;
  $("loginError").classList.toggle("hidden", !message);
  const password = $("loginPassword");
  password.value = "";
  setTimeout(() => password.focus(), 80);
}

function handleUnauthorized(error) {
  if (error instanceof ApiError && error.status === 401) {
    showLogin(error.message || "登录已经过期，请重新输入密码");
    return true;
  }
  return false;
}

function setButtonBusy(button, busy, text = "处理中…") {
  if (!button) return;
  if (busy) {
    if (!button.dataset.originalHtml) button.dataset.originalHtml = button.innerHTML;
    button.disabled = true;
    button.innerHTML = `<span class="spinner"></span><span>${esc(text)}</span>`;
  } else {
    button.disabled = false;
    if (button.dataset.originalHtml) {
      button.innerHTML = button.dataset.originalHtml;
      delete button.dataset.originalHtml;
    }
  }
}

async function withButton(button, task, busyText = "处理中…") {
  setButtonBusy(button, true, busyText);
  try {
    return await task();
  } finally {
    setButtonBusy(button, false);
  }
}

async function onLogin(event) {
  event.preventDefault();
  const button = $("loginBtn");
  const password = $("loginPassword").value;
  const errorNode = $("loginError");
  errorNode.classList.add("hidden");
  errorNode.textContent = "";
  setButtonBusy(button, true, "正在登录…");
  try {
    await api("/api/login", { method: "POST", body: { password } });
    S.session = { authenticated: true };
    await enterApp();
  } catch (error) {
    if (error.status === 401 || error.status === 429) {
      errorNode.textContent = error.message;
      errorNode.classList.remove("hidden");
    } else {
      errorNode.textContent = error.message || "登录失败，请稍后重试";
      errorNode.classList.remove("hidden");
    }
    $("loginPassword").select();
  } finally {
    setButtonBusy(button, false);
  }
}

async function enterApp() {
  $("loginScreen").classList.add("hidden");
  $("appShell").classList.remove("hidden");
  hydrateIcons($("appShell"));
  switchPage(activePageFromHash(), { push: false, scroll: false });
  $("loginError").classList.add("hidden");
  await pollState();
  if (S.page === "print") loadHistory({ silent: true });
  if (S.page === "settings") loadLogs();
}

/* ------------------------------------------------------------------ */
/* 状态轮询                                                            */
/* ------------------------------------------------------------------ */

function schedulePoll(delay = 1800) {
  clearTimeout(S.pollTimer);
  S.pollTimer = setTimeout(pollState, delay);
}

async function pollState() {
  if (!S.session?.authenticated) return;
  if (document.hidden) {
    schedulePoll(3000);
    return;
  }
  if (S.polling) return;
  S.polling = true;
  const previous = S.data;
  try {
    const data = await api("/api/state");
    const wasOnline = S.webOnline;
    S.webOnline = true;
    if (!wasOnline) toast("控制面板已重新连接", "success");
    S.data = data;
    processNotifications(previous, data);
    renderAll();
    if (data.default_password_warning && !S.defaultPasswordToasted) {
      S.defaultPasswordToasted = true;
      toast("你还在使用默认网页密码，请到设置页修改", "warning", 6000);
    }
  } catch (error) {
    if (handleUnauthorized(error)) return;
    const wasOnline = S.webOnline;
    S.webOnline = false;
    if (wasOnline) toast("和面板的连接断开了，正在自动重试…", "warning", 5000);
    renderHeader();
    renderConnectionBanner();
  } finally {
    S.polling = false;
    schedulePoll(S.webOnline ? 1800 : 3500);
  }
}

function processNotifications(previous, data) {
  const currentCodes = new Set((data.hms || []).map((item) => item.code));
  if (!S.hmsInitialized) {
    S.hmsInitialized = true;
    const serious = (data.hms || []).filter((item) => item.severity === "error");
    if (serious.length) {
      toast(`打印机有 ${serious.length} 条严重提醒，请到维护页查看`, "error", 7000);
    }
  } else {
    const fresh = (data.hms || []).filter((item) => !S.lastHmsCodes.has(item.code));
    fresh.slice(0, 2).forEach((item) => {
      toast(`机器提醒：${item.title}`, item.severity === "error" ? "error" : "warning", 6500);
    });
    if (fresh.length > 2) toast(`还有 ${fresh.length - 2} 条新的机器提醒，请到维护页查看`, "warning");
  }
  S.lastHmsCodes = currentCodes;

  const currentStatus = data.status?.code;
  if (previous) {
    if (previous.connected === false && data.connected) {
      toast("打印机已重新连接", "success");
    }
    if (previous.status?.code !== currentStatus) {
      if (currentStatus === "error") {
        toast(`打印机报错：${data.status.label || "请到维护页查看"}`, "error", 7000);
      } else if (currentStatus === "finished") {
        toast("打印已完成，可以取下打印件了", "success", 6000);
      }
      if (S.page === "print") loadHistory({ silent: true });
    }
  }
  S.lastStatus = currentStatus;
  S.lastPrinterConnected = data.connected;
}

function renderAll() {
  if (!S.data) return;
  renderNavigation();
  renderHeader();
  renderBanners();
  renderHome();
  renderAms();
  renderMaintenance();
  renderSettings();
  renderQueue(false);
  updateQueueAvailability();
  renderPrintNote();
}

/* ------------------------------------------------------------------ */
/* 顶部/导航                                                           */
/* ------------------------------------------------------------------ */

function renderHeader() {
  if (!S.data) return;
  const data = S.data;
  const pill = $("connPill");
  const text = $("connText");
  pill.classList.remove("online", "offline");
  if (!S.webOnline) {
    pill.classList.add("offline");
    text.textContent = "面板断开";
  } else if (data.connected) {
    pill.classList.add("online");
    text.textContent = "已连接";
  } else {
    pill.classList.add("offline");
    text.textContent = data.config_ready ? "离线" : "待配置";
  }
  pill.title = data.connection_message || "";
}

function renderNavigation() {
  if (!S.data) return;
  const hasAms = Boolean(S.data.ams?.present);
  $("navAms").classList.toggle("hidden", !hasAms);
  if (!hasAms && S.page === "ams") {
    switchPage("home");
  }
  $$(".nav-item").forEach((button) => {
    button.classList.toggle("active", button.dataset.nav === S.page);
  });
}

function switchPage(page, { push = true, scroll = true } = {}) {
  if (!PAGE_NAMES.includes(page)) page = "home";
  if (page === "ams" && S.data && !S.data.ams?.present) page = "home";
  S.page = page;
  $$(".page").forEach((section) => {
    section.classList.toggle("active", section.dataset.page === page);
  });
  $$(".nav-item").forEach((button) => {
    button.classList.toggle("active", button.dataset.nav === page);
  });
  if (push) {
    const target = `#${page}`;
    if (window.location.hash !== target) window.location.hash = page;
  }
  if (page === "home") {
    startCamera();
  } else {
    stopCamera();
  }
  if (page === "print") {
    loadHistory({ silent: true });
    startHistoryPolling();
  } else {
    stopHistoryPolling();
  }
  if (page === "settings") loadLogs();
  if (scroll) window.scrollTo({ top: 0, behavior: "smooth" });
}

function renderBanners() {
  const data = S.data;
  renderConnectionBanner();
  const notes = [];
  if (data.config_load_error) notes.push(data.config_load_error);
  if (!data.config_ready && data.config_issues?.length) {
    notes.push(`打印机配置还没填完整：${data.config_issues.join("；")}。请修改 config/config.json 后重启容器。`);
  }
  if (data.default_password_warning) {
    notes.push("你还在使用默认网页密码，请立刻到设置页修改成只有你知道的密码。");
  }
  const banner = $("configBanner");
  if (notes.length) {
    $("configBannerText").textContent = notes.join(" ");
    banner.classList.remove("hidden");
  } else {
    banner.classList.add("hidden");
  }
}

function renderConnectionBanner() {
  const banner = $("topBanner");
  const data = S.data;
  if (!S.webOnline) {
    banner.classList.remove("hidden");
    banner.classList.add("web-lost");
    $("topBannerText").textContent = "控制面板连接断开，正在自动重试…";
    $("topBannerAction").textContent = "立即重试";
    banner.dataset.mode = "web";
    return;
  }
  if (data && data.config_ready && !data.connected) {
    banner.classList.remove("hidden");
    banner.classList.remove("web-lost");
    const suffix = data.settings?.auto_reconnect === false ? "自动重连已关闭。" : "面板会自动重连。";
    $("topBannerText").textContent = `打印机离线。${data.connection_message || ""} ${suffix}`.trim();
    $("topBannerAction").textContent = "重新连接";
    banner.dataset.mode = "printer";
    return;
  }
  banner.classList.add("hidden");
  banner.dataset.mode = "";
}

/* ------------------------------------------------------------------ */
/* 首页                                                                */
/* ------------------------------------------------------------------ */

function renderHome() {
  const data = S.data;
  if (!data) return;
  const status = data.status || {};
  const tone = data.config_ready === false ? "neutral" : statusTone(status.tone);
  const pill = $("statusPill");
  pill.className = `status-pill ${tone}`;
  setText("statusLabel", data.config_ready === false ? "待配置" : (status.label || "未知"));
  setText("stageText", data.config_ready === false ? "请先填写打印机信息" : (status.sub_text || status.stage_name || ""));

  setText("deviceName", data.device?.name || "我的拓竹打印机");
  const metaParts = [];
  if (data.device?.ip) metaParts.push(data.device.ip);
  if (data.device?.serial) metaParts.push(`序列号尾号 ${String(data.device.serial).slice(-4)}`);
  if (!data.connected) metaParts.push("等待连接");
  setText("deviceMeta", metaParts.join(" · ") || "局域网打印机");
  setText("deviceModel", data.device?.model || "--");
  setText("deviceFirmware", data.device?.firmware || "--");
  setText("deviceConnection", data.connected ? "局域网在线" : "离线");

  const jobName = data.job?.name || "";
  setText("jobName", jobName || (["idle", "finished"].includes(status.code) ? "暂无打印任务" : "打印机任务"));
  setText("jobStateText", status.label || "未知");
  const progress = Math.max(0, Math.min(100, Number(status.progress) || 0));
  setText("progressPercent", `${progress}%`);
  $("progressFill").style.width = `${progress}%`;
  $("progressFill").classList.toggle("warning", ["paused", "error", "heating"].includes(status.code));
  setText(
    "layerText",
    status.total_layers > 0 ? `第 ${status.layer || 0} / ${status.total_layers} 层` : "层数未知",
  );
  const activeCodes = ["printing", "paused", "heating", "preparing", "calibrating", "changing_filament"];
  setText("remainingText", activeCodes.includes(status.code) ? fmtMinutes(status.remaining_minutes) : "--");
  setText("elapsedText", activeCodes.includes(status.code) ? fmtMinutes(status.elapsed_minutes) : "--");
  setText("etaText", activeCodes.includes(status.code) ? (status.eta || "--") : "--");

  setText("tempNozzleCur", fmtTemp(data.temps?.nozzle?.current));
  setText("tempNozzleTarget", fmtTemp(data.temps?.nozzle?.target));
  setText("tempBedCur", fmtTemp(data.temps?.bed?.current));
  setText("tempBedTarget", fmtTemp(data.temps?.bed?.target));
  setText("tempChamberCur", fmtTemp(data.temps?.chamber));
  $("tempChamberTile").classList.toggle("hidden", !data.temps?.chamber_supported);

  renderQuickActions();
  renderControls();

  const light = currentLightState();
  const lightBtn = $("lightBtn");
  lightBtn.disabled = !data.supports?.light || !data.connected || Boolean(lightBtn.dataset.originalHtml);
  lightBtn.classList.toggle("active", light.on);
  setText("lightBtnLabel", light.on ? "灯光已开" : "箱体灯");
  const lightIcon = lightBtn.querySelector(".action-icon");
  if (lightIcon) lightIcon.innerHTML = icon(light.on ? "bulb" : "bulbOff", 22);

  renderCameraChrome();
  renderHomeAlerts();
}

function renderQuickActions() {
  const data = S.data;
  const status = data.status || {};
  const code = status.code;
  const connected = data.connected;
  const pauseBtn = $("quickPauseBtn");
  const pauseIcon = pauseBtn.querySelector(".action-icon");
  const pauseBusy = Boolean(pauseBtn.dataset.originalHtml);
  if (code === "paused") {
    pauseBtn.disabled = !connected || pauseBusy;
    setText("quickPauseLabel", "继续打印");
    if (pauseIcon) pauseIcon.innerHTML = icon("play", 22);
  } else {
    const canPause = connected && ["printing", "heating", "preparing", "calibrating", "changing_filament"].includes(code);
    pauseBtn.disabled = !canPause || pauseBusy;
    setText("quickPauseLabel", "暂停");
    if (pauseIcon) pauseIcon.innerHTML = icon("pause", 22);
  }
  const canStop = connected && !["idle", "finished", "offline", "unconfigured"].includes(code);
  const stopBtn = $("quickStopBtn");
  stopBtn.disabled = !canStop || Boolean(stopBtn.dataset.originalHtml);
}

function renderControls() {
  const data = S.data;
  const connected = Boolean(data.connected);
  if (!S.speedTouched) {
    const actual = Number(data.status?.speed_percent);
    if (Number.isFinite(actual)) {
      S.selectedSpeed = SPEEDS.reduce(
        (best, value) => Math.abs(value - actual) < Math.abs(best - actual) ? value : best,
        SPEEDS[0],
      );
    }
  }
  $$("#speedGroup button").forEach((button) => {
    button.classList.toggle("active", Number(button.dataset.speed) === Number(S.selectedSpeed));
    button.disabled = !connected || !data.supports?.speed_control || S.speedSending;
  });
  const fan = $("fanRange");
  const fanValue = Number(data.status?.fan_percent);
  if (S.fanOptimistic) {
    if (Date.now() >= S.fanOptimistic.until || (Number.isFinite(fanValue) && fanValue === S.fanOptimistic.value)) {
      S.fanOptimistic = null;
    }
  }
  const shownFan = S.fanOptimistic ? S.fanOptimistic.value : (Number.isFinite(fanValue) ? fanValue : 100);
  if (document.activeElement !== fan) {
    fan.value = shownFan;
  }
  setText("fanValue", `${fan.value}%`);
  const fanApply = $("fanApplyBtn");
  fanApply.disabled = !connected || !data.supports?.fan_control || Boolean(fanApply.dataset.originalHtml);

  const nozzleInput = $("nozzleInput");
  const bedInput = $("bedInput");
  if (document.activeElement !== nozzleInput) nozzleInput.value = fmtTemp(data.temps?.nozzle?.target);
  if (document.activeElement !== bedInput) bedInput.value = fmtTemp(data.temps?.bed?.target);
  nozzleInput.disabled = !connected || !data.supports?.temp_control;
  bedInput.disabled = !connected || !data.supports?.temp_control;
  const tempApply = $("tempApplyBtn");
  tempApply.disabled = !connected || !data.supports?.temp_control || Boolean(tempApply.dataset.originalHtml);
}

function currentLightState() {
  const lights = S.data?.lights || { on: false };
  if (S.lightOptimistic) {
    if (Date.now() >= S.lightOptimistic.until || Boolean(lights.on) === S.lightOptimistic.value) {
      S.lightOptimistic = null;
    }
  }
  if (S.lightOptimistic) {
    return { on: S.lightOptimistic.value, node: lights.node || "chamber_light" };
  }
  return { on: Boolean(lights.on), node: lights.node || "chamber_light" };
}

function renderHomeAlerts() {
  const data = S.data;
  const root = $("homeAlerts");
  const alerts = [];
  (data.hms || []).slice(0, 3).forEach((item) => {
    alerts.push({
      level: item.severity,
      title: item.title,
      text: item.known ? "到维护页可以看到排查建议" : "这条代码未收录详细翻译，可到维护页查看通用排查建议",
    });
  });
  if (!alerts.length && data.ams?.alerts?.length) {
    const amsAlert = data.ams.alerts[0];
    alerts.push({ level: amsAlert.level, title: amsAlert.text, text: "到耗材页可以处理" });
  }
  if (data.status?.code === "error" && !alerts.length) {
    alerts.push({ level: "error", title: "打印机报错", text: "请到维护页查看机器提醒" });
  }
  root.innerHTML = alerts.map((alert) => `
    <div class="alert-item ${esc(alert.level)}">
      ${icon(alert.level === "error" ? "alert" : "info", 18)}
      <div><strong>${esc(alert.title)}</strong><span>${esc(alert.text)}</span></div>
    </div>
  `).join("");
}

/* ------------------------------------------------------------------ */
/* 摄像头                                                              */
/* ------------------------------------------------------------------ */

function cameraAvailableForPage() {
  return Boolean(
    S.session?.authenticated
    && S.page === "home"
    && !document.hidden
    && S.data?.camera?.enabled
  );
}

function startCamera() {
  if (!cameraAvailableForPage()) return;
  if (S.camera.running || S.camera.paused) return;
  S.camera.running = true;
  S.camera.generation += 1;
  clearTimeout(S.camera.timer);
  cameraTick(S.camera.generation);
}

function stopCamera() {
  S.camera.running = false;
  S.camera.generation += 1;
  clearTimeout(S.camera.timer);
  S.camera.timer = null;
}

async function cameraTick(generation) {
  if (!S.camera.running || generation !== S.camera.generation || !cameraAvailableForPage()) {
    return;
  }
  let delay = 650;
  try {
    const response = await fetch("/api/camera/snapshot", {
      credentials: "same-origin",
      cache: "no-store",
      headers: { "X-Requested-With": "BambuPanel" },
    }).catch(() => {
      throw new ApiError("连接不上控制面板", 0);
    });
    if (response.status === 401) {
      showLogin("登录已经过期，请重新输入密码");
      return;
    }
    if (!response.ok) {
      let message = "摄像头暂时没有画面";
      try {
        const body = await response.json();
        if (body?.message) message = body.message;
      } catch {
        // ignore
      }
      throw new Error(message);
    }
    const blob = await response.blob();
    if (!S.camera.running || generation !== S.camera.generation) return;
    await drawCameraBlob(blob);
    S.camera.hasFrame = true;
    S.camera.error = "";
    updateCameraChrome(true);
  } catch (error) {
    // 摄像头断开不能让整个页面报错，保持静默重试
    S.camera.error = error.message || "摄像头暂时没有画面";
    delay = 2600;
    updateCameraChrome(false);
  } finally {
    if (S.camera.running && generation === S.camera.generation && cameraAvailableForPage()) {
      S.camera.timer = setTimeout(() => cameraTick(generation), delay);
    }
  }
}

async function drawCameraBlob(blob) {
  const canvas = $("cameraCanvas");
  const context = canvas.getContext("2d");
  const flip = S.data?.settings?.video_flip || "none";
  if ("createImageBitmap" in window) {
    const bitmap = await createImageBitmap(blob);
    canvas.width = bitmap.width;
    canvas.height = bitmap.height;
    applyCanvasFlip(context, flip, canvas.width, canvas.height);
    context.drawImage(bitmap, 0, 0);
    context.setTransform(1, 0, 0, 1, 0, 0);
    if (bitmap.close) bitmap.close();
    return;
  }
  const url = URL.createObjectURL(blob);
  try {
    const image = new Image();
    await new Promise((resolve, reject) => {
      image.onload = resolve;
      image.onerror = reject;
      image.src = url;
    });
    canvas.width = image.naturalWidth;
    canvas.height = image.naturalHeight;
    applyCanvasFlip(context, flip, canvas.width, canvas.height);
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    context.setTransform(1, 0, 0, 1, 0, 0);
  } finally {
    URL.revokeObjectURL(url);
  }
}

function applyCanvasFlip(context, flip, width, height) {
  context.setTransform(1, 0, 0, 1, 0, 0);
  if (flip === "mirror") {
    context.translate(width, 0);
    context.scale(-1, 1);
  } else if (flip === "flip_v") {
    context.translate(0, height);
    context.scale(1, -1);
  } else if (flip === "rotate180") {
    context.translate(width, height);
    context.rotate(Math.PI);
  }
}

function renderCameraChrome() {
  const data = S.data;
  if (!data) return;
  const camera = data.camera || {};
  const pauseBtn = $("cameraPauseBtn");
  const overlay = $("cameraPausedOverlay");
  const liveBadge = $("cameraLiveBadge");
  const placeholder = $("cameraPlaceholder");
  const placeholderText = $("cameraPlaceholderText");
  const modeNode = $("cameraMode");
  const enabled = Boolean(camera.enabled);
  const hasFrame = S.camera.hasFrame;

  pauseBtn.classList.toggle("hidden", !enabled);
  $("cameraShotBtn").disabled = !enabled || !hasFrame;
  const pauseLabel = pauseBtn.querySelector("span");
  if (pauseLabel) pauseLabel.textContent = S.camera.paused ? "继续" : "暂停";
  let pauseIcon = pauseBtn.querySelector(".svg-icon");
  if (!pauseIcon) {
    pauseBtn.insertAdjacentHTML("afterbegin", icon(S.camera.paused ? "play" : "pause", 16));
    pauseIcon = pauseBtn.querySelector(".svg-icon");
  } else {
    pauseIcon.outerHTML = icon(S.camera.paused ? "play" : "pause", 16);
  }
  overlay.classList.toggle("hidden", !S.camera.paused || !enabled);
  liveBadge.classList.toggle("hidden", !hasFrame || S.camera.paused || !S.webOnline || !enabled || Boolean(S.camera.error));
  modeNode.textContent = hasFrame && enabled ? (CAMERA_MODE_LABEL[camera.mode] || "") : "";

  let message = camera.message || "正在连接摄像头…";
  if (S.camera.error) message = S.camera.error;
  if (!enabled) message = "摄像头已在配置里关闭";
  let showPlaceholder = !enabled || (!hasFrame && !S.camera.paused);
  if (hasFrame && S.camera.error) {
    showPlaceholder = false;
    modeNode.textContent = "画面断开，正在重试…";
  }
  placeholder.classList.toggle("hidden", !showPlaceholder);
  placeholderText.textContent = message;
  if (cameraAvailableForPage() && enabled && !S.camera.paused) startCamera();
  if (!enabled) stopCamera();
}

async function screenshotCamera() {
  if (!S.camera.hasFrame) {
    toast("现在还没有摄像头画面", "warning");
    return;
  }
  const canvas = $("cameraCanvas");
  if (!canvas.width || !canvas.height) {
    toast("画面还没准备好", "warning");
    return;
  }
  canvas.toBlob((blob) => {
    if (!blob) {
      toast("截图失败，请稍后重试", "error");
      return;
    }
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `bambu-camera-${new Date().toISOString().replace(/[:.]/g, "-")}.jpg`;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1500);
    toast("截图已保存", "success");
  }, "image/jpeg", 0.92);
}

/* ------------------------------------------------------------------ */
/* AMS                                                                 */
/* ------------------------------------------------------------------ */

function renderAms() {
  const data = S.data;
  if (!data) return;
  const ams = data.ams || { present: false, units: [], alerts: [] };
  $("amsPageEmpty").classList.toggle("hidden", Boolean(ams.present));
  $("amsPageContent").classList.toggle("hidden", !ams.present);
  if (!ams.present) {
    S.amsSignature = "";
    return;
  }
  const active = ams.active;
  const target = ams.target;
  setText(
    "amsSubtitle",
    active
      ? `正在使用：${active.name}（AMS ${active.ams_id + 1}-${active.slot_id + 1}）`
      : "读取每个料盘的颜色、类型和剩余量",
  );
  const summary = [];
  summary.push(`<span class="summary-chip">${icon("layers", 14)} ${ams.units.length} 个 AMS</span>`);
  if (active) {
    summary.push(`<span class="summary-chip">当前 <span class="tray-swatch" style="--tray-color:${safeColor(active.color)};width:12px;height:12px;border-radius:4px"></span> <b>${esc(active.name)}</b></span>`);
  }
  if (target) {
    summary.push(`<span class="summary-chip">待切换 <b>${esc(target.name)}</b></span>`);
  }
  const lowCount = (ams.alerts || []).filter((a) => a.level === "warning" || a.level === "error").length;
  if (lowCount) summary.push(`<span class="summary-chip">提醒 <b>${lowCount}</b> 条</span>`);
  $("amsSummary").innerHTML = summary.join("");

  const runoutHms = (data.hms || []).filter((item) => {
    const code = String(item.code || "").replace(/-/g, "_");
    return /^(0700|07FF|1200|2A00)/.test(code) || /耗材.*(用完|用尽|断料)|断料|run out/i.test(item.title || "");
  });
  const alertHtml = [
    ...(ams.alerts || []).map((item) => `
      <div class="alert-item ${item.level === "error" ? "error" : "warning"}">
        ${icon("alert", 17)}
        <div>${esc(item.text)}</div>
      </div>
    `),
    ...runoutHms.map((item) => `
      <div class="alert-item ${item.severity === "error" ? "error" : "warning"}">
        ${icon("alert", 17)}
        <div><strong>${esc(item.title)}</strong><span>${esc((item.tips || [])[0] || "请检查耗材")}</span></div>
      </div>
    `),
  ].join("");
  $("amsAlerts").innerHTML = alertHtml;

  const signature = JSON.stringify({
    units: ams.units,
    active: active?.global_id,
    target: target?.global_id,
    alerts: ams.alerts,
    connected: data.connected,
  });
  if (signature !== S.amsSignature) {
    S.amsSignature = signature;
    $("amsUnits").innerHTML = (ams.units || []).map((unit) => renderAmsUnit(unit, data)).join("");
  }
  const unload = $("unloadFilamentBtn");
  unload.disabled = !data.connected || !active || Boolean(unload.dataset.originalHtml);
  unload.title = active ? "把当前 AMS 耗材退出打印头" : "当前没有正在使用的 AMS 耗材";
}

function renderAmsUnit(unit, data) {
  const humidity = unit.humidity !== null && unit.humidity !== undefined && unit.humidity !== ""
    ? `<span class="summary-chip">湿度等级 <b>${esc(unit.humidity)}</b></span>`
    : "";
  const temp = unit.temp !== null && unit.temp !== undefined && unit.temp !== ""
    ? `<span class="summary-chip">AMS 温度 <b>${esc(unit.temp)}℃</b></span>`
    : "";
  return `
    <section class="ams-unit">
      <div class="ams-unit-head">
        <div>
          <h3>AMS ${Number(unit.id) + 1}</h3>
          <div class="ams-meta">${humidity}${temp}</div>
        </div>
        <span class="tiny-badge">${unit.trays?.length || 0} 个料位</span>
      </div>
      <div class="tray-grid">
        ${(unit.trays || []).map((tray) => renderTray(tray, data)).join("")}
      </div>
    </section>
  `;
}

function renderTray(tray, data) {
  const color = safeColor(tray.color);
  const classes = ["tray-card"];
  if (tray.active) classes.push("active");
  if (tray.pending) classes.push("pending");
  if (tray.empty || !tray.present) classes.push("empty");
  let badge = "";
  if (tray.active) badge = '<span class="tray-badge">正在使用</span>';
  else if (tray.pending) badge = '<span class="tray-badge blue">待切换</span>';
  const remaining = tray.remain_percent === -1 || tray.remain_percent === null
    ? "余量未知"
    : `剩余 <b>${tray.remain_percent}%</b>${tray.remain_grams !== null ? ` · 约 ${tray.remain_grams} g` : ""}`;
  const canLoad = tray.present
    && !tray.empty
    && !tray.active
    && tray.remain_percent !== 0
    && data.connected
    && !["printing", "heating", "changing_filament", "calibrating"].includes(data.status?.code);
  const note = tray.rfid_missing ? '<div class="tray-note">未识别到原厂 RFID，请确认耗材信息</div>' : "";
  return `
    <article class="${classes.join(" ")}" style="--tray-color:${color}">
      ${badge}
      <div class="tray-card-head">
        <span class="tray-swatch"></span>
        <div class="tray-title">
          <strong>${esc(tray.present ? tray.name : "空槽")}</strong>
          <span>AMS ${Number(tray.ams_id) + 1}-${Number(tray.slot_id) + 1} · ${esc(tray.present ? (tray.type || "未知类型") : "可以装入耗材")}</span>
        </div>
      </div>
      <div class="tray-meta">
        <span class="tray-remain">${tray.present && !tray.empty ? remaining : "—"}</span>
        ${canLoad ? `<button class="mini-action" type="button" data-action="load-filament" data-id="${Number(tray.global_id)}">装入</button>` : ""}
      </div>
      <div class="tray-remain" style="margin-top:6px">${esc(tray.state || "")}</div>
      ${note}
    </article>
  `;
}

/* ------------------------------------------------------------------ */
/* 打印队列                                                            */
/* ------------------------------------------------------------------ */

function renderQueue(force = false) {
  const data = S.data;
  if (!data) return;
  const items = data.queue || [];
  const signature = JSON.stringify({
    items,
    ams: Boolean(data.ams?.present),
  });
  if (!force && signature === S.queueSignature) return;
  if (!force && document.activeElement && $("queueList").contains(document.activeElement)) {
    return;
  }
  S.queueSignature = signature;
  $("queueCount").textContent = String(items.length);
  $("queueEmpty").classList.toggle("hidden", items.length > 0);
  if (!items.length) {
    $("queueList").innerHTML = "";
    return;
  }
  $("queueList").innerHTML = items.map((item) => renderQueueCard(item, data)).join("");
}

function renderQueueCard(item, data) {
  const plates = item.plates || [];
  const selectedPlate = Number(item.selected_plate || plates[0]?.index || 1);
  const plateInfo = plates.find((p) => Number(p.index) === selectedPlate) || plates[0] || { filaments: [] };
  const filaments = plateInfo.filaments || [];
  const filamentDots = filaments.map((f) => `
    <span class="tray-swatch" title="${esc(f.type || "")}" style="--tray-color:${safeColor(f.color)};width:12px;height:12px;border-radius:4px"></span>
  `).join("");
  const amsChecked = item.use_ams !== false && Boolean(data.ams?.present) && filaments.length > 0;
  const thumb = item.thumbnail_url
    ? `<img class="task-thumb" src="${esc(item.thumbnail_url)}" alt="模型预览">`
    : `<div class="thumb-placeholder">${icon("box", 27)}</div>`;
  const plateSelect = plates.length > 1
    ? `<select class="select" data-plate-select aria-label="选择打印板">
        ${plates.map((p) => `<option value="${Number(p.index)}" ${Number(p.index) === selectedPlate ? "selected" : ""}>打印板 ${Number(p.index)}</option>`).join("")}
      </select>`
    : `<div class="select" style="display:flex;align-items:center">打印板 ${Number(selectedPlate)}</div>`;
  return `
    <article class="queue-card" data-queue-id="${esc(item.id)}" data-has-filaments="${filaments.length > 0}">
      <div class="queue-main">
        ${thumb}
        <div class="queue-info">
          <h3 title="${esc(item.name)}">${esc(item.name)}</h3>
          <div class="queue-meta">
            <span>${esc(item.size_text || "")}</span>
            <span>${esc(fmtTime(item.uploaded_at))}</span>
            <span>${plateInfo.filaments?.length ? `${plateInfo.filaments.length} 种颜色` : "未读取到耗材信息"}</span>
            ${filamentDots ? `<span style="display:inline-flex;gap:3px;align-items:center">${filamentDots}</span>` : ""}
          </div>
        </div>
      </div>
      <div class="queue-options">
        <label class="option-field"><span>打印板</span>${plateSelect}</label>
        <label class="option-field"><span>打印板类型</span>
          <select class="select" data-bed-select aria-label="打印板类型">
            ${Object.entries(BED_TYPES).map(([value, label]) => `<option value="${value}" ${value === item.bed_type ? "selected" : ""}>${label}</option>`).join("")}
          </select>
        </label>
        <div class="option-field">
          <span>AMS</span>
          <label class="check-line" style="min-height:38px">
            <input type="checkbox" data-use-ams ${amsChecked ? "checked" : ""} ${data.ams?.present && filaments.length ? "" : "disabled"}>
            使用 AMS 自动匹配
          </label>
        </div>
      </div>
      <div class="queue-checks">
        <label class="check-line"><input type="checkbox" data-bed-level checked> 打印前自动调平</label>
        ${!data.ams?.present ? '<span class="muted">这台机器没有 AMS，将使用外挂料盘。</span>' : ""}
      </div>
      <div class="queue-footer">
        <span class="muted" data-queue-note></span>
        <div class="queue-actions">
          <button class="btn btn-quiet btn-small" type="button" data-action="cancel-queue">取消排队</button>
          <button class="btn btn-primary btn-small" type="button" data-action="start-print">开始打印</button>
        </div>
      </div>
      <p class="queue-note hidden" data-queue-warning></p>
    </article>
  `;
}

function updateQueueAvailability() {
  const data = S.data;
  if (!data) return;
  const code = data.status?.code;
  const canStart = data.connected && data.config_ready && ["idle", "finished"].includes(code);
  $$("#queueList .queue-card").forEach((card) => {
    const button = card.querySelector('[data-action="start-print"]');
    if (button) button.disabled = !canStart;
    const note = card.querySelector("[data-queue-note]");
    if (note) {
      if (!canStart) {
        note.textContent = data.connected
          ? `打印机现在是“${data.status?.label || "忙碌"}”，回到待机后才能开始`
          : "打印机离线，连上后才能开始";
      } else {
        note.textContent = "上传后不会自动启动，需要你确认";
      }
    }
  });
}

function renderPrintNote() {
  const data = S.data;
  if (!data) return;
  let text = "";
  if (!data.config_ready) {
    text = "打印机信息还没填完整，请先修改 config/config.json。";
  } else if (!data.connected) {
    text = "打印机离线。先恢复连接，再开始新的打印。";
  } else if (["idle", "finished"].includes(data.status?.code)) {
    text = data.ams?.present
      ? "打印机已就绪。上传后可以选择打印板并确认开始。"
      : "打印机已就绪。没有检测到 AMS，将使用外挂料盘。";
  } else {
    text = `打印机正在“${data.status?.label || "工作"}”，新任务会先留在待开始列表。`;
  }
  setText("printPrinterNote", text);
}

/* ------------------------------------------------------------------ */
/* 历史记录                                                            */
/* ------------------------------------------------------------------ */

async function loadHistory({ silent = false } = {}) {
  if (!S.session?.authenticated || S.historyLoading) return;
  S.historyLoading = true;
  try {
    const data = await api("/api/history?limit=30");
    S.history = data.items || [];
    renderHistory();
  } catch (error) {
    if (!handleUnauthorized(error) && !silent) toast(error.message || "读取打印历史失败", "error");
  } finally {
    S.historyLoading = false;
  }
}

function renderHistory() {
  const items = S.history || [];
  $("historyEmpty").classList.toggle("hidden", items.length > 0);
  $("historyList").innerHTML = items.map((item) => `
    <article class="history-item">
      ${item.thumbnail_url
        ? `<img class="history-thumb" src="${esc(item.thumbnail_url)}" alt="模型小图">`
        : `<div class="thumb-placeholder history-thumb">${icon("box", 20)}</div>`}
      <div class="history-info">
        <strong title="${esc(item.original_name || item.name)}">${esc(item.name)}</strong>
        <small>${esc(fmtFullTime(item.started_at))}${item.finished_at ? ` · 结束 ${esc(fmtFullTime(item.finished_at))}` : ""}</small>
      </div>
      <div class="history-status">
        <span class="status-text ${historyTone(item.status)}">${esc(item.status)}</span>
        <div class="history-progress">${Number(item.progress || 0)}%</div>
      </div>
    </article>
  `).join("");
}

function startHistoryPolling() {
  stopHistoryPolling();
  S.historyTimer = setInterval(() => {
    if (S.page === "print" && S.session?.authenticated) loadHistory({ silent: true });
  }, 30000);
}

function stopHistoryPolling() {
  clearInterval(S.historyTimer);
  S.historyTimer = null;
}

/* ------------------------------------------------------------------ */
/* 维护                                                                */
/* ------------------------------------------------------------------ */

function renderMaintenance() {
  const data = S.data;
  if (!data) return;
  const signature = JSON.stringify({
    supports: data.supports,
    connected: data.connected,
    status: data.status?.code,
    config: data.config_ready,
  });
  if (signature !== S.maintenanceSignature) {
    S.maintenanceSignature = signature;
    $("calibrationActions").innerHTML = renderCalibrationActions(data);
    $("maintenanceActions").innerHTML = renderMaintenanceActions(data);
  }
  const hmsSignature = JSON.stringify(data.hms || []);
  if (hmsSignature !== S.hmsSignature) {
    S.hmsSignature = hmsSignature;
    renderHms(data.hms || []);
  }
  const gcodeEnabled = Boolean(data.settings?.gcode_enabled);
  $("gcodeDisabled").classList.toggle("hidden", gcodeEnabled);
  $("gcodeConsole").classList.toggle("hidden", !gcodeEnabled);
  const gcodeButton = $("gcodeSendBtn");
  gcodeButton.disabled = !data.connected || !gcodeEnabled || Boolean(gcodeButton.dataset.originalHtml);
}

function renderCalibrationActions(data) {
  if (!data.connected) {
    return '<p class="muted">连接打印机后才能使用校准功能。</p>';
  }
  if (!["idle", "finished"].includes(data.status?.code)) {
    return '<p class="muted">打印机正在工作，校准需要等它回到待机状态。</p>';
  }
  const items = [];
  if (data.supports?.auto_level) {
    items.push(maintenanceButton("calibrate-bed", "自动调平", "检查并补偿热床高低差", "settings2", "green"));
  }
  if (data.supports?.vibration_cali) {
    items.push(maintenanceButton("calibrate-vibration", "震动补偿校准", "降低高速打印时的震动纹", "fan", "blue"));
  }
  if (data.supports?.motor_noise_cali) {
    items.push(`
      <button class="maintenance-action unsupported" type="button" disabled>
        <span class="action-list-icon orange">${icon("settings2", 18)}</span>
        <div><strong>电机噪音校准</strong><small>硬件支持，但局域网没有可靠的公开指令，请在打印机屏幕上操作</small></div>
        <span class="unsupported-badge">暂不支持</span>
      </button>
    `);
  }
  return items.length ? items.join("") : '<p class="muted">当前机型没有可用的校准按钮。</p>';
}

function renderMaintenanceActions(data) {
  if (!data.connected) {
    return '<p class="muted">连接打印机后才能执行维护操作。</p>';
  }
  const items = [];
  const idle = ["idle", "finished"].includes(data.status?.code);
  if (idle) {
    items.push(maintenanceButton("preheat", "一键预热", "喷嘴和热床按默认温度加热", "flame", "orange"));
    if (data.supports?.home) {
      items.push(maintenanceButton("home", "一键归位", "让打印头回到初始位置（G28）", "house", "green"));
    }
  }
  if (data.supports?.filament_recovery) {
    items.push(maintenanceButton("filament-recover", "断料恢复（继续打印）", "补充耗材后继续当前任务", "play", "blue"));
  }
  if (!items.length) {
    return '<p class="muted">打印进行中，暂时没有可执行的维护操作。</p>';
  }
  return items.join("");
}

function maintenanceButton(action, title, desc, iconName, tone) {
  return `
    <button class="maintenance-action" type="button" data-maintain="${action}">
      <span class="action-list-icon ${tone}">${icon(iconName, 18)}</span>
      <div><strong>${esc(title)}</strong><small>${esc(desc)}</small></div>
      <span class="chevron">${icon("chevronRight", 16)}</span>
    </button>
  `;
}

function renderHms(hms) {
  $("hmsCount").textContent = String(hms.length);
  $("hmsEmpty").classList.toggle("hidden", hms.length > 0);
  $("hmsList").innerHTML = hms.map((item) => `
    <details class="hms-item ${esc(item.severity)}">
      <summary>
        <span class="hms-severity">${icon(item.severity === "error" ? "alert" : "info", 15)}</span>
        <div class="hms-title">
          <strong>${esc(item.title)}</strong>
          <small>${esc(item.code)} · ${esc(item.severity_text)}</small>
        </div>
        <span class="chevron">${icon("chevronDown", 16)}</span>
      </summary>
      <div class="hms-body">
        <ul>${(item.tips || []).map((tip) => `<li>${esc(tip)}</li>`).join("")}</ul>
        ${item.known ? "" : '<p class="hms-raw-note">这条故障码没有收录详细翻译，以上是通用安全排查建议。可以到拓竹官方 HMS 页面搜索完整代码。</p>'}
      </div>
    </details>
  `).join("");
}

/* ------------------------------------------------------------------ */
/* 设置                                                                */
/* ------------------------------------------------------------------ */

function renderSettings() {
  const data = S.data;
  if (!data) return;
  setText("settingsIp", data.device?.ip || "--");
  setText("settingsSerial", data.device?.serial || "--");
  setText("settingsFirmware", data.device?.firmware || "--");
  setText("settingsVersion", data.version || data.server?.version || "--");
  const flip = $("videoFlipSelect");
  if (document.activeElement !== flip && !flip.dataset.busy) flip.value = data.settings?.video_flip || "none";
  const auto = $("autoReconnectToggle");
  if (document.activeElement !== auto && !auto.dataset.busy) {
    auto.checked = data.settings?.auto_reconnect !== false;
  }
  const gcode = $("gcodeToggle");
  if (document.activeElement !== gcode && !gcode.dataset.busy) {
    gcode.checked = Boolean(data.settings?.gcode_enabled);
  }
}

async function loadLogs() {
  if (!S.session?.authenticated) return;
  const output = $("logOutput");
  output.textContent = "正在加载…";
  try {
    if (S.logTab === "device") {
      output.textContent = S.data ? JSON.stringify(S.data, null, 2) : "暂无状态数据";
      return;
    }
    const data = await api(`/api/logs?kind=${encodeURIComponent(S.logTab)}&lines=300`);
    if (S.logTab === "actions") {
      const items = data.items || [];
      output.textContent = items.length
        ? items.map((item) => {
            const payload = item.payload ? `\n${JSON.stringify(item.payload, null, 2)}` : "";
            return `[${fmtFullTime(item.time)}] ${item.action} · ${item.detail}${item.result && item.result !== "ok" ? `（${item.result}）` : ""}${payload}`;
          }).join("\n\n")
        : "还没有操作记录。";
    } else {
      const lines = data.lines || [];
      output.textContent = lines.length ? lines.join("\n") : "运行日志还是空的。";
    }
    S.logsLoaded = true;
  } catch (error) {
    if (!handleUnauthorized(error)) output.textContent = error.message || "读取日志失败";
  }
}

/* ------------------------------------------------------------------ */
/* Toast / Modal                                                       */
/* ------------------------------------------------------------------ */

function toast(message, type = "info", duration = 3600) {
  const root = $("toastRoot");
  if (!root) return;
  const node = document.createElement("div");
  const iconName = type === "success" ? "check" : type === "error" ? "alert" : type === "warning" ? "alert" : "info";
  node.className = `toast ${type}`;
  node.setAttribute("role", type === "error" ? "alert" : "status");
  node.innerHTML = `${icon(iconName, 17)}<span class="toast-text">${esc(message)}</span>`;
  root.appendChild(node);
  while (root.children.length > 4) root.firstElementChild.remove();
  setTimeout(() => {
    node.classList.add("leaving");
    setTimeout(() => node.remove(), 220);
  }, duration);
}

function openModal(html, { dismissible = true, onClose = null } = {}) {
  const overlay = $("modalOverlay");
  $("modalContent").innerHTML = html;
  overlay.classList.remove("hidden");
  overlay.setAttribute("aria-hidden", "false");
  document.body.classList.add("modal-open");
  overlay.dataset.dismissible = dismissible ? "1" : "0";
  S.modalOnClose = onClose;
  setTimeout(() => {
    const focusable = overlay.querySelector("button, input, textarea, select");
    if (focusable) focusable.focus({ preventScroll: true });
  }, 60);
}

function closeModal() {
  const overlay = $("modalOverlay");
  if (!overlay || overlay.classList.contains("hidden")) return;
  overlay.classList.add("hidden");
  overlay.setAttribute("aria-hidden", "true");
  document.body.classList.remove("modal-open");
  $("modalContent").innerHTML = "";
  const callback = S.modalOnClose;
  S.modalOnClose = null;
  clearInterval(S.jobPollTimer);
  S.jobPollTimer = null;
  if (callback) callback();
}

function modalHead(iconName, title, subtitle = "", tone = "") {
  return `
    <div class="modal-head">
      <span class="modal-icon ${tone}">${icon(iconName, 20)}</span>
      <div><h3>${esc(title)}</h3>${subtitle ? `<p>${esc(subtitle)}</p>` : ""}</div>
    </div>
  `;
}

function confirmDialog({
  title,
  message = "",
  html = "",
  confirmText = "确认",
  cancelText = "取消",
  danger = false,
  iconName = "alert",
}) {
  return new Promise((resolve) => {
    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      resolve(value);
    };
    openModal(`
      <div class="modal-inner">
        ${modalHead(iconName, title, "", danger ? "danger" : "warning")}
        <div class="modal-message">${message ? esc(message) : ""}${html}</div>
        <div class="modal-actions">
          <button class="btn btn-quiet" type="button" data-modal-cancel>${esc(cancelText)}</button>
          <button class="btn ${danger ? "btn-danger" : "btn-primary"}" type="button" data-modal-confirm>${esc(confirmText)}</button>
        </div>
      </div>
    `, {
      dismissible: true,
      onClose: () => finish(false),
    });
    $("modalContent").querySelector("[data-modal-cancel]").addEventListener("click", () => closeModal());
    $("modalContent").querySelector("[data-modal-confirm]").addEventListener("click", () => {
      finish(true);
      closeModal();
    });
  });
}

function passwordDialog({ title, message, confirmText = "确认" }) {
  return new Promise((resolve) => {
    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      resolve(value);
    };
    openModal(`
      <div class="modal-inner">
        ${modalHead("lock", title, "", "warning")}
        <p class="modal-message">${esc(message)}</p>
        <label class="field"><span>网页登录密码</span><input id="modalPassword" type="password" autocomplete="current-password"></label>
        <div class="modal-actions">
          <button class="btn btn-quiet" type="button" data-modal-cancel>取消</button>
          <button class="btn btn-primary" type="button" data-modal-confirm>${esc(confirmText)}</button>
        </div>
      </div>
    `, {
      dismissible: true,
      onClose: () => finish(null),
    });
    const input = $("modalPassword");
    const submit = () => {
      const value = input.value;
      if (!value) {
        input.focus();
        return;
      }
      finish(value);
      closeModal();
    };
    $("modalContent").querySelector("[data-modal-cancel]").addEventListener("click", () => closeModal());
    $("modalContent").querySelector("[data-modal-confirm]").addEventListener("click", submit);
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        submit();
      }
    });
    setTimeout(() => input.focus(), 80);
  });
}

async function showJobModal(jobId) {
  openModal(`
    <div class="modal-inner">
      ${modalHead("upload", "正在启动打印", "文件会先上传到打印机，再发送启动指令", "")}
      <div class="job-progress">
        <div class="job-stage" id="jobStage">准备中</div>
        <div class="progress-label-row"><strong id="jobPercent">0%</strong><span id="jobStageSide">请稍候</span></div>
        <div class="progress-track"><div class="progress-fill" id="jobProgressFill" style="width:0%"></div></div>
        <p class="job-message" id="jobMessage">正在准备上传…</p>
      </div>
      <div class="modal-actions">
        <button class="btn btn-quiet" type="button" data-modal-cancel>后台运行，关闭窗口</button>
      </div>
    </div>
  `, {
    dismissible: true,
    onClose: () => {
      clearInterval(S.jobPollTimer);
      S.jobPollTimer = null;
    },
  });
  $("modalContent").querySelector("[data-modal-cancel]").addEventListener("click", () => closeModal());

  const update = (job) => {
    const stage = $("jobStage");
    if (!stage || $("modalOverlay").classList.contains("hidden")) return;
    setText("jobStage", job.stage || "处理中");
    setText("jobPercent", `${Math.max(0, Math.min(100, Number(job.progress) || 0))}%`);
    setText("jobStageSide", job.status === "failed" ? "失败" : job.done ? "完成" : "进行中");
    const fill = $("jobProgressFill");
    if (fill) {
      fill.style.width = `${Math.max(0, Math.min(100, Number(job.progress) || 0))}%`;
      fill.classList.toggle("warning", job.status === "failed");
    }
    setText("jobMessage", job.message || "");
    const actions = $("modalContent").querySelector(".modal-actions");
    if (actions && job.done) {
      actions.innerHTML = `
        <button class="btn ${job.status === "failed" ? "btn-quiet" : "btn-primary"}" type="button" data-job-done>${job.status === "failed" ? "知道了" : "完成"}</button>
      `;
      actions.querySelector("[data-job-done]").addEventListener("click", () => closeModal());
    }
  };

  const poll = async () => {
    try {
      const data = await api(`/api/print/status/${encodeURIComponent(jobId)}`);
      const job = data.job;
      update(job);
      if (job.done) {
        clearInterval(S.jobPollTimer);
        S.jobPollTimer = null;
        if (job.status === "accepted") {
          toast("启动指令已发送，请观察打印机", "success");
          await pollState();
          loadHistory({ silent: true });
        } else if (job.status === "failed") {
          toast(job.message || "启动打印失败", "error", 6000);
          await pollState();
        }
      }
    } catch (error) {
      clearInterval(S.jobPollTimer);
      S.jobPollTimer = null;
      if (!handleUnauthorized(error)) {
        setText("jobStage", "任务状态丢失");
        setText("jobMessage", error.message || "读取启动进度失败");
      }
    }
  };

  poll();
  S.jobPollTimer = setInterval(poll, 750);
}

/* ------------------------------------------------------------------ */
/* 控制动作                                                            */
/* ------------------------------------------------------------------ */

async function refreshPrinter(button) {
  if (button) {
    button.classList.add("spinning");
    button.disabled = true;
  }
  try {
    if (!S.webOnline) {
      await pollState();
      toast("正在重新连接控制面板…", "info");
      return;
    }
    const data = await api("/api/refresh", { method: "POST" });
    toast(data.message || "正在刷新", "success");
    setTimeout(pollState, 450);
  } catch (error) {
    if (!handleUnauthorized(error)) toast(error.message || "刷新失败", "error");
  } finally {
    if (button) {
      button.classList.remove("spinning");
      button.disabled = false;
    }
  }
}

async function handleLight() {
  if (!S.data) return;
  const button = $("lightBtn");
  const current = currentLightState();
  const next = !current.on;
  await withButton(button, async () => {
    try {
      const data = await api("/api/control/light", {
        method: "POST",
        body: { on: next },
      });
      const reported = (S.data?.lights?.nodes || []).length > 0;
      S.lightOptimistic = {
        value: next,
        // 有些机型不回传灯光状态；这种情况下多保留一会儿，避免按钮自己“跳回去”。
        until: Date.now() + (reported ? 12000 : 300000),
      };
      toast(data.message || "灯光指令已发送", "success");
      await pollState();
    } catch (error) {
      if (!handleUnauthorized(error)) toast(error.message || "灯光控制失败", "error");
    }
  }, "发送中…");
}

async function handlePauseResume() {
  if (!S.data) return;
  const paused = S.data.status?.code === "paused";
  await withButton($("quickPauseBtn"), async () => {
    try {
      const data = await api(paused ? "/api/control/resume" : "/api/control/pause", { method: "POST" });
      toast(data.message || "指令已发送", "success");
      await pollState();
    } catch (error) {
      if (!handleUnauthorized(error)) toast(error.message || "操作失败", "error");
    }
  }, "发送中…");
}

async function handleStop() {
  const ok = await confirmDialog({
    title: "停止打印？",
    message: "打印会立即停止，正在打印的模型会报废。这个操作不能撤销。",
    confirmText: "停止打印",
    danger: true,
    iconName: "stop",
  });
  if (!ok) return;
  await withButton($("quickStopBtn"), async () => {
    try {
      const data = await api("/api/control/stop", { method: "POST" });
      toast(data.message || "已停止打印", "success");
      await pollState();
    } catch (error) {
      if (!handleUnauthorized(error)) toast(error.message || "停止失败", "error");
    }
  }, "停止中…");
}

async function handleSpeed(button) {
  const percent = Number(button.dataset.speed);
  if (!SPEEDS.includes(percent)) return;
  const previous = S.selectedSpeed;
  S.speedTouched = true;
  S.speedSending = true;
  S.selectedSpeed = percent;
  renderControls();
  try {
    const data = await api("/api/control/speed", { method: "POST", body: { percent } });
    toast(data.message || `速度已设为 ${percent}%`, "success");
    await pollState();
  } catch (error) {
    S.selectedSpeed = previous;
    if (!handleUnauthorized(error)) toast(error.message || "速度调整失败", "error");
  } finally {
    S.speedSending = false;
    renderControls();
  }
}

async function handleFan() {
  const percent = Number($("fanRange").value);
  setText("fanValue", `${percent}%`);
  await withButton($("fanApplyBtn"), async () => {
    try {
      const data = await api("/api/control/fan", { method: "POST", body: { percent } });
      S.fanOptimistic = { value: percent, until: Date.now() + 15000 };
      toast(data.message || "风扇速度已调整", "success");
      await pollState();
    } catch (error) {
      if (!handleUnauthorized(error)) toast(error.message || "风扇调整失败", "error");
    }
  }, "应用…");
}

async function handleTemps() {
  const nozzleRaw = $("nozzleInput").value.trim();
  const bedRaw = $("bedInput").value.trim();
  if (nozzleRaw === "" && bedRaw === "") {
    toast("请填写喷嘴或热床温度", "warning");
    return;
  }
  const payload = {};
  if (nozzleRaw !== "") payload.nozzle = Number(nozzleRaw);
  if (bedRaw !== "") payload.bed = Number(bedRaw);
  if (!Number.isInteger(payload.nozzle ?? 0) || !Number.isInteger(payload.bed ?? 0)) {
    toast("温度只能填整数", "warning");
    return;
  }
  await withButton($("tempApplyBtn"), async () => {
    try {
      const data = await api("/api/control/temps", { method: "POST", body: payload });
      toast(data.message || "温度指令已发送", "success");
      await pollState();
    } catch (error) {
      if (!handleUnauthorized(error)) toast(error.message || "温度设置失败", "error");
    }
  }, "应用…");
}

async function handleAmsLoad(button) {
  const globalId = Number(button.dataset.id);
  const ok = await confirmDialog({
    title: "开始进料？",
    message: "打印机会加热喷嘴并转动 AMS 滚轮，把耗材送到打印头。请确认耗材没有被卡住，手不要靠近运动部件。",
    confirmText: "开始进料",
    danger: false,
    iconName: "layers",
  });
  if (!ok) return;
  await withButton(button, async () => {
    try {
      const data = await api("/api/control/filament/load", {
        method: "POST",
        body: { global_id: globalId },
      });
      toast(data.message || "已发送进料指令", "success");
      await pollState();
    } catch (error) {
      if (!handleUnauthorized(error)) toast(error.message || "进料失败", "error");
    }
  }, "进料中…");
}

async function handleAmsUnload() {
  const ok = await confirmDialog({
    title: "退出当前耗材？",
    message: "打印机会把当前 AMS 耗材从打印头退出来。请等喷头冷却到安全温度，并确认退料路径没有阻挡。",
    confirmText: "开始退料",
    danger: false,
    iconName: "layers",
  });
  if (!ok) return;
  await withButton($("unloadFilamentBtn"), async () => {
    try {
      const data = await api("/api/control/filament/unload", { method: "POST" });
      toast(data.message || "已发送退料指令", "success");
      await pollState();
    } catch (error) {
      if (!handleUnauthorized(error)) toast(error.message || "退料失败", "error");
    }
  }, "退料中…");
}

async function handleMaintenanceAction(action, button) {
  if (action === "preheat") {
    await withButton(button, async () => {
      try {
        const data = await api("/api/control/preheat", { method: "POST" });
        toast(data.message || "已开始预热", "success");
        await pollState();
      } catch (error) {
        if (!handleUnauthorized(error)) toast(error.message || "预热失败", "error");
      }
    }, "预热中…");
    return;
  }

  let title = "";
  let message = "";
  let confirmText = "";
  let endpoint = "";
  if (action === "calibrate-bed") {
    title = "开始自动调平？";
    message = "打印头会移动并探测热床。请确认打印板已经放好、热床上没有异物，手离开机器。";
    confirmText = "开始调平";
    endpoint = "/api/control/calibrate";
  } else if (action === "calibrate-vibration") {
    title = "开始震动补偿校准？";
    message = "机器会进行快速移动和检测，声音可能比较大。请确认机器周围没有杂物。";
    confirmText = "开始校准";
    endpoint = "/api/control/calibrate";
  } else if (action === "home") {
    title = "一键归位？";
    message = "打印头会移动到初始位置。归位过程中不要把手放进机器，也不要按住打印头。";
    confirmText = "开始归位";
    endpoint = "/api/control/home";
  } else if (action === "filament-recover") {
    title = "断料恢复，继续打印？";
    message = "请先确认已经补充耗材、喷嘴没有残留。继续后打印机会接着打印当前任务。";
    confirmText = "继续打印";
    endpoint = "/api/control/filament/recover";
  } else {
    return;
  }

  const ok = await confirmDialog({
    title,
    message,
    confirmText,
    danger: action === "home",
    iconName: action === "home" ? "house" : "wrench",
  });
  if (!ok) return;
  await withButton(button, async () => {
    try {
      const body = endpoint.endsWith("/calibrate")
        ? { kind: action === "calibrate-bed" ? "bed" : "vibration" }
        : undefined;
      const data = await api(endpoint, { method: "POST", body });
      toast(data.message || "操作已开始", "success");
      await pollState();
    } catch (error) {
      if (!handleUnauthorized(error)) toast(error.message || "操作失败", "error");
    }
  }, "执行中…");
}

async function handleGcodeSend() {
  const textarea = $("gcodeInput");
  const script = textarea.value.trim();
  if (!script) {
    toast("请先输入 GCode", "warning");
    textarea.focus();
    return;
  }
  if (!S.data?.settings?.gcode_enabled) {
    toast("GCode 控制台总开关没有开启", "warning");
    return;
  }
  const ok = await confirmDialog({
    title: "确认发送 GCode？",
    message: "GCode 会直接控制打印机运动、温度和加热。输错可能导致设备损坏。发送内容会写入操作日志。",
    html: `<code class="modal-code">${esc(script)}</code>`,
    confirmText: "确认发送",
    danger: true,
    iconName: "terminal",
  });
  if (!ok) return;
  await withButton($("gcodeSendBtn"), async () => {
    try {
      const data = await api("/api/gcode", { method: "POST", body: { script } });
      toast(data.message || "GCode 已发送", "success");
      textarea.value = "";
      await pollState();
    } catch (error) {
      if (!handleUnauthorized(error)) toast(error.message || "GCode 发送失败", "error");
    }
  }, "发送中…");
}

/* ------------------------------------------------------------------ */
/* 队列/上传                                                           */
/* ------------------------------------------------------------------ */

function openFilePicker() {
  if (S.uploading) return;
  $("fileInput").click();
}

function bindUploadZone() {
  const zone = $("dropZone");
  const input = $("fileInput");
  zone.addEventListener("click", (event) => {
    if (event.target.closest("#chooseFileBtn")) return;
    openFilePicker();
  });
  zone.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      openFilePicker();
    }
  });
  $("chooseFileBtn").addEventListener("click", (event) => {
    event.stopPropagation();
    openFilePicker();
  });
  input.addEventListener("change", () => {
    const file = input.files?.[0];
    if (file) uploadFile(file);
    input.value = "";
  });
  ["dragenter", "dragover"].forEach((name) => {
    zone.addEventListener(name, (event) => {
      event.preventDefault();
      zone.classList.add("dragging");
    });
  });
  ["dragleave", "drop"].forEach((name) => {
    zone.addEventListener(name, (event) => {
      event.preventDefault();
      zone.classList.remove("dragging");
    });
  });
  zone.addEventListener("drop", (event) => {
    const file = event.dataTransfer?.files?.[0];
    if (file) uploadFile(file);
  });
}

async function uploadFile(file) {
  if (S.uploading) {
    toast("还有一个文件正在上传，请稍等", "warning");
    return;
  }
  if (!file.name.toLowerCase().endsWith(".3mf")) {
    toast("只能上传 .3MF 文件，请先在 Bambu Studio 里切片并导出", "warning", 5000);
    return;
  }
  const maxMb = Number(S.data?.settings?.max_upload_mb || 1024);
  if (file.size > maxMb * 1024 * 1024) {
    toast(`文件太大，当前上限是 ${maxMb} MB`, "error", 5000);
    return;
  }
  S.uploading = true;
  clearTimeout(S.uploadHideTimer);
  $("uploadPanel").classList.remove("hidden");
  $("uploadFileName").textContent = file.name;
  $("uploadStatusText").textContent = "正在上传到面板…";
  $("uploadPercent").textContent = "0%";
  $("uploadProgressBar").style.width = "0%";
  $("chooseFileBtn").disabled = true;
  $("dropZone").setAttribute("aria-busy", "true");

  const form = new FormData();
  form.append("file", file);
  const xhr = new XMLHttpRequest();
  xhr.open("POST", "/api/upload");
  xhr.withCredentials = true;
  xhr.setRequestHeader("X-Requested-With", "BambuPanel");
  xhr.upload.onprogress = (event) => {
    if (!event.lengthComputable) return;
    const percent = Math.min(100, Math.round((event.loaded / event.total) * 100));
    $("uploadPercent").textContent = `${percent}%`;
    $("uploadProgressBar").style.width = `${percent}%`;
    $("uploadStatusText").textContent = percent >= 100 ? "上传完成，正在检查 3MF 文件…" : `正在上传到面板… ${percent}%`;
  };
  xhr.onerror = () => {
    finishUpload();
    toast("上传失败，请确认面板连接正常后重试", "error", 5000);
  };
  xhr.onload = async () => {
    let body = null;
    try {
      body = JSON.parse(xhr.responseText || "{}");
    } catch {
      body = null;
    }
    if (xhr.status === 401) {
      finishUpload();
      showLogin("登录已经过期，请重新输入密码");
      return;
    }
    if (xhr.status < 200 || xhr.status >= 300 || !body?.ok) {
      finishUpload();
      toast(body?.message || `上传失败（${xhr.status}）`, "error", 6000);
      return;
    }
    $("uploadPercent").textContent = "100%";
    $("uploadProgressBar").style.width = "100%";
    $("uploadStatusText").textContent = "文件已上传，等待你确认开始";
    $("chooseFileBtn").disabled = false;
    $("dropZone").removeAttribute("aria-busy");
    S.uploading = false;
    toast("3MF 已上传，请选择打印板和打印板类型", "success", 5000);
    await pollState();
    renderQueue(true);
    $("queueList").scrollIntoView({ behavior: "smooth", block: "start" });
    S.uploadHideTimer = setTimeout(() => $("uploadPanel").classList.add("hidden"), 5000);
  };
  xhr.send(form);
}

function finishUpload() {
  S.uploading = false;
  $("chooseFileBtn").disabled = false;
  $("dropZone").removeAttribute("aria-busy");
  $("uploadStatusText").textContent = "上传没有完成，可以重新选择文件";
}

async function handleQueueChange(event) {
  const target = event.target;
  if (!target.matches("[data-plate-select], [data-bed-select], [data-use-ams]")) return;
  const card = target.closest(".queue-card");
  if (!card) return;
  const id = card.dataset.queueId;
  const item = (S.data?.queue || []).find((entry) => entry.id === id);
  const plateSelect = card.querySelector("[data-plate-select]");
  const plate = Number(plateSelect?.value || item?.selected_plate || 1);
  const bedType = card.querySelector("[data-bed-select]")?.value || "auto";
  const useAms = Boolean(card.querySelector("[data-use-ams]")?.checked);
  try {
    await api(`/api/queue/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: { plate, bed_type: bedType, use_ams: useAms },
    });
    await pollState();
  } catch (error) {
    if (!handleUnauthorized(error)) toast(error.message || "保存任务设置失败", "error");
    await pollState();
  }
}

async function handleQueueClick(event) {
  const actionButton = event.target.closest("[data-action]");
  if (!actionButton) return;
  const card = actionButton.closest(".queue-card");
  if (!card) return;
  const id = card.dataset.queueId;
  const action = actionButton.dataset.action;

  if (action === "cancel-queue") {
    const ok = await confirmDialog({
      title: "取消这条排队任务？",
      message: "只会删除面板里还没开始的任务，不会影响打印机上正在打印的东西。",
      confirmText: "取消任务",
      danger: true,
      iconName: "trash",
    });
    if (!ok) return;
    await withButton(actionButton, async () => {
      try {
        const data = await api(`/api/queue/${encodeURIComponent(id)}`, { method: "DELETE" });
        toast(data.message || "已取消任务", "success");
        S.queueSignature = "";
        await pollState();
      } catch (error) {
        if (!handleUnauthorized(error)) toast(error.message || "取消失败", "error");
      }
    }, "取消中…");
    return;
  }

  if (action === "start-print") {
    if (!S.data) return;
    const item = (S.data.queue || []).find((entry) => entry.id === id);
    const plateSelect = card.querySelector("[data-plate-select]");
    const plate = Number(plateSelect?.value || item?.selected_plate || 1);
    const bedType = card.querySelector("[data-bed-select]")?.value || "auto";
    const useAms = Boolean(card.querySelector("[data-use-ams]")?.checked);
    const bedLeveling = Boolean(card.querySelector("[data-bed-level]")?.checked);
    const name = card.querySelector(".queue-info h3")?.textContent || "这个文件";
    const ok = await confirmDialog({
      title: "确认开始打印？",
      message: `文件：${name}\n打印板：第 ${plate} 板\n打印板类型：${BED_TYPES[bedType] || bedType}\n${useAms ? "耗材：使用 AMS 自动匹配" : "耗材：使用外挂料盘"}\n\n请确认打印板干净、耗材充足、机器周围没有杂物。`,
      confirmText: "确认开始",
      danger: false,
      iconName: "printer",
    });
    if (!ok) return;
    await withButton(actionButton, async () => {
      try {
        const data = await api(`/api/print/start/${encodeURIComponent(id)}`, {
          method: "POST",
          body: {
            plate,
            bed_type: bedType,
            use_ams: useAms,
            bed_leveling: bedLeveling,
            flow_cali: false,
          },
        });
        S.queueSignature = "";
        await pollState();
        showJobModal(data.job.id);
      } catch (error) {
        if (!handleUnauthorized(error)) toast(error.message || "启动打印失败", "error", 6000);
      }
    }, "启动中…");
  }
}

/* ------------------------------------------------------------------ */
/* 设置动作                                                            */
/* ------------------------------------------------------------------ */

async function handlePasswordChange(event) {
  event.preventDefault();
  const errorNode = $("passwordError");
  errorNode.classList.add("hidden");
  const current = $("currentPassword").value;
  const next = $("newPassword").value;
  const confirm = $("confirmPassword").value;
  if (next.length < 8) {
    errorNode.textContent = "新密码至少 8 位";
    errorNode.classList.remove("hidden");
    return;
  }
  if (next !== confirm) {
    errorNode.textContent = "两次输入的新密码不一样";
    errorNode.classList.remove("hidden");
    return;
  }
  await withButton($("passwordBtn"), async () => {
    try {
      const data = await api("/api/settings/password", {
        method: "POST",
        body: { current_password: current, new_password: next },
      });
      $("currentPassword").value = "";
      $("newPassword").value = "";
      $("confirmPassword").value = "";
      toast(data.message || "网页密码已修改", "success", 5000);
      await pollState();
    } catch (error) {
      if (!handleUnauthorized(error)) {
        errorNode.textContent = error.message || "修改密码失败";
        errorNode.classList.remove("hidden");
      }
    }
  }, "保存中…");
}

async function savePreferences(patch, element) {
  if (element) element.dataset.busy = "1";
  try {
    const data = await api("/api/settings/preferences", { method: "POST", body: patch });
    toast(data.message || "设置已保存", "success");
    await pollState();
  } catch (error) {
    if (!handleUnauthorized(error)) toast(error.message || "设置保存失败", "error");
    await pollState();
  } finally {
    if (element) delete element.dataset.busy;
  }
}

async function handleVideoFlip() {
  const select = $("videoFlipSelect");
  await savePreferences({ video_flip: select.value }, select);
}

async function handleAutoReconnect() {
  const toggle = $("autoReconnectToggle");
  await savePreferences({ auto_reconnect: toggle.checked }, toggle);
}

async function handleGcodeToggle() {
  const toggle = $("gcodeToggle");
  const wantEnabled = toggle.checked;
  let password = "";
  if (wantEnabled) {
    const value = await passwordDialog({
      title: "开启 GCode 控制台",
      message: "开启后会出现直接发送 GCode 的输入框，错误指令可能损坏打印机。请输入网页登录密码确认。",
      confirmText: "开启",
    });
    if (value === null) {
      toggle.checked = false;
      return;
    }
    password = value;
  }
  toggle.dataset.busy = "1";
  try {
    const data = await api("/api/settings/gcode", {
      method: "POST",
      body: { enabled: wantEnabled, password },
    });
    toast(data.message || (wantEnabled ? "GCode 控制台已开启" : "GCode 控制台已关闭"), wantEnabled ? "warning" : "success", 5000);
    await pollState();
  } catch (error) {
    toggle.checked = !wantEnabled;
    if (!handleUnauthorized(error)) toast(error.message || "设置失败", "error");
  } finally {
    delete toggle.dataset.busy;
  }
}

async function handleLogout() {
  const ok = await confirmDialog({
    title: "退出登录？",
    message: "退出后需要重新输入网页密码才能控制打印机。",
    confirmText: "退出",
    danger: false,
    iconName: "logOut",
  });
  if (!ok) return;
  try {
    await api("/api/logout", { method: "POST" });
  } catch {
    // 即使网络失败也回到登录页
  }
  showLogin("");
}

/* ------------------------------------------------------------------ */
/* 事件绑定                                                            */
/* ------------------------------------------------------------------ */

function bindEvents() {
  $("loginForm").addEventListener("submit", onLogin);
  $$(".nav-item").forEach((button) => {
    button.addEventListener("click", () => switchPage(button.dataset.nav));
  });
  window.addEventListener("hashchange", () => {
    const page = activePageFromHash();
    if (page !== S.page) switchPage(page, { push: false });
  });
  window.addEventListener("visibilitychange", () => {
    if (!document.hidden && S.session?.authenticated) {
      if (S.page === "home") startCamera();
      pollState();
    } else {
      stopCamera();
    }
  });
  $("refreshBtn").addEventListener("click", () => refreshPrinter($("refreshBtn")));
  $("homeRefreshBtn").addEventListener("click", () => refreshPrinter($("homeRefreshBtn")));

  $("topBannerAction").addEventListener("click", async (event) => {
    const mode = $("topBanner").dataset.mode;
    const button = event.currentTarget;
    setButtonBusy(button, true, "连接中…");
    try {
      if (mode === "web") {
        await pollState();
      } else {
        const data = await api("/api/reconnect", { method: "POST" });
        toast(data.message || "正在重新连接打印机…", "success");
        setTimeout(pollState, 800);
      }
    } catch (error) {
      if (!handleUnauthorized(error)) toast(error.message || "重试失败", "error");
    } finally {
      setButtonBusy(button, false);
      $("topBannerAction").textContent = mode === "web" ? "立即重试" : "重新连接";
    }
  });

  document.addEventListener("click", (event) => {
    const goto = event.target.closest("[data-goto]");
    if (goto) switchPage(goto.dataset.goto);
  });

  $("lightBtn").addEventListener("click", handleLight);
  $("quickPauseBtn").addEventListener("click", handlePauseResume);
  $("quickStopBtn").addEventListener("click", handleStop);
  $("speedGroup").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-speed]");
    if (button && !button.disabled) handleSpeed(button);
  });
  $("fanRange").addEventListener("input", () => {
    setText("fanValue", `${$("fanRange").value}%`);
  });
  $("fanApplyBtn").addEventListener("click", handleFan);
  $("tempApplyBtn").addEventListener("click", handleTemps);

  $("cameraPauseBtn").addEventListener("click", () => {
    if (!S.data?.camera?.enabled) return;
    S.camera.paused = !S.camera.paused;
    if (S.camera.paused) {
      stopCamera();
    } else {
      S.camera.error = "";
      startCamera();
    }
    renderCameraChrome();
  });
  $("cameraShotBtn").addEventListener("click", screenshotCamera);
  $("cameraRefreshBtn").addEventListener("click", async () => {
    S.camera.error = "";
    try {
      await api("/api/camera/refresh", { method: "POST" });
    } catch (error) {
      if (!handleUnauthorized(error)) toast(error.message || "刷新画面失败", "error");
    }
    stopCamera();
    S.camera.paused = false;
    startCamera();
    renderCameraChrome();
    toast("正在重新连接摄像头…", "info");
  });

  $("amsUnits").addEventListener("click", (event) => {
    const button = event.target.closest('[data-action="load-filament"]');
    if (button) handleAmsLoad(button);
  });
  $("unloadFilamentBtn").addEventListener("click", handleAmsUnload);

  $("calibrationActions").addEventListener("click", (event) => {
    const button = event.target.closest("[data-maintain]");
    if (button && !button.disabled) handleMaintenanceAction(button.dataset.maintain, button);
  });
  $("maintenanceActions").addEventListener("click", (event) => {
    const button = event.target.closest("[data-maintain]");
    if (button && !button.disabled) handleMaintenanceAction(button.dataset.maintain, button);
  });
  $("gcodeSendBtn").addEventListener("click", handleGcodeSend);

  bindUploadZone();
  $("queueList").addEventListener("change", handleQueueChange);
  $("queueList").addEventListener("click", handleQueueClick);
  $("refreshHistoryBtn").addEventListener("click", () => loadHistory({ silent: false }));

  $("passwordForm").addEventListener("submit", handlePasswordChange);
  $("videoFlipSelect").addEventListener("change", handleVideoFlip);
  $("autoReconnectToggle").addEventListener("change", handleAutoReconnect);
  $("gcodeToggle").addEventListener("change", handleGcodeToggle);
  $$(".tab[data-log]").forEach((button) => {
    button.addEventListener("click", () => {
      S.logTab = button.dataset.log;
      $$(".tab[data-log]").forEach((item) => item.classList.toggle("active", item === button));
      loadLogs();
    });
  });
  $("refreshLogsBtn").addEventListener("click", loadLogs);
  $("logoutBtn").addEventListener("click", handleLogout);

  $("modalOverlay").addEventListener("click", (event) => {
    if (event.target === $("modalOverlay") && $("modalOverlay").dataset.dismissible === "1") {
      closeModal();
    }
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !$("modalOverlay").classList.contains("hidden")) {
      if ($("modalOverlay").dataset.dismissible === "1") closeModal();
    }
  });
}

async function init() {
  hydrateIcons();
  bindEvents();
  try {
    const session = await api("/api/session");
    S.session = session;
    if (session.authenticated) {
      await enterApp();
    } else {
      showLogin("");
    }
  } catch (error) {
    showLogin("面板还没有启动完成，或者网络暂时不可用。请稍等几秒再刷新页面。");
  }
}

init();
