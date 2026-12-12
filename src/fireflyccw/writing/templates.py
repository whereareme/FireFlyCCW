"""Academic project templates and safe, non-overwriting initialization."""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

from fireflyccw.writing.exporter import _safe_relative


def _common_brief(title: str, author: str, kind: str) -> str:
    return f"""---
title: {json.dumps(title or '待定标题', ensure_ascii=False)}
author: {json.dumps(author or '待定作者', ensure_ascii=False)}
template: {kind}
citation_style: GB/T 7714-2015
---

# 写作任务简报

- 文稿类型：{kind}
- 题目：{title or '【待补题目】'}
- 作者：{author or '【待补作者】'}
- 引文与排版：GB/T 7714-2015；正文、图表、公式和参考文献按项目要求核对。
- 证据边界：未核验的事实、数据、文献和 DOI 必须标记为待补，不得编造。

## 研究问题

## 材料与证据

## 待补事项

"""


def _outline(title: str, sections: list[str]) -> str:
    return "# " + (title or "论文提纲") + "\n\n" + "\n".join(f"## {section}\n\n- 论点：\n- 证据：\n- 状态：未写" for section in sections) + "\n"


def _abstract() -> str:
    return """# 摘要与关键词

## 中文摘要

- 目的：研究要解决的问题与目标。
- 方法：研究设计、材料、样本或技术路线。
- 结果：主要发现与必要的量化证据。
- 结论：结论、适用边界与理论/实践意义。

**关键词：** 【待补关键词】

## English Abstract

- **Objective:**
- **Methods:**
- **Results:**
- **Conclusion:**

**Keywords:** [待补 keywords]
"""


def _cn_chapter(number: str, title: str, prompts: list[str]) -> str:
    return f"# 第{number}章 {title}\n\n" + "\n".join(f"## {p}\n\n" for p in prompts)


def _ref(title: str = "参考文献与致谢") -> str:
    return f"# {title}\n\n## 参考文献\n\n按 GB/T 7714-2015 顺序编码制或著者-出版年制统一著录。\n\n## 致谢\n\n"


def _empirical_files() -> dict[str, str]:
    return {
        "writing/brief.md": _common_brief("", "", "实证/实验研究论文（IMRaD）"),
        "outline.md": _outline("实证研究论文提纲", ["Abstract 与 Introduction（CARS）", "Related Work", "Methods", "Results", "Discussion 与 Conclusion", "References"]),
        "drafts/01_Abstract_Introduction.md": "# Abstract & Introduction\n\n## Abstract\n\n## Introduction：CARS 三步框架\n\n1. Establishing a territory：研究领域与已有共识。\n2. Establishing a niche：现有研究的不足、争议或缺口。\n3. Occupying the niche：本文目标、方法、贡献与结构。\n",
        "drafts/02_Related_Work.md": "# Related Work\n\n## 研究脉络\n\n## 与本文最相关的方法\n",
        "drafts/03_Methods.md": "# Methods\n\n## 研究问题与假设\n\n## 数据与样本\n\n## 实验协议清单（可复现）\n\n- 环境与版本：\n- 数据来源、筛选与划分：\n- 预处理与随机种子：\n- 基线、对照与超参数：\n- 评价指标与统计检验：\n- 硬件、软件与运行命令：\n- 异常处理和排除标准：\n",
        "drafts/04_Results.md": "# Results\n\n## 主要结果\n\n## 三线表范例\n\n| 方法 | 指标 1 | 指标 2 |\n| --- | ---: | ---: |\n| 基线 |  |  |\n| 本文方法 |  |  |\n",
        "drafts/05_Discussion_Conclusion.md": "# Discussion & Conclusion\n\n## Discussion\n\n## Limitations\n\n## Conclusion\n",
        "drafts/06_References.md": _ref("References"),
    }


