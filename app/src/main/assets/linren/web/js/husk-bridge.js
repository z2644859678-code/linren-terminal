/**
 * HuskBridge v0.3 - LinRen 前端 -> Husk guest 内 linren-agent（真实协议封装）。
 *
 * GET  /api/status ; POST /api/exec ; POST /api/cancel ; POST /api/probe
 * GET  /api/tasks[?sessionId=] , /api/tasks/<id> , /api/tasks/<id>/log?tail=N
 * GET  /api/diag/locks , /api/diag/session ; POST /api/apt/recover
 * 无 WebSocket；流式输出用 SSE（Accept: text/event-stream）。
 * token 只由同源 agent 注入 window.__LINREN_TOKEN__ 或 HuskBridge.setBase(base, token)，
 * 放在 X-Linren-Token 头，不进入 URL。
 */
(function (global) {
  "use strict";
  var base = "", token = "", currentTaskId = null, stateListener = null, statusCache = null;
  // v1.0.17 停止交互：真实终止 fetch / SSE 并清空分片命令队列。
  var streamController = null, queueAborted = false, queuedCommands = [];
  var SESSION_KEY = "linren-session-id";
  try { if (global.__LINREN_TOKEN__) token = String(global.__LINREN_TOKEN__); } catch (e) {}
  try {
    var q = new URLSearchParams(global.location.search);
    if (q.get("backend")) base = q.get("backend").replace(/\/+$/, "");
  } catch (e) {}

  /** 会话绑定：持久化 sessionId，断连/页面重载后仍绑定同一执行器会话。 */
  function sessionId() {
    var sid = "";
    try { sid = localStorage.getItem(SESSION_KEY) || ""; } catch (e) {}
    if (!sid) {
      sid = "s" + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
      try { localStorage.setItem(SESSION_KEY, sid); } catch (e) {}
    }
    return sid;
  }
  /** v1.0.17：每个 UI 会话绑定独立 agent 会话（用于 shell 状态注入与资源引用计数）。 */
  function setSessionId(sid) {
    if (sid) { try { localStorage.setItem(SESSION_KEY, String(sid)); } catch (e) {} }
  }
  function setStateListener(fn) { stateListener = fn; }
  function report(layer, level, text) {
    if (stateListener) { try { stateListener(layer, level, text); } catch (e) {} }
  }
  function setBase(url, tk) { base = (url || "").replace(/\/+$/, ""); if (tk) token = tk; }
  function headers(json) {
    var h = { "X-Linren-Token": token, "X-Linren-Session": sessionId() };
    if (json) h["Content-Type"] = "application/json";
    return h;
  }
  async function status() {
    var res = await fetch(base + "/api/status", { headers: headers(false) });
    if (!res.ok) { report("agent", "error", "agent HTTP 不可用：" + res.status); throw new Error("status " + res.status); }
    var s = await res.json();
    statusCache = s;
    report("agent", "ok", "agent HTTP 可用 · " + ((s.protocol && s.protocol.server) || "LinRenHuskBridge"));
    report("session", "ok", "会话已绑定 · " + sessionId().slice(-6));
    return s;
  }
  async function detectDevice() {
    try {
      var s = await status();
      report("guest", "ok", "Husk " + (s.version && s.version !== "unknown" ? s.version : "") + " 已连接");
      return (s.device && s.device.model) || "Husk guest";
    } catch (e) { report("guest", "error", "guest 状态未知"); return ""; }
  }
  /** 只显示后端确认"实际监听"的本地服务地址，不误报 apt 源/版本号。 */
  function formatIpHelp(ips, urls, result) {
    var r = result || {}, services = r.serviceUrls || urls || [];
    if (r.blocked) return "⚠ 前置关键步骤失败或系统级错误，已阻止依赖步骤；请先执行恢复动作。";
    if (!services.length) return "";
    return "已确认监听的服务地址：" + services.join("、");
  }
  async function probePort(port) {
    var res = await fetch(base + "/api/probe", {
      method: "POST", headers: headers(true), body: JSON.stringify({ port: Number(port) }),
    });
    if (!res.ok) throw new Error("probe " + res.status);
    return res.json();
  }
  async function post(path, body) {
    return fetch(base + path, { method: "POST", headers: headers(true), body: JSON.stringify(body || {}) });
  }
  async function getJSON(path) {
    var res = await fetch(base + path, { headers: headers(false) });
    if (!res.ok) throw new Error(path + " " + res.status);
    return res.json();
  }
  function protocolError(res, payload) {
    var p = payload || {};
    var e = new Error(p.error ? "后端协议错误：" + p.error + "（HTTP " + res.status +
      (p.field ? "，字段 " + p.field + (p.limit ? "，上限 " + p.limit : "") : "") + "）"
      : "后端 " + res.status);
    e.protocolError = true; e.status = res.status; e.payload = p;
    return e;
  }
  /** 稳健 SSE 分帧：兼容 \r\n，逐帧解析 event/data。 */
  async function consumeSSE(res, onChunk, onTask) {
    var reader = res.body.getReader(), dec = new TextDecoder(), buf = "", final = null;
    while (true) {
      var rd = await reader.read();
      if (rd.done) break;
      buf += dec.decode(rd.value, { stream: true });
      var frames = buf.replace(/\r\n/g, "\n").split("\n\n");
      buf = frames.pop();
      for (var i = 0; i < frames.length; i++) {
        var ev = "message", data = "";
        frames[i].split("\n").forEach(function (line) {
          if (line.indexOf("event:") === 0) ev = line.slice(6).trim();
          if (line.indexOf("data:") === 0) data += line.slice(5).trim();
        });
        if (!data) continue;
        var obj; try { obj = JSON.parse(data); } catch (e) { continue; }
        if (ev === "task") {
          currentTaskId = obj.taskId;
          report("submit", "ok", "命令提交成功 · " + obj.taskId.slice(0, 8));
          report("exec", "busy", "命令执行中");
          if (onTask) onTask(obj.taskId);
        } else if (ev === "stop" && onChunk) {
          if (obj.noMatch || obj.conditionFalse) {
            onChunk({ stream: "info", data: "[诊断] 无匹配或条件为假（退出码 " + obj.exitCode + "），继续后续步骤" });
          } else {
            onChunk({ stream: "err", data: "[停止] 第 " + (obj.index + 1) + " 条命令退出码 " +
              obj.exitCode + "（" + (obj.errorClass || "command_failed") + "）" +
              (obj.blocked ? "，后续依赖步骤已强制拦截" : "，后续命令未执行") });
            if (obj.recovery && obj.recovery.length)
              onChunk({ stream: "dim", data: "[建议恢复] " + obj.recovery.join(" ; ") });
          }
        } else if (ev === "chunk" && onChunk) onChunk(obj);
        else if (ev === "cmd" && onChunk) onChunk({ stream: "cmd", data: obj.command });
        else if (ev === "done") final = obj;
      }
    }
    currentTaskId = null;
    return final;
  }
  async function submitOne(commands, onChunk, opts) {
    var h = headers(true); h["Accept"] = "text/event-stream";
    var body = { commands: commands, confirm: !!opts.confirm, sessionId: sessionId() };
    if (opts.timeout) body.timeout = opts.timeout;
    var ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    streamController = ctrl;
    var res;
    try {
      res = await fetch(base + "/api/exec", {
        method: "POST", headers: h, body: JSON.stringify(body),
        signal: ctrl ? ctrl.signal : undefined,
      });
    } finally {
      streamController = null;
    }
    if (res.status === 401) throw new Error("后端拒绝访问：请在宿主注入 token（HuskBridge.setBase）");
    if (res.status === 403) throw new Error("来源页不被允许");
    if (res.status === 409) {
      var d = await res.json().catch(function () { return {}; });
      return { ok: false, needsConfirm: true, commands: d.commands || [], error: d.error || "需要二次确认" };
    }
    if (!res.ok) {
      var p = await res.json().catch(function () { return {}; });
      report("protocol", "error", "后端协议错误 " + res.status + "：" + (p.error || ""));
      throw protocolError(res, p);
    }
    var ct = res.headers.get("Content-Type") || "";
    if (ct.indexOf("text/event-stream") >= 0 && res.body && res.body.getReader) {
      return (await consumeSSE(res, onChunk)) ||
        { ok: false, exitCode: 1, stdout: "", stderr: "流提前结束（连接中断）", ips: [], urls: [] };
    }
    var data = await res.json();
    if (onChunk) {
      commands.forEach(function (c) { onChunk({ stream: "cmd", data: c }); });
      if (data.stdout) onChunk({ stream: "stdout", data: data.stdout });
      if (data.stderr) onChunk({ stream: "stderr", data: data.stderr });
    }
    return data;
  }
  /** 兼容旧后端（maxCommands=20）：按 /api/status 上限分片顺序投递，失败即停不变。 */
  async function executeSequence(commands, onChunk, opts) {
    opts = opts || {};
    var list = commands || [], limit = 200, merged = null;
    queueAborted = false;
    queuedCommands = list.slice();
    if (!statusCache) { try { await status(); } catch (e) {} }
    if (statusCache && statusCache.security && statusCache.security.maxCommands)
      limit = Math.max(1, statusCache.security.maxCommands);
    for (var i = 0; i < list.length; i += limit) {
      if (queueAborted) { queuedCommands = []; break; }
      queuedCommands = list.slice(i + limit);
      var part = list.slice(i, i + limit);
      var data = await submitOne(part, onChunk, opts);
      if (!merged) merged = data;
      else {
        merged.results = (merged.results || []).concat(data.results || []);
        merged.stdout = (merged.stdout || "") + (data.stdout || "");
        merged.stderr = (merged.stderr || "") + (data.stderr || "");
        merged.durationMs = (merged.durationMs || 0) + (data.durationMs || 0);
        ["ips", "urls", "serviceUrls", "sourceUrls", "externalUrls"].forEach(function (k) {
          merged[k] = (merged[k] || []).concat(data[k] || []);
        });
        merged.ok = data.ok && merged.ok;
        merged.exitCode = data.exitCode;
        merged.stoppedAt = (data.stoppedAt === null || data.stoppedAt === undefined)
          ? merged.stoppedAt : i + data.stoppedAt;
        merged.stoppedEarly = data.stoppedEarly;
        merged.errorClass = data.errorClass;
        merged.blocked = data.blocked; merged.blockedBy = data.blockedBy; merged.session = data.session;
      }
      if (!data.ok || data.stoppedEarly || (data.results && data.results.length < part.length)) break;
    }
    merged = merged || { ok: false, errorClass: "protocol_error" };
    queuedCommands = [];
    if (!queueAborted) {
      report("result", merged.ok ? "ok" : (merged.errorClass === "timeout_cancelled" ? "warn" : "error"),
        "命令" + (merged.ok ? "完成" : "未成功") + " · 退出码 " + (merged.exitCode || 0) +
        " · " + (merged.errorClass || "success"));
    }
    return merged;
  }
  async function cancel(taskId) {
    var tid = taskId || currentTaskId;
    if (!tid) return false;
    try {
      var res = await post("/api/cancel", { taskId: tid });
      if (res.ok) report("exec", "warn", "任务已取消 · " + tid.slice(0, 8));
      return res.ok;
    } catch (e) { return false; }
  }
  /** 长任务：后台启动，返回 {taskId,pid,pgid,logFile,status,phase}。 */
  async function startBackground(command, timeout) {
    var res = await post("/api/exec", {
      commands: [command], background: true, sessionId: sessionId(), timeout: timeout || 1800,
    });
    if (res.status !== 202) {
      var p = await res.json().catch(function () { return {}; });
      throw protocolError(res, p);
    }
    return res.json();
  }
  function listTasks() { return getJSON("/api/tasks?sessionId=" + encodeURIComponent(sessionId())); }
  function getTask(tid) { return getJSON("/api/tasks/" + encodeURIComponent(tid)); }
  function getTaskLog(tid, tail) {
    return getJSON("/api/tasks/" + encodeURIComponent(tid) + "/log?tail=" + (tail || 200));
  }
  function diagLocks() { return getJSON("/api/diag/locks"); }
  function aptRecover() { return post("/api/apt/recover", {}); }
  function diagSession() { return getJSON("/api/diag/session?sessionId=" + encodeURIComponent(sessionId())); }

  // ---- v1.0.17 新增：停止交互 / 会话资源治理（全部走新增 API） ----
  function abortAll() {
    queueAborted = true;
    queuedCommands = [];
    if (streamController) { try { streamController.abort(); } catch (e) {} streamController = null; }
    currentTaskId = null;
    report("exec", "warn", "客户端已中止请求");
  }
  function queueLength() { return queuedCommands.length; }
  function stopStatus(taskId) {
    return getJSON("/api/stop/status" + (taskId ? "?taskId=" + encodeURIComponent(taskId) : ""));
  }
  function forceStop(taskId) { return post("/api/stop/force", { taskId: taskId || null }); }
  function sessions() { return getJSON("/api/sessions"); }
  function registerSession(sid) { return post("/api/sessions/create", { sessionId: sid || sessionId() }); }
  function deleteSession(sid) {
    return post("/api/sessions/" + encodeURIComponent(sid || sessionId()) + "/delete", {});
  }

  global.HuskBridge = {
    setBase: setBase, base: function () { return base; }, status: status,
    detectDevice: detectDevice, formatIpHelp: formatIpHelp, probePort: probePort,
    executeSequence: executeSequence, cancel: cancel, currentTaskId: function () { return currentTaskId; },
    sessionId: sessionId, setSessionId: setSessionId, setStateListener: setStateListener,
    startBackground: startBackground, listTasks: listTasks, getTask: getTask,
    getTaskLog: getTaskLog, diagLocks: diagLocks, aptRecover: aptRecover, diagSession: diagSession,
    abortAll: abortAll, queueLength: queueLength, stopStatus: stopStatus, forceStop: forceStop,
    sessions: sessions, registerSession: registerSession, deleteSession: deleteSession,
  };
})(window);
