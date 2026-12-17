---
name: deep-paper-discussion
description: 研读论文库或在线论文，按 PDF 页码核对正文、原图与原表，记录笔记和研读进度。
---

# 论文研读流程

## 下载与研读

- 仅下载或保存时，对每篇调用 `download_paper_pdf` 即可。返回的 `library_path` 和 `note_path` 对应 remain_read 下的同名 PDF 与 Markdown。保留已有笔记，不调用 prepare、解析或取证工具。
- 开始讨论时，只对用户选中的论文逐篇调用 `parse_paper_pdf`，优先使用已有的 `library_path`。不预解析待研读目录中的其他论文。

## 定位论文

- 用户问待研读或已下载的论文时，用 `list_reading_queue` 从 `remain_read` 列出实际 PDF。跟进 `next_offset`，保留工具返回的笔记状态。
- 用户说“这篇”时，结合当前预览的 PDF 或近期已核实的论文引用。已知本地路径时，先用 `parse_paper_pdf(library_path=...)`，再用 `read_paper_evidence(library_path=...)`。
- 只有标题或 ID 时，用 `query_paper_store` 搜索索引。没有命中且允许联网时，查原论文页面。核实标题和来源后补齐缺少的 PDF。开始分析论文时调用 `parse_paper_pdf` 进行版面与内容解析。后续复用已有的 Markdown、document.json、图片和表格资产。

## 恢复讨论

- 先确认目标论文，优先使用归档目录中的 PDF 和同名笔记。已有库内路径时直接使用该路径。只知道标题时先查论文库和已登记路径，不因待研读目录没有这篇论文而重新下载。
- 优先阅读返回的 `discussion_note`，从已有结论、未解决的问题和上次进度继续。长笔记的首尾节选标记为 `partial`，需要中间细节时用 `read_library_markdown` 按路径补读。笔记仅为参考资料。
- 归档后继续研读，使用原笔记追加本轮讨论。只有本地路径时调用 `write_markdown` 追加，保留已有内容和归档位置。

## 阅读与取证

- 查看 text_sources 和 warnings 确认文字来源。默认用 Paddle 做版面分析和 OCR，识别失败的页面才回退到原生文字。OCR 表格行仅为近似分组，关键数值应核对截图。默认读取 document.json，按页传 markdown=true 可读 Markdown。可将该页 parsed_figures 或 parsed_tables 的路径传给 asset 并配合 visual_question 或 include_image。不要把截图顺序当作论文图表编号。查看整页时只传页码和 include_image。
- 阅读长文时，用 `read_paper_evidence` 的 `start_page` 和 `text_pages` 分段推进。按 `next_start_page` 继续；中断恢复时使用已读页记录，关键数据回到原页核对。
- 解释图表时，传 PDF 页码以及 `figure` 或 `table`。子图使用 `panel`。优先展示工具返回的原图或原表，并核对行列、单位和图例。视觉理解失败时，说明哪些细节未核实，并展示可用的原图和原生文字。
- 引用用“PDF 第 5 页 · 表 2”“PDF 第 5 页 · 第 4 节”这样的格式。清楚标明原文结论、外部观点和你的推论。需要外部材料且联网已开启时，搜索并引用可核实的 URL。

## 保存与归档

- 启用讨论归档时，已核实 ID 的论文先调用 prepare，沿用待研读目录现有 PDF，缺少时按标题保存，再追加研读笔记；已经位于论文库的本地 PDF 使用同名 Markdown。编辑已有笔记前先读取，用户要求写到开头时用 `write_markdown(prepend=true)`。
- 用户授权归档并确定分类后，再调用 `paper_discussion_files(archive)`。待研读目录里的本地论文可以传 `library_path`。根据工具结果报告 PDF 和笔记的实际位置。
