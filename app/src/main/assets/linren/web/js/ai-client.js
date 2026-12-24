/**
 * AI 客户端：OpenAI 兼容协议
 * 支持 DeepSeek / OpenAI GPT / 硅基流动 SiliconFlow / 自定义
 * 纯前端 HTTP 请求层；只负责生成命令文本，投递由 app.js -> HuskBridge 完成。
 */
(function (global) {
  "use strict";

  var PLATFORM_DEFAULTS = {
    deepseek: {
      baseUrl: "https://api.deepseek.com/v1",
      model: "deepseek-chat",
    },
    openai: {
      baseUrl: "https://api.openai.com/v1",
      model: "gpt-4o-mini",
    },
    siliconflow: {
      baseUrl: "https://api.siliconflow.cn/v1",
      model: "deepseek-ai/DeepSeek-V3",
    },
    custom: {
      // 同源 /v1 由 linren-agent 转发到上游，规避 WebView 跨域与明文请求限制。
      baseUrl: "/v1",
      model: "default",
    },
  };

  var SYSTEM_PROMPT =
    "你是运行在 Husk Ubuntu 24.04 guest（aarch64，无 systemd）中的终端助手。\n" +
    "用户用中文描述目标，你只输出可直接由 /bin/bash -lc 执行的命令，一行一条；\n" +
    "不要输出解释文字、编号、markdown 代码块或注释行。\n\n" +
    "【失败即停与校验规则（强制遵守）】\n" +
    "1. 执行器按风险等级处理：critical（创建/写入/安装/下载/编译/启动）失败会停止并强制拦截依赖步骤；\n" +
    "   diagnostic（ps/grep/test/find/dpkg --audit/lsof 等）的无匹配或条件为假不算失败，会继续；optional 缺失可降级。\n" +
    "2. cd 前先检查 [ -d <目录> ]；git clone 后必须验证目标目录、.git 与关键文件存在，再继续后续步骤。\n" +
    "3. 安装依赖前先 command -v 检查 python3、git、cmake、make、gcc；优先 python3 -m pip，不要假定 pip3 存在。\n" +
    "4. cd、export、变量与后续命令用 && 绑定在同一条命令，或写绝对路径；执行器虽会注入会话 cwd/环境变量，但不要假设函数、别名、后台作业可跨命令保留。\n" +
    "5. 每条命令后检查退出码、stderr 与关键产物；不要只看退出码 0 就认定服务可用，需 curl 健康检查或端口监听验证。\n" +
    "6. apt 安装必须写 DEBIAN_FRONTEND=noninteractive apt-get install -y <包>（执行器也会自动注入）；\n" +
    "   超过约 20 秒的安装、下载、clone、编译应作为后台任务启动，用 PID、日志和轮询状态跟踪，可取消、可重连恢复。\n" +
    "7. 出现 dpkg、libc6 半配置、fork、No child processes、post-installation script failed 等系统级错误时，\n" +
    "   立即停止安装/编译，只给出 dpkg --audit、dpkg --configure -a、dpkg --triggers-only -a、apt-get -f install 等诊断修复命令，不要反复重试；\n" +
    "   锁文件存在不等于锁冲突，只有在确认进程与 /proc/<pid>/fd 持有后才允许终止进程。\n" +
    "8. 这是无 GPU 的 arm64 guest：先做依赖解析和体积/资源评估，不要默认安装完整 CUDA/NVIDIA 工具链。\n" +
    "9. apt 软件源 URL、镜像地址、版本号、包名都不是可访问服务地址；只把实际监听的 127.0.0.1:PORT 当作服务入口。";

  function platformDefaults(id) {
    return PLATFORM_DEFAULTS[id] || PLATFORM_DEFAULTS.custom;
  }

  /* ===== v1.0.21：模型 ID 校验与精简错误模型 =====
   * 测试 / 拉取模型 / 对话三者都由 app.js 的同一个 getConfig() 提供
   * Base URL、API Key、模型 ID；这里只做统一的 URL 归一与校验，不再各自解析。
   */
  var PLACEHOLDER_IDS = [
    "", "default", "未拉取", "无匹配模型", "未拉取 · 请先调用 /models",
    "DeepSeek-V3 ∨", "选择模型", "请选择模型",
  ];
  // 参考图里的「展示名」不是服务商返回的模型 ID，禁止直接拿去请求。
  var DISPLAY_NAMES = [
    "DeepSeek-V3", "DeepSeek-R1", "Qwen-2.5-Coder",
    "GPT-4o", "Claude 3.5", "Llama-3.1",
  ];
  var KIND_LABEL = {
    model: "模型不存在", auth: "鉴权失败", network: "网络或地址错误", api: "接口错误",
  };
  var GATE_HINT = "请先拉取并选择模型，或手动输入完整模型 ID";

  /** 统一 Base URL：去尾斜杠；误填 /chat/completions 时剥掉，避免拼出无效路径。 */
  function apiBase(cfg) {
    return String((cfg && cfg.apiUrl) || "").trim()
      .replace(/\/+$/, "").replace(/\/chat\/completions$/, "");
  }

  function errorOf(kind, status, code, reason) {
    var parts = [KIND_LABEL[kind] || KIND_LABEL.api, "API " + (status || "—")];
    if (code) parts.push(code);
    if (reason) parts.push(reason);
    var e = new Error(parts.join(" · "));
    e.kind = kind;
    e.status = Number(status) || 0;
    e.code = String(code || "");
    e.reason = String(reason || "");
    return e;
  }

  /** 只取服务商错误码与原因，丢掉 HTML/堆栈/多余字段。 */
  function parseProviderError(text) {
    var code = "", reason = "";
    try {
      var j = JSON.parse(text);
      var inner = j && j.error ? j.error : (j || {});
      code = j && j.code != null ? j.code
        : (j && j.error_code != null ? j.error_code
        : (inner && inner.code != null ? inner.code : ""));
      reason = typeof inner === "string" ? inner
        : (inner.message || (j && j.message) || (j && j.msg) ||
           (typeof (j && j.detail) === "string" ? j.detail : ""));
    } catch (_) {
      reason = String(text || "").replace(/<[^>]*>/g, " ").trim();
    }
    return { code: String(code == null ? "" : code), reason: String(reason || "").slice(0, 160) };
  }

  function classify(status, code, reason) {
    var s = Number(status) || 0;
    var h = code + " " + reason;
    if (s === 401 || s === 403 ||
        /unauthor|forbidden|invalid[_ ]?(api.?key|token)|authentication|permission|鉴权|密钥/i.test(h)) return "auth";
    if (/20012|model[_ ]?(does not exist|not exist|not found|invalid|unknown)|invalid_model|model_not_found|模型不存在/i.test(h)) return "model";
    if (s >= 500 || s === 404 || s === 0 ||
        /ENOTFOUND|ECONN|Failed to fetch|NetworkError|abort|timeout|网络|地址/i.test(h)) return "network";
    return "api";
  }

  function networkError(e) {
    var raw = String((e && e.message) || "请求失败");
    return errorOf("network", 0, "", /Failed to fetch|NetworkError|abort/i.test(raw) ? "无法连接 Base URL" : raw.slice(0, 80));
  }

  function responseError(res, text) {
    var p = parseProviderError(text);
    return errorOf(classify(res.status, p.code, p.reason), res.status, p.code, p.reason);
  }

  /**
   * 模型 ID 门禁：空、占位、展示名简写一律不放行。
   * models 来自 {baseUrl}/models，用于把 DeepSeek-V3 补全提示为 deepseek-ai/DeepSeek-V3。
   * 不强制要求包含 "/"，避免误伤 deepseek-chat / gpt-4o-mini 这类合法 ID。
   */
  function validateModelId(cfg, models) {
    var id = String((cfg && cfg.model) || "").trim();
    var list = Array.isArray(models) ? models : [];
    // 所有无效情形统一提示指定文案；补全建议只放到按钮 title，不占用状态行。
    var bad = function (suggest) {
      var r = { ok: false, model: id, error: errorOf("model", 0, "", GATE_HINT) };
      r.suggest = suggest || "";
      return r;
    };
    if (!id || PLACEHOLDER_IDS.indexOf(id) >= 0) return bad();
    var exact = false, full = "";
    for (var i = 0; i < list.length; i++) {
      var m = String(list[i]);
      if (m === id) { exact = true; break; }
      if (!full && m.indexOf("/") > 0 && m.split("/").pop().toLowerCase() === id.toLowerCase()) full = m;
    }
    if (full && !exact) return bad("模型简称需补全为完整 ID：" + full);
    for (var k = 0; k < DISPLAY_NAMES.length; k++) {
      if (DISPLAY_NAMES[k].toLowerCase() === id.toLowerCase()) return bad();
    }
    return { ok: true, model: id, error: null };
  }

  function parseCommandsFromAI(text) {
    if (!text) return [];
    var raw = text.replace(/\r/g, "\n");
    // 去掉 ``` 代码块标记
    raw = raw.replace(/```[a-zA-Z]*\n?/g, "").replace(/```/g, "");
    var lines = raw.split("\n");
    var cmds = [];
    for (var i = 0; i < lines.length; i++) {
      var line = lines[i].trim();
      if (!line) continue;
      // 去掉编号 "1. " "- "
      line = line.replace(/^\d+[\.)、]\s*/, "").replace(/^[-*]\s+/, "");
      if (!line) continue;
      // 跳过明显的自然语言说明行（无 shell 特征）
      if (/^(计划|说明|步骤|如下|我将|我会|然后|首先)/.test(line) && line.length < 80 && !/[|;&$]/.test(line) && line.indexOf("pkg") === -1) {
        continue;
      }
      if (/^#/.test(line)) continue;
      cmds.push(line);
    }
    // 若解析失败，整段当一条
    if (!cmds.length && text.trim()) cmds = [text.trim()];
    return cmds;
  }

  /** 无密钥时的本地兜底：给一组安全的只读命令，让执行链路仍可演示。 */
  function localPlan(userText) {
    var t = String(userText || "");
    var cmds = ["head -3 /etc/os-release", "uptime"];
    if (/地址|ip|网络/i.test(t)) cmds.push("hostname -I 2>/dev/null || true");
    if (/服务|进程/i.test(t)) cmds.push("ps -eo user,pid,comm | grep -E 'husk-init|linren|bash' | grep -v grep | head -12 || true");
    if (/软件|安装|包/i.test(t)) cmds.push("apt list --installed 2>/dev/null | head -10");
    if (/诊断|fork|dpkg|libc|半配置|No child processes/i.test(t)) {
      cmds = [
        "echo shell-ok",
        "true; echo exit=$?",
        "bash -c 'echo child-ok'",
        "sleep 1 & echo bg=$!; wait",
        "dpkg --audit 2>&1 | head -20",
      ];
    }
    return {
      plan: "本地规则模式（未配置密钥）：将执行 " + cmds.length + " 条只读诊断命令",
      commands: cmds,
      source: "local",
    };
  }

  // v1.0.17：停止交互需要真正终止 AI 流式/普通请求，而非仅隐藏 UI。
  var ACTIVE = [];
  function abortAll() {
    ACTIVE.slice().forEach(function (c) { try { c.abort(); } catch (e) {} });
    ACTIVE.length = 0;
  }

  async function chatCompletions(cfg, messages) {
    var url = apiBase(cfg) + "/chat/completions";
    var body = {
      model: cfg.model,
      messages: messages,
      temperature: 0.2,
    };
    var ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    if (ctrl) ACTIVE.push(ctrl);
    var res;
    try {
      try {
        res = await fetch(url, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: "Bearer " + (cfg.apiKey || ""),
          },
          body: JSON.stringify(body),
          signal: ctrl ? ctrl.signal : undefined,
        });
      } catch (e) {
        throw networkError(e);
      }
    } finally {
      var i = ACTIVE.indexOf(ctrl); if (i >= 0) ACTIVE.splice(i, 1);
    }
    if (!res.ok) {
      var errText = await res.text().catch(function () { return ""; });
      throw responseError(res, errText);
    }
    var data = await res.json();
    var content =
      (data.choices &&
        data.choices[0] &&
        data.choices[0].message &&
        data.choices[0].message.content) ||
      "";
    return content;
  }

  async function planCommands(cfg, userText, deviceInfo) {
    // 无 key：本地多步规划
    if (!cfg.apiKey || !String(cfg.apiKey).trim() || cfg.apiKey.indexOf("sk-demo") === 0) {
      return localPlan(userText);
    }

    var extra = cfg.taskPrompt ? "\n补充说明：" + cfg.taskPrompt : "";
    var userMsg =
      "设备：" +
      (deviceInfo || "未知") +
      "\n用户目标：" +
      userText +
      extra;

    try {
      var content = await chatCompletions(cfg, [
        { role: "system", content: SYSTEM_PROMPT },
        { role: "user", content: userMsg },
      ]);
      var commands = parseCommandsFromAI(content);
      return {
        plan: content.split("\n")[0] || "AI 计划",
        commands: commands,
        raw: content,
        source: "api",
      };
    } catch (e) {
      var fallback = localPlan(userText);
      fallback.error = String(e.message || e);
      fallback.plan = "API 失败，改用本地规划：" + fallback.plan;
      return fallback;
    }
  }

  async function listModels(cfg) {
    var url = apiBase(cfg) + "/models";
    var res;
    try {
      res = await fetch(url, {
        headers: { Authorization: "Bearer " + (cfg.apiKey || "") },
      });
    } catch (e) {
      throw networkError(e);
    }
    if (!res.ok) {
      var t = await res.text().catch(function () { return ""; });
      throw responseError(res, t);
    }
    return res.json();
  }

  async function testConnection(cfg, models) {
    // 二次防线：UI 已禁用按钮，这里仍拒绝空 / 简写模型 ID 落到 /chat/completions。
    var v = validateModelId(cfg, models || (cfg && cfg.models));
    if (!v.ok) throw v.error;
    var content = await chatCompletions(cfg, [
      { role: "user", content: "只回复：ok" },
    ]);
    return /ok/i.test(content) || content.length > 0;
  }

  global.AIClient = {
    PLATFORM_DEFAULTS: PLATFORM_DEFAULTS,
    platformDefaults: platformDefaults,
    planCommands: planCommands,
    listModels: listModels,
    testConnection: testConnection,
    parseCommandsFromAI: parseCommandsFromAI,
    localPlan: localPlan,
    abortAll: abortAll,
    // v1.0.21 新增：同一套校验 / URL 归一 / 错误分类供 UI 复用
    apiBase: apiBase,
    validateModelId: validateModelId,
    kindLabel: function (k) { return KIND_LABEL[k] || KIND_LABEL.api; },
    gateHint: GATE_HINT,
  };
})(window);
