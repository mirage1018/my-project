/* 图表工作台前端：只依赖本地打包的 ECharts / Plotly，不访问任何外网。 */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const el = {
    datasetName: $("datasetName"),
    datasetMeta: $("datasetMeta"),
    kindSelect: $("kindSelect"),
    engineBox: $("engineBox"),
    btnRefresh: $("btnRefresh"),
    btnPick: $("btnPick"),
    btnFolder: $("btnFolder"),
    btnExportPng: $("btnExportPng"),
    btnExportSvg: $("btnExportSvg"),
    modeBox: $("modeBox"),
    drillBar: $("drillBar"),
    drillName: $("drillName"),
    btnDrillBack: $("btnDrillBack"),
    fileInput: $("fileInput"),
    statusDot: $("statusDot"),
    chartCard: $("chartCard"),
    chart: $("chart"),
    plotly: $("plotly"),
    chartEmpty: $("chartEmpty"),
    hintKind: $("hintKind"),
    hintEngine: $("hintEngine"),
    noteLine: $("noteLine"),
    side: $("side"),
    btnSideToggle: $("btnSideToggle"),
    reason: $("reason"),
    metaType: $("metaType"),
    metaRows: $("metaRows"),
    metaFiles: $("metaFiles"),
    metaMode: $("metaMode"),
    tierBlock: $("tierBlock"),
    tierColumn: $("tierColumn"),
    tiers: $("tiers"),
    tierDetail: $("tierDetail"),
    recordBlock: $("recordBlock"),
    records: $("records"),
    files: $("files"),
    history: $("history"),
    cmd: $("cmd"),
    btnSend: $("btnSend"),
    chipWatch: $("chipWatch"),
    overlay: $("overlay"),
    drawer: $("drawer"),
    drawerTitle: $("drawerTitle"),
    drawerBody: $("drawerBody"),
    drawerFoot: $("drawerFoot"),
    drawerClose: $("drawerClose"),
    dropzone: $("dropzone"),
    toast: $("toast"),
    agent: $("agent"),
    agentChat: $("agentChat"),
    agentStatus: $("agentStatus"),
    agentLogBox: $("agentLogBox"),
    agentLogCount: $("agentLogCount"),
    btnAgentToggle: $("btnAgentToggle"),
    btnPickChart: $("btnPickChart"),
    chartPicker: $("chartPicker"),
    pickerGrid: $("pickerGrid"),
    pickerClose: $("pickerClose"),
    pickerHint: $("pickerHint"),
    matchBadge: $("matchBadge"),
  };

  const st = {
    version: -1,
    data: null,
    chart: null,
    engine: "echarts",
    chartKind: "",
    geoReady: false,
    cityMaps: {},
    ec: null,
    plotlyDrawn: false,
    busy: false,
    watch: false,
    loading: false,
    mode: "normal",
    drill: null,
    drillable: {},
    lastOption: null,
    pollTimer: null,
    eventSource: null,
    agentSig: "",
    logSig: "",
    pickerSig: "",
  };

  /* ------------------------------------------------------------ 基础工具 */
  function toast(message, ms) {
    el.toast.textContent = message;
    el.toast.classList.add("show");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.toast.classList.remove("show"), ms || 2200);
  }

  async function jget(url) {
    const res = await fetch(url, { cache: "no-store" });
    if (!res.ok) throw new Error("HTTP " + res.status);
    return res.json();
  }

  async function jpost(url, payload, headers) {
    const res = await fetch(url, {
      method: "POST",
      headers: Object.assign({ "Content-Type": "application/json" }, headers || {}),
      body: typeof payload === "string" ? payload : JSON.stringify(payload || {}),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.ok === false) {
      throw new Error(data.message || "请求失败（HTTP " + res.status + "）");
    }
    return data;
  }

  function esc(text) {
    return String(text == null ? "" : text).replace(/[&<>"']/g, (c) => (
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
    ));
  }

  function setBusy(on) {
    st.busy = on;
    el.statusDot.classList.toggle("busy", !!on);
    el.btnRefresh.disabled = !!on;
  }

  function applyMode(mode) {
    st.mode = mode === "pro" ? "pro" : "normal";
    const pro = st.mode === "pro";
    if (el.modeBox) {
      el.modeBox.querySelectorAll("button").forEach((btn) => {
        btn.classList.toggle("active", btn.dataset.mode === st.mode);
      });
    }
    const hasChart = !!(st.data && st.data.chart);
    el.btnExportPng.style.display = pro && hasChart ? "" : "none";
    el.btnExportSvg.style.display = pro && hasChart ? "" : "none";
    if (!pro) el.drillBar.style.display = "none";
  }

  function renderDrillBar() {
    const drill = st.drill;
    if (st.mode !== "pro" || !drill || !drill.province) {
      el.drillBar.style.display = "none";
      return;
    }
    el.drillName.textContent = "已下钻：" + drill.province;
    el.drillBar.style.display = "";
  }

  /* ------------------------------------------------------------ 状态同步 */
  async function refresh(force) {
    if (st.loading) return;
    st.loading = true;
    try {
      const data = await jget("/text/api/state");
      applyState(data, force);
    } catch (err) {
      el.statusDot.classList.add("busy");
      el.statusDot.title = "与本地服务的连接中断，稍后自动重试";
    } finally {
      st.loading = false;
    }
  }

  function renderAgent(data) {
    if (!el.agentChat) return;
    const chat = data.chat || [];
    const logs = data.logs || [];
    const running = !!(data.status && data.status.running);

    if (el.agentStatus) {
      el.agentStatus.textContent = running ? "处理中…" : "空闲";
      el.agentStatus.classList.toggle("busy", running);
    }

    const sig = chat.length + ":" + chat.map((m) => m.time + m.role + m.text.length).join("|");
    if (sig !== st.agentSig) {
      st.agentSig = sig;
      const stick = el.agentChat.scrollHeight - el.agentChat.scrollTop -
        el.agentChat.clientHeight < 80;
      if (!chat.length) {
        el.agentChat.innerHTML = '<span class="empty-tip">还没有对话。在下面输入框发文件路径或说「帮助」。</span>';
      } else {
        el.agentChat.innerHTML = chat.map((m) => (
          '<div class="msg ' + (m.role === "user" ? "user" : "agent") + '">' +
          '<div class="msg-role">' + (m.role === "user" ? "🧑 你" : "🤖 智能体") + "</div>" +
          '<div class="msg-text">' + esc(m.text) + "</div>" +
          '<div class="msg-time">' + esc(m.time || "") + "</div></div>"
        )).join("");
      }
      if (stick) el.agentChat.scrollTop = el.agentChat.scrollHeight;
    }

    if (el.agentLogBox) {
      const logSig = logs.length + ":" + (logs.length ? logs[logs.length - 1].time + logs[logs.length - 1].text : "");
      if (logSig !== st.logSig) {
        st.logSig = logSig;
        const stick = el.agentLogBox.scrollHeight - el.agentLogBox.scrollTop -
          el.agentLogBox.clientHeight < 80;
        el.agentLogBox.textContent = logs.length
          ? logs.map((l) => "[" + (l.time || "") + "] " + l.text).join("\n")
          : "暂无日志";
        if (stick) el.agentLogBox.scrollTop = el.agentLogBox.scrollHeight;
      }
      if (el.agentLogCount) el.agentLogCount.textContent = logs.length ? "(" + logs.length + ")" : "";
    }
  }

  function renderMatch(data) {
    if (!el.matchBadge) return;
    const match = data.match;
    if (match && typeof match.percent === "number") {
      el.matchBadge.textContent = "匹配度 " + match.percent + "%";
      el.matchBadge.dataset.level = match.percent >= 90 ? "high"
        : (match.percent >= 60 ? "mid" : "low");
      el.matchBadge.title = match.reason || "";
    } else {
      el.matchBadge.textContent = "匹配度 —";
      el.matchBadge.dataset.level = "";
      el.matchBadge.title = "";
    }
  }

  function renderPicker(data) {
    if (!el.chartPicker) return;
    const picker = data.chart_picker || {};
    const open = !data.empty && !!picker.open;
    if (!open) {
      el.chartPicker.style.display = "none";
      st.pickerSig = "";
      return;
    }
    const scores = data.chart_scores || [];
    const current = data.chart ? data.chart.kind : "";
    const sig = String(data.version) + ":" + current + ":" +
      scores.map((s) => s.kind + "=" + s.score).join(",");
    el.chartPicker.style.display = "";
    if (sig === st.pickerSig) return;
    st.pickerSig = sig;
    if (el.pickerHint) {
      el.pickerHint.textContent = "按数据匹配度从高到低排序，点击一种即可在中间绘图；也可关闭后先看推荐图。";
    }
    const maxRows = scores.map((s) => Number(s.percent) || 0);
    const maxPct = maxRows.length ? Math.max.apply(null, maxRows) : 100;
    el.pickerGrid.innerHTML = scores.map((s) => {
      const pct = Number(s.percent) || 0;
      const width = maxPct > 0 ? Math.max(4, Math.round(pct * 100 / maxPct)) : 0;
      const cls = ["pick-card"];
      if (s.kind === current) cls.push("current");
      if (s.recommended) cls.push("recommended");
      if (!s.allowed) cls.push("unavailable");
      const badge = s.kind === current ? '<span class="pick-badge current">当前</span>'
        : (s.recommended ? '<span class="pick-badge rec">推荐</span>' : "");
      return '<button type="button" class="' + cls.join(" ") + '" data-pick-kind="' + esc(s.kind) + '"' +
        (s.allowed ? "" : ' disabled title="当前数据缺少绘制该图所需的列或结构"') + ">" +
        '<span class="pick-top"><span class="pick-name">' + esc(s.name || s.kind) + "</span>" + badge +
        '<span class="pick-pct">' + pct + "%</span></span>" +
        '<span class="pick-bar"><i style="width:' + width + '%"></i></span>' +
        '<span class="pick-reason">' + esc(s.reason || "") + "</span>" +
        '<span class="pick-group">' + esc(s.group_name || s.group || "") + "</span></button>";
    }).join("") || '<span class="empty-tip">暂无可匹配的图表类型。</span>';
  }

  function applyState(data, force) {
    st.data = data;
    renderAgent(data);
    renderMatch(data);
    renderPicker(data);
    if (typeof data.watch === "boolean") {
      st.watch = data.watch;
      if (el.chipWatch) {
        el.chipWatch.classList.toggle("on", st.watch);
        el.chipWatch.textContent = st.watch ? "📡 正在监听源文件" : "📡 监听源文件";
      }
    }
    applyMode(data.mode || st.mode);
    st.drill = data.drill || null;
    st.drillable = data.drillable || {};
    const running = !!(data.status && data.status.running);
    setBusy(running);
    document.title = data.empty ? "图表工作台" : ((data.chart && data.chart.kind_name) || "图表工作台");

    if (data.empty) {
      st.version = data.version;
      st.chart = null;
      el.datasetName.textContent = "还没有载入数据";
      el.datasetMeta.textContent = "";
      el.chartEmpty.style.display = "grid";
      el.chartEmpty.innerHTML = "正在等待数据……<br />在智能体里发文件路径，或点右上角「选择文件」、把文件拖进这个窗口。";
      el.kindSelect.innerHTML = "";
      el.kindSelect.disabled = true;
      el.reason.textContent = "还没有分析结果。";
      el.metaType.textContent = el.metaRows.textContent = el.metaFiles.textContent = el.metaMode.textContent = "—";
      el.tierBlock.style.display = "none";
      el.recordBlock.style.display = "none";
      el.files.innerHTML = '<span class="empty-tip">处理完成后，这里会列出生成的文件。</span>';
      el.history.innerHTML = renderHistory(data.history);
      if (st.ec) st.ec.clear();
      if (st.plotlyDrawn && window.Plotly) window.Plotly.purge(el.plotly);
      st.plotlyDrawn = false;
      st.drill = null;
      renderDrillBar();
      return;
    }

    renderDataset(data);
    fillKindOptions(data);

    const changed = force || data.version !== st.version;
    if (changed) {
      st.version = data.version;
      st.chart = data.chart;
      st.chartKind = data.chart ? data.chart.kind : "";
      if (st.chart && !st.chart.plotly && st.engine === "plotly") st.engine = "echarts";
      renderChart();
    }
    renderInfo(data);
    renderTiers(data);
    renderFiles(data);
    renderDrillBar();
    el.history.innerHTML = renderHistory(data.history);
  }

  function renderDataset(data) {
    const ds = data.dataset || {};
    el.datasetName.textContent = ds.name || "未命名数据";
    const bits = [];
    if (ds.rows) bits.push(ds.rows.toLocaleString() + " 行");
    if (ds.columns) bits.push(ds.columns + " 列");
    if (ds.text_col) bits.push("文本列：" + ds.text_col);
    el.datasetMeta.textContent = bits.length ? "· " + bits.join(" · ") : "";
  }

  function fillKindOptions(data) {
    if (el.kindSelect.dataset.ready === "1") {
      Array.from(el.kindSelect.options).forEach((opt) => {
        opt.disabled = data.allowed.indexOf(opt.value) === -1;
      });
    } else {
      const groups = data.options || [];
      const allowed = data.allowed || [];
      const frag = document.createDocumentFragment();
      groups.forEach((group) => {
        const og = document.createElement("optgroup");
        og.label = group.group;
        group.kinds.forEach((item) => {
          const opt = document.createElement("option");
          opt.value = item.kind;
          opt.textContent = item.name;
          opt.disabled = allowed.indexOf(item.kind) === -1;
          og.appendChild(opt);
        });
        frag.appendChild(og);
      });
      el.kindSelect.appendChild(frag);
      el.kindSelect.dataset.ready = "1";
    }
    el.kindSelect.disabled = !data.chart;
    if (data.chart && data.chart.kind) el.kindSelect.value = data.chart.kind;

    const plotly = !!(data.chart && data.chart.plotly);
    const btn = el.engineBox.querySelector('[data-engine="plotly"]');
    btn.disabled = !plotly;
    btn.title = plotly ? "散点 / 相关 / 平行坐标 / 雷达的 Plotly 分析视图" : "当前图表没有 Plotly 分析视图";
    el.engineBox.querySelectorAll("button").forEach((b) => {
      b.classList.toggle("active", b.dataset.engine === st.engine);
    });
  }

  function renderInfo(data) {
    const info = data.info || {};
    el.reason.textContent = info.reason || "—";
    const ds = data.dataset || {};
    el.metaType.textContent = info.data_type || "—";
    el.metaRows.textContent = ds.rows ? ds.rows.toLocaleString() : "—";
    el.metaFiles.textContent = (data.files || []).length + " 个";
    el.metaMode.textContent = (data.params && data.params.fast) ? "快速模式" : "完整模式";
    el.hintKind.textContent = data.chart ? data.chart.kind_name : "图表";
    el.hintEngine.textContent = st.engine === "plotly" && data.chart && data.chart.plotly
      ? "Plotly 分析视图" : "ECharts 交互图";
    const note = data.chart && data.chart.note;
    el.noteLine.style.display = note ? "block" : "none";
    el.noteLine.textContent = note || "";
  }

  /* ------------------------------------------------------------ 画图 */
  function renderChart() {
    const spec = st.chart;
    if (!spec) return;
    el.chartEmpty.style.display = "none";
    if (st.engine === "plotly" && spec.plotly) {
      renderPlotly(spec.plotly);
    } else {
      renderEcharts(spec);
    }
    el.hintKind.textContent = spec.kind_name;
    el.hintEngine.textContent = st.engine === "plotly" && spec.plotly
      ? "Plotly 分析视图" : "ECharts 交互图";
    el.noteLine.style.display = spec.note ? "block" : "none";
    el.noteLine.textContent = spec.note || "";
  }

  function renderEcharts(spec) {
    if (!window.echarts) {
      el.chartEmpty.style.display = "grid";
      el.chartEmpty.textContent = "ECharts 资源没有加载成功，请检查 web/assets/echarts.min.js";
      return;
    }
    el.plotly.style.display = "none";
    el.chart.style.display = "block";
    if (window.Plotly && st.plotlyDrawn) {
      window.Plotly.purge(el.plotly);
      st.plotlyDrawn = false;
    }
    if (!st.ec) {
      st.ec = window.echarts.init(el.chart, null, { renderer: "canvas" });
      st.ec.on("click", (params) => {
        if (!params || !st.chart) return;
        if (st.chart.kind === "tier" && params.componentType === "series" && params.name) {
          selectTier(params.name);
          return;
        }
        if (st.chart.kind === "regionmap" && st.mode === "pro" &&
            params.componentType === "series" && params.name) {
          if (st.drillable[params.name]) drillTo(params.name);
          else toast("「" + params.name + "」没有可下钻的城市数据");
        }
      });
    }
    const option = JSON.parse(JSON.stringify(spec.echarts || {}));
    ["_tiers", "_note", "_xlabel", "_ylabel", "_drill", "_drillable"].forEach((key) => delete option[key]);
    const series = option.series || [];
    const draw = () => {
      if (!st.ec) return;
      st.lastOption = option;
      st.ec.setOption(option, true);
      st.ec.resize();
    };
    const mapSeries = series.find((item) => item && item.type === "map");
    if (mapSeries) {
      const mapName = mapSeries.map || "china";
      if (mapName === "china") {
        if (st.geoReady) {
          draw();
          return;
        }
        jget("/text/api/geo")
          .then((geo) => {
            window.echarts.registerMap("china", geo);
            st.geoReady = true;
            draw();
          })
          .catch(() => {
            el.chartEmpty.style.display = "grid";
            el.chartEmpty.textContent = "地图数据加载失败，请检查 text_tool/data/china_provinces.json";
          });
        return;
      }
      if (st.cityMaps[mapName]) {
        draw();
        return;
      }
      const province = (st.drill && st.drill.province) || "";
      jget("/text/api/geo?level=city&province=" + encodeURIComponent(province))
        .then((geo) => {
          window.echarts.registerMap(mapName, geo);
          st.cityMaps[mapName] = true;
          draw();
        })
        .catch(() => toast("城市边界加载失败，已保留上一次的地图"));
      return;
    }
    draw();
  }

  function renderPlotly(spec) {
    if (!window.Plotly) {
      toast("Plotly 资源没有加载成功");
      return;
    }
    el.chart.style.display = "none";
    el.plotly.style.display = "block";
    if (st.ec) st.ec.clear();
    const layout = Object.assign({
      autosize: true,
      margin: { l: 60, r: 24, t: 62, b: 56 },
      paper_bgcolor: "rgba(0,0,0,0)",
      plot_bgcolor: "rgba(0,0,0,0)",
      font: { family: "Microsoft YaHei UI, Segoe UI, sans-serif", size: 12, color: "#1f2430" },
      hoverlabel: { bgcolor: "#1f2430", font: { color: "#ffffff" } },
    }, spec.layout || {});
    window.Plotly.react(el.plotly, spec.data || [], layout, {
      responsive: true,
      displaylogo: false,
      modeBarButtonsToRemove: ["lasso2d", "select2d"],
    });
    st.plotlyDrawn = true;
  }

  /* ------------------------------------------------------------ 右侧信息 */
  function renderTiers(data) {
    const tiers = data.tiers || [];
    const active = data.highlight || "";
    if (!tiers.length) {
      el.tierBlock.style.display = "none";
      el.recordBlock.style.display = "none";
      return;
    }
    el.tierBlock.style.display = "block";
    el.tierColumn.textContent = data.info && data.info.score_column ? "（" + data.info.score_column + "）" : "";
    el.tiers.innerHTML = tiers.map((row) => (
      '<button type="button" class="tier-btn' + (row.label === active ? " active" : "") +
      '" data-tier="' + esc(row.label) + '"><b>' + esc(row.label) + "</b><span>" +
      Number(row.count).toLocaleString() + " 条 · " + row.share + "%</span></button>"
    )).join("");
    const detail = data.detail || {};
    const hasText = !!(detail.text || "").trim();
    el.tierDetail.style.display = hasText ? "block" : "none";
    el.tierDetail.textContent = hasText ? detail.text : "";
    const records = detail.records || [];
    el.recordBlock.style.display = records.length ? "block" : "none";
    el.records.innerHTML = records.map((row) => (
      '<div class="record"><b>' + esc(row.title) + "</b>" +
      (row.lines || []).map((line) => "<span>" + esc(line) + "</span>").join("") + "</div>"
    )).join("");
  }

  function renderFiles(data) {
    const files = data.files || [];
    if (!files.length) {
      el.files.innerHTML = '<span class="empty-tip">处理完成后，这里会列出生成的文件。</span>';
      return;
    }
    el.files.innerHTML = files.map((file) => (
      '<div class="file-row"><span title="' + esc(file.path) + '">' + esc(file.name) +
      '</span><button type="button" class="btn ghost" data-open-file="' + esc(file.path) +
      '">打开</button></div>'
    )).join("");
  }

  function renderHistory(history) {
    if (!history || !history.length) return '<span class="empty-tip">还没有任务记录。</span>';
    return history.slice(0, 8).map((item) => (
      '<div class="file-row"><span>' + esc(item.title || item.name || "任务") +
      '</span><span class="muted">' + esc(item.time || "") + "</span></div>"
    )).join("");
  }

  /* ------------------------------------------------------------ 动作 */
  async function postAction(payload, quiet) {
    try {
      const data = await jpost("/text/api/action", payload);
      if (data && data.ok !== false && data.version !== undefined) applyState(data, true);
      return data;
    } catch (err) {
      if (!quiet) toast(err.message || "操作失败");
      return null;
    }
  }

  function selectTier(label) {
    if (!label || st.busy) return;
    postAction({ action: "tier", label: label });
  }

  function drillTo(province) {
    if (!province || st.busy) return;
    postAction({ action: "drill", province: province });
  }

  function drillBack() {
    postAction({ action: "drill_back" });
  }

  /* ------------------------------------------------------------ 导出 */
  function downloadBlob(blob, name) {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = name;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
      URL.revokeObjectURL(a.href);
      a.remove();
    }, 4000);
  }

  function exportName(ext) {
    const ds = (st.data && st.data.dataset) || {};
    const base = (ds.name || "chart").replace(/\.[^.]+$/, "");
    const kind = (st.chart && st.chart.kind) || "chart";
    return base + "_" + kind + "." + ext;
  }

  async function dataUrlToBlob(url) {
    const res = await fetch(url);
    return res.blob();
  }

  async function exportPng() {
    if (!st.chart) return toast("还没有图可以导出");
    try {
      if (st.engine === "plotly" && st.chart.plotly && window.Plotly) {
        const url = await window.Plotly.toImage(el.plotly,
          { format: "png", width: 1600, height: 900 });
        downloadBlob(await dataUrlToBlob(url), exportName("png"));
        toast("已导出 PNG");
        return;
      }
      if (!st.ec || !st.lastOption) return toast("图表还没画好，稍等一下");
      const url = st.ec.getDataURL({
        type: "png", pixelRatio: 2, backgroundColor: "#ffffff",
      });
      downloadBlob(await dataUrlToBlob(url), exportName("png"));
      toast("已导出 PNG");
    } catch (err) {
      toast("导出 PNG 失败：" + (err.message || err));
    }
  }

  async function exportSvg() {
    if (!st.chart) return toast("还没有图可以导出");
    const series = (st.chart.echarts && st.chart.echarts.series) || [];
    if (series.some((item) => item && item.type === "wordCloud")) {
      toast("词云暂不支持 SVG，请导出 PNG");
      return;
    }
    if (!st.lastOption) return toast("图表还没画好，稍等一下");
    const box = document.createElement("div");
    box.style.cssText = "position:fixed;left:-100000px;top:0;width:1600px;height:900px";
    document.body.appendChild(box);
    let tmp = null;
    try {
      tmp = window.echarts.init(box, null, { renderer: "svg", width: 1600, height: 900 });
      const option = JSON.parse(JSON.stringify(st.lastOption));
      option.animation = false;  // 导出时不要动画，否则可能截到半成品
      tmp.setOption(option, true);
      // SVG 渲染器在下一帧才把 <svg> 挂进来，等一拍再取
      await new Promise((resolve) => setTimeout(resolve, 80));
      const svgEl = box.querySelector("svg");
      if (!svgEl) throw new Error("SVG 还没渲染完成，请再点一次");
      if (!svgEl.getAttribute("xmlns")) {
        svgEl.setAttribute("xmlns", "http://www.w3.org/2000/svg");
      }
      const xml = new XMLSerializer().serializeToString(svgEl);
      downloadBlob(new Blob([xml], { type: "image/svg+xml;charset=utf-8" }),
        exportName("svg"));
      toast("已导出 SVG");
    } catch (err) {
      toast("导出 SVG 失败：" + (err.message || err));
    } finally {
      if (tmp) tmp.dispose();
      box.remove();
    }
  }

  async function switchKind(kind) {
    if (!kind) return;
    await postAction({ action: "kind", kind: kind });
  }

  async function uploadFile(file) {
    if (!file) return;
    if (!/\.(csv|tsv|txt|md|json|jsonl|xlsx|xls|xlsm)$/i.test(file.name)) {
      toast("只支持表格 / 文本文件");
      return;
    }
    setBusy(true);
    toast("正在上传 " + file.name + " …", 8000);
    try {
      const res = await fetch("/text/api/upload", {
        method: "POST",
        headers: { "X-Filename": encodeURIComponent(file.name) },
        body: file,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.ok === false) throw new Error(data.message || "上传失败");
      toast("已交给智能体处理：" + file.name);
      await refresh(true);
    } catch (err) {
      toast(err.message || "上传失败");
    } finally {
      setBusy(false);
      el.fileInput.value = "";
    }
  }

  function commandText() {
    const text = el.cmd.value.trim();
    if (!text) return;
    el.cmd.value = "";
    if (/\n/.test(text) && (/\t/.test(text) || /[,;]/.test(text))) {
      jpost("/text/api/paste", { text: text })
        .then((data) => {
          toast("已把粘贴内容转成数据表");
          if (data && data.version !== undefined) applyState(data, true);
          else refresh(true);
        })
        .catch((err) => toast(err.message || "粘贴失败"));
      return;
    }
    postAction({ action: "command", text: text });
  }

  /* ------------------------------------------------------------ 抽屉 */
  function openDrawer(title) {
    el.overlay.classList.add("show");
    el.drawer.classList.add("show");
    el.drawerTitle.textContent = title;
  }

  function closeDrawer() {
    el.overlay.classList.remove("show");
    el.drawer.classList.remove("show");
  }

  function openTable() {
    const ds = (st.data && st.data.dataset) || {};
    const preview = ds.preview || { columns: [], rows: [] };
    if (!preview.columns.length) {
      toast("还没有可以编辑的数据");
      return;
    }
    if (!ds.editable) {
      toast("数据超过 80 行，表格编辑只适合小数据；请用「粘贴数据」或直接改源文件");
      return;
    }
    openDrawer("表格编辑（改完点「按这张表重画」）");
    const head = "<tr>" + preview.columns.map((c) => "<th>" + esc(c) + "</th>").join("") + "</tr>";
    const body = preview.rows.map((row) => (
      "<tr>" + row.map((cell) => (
        '<td contenteditable="true" data-value="' + esc(cell) + '">' + esc(cell) + "</td>"
      )).join("") + "</tr>"
    )).join("");
    el.drawerBody.innerHTML = '<div class="table-wrap"><table class="preview"><thead>' +
      head + "</thead><tbody>" + body + "</tbody></table></div>";
    el.drawerFoot.innerHTML = '<button type="button" class="btn ghost" id="drawerCancel">取消</button>' +
      '<button type="button" class="btn primary" id="tableApply">按这张表重画</button>';
    $("drawerCancel").onclick = closeDrawer;
    $("tableApply").onclick = applyTable;
  }

  async function applyTable() {
    const table = el.drawerBody.querySelector("table.preview");
    if (!table) return;
    const headers = Array.from(table.querySelectorAll("thead th")).map((th) => th.textContent);
    const rows = Array.from(table.querySelectorAll("tbody tr")).map((tr) => (
      Array.from(tr.querySelectorAll("td")).map((td) => td.textContent)
    ));
    try {
      toast("正在按新表格重画…", 6000);
      const data = await jpost("/text/api/table", { columns: headers, rows: rows });
      closeDrawer();
      if (data && data.version !== undefined) applyState(data, true);
      await refresh(true);
    } catch (err) {
      toast(err.message || "表格数据没有通过校验");
    }
  }

  function openPaste() {
    openDrawer("粘贴表格（第一行是表头，逗号 / Tab 分隔都行）");
    el.drawerBody.innerHTML = '<textarea class="paste-area" id="pasteArea" placeholder="标题,评分\n肖申克的救赎,9.7\n千与千寻,9.4"></textarea>';
    el.drawerFoot.innerHTML = '<button type="button" class="btn ghost" id="drawerCancel">取消</button>' +
      '<button type="button" class="btn primary" id="pasteApply">导入并重画</button>';
    $("drawerCancel").onclick = closeDrawer;
    $("pasteApply").onclick = async () => {
      const text = $("pasteArea").value;
      if (!text.trim()) return toast("先粘贴一点数据");
      try {
        const data = await jpost("/text/api/paste", { text: text });
        closeDrawer();
        if (data && data.version !== undefined) applyState(data, true);
        await refresh(true);
      } catch (err) {
        toast(err.message || "粘贴数据没有通过校验");
      }
    };
  }

  function openPreview() {
    const preview = (st.data && st.data.dataset && st.data.dataset.preview) || { columns: [], rows: [] };
    openDrawer("数据预览（前 12 列 / 80 行）");
    if (!preview.columns.length) {
      el.drawerBody.innerHTML = '<span class="empty-tip">还没有可预览的数据。</span>';
      el.drawerFoot.innerHTML = "";
      return;
    }
    const head = "<tr>" + preview.columns.map((c) => "<th>" + esc(c) + "</th>").join("") + "</tr>";
    const body = preview.rows.map((row) => (
      "<tr>" + row.map((cell) => "<td>" + esc(cell) + "</td>").join("") + "</tr>"
    )).join("");
    el.drawerBody.innerHTML = '<div class="table-wrap"><table class="preview"><thead>' +
      head + "</thead><tbody>" + body + "</tbody></table></div>";
    el.drawerFoot.innerHTML = '<button type="button" class="btn ghost" id="drawerCancel">关闭</button>';
    $("drawerCancel").onclick = closeDrawer;
  }

  /* ------------------------------------------------------------ 事件绑定 */
  function bind() {
    el.kindSelect.addEventListener("change", () => switchKind(el.kindSelect.value));

    el.engineBox.addEventListener("click", (event) => {
      const btn = event.target.closest("button[data-engine]");
      if (!btn || btn.disabled) return;
      st.engine = btn.dataset.engine;
      el.engineBox.querySelectorAll("button").forEach((b) => {
        b.classList.toggle("active", b.dataset.engine === st.engine);
      });
      renderChart();
      renderInfo(st.data || {});
    });

    el.btnRefresh.addEventListener("click", () => postAction({ action: "refresh" }));
    if (el.btnPickChart) {
      el.btnPickChart.addEventListener("click", () => postAction({ action: "open_picker" }));
    }
    if (el.pickerGrid) {
      el.pickerGrid.addEventListener("click", (event) => {
        const card = event.target.closest("[data-pick-kind]");
        if (!card || card.disabled) return;
        switchKind(card.dataset.pickKind);
      });
    }
    if (el.pickerClose) {
      el.pickerClose.addEventListener("click", () => postAction({ action: "dismiss_picker" }));
    }
    el.btnExportPng.addEventListener("click", exportPng);
    el.btnExportSvg.addEventListener("click", exportSvg);
    el.btnDrillBack.addEventListener("click", drillBack);
    if (el.modeBox) {
      el.modeBox.addEventListener("click", (event) => {
        const btn = event.target.closest("button[data-mode]");
        if (!btn || btn.classList.contains("active")) return;
        postAction({ action: "mode", mode: btn.dataset.mode });
        if (btn.dataset.mode === "pro") toast("专业模式：可点省份下钻、可导出 PNG / SVG");
      });
    }
    el.btnPick.addEventListener("click", () => el.fileInput.click());
    el.btnFolder.addEventListener("click", () => postAction({ action: "open_output" }));
    el.fileInput.addEventListener("change", () => uploadFile(el.fileInput.files[0]));

    el.btnSideToggle.addEventListener("click", () => {
      const collapsed = el.side.classList.toggle("collapsed");
      el.btnSideToggle.textContent = collapsed ? "⟨" : "⟩";
      if (st.ec) setTimeout(() => st.ec.resize(), 180);
    });

    if (el.btnAgentToggle) {
      el.btnAgentToggle.addEventListener("click", () => {
        const collapsed = el.agent.classList.toggle("collapsed");
        el.btnAgentToggle.textContent = collapsed ? "⟩" : "⟨";
        if (st.ec) setTimeout(() => st.ec.resize(), 180);
        if (st.plotlyDrawn && window.Plotly) setTimeout(() => window.Plotly.Plots.resize(el.plotly), 180);
      });
    }

    el.tiers.addEventListener("click", (event) => {
      const btn = event.target.closest("[data-tier]");
      if (btn) selectTier(btn.dataset.tier);
    });

    el.files.addEventListener("click", (event) => {
      const btn = event.target.closest("[data-open-file]");
      if (btn) postAction({ action: "open_file", path: btn.dataset.openFile });
    });

    el.btnSend.addEventListener("click", commandText);
    el.cmd.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        commandText();
      }
    });

    el.chipWatch.addEventListener("click", async () => {
      st.watch = !st.watch;
      el.chipWatch.classList.toggle("on", st.watch);
      el.chipWatch.textContent = st.watch ? "📡 正在监听源文件" : "📡 监听源文件";
      const data = await postAction({ action: "watch", on: st.watch });
      if (!data && st.watch) {
        st.watch = false;
        el.chipWatch.classList.remove("on");
        el.chipWatch.textContent = "📡 监听源文件";
      } else if (st.watch) {
        toast("源文件的修改时间一变，图表会自动重画");
      }
    });

    document.querySelectorAll("[data-open]").forEach((chip) => {
      chip.addEventListener("click", () => {
        const kind = chip.dataset.open;
        if (kind === "table") openTable();
        else if (kind === "paste") openPaste();
        else if (kind === "preview") openPreview();
      });
    });

    el.drawerClose.addEventListener("click", closeDrawer);
    el.overlay.addEventListener("click", closeDrawer);

    el.chartCard.addEventListener("dblclick", (event) => {
      if (event.target.closest(".drawer")) return;
      const zoomed = el.chartCard.classList.toggle("zoomed");
      setTimeout(() => {
        if (st.ec) st.ec.resize();
        if (st.plotlyDrawn && window.Plotly) window.Plotly.Plots.resize(el.plotly);
      }, 220);
      el.hintEngine.textContent = zoomed ? "双击还原" : (st.engine === "plotly" ? "Plotly 分析视图" : "ECharts 交互图");
    });

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        closeDrawer();
        if (el.chartCard.classList.contains("zoomed")) {
          el.chartCard.classList.remove("zoomed");
          setTimeout(() => st.ec && st.ec.resize(), 180);
        }
      }
    });

    window.addEventListener("resize", () => {
      if (st.ec) st.ec.resize();
      if (st.plotlyDrawn && window.Plotly) window.Plotly.Plots.resize(el.plotly);
    });

    /* 拖拽上传：页面任意位置都能接住文件 */
    let dragDepth = 0;
    window.addEventListener("dragenter", (event) => {
      event.preventDefault();
      dragDepth += 1;
      el.dropzone.classList.add("show");
    });
    window.addEventListener("dragover", (event) => event.preventDefault());
    window.addEventListener("dragleave", (event) => {
      event.preventDefault();
      dragDepth = Math.max(0, dragDepth - 1);
      if (!dragDepth) el.dropzone.classList.remove("show");
    });
    window.addEventListener("drop", (event) => {
      event.preventDefault();
      dragDepth = 0;
      el.dropzone.classList.remove("show");
      const file = event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0];
      if (file) uploadFile(file);
    });

    /* manifest 里的三个前端资源都来自本地，页面不发起任何外网请求 */
    if (!window.ResizeObserver) return;
    const ro = new ResizeObserver(() => {
      if (st.ec) st.ec.resize();
    });
    ro.observe(el.chartCard);
  }

  /* ------------------------------------------------------------ 启动 */
  function connectEvents() {
    if (!window.EventSource) return false;
    try {
      st.eventSource = new EventSource("/text/api/events");
    } catch (err) {
      st.eventSource = null;
      return false;
    }
    st.eventSource.onopen = () => {
      el.statusDot.classList.remove("busy");
      el.statusDot.title = "已连接本地服务（SSE 实时推送）";
    };
    st.eventSource.onmessage = (event) => {
      try {
        applyState(JSON.parse(event.data), false);
      } catch (err) {
        /* 一帧坏数据忽略即可 */
      }
    };
    st.eventSource.onerror = () => {
      if (st.eventSource && st.eventSource.readyState === EventSource.CLOSED) {
        st.eventSource = null;
        el.statusDot.classList.add("busy");
        el.statusDot.title = "实时连接断开，已退回轮询";
      }
    };
    return true;
  }

  function start() {
    bind();
    applyMode(st.mode);
    refresh(true);
    if (!connectEvents()) st.pollTimer = setInterval(() => refresh(false), 1500);
    else {
      /* SSE 断开时的兜底：每 3 秒检查一次，不重复拉状态 */
      setInterval(() => {
        if (!st.eventSource) refresh(false);
      }, 3000);
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    start();
  }
})();
