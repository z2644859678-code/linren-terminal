/**
 * capabilities.js — v1.0.16 新增「实验能力」面板（默认关闭，前端零侵入）。
 * 只使用新增 API，不修改 /api/exec、tasks 与任何旧前端逻辑。
 * 所有风险与「无法解决的问题」始终展示，是否开启完全由使用者决策。
 */
(function () {
  "use strict";
  var TOKEN = window.__LINREN_TOKEN__ || "";
  var sid = function () {
    try { return window.HuskBridge.sessionId(); } catch (e) { return "default"; }
  };
  function headers(json) {
    var h = { "X-Linren-Token": TOKEN, "X-Linren-Session": sid() };
    if (json) h["Content-Type"] = "application/json";
    return h;
  }
  async function api(method, path, body) {
    var res = await fetch(path, {
      method: method, headers: headers(body !== undefined),
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    var d = await res.json().catch(function () { return {}; });
    return { status: res.status, data: d };
  }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  var css = document.createElement("style");
  css.textContent = [
    ".caps-fab{position:fixed;right:12px;bottom:12px;z-index:9000;padding:8px 12px;border-radius:18px;",
    "border:1px solid #3A3F48;background:#22262E;color:#E6E8EC;font-size:12px;cursor:pointer}",
    ".caps-mask{position:fixed;inset:0;z-index:9700;background:rgba(0,0,0,.65);display:flex;",
    "align-items:center;justify-content:center;padding:12px}",
    ".caps-mask.hidden{display:none}",
    ".caps-card{width:min(680px,96vw);max-height:88vh;overflow:auto;background:#1B1E24;color:#E6E8EC;",
    "border:1px solid #3A3F48;border-radius:12px;padding:14px;font-size:13px;line-height:1.6}",
    ".caps-card h3{margin:0 0 6px;font-size:15px}",
    ".caps-card h4{margin:14px 0 6px;font-size:13px;color:#9DB8FF}",
    ".caps-card .caps-dim{color:#9AA1AD;font-size:12px}",
    ".caps-card ul{margin:6px 0;padding-left:20px}",
    ".caps-card li{margin:4px 0}",
    ".caps-card button{cursor:pointer;border:1px solid #3A3F48;background:#282D36;color:#E6E8EC;",
    "border-radius:6px;padding:5px 10px;font-size:12px;margin:2px 4px 2px 0}",
    ".caps-card button.caps-on{background:#2E5B3F;border-color:#3E7A55}",
    ".caps-card button.caps-off{background:#5B3030;border-color:#7A4141}",
    ".caps-card input,.caps-card textarea{width:100%;box-sizing:border-box;background:#12151A;color:#E6E8EC;",
    "border:1px solid #3A3F48;border-radius:6px;padding:6px;font-size:12px;margin:4px 0}",
    ".caps-card pre{white-space:pre-wrap;word-break:break-all;background:#12151A;border:1px solid #3A3F48;",
    "border-radius:6px;padding:8px;max-height:220px;overflow:auto;font-size:11px;margin:6px 0}",
    ".caps-flag{display:inline-block;margin:2px 4px 2px 0;padding:1px 7px;border:1px solid #3A3F48;",
    "border-radius:10px;font-size:11px;color:#9DB8FF}",
    ".caps-warn{border-left:3px solid #C8893C;padding:6px 10px;background:#2A241C;margin:8px 0}",
    ".caps-bad{border-left:3px solid #C85A5A;padding:6px 10px;background:#2A1D1D;margin:8px 0}",
    ".caps-ok{border-left:3px solid #4E9E6A;padding:6px 10px;background:#1D2A20;margin:8px 0}",
  ].join("");
  document.head.appendChild(css);

  // v1.0.17：主界面不再展示「实验能力」大按钮，收纳到「设置 · 高级」。
  var mask = document.createElement("div");
  mask.className = "caps-mask hidden";
  mask.innerHTML = '<div class="caps-card" id="capsCard"></div>';
  document.body.appendChild(mask);
  var card = mask.querySelector("#capsCard");

  var state = { cap: null, confirmEnable: false, inspect: null, ptyId: "", orchId: "" };

  function unsolvedHtml(list) {
    if (!list || !list.length) return "";
    return "<h4>明确无法解决的问题（必须知晓）</h4><ul>" + list.map(function (u) {
      return "<li>❌ <b>" + esc(u.title) + "</b><div class='caps-dim'>" + esc(u.detail) + "</div></li>";
    }).join("") + "</ul>";
  }

  function render() {
    var c = state.cap || {};
    var enabled = !!c.enabled;
    var html = "<h3>实验能力（默认关闭）</h3>" +
      "<div class='caps-dim'>持久 PTY / 分步编排 / 只读状态自检 / 中文失败建议。" +
      "开启后仅新增 API 生效，原有 /api/exec、tasks 与执行逻辑完全不变。</div>" +
      "<div class='" + (enabled ? "caps-ok" : "caps-warn") + "'>当前状态：<b>" +
      (enabled ? "已开启" : "关闭（完全使用原有逻辑）") + "</b> · " + esc(c.adviseText || "") + "</div>" +
      unsolvedHtml(c.unsolved) +
      "<h4>开启前风险清单</h4><div class='caps-bad'>" +
      (c.risks || []).map(function (r) {
        return "<div>• [" + esc(r.module) + "] " + esc(r.risk) + "</div>";
      }).join("") + "</div>" +
      "<div class='caps-dim'>配置：idle_timeout=" + esc((c.config || {}).idleTimeout) +
      "s（默认 30min 防泄漏）、log_max_size=" + esc((c.config || {}).logMaxSize) + " 字节</div>";

    if (state.confirmEnable) {
      html += "<div class='caps-bad'><b>二次确认</b>：开启后 PTY 常驻会占用内存与 fd，" +
        "且 Android 系统仍可能杀死它；编排仅调度不修复网络。是否由你决定开启？" +
        "<div><button type='button' data-act='enable-yes' class='caps-on'>我已知晓，开启</button>" +
        "<button type='button' data-act='enable-no'>取消</button></div></div>";
    } else {
      html += "<div style='margin:8px 0'>" +
        (enabled
          ? "<button type='button' data-act='disable' class='caps-off'>关闭新能力（回到原有逻辑）</button>"
          : "<button type='button' data-act='enable' class='caps-on'>手动开启（需确认风险）</button>") +
        "<button type='button' data-act='refresh'>刷新状态</button></div>";
    }

    if (enabled) {
      html += "<h4>StateInspector 只读状态自检</h4>" +
        "<button type='button' data-act='inspect'>GET /api/state/inspect</button>" +
        "<button type='button' data-act='inspect124'>模拟退出码 124 语义</button>";
      var ins = state.inspect;
      if (ins) {
        html += "<div class='" + (ins.severity === "fatal" ? "caps-bad" :
          ins.severity === "warn" ? "caps-warn" : "caps-ok") + "'>";
        html += "<div><b>" + esc(ins.shortSummary) + "</b></div>";
        html += "<div>建议：" + esc(ins.adviseText) + "</div>";
        html += "<div>" + (ins.stateFlags || []).map(function (f) {
          return "<span class='caps-flag'>" + esc(f) + "</span>";
        }).join("") + "</div>";
        if (ins.recovery && ins.recovery.length) {
          html += "<div class='caps-dim'>建议恢复动作（需你自行决定执行）：" +
            ins.recovery.map(function (r) { return "<code>" + esc(r) + "</code>"; }).join("、") + "</div>";
        }
        html += "<div class='caps-dim'>继续 / 终止由使用者决定，系统不自动决策。以下限制始终有效。</div>" +
          unsolvedHtml(ins.unsolved) + "</div>";
      }

      html += "<h4>PersistentPTYManager</h4>" +
        "<div class='caps-dim'>PTY 生命周期独立于 HTTP；退出页面任务继续，destroy 按进程组清理。inject 仅接受单条短命令。</div>" +
        "<input id='capsPtySid' placeholder='sessionId（留空自动生成）' value='" + esc(state.ptyId) + "' />" +
        "<button type='button' data-act='pty-create'>create</button>" +
        "<button type='button' data-act='pty-detach'>detach</button>" +
        "<button type='button' data-act='pty-destroy'>destroy</button>" +
        "<input id='capsInject' placeholder='单条 shell 命令（禁止 heredoc/多行）' />" +
        "<button type='button' data-act='pty-inject'>inject</button>" +
        "<button type='button' data-act='pty-attach'>attach 历史日志</button>";

      html += "<h4>StepOrchestrator</h4>" +
        "<div class='caps-dim'>编排状态查询（结构化步骤由 AI / API 组装）。每步返回 exitCode、shortSummary、" +
        "stateFlags、nextStep、adviseText，失败即停。</div>" +
        "<input id='capsOrchId' placeholder='orchestratorId' value='" + esc(state.orchId) + "' />" +
        "<button type='button' data-act='orch-status'>status</button>" +
        "<button type='button' data-act='orch-stop'>stop（销毁会话）</button>";

      html += "<pre id='capsOut'>" + esc(state.output || "（结果输出区）") + "</pre>";
    }
    html += "<div style='margin-top:10px'><button type='button' data-act='close'>关闭面板</button></div>";
    card.innerHTML = html;
  }

  function out(obj) {
    state.output = typeof obj === "string" ? obj : JSON.stringify(obj, null, 2);
    render();
  }

  async function openPanel() {
    mask.classList.remove("hidden");
    var r = await api("GET", "/api/capabilities");
    state.cap = r.data;
    state.output = "";
    render();
  }
  window.LinRenCapabilities = { open: openPanel };
  mask.addEventListener("click", function (e) { if (e.target === mask) mask.classList.add("hidden"); });

  card.addEventListener("click", async function (e) {
    var act = (e.target.getAttribute && e.target.getAttribute("data-act")) || "";
    if (!act) return;
    try {
      if (act === "close") { mask.classList.add("hidden"); return; }
      if (act === "refresh") { state.cap = (await api("GET", "/api/capabilities")).data; render(); return; }
      if (act === "enable") { state.confirmEnable = true; render(); return; }
      if (act === "enable-no") { state.confirmEnable = false; render(); return; }
      if (act === "enable-yes") {
        var on = await api("POST", "/api/capabilities", { enabled: true, ackRisks: true });
        state.confirmEnable = false; state.cap = on.data;
        out({ http: on.status, enabled: on.data.enabled, adviseText: on.data.adviseText });
        return;
      }
      if (act === "disable") {
        var off = await api("POST", "/api/capabilities", { enabled: false });
        state.cap = off.data; out({ http: off.status, enabled: off.data.enabled });
        return;
      }
      if (act === "inspect" || act === "inspect124") {
        var p = "/api/state/inspect" + (act === "inspect124" ? "?exitCode=124&command=apt-get%20install" : "");
        var r = await api("GET", p);
        state.inspect = r.data;
        out({ http: r.status, shortSummary: r.data.shortSummary, adviseText: r.data.adviseText,
              stateFlags: r.data.stateFlags, severity: r.data.severity });
        return;
      }
      var sidInput = card.querySelector("#capsPtySid");
      var pid = (sidInput && sidInput.value.trim()) || state.ptyId;
      if (act.indexOf("pty-") === 0) {
        if (act === "pty-create") {
          var cr = await api("POST", "/api/pty/create", pid ? { sessionId: pid } : {});
          state.ptyId = cr.data.sessionId || pid;
          out({ http: cr.status, ...cr.data });
        } else if (!pid) { out("请先 create 或填写 sessionId"); }
        else if (act === "pty-inject") {
          var cmd = (card.querySelector("#capsInject") || {}).value || "";
          var inj = await api("POST", "/api/pty/" + encodeURIComponent(pid) + "/inject",
            { shell: cmd, wait: false });
          out({ http: inj.status, ...inj.data });
        } else if (act === "pty-attach") {
          var at = await api("GET", "/api/pty/" + encodeURIComponent(pid) + "/attach?tail=200");
          out({ http: at.status, running: at.data.running, lost: at.data.lost,
                idleSeconds: at.data.idleSeconds, adviseText: at.data.adviseText,
                logTail: at.data.logTail });
        } else {
          var v = await api("POST", "/api/pty/" + encodeURIComponent(pid) + "/" +
            act.slice(4), {});
          out({ http: v.status, ...v.data });
        }
        return;
      }
      if (act.indexOf("orch-") === 0) {
        var oid = (card.querySelector("#capsOrchId") || {}).value || state.orchId;
        if (!oid) { out("请填写 orchestratorId"); return; }
        state.orchId = oid;
        var ov = await api(act === "orch-status" ? "GET" : "POST",
          "/api/orchestrator/" + encodeURIComponent(oid) + "/" + act.slice(5),
          act === "orch-status" ? undefined : {});
        out({ http: ov.status, status: (ov.data.orchestration || ov.data).status,
              adviseText: ov.data.adviseText || (ov.data.orchestration || {}).adviseText,
              stateFlags: (ov.data.orchestration || {}).stateFlags,
              stopReason: (ov.data.orchestration || {}).stopReason,
              raw: ov.data });
      }
    } catch (err) {
      out("请求失败：" + (err.message || err));
    }
  });
})();
