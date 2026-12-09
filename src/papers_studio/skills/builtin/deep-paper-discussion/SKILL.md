---
name: deep-paper-discussion
description: 针对某篇论文进行深度研读与讨论：结合 PDF 全文（PaddleOCR 解析）与 Playwright 搜索外部博客及相关论文进行纵横对比分析。
---

# Deep Paper Discussion Workflow

## 执行步骤
1. 若用户提到论文 ID、标题或“今天第 N 篇”，先用 `query_paper_store` 确认论文信息（`paper_id`, `title`, `local_pdf_path`, `parsed_md_path`）。
2. 若需要分段通读正文且尚未解析 PDF：
   - 仅在本地没有 PDF 时调用 `download_paper_pdf`。
   - 调用 `parse_paper_pdf` 使用 PaddleOCR + PyMuPDF 解析为结构化 Markdown 与图表资产。
3. 调用 `read_local_file` 分段阅读解析后的 Markdown（不要一次猜测正文细节，重点看 Method、Experiments、Ablation、Limitations）。
4. 图表问题可直接使用已下载的 PDF。调用 `read_paper_evidence` 获取图表标题与 PDF 页码，再按页读取文字和表格。设置 `visual_question` 查看图、曲线或扫描表格。包含图号时传 `figure`，单个子图问题同时传 `panel` 以裁剪目标区域。用可核实的表格行列、单位和图例支持结论，并标注图表编号及 PDF 页码。如果视觉分析不可用或内容模糊，说明证据缺口。
5. 用户需要外部资料且联网检索已启用时，调用 `playwright_web_search` 和 `playwright_fetch_page`。直接分析论文图表时优先查原文。
6. 综合回复用户：
   - 明确区分「论文原文事实」「外部博客/社区观点」与「你的推论」。
   - 给出纵横对比（纵向方法演进 + 横向竞品对比）与具体实验数字。
   - 引用外部网页时附上真实 URL。
