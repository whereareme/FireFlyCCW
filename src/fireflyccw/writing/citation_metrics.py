"""Complete journal badges from the current writing turn's DOI evidence."""

import re
from urllib.parse import unquote

from langchain_core.messages import ToolMessage

from .journal_metrics import parse_metrics_from_text
from .literature import _metrics_text


# Consume the entire Markdown link, even when the label repeats the DOI.
_REFERENCE = re.compile(
    r"(?P<link>\[[^\]\n]*\]\()?(?P<url>https?://(?:dx\.)?doi\.org/)?"
    r"(?<![\w.])(?P<doi>10\.\d{4,9}/(?:[a-z0-9._:/%+~-]|\([^()\s]*\))+)"
    r"(?(url)(?:[?#][^\s)>`，。；（）]*)?)"
    r"(?(link)\))(?P<close>[`*>]*)", re.I,
)
_GROUP = re.compile(r"[ \t]*[（(]([^（）()\n]{1,120})[）)]")


def _annotation(fields, before, tail):
    # Consolidate an immediately adjacent, partial badge group. Preserve notes
    # such as （综述） and any values that differ from the search result.
    present = parse_metrics_from_text(before + " " + tail)
    if all(present.get(key) for key in fields):
        return "", 0
    consumed = 0
    if group := _GROUP.match(tail):
        known = {re.sub(r"\s+", "", label).casefold() for label in _metrics_text(fields).split(" | ")}
        partition = fields.get("cas_partition", "")
        if partition:
            known.add(re.sub(r"^(中科院|新锐)|\s+", "", partition).casefold())
        parts = re.split(r"[,，|/·;；]", group[1])
        if all(re.sub(r"\s+", "", part).casefold() in known for part in parts):
            consumed = group.end()
            present = parse_metrics_from_text(before + " " + tail[consumed:])
    missing = {key: value for key, value in fields.items() if not present.get(key)}
    badge = _metrics_text(missing).replace(" | ", "，")
    return (f"（{badge}）" if badge else ""), consumed


def _complete_line(line, metrics):
    refs = list(_REFERENCE.finditer(line))
    for index in reversed(range(len(refs))):
        ref = refs[index]
        doi = unquote(ref["doi"].rstrip(".")).casefold()
        fields = metrics.get(doi)
        if not fields:
            continue
        end = ref.end() if ref["link"] or ref["close"] else ref.start() + len(ref[0].rstrip("."))
        stop = refs[index + 1].start() if index + 1 < len(refs) else len(line)
        before = line[:ref.start()] if len(refs) == 1 else ""
        badge, consumed = _annotation(fields, before, line[end:stop])
        line = line[:end] + badge + line[end + consumed:]
    return line


def _complete_text(text, metrics):
    lines = text.splitlines(keepends=True)
    fence = None
    for i, line in enumerate(lines):
        if marker := re.match(r"^\s*(`{3,}|~{3,})", line):
            if not fence:
                fence = marker[1]
            elif marker[1].startswith(fence):
                fence = None
        elif not fence and "10." in line and not re.match(r"^\s*\[[^\]]+\]:", line):
            lines[i] = _complete_line(line, metrics)
    return "".join(lines)


def complete_citation_metrics(reply, messages):
    metrics = {}
    for message in messages:
        if not isinstance(message, ToolMessage) or message.name not in {"search_literature", "verify_citation"}:
            continue
        if isinstance(message.artifact, dict):
            for doi, fields in message.artifact.get("doi_metrics", {}).items():
                metrics.setdefault(doi, {}).update(fields)
    if not metrics:
        return reply

    def complete(block):
        if isinstance(block, str):
            return _complete_text(block, metrics)
        if block.get("type") in {"text", "output_text"} and isinstance(block.get("text"), str):
            return {**block, "text": _complete_text(block["text"], metrics)}
        return block

    content = reply.content
    updated = [complete(b) for b in content] if isinstance(content, list) else complete(content)
    return reply.model_copy(update={"content": updated}) if updated != content else reply
