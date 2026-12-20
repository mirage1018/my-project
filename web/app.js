(() => {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

  const SETTINGS_KEY = "crawler-workbench-settings-v2";
  const STATUS_MAP = {
    queued: ["待运行", "idle"],
    running: ["运行中", "running"],
    cancelling: ["取消中", "cancelling"],
    done: ["已完成", "done"],
    cancelled: ["已取消", "cancelled"],
    error: ["失败", "error"],
  };
  const RESULT_STATUS_MAP = {
    success: ["成功", "ok"],
    failed: ["失败", "err"],
    skipped: ["跳过", "skip"],
  };

  const state = {
    jobId: null,
    job: null,
    health: null,
    running: false,
    pollTimer: null,
    pollFailures: 0,
    lastLogSeq: 0,
    renderedResults: 0,
    detail: null,
    detailTab: "content",
    toastTimer: null,
    saveTimer: null,
    pendingOllamaModel: "",
  };

  // -------------------------------------------------------------------------
  // 工具
  // -------------------------------------------------------------------------
  const ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (char) => ESCAPES[char]);
  }

  function splitUrls(text) {
    return String(text || "")
      .split(/[\s,，]+/)
      .map((item) => item.trim())
      .filter(Boolean);
  }

  function formatInt(value) {
    const number = Number(value);
    return Number.isFinite(number) ? number.toLocaleString("zh-CN") : "0";
  }

  function formatMs(value) {
    const ms = Number(value);
    if (!Number.isFinite(ms) || ms <= 0) return "0ms";
    if (ms >= 1000) return `${(ms / 1000).toFixed(1)}s`;
    return `${Math.round(ms)}ms`;
  }

  function formatPercent(value) {
    const number = Number(value);
    return Number.isFinite(number) ? `${(number * 100).toFixed(1)}%` : "—";
  }

  function formatTime(value) {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value || "").slice(11, 19);
    return date.toLocaleTimeString("zh-CN", { hour12: false });
  }

  function shortUrl(url, limit = 64) {
    const text = String(url || "");
    return text.length > limit ? `${text.slice(0, limit - 1)}…` : text;
  }

  function toast(message, type = "info") {
    const element = $("#toast");
    element.textContent = message;
    element.className = `toast${type !== "info" ? ` ${type}` : ""}`;
    element.hidden = false;
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => {
      element.hidden = true;
    }, 3800);
  }

  async function api(path, options = {}) {
    const response = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
    let data = null;
    try {
      data = await response.json();
    } catch {
      // 非 JSON 响应，下面按状态码报错
    }
    if (!response.ok) {
      throw new Error((data && data.error) || `请求失败（HTTP ${response.status}）`);
    }
    return data;
  }

  function setService(online) {
    const element = $("#serviceStatus");
    element.classList.toggle("offline", !online);
    $("#serviceText").textContent = online ? "服务就绪" : "服务离线";
  }

  // -------------------------------------------------------------------------
  // 设置持久化（不保存 API Key、目的和联系方式）
  // -------------------------------------------------------------------------
  function collectSettings() {
    return {
      userAgent: $("#userAgent").value,
      pageTimeout: $("#pageTimeout").value,
      retries: $("#retries").value,
      delay: $("#delay").value,
      concurrency: $("#concurrency").value,
      maxPages: $("#maxPages").value,
      maxDepth: $("#maxDepth").value,
      checkRobots: $("#checkRobots").checked,
      robotsOnError: $("#robotsOnError").checked,
      followLinks: $("#followLinks").checked,
      allowedDomains: $("#allowedDomains").value,
      parserMode: $("#parserMode").value,
      grayPercent: $("#grayPercent").value,
      outputFields: $("#outputFields").value,
      deduplicate: $("#deduplicate").checked,
      privacyMode: $("#privacyMode").checked,
      stateFile: $("#stateFile").value,
      needEnabled: $("#needEnabled").checked,
      ai: $("#aiToggle").checked,
      ollamaModel: $("#ollamaModel").value,
      baseUrl: $("#baseUrl").value,
      model: $("#model").value,
      prompt: $("#prompt").value,
    };
  }

  function saveSettings() {
    try {
      localStorage.setItem(SETTINGS_KEY, JSON.stringify(collectSettings()));
    } catch {
      // 隐私模式 / 存储已满，忽略即可
    }
  }

  function scheduleSave() {
    clearTimeout(state.saveTimer);
    state.saveTimer = setTimeout(saveSettings, 300);
  }

  function restoreSettings() {
    let saved = null;
    try {
      saved = JSON.parse(localStorage.getItem(SETTINGS_KEY) || "null");
    } catch {
      saved = null;
    }
    if (!saved || typeof saved !== "object") return;

    const textFields = {
      userAgent: "userAgent",
      pageTimeout: "pageTimeout",
      retries: "retries",
      delay: "delay",
      concurrency: "concurrency",
      maxPages: "maxPages",
      maxDepth: "maxDepth",
      allowedDomains: "allowedDomains",
      parserMode: "parserMode",
      grayPercent: "grayPercent",
      outputFields: "outputFields",
      stateFile: "stateFile",
      baseUrl: "baseUrl",
      model: "model",
      prompt: "prompt",
    };
    Object.entries(textFields).forEach(([id, key]) => {
      if (saved[key] !== undefined && saved[key] !== null) {
        $(`#${id}`).value = saved[key];
      }
    });
    if (saved.ollamaModel) state.pendingOllamaModel = saved.ollamaModel;

    const booleans = {
      checkRobots: "checkRobots",
      robotsOnError: "robotsOnError",
      followLinks: "followLinks",
      deduplicate: "deduplicate",
      privacyMode: "privacyMode",
      needEnabled: "needEnabled",
      ai: "aiToggle",
    };
    Object.entries(booleans).forEach(([key, id]) => {
      if (typeof saved[key] === "boolean") $(`#${id}`).checked = saved[key];
    });
  }

  // -------------------------------------------------------------------------
  // 派生 UI
  // -------------------------------------------------------------------------
  function syncRobots() {
    const enabled = $("#checkRobots").checked;
    $("#robotsOnError").disabled = !enabled;
    $("#robotsOnErrorRow").classList.toggle("disabled", !enabled);
  }

  function syncNeed() {
    const enabled = $("#needEnabled").checked;
    $("#needBlock").classList.toggle("is-off", !enabled);
  }

  function syncAiFields() {
    const enabled = $("#aiToggle").checked;
    $("#aiFields").hidden = !enabled;
    $("#envKeyBadge").hidden = true;
  }

  function populateOllamaModels() {
    const select = $("#ollamaModel");
    const health = state.health;
    const models = (health && health.ollama_models) || [];
    const previous = state.pendingOllamaModel || select.value;
    select.innerHTML = "";

    if (!models.length) {
      const option = document.createElement("option");
      option.value = "";
      option.textContent = "未检测到本地模型";
      select.appendChild(option);
      select.disabled = true;
      $("#ollamaBadge").textContent = "未连接";
      $("#ollamaBadge").classList.add("warn");
      return;
    }

    models.forEach((name) => {
      const option = document.createElement("option");
      option.value = name;
      option.textContent = name;
      select.appendChild(option);
    });
    const preferred = health.ollama_default || models[0];
    select.value = models.includes(previous) ? previous : preferred;
    select.disabled = false;
    $("#ollamaBadge").textContent = `${models.length} 个模型`;
    $("#ollamaBadge").classList.remove("warn");
    state.pendingOllamaModel = select.value;
  }

  function syncAdvanced() {
    $("#grayPercentField").hidden = $("#parserMode").value !== "gray";
    $("#previewField").hidden = !$("#dryRun").checked;
  }

  function setAdvancedExpanded(expanded) {
    $("#advancedModules").hidden = !expanded;
    $("#toggleAdvanced").setAttribute("aria-expanded", String(expanded));
    $("#advancedToggleText").textContent = expanded ? "收起更多功能" : "点击展开更多功能";
  }

  function setControlsDisabled(disabled) {
    // 不使用 fieldset.disabled：开始/取消按钮现在位于 01 卡片内，
    // 直接禁用 fieldset 会连“取消任务”一起禁用。
    $("#controls").querySelectorAll("input, select, textarea, button").forEach((element) => {
      if (element.id === "cancelBtn") return;
      element.disabled = disabled;
    });
    if (!disabled) {
      syncRobots();
      syncAdvanced();
    }
  }

  function updateUrlCount() {
    const unique = new Set(splitUrls($("#urlInput").value));
    $("#urlCount").textContent = `${unique.size} 个 URL`;
  }

  function setStatus(status) {
    const [label, className] = STATUS_MAP[status] || STATUS_MAP.queued;
    const element = $("#runStatus");
    element.className = `status-pill ${className}`;
    element.textContent = label;
  }

  function setRunning(running) {
    state.running = running;
    setControlsDisabled(running);
    $("#startBtn").disabled = running;
    $("#startSpinner").hidden = !running;
    $("#startLabel").textContent = running ? "正在抓取…" : "开始抓取";
    $("#cancelBtn").disabled = !running;
    $("#cancelBtn").textContent = "取消任务";
  }

  function resetRunUI() {
    stopPolling();
    state.jobId = null;
    state.lastLogSeq = 0;
    state.renderedResults = 0;
    state.job = null;
    state.pollFailures = 0;

    setStatus("queued");
    $("#runTitle").textContent = "正在启动…";
    $("#runSubtitle").textContent = "任务已提交，等待抓取线程…";
    $("#progressBar").style.width = "0%";
    $("#progress").setAttribute("aria-valuenow", "0");
    $("#statTotal").textContent = "0";
    $("#statSuccess").textContent = "0";
    $("#statFailed").textContent = "0";
    $("#statSkipped").textContent = "0";
    $("#statDuplicates").textContent = "0";
    $("#runMetrics").hidden = true;
    $("#needPanel").hidden = true;
    $("#needSummary").textContent = "";
    $("#needFields").textContent = "";
    $("#runMetrics").innerHTML = "";
    $("#currentUrl").hidden = true;
    $("#currentUrlText").textContent = "";
    $("#runError").hidden = true;
    $("#runError").textContent = "";

    $("#emptyState").hidden = false;
    $("#tableWrap").hidden = true;
    $("#resultsBody").innerHTML = "";
    $("#resultCount").textContent = "0";
    $("#logConsole").innerHTML = '<div class="console-empty">运行日志会实时显示在这里…</div>';
    $("#jsonView").textContent = "{}";
    $("#downloadJson").disabled = true;
    $("#downloadCsv").disabled = true;
    $("#downloadAudit").disabled = true;
  }

  // -------------------------------------------------------------------------
  // 导入文件
  // -------------------------------------------------------------------------
  function arrayBufferToBase64(buffer) {
    const bytes = new Uint8Array(buffer);
    const chunkSize = 0x8000;
    let binary = "";
    for (let index = 0; index < bytes.length; index += chunkSize) {
      binary += String.fromCharCode(...bytes.subarray(index, index + chunkSize));
    }
    return btoa(binary);
  }

  async function importFile(file) {
    if (!file) return;
    if (!/\.(csv|json)$/i.test(file.name)) {
      toast("只支持 CSV / JSON 文件。", "error");
      return;
    }
    if (file.size > 10 * 1024 * 1024) {
      toast("文件不能超过 10 MB。", "error");
      return;
    }

    const dropzone = $("#dropzone");
    dropzone.classList.remove("dragover");
    const originalText = $(".drop-text", dropzone).textContent;
    $(".drop-text", dropzone).textContent = "正在解析文件…";

    try {
      const encoded = arrayBufferToBase64(await file.arrayBuffer());
      const data = await api("/api/parse-file", {
        method: "POST",
        body: JSON.stringify({ filename: file.name, b64: encoded }),
      });
      $("#urlInput").value = data.urls.join("\n");
      updateUrlCount();

      $("#fileInfo").hidden = false;
      $("#fileInfoText").textContent = `${file.name} · 识别 ${data.count} 个 URL`;
      toast(`已导入 ${data.count} 个 URL。`, "success");
    } catch (error) {
      toast(error.message, "error");
    } finally {
      $(".drop-text", dropzone).textContent = originalText;
      $("#fileInput").value = "";
    }
  }

  // -------------------------------------------------------------------------
  // 启动 / 取消 / 轮询
  // -------------------------------------------------------------------------
  function collectPayload() {
    const urls = splitUrls($("#urlInput").value);
    const resume = $("#resume").checked;
    if (!urls.length && !resume) {
      throw new Error("请先输入至少一个 URL，或导入 CSV / JSON 文件；从断点继续时可留空。");
    }

    const userNeed = $("#needEnabled").checked ? $("#userNeed").value.trim() : "";
    const aiEnabled = $("#aiToggle").checked || Boolean(userNeed);
    if ((aiEnabled || userNeed) && state.health && state.health.ollama_available === false) {
      throw new Error("未检测到本地 Ollama。请先启动 ollama serve，并确认已 pull 模型。");
    }
    if (aiEnabled && !$("#ollamaModel").value) {
      throw new Error("未选择本地 Ollama 模型，请先在 05 卡片中选择。");
    }

    const options = {
      user_agent: $("#userAgent").value.trim(),
      check_robots: $("#checkRobots").checked,
      robots_on_error: $("#robotsOnError").checked ? "skip" : "allow",
      page_timeout: Number($("#pageTimeout").value) || 10,
      retries: Number($("#retries").value) || 0,
      delay: Number($("#delay").value) || 0,
      concurrency: Number($("#concurrency").value) || 1,
      max_pages: Number($("#maxPages").value) || 10,
      max_depth: Number($("#maxDepth").value) || 2,
      allowed_domains: $("#allowedDomains").value.trim(),
      follow_links: $("#followLinks").checked,
      parser: $("#parserMode").value,
      gray_percent: Number($("#grayPercent").value) || 0,
      output_fields: $("#outputFields").value.trim(),
      deduplicate: $("#deduplicate").checked,
      privacy: $("#privacyMode").checked,
      state_file: $("#stateFile").value.trim(),
      resume: $("#resume").checked,
      dry_run: $("#dryRun").checked,
      preview_count: Number($("#previewCount").value) || 5,
      insecure: $("#insecure").checked,
      purpose: $("#purpose").value.trim(),
      contact: $("#contact").value.trim(),
      ai: aiEnabled,
      model_provider: "ollama",
      ollama_model: $("#ollamaModel").value,
      // 拓展演示字段：后端不会用它们发起联网请求
      api_key: $("#apiKey").value.trim(),
      base_url: $("#baseUrl").value.trim(),
      model: $("#model").value.trim(),
      prompt: $("#prompt").value.trim(),
      user_need: userNeed,
    };

    if (options.user_need && !options.ai) {
      throw new Error("填写中文需求时会自动启用本地模型。");
    }
    if (options.resume && !options.state_file) {
      // 服务端会使用默认 output/crawl_state.json；这里只提示用户确认
      console.info("resume: 使用默认断点文件 output/crawl_state.json");
    }

    return { urls, options };
  }

  async function startRun() {
    if (state.running) return;

    let payload;
    try {
      payload = collectPayload();
    } catch (error) {
      toast(error.message, "error");
      $("#urlInput").focus();
      return;
    }

    resetRunUI();
    setRunning(true);

    try {
      const data = await api("/api/jobs", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      state.jobId = data.job_id;
      state.lastLogSeq = 0;
      state.pollFailures = 0;

      // API Key 不留在页面上
      if (payload.options.ai && payload.options.api_key) {
        $("#apiKey").value = "";
      }

      if (window.innerWidth < 1080) {
        $(".workspace").scrollIntoView({ behavior: "smooth", block: "start" });
      }
      startPolling();
    } catch (error) {
      setRunning(false);
      setStatus("error");
      $("#runTitle").textContent = "启动失败";
      $("#runSubtitle").textContent = "请检查左侧配置后重试";
      $("#runError").hidden = false;
      $("#runError").textContent = error.message;
      toast(error.message, "error");
    }
  }

  function startPolling() {
    stopPolling();
    state.pollFailures = 0;
    state.pollTimer = setInterval(pollJob, 800);
    pollJob();
  }

  function stopPolling() {
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  async function pollJob() {
    if (!state.jobId) return;
    const jobId = state.jobId;

    try {
      const job = await api(`/api/jobs/${jobId}?since=${state.lastLogSeq}`);
      if (state.jobId !== jobId) return;
      state.job = job;
      state.pollFailures = 0;
      setService(true);
      renderJob(job);

      if (["done", "error", "cancelled"].includes(job.status)) {
        stopPolling();
        setRunning(false);
        if (job.status === "done") {
          if (job.dry_run) {
            toast(`Dry-run 预览完成：${job.progress.done} 条，未写正式文件。`, "success");
          } else {
            toast(`抓取完成：成功 ${job.progress.success}，失败 ${job.progress.failed}。`, "success");
          }
        } else if (job.status === "cancelled") {
          toast("任务已取消，断点与已完成部分已保存。");
        } else {
          toast(job.error || "任务运行失败。", "error");
        }
      }
    } catch (error) {
      state.pollFailures += 1;
      console.error(error);
      if (state.pollFailures >= 5) {
        stopPolling();
        setRunning(false);
        setService(false);
        setStatus("error");
        $("#runTitle").textContent = "连接中断";
        $("#runSubtitle").textContent = "无法从本地服务获取任务状态";
        $("#runError").hidden = false;
        $("#runError").textContent = error.message;
      }
    }
  }

  async function cancelRun() {
    if (!state.jobId || !state.running) return;
    $("#cancelBtn").disabled = true;
    $("#cancelBtn").textContent = "正在取消…";

    try {
      const job = await api(`/api/jobs/${state.jobId}/cancel`, { method: "POST" });
      state.job = job;
      renderJob(job);
    } catch (error) {
      toast(error.message, "error");
      if (state.running) {
        $("#cancelBtn").disabled = false;
        $("#cancelBtn").textContent = "取消任务";
      }
    }
  }

  // -------------------------------------------------------------------------
  // 渲染任务
  // -------------------------------------------------------------------------
  function renderMetrics(job) {
    const metrics = job.metrics || {};
    const hasMetrics = Object.keys(metrics).length > 0;
    const element = $("#runMetrics");
    if (!hasMetrics) {
      element.hidden = true;
      element.innerHTML = "";
      return;
    }

    const chips = [
      ["用时", formatMs(metrics.duration_ms || job.elapsed_ms)],
      ["完成率", formatPercent(metrics.completion_rate)],
      ["中止率", formatPercent(metrics.abort_rate)],
      ["重试成功", `${formatInt(metrics.retry_success)} / ${formatInt(metrics.retries)}`],
      ["速度", `${Number(metrics.pages_per_min || 0).toFixed(1)} 页/分`],
      ["请求", formatInt(metrics.requests)],
      ["审计", `${formatInt(job.audit_count)} 条`],
    ];
    element.innerHTML = chips
      .map(([label, value]) => `<span class="metric-chip"><b>${escapeHtml(value)}</b>${escapeHtml(label)}</span>`)
      .join("");
    element.hidden = false;
  }

  function renderRequirement(job) {
    const panel = $("#needPanel");
    const plan = job.requirement || {};
    const fields = Array.isArray(plan.fields) ? plan.fields : [];
    if (!fields.length) {
      panel.hidden = true;
      return;
    }

    panel.hidden = false;
    $("#needSummary").textContent = plan.summary || "已解析中文需求";
    const wrap = $("#needFields");
    wrap.textContent = "";
    fields.forEach((field) => {
      if (!field || !field.name) return;
      const chip = document.createElement("span");
      chip.className = "need-chip";
      chip.title = field.description || "";

      const name = document.createElement("b");
      name.textContent = field.name;
      const type = document.createElement("span");
      type.textContent = ` · ${field.type || "string"}`;
      chip.append(name, type);
      wrap.append(chip);
    });
  }

  function renderJob(job) {
    const progress = job.progress || {};
    const done = Number(progress.done) || 0;
    const total = Number(progress.total) || 0;

    setStatus(job.status);
    $("#statTotal").textContent = formatInt(total);
    $("#statSuccess").textContent = formatInt(progress.success);
    $("#statFailed").textContent = formatInt(progress.failed);
    $("#statSkipped").textContent = formatInt(progress.skipped);
    $("#statDuplicates").textContent = formatInt(progress.duplicates);

    const percent = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;
    $("#progressBar").style.width = `${percent}%`;
    $("#progress").setAttribute("aria-valuenow", String(percent));

    if (job.status === "queued") {
      $("#runTitle").textContent = "任务已创建";
      $("#runSubtitle").textContent = "等待抓取线程启动…";
    } else if (job.status === "running") {
      $("#runTitle").textContent = "正在抓取";
      $("#runSubtitle").textContent =
        `已完成 ${done} / ${total}，成功 ${progress.success}，失败 ${progress.failed}，` +
        `重复 ${progress.duplicates}，${Number(progress.rate || 0).toFixed(1)} 页/秒`;
    } else if (job.status === "cancelling") {
      $("#runTitle").textContent = "正在取消";
      $("#runSubtitle").textContent = "等待当前页面处理结束后停止，并保存断点…";
    } else if (job.status === "done") {
      $("#runTitle").textContent = job.dry_run ? "预览完成" : "抓取完成";
      $("#runSubtitle").textContent = job.dry_run
        ? `Dry-run 处理 ${done} 条，未写正式文件；审计日志 ${formatInt(job.audit_count)} 条。`
        : `共 ${total} 个 URL，用时 ${formatMs(job.elapsed_ms)}；JSON / CSV / 审计日志已保存到 output/。`;
    } else if (job.status === "cancelled") {
      $("#runTitle").textContent = "任务已取消";
      $("#runSubtitle").textContent = `已处理 ${done} / ${total}，断点已保存；勾选“从断点继续”可恢复。`;
    } else if (job.status === "error") {
      $("#runTitle").textContent = "运行失败";
      $("#runSubtitle").textContent = "请查看下方错误信息和运行日志";
    }

    renderMetrics(job);
    renderRequirement(job);

    if (job.status === "running" || job.status === "cancelling") {
      $("#currentUrl").hidden = !job.current_url;
      $("#currentUrlText").textContent = job.current_url || "";
      $("#currentUrlText").title = job.current_url || "";
    } else {
      $("#currentUrl").hidden = true;
    }

    const errorText = job.error || job.save_error;
    if (errorText) {
      $("#runError").hidden = false;
      $("#runError").textContent = job.error
        ? job.error
        : `结果保存失败：${job.save_error}`;
    } else {
      $("#runError").hidden = true;
    }

    appendLogs(job.logs || []);

    $("#resultCount").textContent = formatInt(job.results.length);
    if (job.results.length !== state.renderedResults) {
      renderResults(job.results);
      state.renderedResults = job.results.length;
    }

    const files = job.files || {};
    $("#downloadJson").disabled = !files.json;
    $("#downloadCsv").disabled = !files.csv;
    $("#downloadAudit").disabled = !files.audit;

    const view = { ...job };
    delete view.logs;
    view.log_count = job.log_seq;
    $("#jsonView").textContent = JSON.stringify(view, null, 2);

    if (job.status === "cancelling") {
      $("#cancelBtn").disabled = true;
      $("#cancelBtn").textContent = "正在取消…";
    }
  }

  function appendLogs(logs) {
    if (!logs.length) return;

    const consoleElement = $("#logConsole");
    const empty = $(".console-empty", consoleElement);
    if (empty) empty.remove();

    const nearBottom =
      consoleElement.scrollHeight - consoleElement.scrollTop - consoleElement.clientHeight < 80;
    const fragment = document.createDocumentFragment();

    logs.forEach((log) => {
      const line = document.createElement("div");
      line.className = `log-line ${log.level || "info"}`;

      const time = document.createElement("span");
      time.className = "log-time";
      time.textContent = formatTime(log.time);

      const level = document.createElement("span");
      level.className = "log-level";
      level.textContent = String(log.level || "info").toUpperCase();

      const message = document.createElement("span");
      message.className = "log-message";
      message.textContent = log.message || "";

      line.append(time, level, message);
      fragment.appendChild(line);
      state.lastLogSeq = Math.max(state.lastLogSeq, Number(log.seq) || 0);
    });

    consoleElement.appendChild(fragment);

    // 限制 DOM 节点数量，避免超长任务拖慢页面
    while (consoleElement.childElementCount > 1600) {
      consoleElement.firstElementChild.remove();
    }
    if (nearBottom) consoleElement.scrollTop = consoleElement.scrollHeight;
  }

  function resultBadge(result) {
    if (result.duplicate) return '<span class="badge-status skip">重复</span>';
    const [label, className] = RESULT_STATUS_MAP[result.status] || ["未知", "skip"];
    return `<span class="badge-status ${className}">${label}</span>`;
  }

  function renderResults(results) {
    const emptyState = $("#emptyState");
    const tableWrap = $("#tableWrap");
    const tbody = $("#resultsBody");

    if (!results.length) {
      emptyState.hidden = false;
      tableWrap.hidden = true;
      tbody.innerHTML = "";
      return;
    }

    emptyState.hidden = true;
    tableWrap.hidden = false;
    tbody.innerHTML = results
      .map((result) => {
        const aiWarning = result.ai_error
          ? `<span class="mini-warn" title="${escapeHtml(result.ai_error)}">AI</span>`
          : "";
        const parser = result.parser_used
          ? `<span class="mini-tag">${escapeHtml(result.parser_used)}</span>`
          : "";
        return `
          <tr data-index="${Number(result.index)}" tabindex="0" title="点击查看正文">
            <td class="col-index">${Number(result.index)}</td>
            <td class="col-status">${resultBadge(result)}</td>
            <td class="url-cell" title="${escapeHtml(result.url)}">${escapeHtml(shortUrl(result.url))}</td>
            <td class="title-cell" title="${escapeHtml(result.title || "")}">${escapeHtml(result.title || "—")}${aiWarning}${parser}</td>
            <td class="col-num">${formatInt(result.content_chars)}</td>
            <td class="col-num">${formatInt(result.attempts)}</td>
            <td class="col-num">${formatMs(result.elapsed_ms)}</td>
          </tr>`;
      })
      .join("");
  }

  // -------------------------------------------------------------------------
  // 详情弹窗
  // -------------------------------------------------------------------------
  async function openDetail(index) {
    if (!state.jobId) return;
    try {
      const detail = await api(`/api/jobs/${state.jobId}/results/${index}`);
      state.detail = detail;
      state.detailTab = "content";
      renderDetail();
      $("#modal").hidden = false;
      document.body.style.overflow = "hidden";
      $("#modalClose").focus();
    } catch (error) {
      toast(error.message, "error");
    }
  }

  function detailStatus(detail) {
    const [label, className] = RESULT_STATUS_MAP[detail.status] || ["未知", "idle"];
    const element = $("#modalStatus");
    element.className = `status-pill ${className}`;
    element.textContent = detail.duplicate ? "重复内容" : label;
  }

  function detailText(detail) {
    if (state.detailTab === "data") {
      return detail.data === null || detail.data === undefined
        ? "没有结构化数据。"
        : JSON.stringify(detail.data, null, 2);
    }
    if (state.detailTab === "raw") {
      if (detail.ai_raw) return detail.ai_raw;
      return detail.ai_error ? `AI 提取失败：\n${detail.ai_error}` : "没有 AI 原始回答。";
    }

    let text = detail.content || "";
    if (!text) {
      text = detail.skipped_reason || detail.error
        ? `未保存正文：\n${detail.skipped_reason || detail.error}`
        : "没有正文内容。";
    }
    if (detail.ai_error) {
      text += `\n\n---\nAI 提取失败：${detail.ai_error}`;
    }
    return text;
  }

  function renderDetail() {
    const detail = state.detail;
    if (!detail) return;

    detailStatus(detail);
    $("#modalTitle").textContent = detail.title || "（无标题）";
    const link = $("#modalUrl");
    link.href = detail.url;
    link.textContent = detail.url;

    const meta = [
      `HTTP <b>${escapeHtml(detail.http_status || "—")}</b>`,
      `正文 <b>${formatInt(detail.content_chars)}</b> 字符`,
      `尝试 <b>${formatInt(detail.attempts)}</b> 次`,
      `耗时 <b>${formatMs(detail.elapsed_ms)}</b>`,
    ];
    if (detail.depth) meta.push(`深度 <b>${formatInt(detail.depth)}</b>`);
    if (detail.parser_used) meta.push(`解析 <b>${escapeHtml(detail.parser_used)}</b>`);
    if (detail.author) meta.push(`作者 <b>${escapeHtml(detail.author)}</b>`);
    if (detail.publish_date) meta.push(`日期 <b>${escapeHtml(detail.publish_date)}</b>`);
    if (detail.duplicate) meta.push('<span class="meta-chip error-chip">重复内容</span>');
    if (detail.ai_error) meta.push('<span class="meta-chip error-chip">AI 提取失败</span>');
    if (detail.fingerprint) {
      meta.push(`指纹 <b>${escapeHtml(String(detail.fingerprint).slice(0, 12))}…</b>`);
    }
    $("#modalMeta").innerHTML = meta.map((item) => `<span class="meta-chip">${item}</span>`).join("");

    $$(".modal-tab").forEach((button) => {
      button.classList.toggle("active", button.dataset.detail === state.detailTab);
    });

    $("#modalBody").textContent = detailText(detail);
  }

  function closeModal() {
    $("#modal").hidden = true;
    document.body.style.overflow = "";
    state.detail = null;
  }

  async function copyDetail() {
    const text = $("#modalBody").textContent;
    try {
      await navigator.clipboard.writeText(text);
      toast("已复制到剪贴板。", "success");
    } catch {
      const textarea = document.createElement("textarea");
      textarea.value = text;
      textarea.style.position = "fixed";
      textarea.style.opacity = "0";
      document.body.appendChild(textarea);
      textarea.select();
      try {
        document.execCommand("copy");
        toast("已复制到剪贴板。", "success");
      } catch {
        toast("复制失败，请手动选择文本。", "error");
      }
      textarea.remove();
    }
  }

  // -------------------------------------------------------------------------
  // 下载
  // -------------------------------------------------------------------------
  async function download(format) {
    if (!state.jobId) return;
    try {
      const response = await fetch(`/api/jobs/${state.jobId}/download?format=${format}`);
      if (!response.ok) {
        const data = await response.json().catch(() => null);
        throw new Error((data && data.error) || "下载失败。");
      }
      const blob = await response.blob();
      const disposition = response.headers.get("Content-Disposition") || "";
      const encodedName = disposition.match(/filename\*=UTF-8''([^;]+)/i);
      let downloadName = `crawl_${state.jobId}.${format === "audit" ? "audit.jsonl" : format}`;
      if (encodedName) {
        try {
          downloadName = decodeURIComponent(encodedName[1]);
        } catch {
          // 文件名编码异常时保留回退名称
        }
      }
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = downloadName;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    } catch (error) {
      toast(error.message, "error");
    }
  }

  // -------------------------------------------------------------------------
  // 健康检查
  // -------------------------------------------------------------------------
  async function loadHealth() {
    try {
      const health = await api("/api/health");
      state.health = health;
      $("#crawl4aiVersion").textContent = health.crawl4ai || "未安装";
      $("#scrapegraphaiVersion").textContent = health.scrapegraphai || "未安装";
      setService(true);
      populateOllamaModels();
      syncAiFields();
    } catch {
      state.health = null;
      $("#crawl4aiVersion").textContent = "—";
      $("#scrapegraphaiVersion").textContent = "—";
      setService(false);
    }
  }

  // -------------------------------------------------------------------------
  // 事件绑定
  // -------------------------------------------------------------------------
  function switchTab(name) {
    $$(".tab").forEach((button) => {
      button.classList.toggle("active", button.dataset.tab === name);
    });
    ["results", "logs", "json"].forEach((tab) => {
      $(`#panel-${tab}`).hidden = tab !== name;
    });
  }

  function bindEvents() {
    $("#urlInput").addEventListener("input", updateUrlCount);

    $("#clearUrls").addEventListener("click", () => {
      $("#urlInput").value = "";
      $("#fileInfo").hidden = true;
      $("#fileInfoText").textContent = "";
      updateUrlCount();
      $("#urlInput").focus();
    });

    $("#fileClear").addEventListener("click", () => {
      $("#fileInfo").hidden = true;
      $("#fileInfoText").textContent = "";
    });

    $("#fileInput").addEventListener("change", (event) => {
      const file = event.target.files && event.target.files[0];
      if (file) importFile(file);
    });

    const dropzone = $("#dropzone");
    ["dragenter", "dragover"].forEach((type) => {
      dropzone.addEventListener(type, (event) => {
        event.preventDefault();
        dropzone.classList.add("dragover");
      });
    });
    ["dragleave", "drop"].forEach((type) => {
      dropzone.addEventListener(type, (event) => {
        event.preventDefault();
        dropzone.classList.remove("dragover");
      });
    });
    dropzone.addEventListener("drop", (event) => {
      const file = event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0];
      if (file) importFile(file);
    });

    // 防止文件被拖到页面其他位置时浏览器直接打开
    ["dragover", "drop"].forEach((type) => {
      document.addEventListener(type, (event) => event.preventDefault());
    });

    $("#checkRobots").addEventListener("change", () => {
      syncRobots();
      saveSettings();
    });
    $("#robotsOnError").addEventListener("change", saveSettings);
    $("#needEnabled").addEventListener("change", () => {
      syncNeed();
      saveSettings();
    });
    $("#userNeed").addEventListener("input", () => {
      if ($("#userNeed").value.trim() && !$("#aiToggle").checked) {
        $("#aiToggle").checked = true;
        syncAiFields();
      }
      scheduleSave();
    });
    $("#ollamaModel").addEventListener("change", saveSettings);
    $("#aiToggle").addEventListener("change", () => {
      syncAiFields();
      saveSettings();
    });
    $("#parserMode").addEventListener("change", () => {
      syncAdvanced();
      saveSettings();
    });
    $("#dryRun").addEventListener("change", () => {
      syncAdvanced();
      saveSettings();
    });
    $("#resume").addEventListener("change", saveSettings);

    $("#toggleAdvanced").addEventListener("click", () => {
      setAdvancedExpanded($("#advancedModules").hidden);
    });

    $("#toggleKey").addEventListener("click", () => {
      const input = $("#apiKey");
      const show = input.type === "password";
      input.type = show ? "text" : "password";
      $("#toggleKey").textContent = show ? "隐藏" : "显示";
    });

    [
      "userAgent", "pageTimeout", "retries", "delay", "concurrency", "maxPages", "maxDepth",
      "allowedDomains", "grayPercent", "outputFields", "stateFile", "baseUrl", "model", "prompt",
    ].forEach((id) => {
      $(`#${id}`).addEventListener("input", scheduleSave);
    });
    ["followLinks", "deduplicate", "privacyMode", "insecure"].forEach((id) => {
      $(`#${id}`).addEventListener("change", saveSettings);
    });

    $("#startBtn").addEventListener("click", startRun);
    $("#cancelBtn").addEventListener("click", cancelRun);

    $$(".tab").forEach((button) => {
      button.addEventListener("click", () => switchTab(button.dataset.tab));
    });

    $("#resultsBody").addEventListener("click", (event) => {
      const row = event.target.closest("tr[data-index]");
      if (row) openDetail(Number(row.dataset.index));
    });
    $("#resultsBody").addEventListener("keydown", (event) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      const row = event.target.closest("tr[data-index]");
      if (row) {
        event.preventDefault();
        openDetail(Number(row.dataset.index));
      }
    });

    $("#downloadJson").addEventListener("click", () => download("json"));
    $("#downloadCsv").addEventListener("click", () => download("csv"));
    $("#downloadAudit").addEventListener("click", () => download("audit"));

    $("#modalClose").addEventListener("click", closeModal);
    $("#modal").addEventListener("click", (event) => {
      if (event.target === $("#modal")) closeModal();
    });
    $$(".modal-tab").forEach((button) => {
      button.addEventListener("click", () => {
        state.detailTab = button.dataset.detail;
        renderDetail();
      });
    });
    $("#copyDetail").addEventListener("click", copyDetail);

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !$("#modal").hidden) {
        closeModal();
        return;
      }
      if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
        event.preventDefault();
        if (!state.running) startRun();
      }
    });

    window.addEventListener("beforeunload", (event) => {
      if (!state.running) return;
      event.preventDefault();
      event.returnValue = "";
    });
  }

  // -------------------------------------------------------------------------
  // 初始化
  // -------------------------------------------------------------------------
  function init() {
    restoreSettings();
    bindEvents();
    syncRobots();
    syncAdvanced();
    syncNeed();
    syncAiFields();
    updateUrlCount();
    loadHealth();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
