# 来源与适配

科研助手工作流改编自 [CCFA-Skills v0.13.0](https://github.com/mikubaka88/CCFA-Skills/tree/v0.13.0)，
来源包括 ccf-paper-to-exemplar、ccf-integrity-auditor、ccf-paper-reviewer、
ccf-idea-optimizer、ccf-idea-reviewer 和 ccf-literature-monitor。
许可见 [LICENSE.ccfa-skills](LICENSE.ccfa-skills)。本项目按冻土与土壤生态研究重写了指导材料，
使用本地文献库、写作项目、模型与检索设置执行。未捆绑上游论文库或安装器。

PaperRefine: https://github.com/wp-a/paper-refine

固定提交：`b531d3b5a12653f467ee0e1f551f46fd9bb34ecb`，获取日期 2026-11-30。
`references/` 中除 `drafting-workflow.md` 外的五份 Markdown 来自该提交，原文保留；许可见
`LICENSE.paper-refine`（MIT，Copyright (c) 2026 wp-a）。

本目录 SKILL.md 将编辑原则适配为中文/英文均可的 FireFlyCCW 工作流，
替换了原项目的固定英文输出标题与另存文件流程，改为项目副本、
版本校验的文档工具和既有实际变更审视。未引入其 Python 依赖或训练模型。

`references/drafting-workflow.md` 是本项目新增的从零撰写规范，不属于
PaperRefine 的原始资料。新建/续写文档工具同样由本项目实现。

编辑分类采用通用的清晰度、流畅度、连贯性、风格、含义及排版分类；
没有集成或声称运行 IteraTeR/arXivEdits 分类器。
XtraGPT、ScholarCopilot 留作后续评测候选，此次不下载权重。

## 本次学术模式规范参考

以下资料均按上游仓库声明采用 MIT 许可；获取日期统一为 `2026-12-04`。
本项目只提炼与 FireFlyCCW 阅读/润色工作流直接相关的原则，未复制完整 Skill、
未引入其脚本、依赖、模型或命令行流程。

| 上游仓库 | 固定提交 | 参考文件 | 许可 |
| --- | --- | --- | --- |
| `op7418/Humanizer-zh` | `f4518a8eab97b8bfebc66a89d34320a89bef6930` | `SKILL.md` | MIT |
| `redbaronyyyyy-eng/humanizer-zh-academic` | `50e11af64eb4817f75b8be7d609b99d7cd80d801` | `SKILL.md` | MIT |
| `K-Dense-AI/scientific-agent-skills` | `4c84072e38c381581b8217a314211d24cc20a4d3` | `skills/literature-review/SKILL.md`、`skills/literature-review/references/core_workflow.md`、`skills/scientific-critical-thinking/SKILL.md`、`skills/scientific-critical-thinking/references/evidence_hierarchy.md`、`skills/scientific-critical-thinking/references/experimental_design.md`、`skills/scientific-critical-thinking/references/common_biases.md`、`skills/peer-review/SKILL.md`、`skills/peer-review/references/common_issues.md`、`skills/scientific-visualization/SKILL.md`、`skills/scientific-visualization/references/publication_guidelines.md` | MIT |
| `Orchestra-Research/AI-Research-SKILLs` | `773a52944ba4747a18bd4ae9ade53fff041adcbc` | `22-agent-native-research-artifact/rigor-reviewer/SKILL.md`、`21-research-ideation/brainstorming-research-ideas/SKILL.md` | MIT |

本次融合保留了保真优先、范围/语域匹配、防幻觉、上下文诊断和最小改动原则；
其中 `map` 提炼主题式综合、检索范围透明、证据水位和按问题组织的精读路线；
`deconstruct` 提炼单篇论文的破局逻辑、机制拆解、实验效度和边界迁移；
`critique` 提炼主张—证据对齐、六维严谨度审计、偏倚/代价/复现核查和可证伪的创新反打。
三种模式均改写为 FireFlyCCW 中文原创规则，并绑定现有阅读工具、真实 PDF 页序和结构化落盘字段。
同时吸收中文学术常见模板、英文学术连接词过载、名词化长串、同义词漂移、视觉欺骗审计、
统计重复透明度、主张—证据对齐和替代解释审查。
不适用内容已剔除：英文长文的脚本/CLI、打分 JSON 仪式、固定词频/加粗配额、编造研究过程细节、
强行反问或虚构引文、具体 AIGC 检测器百分比承诺，以及 Python 画图/导出 CLI 和与 FireFlyCCW
工具链无关的工程步骤；图表级视觉编码与统计审计继续由 `figure` 专责，三种模式只做必要联动。

`AIScientists-Dev/academic-humanizer` 的本地资料许可标注为 `NOASSERTION`，
未作为可复用许可来源，也未逐字采用；仅用于了解英文学术分类视角。
