---
name: daily-hf-digest
description: 每日收集 Hugging Face Daily Papers 并按规范生成中文推荐阅读摘要（含补漏与验收自检）。
---

# Daily HF Papers Digest Workflow

## 一、取数
1. 调用 `fetch_hf_daily_papers`（默认按 Asia/Shanghai 计算当日日期，API `date=YYYY-MM-DD&limit=100`，内置代理与节点切换）。
2. 若返回 `proxy_note`，在最终消息中告知用户切换了哪个代理节点。

## 二、覆盖与筛选
- 当天 ≤15 篇：全部论文都写。
- 当天 >15 篇：选 10~15 篇高质量论文。
- 使用系统提供的「当前长期阅读偏好」作为关注与排除主题。当天 >15 篇时将关注主题优先纳入，过滤排除主题；若主题冲突，以用户本轮的明确要求为准，其次以保存的排除主题为准。
- 当天 ≤15 篇仍保持全量覆盖，可标明优先阅读项。

## 三、写作规范
- 全文中文，按 upvotes 从高到低排列。
- 开头固定写：`📄 HF 每日论文 · <YYYY-MM-DD>（共 N 篇，入选 M 篇）`
- 每篇格式：
  `**标题**（👍N）`
  正文（核心论文 3~5 句：解决什么问题、核心方法、关键结果带具体数字；较次要入选论文：1 句话说清做了什么）
  单独一行：`https://huggingface.co/papers/<id>`
- 结尾加一句当天整体趋势观察，指出真实的共同方向或反差，不写套话。

## 四、异常处理与补漏
- 抓取失败：明确说明失败，不编造内容。
- 当天 0 篇：明确说 0 篇（周末常见），并结合 `latest_previous_digest` 作对照。
- 不要把“筛选后没选”表述成“当天没有论文”。
- 若 `already_pushed_today=true` 且 `new_paper_ids_for_supplement` 非空：只输出增量补漏说明（`📌 补漏 · <YYYY-MM-DD>` + 新增标题 + 链接 + 一句话）。

## 五、保存与验收自检
发送最终摘要前，必须调用 `save_daily_digest` 完成持久化与自检（N、M、链接、ID 一致性）。若返回校验错误，修正后重新调用 `save_daily_digest`，通过后再把最终摘要直接作为回复发出。
