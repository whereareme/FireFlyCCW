"""Extract readable web paragraphs and show their translations beside the page."""

from html import escape

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QPushButton, QTextEdit, QVBoxLayout,
)


PAGE_BLOCKS_JS = r"""(() => {
  const tags = 'h1,h2,h3,h4,h5,h6,p,li,blockquote,td,th,figcaption,dt,dd';
  const skip = 'nav,aside,footer,form,button,script,style,pre,code,[hidden],[inert],' +
    '[aria-hidden="true"],[contenteditable="true"],[translate="no"],[role="navigation"],' +
    '[role="dialog"],[role="banner"],[role="contentinfo"],[role="menu"],' +
    '[itemprop="author"],[rel="author"],address,[class*="affiliation" i],' +
    '[class*="author-list" i],[class*="author-info" i],[class*="authorInfo"],' +
    '[class*="author-detail" i],[class*="author-name" i],[class*="correspondence" i],' +
    '[class*="orcid" i],[class*="cookie-banner" i]';
  const main = document.querySelector('main,[role="main"]') || document.body;
  const articles = main.querySelectorAll('article');
  const root = articles.length === 1 && articles[0].querySelector('p') ? articles[0] : main;
  const rows = [], headings = [], seen = new Set();
  function add(el) {
    if (!el || el.closest(skip) || el.querySelector(tags) || !el.getClientRects().length ||
        getComputedStyle(el).visibility !== 'visible') return;
    const text = (el.innerText || '').replace(/\s+/g,' ').trim();
    if (!text || seen.has(text) || /^(?:corresponding author|e-?mail|orcid|view affiliations|author information)\b/i.test(text)) return;
    const words = text.replace(/(?:https?:\/\/|www\.|doi\.org\/|orcid\.org\/)\S+|\S+@\S+|10\.\d{4,9}\/\S+/gi,'');
    if (!/\p{L}/u.test(words) || !words.replace(/[\p{Script=Han}\p{P}\p{N}\p{Z}\p{S}]/gu,'').trim()) return;
    if (text.length < 12 && !el.matches('h1,h2,h3,h4,h5,h6,dt,td,th')) return;
    if (el.closest('li') && el.querySelector('a') && el.innerText.trim() === el.querySelector('a').innerText.trim()) return;
    seen.add(text);
    rows.push(text);
    if (el.matches('h1,h2,h3,h4,h5,h6')) headings.push(text);
  }
  if (!root.querySelector('h1')) add(document.querySelector('h1'));
  for (const el of root.querySelectorAll(tags)) add(el);
  if (!rows.length && root !== document.body) for (const el of document.querySelectorAll(tags)) add(el);
  return JSON.stringify({title:document.title || '', items:rows, headings});
})()"""


def page_batches(paragraphs, limit=2200):
    """Keep the output within the translation model's budget, even for long abstracts."""
    batch, size = [], 0
    for text in paragraphs:
        text = text.strip()
        while text:
            end = min(limit, len(text))
            if end < len(text):
                cut = max(text.rfind(mark, 0, end) for mark in (". ", "? ", "! ", "。", "；"))
                if cut < limit // 2:
                    cut = text.rfind(" ", 0, end)
                if cut > 0:
                    end = cut + 1
            part, text = text[:end].strip(), text[end:].lstrip()
            if batch and (size + len(part) > limit or len(batch) >= 8):
                yield batch
                batch, size = [], 0
            batch.append(part)
            size += len(part)
    if batch:
        yield batch


class TranslationPanel(QFrame):
    dismissed = Signal()
    retry = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("browserTranslationPanel")
        self.setMinimumWidth(268)
        self._blocks = []
        self.headings = set()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 10, 10)
        head = QHBoxLayout()
        self.title = QLabel("网页翻译")
        self.title.setObjectName("browserTranslationTitle")
        head.addWidget(self.title)
        head.addStretch()
        self.compare = QPushButton("对照")
        self.compare.setToolTip("逐段显示原文和译文")
        self.compare.setCheckable(True)
        self.compare.toggled.connect(self._redraw)
        self.copy = QPushButton("复制")
        self.copy.setToolTip("复制全部译文")
        self.copy.clicked.connect(self._copy)
        self.close_button = QPushButton("关闭")
        self.close_button.setToolTip("关闭翻译并恢复原文 (Esc)")
        self.close_button.clicked.connect(self.dismissed.emit)
        for button in (self.compare, self.copy, self.close_button):
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            head.addWidget(button)
        layout.addLayout(head)
        self.text = QTextEdit(self)
        self.text.setReadOnly(True)
        self.text.setObjectName("browserTranslationText")
        self.text.setFrameShape(QFrame.Shape.NoFrame)
        self.text.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(self.text, 1)
        foot = QHBoxLayout()
        self.status = QLabel()
        self.status.setObjectName("browserTranslationStatus")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        foot.addWidget(self.status, 1)
        self.retry_button = QPushButton("重试")
        self.retry_button.clicked.connect(self.retry.emit)
        foot.addWidget(self.retry_button)
        layout.addLayout(foot)
        self.hide()

    def begin(self, title, status):
        self.title.setText(title)
        self.copy.setText("复制")
        self.text.clear()
        self._blocks.clear()
        self.headings.clear()
        self.copy.setEnabled(False)
        self.compare.setEnabled(False)
        self.retry_button.hide()
        self.status.setText(status)
        self.show()

    def append_blocks(self, blocks):
        self.copy.setText("复制")
        for block in blocks:
            self._blocks.append(block)
            self._append(block)
        self.copy.setEnabled(bool(self._blocks))
        self.compare.setEnabled(bool(self._blocks))

    def _append(self, block):
        cursor = QTextCursor(self.text.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if not self.text.document().isEmpty():
            cursor.insertBlock()
        if self.compare.isChecked():
            cursor.insertHtml('<p style="font-size:13px;line-height:140%;margin:0 0 4px">' +
                              escape(block["source"]).replace("\n", "<br>") + '</p>')
            cursor.insertBlock()
        font = "font-size:16px;font-weight:600" if block["source"] in self.headings else "font-size:15px;font-weight:400"
        cursor.insertHtml(f'<p style="{font};line-height:145%;margin:0 0 14px">' +
                          escape(block["translation"]).replace("\n", "<br>") + '</p>')

    def _redraw(self):
        bar = self.text.verticalScrollBar()
        position = bar.value() / max(1, bar.maximum())
        self.text.clear()
        for block in self._blocks:
            self._append(block)
        bar.setValue(round(position * bar.maximum()))

    def _copy(self):
        QApplication.clipboard().setText("\n\n".join(b["translation"] for b in self._blocks))
        self.copy.setText("已复制")
