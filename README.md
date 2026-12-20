# 本地工作台（课程设计2 × 实验3 整合版）

把「爬虫工作台」（实验3）和「数据处理智能体」（课程设计2-智能体版）整合到一个本地网页应用里：

- **只有一个 HTML 窗口负责 UI**：`web_app.py` 启动后浏览器打开的是实验3风格的爬虫工作台页面，顶栏多了「🕷 爬虫工作台 / 📝 数据处理」两个标签。
- **砍掉了课程设计2的 Tkinter 后端窗口**（`ui_main.py` 不再使用，本目录也没有复制它）；原来的图表工作台、智能体指令、参数调整、文件上传/粘贴/表格编辑全部搬到网页里。
- 数据处理页位于 `/text/`，以同源 iframe 嵌在外壳页面中：左侧「🤖 数据处理」对话栏 + 处理日志，中间图表工作台，右侧输出信息，底部输入框/快捷操作。
- 两个工具共用同一个 HTTP 服务（标准库 `ThreadingHTTPServer`）、同一个端口、同一套上传/输出机制。

## Streamlit 版（作业提交 / Streamlit Community Cloud）

本项目同时提供 **Streamlit 原生版本**，入口为 `streamlit_app.py`，用于满足「使用 Streamlit 构建 Web 应用并部署到 Streamlit Community Cloud」的作业要求。

- 运行入口：`streamlit_app.py`（主文件）；辅助模块：`crawler_streamlit.py`（轻量爬虫页）。
- 复用同一套 `text_tool` 数据处理内核：上传 / 粘贴数据 → 处理 → 右侧按匹配度选择图表 → 中间用 ECharts 原地绘图（不会弹出新窗口）。
- 页面分「📊 数据处理」和「🕷 爬虫工作台」两个模式；Streamlit 云端版爬虫使用 `requests + BeautifulSoup` 轻量静态抓取，不依赖 Crawl4AI/Playwright 浏览器。
- 依赖文件：`requirements.txt` 是 Streamlit Cloud 用的轻量版本；本地完整版（含完整爬虫依赖）见 `requirements-full.txt`。
- 静态资源：`static/echarts.min.js` 由 Streamlit 静态文件服务提供（`.streamlit/config.toml` 中已开启 `enableStaticServing = true`）。
- 本地运行：

```bat
start_streamlit.bat
```

或：

```bat
venv\Scripts\python.exe -m streamlit run streamlit_app.py --server.port 8501
```

本地地址为 `http://localhost:8501`。

### 部署到 Streamlit Community Cloud

1. 把本目录可上传的文件提交到 GitHub 仓库（不要提交 `venv/`、`output/`、`test_output/` 等，`.gitignore` 已排除）。
2. 打开 <https://share.streamlit.io/>，用 GitHub 登录并点击 **Create app**。
3. Repository 选择你的仓库，Branch 选 `main`，**Main file path** 填 `streamlit_app.py`。
4. 点击 **Advanced settings**，确认 **Python version** 为 `3.12`（Streamlit Cloud 默认就是 3.12；`runtime.txt` 不会被 Cloud 读取，不要靠它指定版本）。
5. 点击 **Deploy**，等待依赖安装完成（首次安装 spaCy 中文模型需要几分钟）。
5. 部署成功后得到形如 `https://<你的应用名>.streamlit.app` 的域名，把它作为作业最终域名提交。

> 说明：Streamlit Cloud 只能暴露 8501 一个端口，不能运行本地 `web_app.py` 的 8000 端口完整界面；因此云端版用 Streamlit 原生控件重建页面。完整版（含桌宠、同源 iframe 数据处理工作台、Crawl4AI 爬虫）仍可在本地通过 `start_web.bat` 运行。

## 本地完整版启动

```bat
start_web.bat
```

或：

```bat
venv\Scripts\python.exe web_app.py --port 8000
```

常用参数：

| 参数 | 说明 |
| --- | --- |
| `--port N` | 监听端口，默认 8000；被占用会自动换下一个空闲端口 |
| `--no-browser` | 启动后不自动打开浏览器 |

启动后终端会打印地址，例如 `http://127.0.0.1:8000`，默认进入爬虫工作台；访问 `http://127.0.0.1:8000/#text` 直接打开数据处理页，或在顶栏点「📝 数据处理」。

## 页面功能

### 爬虫工作台（`/`）

