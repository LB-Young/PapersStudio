# PapersStudio

Local desktop paper intelligence and deep-discussion studio (`pywebview` + `FastAPI` + `PaddleOCR` + `Playwright`).

## Features

1. **Daily HF Papers Digest**: Fetches `https://huggingface.co/api/daily_papers?date=YYYY-MM-DD&limit=100` in `Asia/Shanghai` timezone (with proxy & Clash Verge node fallback), filters by research priority, formats a Chinese digest with programmatic self-check validation, and supports incremental ("补漏") updates.
2. **Deep Paper Discussion**: Downloads PDFs, parses them with **PaddleOCR + PyMuPDF** (`PP-DocLayout_plus-L` / `PP-OCRv5`), searches related blogs and papers via **Playwright**, and discusses them in a single unified chat session.
3. **Local Desktop App & Unified Config**: Native `pywebview` window with in-app 21:30 scheduler (no background daemon), GUI model switching (**DeepSeek** `deepseek-flash` / `deepseek-chat` / `deepseek-reasoner` and **local Ollama**), and a unified config at `~/.PapersStudio/config.toml`.
4. **FutureWork API Integration**: Exposes `/health` and `/api/v1/futurework/agent` (`futurework-agent-v1`). See [docs/futurework-integration.md](docs/futurework-integration.md).

## Paper figure and table analysis

In **设置 → 模型连接**, create or edit a reusable profile with its model ID,
provider, base URL, and credentials if required. Saving a profile does not assign it.
In **设置 → 模型分工**, select the language and figure-analysis profiles independently
and save. Either role can use Ollama or a remote OpenAI-compatible service. The
language profile must support Chat Completions tool calling and the vision profile
must accept images.

Installed Ollama models appear directly under **设置 → 模型分工**, filtered by
tool-calling or image-input capability. Saving the roles registers the selected
model automatically. For a custom Ollama connection, enter the server URL (for example, `http://127.0.0.1:11434`)
and an installed model ID (for example, `qwen3-vl:2b` for vision). For a remote
service, use its OpenAI-compatible base URL (for example,
`https://dashscope.aliyuncs.com/compatible-mode/v1`) and a model available to your
account. For vision, the remote endpoint must accept `image_url` data URLs.
Ollama profiles use the native `/api/chat` endpoint for images.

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
