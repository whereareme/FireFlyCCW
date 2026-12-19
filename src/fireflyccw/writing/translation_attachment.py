"""Standalone, offline copies of the reader's saved translations."""

from html import escape
import re


_STYLE = """
*{box-sizing:border-box}
body{margin:0 auto;padding:0 5vw 4rem;max-width:1400px;color:#172f43;background:#f7f9fb;
 font:17px/1.8 system-ui,"Microsoft YaHei",sans-serif;overflow-wrap:anywhere}
header{padding:2rem 0 1rem}
h1{font-size:1.4rem;margin:0 0 .4rem}
nav{display:flex;gap:.6rem;flex-wrap:wrap;margin-top:1rem}
a,label{color:#07665f;background:white;border:1px solid #cbdcde;padding:.15rem .7rem;
 border-radius:.4rem;cursor:pointer;text-decoration:none}
a:hover,label:hover{background:#e6f3f2}
input{position:absolute;opacity:0}
input:focus-visible+label{outline:2px solid #07665f}
input:checked+label{background:#07665f;color:white}
section{background:white;margin:1.5rem 0;padding:1rem 3vw;border-radius:.7rem}
h2{font-size:1rem;color:#07665f;margin:0}
article{display:grid;grid-template-columns:1fr 1fr;gap:2rem;padding:1rem 0;border-top:1px solid #e6ecef}
p{white-space:pre-wrap;margin:0;min-width:0}
.source,small{color:#536879}
.shared{grid-column:1/-1}
#translated:checked~main article{display:block;max-width:46em;margin:auto}
#translated:checked~main .source{display:none}
@media(max-width:760px){article{grid-template-columns:1fr;gap:.4rem}}
@media print{nav,label{display:none}section+section{break-before:page}article{break-inside:avoid}}
"""


def _text(value):
    # Only the reader's inline scientific notation is markup.
    return re.sub(r"&lt;(/?)(sup|sub)&gt;", r"<\1\2>", escape(str(value or "")))


def _pair(source, translation):
    if source == translation:
        return f'<article><p class="shared">{_text(source)}</p></article>'
    return f'<article><p class="source">{_text(source)}</p><p>{_text(translation)}</p></article>'


def translation_html(paper_title, filename, pages, mode, progress):
    title = escape(paper_title or filename)
    parts = [
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f'<title>译文 · {title}</title><style>{_STYLE}</style><body>',
        f'<header><h1>{title}</h1><small>{escape(filename)}</small><br>{escape(progress)}<nav>',
    ]
    for number in pages:
        parts.append(f'<a href="#p{number}">第 {number} 页</a>')
    parts.append('</nav></header>')
    for key, label in (("bilingual", "双语对照"), ("translated", "仅译文")):
        checked = " checked" if mode == key else ""
        parts.append(f'<input type="radio" name="mode" id="{key}"{checked}><label for="{key}">{label}</label> ')
    parts.append('<main>')
    if not pages:
        parts.append('<p>暂无已译页。请在文献库中继续翻译，完成后重新打开此附件。</p>')
    for number, page in pages.items():
        note = " · 部分译文" if page.get("partial") else ""
        parts.append(f'<section id="p{number}"><h2>第 {number} 页{note}</h2>')
        blocks = page["blocks"]
        if blocks and all("source" in b for b in blocks):
            for block in blocks:
                source = block["source"]
                parts.append(_pair(source, block.get("translation") or source))
        else:
            # Word and older page caches may only retain the full source text.
            parts.append(_pair(page["source_text"], page["translated_text"]))
        parts.append('</section>')
    parts.append('</main></body></html>')
    return "\n".join(parts)
