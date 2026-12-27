# PapersStudio

Local desktop paper intelligence and deep-discussion studio (`pywebview` + `FastAPI` + `PaddleOCR` + `Playwright`).

## Features

1. **Daily HF Papers Digest**: Fetches `https://huggingface.co/api/daily_papers?date=YYYY-MM-DD&limit=100` in `Asia/Shanghai` timezone (with proxy & Clash Verge node fallback), filters by research priority, formats a Chinese digest with programmatic self-check validation, and supports incremental ("补漏") updates.
2. **Deep Paper Discussion**: Downloads PDFs, parses them with **PaddleOCR + PyMuPDF** (`PP-DocLayout_plus-L` / `PP-OCRv5`), searches related blogs and papers via **Playwright**, and discusses them in a single unified chat session.
3. **Local Desktop App & Unified Config**: Native `pywebview` window with in-app 21:30 scheduler (no background daemon), GUI model switching (**DeepSeek** `deepseek-flash` / `deepseek-chat` / `deepseek-reasoner` and **local Ollama**), and a unified config at `~/.PapersStudio/config.toml`.
4. **FutureWork API Integration**: Exposes `/health` and `/api/v1/futurework/agent` (`futurework-agent-v1`). See [docs/futurework-integration.md](docs/futurework-integration.md).

## Long-term reading preferences

Ask the Agent to remember a standing preference, for example
`记住以后优先关注具身智能和强化学习，减少纯图像生成论文`.
To set a library folder, say `记住以后论文下载到 ~/Documents/Papers`
or open **设置 → 长期记忆**. A later request such as `帮我下载 2501.12345`
saves a PDF in that folder. Reading a paper and collecting a daily digest use the
app's PDF cache. Clearing the conversation leaves the saved preferences in place.

To keep files for individual paper discussions, enable discussion archiving in
**设置 → 长期记忆**. Set the **论文库根目录** to the parent folder for all papers. The Agent creates
`remain_read` inside it on demand, saves title-named PDFs there, and appends discussion notes
to matching Markdown files. To archive, specify the paper and subject folder in the same
request. The left sidebar lists this library and lets you create, move, or trash files and folders.

## Paper figure and table analysis

In **设置 → 模型连接**, configure a remote model with its Base URL, platform model ID,
API key, context length, and display alias. For an OpenAI-compatible provider, use its base URL
(for example, `https://api.openai.com/v1`). For an Anthropic-compatible gateway, enter its
complete Messages endpoint (for example, `https://gateway.example/v1/messages`).
The official Anthropic base URL `https://api.anthropic.com` is also accepted.
API keys are saved locally. Saving a connection does not assign it to a role.

Choose the language and **视觉理解模型** profiles independently under **设置 → 模型分工**.
Installed Ollama language models appear in both menus. Text-only models are marked and disabled
for the vision role, and vision-capable models are selectable there.
Use **刷新 Ollama** to re-scan. An OpenAI-compatible vision endpoint must accept `image_url` data URLs.
Ollama image analysis uses `/api/chat`; Anthropic-compatible services receive base64 image blocks.

For example, send `解释 arXiv:2501.12948 的 Figure 2，说明箭头和各阶段的作用`,
then follow up with `Table 1 中哪种方法最高？列出指标、数值和差距`.
The agent can locate likely pages from captions, extract native PDF table cells and send
a focused image of the requested figure or subfigure when it can locate it. Otherwise,
it sends the full page. Images are sent only when
the agent requests visual analysis. Use a local vision endpoint for papers you want to keep local.
Without a vision model, the agent can still read page text and extract supported tables.
You can also set the top-level `vision_model` to a model profile ID in `config.toml`.


## Quick Start

```bash
cd /Users/liubaoyang/Documents/YoungL/agents/PapersStudio
python3 -m pip install -e ".[dev]" --no-build-isolation
export DEEPSEEK_API_KEY="your-deepseek-key"
papers-studio
```

Other commands:
- `papers-studio app` — Launch native desktop window (default)
- `papers-studio serve` — Run FastAPI server only (for FutureWork / API callers)
- `papers-studio digest` — Run one-shot daily digest from CLI

## 实时监控

运行 `papers-studio-monitor`，浏览器会打开 http://127.0.0.1:8766/ 。可与主程序同时运行，按 Ctrl+C 退出。
升级后请重新安装项目（开发环境可用 `python -m pip install -e . --no-deps`），并重启主程序以初始化日志表。

- 监控页只读访问当前配置的 SQLite 数据库。选择任意业务表或日志表，可在原表（字段、类型、约束和原值）与 JSON（展开内嵌 JSON）之间切换。支持搜索、分页、复制 JSON。页面在前台时每 2 秒刷新，可暂停。
- `process_logs` 按事件记录 Agent 的开始、状态、模型与工具轨迹、结束、错误和中断。按 `run_id` 筛选一次执行。历史回复的轨迹仍在 `messages.metadata_json`。工具结果卡片可能截断。新记录包含脱敏后的模型请求、响应及接口返回的思考内容，请谨慎分享。
- `table_changes` 从升级后记录六张业务表的增删改时间、操作与主键，不保存行快照。日志时间为 UTC。清空对话同时清除过程日志，表变更记录保留。日志可能包含私人内容，且会随使用增长。
- 可用 `--db 文件路径` 指定数据库，`--port 8767` 更改端口，`--no-open` 禁止自动打开浏览器。
