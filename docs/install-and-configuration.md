# PapersStudio 安装与配置手册

本手册从源码安装开始，适用于桌面 App 和本机 API。首次使用只需要安装 Python、选一个语言模型，再配置论文库。视觉模型和联网检索可以随后启用。

- [安装与启动](#安装与启动)
- [配置语言和视觉模型](#配置语言和视觉模型)
- [设置论文库和长期记忆](#设置论文库和长期记忆)
- [配置联网搜索、PDF 解析和定时推送](#配置联网搜索pdf-解析和定时推送)
- [手动配置与数据位置](#手动配置与数据位置)
- [验证与故障排查](#验证与故障排查)
- [更新与备份](#更新与备份)

## 安装与启动

### 准备环境

- 安装 Git 和 Python **3.12 或更高版本**。首次安装优先选 Python 3.12，便于选择 PaddlePaddle 和桌面 WebView 依赖的对应版本。
- 配置一个支持工具调用的语言模型。可以使用远程 API，也可以在本机运行 Ollama。
- PDF 图表分析需要支持图片输入的视觉模型。打开论文库里的 PDF 预览、编辑 Markdown、提取 PDF 原生文字或表格只需要本机解析能力。
- 桌面窗口依赖系统的 pywebview 后端。以下 Shell 命令以 macOS 为主。Windows 可使用 PowerShell 并通过 `.venv\Scripts\Activate.ps1` 激活虚拟环境。其他平台请检查 pywebview 和 PaddlePaddle 是否提供适合系统及架构的依赖。[pywebview 安装说明](https://pywebview.flowrl.com/guide/installation.html) · [PaddlePaddle 安装说明](https://www.paddlepaddle.org.cn/install/quick)

### 从源码安装

已有项目副本时，直接进入项目根目录，从创建虚拟环境开始。

```bash
git clone https://github.com/LB-Young/PapersStudio.git
cd PapersStudio

python3.12 --version
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e .
```

需要在论文讨论中使用「联网搜索」时，再安装 Playwright 的 Chromium。Linux 缺少 Chromium 系统依赖时，可以运行第二条命令安装浏览器和对应依赖。[Playwright 浏览器安装说明](https://playwright.dev/python/docs/browsers)

```bash
python -m playwright install chromium
# Linux 需要系统依赖时使用
python -m playwright install --with-deps chromium
```

### 启动方式

| 用途 | 命令 |
|---|---|
| 启动桌面 App | `papers-studio` 或 `papers-studio app` |
| 启动本机 API，在浏览器中使用 | `papers-studio serve`，访问 `http://127.0.0.1:8765/` |
| 指定 API 端口 | `papers-studio serve --host 127.0.0.1 --port 8766` |
| 手动生成当日摘要 | `papers-studio digest` |
| 指定摘要日期 | `papers-studio digest --date 2026-12-11` |

桌面模式已内置本机 API。需要对接 FutureWork 时，核对连接使用的端口。桌面模式遇到默认端口已被占用时，会选取其他可用端口。API 可以读取或修改本机论文库，建议绑定 `127.0.0.1`。[FutureWork 接入手册](futurework-integration.md)

## 配置语言和视觉模型

打开 **设置 → 模型分工**，分别选择模型，然后点击 **保存分工**。首次使用可先选语言模型，再启用读图。

| 角色 | 用途 | 模型要求 |
|---|---|---|
| 语言模型 | 论文讨论、Agent 工具调用和默认的每日摘要 | 支持工具调用 |
| 视觉理解模型 | 分析论文图片、曲线、子图和扫描表格 | 支持图片输入 |

### 本机 Ollama

安装并启动 Ollama。macOS 可以打开 Ollama App。若没有正在运行的服务，可在另一个终端运行 `ollama serve`。[Ollama 下载](https://ollama.com/download)

```bash
ollama pull qwen3:8b
ollama pull qwen3-vl:2b
ollama list
ollama show qwen3-vl:2b
```

在「模型分工」点击 **刷新 Ollama**。本机默认地址为 `http://127.0.0.1:11434`。语言模型可选 `qwen3:8b`，视觉理解模型可选 `qwen3-vl:2b`。已安装模型会自动出现在 Ollama 分组里。标注「仅文本」的候选不能选作视觉模型。仅做视觉分析时，可以省去下载本地语言模型，搭配远程语言模型使用。

### 远程 API

打开 **设置 → 模型连接**，填写以下五项并点击 **保存连接**，再回到「模型分工」为它分配用途。

| 字段 | 填法 |
|---|---|
| Base URL | OpenAI 兼容服务填写版本化地址，例如 `https://api.openai.com/v1`。也支持完整的 `/chat/completions` 地址。 |
| 平台模型 | 填该服务实际开放的模型 ID，例如 `deepseek-flash`。 |
| 平台 API Key | 填服务提供的密钥。编辑同一服务的连接时可留空沿用已保存的密钥。 |
| 上下文长度 | 以 tokens 为单位，填写该部署支持的上下文长度。 |
| 模型别名 | 自定义下拉框中的显示名称，例如「远程论文研读」。 |

Anthropic 官方地址可以填 `https://api.anthropic.com`。第三方 Anthropic 兼容网关填写完整的 Messages 地址，例如 `https://gateway.example/v1/messages`，App 通过该路径识别协议。OpenAI 兼容视觉接口需支持带图片数据的 `image_url`，Anthropic 兼容接口需支持 base64 图片块。使用远程角色时，相应的对话、工具证据或图像会发给所选服务商。

内置 DeepSeek 配置可读取 `DEEPSEEK_API_KEY`。如果用终端环境变量提供密钥，在同一个终端启动 App。也可以把变量写入 `~/.PapersStudio/.env`。

```dotenv
DEEPSEEK_API_KEY=替换为你的密钥
```

## 设置论文库和长期记忆

在 **设置 → 长期记忆** 填写关注领域、排除主题和其他阅读偏好，主题和偏好每行一项。指定**论文库根目录**并点击 **保存记忆**。目录可以是绝对路径或 `~/` 开头的路径，且当前用户需要有读写权限。

例如，根目录填写 `~/Documents/papers_2026`。下载单篇或多篇论文时，Agent 在 `remain_read` 中保存同名 PDF 和 Markdown 笔记。已有笔记会保留。只下载时不解析，也不创建论文专属的内部缓存目录。

开始讨论时，Agent 只解析本次选中的论文，复用已有 PDF。解析生成的 Markdown 与论文库里的个人笔记分开保存。启用「讨论时保存 PDF 和笔记」后，Agent 会追加讨论记录。结束讨论时，同时指定论文和目标分类，例如「把 HarnessTax 归档到 Agent-设计与评测」。分类文件夹位于论文库根目录下。已存在的分类可以复用，也可以单独让 Agent 创建分类。

- **左侧论文库**可展开目录，手动新建、移动文件或文件夹。删除前会确认，文件进入系统废纸篓。
- **右侧文件面板**在点击 PDF 或 Markdown 时打开。PDF 可连续滚动，也可输入页码跳转。Markdown 可编辑、切换排版预览并保存。关闭文件后，对话区自动扩展。左右分界线均可拖动。
- **长期记忆**会用于后续讨论和摘要筛选。可以直接说「记住，以后优先关注具身智能」。清空对话会保留已保存的长期记忆。

## 配置联网搜索、PDF 解析和定时推送

在 **设置 → 系统** 管理代理地址、PDF 解析引擎和每日推送，修改后点击 **保存系统设置**。

### 网络与代理

应用默认代理为 `http://127.0.0.1:7897`。能直连 Hugging Face、arXiv 和搜索引擎时可以清空代理地址。Hugging Face 和论文下载优先读取 `HF_PROXY`、`https_proxy`、`http_proxy`，之后才使用 App 配置。联网搜索在启用搜索代理时也会读取 `HF_PROXY` 和 `https_proxy`。使用远程模型时，还需确保其 API 地址从当前环境可达。

如果使用 Clash Verge 节点回退，按你的本机环境检查 `[network]` 的 `clash_socket`、`clash_group` 和 `fallback_nodes`。仓库里的默认节点和 socket 地址是预设示例。联网检索需要 Chromium，聊天输入框旁的「联网搜索」开关只控制本轮搜索。

### PDF 解析

| 引擎 | 适用情况 |
|---|---|
| PaddleOCR + PyMuPDF | 默认选项，使用 Paddle 识别版面及文字，OCR 不可用或单页识别失败时才使用原生文字。首次运行时可能下载 Paddle 模型。 |
| 仅 PyMuPDF | PDF 已有可选择的文本，或需要绕过 Paddle 加载问题。扫描件可用视觉模型查看页面。 |

可以在 `[parser]` 里指定 `layout_model_dir`、`ocr_det_model_dir` 和 `ocr_rec_model_dir`，使用本机已有模型。切换解析引擎或代理后，重启 App 或 API 以重建对应组件。

### 定时推送

默认时间为 **Asia/Shanghai 21:30**。桌面 App 或本机 API 服务运行时，内置调度器检查到点任务。关掉进程后定时任务停止。点击 **今日论文** 可以查看日期对应的运行状态、最近失败原因并发起补跑。若抓取已成功，补跑会复用当天已抓取的论文。命令行也可使用 `papers-studio digest`。定时任务可以用 `digest_model` 指定模型别名，留空时跟随语言模型。

## 手动配置与数据位置

首次启动会在配置目录生成 `config.toml`。通常通过设置页修改即可。手工编辑 TOML 时先关闭 App 或 API 进程，修改后重新启动。

| 路径或环境变量 | 内容 |
|---|---|
| `~/.PapersStudio/config.toml` | 角色、模型列表、代理、论文偏好和定时任务 |
| `~/.PapersStudio/.env` | GUI 保存的 API Key 或单独设置的环境变量 |
| `~/.PapersStudio/data/papers_studio.db` | 对话、论文索引、摘要及日报补跑记录 |
| `~/.PapersStudio/skills/<名称>/SKILL.md` | 可选的自定义 Skill。同名 Skill 会覆盖程序内置版本 |
| `~/.PapersStudio/data/papers/` | 研读时生成的解析结果及页面素材，旧版 PDF 缓存仍可复用 |
| `~/.PapersStudio/data/discussion_files/` | 论文归档位置的登记 |
| 论文库根目录 | 可在 App 中浏览和管理的 PDF、Markdown 及分类 |
| `PAPERS_STUDIO_HOME` | 自定义配置主目录，默认 `~/.PapersStudio` |
| `PAPERS_STUDIO_CONFIG` | 直接指定一个 TOML 文件，优先于默认配置路径 |

应用先使用进程已有的环境变量，再读取启动所在目录的 `.env`，最后读取配置主目录的 `.env`。同名变量保留先读取的值。手工修改的 `data_dir` 可以指向其他数据目录。

### 联网搜索

Agent 优先使用 DeepSeek 官方 Search API。可通过 `DEEPSEEK_API_KEY` 或官方 DeepSeek 模型连接中配置的密钥认证。该接口按成功且有结果的独立请求计费。无密钥、请求失败或无结果时，程序尝试用 Playwright 搜索。已安装实例中的旧搜索引擎设置会在读取时自动切换到 Bing。

在 `config.toml` 的 `[search]` 中可设置 `engine = "bing"` 或 `engine = "google"`，也可用 `use_deepseek = false` 只用 Playwright。网页正文抓取仍可用 Playwright。

### 已安装实例升级

更新程序后重新启动。首次打开原数据库时，程序会自动补建日报任务表，并把已核实标题的旧 PDF 缓存改用标题文件名。旧缓存按论文 ID 定位，论文库中的文件按路径生成解析缓存键，已有页面素材和论文库文件继续沿用。新回复会记录新版处理过程，旧回复继续显示当时保存的内容。既有 `config.toml`、`.env`、论文库及笔记可继续使用。

内置 Skill 随程序更新。自行添加过同名 Skill 时，请检查其流程是否还适用。全新安装需要在设置中选择论文库根目录；首次保存论文时，程序会按需建立根目录内的 `remain_read`。

### TOML 示例

把需要修改的键合并到现有文件。每个表头只出现一次。新增模型时，使用独立的配置 ID，`id` 与表名后缀保持一致。

```toml
active_model = "deepseek-flash"
vision_model = "vision-local"
digest_model = ""

[models.vision-local]
id = "vision-local"
label = "本机 Qwen3-VL"
provider = "ollama"
model = "qwen3-vl:2b"
base_url = "http://127.0.0.1:11434/v1"
context_window = 32768

[reader_preferences]
download_directory = "~/Documents/papers_2026"
discussion_files_enabled = true
focus_topics = ["Agent", "具身智能"]
excluded_topics = ["纯图像生成"]
reading_notes = ["讨论实验时先列对照组和关键数字"]

[network]
proxy_url = ""

[parser]
engine = "paddle"

[schedule]
enabled = true
timezone = "Asia/Shanghai"
daily_time = "21:30"

[server]
host = "127.0.0.1"
port = 8765
```

手动配置远程模型时，`provider` 可以填 `openai_compatible`、`anthropic_compatible` 或 `deepseek`，`api_key_env` 填环境变量名。自定义角色时，顶层 `active_model` 和 `vision_model` 填的是配置 ID。

## 验证与故障排查

### 安装后检查

1. 启动 App。在「模型分工」确认语言模型，发一条简短消息。
2. 用一篇已知 arXiv 论文发问。设备连通 arXiv 时，应能下载并查看页级证据。
3. 在论文库点击 PDF，右侧应能连续滚动并输入页码跳转。新建一份测试 Markdown，打开并保存一行内容，再重开核对。
4. 配置视觉模型后，指定一张图或一个子图，例如「解释 Figure 3(b)，同时贴原图并标注 PDF 页码」。
5. 如需验证本机 API，启动服务后运行以下命令。桌面模式如果自动选了备用端口，请换成该端口。

```bash
curl --noproxy '*' http://127.0.0.1:8765/health
```

### 常见问题

| 现象 | 检查方法 |
|---|---|
| 找不到 `papers-studio` | 激活安装时的虚拟环境，运行 `python -m pip show papers-studio` 确认安装。 |
| 安装时找不到 PaddlePaddle 发行包 | 核对 Python 版本、机器架构和 Paddle 发行包。先用该平台支持的 Python 3.12 环境尝试。切换 App 内的 PDF 引擎仍需先完成包安装。 |
| 联网搜索提示找不到浏览器 | 在同一虚拟环境运行 `python -m playwright install chromium`。 |
| Ollama 模型没有显示 | 确认 Ollama 在运行，`ollama list` 里有模型，再点「刷新 Ollama」。如果只缺视觉候选，用 `ollama show 模型名` 检查 `vision` 能力。 |
| 请求返回 401 或 403 | 检查模型的 API Key、所选平台模型、账户权限和 Base URL。终端中修改环境变量后重启 App。 |
| Hugging Face 或 arXiv 报连接失败 | 检查代理服务、端口及终端残留的代理环境变量。直连可用时清空不用的代理。 |
| 页面能预览，模型却返回空正文 | PDF 预览和视觉推理分别运行。检查「视觉理解模型」与实际错误，缩小到单个图表或子图后重试。表格可同时核对原生文字或结构化行列。 |
| 左栏没有论文或保存失败 | 在「长期记忆」核对论文库根目录及写入权限。点击左栏的刷新按钮。 |
| Markdown 保存时提示文件已修改 | 把尚未保存的内容复制出来，重新打开最新文件，再合并并保存。该保护会阻止覆盖 Agent 或其他编辑器刚写入的笔记。 |
| 按时没收到论文摘要 | 检查进程是否在运行、定时开关和时区配置。用「今日论文」确认 Hugging Face 和语言模型是否连通。 |

## 更新与备份

关闭 App 或 API 后，在项目目录执行下列命令，再启动。依赖发生变更时请保留重新安装这一步。

```bash
git pull --ff-only
source .venv/bin/activate
python -m pip install -e .
papers-studio app
```

迁移机器或需要备份时，在进程关闭后备份配置主目录和论文库根目录。如果单独指定了 `PAPERS_STUDIO_CONFIG` 或 `data_dir`，也要备份对应位置。配置主目录可能包含 API Key，请按凭据管理方式保存备份。

开发者要运行测试时，可额外安装开发依赖。

```bash
python -m pip install -e '.[dev]'
python -m pytest -q
```
