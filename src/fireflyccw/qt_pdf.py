"""Load the optional PDF reader only when an operation needs it."""


def pdf_document(error=ValueError):
    try:
        from PySide6.QtPdf import QPdfDocument
    except ImportError as exc:
        raise error("请先在「设置 → 常规 → 组件管理」安装 PDF 阅读组件。") from exc
    return QPdfDocument
