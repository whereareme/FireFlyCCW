"""Local desktop reminders. Keep each occurrence on disk until acknowledged."""

import json
from concurrent.futures import Future
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

from langchain_core.tools import tool
from PySide6.QtCore import QDateTime, QIODevice, QSaveFile, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDateTimeEdit, QDialog, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QPushButton, QTextBrowser, QVBoxLayout, QWidget,
)


@dataclass(frozen=True)
class Reminder:
    message: str
    due: datetime
    daily: bool

    def next_due(self, now: datetime) -> datetime:
        today = datetime.combine(now.date(), self.due.time())
        return today if today > now else today + timedelta(days=1)


def _load(path: Path) -> list[Reminder]:
    if not path.exists():
        return []
    items = []
    for row in json.loads(path.read_text(encoding="utf-8")):
        message = row["message"]
        due = datetime.fromisoformat(row["due"])
        if not isinstance(message, str) or not message.strip() or due.tzinfo or not isinstance(row["daily"], bool):
            raise ValueError("Invalid reminder")
        items.append(Reminder(message, due, row["daily"]))
    return sorted(items, key=lambda item: item.due)


def _chat_due(at: str, after_seconds: int, now: datetime) -> datetime:
    at = at.strip()
    if bool(at) == bool(after_seconds) or after_seconds < 0:
        raise ValueError("请提供一个明确的提醒时间或正数倒计时。")
    if after_seconds:
        return now + timedelta(seconds=after_seconds)
    try:
        if " " not in at:
            due = datetime.combine(now.date(), datetime.strptime(at, "%H:%M").time())
            return due if due > now else due + timedelta(days=1)
        return datetime.strptime(at, "%Y-%m-%d %H:%M")
    except ValueError:
        raise ValueError("请用本地时间 YYYY-MM-DD HH:MM 或 HH:MM。") from None


