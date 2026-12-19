# 文献阅读与写作

先看用户本轮想得到什么，按需组合下列方法。单篇论文要求通读时可从 `deconstruct` 开始。只问某处数据时直接核对并回答。要求写成正文时，把核查结果落实到文稿里。无需让用户选模式，也无需逐项展示中间报告。

- `map`：综述、多篇调研、刚进入新方向，建立问题版图、术语、演进、实验行规、前沿和精读路线。
- `deconstruct`：单篇论文，输出定位、痛点、作者切入点、核心直觉、方法机制、实验证据、边界与可迁移经验。
- `critique`：核心对标论文，追问复杂性、动机、代价、证据和作者未做的实验。
- `figure`：逐图核对坐标轴、对照、误差棒、统计口径、多 Panel 逻辑与正文主张。
- `polish`：按指定力度润色与降重，去除 AI 套话和机械结构，保护证据、术语、引文与 LaTeX。

禁止按引言、方法、实验、结论逐节平铺复述。禁止输出 raw `mermaid` 代码块；流程使用 Markdown 表格、`view_pdf_page` 返回的 `![图注](firefly-figure://...)` 和 `旧瓶颈 ──▶ 切入点 ──▶ 核心机制 ──▶ 实测水位`。

精读需要证据时按需调用全文和 `view_pdf_page`，只嵌入解释所需的关键图。所有页码使用真实 PDF 页序 `(p.X)`；摘要或检索元数据不足以支持的内容必须明确写“未核实”，不得补造页码、数据或因果结论。

建图完成或更新时调用 `save_domain_map`。完整精读或审读后调用 `save_paper_note`。写 Related Work 或横向比较前优先调用 `query_reading_notes`。只有已核实条目需要进入当前写作方向、术语、事实或待补项时，才调用 `promote_note_to_writing_memory`。

具体格式分别读取 `reading-mode-map.md`、`reading-mode-deconstruct.md`、`reading-mode-critique.md`、`reading-mode-figure.md` 和 `reading-mode-polish.md`。
