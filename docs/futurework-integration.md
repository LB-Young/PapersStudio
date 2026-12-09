# Integrating PapersStudio with FutureWork

While `PapersStudio` is running (either via `papers-studio` desktop app or `papers-studio serve`), it exposes a FutureWork-compatible `http` endpoint on `http://127.0.0.1:8765`.

## 1. Create Friend Config

Save as `~/.FutureWork/abilities/friends/papers_studio.toml`:

```toml
schema_version = 1
id = "papers_studio"
name = "论文助手"
role = "收集每日 Hugging Face 论文摘要，并结合 PDF 全文与网页搜索深度讨论论文"
kind = "friend"
status = "active"
tools = []

[capabilities]
"paper.digest" = 0.95
"paper.discussion" = 0.95

[execution]
kind = "http"
profile = "papers_studio_http"
```

## 2. Add Backend Profile

Append to `~/.FutureWork/agent_backends.toml`:

```toml
[profiles.papers_studio_http]
endpoint = "http://127.0.0.1:8765/api/v1/futurework/agent"
timeout_seconds = 180
health_timeout_seconds = 5
```

Restart FutureWork and verify with:

```bash
curl http://127.0.0.1:8765/health
curl http://127.0.0.1:8000/api/v1/agents/papers_studio/health
```