class ReminderDialog(QDialog):
    _add_requested = Signal(object, object, object)

    def __init__(self, root: Path, desktop=None):
        super().__init__()
        self.desktop = desktop
        self._announced = set()
        self._closed = False
        self._add_requested.connect(self._add_from_chat)
        self.path = root / "reminders.json"
        self.setWindowTitle("任务提醒 · FireFlyCCW")
        self.resize(460, 380)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        self.message = QLineEdit()
        self.message.setMaxLength(120)
        self.message.setPlaceholderText("提醒我做什么？例如，提交周报")
        self.message.setAccessibleName("提醒内容")
        layout.addWidget(self.message)
        row = QHBoxLayout()
        self.when = QDateTimeEdit()
        self.when.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.when.setCalendarPopup(True)
        self.when.setAccessibleName("首次提醒时间")
        self.daily = QCheckBox("每天重复")
        self.add = QPushButton("添加提醒")
        self.add.setDefault(True)
        self.add.clicked.connect(self._add)
        row.addWidget(self.when, 1)
        row.addWidget(self.daily)
        row.addWidget(self.add)
        layout.addLayout(row)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.tasks = QListWidget()
        self.tasks.setAccessibleName("待提醒任务")
        self.tasks.setWordWrap(True)
        self.tasks.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(self.tasks)
        footer = QHBoxLayout()
        self.cancel = QPushButton("取消选中提醒")
        self.cancel.setEnabled(False)
        self.cancel.setAutoDefault(False)
        self.tasks.currentRowChanged.connect(lambda index: self.cancel.setEnabled(index >= 0))
        self.cancel.clicked.connect(self._cancel)
        footer.addWidget(self.cancel)
        footer.addStretch()
        close = QPushButton("关闭")
        close.setAutoDefault(False)
        close.clicked.connect(self.close)
        footer.addWidget(close)
        layout.addLayout(footer)
        self.setStyleSheet("""
            QLineEdit, QDateTimeEdit, QPushButton { min-height: 28px; padding: 0 6px; }
            QListWidget::item { padding: 8px; }
        """)
        self._build_notice()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._check)
        try:
            self.items = _load(self.path)
        except (OSError, ValueError, TypeError, KeyError):
            self.items = []
            self.hint.setText("无法读取 reminders.json，请检查文件后重启。")
            self.add.setEnabled(False)
        else:
            self._refresh(starting=True)

    def chat_tool(self, cancel_event):
        # Start countdowns at the first tool call, even after a slow model response.
        starts = {}

        @tool
        def add_reminder(message: str, at: str = "", after_seconds: int = 0, daily: bool = False) -> dict:
            """为用户添加本地桌面提醒。message 是到点显示的任务内容，最多120字。
            指定时间用 at（本地 YYYY-MM-DD HH:MM，未指定日期用 HH:MM 表示下一次该时刻）；
            倒计时只传 after_seconds（如十分钟传600），两种方式不能同时用。每日重复传 daily=true。
            """
            message = message.strip()
            try:
                start = starts.setdefault((message, at, after_seconds, daily), datetime.now())
                due = _chat_due(at, after_seconds, start)
            except (ValueError, OverflowError) as exc:
                return {"ok": False, "error": str(exc)}
            result = Future()
            self._add_requested.emit(Reminder(message, due, daily), cancel_event, result)
            try:
                return result.result(timeout=5)
            except TimeoutError:
                # A cancelled queued request must not create a reminder after reporting failure.
                if result.cancel():
                    return {"ok": False, "error": "桌面端未响应，未添加提醒。"}
                return result.result()

        add_reminder.handle_validation_error = "提醒参数无效，请检查时间和任务内容。"
        return add_reminder

    @Slot(object, object, object)
    def _add_from_chat(self, item, cancel_event, result):
        if not result.set_running_or_notify_cancel():
            return
        try:
            if self._closed or (cancel_event is not None and cancel_event.is_set()):
                result.set_result({"ok": False, "error": "请求已取消。"})
                return
            self._insert(item)
        except ValueError as exc:
            result.set_result({"ok": False, "error": str(exc)})
        except Exception as exc:
            result.set_exception(exc)
        else:
            result.set_result({"ok": True, "message": item.message,
                               "due": item.due.isoformat(sep=" ", timespec="seconds"), "daily": item.daily})

    def _build_notice(self):
        # Independent from the dialog and speech bubbles, including when chat is hidden.
        self.notice = QWidget(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                              | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.notice.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.notice.setFixedWidth(340)
        self.notice.setWindowTitle("FireFlyCCW 任务提醒")
        self.notice.setObjectName("reminderNotice")
        self.notice.setStyleSheet("""
            #reminderNotice { background: #15232f; border: 1px solid #365566; }
            QLabel { color: #9edbd3; font-size: 13px; }
            QTextBrowser { color: #f2fafc; background: transparent; border: none; font-size: 16px; }
            QPushButton { color: #102626; background: #86e1ce; border-radius: 6px; padding: 6px 14px; }
            QPushButton:hover { background: #aff4e5; }
        """)
        layout = QVBoxLayout(self.notice)
        layout.setContentsMargins(18, 15, 18, 15)
        layout.setSpacing(12)
        self.heading = QLabel()
        self.body = QTextBrowser()
        self.body.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body.document().setDocumentMargin(0)
        self.ack_btn = QPushButton("知道了")
        self.ack_btn.clicked.connect(self._acknowledge)
        layout.addWidget(self.heading)
        layout.addWidget(self.body)
        layout.addWidget(self.ack_btn, 0, Qt.AlignmentFlag.AlignRight)

    def reveal(self):
        if not self.isVisible() and self.when.dateTime() <= QDateTime.currentDateTime():
            self.when.setDateTime(QDateTime.currentDateTime().addSecs(600))
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self.message.setFocus()

    def _add(self):
        message = self.message.text().strip()
        due = self.when.dateTime().toPython().replace(second=0, microsecond=0)
        try:
            self._insert(Reminder(message, due, self.daily.isChecked()))
        except ValueError as exc:
            self.hint.setText(str(exc))
            (self.when if message else self.message).setFocus()
        else:
            self.message.clear()

    def _insert(self, item: Reminder):
        if not self.add.isEnabled():
            raise ValueError("提醒文件读取失败，请检查 reminders.json。")
        if not item.message or len(item.message) > 120:
            raise ValueError("请填写 1 到 120 字的提醒内容。")
        if item.due <= datetime.now():
            raise ValueError("请选择将来的提醒时间。")
        if item not in self.items and not self._save([*self.items, item]):
            raise ValueError(self.hint.text())

    def _cancel(self):
        index = self.tasks.currentRow()
        if index >= 0:
            self._save(self.items[:index] + self.items[index + 1:])

    def _acknowledge(self):
        now = datetime.now()
        remaining = self.items[self.shown_count:]
        for item in self.items[:self.shown_count]:
            if item.daily:
                remaining.append(replace(item, due=item.next_due(now)))
        if not self._save(remaining):
            self.heading.setText("保存失败，请检查磁盘后重试")

    def _save(self, items: list[Reminder]) -> bool:
        items.sort(key=lambda item: item.due)
        data = json.dumps([
            dict(message=item.message, due=item.due.isoformat(), daily=item.daily)
            for item in items
        ], ensure_ascii=False).encode("utf-8")
        output = QSaveFile(str(self.path))
        if (not output.open(QIODevice.OpenModeFlag.WriteOnly)
                or output.write(data) != len(data) or not output.commit()):
            self.hint.setText("提醒未保存，请检查数据目录的写入权限和磁盘空间。")
            return False
        self.items = items
        self._refresh()
        return True

    def _refresh(self, *, starting=False):
        self.tasks.clear()
        for item in self.items:
            frequency = "每天" if item.daily else "一次"
            stamp = item.due.strftime("%Y-%m-%d %H:%M:%S" if item.due.second else "%Y-%m-%d %H:%M")
            row = QListWidgetItem(f"{stamp}    {frequency}\n{item.message}")
            row.setToolTip(item.message)
            self.tasks.addItem(row)
        self.hint.setText(f"待提醒 {len(self.items)} 项。也可以在聊天里说“十分钟后提醒我喝水”。")
        if starting and self.desktop is not None and self.items:
            # Wait for the conversation window and voice controller to attach to the pet.
            self.timer.start(0)
        else:
            self._check()

    def _check(self):
        self.timer.stop()
        now = datetime.now()
        count = 0
        for item in self.items:
            if item.due > now:
                # Recheck wall time after sleep or a system clock change.
                delay = (item.due - now).total_seconds()
                self.timer.start(min(30_000, max(1, int(delay * 1000))))
                break
            count += 1
        due = self.items[:count]
        self._announced.intersection_update(due)
        pending = [item for item in due if item not in self._announced]
        present = getattr(self.desktop, "show_task_reminder", None)
        if pending and callable(present):
            if present([item.message for item in pending]):
                self._announced.update(pending)
            else:
                # Keep the notification visible while the user finishes a bubble reply.
                if not self.timer.isActive() or self.timer.remainingTime() > 1000:
                    self.timer.start(1000)
        if not count:
            self.notice.hide()
            return
        self.shown_count = count
        self.heading.setText(f"流萤 · 任务提醒    {self.items[0].due:%m-%d %H:%M}" if count == 1
                             else f"流萤 · {count} 项任务提醒")
        self.ack_btn.setText("知道了" if count == 1 else "全部确认")
        text = self.items[0].message if count == 1 else "\n\n".join(
            f"{item.due:%m-%d %H:%M}  {item.message}" for item in self.items[:count]
        )
        if self.notice.isVisible() and self.body.toPlainText() == text:
            return
        self.body.ensurePolished()
        self.body.setPlainText(text)
        self.body.document().setTextWidth(self.notice.width() - 40)
        self.body.setFixedHeight(min(220, int(self.body.document().size().height()) + 6))
        self.notice.adjustSize()
        screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        x = area.right() - self.notice.width() - 16
        y = area.bottom() - self.notice.height() - 16
        bubble = getattr(self.desktop, "speech_bubble", None)
        if bubble is not None and bubble.isVisible() and bubble.frameGeometry().intersects(
            self.notice.rect().translated(x, y)
        ):
            x = area.left() + 16
        self.notice.move(x, y)
        self.notice.show()

    def shutdown(self):
        self._closed = True
        self.desktop = None
        self.timer.stop()
        self.notice.close()
        self.close()
