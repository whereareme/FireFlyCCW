"""Select short passages for clarification questions without replaying paper reads."""

import re


_EXPLANATION = re.compile(
    r"是啥|是什么|什么意[思义]|啥意[思义]|是指|是哪个|在哪|含义|怎么理解|如何理解|为什么|为啥|解释|讲讲|"
    r"(?:没(?:有)?|不)(?:太|怎么|能)?(?:理解|看懂|懂|明白)|\b(?:what (?:is|are|does)|explain)\b", re.I,
)
_NEEDS_TOOLS = re.compile(
    r"查|检索|搜|找|核实|核对|验证|原文|全文|出处|引用|页码|第.{1,6}页|附件|文件|文献库|笔记|"
    r"今天|当前|现在|最近|项目|目录|路径|打开|链接|下载|文档|图表|[图表]\s*\d|来源|参考文献|"
    r"读[取一]|精读|整理|汇总|总结|撰写|写入|帮我写|修改|编辑|导出|保存|翻译|生成|画|绘制|联网|最新|"
    r"/skills/|https?://|\b(?:pdf|word|docx?|pptx?|xlsx?|doi|search|find|verify|source|cite|page|read|write|edit|save)\b", re.I,
)


def clarification(questions):
    text = "\n".join(questions)
    return len(text) <= 500 and bool(_EXPLANATION.search(text)) and not _NEEDS_TOOLS.search(text)


def relevant_excerpts(answers, questions):
    """Rank by matching terms and Chinese phrases, breaking ties by recency."""
    passages = []
    for answer in answers:
        for line in answer.splitlines():
            # Overlap windows so a term near a cut still has surrounding context.
            passages.extend(line[i:i + 600] for i in range(0, len(line), 500) if line[i:i + 600].strip())
    # Cover distinct terms before repeating evidence for a frequent one.
    query = _EXPLANATION.sub(" ", " ".join(questions).lower())
    words = re.findall(r"[a-z][a-z0-9-]+|[\u4e00-\u9fff]{2,}", query)
    terms = set(words)
    for word in words:
        if not word.isascii():
            terms.update(word[i:i + 2] for i in range(len(word) - 1))
    matches = [{term for term in terms if term in line} for line in map(str.lower, passages)]
    selected = []
    while terms and matches and len(selected) < 8:
        best = max(range(len(matches)), key=lambda i: sum(map(len, matches[i] & terms)))
        if not matches[best] & terms:
            break
        selected.append(passages[best])
        terms -= matches[best]
    return selected