ACADEMIC_TEMPLATES = {
    "cn_thesis": {"name": "中文学位论文", "summary": "本科、硕士或博士学位论文的分章写作骨架。", "citation_style": "GB/T 7714-2015", "files": {
        "writing/brief.md": _common_brief("", "", "中文学位论文"),
        "outline.md": _outline("中文学位论文提纲", ["绪论", "相关研究与文献综述", "研究方法", "实验结果与分析", "讨论与结论", "参考文献与致谢"]),
        "drafts/00_摘要与关键词.md": _abstract(),
        "drafts/01_第一章_绪论.md": _cn_chapter("一", "绪论", ["研究背景与问题提出", "研究目的与意义", "研究内容与技术路线", "论文结构"]),
        "drafts/02_第二章_相关研究与文献综述.md": _cn_chapter("二", "相关研究与文献综述", ["概念界定", "国内外研究现状", "研究评述与缺口"]),
        "drafts/03_第三章_研究方法.md": _cn_chapter("三", "研究方法", ["研究设计", "数据与样本", "变量、指标与分析方法"]),
        "drafts/04_第四章_实验结果与分析.md": _cn_chapter("四", "实验结果与分析", ["数据描述", "主要结果", "稳健性或补充分析"]),
        "drafts/05_第五章_讨论与结论.md": _cn_chapter("五", "讨论与结论", ["主要发现讨论", "理论与实践意义", "局限与未来研究", "结论"]),
        "drafts/06_参考文献与致谢.md": _ref(),
    }, "dirs": ["notes", "figures"]},
    "empirical_paper": {"name": "实证/实验研究论文", "summary": "遵循 IMRaD 的英文或中英混合实证研究论文骨架。", "citation_style": "APA 7th / IEEE（按期刊要求）", "files": _empirical_files(), "dirs": ["notes", "figures"]},
    "literature_review": {"name": "文献综述", "summary": "Survey/Review 结构，强调检索范围、证据边界和方法演进。", "citation_style": "GB/T 7714-2015", "files": {
        "writing/brief.md": _common_brief("", "", "文献综述") + "\n## 检索范围\n\n- 数据库与时间范围：\n- 纳入标准：\n- 排除标准：\n- 去重与质量筛选：\n",
        "outline.md": _outline("文献综述提纲", ["引言与综述范围", "方法分类与演进脉络", "分歧讨论与证据边界", "开放问题与未来方向", "参考文献"]),
        "drafts/01_引言与综述范围.md": "# 引言与综述范围\n\n## 研究背景\n\n## 检索范围与问题定义\n",
        "drafts/02_方法分类与演进脉络.md": "# 方法分类与演进脉络\n\n| 方法/流派 | 核心机制 | 数据/证据 | 优势 | 局限 | 代表文献 |\n| --- | --- | --- | --- | --- | --- |\n",
        "drafts/03_分歧讨论与证据边界.md": "# 分歧讨论与证据边界\n\n## 主要分歧\n\n## 证据等级与适用边界\n",
        "drafts/04_开放问题与未来方向.md": "# 开放问题与未来方向\n\n## 尚未解决的问题\n\n## 可检验的未来方向\n",
        "drafts/05_参考文献.md": _ref("参考文献"),
    }, "dirs": ["notes"]},
    "proposal": {"name": "开题报告/研究计划", "summary": "围绕研究背景、目标、技术路线、可行性和进度安排的开题骨架。", "citation_style": "GB/T 7714-2015", "files": {
        "writing/brief.md": _common_brief("", "", "开题报告/研究计划"),
        "outline.md": _outline("开题报告提纲", ["选题背景与研究意义", "国内外研究现状", "研究目标、内容与技术路线", "拟采用方法与可行性分析", "进度安排与预期成果", "参考文献"]),
        "drafts/01_选题背景与研究意义.md": "# 选题背景与研究意义\n\n## 研究背景\n\n## 理论与实践意义\n",
        "drafts/02_国内外研究现状.md": "# 国内外研究现状\n\n## 国内研究\n\n## 国外研究\n\n## 研究评述\n",
        "drafts/03_研究目标内容与技术路线.md": "# 研究目标、内容与技术路线\n\n## 研究目标\n\n## 研究内容\n\n## 技术路线\n",
        "drafts/04_拟采用方法与可行性分析.md": "# 拟采用方法与可行性分析\n\n## 研究方法\n\n## 可行性分析\n",
        "drafts/05_进度安排与预期成果.md": "# 进度安排与预期成果\n\n| 阶段 | 时间 | 任务 | 预期成果 |\n| --- | --- | --- | --- |\n",
        "drafts/06_参考文献.md": _ref("参考文献"),
    }, "dirs": ["notes"]},
    "rebuttal": {"name": "审稿意见回复", "summary": "逐条回应 Reviewer Comment、Author Response 与 Manuscript Revision 定位。", "citation_style": "按投稿期刊要求", "files": {
        "writing/brief.md": _common_brief("", "", "审稿意见回复"),
        "drafts/00_Cover_Letter.md": "# Cover Letter\n\nDear Editor,\n\n感谢编辑和审稿人的意见。\n",
        "drafts/01_Response_to_Reviewers.md": "# Response to Reviewers\n\n## Reviewer 1\n\n### Reviewer Comment 1\n> 【待补审稿意见】\n\n### Author Response\n\n### Manuscript Revision\n- 章节/页码/行号：\n- 修改内容：\n",
    }, "dirs": []},
    "basic": {"name": "基础写作结构", "summary": "与旧版一致的提纲、笔记和草稿目录。", "citation_style": "未指定", "files": {"outline.md": "# 论文提纲\n\n## 研究问题\n\n## 提纲结构\n\n- 引言\n- 方法\n- 结果与讨论\n"}, "dirs": ["notes", "drafts"]},
    "none": {"name": "空白项目", "summary": "只创建项目文件夹，不初始化任何文件或目录。", "citation_style": "未指定", "files": {}, "dirs": []},
}