保留实验3的全部功能：目标链接/URL 文件导入、中文需求、抓取设置、任务进度、结果/日志/任务JSON、导出等。接口在 `/api/*`。

桌面宠物「迷迭香」是独立覆盖层：在爬虫工作台和数据处理页都会显示，可拖到整个窗口的任意位置；在各卡片的「🌿 迷迭香停靠点」处松手即可停靠；切换「爬虫工作台 / 数据处理」标签时会自动重新落到最近的停靠点，不会消失或报错。

### 数据处理（`/text/`）

- 上传/拖入文件（CSV、TSV、TXT、MD、JSON、JSONL、XLSX、XLS、XLSM），或直接粘贴 CSV/TSV 文本，或打开「表格编辑」「数据预览」。
- 在左侧智能体输入框里用自然语言/指令操作（部分常用指令）：
  - `分析 <文件路径>`：选择要处理的文件
  - `开始` / `处理` / `运行`：开始分析
  - 自然语言需求：如「我想看各类别的占比」「用词云展示」「看看不同类别的数量对比」，会结合当前数据匹配度选择图表
  - `快速模式` / `完整模式`
  - `跳过相似度` / `恢复相似度`
  - `TopK 30`、`用 cosine 算法`
  - `启用本地模型` / `关闭模型`
  - `换成饼图`、`换成柱状图`、`换一种图` 等
  - `测试连接`、`帮助`、`清空对话`
  - `打开输出文件夹`
- 数据处理完成后默认在中间区域按**数据匹配度**列出可用图表（推荐项已标出），点选一种即在中间原地绘图，不会弹出新 HTML 窗口；也可随时点顶部「🎯 选图」重新打开选择面板。
- 图表类型、普通/专业模式、下钻、下载 PNG/SVG、监听源文件等用顶部/底部按钮操作。
- 数据处理输出保存在 `output/`；网页上传/粘贴/编辑的表格保存在 `test_output/web_uploads/`。

## 与原项目的差异

| 课程设计2 原功能 | 整合后位置 |
| --- | --- |
| `ui_main.py`（customtkinter 桌面窗口） | 删除/不再使用的 Tk 窗口；由网页 `/text/` 取代 |
| `web/chart_web.py`（Tk 内嵌 HTTP 图表服务） | `text_tool/chart_web.py` 保留为会话/图表状态核心，路由改由 `web_app.py` 提供 |
| 智能体对话/指令/流水线 | `text_service.py` 的 `TextService`（原 `ui_main.py` 逻辑的无 Tk 移植） |
| 实验3 的 `web_app.py` | 扩展为统一入口：爬虫 `/api/*` + 数据处理 `/text/api/*` |

## 依赖与环境说明

- 运行环境：Python 3.12（`venv/` 已装好依赖）。
- 第三方依赖见 `requirements.txt`。
- 中文分词模型 `zh_core_web_sm` 3.8.0 已复制到 `venv/Lib/site-packages/`；若在新环境安装，可执行：

```bat
pip install -r requirements.txt
python -m spacy download zh_core_web_sm
```

  （需要能访问 GitHub release；离线环境可从已有环境复制 `zh_core_web_sm` 与 `zh_core_web_sm-3.8.0.dist-info` 到新 venv 的 `site-packages`。）
- 若用 PyPI 安装 `spacy-pkuseg`，请安装 1.x 版本（如 `spacy-pkuseg==1.0.2`），0.0.x 与 numpy 2.x 二进制不兼容。
- 浏览器自动化（爬虫的 Crawl4AI 与 UI 自检）使用 Playwright Chromium；若本机缺少浏览器，在项目 venv 中执行 `python -m playwright install chromium`。
- 大模型（可选的本地 Ollama `qwen2.5-coder:7b`）默认地址 `http://localhost:11434`，可用环境变量 `OLLAMA_MODEL`、`OLLAMA_BASE_URL` 调整；没开 Ollama 时可用「关闭模型」或离线回退。

## 快速自检

```bat
venv\Scripts\python.exe web_app.py --port 8765 --no-browser
```

然后访问 `http://127.0.0.1:8765/` 与 `http://127.0.0.1:8765/#text`：
- 爬虫页正常显示、`/api/health` 返回 `ok: true`；
- 数据处理页左侧有「🤖 数据处理」对话栏，上传 `sample_texts.csv` 后输入「开始」，中间会按匹配度列出图表，点选后出图，右侧有输出信息。
