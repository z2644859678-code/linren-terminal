(function () {
  "use strict";

  var APP_VERSION = "1.0.22";
  var STORAGE_KEY = "linren-terminal-v1";

  var el = {
    app: document.getElementById("app"),
    terminal: document.getElementById("terminal"),
    cmdInput: document.getElementById("cmdInput"),
    sessionList: document.getElementById("sessionList"),
    sessionPhotoInput: document.getElementById("sessionPhotoInput"),
    runState: document.getElementById("runState"),
    apiStatus: document.getElementById("apiStatus"),
    toast: document.getElementById("toast"),
    aiSwitch: document.getElementById("aiSwitch"),
    aiSwitchLabel: document.getElementById("aiSwitchLabel"),
    apiPlatform: document.getElementById("apiPlatform"),
    modelSelect: document.getElementById("modelSelect"),
    apiUrl: document.getElementById("apiUrl"),
    apiKey: document.getElementById("apiKey"),
    phoneModel: document.getElementById("phoneModel"),
    taskPrompt: document.getElementById("taskPrompt"),
    aboutModal: document.getElementById("aboutModal"),
    deleteModal: document.getElementById("deleteModal"),
    deleteMsg: document.getElementById("deleteMsg"),
    stopBtn: document.getElementById("stopBtn"),
    sendBtn: document.getElementById("sendBtn"),
    previewModal: document.getElementById("previewModal"),
    previewCode: document.getElementById("previewCode"),
    btnConfirmPreview: document.getElementById("btnConfirmPreview"),
    btnCancelPreview: document.getElementById("btnCancelPreview"),
    btnClosePreview: document.getElementById("btnClosePreview"),
    dangerModal: document.getElementById("dangerModal"),
    dangerMsg: document.getElementById("dangerMsg"),
    btnCancelDanger: document.getElementById("btnCancelDanger"),
    btnCloseDanger: document.getElementById("btnCloseDanger"),
    btnConfirmDanger: document.getElementById("btnConfirmDanger"),
    rememberKey: document.getElementById("rememberKey"),
    stateBar: document.getElementById("stateBar"),
    logSearch: document.getElementById("logSearch"),
    logCount: document.getElementById("logCount"),
    btnFoldLog: document.getElementById("btnFoldLog"),
    btnGoBottom: document.getElementById("btnGoBottom"),
    taskPanel: document.getElementById("taskPanel"),
    taskMeta: document.getElementById("taskMeta"),
    taskLog: document.getElementById("taskLog"),
    bgCommand: document.getElementById("bgCommand"),
    runStateText: document.getElementById("runStateText"),
    execResult: document.getElementById("execResult"),
    execResultText: document.getElementById("execResultText"),
    metaGuest: document.getElementById("metaGuest"),
    metaSession: document.getElementById("metaSession"),
    apiSheet: document.getElementById("apiSheet"),
    sheetMask: document.getElementById("sheetMask"),
    configBody: document.getElementById("configBody"),
    modelStatus: document.getElementById("modelStatus"),
    modelSearch: document.getElementById("modelSearch"),
    modelManual: document.getElementById("modelManual"),
    stopModal: document.getElementById("stopModal"),
    stopDetail: document.getElementById("stopDetail"),
    stopFeedback: document.getElementById("stopFeedback"),
    deleteRefs: document.getElementById("deleteRefs"),
    advancedModal: document.getElementById("advancedModal"),
    stateFlagsBox: document.getElementById("stateFlagsBox"),
  };

  var state = {
    sessions: [],
    activeId: null,
    pendingDeleteId: null,
    photoTargetId: null,
    busy: false,
    // v1.0.17：运行态只由后端响应 / SSE 事件写入，前端不伪造成功或停止。
    runLevel: "idle",
    runText: "就绪",
    execIndex: 0,
    queueTotal: 0,
    aiStatus: "未启动",
    bgStatus: "无后台会话",
    stopping: false,
    models: [],
    modelFetchState: "idle",
    // v1.0.22：模型来源由「最后一次用户主动操作」决定，避免手动兜底值永久覆盖下拉。
    modelSource: "select",
    restoredModel: "",
  };

  function uid() {
    return "s" + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
  }

  function toast(msg) {
    el.toast.textContent = msg;
    el.toast.classList.add("show");
    clearTimeout(toast._t);
    toast._t = setTimeout(function () {
      el.toast.classList.remove("show");
    }, 1800);
  }

  /** 运行态文本与颜色只由后端真实结果（SSE done、/api/status、/api/stop/status）写入。 */
  function applyRunStatus(level, text, source) {
    state.runLevel = level || "idle";
    state.runText = text || "就绪";
    el.runState.dataset.level = state.runLevel;
    if (el.runStateText) el.runStateText.textContent = state.runText;
    if (el.stateFlagsBox) el.stateFlagsBox.textContent = "[" + (source || "backend") + "] " + state.runText;
  }

  /** 执行结果条：展示后端返回的退出码与错误分类，不自行推断成功。 */
  function setExecResult(r) {
    if (!el.execResult) return;
    r = r || {};
    var cls = r.errorClass || (r.ok ? "success" : "command_failed");
    var benign = (cls === "no_match" || cls === "condition_false");
    var level = (r.ok || benign) ? "ok" : (cls === "timeout_cancelled" ? "warn" : "error");
    el.execResult.dataset.level = level;
    el.execResultText.textContent = "退出码 " + (r.exitCode || 0) + " · " +
      (ERROR_LABELS[cls] || cls) + " · " + (r.blocked ? "依赖拦截" : "后端已返回");
    applyRunStatus(level === "ok" ? "ok" : level,
      (r.ok || benign) ? "已完成" : "异常", "SSE done");
  }

  function setBusy(on, label) {
    state.busy = on;
    if (state.stopping) {
      if (el.sendBtn) el.sendBtn.classList.add("hidden");
      if (el.stopBtn) el.stopBtn.classList.remove("hidden");
      return;
    }
    if (on) {
      // 「运行中」表示已提交，不是结果；结果必须等 SSE done / 后端确认。
      applyRunStatus("busy", label || "运行中", "submit");
    } else {
      refreshRunStatusFromBackend();
    }
    if (el.sendBtn) el.sendBtn.classList.toggle("hidden", !!on);
    if (el.stopBtn) el.stopBtn.classList.toggle("hidden", !on);
  }

  async function refreshRunStatusFromBackend() {
    try {
      var d = await HuskBridge.stopStatus();
      applyRunStatus(d.confirmedStopped ? "idle" : "busy",
        d.confirmedStopped ? "就绪" : "运行中", "GET /api/stop/status");
      if (el.sendBtn) el.sendBtn.classList.toggle("hidden", !d.confirmedStopped);
      if (el.stopBtn) el.stopBtn.classList.toggle("hidden", d.confirmedStopped);
    } catch (e) {
      applyRunStatus("warn", "状态未知（后端未确认）", "status-error");
    }
  }

  function activeSession() {
    for (var i = 0; i < state.sessions.length; i++) {
      if (state.sessions[i].id === state.activeId) return state.sessions[i];
    }
    return null;
  }

  function lineClass(t) {
    switch (t) {
      case "cmd": return "t-cmd";
      case "err": return "t-err";
      case "info": case "ai": return "t-info";
      case "dim": return "t-muted";
      default: return "";
    }
  }

  // P1-3：批量 DOM 更新 + 行数上限 + 底部锚点，避免每条输出触发完整重排与跳动。
  var MAX_LINES = 3000;
  var pendingLines = [], flushScheduled = false, autoFollow = true, folded = false;

  function nearBottom() {
    var b = el.terminal;
    return b.scrollHeight - b.scrollTop - b.clientHeight < 48;
  }

  function makeLine(type, text) {
    var div = document.createElement("div");
    div.className = "t-line " + (lineClass(type) || "");
    div.textContent = text;
    if (folded && String(text).length > 240) div.classList.add("folded");
    return div;
  }

  function applySearch() {
    var kw = (el.logSearch && el.logSearch.value || "").trim().toLowerCase();
    Array.prototype.forEach.call(el.terminal.children, function (n) {
      n.classList.toggle("hit", !!kw && String(n.textContent).toLowerCase().indexOf(kw) >= 0);
    });
  }

  function flushLines() {
    flushScheduled = false;
    var box = el.terminal;
    var follow = autoFollow && nearBottom();
    if (!pendingLines.length) return;
    var frag = document.createDocumentFragment();
    pendingLines.forEach(function (l) { frag.appendChild(makeLine(l.t, l.text)); });
    pendingLines = [];
    box.appendChild(frag);
    while (box.children.length > MAX_LINES) box.removeChild(box.firstChild);
    if (follow) box.scrollTop = box.scrollHeight;
    if (el.logCount) el.logCount.textContent = box.children.length + " 行";
    if (el.btnGoBottom) el.btnGoBottom.classList.toggle("hidden", autoFollow);
    applySearch();
  }

  function scheduleFlush() {
    if (flushScheduled) return;
    flushScheduled = true;
    (window.requestAnimationFrame || function (f) { setTimeout(f, 16); })(flushLines);
  }

  function appendLine(type, text, sess) {
    sess = sess || activeSession();
    if (!sess) return;
    sess.logs.push({ t: type || "ok", text: text });
    if (sess.logs.length > MAX_LINES) sess.logs.splice(0, sess.logs.length - MAX_LINES);
    if (sess.id === state.activeId) {
      pendingLines.push({ t: type || "ok", text: text });
      scheduleFlush();
    }
    scheduleSave();
  }

  function renderTerminal() {
    var sess = activeSession();
    el.terminal.innerHTML = "";
    if (!sess) return;
    var frag = document.createDocumentFragment();
    sess.logs.slice(-MAX_LINES).forEach(function (line) {
      frag.appendChild(makeLine(line.t, line.text));
    });
    el.terminal.appendChild(frag);
    autoFollow = true;
    el.terminal.scrollTop = el.terminal.scrollHeight;
    if (el.logCount) el.logCount.textContent = el.terminal.children.length + " 行";
    applySearch();
  }

  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  function initialOf(name) {
    var n = (name || "?").trim();
    return n ? n.charAt(0).toUpperCase() : "?";
  }

  function shortTime(ts) {
    if (!ts) return "";
    var d = new Date(ts), now = new Date();
    var p = function (n) { return (n < 10 ? "0" : "") + n; };
    if (d.toDateString() === now.toDateString()) return p(d.getHours()) + ":" + p(d.getMinutes());
    return (d.getMonth() + 1) + "/" + d.getDate();
  }

  function closeSessionMenus() {
    Array.prototype.forEach.call(document.querySelectorAll(".session-actions"), function (n) {
      n.remove();
    });
  }

  function renderSessions() {
    el.sessionList.innerHTML = "";
    var list = state.sessions.slice().sort(function (a, b) {
      return (b.pinned ? 1 : 0) - (a.pinned ? 1 : 0) || (b.createdAt || 0) - (a.createdAt || 0);
    });
    list.forEach(function (s) {
      var card = document.createElement("div");
      card.className = "session-card" + (s.id === state.activeId ? " active" : "") +
        (s.pinned ? " pinned" : "");

      var name = document.createElement("span");
      name.className = "session-name";
      name.textContent = s.name;

      var sub = document.createElement("span");
      sub.className = "session-sub";
      sub.textContent = String(s.id).slice(-8) + " · " + (shortTime(s.updatedAt || s.createdAt) || "刚刚");

      var menu = document.createElement("button");
      menu.type = "button";
      menu.className = "session-menu";
      menu.title = "会话操作";
      menu.setAttribute("aria-label", "会话操作");
      menu.textContent = "⋯";
      menu.addEventListener("click", function (e) {
        e.stopPropagation();
        var exist = card.querySelector(".session-actions");
        closeSessionMenus();
        if (exist) return;
        var box = document.createElement("div");
        box.className = "session-actions";
        [["内联重命名", function () { closeSessionMenus(); beginRename(s, name); }],
         [s.pinned ? "取消置顶" : "置顶会话", function () {
           s.pinned = !s.pinned; closeSessionMenus(); renderSessions(); scheduleSave();
           toast(s.pinned ? "已置顶" : "已取消置顶");
         }],
         ["删除会话", function () { closeSessionMenus(); openDelete(s.id); }]
        ].forEach(function (item) {
          var b = document.createElement("button");
          b.type = "button";
          if (item[0] === "删除会话") b.className = "danger";
          b.textContent = item[0];
          b.addEventListener("click", function (ev) { ev.stopPropagation(); item[1](); });
          box.appendChild(b);
        });
        card.appendChild(box);
      });

      card.appendChild(name);
      card.appendChild(sub);
      card.appendChild(menu);
      card.addEventListener("click", function () { closeSessionMenus(); switchSession(s.id); });

      var timer = null;
      card.addEventListener("touchstart", function () {
        timer = setTimeout(function () { beginRename(s, name); }, 550);
      }, { passive: true });
      ["touchend", "touchmove", "mouseup", "mouseleave"].forEach(function (ev) {
        card.addEventListener(ev, function () { clearTimeout(timer); });
      });
      card.addEventListener("mousedown", function () {
        timer = setTimeout(function () { beginRename(s, name); }, 550);
      });
      el.sessionList.appendChild(card);
    });
  }

  function beginRename(s, nameSpan) {
    var input = document.createElement("input");
    input.className = "rename-input";
    input.value = s.name;
    input.maxLength = 24;
    nameSpan.replaceWith(input);
    input.focus();
    input.select();

    function commit() {
      var next = input.value.trim() || "未命名会话";
      s.name = next;
      s.updatedAt = Date.now();
      renderSessions();
      renderTerminal();
      scheduleSave();
      toast("已改名");
    }
    input.addEventListener("keydown", function (e) {
      if (e.key === "Enter") { e.preventDefault(); commit(); }
      if (e.key === "Escape") { renderSessions(); }
    });
    input.addEventListener("blur", commit);
  }

  function createSession(name) {
    var n = state.sessions.length + 1;
    var s = {
      id: uid(),
      name: name || "会话 " + n,
      logs: [],
      photoDataUrl: "",
      photoName: "",
      pinned: false,
      firstCommandNamed: false,
      huskSessionId: uid(),
      createdAt: Date.now(),
      updatedAt: Date.now(),
    };
    s.logs.push({ t: "dim", text: "# " + s.name + " 已创建 · LinRen终端 " + APP_VERSION });
    state.sessions.push(s);
    state.activeId = s.id;
    renderSessions();
    renderTerminal();
    scheduleSave();
    // 注册到后端会话资源表：共享组件引用计数 +1，并绑定该会话的 agent 状态。
    HuskBridge.setSessionId(s.huskSessionId);
    HuskBridge.registerSession(s.huskSessionId).catch(function () {});
    updateMeta();
    return s;
  }

  function switchSession(id) {
    state.activeId = id;
    var s = activeSession();
    if (s && s.huskSessionId) {
      HuskBridge.setSessionId(s.huskSessionId);
      HuskBridge.registerSession(s.huskSessionId).catch(function () {});
    }
    updateMeta();
    renderSessions();
    renderTerminal();
    collapsePanel();
  }

  function findSession(id) {
    for (var i = 0; i < state.sessions.length; i++) {
      if (state.sessions[i].id === id) return state.sessions[i];
    }
    return null;
  }

  function openDelete(id) {
    state.pendingDeleteId = id;
    el.deleteRefs.textContent = "共享插件引用计数：查询中…";
    el.deleteModal.classList.remove("hidden");
    HuskBridge.sessions().then(function (d) {
      el.deleteRefs.textContent = "调试 · sharedPluginRefs=" + d.sharedPluginRefs +
        " · 会话数=" + ((d.sessions || []).length) + " · sharedRefs=" +
        JSON.stringify(d.sharedRefs || {});
    }).catch(function (e) {
      el.deleteRefs.textContent = "引用计数查询失败（不影响是否删除的决定）：" + (e.message || e);
    });
  }

  async function confirmDelete() {
    var id = state.pendingDeleteId;
    if (!id) { el.deleteModal.classList.add("hidden"); return; }
    var target = findSession(id);
    var sid = (target && target.huskSessionId) || HuskBridge.sessionId();
    try {
      var res = await HuskBridge.deleteSession(sid);
      var d = await res.json().catch(function () { return {}; });
      if (!res.ok || !d.ok) throw new Error(d.error || ("HTTP " + res.status));
      el.deleteRefs.textContent = "删除完成 · sharedPluginRefs=" + d.sharedPluginRefs +
        " · 共享释放=" + d.sharedReleased + " · " + (d.adviseText || "");
      appendLine("info", "# 后端已销毁私有资源：sharedPluginRefs=" + d.sharedPluginRefs +
        "，sharedReleased=" + d.sharedReleased);
      state.sessions = state.sessions.filter(function (s) { return s.id !== id; });
      if (!state.sessions.length) createSession("会话 1");
      else if (state.activeId === id) {
        state.activeId = state.sessions[0].id;
        switchSession(state.activeId);
      }
      state.pendingDeleteId = null;
      renderSessions();
      renderTerminal();
      scheduleSave();
      toast("会话已删除（共享组件保留）");
      el.deleteModal.classList.add("hidden");
    } catch (e) {
      el.deleteRefs.textContent = "删除失败，本地会话保留：" + (e.message || e);
      appendLine("err", "会话删除失败（本地会话保留）：" + (e.message || e));
      toast("删除失败，会话保留");
    }
  }

  // 兼容旧调用点：面板语义已改为「窄屏底部上滑 API 弹窗 / 宽屏右栏卡片」。
  function expandPanel() { openSheet(); }
  function collapsePanel() { closeSheet(); }
  function togglePanel() { toggleSheet(); }

  function isAiOn() { return el.aiSwitch.classList.contains("on"); }

  function getConfig() {
    return {
      platform: el.apiPlatform.value,
      // 只有用户显式手动输入（source=manual）才让兜底框优先；否则一律用下拉的列表内完整 ID。
      model: (state.modelSource === "manual" && el.modelManual && el.modelManual.value.trim())
        || el.modelSelect.value
        || (el.modelManual && el.modelManual.value.trim()),
      apiUrl: el.apiUrl.value.trim(),
      apiKey: el.apiKey.value.trim(),
      phoneModel: el.phoneModel.value,
      taskPrompt: el.taskPrompt.value,
      aiEnabled: isAiOn(),
    };
  }

  function applyPlatformDefaults() {
    var d = AIClient.platformDefaults(el.apiPlatform.value);
    if (!el.apiUrl.value || el.apiUrl.dataset.autofill !== "0") {
      el.apiUrl.value = d.baseUrl;
      el.apiUrl.dataset.autofill = "1";
    }
    // 模型列表不写死：完全来自 {baseUrl}/models，平台默认值只影响 BaseURL。
  }

  /* v1.0.21：测试按钮门禁。规则与 AIClient.testConnection 的二次防线完全相同，
   * 都基于同一个 getConfig() 快照，确保测试 / 拉取模型 / 对话使用同一套
   * Base URL、API Key、模型 ID。 */
  var OFF_LIST_HINT = "当前 ID 不在 /models 返回列表中，建议从下拉选择";

  /** 模型 ID 是否命中服务商 /models 返回的完整 ID 列表。 */
  function modelInList(id) {
    return !!id && state.models.indexOf(id) >= 0;
  }

  function refreshTestGate() {
    var btn = document.getElementById("btnTest");
    if (!btn || !window.AIClient || !AIClient.validateModelId) return null;
    var v = AIClient.validateModelId(getConfig(), state.models);
    // 已拉取过列表却仍用列表外 ID：保留手动兜底，但明确提示风险，不再静默放行。
    var offList = v.ok && state.models.length > 0 && !modelInList(v.model);
    btn.disabled = !v.ok;
    btn.title = v.ok
      ? (offList ? OFF_LIST_HINT : "测试连通（当前 Base URL / 密钥 / 模型 ID）")
      : (v.suggest || (v.error && v.error.reason) || AIClient.gateHint);
    if (!v.ok) {
      el.apiStatus.className = "status-line err";
      el.apiStatus.dataset.kind = "model";
      el.apiStatus.textContent = v.error.reason;
      el.apiStatus.title = v.error.reason;
    } else if (offList) {
      el.apiStatus.className = "status-line err";
      el.apiStatus.dataset.kind = "model";
      el.apiStatus.textContent = OFF_LIST_HINT;
      el.apiStatus.title = OFF_LIST_HINT;
    } else if (el.apiStatus.dataset.kind === "model") {
      el.apiStatus.className = "status-line";
      el.apiStatus.dataset.kind = "";
      el.apiStatus.textContent = "未测试";
      el.apiStatus.title = "";
    }
    return v;
  }

  /** Base URL 误填 /chat/completions 时给出与说明一致的提示。 */
  function baseUrlIssue(cfg) {
    if (!cfg || !cfg.apiUrl) return "未配置 API BaseURL";
    if (/\/chat\/completions/i.test(cfg.apiUrl))
      return "网络或地址错误 · 填写到 /v1，不要包含 /chat/completions";
    return "";
  }

  var saveTimer = null;
  function scheduleSave() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(persist, 300);
  }

  function persist() {
    var cfg = getConfig();
    // 密钥默认不落盘：只在用户显式勾选"记住密钥"时才写入 localStorage。
    if (!el.rememberKey || !el.rememberKey.checked) cfg.apiKey = "";
    var data = {
      version: APP_VERSION,
      config: cfg,
      sessions: state.sessions,
      activeId: state.activeId,
    };
    try { localStorage.setItem(STORAGE_KEY, JSON.stringify(data)); } catch (e) {}
  }

  function restore() {
    try {
      var raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return false;
      var data = JSON.parse(raw);
      if (data.config) {
        var c = data.config;
        if (c.platform) el.apiPlatform.value = c.platform;
        if (c.model && el.modelManual) {
          el.modelManual.value = c.model;
          // 旧值先暂存：只有命中 /models 返回列表才采纳，避免把别家服务商的 ID 带进请求。
          state.restoredModel = String(c.model);
        }
        if (c.apiUrl) { el.apiUrl.value = c.apiUrl; el.apiUrl.dataset.autofill = "0"; }
        if (c.apiKey) {
          el.apiKey.value = c.apiKey;
          if (el.rememberKey) el.rememberKey.checked = true; // 兼容旧版已存密钥
        }
        if (c.taskPrompt) el.taskPrompt.value = c.taskPrompt;
        if (c.aiEnabled === false) {
          el.aiSwitch.classList.remove("on");
          el.aiSwitch.setAttribute("aria-checked", "false");
          el.aiSwitchLabel.textContent = "关闭";
        }
      }
      if (data.sessions && data.sessions.length) {
        state.sessions = data.sessions.map(function (sess) {
          sess.photoDataUrl = sess.photoDataUrl || "";
          sess.photoName = sess.photoName || "";
          sess.pinned = !!sess.pinned;
          sess.firstCommandNamed = !!sess.firstCommandNamed;
          sess.huskSessionId = sess.huskSessionId || uid();
          sess.updatedAt = sess.updatedAt || sess.createdAt || Date.now();
          return sess;
        });
        state.activeId = data.activeId || data.sessions[0].id;
        return true;
      }
    } catch (e) {}
    return false;
  }

  // 快捷动作 -> guest 内命令序列。全部走 linren-agent，不依赖任何原生插件。
  var ERROR_LABELS = {
    success: "成功",
    no_match: "无匹配（退出码 1，正常查询空结果）",
    condition_false: "条件为假（退出码 1，正常空输出）",
    usage_error: "命令用法或参数错误（2）",
    syntax_error: "shell 语法错误（2）",
    command_failed: "命令返回非 0（业务失败，非系统故障）",
    command_not_found: "命令不存在（127，未安装或不在 PATH）",
    permission_denied: "权限不足或不可执行（126）",
    dependency_missing: "依赖缺失（Python 模块或库）",
    network_failed: "网络失败（DNS/连接/超时）",
    resource_exhausted: "磁盘或内存不足",
    interrupted: "用户中断（130）或被 SIGTERM（143）",
    timeout_cancelled: "超时或已取消（124）",
    signal_terminated: "被信号终止（128+N）",
    killed_oom: "进程被 SIGKILL（137，可能 OOM）",
    system_fatal: "系统级致命错误（fork/dpkg/libc），禁止继续自动部署",
    dependency_blocked: "依赖未满足，执行器已拦截后续步骤",
    protocol_error: "后端协议错误（HTTP 层，非 guest 执行失败）",
  };

  var QUICK_ACTIONS = {
    update:  ["apt update -y 2>&1 | tail -12"],
    pkgs:    ["apt list --installed 2>/dev/null | head -15"],
    addr:    ["hostname -I 2>/dev/null || true", "cat /etc/hostname"],
    sysinfo: ["head -3 /etc/os-release", "cat /etc/husk/runtime-identity 2>/dev/null || true", "uptime"],
    svc:     ["ps -eo user,pid,comm | grep -E 'husk-init|linren|gnome-shell|bash' | grep -v grep | head -12 || true"],
    diag:    [
      "echo shell-ok",
      "true; echo exit=$?",
      "bash -c 'echo child-ok'",
      "sleep 1 & echo bg=$!; wait",
      "ls -l /usr/bin/dpkg /usr/bin/apt-get /lib/ld-linux-aarch64.so.1",
      "dpkg --audit 2>&1 | head -20",
    ],
  };

  async function runQuick(action) {
    if (state.busy) { toast("任务进行中…"); return; }
    if (action === "clear") {
      var sess = activeSession();
      if (sess) {
        sess.logs = [{ t: "dim", text: "# 终端已清空" }];
        renderTerminal();
        scheduleSave();
      }
      return;
    }
    var cmds = QUICK_ACTIONS[action];
    if (!cmds) { toast("未知操作"); return; }
    await runCommandSequence(cmds, { intent: "shell" });
  }

  /** 危险命令二次确认（服务端独立校验，这里只负责交互）。 */
  function askDanger(cmds) {
    return new Promise(function (resolve) {
      el.dangerMsg.textContent = "以下命令可能造成不可逆破坏：\n\n" + cmds.join("\n") + "\n\n确认继续？";
      el.dangerModal.classList.remove("hidden");
      function done(v) {
        el.dangerModal.classList.add("hidden");
        el.btnConfirmDanger.onclick = null;
        el.btnCancelDanger.onclick = null;
        el.btnCloseDanger.onclick = null;
        resolve(v);
      }
      el.btnConfirmDanger.onclick = function () { done(true); };
      el.btnCancelDanger.onclick = function () { done(false); };
      el.btnCloseDanger.onclick = function () { done(false); };
    });
  }

  // ---------- 底层硬性规则：只有明确标记的命令才能进入 shell 队列 ----------
  var PLACEHOLDER_RE = /<[^>\n]+>|＜[^＞\n]+＞|\$\{[^}\n]+\}|\{\{[^}\n]+\}\}|缺失包名|请输入包名|示例命令|TODO/;
  function isExecutableCommand(text) {
    var s = String(text == null ? "" : text).trim();
    if (!s) return { ok: false, reason: "空命令" };
    if (PLACEHOLDER_RE.test(s))
      return { ok: false, reason: "占位提示文字（<缺失包名> 等）不能作为可执行命令" };
    if (/^[\{\[]/.test(s)) {
      try { JSON.parse(s); return { ok: false, reason: "JSON 文本禁止送入 shell 命令队列" }; }
      catch (e) { /* 不是完整 JSON，继续按 shell 特征判断 */ }
    }
    var lines = s.split("\n").filter(function (l) {
      return l.trim() && !/^\s*#/.test(l);
    });
    if (!lines.length) return { ok: false, reason: "只有注释，不是可执行命令" };
    var first = lines[0].trim();
    var looksShell = /^(?:sudo\s+|env\s+|[A-Z][A-Z_]*=\S+\s+)*[A-Za-z0-9_.\/:~-]+(?:\s|$)/.test(first) ||
      /^[.$~]/.test(first) || /[|;&<>]/.test(first);
    var natural = /[\u4e00-\u9fa5]{6,}|[。！？，；]$/.test(first) ||
      /^(请|帮我|能否|可以|我想|建议|说明|注意|以下是|如下|首先|然后|最后|计划|步骤|原因|结论|下一步|总结一下)/.test(first);
    if (!looksShell) return { ok: false, reason: "自然语言 / 提示文本禁止送入 shell 命令队列" };
    if (natural && !/^(echo|printf|cat|grep|sed|awk)\s/.test(first))
      return { ok: false, reason: "自然语言说明不是明确标记的命令" };
    return { ok: true };
  }
  function guardCommands(commands) {
    var bad = [];
    (commands || []).forEach(function (c, i) {
      var v = isExecutableCommand(c);
      if (!v.ok) bad.push("第 " + (i + 1) + " 条：" + v.reason + " → " + String(c).slice(0, 80).replace(/\n/g, " ↵ "));
    });
    return bad;
  }

  /** 把命令投递到 Husk guest 内的 linren-agent，并流式回显输出。 */
  async function runCommandSequence(commands, opts) {
    opts = opts || {};
    if (opts.intent !== "shell") {
      appendLine("err", "# 拦截：命令未标记 intent=shell，禁止提交执行");
      return { ok: false, blocked: true, errorClass: "protocol_error" };
    }
    var bad = guardCommands(commands || []);
    if (bad.length) {
      bad.forEach(function (b) { appendLine("err", "# 命令队列拦截：" + b); });
      appendLine("dim", "# 只有明确标记的命令才提交执行；占位提示文字 <缺失包名> 不可执行");
      return { ok: false, blocked: true, errorClass: "protocol_error" };
    }
    state.queueTotal = (commands || []).length;
    state.execIndex = 0;
    setBusy(true, "执行中");
    var startedAt = Date.now();
    try {
      var result = await HuskBridge.executeSequence(commands || [], function (chunk) {
        if (chunk.stream === "cmd") {
          state.execIndex++;
          String(chunk.data).replace(/\s+$/, "").split("\n").forEach(function (line, idx) {
            appendLine("cmd", (idx === 0 ? "$ " : "  ") + line);
          });
        } else if (chunk.data) {
          String(chunk.data).replace(/\s+$/, "").split("\n").forEach(function (line) {
            appendLine(chunk.stream === "stderr" ? "err" : "ok", line);
          });
        }
      }, opts);
      if (result && result.needsConfirm) {
        setBusy(false);
        appendLine("err", "# 检测到危险命令，需要确认");
        var ok = await askDanger(result.commands || []);
        if (ok) {
          await runCommandSequence(commands, { confirm: true, intent: "shell" });
          return;
        }
        appendLine("dim", "# 已取消执行");
        return;
      }
      if (result) {
        setExecResult(result);   // 结果条与状态颜色来自后端 done 帧，不伪造
        var ms = Date.now() - startedAt;
        var cls = result.errorClass || (result.ok ? "success" : "command_failed");
        var benign = (cls === "no_match" || cls === "condition_false");
        appendLine(result.ok ? "dim" : (benign ? "info" : "err"),
          "# 退出码 " + (result.exitCode || 0) + " · " + (ERROR_LABELS[cls] || cls) + " · " + ms + "ms");
        if (result.stoppedEarly && !result.blocked && !benign) {
          appendLine("dim", "# 失败即停：第 " + (result.stoppedAt + 1) + " 条失败，后续 " +
            Math.max(0, (commands || []).length - result.stoppedAt - 1) + " 条未执行");
        }
        if (result.blockedBy) {
          appendLine("err", "# 依赖拦截：" + (result.blockedBy.reason || "前置步骤未通过") +
            " · 原命令：" + (result.blockedBy.blockedCommand || ""));
        }
        if (result.results && result.results.length) {
          var last = result.results[result.results.length - 1];
          if (last && last.recovery && last.recovery.length) {
            appendLine("dim", "# 建议恢复：" + last.recovery.join(" ; "));
          }
        }
        var help = HuskBridge.formatIpHelp(result.ips, result.urls, result);
        if (help) appendLine(result.blocked ? "err" : "info", help);
        // 二次验证：只有 /api/probe 确认端口真的在监听才提示可打开
        if (!result.blocked && result.serviceUrls && result.serviceUrls.length) {
          Promise.all(result.serviceUrls.map(function (u) {
            var m = /:(\d+)/.exec(u);
            return m ? HuskBridge.probePort(Number(m[1])).catch(function () { return { listening: false }; })
                     : Promise.resolve({ listening: false });
          })).then(function (probes) {
            probes.forEach(function (p, i) {
              appendLine(p.listening ? "info" : "dim",
                "# 端口检测 " + result.serviceUrls[i] + "：" + (p.listening ? "已监听，可访问" : "未监听，暂不可访问"));
            });
          }).catch(function () {});
        }
      }
    } catch (e) {
      el.execResult.dataset.level = "error";
      el.execResultText.textContent = e && e.protocolError
        ? ("HTTP " + e.status + " · 后端协议错误（非 guest 执行失败）")
        : "后端不可用 · 等待后端确认";
      applyRunStatus("error", "异常", e && e.protocolError ? "HTTP error" : "backend-error");
      if (e && e.protocolError) {
        appendLine("err", "# 后端协议错误（HTTP " + e.status + "，非 guest 执行失败）：" + (e.message || e));
        appendLine("dim", "# 字段：" + (e.payload && e.payload.field || "未知") +
          "；上限：" + (e.payload && e.payload.limit || "未知") +
          "；提交路径 POST /api/exec");
      } else {
        appendLine("err", "后端不可用：" + (e.message || e));
        appendLine("dim", "# 请确认 linren-agent 在 127.0.0.1:8765 运行且 /api/status 可达");
      }
    } finally {
      setBusy(false);
    }
  }

  function autoSizeInput() {
    var t = el.cmdInput;
    if (!t) return;
    t.style.height = "auto";
    t.style.height = Math.min(160, Math.max(36, t.scrollHeight)) + "px";
  }

  /** 多行脚本发送前预览：显示实际将投递的原始文本，不在这里做任何换行归一化。 */
  function askPreview(raw) {
    return new Promise(function (resolve) {
      el.previewCode.textContent = raw;
      el.previewModal.classList.remove("hidden");
      function done(v) {
        el.previewModal.classList.add("hidden");
        el.btnConfirmPreview.onclick = null;
        el.btnCancelPreview.onclick = null;
        el.btnClosePreview.onclick = null;
        resolve(v);
      }
      el.btnConfirmPreview.onclick = function () { done(true); };
      el.btnCancelPreview.onclick = function () { done(false); };
      el.btnClosePreview.onclick = function () { done(false); };
    });
  }

  /** 在终端逐行回显命令，保留原始换行（不把多行合并为一行）。 */
  function echoCommand(raw) {
    String(raw).replace(/\s+$/, "").split("\n").forEach(function (line, idx) {
      appendLine("cmd", (idx === 0 ? "> " : "  ") + line);
    });
  }

  async function onSend() {
    // 多行脚本模式：保留原始换行，绝不替换 \n 为空格，也不只取第一行。
    var raw = String(el.cmdInput.value || "").replace(/^\n+|\n+$/g, "");
    if (!raw.trim()) return;
    if (state.busy) { toast("请等待当前任务完成"); return; }
    // 底层硬性规则：占位提示 / JSON 既不能执行，也不能交给 AI 规划器变成命令。
    if (PLACEHOLDER_RE.test(raw) || /^[\{\[]/.test(raw.trim())) {
      appendLine("err", "# 命令队列拦截：占位提示文字或 JSON 不能作为可执行命令，也不交给 AI 规划器");
      el.cmdInput.value = "";
      autoSizeInput();
      return;
    }
    if (raw.indexOf("\n") >= 0) {
      var ok = await askPreview(raw);
      if (!ok) return;
    }
    el.cmdInput.value = "";
    autoSizeInput();
    echoCommand(raw);

    // 会话默认名称取用户首条指令摘要（仅首次，且只用于命名，不进命令队列）。
    var sess = activeSession();
    if (sess && !sess.firstCommandNamed) {
      sess.firstCommandNamed = true;
      sess.name = raw.replace(/\s+/g, " ").trim().slice(0, 18) || "未命名会话";
      sess.updatedAt = Date.now();
      renderSessions();
      scheduleSave();
    }

    if (!isAiOn()) {
      // 单条多行脚本原样交给 /bin/bash -lc 执行；换行不会变成空格。
      await runCommandSequence([raw], { intent: "shell" });
      return;
    }

    state.aiStatus = "AI 规划中";
    if (!isExecutableCommand(raw).ok) {
      appendLine("dim", "# 命令队列拦截：自然语言 / 提示文本不作为命令提交（仅作 AI 提示词）");
    }
    setBusy(true, "AI规划中");
    appendLine("ai", "AI 正在根据你的描述整理方案…");
    var cfg = getConfig();
    try {
      var plan = await AIClient.planCommands(cfg, raw, cfg.phoneModel);
      if (plan.error) appendLine("err", "API 提示：" + plan.error);
      appendLine("ai", plan.plan || "计划已生成");
      if (plan.source === "local") {
        // 未配置密钥时不把自然语言间接映射成命令执行：只展示计划，不提交队列。
        appendLine("dim", "# 本地规则模式仅生成计划，未提交命令（只有明确标记的命令才提交执行）");
        appendLine("dim", "# 如需执行：关闭 AI 开关直接输入命令，或配置密钥由 AI 返回结构化步骤");
        state.aiStatus = "仅生成计划，未提交";
        setBusy(false);
        return;
      }
      if (plan.commands && plan.commands.length) {
        appendLine("dim", "# 将顺序执行 " + plan.commands.length + " 条命令（前一条失败即停）");
        plan.commands.forEach(function (c) { appendLine("dim", "  · " + c.replace(/\n/g, " ↵ ")); });
        state.aiStatus = "计划已生成 · 执行中";
        setBusy(true, "执行中");
        await runCommandSequence(plan.commands, { intent: "shell" });
      } else {
        appendLine("err", "未解析到可执行命令");
        state.aiStatus = "无可执行命令";
        setBusy(false);
      }
      state.aiStatus = "已完成";
    } catch (e) {
      appendLine("err", "AI 失败：" + (e.message || e));
      state.aiStatus = "已中止或失败";
      setBusy(false);
    }
  }

  // ---------- 分层状态条 ----------
  var layers = {
    guest: { label: "guest", level: "idle", text: "检测中" },
    agent: { label: "HTTP", level: "idle", text: "检测中" },
    session: { label: "会话", level: "idle", text: "未绑定" },
    submit: { label: "提交", level: "idle", text: "待提交" },
    exec: { label: "执行", level: "idle", text: "空闲" },
    result: { label: "结果", level: "idle", text: "无" },
    protocol: { label: "协议", level: "idle", text: "正常" },
  };

  // 状态条只显示简洁英文短词（guest / agent / http …）；完整中文说明保留在 title。
  // level 仍由后端 status / SSE 驱动，展示文案不伪造状态。
  var LAYER_EN = {
    guest: "guest", agent: "agent", session: "http",
    submit: "submit", exec: "exec", result: "result", protocol: "protocol"
  };
  function shortState(k, s) {
    if (s.level === "error") return "down";
    if (s.level === "ok") return (k === "guest" || k === "agent") ? "connected" : "ok";
    if (s.level === "busy" || s.level === "stopping") return "busy";
    if (s.level === "warn") return "warn";
    return "idle";
  }
  function renderStates() {
    if (!el.stateBar) return;
    el.stateBar.innerHTML = "";
    Object.keys(layers).forEach(function (k) {
      var s = layers[k];
      var chip = document.createElement("span");
      chip.className = "state-chip " + (s.level === "idle" ? "" : s.level);
      chip.title = s.label + "·" + s.text;
      chip.textContent = (LAYER_EN[k] || k) + " " + shortState(k, s);
      el.stateBar.appendChild(chip);
    });
  }

  function setState(layer, level, text) {
    if (!layers[layer]) return;
    layers[layer].level = level;
    layers[layer].text = text;
    renderStates();
    if (el.stateFlagsBox) {
      el.stateFlagsBox.textContent = Object.keys(layers).map(function (k) {
        return k + "=" + layers[k].text;
      }).join(" · ");
    }
  }

  // ---------- 日志工具：滚动锚点 / 搜索 / 复制 / 导出 / 折叠 ----------
  function logText() {
    var s = activeSession();
    return s ? s.logs.map(function (l) { return l.text; }).join("\n") : "";
  }

  function bindLogTools() {
    el.terminal.addEventListener("scroll", function () {
      autoFollow = nearBottom();
      if (el.btnGoBottom) el.btnGoBottom.classList.toggle("hidden", autoFollow);
    });
    el.logSearch.addEventListener("input", applySearch);
    document.getElementById("btnCopyLog").addEventListener("click", function () {
      var cm = navigator.clipboard;
      if (cm && cm.writeText) cm.writeText(logText()).then(function () { toast("日志已复制"); });
      else toast("当前环境不支持直接复制");
    });
    document.getElementById("btnExportLog").addEventListener("click", function () {
      try {
        var blob = new Blob([logText()], { type: "text/plain;charset=utf-8" });
        var a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = "linren-log-" + Date.now() + ".txt";
        a.click();
        setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
        toast("日志已导出");
      } catch (e) { toast("导出失败"); }
    });
    el.btnFoldLog.addEventListener("click", function () {
      folded = !folded;
      Array.prototype.forEach.call(el.terminal.children, function (n) {
        n.classList.toggle("folded", folded && n.textContent.length > 240);
      });
      el.btnFoldLog.textContent = folded ? "展开长输出" : "折叠长输出";
    });
    el.terminal.addEventListener("click", function (e) {
      if (e.target && e.target.classList && e.target.classList.contains("folded"))
        e.target.classList.remove("folded");
    });
    el.btnGoBottom.addEventListener("click", function () {
      autoFollow = true;
      el.terminal.scrollTop = el.terminal.scrollHeight;
      el.btnGoBottom.classList.add("hidden");
    });
  }

  // ---------- 后台任务 / 锁诊断 / dpkg 恢复 ----------
  var activeTaskId = null;

  function taskLine(t) {
    if (!t) return "";
    return "task=" + t.taskId.slice(0, 8) + " status=" + t.status + " phase=" + t.phase +
      " pid=" + (t.pid || "-") + " running=" + t.running + " " +
      Math.round((t.elapsedMs || 0) / 1000) + "s exit=" + (t.exitCode === null ? "-" : t.exitCode) +
      " class=" + (t.errorClass || "-") + "\n  cmd: " + String(t.command || "").slice(0, 160);
  }

  async function refreshTasks() {
    try {
      var d = await HuskBridge.listTasks();
      var list = d.tasks || [];
      var running = list.filter(function (t) { return t.running; });
      if (running.length) activeTaskId = running[0].taskId;
      state.bgStatus = running.length
        ? (running.length + " 个后台任务运行中 · phase=" + (running[0].phase || "unknown"))
        : "无运行中的后台任务";
      el.taskMeta.textContent = list.length
        ? list.slice(0, 8).map(taskLine).join("\n")
        : "无后台任务记录";
      return list;
    } catch (e) {
      el.taskMeta.textContent = "任务状态查询失败：" + (e.message || e);
      return [];
    }
  }

  async function showTaskLog() {
    if (!activeTaskId) { toast("没有选中的任务"); return; }
    try {
      var d = await HuskBridge.getTaskLog(activeTaskId, 200);
      var t = d.task || {};
      el.taskLog.textContent = taskLine(t) + "\n--- 日志尾部 ---\n" + (t.logTail || "(空)");
    } catch (e) { el.taskLog.textContent = "日志读取失败：" + (e.message || e); }
  }

  function bindTaskTools() {
    document.getElementById("btnToggleTasks").addEventListener("click", function () {
      el.taskPanel.classList.toggle("hidden");
      if (!el.taskPanel.classList.contains("hidden")) refreshTasks();
    });
    document.getElementById("btnRefreshTasks").addEventListener("click", refreshTasks);
    document.getElementById("btnTaskLog").addEventListener("click", showTaskLog);
    document.getElementById("btnStartBg").addEventListener("click", async function () {
      var cmd = el.bgCommand.value.trim();
      if (!cmd) { toast("请输入长任务命令"); return; }
      try {
        var b = await HuskBridge.startBackground(cmd);
        activeTaskId = b.taskId;
        appendLine("info", "# 后台任务已启动：" + b.taskId + " PID=" + b.pid + " 日志=" + b.logFile);
        toast("后台任务已启动");
        await refreshTasks();
      } catch (e) { appendLine("err", "后台任务启动失败：" + (e.message || e)); }
    });
    document.getElementById("btnCancelBg").addEventListener("click", async function () {
      if (!activeTaskId) { toast("没有可取消的任务"); return; }
      var ok = await HuskBridge.cancel(activeTaskId);
      appendLine("dim", ok ? "# 后台任务已按进程组取消：" + activeTaskId : "# 取消失败或任务已结束");
      setTimeout(refreshTasks, 600);
    });
    document.getElementById("btnDiagLocks").addEventListener("click", async function () {
      try {
        var d = await HuskBridge.diagLocks();
        el.taskLog.textContent = "锁诊断：" + d.verdict + "\n" +
          "占用=" + d.occupied + " 进程数=" + (d.aptDpkgProcesses || []).length +
          " fd持有=" + (d.fdHolders || []).length + "\n" +
          "dpkg --audit rc=" + d.dpkgAudit.rc + "\n" +
          "lsof rc=" + d.tools.lsof.rc + " " + d.tools.lsof.output + "\n" +
          "fuser rc=" + d.tools.fuser.rc + " " + d.tools.fuser.output + "\n" +
          "结论：" + (d.killAdvice && d.killAdvice.length ? d.killAdvice.join("\n") : "无需终止任何进程");
        appendLine("info", "# 锁诊断：" + d.verdict);
      } catch (e) { el.taskLog.textContent = "锁诊断失败：" + (e.message || e); }
    });
    document.getElementById("btnAptRecover").addEventListener("click", async function () {
      try {
        var res = await HuskBridge.aptRecover();
        var d = await res.json();
        el.taskLog.textContent = "dpkg 恢复 ok=" + d.ok + "\n" +
          (d.steps || []).map(function (s) { return s.command + " -> rc=" + s.exitCode; }).join("\n") +
          (d.error ? "\n" + d.error : "");
        appendLine(d.ok ? "info" : "err", "# dpkg 恢复：" + (d.ok ? "完成" : "未完全完成"));
      } catch (e) { el.taskLog.textContent = "恢复请求失败：" + (e.message || e); }
    });
  }

  // ================= v1.0.17 新增交互 =================
  function updateMeta() {
    if (el.metaSession) el.metaSession.textContent = "会话 · " + HuskBridge.sessionId().slice(-8);
  }

  function openSheet() {
    if (window.matchMedia && window.matchMedia("(min-width: 700px)").matches) return;
    el.apiSheet.classList.add("open");
    el.sheetMask.classList.remove("hidden");
  }
  function closeSheet() {
    el.apiSheet.classList.remove("open");
    el.sheetMask.classList.add("hidden");
  }
  function toggleSheet() {
    if (el.apiSheet.classList.contains("open")) closeSheet(); else openSheet();
  }
  /** 输入框左侧折叠键：只负责收起 / 打开下方操作界面，不打开 API 配置浮层。 */
  function toggleOpsPanel() {
    if (el.apiSheet.classList.contains("open")) closeSheet();
    var app = document.getElementById("app");
    if (!app) return;
    app.classList.toggle("panel-open");
    var btn = document.getElementById("btnTogglePanel");
    if (btn) {
      var fullscreen = !app.classList.contains("panel-open");
      btn.title = fullscreen ? "打开操作界面（当前终端全屏）" : "收起操作界面（终端全屏）";
      btn.setAttribute("aria-label", fullscreen ? "打开操作界面" : "收起操作界面");
    }
  }

  function setModelStatus(level, text) {
    state.modelFetchState = level;
    el.modelStatus.dataset.level = level;
    el.modelStatus.textContent = text;
  }

  /** 从 {baseUrl}/models 的返回中读取全部模型，不预置任何固定模型。 */
  function extractModels(data) {
    var raw = [];
    if (Array.isArray(data)) raw = data;
    else if (data && Array.isArray(data.data)) raw = data.data;
    else if (data && Array.isArray(data.models)) raw = data.models;
    else if (data && typeof data === "object") {
      Object.keys(data).forEach(function (k) {
        if (typeof data[k] === "object" || data[k] === null) raw.push({ id: k });
      });
    }
    var out = [], seen = {};
    raw.forEach(function (m) {
      var id = typeof m === "string" ? m : (m && (m.id || m.name || m.model || m.model_id));
      if (id && !seen[id]) { seen[id] = 1; out.push(String(id)); }
    });
    return out;
  }

  function renderModelOptions() {
    var kw = (el.modelSearch.value || "").trim().toLowerCase();
    el.modelSelect.innerHTML = "";
    var list = state.models.filter(function (m) {
      return !kw || m.toLowerCase().indexOf(kw) >= 0;
    });
    if (!list.length) {
      var o = document.createElement("option");
      o.value = "";
      o.textContent = state.models.length ? "无匹配模型" : "未拉取";
      el.modelSelect.appendChild(o);
      return;
    }
    list.forEach(function (m) {
      var op = document.createElement("option");
      op.value = m; op.textContent = m;
      el.modelSelect.appendChild(op);
    });
    refreshTestGate();
  }

  /** /models 返回后校正当前模型：命中列表的旧值优先；列表外 ID 在非手动模式下自动切到列表内完整 ID。 */
  function reconcileModelAfterFetch() {
    if (!state.models.length) return "";
    var old = state.restoredModel || "";
    state.restoredModel = "";
    if (old && modelInList(old)) {
      state.modelSource = "select";
      el.modelSelect.value = old;
      return old;
    }
    var current = getConfig().model;
    if (modelInList(current)) {
      if (el.modelSelect.value !== current) el.modelSelect.value = current;
      // 下拉已选中列表内 ID 时，清掉本地残留的列表外兜底值，避免再次手动操作时复活。
      if (state.modelSource !== "manual" && el.modelManual && el.modelManual.value.trim() &&
          el.modelManual.value.trim() !== current) {
        var stale = el.modelManual.value.trim();
        el.modelManual.value = "";
        appendLine("dim", "# 当前模型 " + stale + " 不在 /models 返回列表中，已切换为 " + current);
      }
      return current;
    }
    // 用户显式手动输入的兜底值：保留，只由门禁给出「不在列表中」提示
    if (state.modelSource === "manual") return "";
    var first = "";
    for (var i = 0; i < el.modelSelect.options.length; i++) {
      if (el.modelSelect.options[i].value) { first = el.modelSelect.options[i].value; break; }
    }
    if (!first) return "";
    el.modelSelect.value = first;
    if (el.modelManual) el.modelManual.value = "";
    state.modelSource = "select";
    appendLine("dim", "# 当前模型 " + (current || "空") + " 不在 /models 返回列表中，已切换为 " + first);
    return first;
  }

  async function fetchModels() {
    var cfg = getConfig();
    var issue = baseUrlIssue(cfg);
    if (issue) { setModelStatus("network", issue); return; }
    setModelStatus("loading", "拉取中…");
    appendLine("cmd", "GET " + AIClient.apiBase(cfg) + "/models");
    try {
      var data = await AIClient.listModels(cfg);
      state.models = extractModels(data);
      renderModelOptions();
      var used = reconcileModelAfterFetch();
      setModelStatus("ok", "成功 " + state.models.length + " 个模型" +
        (used ? " · 已用 " + used : ""));
      el.modelStatus.title = "成功 " + state.models.length + " 个模型" +
        (used ? " · 已用 " + used : "");
      appendLine("dim", "# /models 返回 " + state.models.length + " 个模型，列表完全来自接口");
    } catch (e) {
      // 只展示分类 + 状态码 + 服务商错误码 + 原因
      var kind = (e && e.kind) || "network";
      var msg = String((e && e.message) || e);
      setModelStatus(kind === "auth" ? "auth" : "network", msg.slice(0, 72));
      appendLine("err", "模型拉取失败：" + msg);
    }
    refreshTestGate();
  }

  function renderStopDetail() {
    var q = HuskBridge.queueLength();
    el.stopDetail.innerHTML =
      "<div>正在执行第 <b>" + (state.execIndex || 0) + "</b> 条 · 共 " + state.queueTotal + " 条</div>" +
      "<div>排队 <b>" + q + "</b> 条（含分片未提交命令）</div>" +
      "<div>AI 状态：<b>" + escapeHtml(state.aiStatus) + "</b></div>" +
      "<div>后台会话状态：<b>" + escapeHtml(state.bgStatus) + "</b></div>";
  }

  async function openStopModal() {
    if (!state.busy && !state.stopping) { toast("当前没有运行中的任务"); return; }
    try {
      var d = await HuskBridge.sessions();
      state.bgStatus = "已注册会话 " + (d.sessions || []).length + " 个 · sharedPluginRefs=" + d.sharedPluginRefs;
    } catch (e) { /* 保留上一次查询的后台状态 */ }
    await refreshTasks();
    renderStopDetail();
    el.stopFeedback.classList.add("hidden");
    el.stopModal.classList.remove("hidden");
  }

  async function doStopExecute() {
    state.stopping = true;
    el.stopFeedback.classList.remove("hidden");
    el.stopFeedback.className = "stop-feedback";
    el.stopFeedback.textContent = "停止中…";
    applyRunStatus("stopping", "停止中", "stop/request");
    var confirmed = false;
    try {
      // ① 终止 AI 流式请求；② 清空命令队列并中止 SSE；③ 后端杀死完整进程组
      var tid = HuskBridge.currentTaskId();
      try { AIClient.abortAll(); } catch (e) {}
      HuskBridge.abortAll();
      state.aiStatus = "AI 流式请求已终止";
      try { await HuskBridge.cancel(tid); } catch (e) {}
      var res = await HuskBridge.forceStop(tid);
      var d = await res.json().catch(function () { return {}; });
      confirmed = !!d.confirmedStopped;
      for (var i = 0; i < 8 && !confirmed; i++) {
        await new Promise(function (r) { setTimeout(r, 250); });
        var st = await HuskBridge.stopStatus(tid);
        confirmed = !!st.confirmedStopped;
      }
    } catch (e) {
      confirmed = false;
    }
    state.stopping = false;
    state.busy = false;
    if (confirmed) {
      el.stopFeedback.className = "stop-feedback ok";
      el.stopFeedback.textContent = "后端确认已停止";
      applyRunStatus("idle", "已停止（后端确认）", "GET /api/stop/status");
      appendLine("dim", "# 停止执行：AI 请求已终止、命令队列已清空、后端进程组已终止");
      setTimeout(function () {
        el.stopModal.classList.add("hidden");
        refreshRunStatusFromBackend();
      }, 800);
    } else {
      el.stopFeedback.className = "stop-feedback error";
      el.stopFeedback.textContent = "强制终止失败";
      applyRunStatus("error", "强制终止失败", "GET /api/stop/status");
      appendLine("err", "# 强制终止失败：仍有存活进程组，请稍后重试或检查 guest 状态");
    }
    renderStopDetail();
  }

  function bindNew() {
    el.stopBtn.addEventListener("click", openStopModal);
    document.getElementById("btnStopContinue").addEventListener("click", function () {
      el.stopModal.classList.add("hidden");
    });
    document.getElementById("btnStopExecute").addEventListener("click", doStopExecute);
    document.getElementById("btnStopDelete").addEventListener("click", function () {
      el.stopModal.classList.add("hidden");
      openDelete(state.activeId);
    });
    el.stopModal.addEventListener("click", function (e) {
      if (e.target === el.stopModal && !state.stopping) el.stopModal.classList.add("hidden");
    });

    document.getElementById("btnTogglePanel").addEventListener("click", toggleOpsPanel);
    document.getElementById("btnOpenApi").addEventListener("click", openSheet);
    el.sheetMask.addEventListener("click", closeSheet);
    document.getElementById("sheetHandle").addEventListener("click", closeSheet);
    document.getElementById("btnCollapsePanel").addEventListener("click", function () {
      if (el.apiSheet.classList.contains("open")) closeSheet();
      else el.configBody.classList.toggle("collapsed");
    });

    document.getElementById("btnAdvanced").addEventListener("click", function () {
      el.advancedModal.classList.remove("hidden");
    });
    document.getElementById("btnCloseAdvanced").addEventListener("click", function () {
      el.advancedModal.classList.add("hidden");
    });
    document.getElementById("btnOpenCaps").addEventListener("click", function () {
      if (window.LinRenCapabilities && window.LinRenCapabilities.open)
        window.LinRenCapabilities.open();
      else toast("实验能力模块未加载");
    });

    document.getElementById("btnToggleKey").addEventListener("click", function () {
      el.apiKey.type = el.apiKey.type === "password" ? "text" : "password";
    });
    el.modelSearch.addEventListener("input", renderModelOptions);
    document.getElementById("btnModels").addEventListener("click", fetchModels);
    document.getElementById("btnRetryModels").addEventListener("click", fetchModels);
    el.modelSelect.addEventListener("change", function () {
      state.modelSource = "select"; refreshTestGate(); scheduleSave();
    });
    el.modelManual.addEventListener("input", function () {
      state.modelSource = el.modelManual.value.trim() ? "manual" : "select";
      refreshTestGate(); scheduleSave();
    });
    // 兜底入口：窄屏展开配置浮层；宽屏只在卡片内展开模型细节，不改变整体布局。
    document.getElementById("btnManualModel").addEventListener("click", function () {
      if (window.matchMedia && window.matchMedia("(min-width: 700px)").matches) {
        el.apiSheet.classList.add("manual-open");
      } else {
        openSheet();
      }
      setTimeout(function () { try { el.modelManual.focus(); } catch (e) {} }, 60);
    });
  }

  function bind() {
    bindLogTools();
    bindTaskTools();
    bindNew();
    HuskBridge.setStateListener(setState);
    renderStates();
    document.getElementById("sendBtn").addEventListener("click", onSend);
    // 停止按钮统一走「停止交互 P0」弹窗（bindNew 已绑定），不在点击时直接伪造结果。
    el.rememberKey.addEventListener("change", function () {
      persist();
      toast(el.rememberKey.checked ? "密钥将保存在本机" : "密钥不再保存");
    });
    el.cmdInput.addEventListener("input", autoSizeInput);
    el.cmdInput.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
        e.preventDefault(); onSend(); return;
      }
      // 单行时 Enter 直接发送；已有换行或多行粘贴时 Enter 保留为换行，
      // 发送必须点「发送」或 Ctrl+Enter，避免误发脚本。
      if (e.key === "Enter" && !e.shiftKey && String(el.cmdInput.value || "").indexOf("\n") < 0) {
        e.preventDefault(); onSend();
      }
    });

    document.getElementById("btnNewSession").addEventListener("click", function () {
      createSession();
      toast("已新建指令会话");
    });

    el.sessionPhotoInput.addEventListener("change", function () {
      var file = el.sessionPhotoInput.files && el.sessionPhotoInput.files[0];
      var sess = null;
      for (var i = 0; i < state.sessions.length; i++) {
        if (state.sessions[i].id === state.photoTargetId) sess = state.sessions[i];
      }
      if (!file || !sess) return;
      if (!file.type || file.type.indexOf("image/") !== 0) { toast("请选择图片文件"); return; }
      if (file.size > 12 * 1024 * 1024) { toast("图片不能超过 12MB"); return; }
      var reader = new FileReader();
      reader.onload = function () {
        var img = new Image();
        img.onload = function () {
          var maxSide = 1280;
          var scale = Math.min(1, maxSide / Math.max(img.width, img.height));
          var canvas = document.createElement("canvas");
          canvas.width = Math.max(1, Math.round(img.width * scale));
          canvas.height = Math.max(1, Math.round(img.height * scale));
          canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
          sess.photoDataUrl = canvas.toDataURL("image/jpeg", 0.78);
          sess.photoName = file.name || "本地照片";
          renderSessions();
          renderTerminal();
          scheduleSave();
          toast("头像已保存");
        };
        img.onerror = function () { toast("图片读取失败"); };
        img.src = reader.result;
      };
      reader.onerror = function () { toast("图片读取失败"); };
      reader.readAsDataURL(file);
      el.sessionPhotoInput.value = "";
    });

    document.querySelectorAll(".chip").forEach(function (btn) {
      if (!btn.getAttribute("data-action")) return;   // 后台任务由 bindTaskTools 处理
      btn.addEventListener("click", function () { runQuick(btn.getAttribute("data-action")); });
    });

    el.aiSwitch.addEventListener("click", function () {
      el.aiSwitch.classList.toggle("on");
      var on = el.aiSwitch.classList.contains("on");
      el.aiSwitch.setAttribute("aria-checked", on ? "true" : "false");
      el.aiSwitchLabel.textContent = on ? "开启" : "关闭";
      toast(on ? "已开启 AI 辅助" : "已关闭 AI 辅助");
      scheduleSave();
    });

    el.apiPlatform.addEventListener("change", function () {
      el.apiUrl.dataset.autofill = "1";
      applyPlatformDefaults();
    });
    el.apiUrl.addEventListener("input", function () { el.apiUrl.dataset.autofill = "0"; });

    document.getElementById("btnSave").addEventListener("click", function () {
      persist();
      appendLine("ok", "配置已保存");
      toast("已保存");
    });

    document.getElementById("btnTest").addEventListener("click", async function () {
      // 门禁：未拉取 / 模型为空 / 仍是默认值或简称时不发请求
      var gate = refreshTestGate();
      if (gate && !gate.ok) { toast(AIClient.gateHint); return; }
      var cfg = getConfig();
      var issue = baseUrlIssue(cfg);
      if (issue && !cfg.apiUrl) {
        el.apiStatus.className = "status-line err";
        el.apiStatus.dataset.kind = "network";
        el.apiStatus.textContent = issue;
        return;
      }
      el.apiStatus.className = "status-line";
      el.apiStatus.dataset.kind = "";
      el.apiStatus.title = "";
      el.apiStatus.textContent = "测试中…";
      if (!cfg.apiKey || cfg.apiKey.indexOf("sk-demo") === 0) {
        el.apiStatus.className = "status-line ok";
        el.apiStatus.textContent = "未配置密钥：将使用本地规则引擎（可演示）";
        toast("本地模式可用");
        return;
      }
      appendLine("dim", "# 测试：POST " + AIClient.apiBase(cfg) + "/chat/completions · model=" + cfg.model);
      try {
        await AIClient.testConnection(cfg, state.models);
        el.apiStatus.className = "status-line ok";
        el.apiStatus.title = "";
        el.apiStatus.textContent = "测试成功：API连通正常";
        toast("连通正常");
      } catch (e) {
        // 只展示状态码、服务商错误码与原因，并按三类区分
        el.apiStatus.className = "status-line err";
        el.apiStatus.dataset.kind = (e && e.kind) || "api";
        el.apiStatus.textContent = String((e && e.message) || e);
        el.apiStatus.title = String((e && e.message) || e);
        appendLine("err", "API 测试失败：" + String((e && e.message) || e));
        if ((e && e.kind) === "model") {
          appendLine("dim", "# 建议：点「拉取模型」后从下拉选服务商返回的完整 ID；手动兜底也需填该列表中存在的 ID");
        }
      }
    });

    // 模型列表改由 bindNew 的 fetchModels 走 {baseUrl}/models，不再写死任何模型。

    document.getElementById("btnAbout").addEventListener("click", function () {
      el.aboutModal.classList.remove("hidden");
    });
    document.getElementById("btnCloseAbout").addEventListener("click", function () {
      el.aboutModal.classList.add("hidden");
    });
    el.aboutModal.addEventListener("click", function (e) {
      if (e.target === el.aboutModal) el.aboutModal.classList.add("hidden");
    });

    document.getElementById("btnCloseDelete").addEventListener("click", function () {
      el.deleteModal.classList.add("hidden");
    });
    document.getElementById("btnCancelDelete").addEventListener("click", function () {
      el.deleteModal.classList.add("hidden");
    });
    document.getElementById("btnConfirmDelete").addEventListener("click", confirmDelete);

    document.getElementById("appVersion").textContent = APP_VERSION;
  }

  async function initDevice() {
    var badge = document.getElementById("backendState");
    try {
      var s = await HuskBridge.status();
      el.phoneModel.value = (s.device && s.device.model) || "Husk guest";
      var label = "Husk " + (s.version && s.version !== "unknown" ? s.version : "") + " 已连接";
      setState("guest", "ok", label);
      if (badge) { badge.textContent = label; badge.className = "conn-state connected"; }
      if (el.metaGuest) el.metaGuest.textContent = "guest · " + (s.version || "unknown") +
        " · " + ((s.protocol && s.protocol.server) || "bridge");
      applyRunStatus("idle", "就绪", "GET /api/status");
      updateMeta();
      // 断连重连后恢复任务状态与日志
      refreshTasks();
      return s;
    } catch (e) {
      el.phoneModel.value = "";
      setState("guest", "error", "guest 状态未知");
      setState("agent", "error", "agent HTTP 不可用");
      if (badge) { badge.textContent = "后端未连接"; badge.className = "conn-state error"; }
      applyRunStatus("warn", "状态未知（后端未确认）", "status-error");
      return null;
    }
  }

  function boot() {
    bind();
    applyPlatformDefaults();
    var ok = restore();
    if (!ok) createSession("会话 1");
    else {
      var s = activeSession();
      if (s && s.huskSessionId) {
        HuskBridge.setSessionId(s.huskSessionId);
        HuskBridge.registerSession(s.huskSessionId).catch(function () {});
      }
      updateMeta();
      renderSessions();
      renderTerminal();
    }
    renderModelOptions();
    refreshTestGate();
    renderStates();
    appendLine("dim", "# LinRen终端 " + APP_VERSION + " · Husk guest 控制台");
    appendLine("dim", "# 命令经 linren-agent 投递到同一 guest 会话；仅明确标记的命令进入 shell 队列");
    initDevice().then(function (s) {
      if (s) appendLine("dim", "# 后端就绪：" + (s.backend || "husk") + " · " + (s.device && s.device.model || "unknown"));
      else appendLine("err", "# 未检测到 linren-agent，命令将只提示错误、不会执行");
    });
  }

  boot();
})();