NOVEL_TEMPLATES = {
    "novel": {
        "name": "小说创作",
        "summary": "从故事大纲、人物档案和第一章开始。",
        "files": {
            "outline.md": "# 故事大纲\n\n## 故事起点\n\n## 核心冲突\n\n## 转折与结局\n\n## 章节安排\n",
            "notes/人物.md": "# 人物档案\n\n## 主角\n\n- 目标：\n- 阻力：\n- 说话习惯：\n- 已知信息：\n",
            "notes/伏笔.md": "# 伏笔与回收\n\n| 线索 | 埋设章节 | 知情人物 | 回收章节 |\n| --- | --- | --- | --- |\n",
            "drafts/01_第一章.md": "# 第一章\n\n",
        },
        "dirs": [],
    },
    "none": ACADEMIC_TEMPLATES["none"],
}


def list_academic_templates(*, novel=False) -> list[dict]:
    templates = NOVEL_TEMPLATES if novel else ACADEMIC_TEMPLATES
    return [{"id": key, "name": value["name"], "summary": value["summary"],
             "citation_style": value.get("citation_style", ""),
             "files": [*value["files"], *(f"{item}/" for item in value["dirs"])]}
            for key, value in templates.items()]


def apply_academic_template(root: Path, template_id: str, *, title: str = "", author: str = "", target_dir: str = "/") -> dict:
    for value, label in ((title, "title"), (author, "author")):
        if not isinstance(value, str) or any(ord(c) < 32 for c in value) or len(value) > 300:
            raise ValueError(f"{label} \u5fc5\u987b\u4e3a\u4e0d\u8d85\u8fc7 300 \u5b57\u7b26\u4e14\u4e0d\u542b\u63a7\u5236\u5b57\u7b26\u7684\u6587\u672c\u3002")
    root = Path(root).expanduser().resolve()
    template = ACADEMIC_TEMPLATES.get(template_id) or NOVEL_TEMPLATES.get(template_id)
    if not template:
        raise ValueError(f"\u672a\u77e5\u5b66\u672f\u6a21\u677f\uff1a{template_id}")
    base = _safe_relative(root, target_dir)
    created, skipped = [], []
    created_paths, created_dirs = [], []

    def ensure_parent(path):
        missing = []
        current = path
        while not current.exists():
            missing.append(current)
            current = current.parent
        for directory in reversed(missing):
            directory.mkdir()
            created_dirs.append(directory)

    def write_atomic(path, content):
        temporary = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                             prefix=f".{path.name}.", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(content)
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    try:
        for relative in template["dirs"]:
            path = _safe_relative(base, relative)
            if path.exists():
                skipped.append("/" + path.relative_to(root).as_posix())
            else:
                ensure_parent(path)
                created.append("/" + path.relative_to(root).as_posix() + "/")
        for relative, content in template["files"].items():
            path = _safe_relative(base, relative)
            if path.exists():
                skipped.append("/" + path.relative_to(root).as_posix())
                continue
            ensure_parent(path.parent)
            rendered = content
            if title:
                rendered = re.sub(r"(?m)^title:\s*.*$", lambda _: f"title: {json.dumps(title, ensure_ascii=False)}", rendered, count=1)
                rendered = rendered.replace("\u5f85\u5b9a\u6807\u9898", title).replace("\u3010\u5f85\u8865\u9898\u76ee\u3011", title)
                if relative == "outline.md" and rendered.startswith("# "):
                    first_nl = rendered.find("\n")
                    rendered = f"# {title}" + (rendered[first_nl:] if first_nl != -1 else "")
            if author:
                rendered = re.sub(r"(?m)^author:\s*.*$", lambda _: f"author: {json.dumps(author, ensure_ascii=False)}", rendered, count=1)
                rendered = rendered.replace("\u5f85\u5b9a\u4f5c\u8005", author).replace("\u3010\u5f85\u8865\u4f5c\u8005\u3011", author)
            write_atomic(path, rendered)
            created_paths.append(path)
            created.append("/" + path.relative_to(root).as_posix())
    except Exception:
        for path in reversed(created_paths):
            path.unlink(missing_ok=True)
        for path in reversed(created_dirs):
            try:
                path.rmdir()
            except OSError:
                pass
        raise
    return {"ok": True, "template_id": template_id, "template_name": template["name"], "created": created, "skipped": skipped}


def template_tools(files_root: Path) -> list:
    from langchain_core.tools import tool
    root = Path(files_root).resolve()

    @tool("list_academic_templates")
    def list_academic_templates_tool() -> list[dict]:
        """列出可用于新建写作项目的学术模板。"""
        return list_academic_templates()

    @tool("apply_academic_template")
    def apply_academic_template_tool(template_id: str, title: str = "", author: str = "", target_dir: str = "/") -> dict:
        """在当前项目内安全地初始化学术模板，绝不覆盖已有文件。"""
        try:
            return apply_academic_template(root, template_id, title=title, author=author, target_dir=target_dir)
        except (OSError, ValueError) as error:
            return {"ok": False, "error": str(error), "created": [], "skipped": [], "template_id": template_id}

    return [list_academic_templates_tool, apply_academic_template_tool]
