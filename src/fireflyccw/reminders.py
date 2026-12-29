"""Local desktop reminders. Keep each occurrence on disk until acknowledged."""

from __future__ import annotations

import json
from concurrent.futures import Future
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

from langchain_core.tools import tool
from PySide6.QtCore import QCoreApplication, QDateTime, QIODevice, QSaveFile, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDateTimeEdit, QDialog, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QTextBrowser,
    QVBoxLayout, QWidget,
)

REPEAT_LABELS = {
    "once": "单次",
    "daily": "每天",
    "weekdays": "工作日",
    "weekly": "每周",
}
_REPEAT_ORDER = ("once", "daily", "weekdays", "weekly")


@dataclass(frozen=True)
class Reminder:
    message: str
    due: datetime
    daily: bool = False
    repeat: str = "once"
    enabled: bool = True

    def __post_init__(self):
        repeat = self.repeat if self.repeat in REPEAT_LABELS else "once"
        if repeat == "once" and self.daily:
            repeat = "daily"
        object.__setattr__(self, "repeat", repeat)
        object.__setattr__(self, "daily", repeat == "daily")
        object.__setattr__(self, "enabled", bool(self.enabled))

    @property
    def is_recurring(self) -> bool:
        return self.repeat != "once"

    def next_due(self, now: datetime) -> datetime:
        target_time = self.due.time()
        if self.repeat == "daily":
            candidate = datetime.combine(now.date(), target_time)
            return candidate if candidate > now else candidate + timedelta(days=1)
        if self.repeat == "weekdays":
            candidate = datetime.combine(now.date(), target_time)
            if candidate <= now:
                candidate += timedelta(days=1)
            while candidate.weekday() >= 5:
                candidate += timedelta(days=1)
            return candidate
        if self.repeat == "weekly":
            days_ahead = (self.due.weekday() - now.weekday()) % 7
            candidate = datetime.combine(now.date() + timedelta(days=days_ahead), target_time)
            if candidate <= now:
                candidate += timedelta(days=7)
            return candidate
        return self.due


def _load(path: Path) -> list[Reminder]:
    if not path.exists():
        return []
    items = []
    for row in json.loads(path.read_text(encoding="utf-8")):
        message = row["message"]
        due = datetime.fromisoformat(row["due"])
        daily = row.get("daily", False)
        repeat = row.get("repeat", "daily" if daily else "once")
        enabled = row.get("enabled", True)
        if (
            not isinstance(message, str)
            or not message.strip()
            or due.tzinfo
            or not isinstance(daily, bool)
            or not isinstance(enabled, bool)
            or repeat not in REPEAT_LABELS
        ):
            raise ValueError("Invalid reminder")
        items.append(Reminder(message.strip(), due, daily=daily, repeat=repeat, enabled=enabled))
    return sorted(items, key=lambda item: (not item.enabled, item.due))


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


def _format_countdown(item: Reminder, now: datetime) -> str:
    if not item.enabled:
        return "已暂停"
    delta = (item.due - now).total_seconds()
    if delta <= 0:
        return "已到点"
    minutes = int((delta + 59) // 60)
    if minutes <= 1:
        return "即将到达"
    if minutes < 60:
        return f"{minutes} 分钟后"
    hours, rem_min = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} 小时 {rem_min} 分后" if rem_min else f"{hours} 小时后"
    days = (item.due.date() - now.date()).days
    if days == 1:
        return f"明天 {item.due:%H:%M}"
    return f"{days} 天后"


class _NoticeWidget(QWidget):
    """Floating reminder toast that never terminates the host application on close."""

    def __init__(self, owner: "ReminderDialog"):
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self._owner = owner
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)

    def closeEvent(self, event):
        if self._owner._closed or QCoreApplication.closingDown():
            event.accept()
            return
        self.hide()
        event.ignore()


class ReminderDialog(QDialog):
    _add_requested = Signal(object, object, object)

    def __init__(self, root: Path, desktop=None, preferences=None):
        super().__init__()
        self.desktop = desktop
        self.preferences = preferences
        self._announced: set[Reminder] = set()
        self._closed = False
        self._editing_index: int | None = None
        self.shown_count = 0
        self._due_indices: list[int] = []
        self._add_requested.connect(self._add_from_chat)
        self.path = root / "reminders.json"

        # Critical: never let closing the reminder dialog quit the entire desktop app.
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setWindowTitle("任务提醒 · FireFlyCCW")
        self.setMinimumSize(490, 460)
        self.resize(540, 530)

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(20, 18, 20, 18)
        root_layout.setSpacing(12)

        # Header
        header = QHBoxLayout()
        header.setSpacing(8)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        self.title_label = QLabel("任务提醒")
        self.title_label.setObjectName("reminderTitle")
        self.subtitle_label = QLabel("到点时流萤会弹出桌面提醒卡片并轻声提示你")
        self.subtitle_label.setObjectName("reminderSubtitle")
        title_box.addWidget(self.title_label)
        title_box.addWidget(self.subtitle_label)
        header.addLayout(title_box, 1)
        self.count_badge = QLabel("0 项待提醒")
        self.count_badge.setObjectName("reminderCountBadge")
        header.addWidget(self.count_badge, 0, Qt.AlignmentFlag.AlignTop)
        root_layout.addLayout(header)

        # Composer card
        self.composer_card = QFrame()
        self.composer_card.setObjectName("reminderCard")
        composer_layout = QVBoxLayout(self.composer_card)
        composer_layout.setContentsMargins(14, 14, 14, 14)
        composer_layout.setSpacing(10)

        self.message = QLineEdit()
        self.message.setObjectName("reminderInput")
        self.message.setMaxLength(120)
        self.message.setPlaceholderText("提醒我做什么？例如：提交周报、起身喝水、参加例会")
        self.message.setAccessibleName("提醒内容")
        self.message.returnPressed.connect(self._add)
        composer_layout.addWidget(self.message)

        # Quick time preset chips
        presets_row = QHBoxLayout()
        presets_row.setSpacing(6)
        preset_specs = (
            ("+5分钟", lambda now: now + timedelta(minutes=5)),
            ("+15分钟", lambda now: now + timedelta(minutes=15)),
            ("+30分钟", lambda now: now + timedelta(minutes=30)),
            ("+1小时", lambda now: now + timedelta(hours=1)),
            ("今晚 20:00", self._preset_tonight),
            ("明早 09:00", self._preset_tomorrow_morning),
        )
        self.preset_buttons: list[QPushButton] = []
        for label, compute in preset_specs:
            chip = QPushButton(label)
            chip.setObjectName("reminderChip")
            chip.setAutoDefault(False)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(lambda _checked=False, fn=compute: self._apply_preset(fn))
            presets_row.addWidget(chip)
            self.preset_buttons.append(chip)
        presets_row.addStretch()
        composer_layout.addLayout(presets_row)

        # Datetime + repeat + add/save row
        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.when = QDateTimeEdit()
        self.when.setObjectName("reminderDateTime")
        self.when.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.when.setCalendarPopup(True)
        self.when.setAccessibleName("首次提醒时间")
        self.when.setDateTime(QDateTime.currentDateTime().addSecs(600))

        self.repeat_combo = QComboBox()
        self.repeat_combo.setObjectName("reminderRepeat")
        self.repeat_combo.setAccessibleName("重复频率")
        for key in _REPEAT_ORDER:
            self.repeat_combo.addItem(REPEAT_LABELS[key], key)
        self.repeat_combo.currentIndexChanged.connect(self._sync_daily_from_combo)

        # Hidden compatibility checkbox kept synced with repeat_combo == "daily"
        self.daily = QCheckBox("每天重复")
        self.daily.setVisible(False)
        self.daily.toggled.connect(self._sync_combo_from_daily)

        self.add = QPushButton("添加提醒")
        self.add.setObjectName("reminderPrimary")
        self.add.setDefault(True)
        self.add.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add.clicked.connect(self._add)

        self.cancel_edit_btn = QPushButton("取消编辑")
        self.cancel_edit_btn.setObjectName("reminderSecondary")
        self.cancel_edit_btn.setAutoDefault(False)
        self.cancel_edit_btn.setVisible(False)
        self.cancel_edit_btn.clicked.connect(self._exit_edit_mode)

        controls.addWidget(self.when, 1)
        controls.addWidget(self.repeat_combo)
        controls.addWidget(self.cancel_edit_btn)
        controls.addWidget(self.add)
        composer_layout.addLayout(controls)
        root_layout.addWidget(self.composer_card)

        self.hint = QLabel()
        self.hint.setObjectName("reminderHint")
        self.hint.setWordWrap(True)
        root_layout.addWidget(self.hint)

        # Task list
        self.tasks = QListWidget()
        self.tasks.setObjectName("reminderList")
        self.tasks.setAccessibleName("待提醒任务")
        self.tasks.setWordWrap(True)
        self.tasks.setSpacing(6)
        self.tasks.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tasks.currentRowChanged.connect(self._update_selection_controls)
        self.tasks.itemDoubleClicked.connect(lambda _item: self._start_edit())
        root_layout.addWidget(self.tasks, 1)

        # Footer action bar
        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.edit_btn = QPushButton("编辑")
        self.edit_btn.setObjectName("reminderSecondary")
        self.edit_btn.setEnabled(False)
        self.edit_btn.setAutoDefault(False)
        self.edit_btn.clicked.connect(self._start_edit)

        self.toggle_btn = QPushButton("暂停")
        self.toggle_btn.setObjectName("reminderSecondary")
        self.toggle_btn.setEnabled(False)
        self.toggle_btn.setAutoDefault(False)
        self.toggle_btn.clicked.connect(self._toggle_selected)

        self.snooze_item_btn = QPushButton("延后 10 分")
        self.snooze_item_btn.setObjectName("reminderSecondary")
        self.snooze_item_btn.setEnabled(False)
        self.snooze_item_btn.setAutoDefault(False)
        self.snooze_item_btn.clicked.connect(lambda: self._snooze_selected(10))

        self.cancel = QPushButton("删除选中")
        self.cancel.setObjectName("reminderDanger")
        self.cancel.setEnabled(False)
        self.cancel.setAutoDefault(False)
        self.cancel.clicked.connect(self._cancel)

        self.close_btn = QPushButton("关闭")
        self.close_btn.setObjectName("reminderSecondary")
        self.close_btn.setAutoDefault(False)
        self.close_btn.clicked.connect(self.hide)

        footer.addWidget(self.edit_btn)
        footer.addWidget(self.toggle_btn)
        footer.addWidget(self.snooze_item_btn)
        footer.addWidget(self.cancel)
        footer.addStretch()
        footer.addWidget(self.close_btn)
        root_layout.addLayout(footer)

        self._build_notice()
        self.apply_theme(preferences.current() if preferences is not None and hasattr(preferences, "current") else None)

        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._check)

        # Keep relative countdown labels fresh while the dialog is open.
        self._ui_refresh_timer = QTimer(self)
        self._ui_refresh_timer.setInterval(30_000)
        self._ui_refresh_timer.timeout.connect(self._refresh_list_labels)

        try:
            self.items = _load(self.path)
        except (OSError, ValueError, TypeError, KeyError):
            self.items = []
            self.hint.setText("无法读取 reminders.json，请检查文件后重启。")
            self.add.setEnabled(False)
        else:
            self._refresh(starting=True)

    @staticmethod
    def _preset_tonight(now: datetime) -> datetime:
        target = datetime.combine(now.date(), datetime.strptime("20:00", "%H:%M").time())
        return target if target > now else target + timedelta(days=1)

    @staticmethod
    def _preset_tomorrow_morning(now: datetime) -> datetime:
        return datetime.combine(now.date() + timedelta(days=1), datetime.strptime("09:00", "%H:%M").time())

    def _apply_preset(self, compute):
        target = compute(datetime.now()).replace(second=0, microsecond=0)
        self.when.setDateTime(QDateTime(
            target.year, target.month, target.day, target.hour, target.minute, 0
        ))
        self.message.setFocus()

    def _sync_daily_from_combo(self):
        is_daily = self.repeat_combo.currentData() == "daily"
        if self.daily.isChecked() != is_daily:
            self.daily.blockSignals(True)
            self.daily.setChecked(is_daily)
            self.daily.blockSignals(False)

    def _sync_combo_from_daily(self, checked: bool):
        target = "daily" if checked else ("once" if self.repeat_combo.currentData() == "daily" else self.repeat_combo.currentData())
        idx = self.repeat_combo.findData(target)
        if idx >= 0 and idx != self.repeat_combo.currentIndex():
            self.repeat_combo.blockSignals(True)
            self.repeat_combo.setCurrentIndex(idx)
            self.repeat_combo.blockSignals(False)

    def apply_theme(self, prefs: dict | None = None):
        prefs = prefs if isinstance(prefs, dict) else {}
        dark = prefs.get("theme", "dark") != "light"
        try:
            from fireflyccw.preferences import _active_palette
            palette = _active_palette(prefs)
            accent = palette.get("accent") or ("#6ee7c8" if dark else "#1b8a72")
        except Exception:
            accent = "#6ee7c8" if dark else "#1b8a72"

        if dark:
            bg = "#0f1520"
            card = "#162030"
            surface = "#1b2738"
            border = "#28394f"
            ink = "#eef6fa"
            muted = "#8fa3b8"
            chip_bg = "#1a283a"
            chip_hover = "#23364e"
            selected_bg = "#1e3645"
            danger = "#f87171"
            primary_ink = "#081c1a"
            toast_bg = "#121d2b"
            toast_border = "#2d4b5e"
        else:
            bg = "#f7f8fa"
            card = "#ffffff"
            surface = "#f1f4f8"
            border = "#dce3ec"
            ink = "#16202a"
            muted = "#5e6e80"
            chip_bg = "#eef2f7"
            chip_hover = "#e2eaf3"
            selected_bg = "#e4f5f0"
            danger = "#dc2626"
            primary_ink = "#ffffff"
            toast_bg = "#ffffff"
            toast_border = "#cbd8e6"

        self.setStyleSheet(f"""
            QDialog {{
                background: {bg};
                color: {ink};
            }}
            #reminderTitle {{
                color: {ink};
                font-size: 18px;
                font-weight: 700;
            }}
            #reminderSubtitle {{
                color: {muted};
                font-size: 12px;
            }}
            #reminderCountBadge {{
                color: {accent};
                background: {chip_bg};
                border: 1px solid {border};
                border-radius: 11px;
                padding: 4px 10px;
                font-size: 12px;
                font-weight: 600;
            }}
            #reminderCard {{
                background: {card};
                border: 1px solid {border};
                border-radius: 12px;
            }}
            #reminderInput, #reminderDateTime, #reminderRepeat {{
                min-height: 32px;
                padding: 2px 10px;
                border: 1px solid {border};
                border-radius: 8px;
                background: {surface};
                color: {ink};
                font-size: 13px;
            }}
            #reminderInput:focus, #reminderDateTime:focus, #reminderRepeat:focus {{
                border-color: {accent};
            }}
            #reminderChip {{
                min-height: 24px;
                padding: 2px 9px;
                border: 1px solid {border};
                border-radius: 12px;
                background: {chip_bg};
                color: {muted};
                font-size: 11px;
            }}
            #reminderChip:hover {{
                background: {chip_hover};
                color: {ink};
                border-color: {accent};
            }}
            #reminderPrimary {{
                min-height: 32px;
                padding: 0 16px;
                border: none;
                border-radius: 8px;
                background: {accent};
                color: {primary_ink};
                font-size: 13px;
                font-weight: 650;
            }}
            #reminderPrimary:hover:enabled {{
                opacity: 0.92;
            }}
            #reminderPrimary:disabled {{
                opacity: 0.45;
            }}
            #reminderSecondary {{
                min-height: 30px;
                padding: 0 12px;
                border: 1px solid {border};
                border-radius: 8px;
                background: {card};
                color: {ink};
                font-size: 12px;
            }}
            #reminderSecondary:hover:enabled {{
                border-color: {accent};
                background: {chip_bg};
            }}
            #reminderSecondary:disabled {{
                color: {muted};
                opacity: 0.48;
            }}
            #reminderDanger {{
                min-height: 30px;
                padding: 0 12px;
                border: 1px solid {border};
                border-radius: 8px;
                background: {card};
                color: {danger};
                font-size: 12px;
            }}
            #reminderDanger:hover:enabled {{
                border-color: {danger};
                background: {chip_bg};
            }}
            #reminderDanger:disabled {{
                color: {muted};
                opacity: 0.48;
            }}
            #reminderHint {{
                color: {muted};
                font-size: 12px;
            }}
            #reminderList {{
                background: {card};
                border: 1px solid {border};
                border-radius: 12px;
                padding: 6px;
                color: {ink};
                outline: none;
            }}
            #reminderList::item {{
                background: {surface};
                border: 1px solid transparent;
                border-radius: 9px;
                padding: 10px 12px;
                color: {ink};
            }}
            #reminderList::item:hover {{
                border-color: {border};
            }}
            #reminderList::item:selected {{
                background: {selected_bg};
                border-color: {accent};
                color: {ink};
            }}
        """)

        if hasattr(self, "notice"):
            self.notice.setStyleSheet(f"""
                #reminderNoticeCard {{
                    background: {toast_bg};
                    border: 1px solid {toast_border};
                    border-radius: 14px;
                }}
                #noticeHeading {{
                    color: {accent};
                    font-size: 13px;
                    font-weight: 700;
                }}
                #noticeBody {{
                    color: {ink};
                    background: transparent;
                    border: none;
                    font-size: 15px;
                }}
                #noticeSnooze, #noticeManage {{
                    color: {muted};
                    background: {chip_bg};
                    border: 1px solid {border};
                    border-radius: 7px;
                    padding: 5px 10px;
                    font-size: 12px;
                }}
                #noticeSnooze:hover, #noticeManage:hover {{
                    color: {ink};
                    border-color: {accent};
                }}
                #noticeAck {{
                    color: {primary_ink};
                    background: {accent};
                    border: none;
                    border-radius: 7px;
                    padding: 5px 14px;
                    font-size: 12px;
                    font-weight: 650;
                }}
            """)

    def chat_tool(self, cancel_event):
        # Start countdowns at the first tool call, even after a slow model response.
        starts = {}

        @tool
        def add_reminder(
            message: str,
            at: str = "",
            after_seconds: int = 0,
            daily: bool = False,
            repeat: str = "",
        ) -> dict:
            """为用户添加本地桌面提醒。message 是到点显示的任务内容，最多120字。
            指定时间用 at（本地 YYYY-MM-DD HH:MM，未指定日期用 HH:MM 表示下一次该时刻）；
            倒计时只传 after_seconds（如十分钟传600），两种方式不能同时用。
            重复频率可用 repeat（once/daily/weekdays/weekly）或 daily=true。
            """
            message = message.strip()
            effective_repeat = (repeat or "").strip().lower()
            if not effective_repeat:
                effective_repeat = "daily" if daily else "once"
            if effective_repeat not in REPEAT_LABELS:
                return {"ok": False, "error": "重复频率仅支持 once、daily、weekdays、weekly。"}
            try:
                start = starts.setdefault((message, at, after_seconds, effective_repeat), datetime.now())
                due = _chat_due(at, after_seconds, start)
            except (ValueError, OverflowError) as exc:
                return {"ok": False, "error": str(exc)}
            result = Future()
            self._add_requested.emit(
                Reminder(message, due, daily=(effective_repeat == "daily"), repeat=effective_repeat),
                cancel_event,
                result,
            )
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
            result.set_result({
                "ok": True,
                "message": item.message,
                "due": item.due.isoformat(sep=" ", timespec="seconds"),
                "daily": item.daily,
                "repeat": item.repeat,
            })

    def _build_notice(self):
        # Independent from the dialog and speech bubbles, including when chat is hidden.
        self.notice = _NoticeWidget(self)
        self.notice.setFixedWidth(360)
        self.notice.setWindowTitle("FireFlyCCW 任务提醒")
        self.notice.setObjectName("reminderNotice")

        outer = QVBoxLayout(self.notice)
        outer.setContentsMargins(0, 0, 0, 0)
        self.notice_card = QFrame()
        self.notice_card.setObjectName("reminderNoticeCard")
        outer.addWidget(self.notice_card)

        layout = QVBoxLayout(self.notice_card)
        layout.setContentsMargins(18, 15, 18, 15)
        layout.setSpacing(12)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.heading = QLabel()
        self.heading.setObjectName("noticeHeading")
        self.manage_btn = QPushButton("管理")
        self.manage_btn.setObjectName("noticeManage")
        self.manage_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.manage_btn.clicked.connect(self.reveal)
        top.addWidget(self.heading, 1)
        top.addWidget(self.manage_btn)
        layout.addLayout(top)

        self.body = QTextBrowser()
        self.body.setObjectName("noticeBody")
        self.body.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body.document().setDocumentMargin(0)
        layout.addWidget(self.body)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.snooze_5_btn = QPushButton("+5分钟")
        self.snooze_5_btn.setObjectName("noticeSnooze")
        self.snooze_5_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.snooze_5_btn.clicked.connect(lambda: self._snooze_due(5))

        self.snooze_15_btn = QPushButton("+15分钟")
        self.snooze_15_btn.setObjectName("noticeSnooze")
        self.snooze_15_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.snooze_15_btn.clicked.connect(lambda: self._snooze_due(15))

        self.ack_btn = QPushButton("知道了")
        self.ack_btn.setObjectName("noticeAck")
        self.ack_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ack_btn.clicked.connect(self._acknowledge)

        actions.addWidget(self.snooze_5_btn)
        actions.addWidget(self.snooze_15_btn)
        actions.addStretch()
        actions.addWidget(self.ack_btn)
        layout.addLayout(actions)

    def reveal(self):
        if self._editing_index is None and not self.isVisible() and self.when.dateTime() <= QDateTime.currentDateTime():
            self.when.setDateTime(QDateTime.currentDateTime().addSecs(600))
        self._refresh_list_labels()
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self.message.setFocus()
        if not self._ui_refresh_timer.isActive():
            self._ui_refresh_timer.start()

    def hideEvent(self, event):
        self._ui_refresh_timer.stop()
        super().hideEvent(event)

    def closeEvent(self, event):
        if self._closed or QCoreApplication.closingDown():
            event.accept()
            return
        self._exit_edit_mode()
        self.hide()
        event.ignore()

    def reject(self):
        if self._closed or QCoreApplication.closingDown():
            super().reject()
            return
        self._exit_edit_mode()
        self.hide()

    def _update_selection_controls(self, index: int):
        valid = 0 <= index < len(self.items)
        self.cancel.setEnabled(valid)
        self.edit_btn.setEnabled(valid)
        self.toggle_btn.setEnabled(valid)
        self.snooze_item_btn.setEnabled(valid)
        if valid:
            item = self.items[index]
            self.toggle_btn.setText("暂停" if item.enabled else "启用")
        else:
            self.toggle_btn.setText("暂停")

    def _start_edit(self):
        index = self.tasks.currentRow()
        if not (0 <= index < len(self.items)):
            return
        item = self.items[index]
        self._editing_index = index
        self.message.setText(item.message)
        self.when.setDateTime(QDateTime(
            item.due.year, item.due.month, item.due.day,
            item.due.hour, item.due.minute, item.due.second,
        ))
        repeat_idx = self.repeat_combo.findData(item.repeat)
        if repeat_idx >= 0:
            self.repeat_combo.setCurrentIndex(repeat_idx)
        self.add.setText("保存修改")
        self.cancel_edit_btn.setVisible(True)
        self.hint.setText("正在编辑选中的提醒，修改后点击「保存修改」。")
        self.message.setFocus()
        self.message.selectAll()

    def _exit_edit_mode(self):
        if self._editing_index is None:
            return
        self._editing_index = None
        self.message.clear()
        self.add.setText("添加提醒")
        self.cancel_edit_btn.setVisible(False)
        self._update_hint()

    def _add(self):
        message = self.message.text().strip()
        due = self.when.dateTime().toPython().replace(second=0, microsecond=0)
        repeat = str(self.repeat_combo.currentData() or "once")
        try:
            if self._editing_index is not None and 0 <= self._editing_index < len(self.items):
                original = self.items[self._editing_index]
                updated = Reminder(message, due, daily=(repeat == "daily"), repeat=repeat, enabled=original.enabled)
                if not updated.message or len(updated.message) > 120:
                    raise ValueError("请填写 1 到 120 字的提醒内容。")
                if updated.enabled and updated.due <= datetime.now():
                    raise ValueError("请选择将来的提醒时间。")
                next_items = [*self.items[:self._editing_index], updated, *self.items[self._editing_index + 1:]]
                if not self._save(next_items):
                    raise ValueError(self.hint.text())
                self._exit_edit_mode()
                return
            self._insert(Reminder(message, due, daily=(repeat == "daily"), repeat=repeat, enabled=True))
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
        if item.enabled and item.due <= datetime.now():
            raise ValueError("请选择将来的提醒时间。")
        if item not in self.items and not self._save([*self.items, item]):
            raise ValueError(self.hint.text())

    def _toggle_selected(self):
        index = self.tasks.currentRow()
        if not (0 <= index < len(self.items)):
            return
        item = self.items[index]
        now = datetime.now()
        new_enabled = not item.enabled
        new_due = item.due
        if new_enabled and new_due <= now:
            new_due = item.next_due(now) if item.is_recurring else (now + timedelta(minutes=10)).replace(second=0, microsecond=0)
        updated = replace(item, enabled=new_enabled, due=new_due)
        self._announced.discard(item)
        if self._editing_index == index:
            self._exit_edit_mode()
        self._save([*self.items[:index], updated, *self.items[index + 1:]])

    def _snooze_selected(self, minutes: int):
        index = self.tasks.currentRow()
        if not (0 <= index < len(self.items)):
            return
        item = self.items[index]
        base = max(datetime.now(), item.due)
        updated = replace(item, due=(base + timedelta(minutes=minutes)).replace(second=0, microsecond=0), enabled=True)
        self._announced.discard(item)
        if self._editing_index == index:
            self._exit_edit_mode()
        self._save([*self.items[:index], updated, *self.items[index + 1:]])

    def _snooze_due(self, minutes: int):
        if not self._due_indices:
            return
        now = datetime.now()
        target_due = (now + timedelta(minutes=minutes)).replace(second=0, microsecond=0)
        due_set = set(self._due_indices)
        next_items = []
        for idx, item in enumerate(self.items):
            if idx in due_set:
                self._announced.discard(item)
                next_items.append(replace(item, due=target_due))
            else:
                next_items.append(item)
        if not self._save(next_items):
            self.heading.setText("延后保存失败，请检查磁盘后重试")

    def _cancel(self):
        index = self.tasks.currentRow()
        if 0 <= index < len(self.items):
            if self._editing_index == index:
                self._exit_edit_mode()
            self._announced.discard(self.items[index])
            self._save(self.items[:index] + self.items[index + 1:])

    def _acknowledge(self):
        now = datetime.now()
        due_set = set(self._due_indices)
        remaining = []
        for idx, item in enumerate(self.items):
            if idx not in due_set:
                remaining.append(item)
            elif item.is_recurring:
                remaining.append(replace(item, due=item.next_due(now)))
        if not self._save(remaining):
            self.heading.setText("保存失败，请检查磁盘后重试")

    def _save(self, items: list[Reminder]) -> bool:
        items.sort(key=lambda item: (not item.enabled, item.due))
        data = json.dumps([
            dict(
                message=item.message,
                due=item.due.isoformat(),
                daily=item.daily,
                repeat=item.repeat,
                enabled=item.enabled,
            )
            for item in items
        ], ensure_ascii=False).encode("utf-8")
        output = QSaveFile(str(self.path))
        if (
            not output.open(QIODevice.OpenModeFlag.WriteOnly)
            or output.write(data) != len(data)
            or not output.commit()
        ):
            self.hint.setText("提醒未保存，请检查数据目录的写入权限和磁盘空间。")
            return False
        self.items = items
        self._refresh()
        return True

    def _update_hint(self):
        active = sum(1 for item in self.items if item.enabled)
        paused = len(self.items) - active
        badge = f"{active} 项待提醒" if not paused else f"{active} 项待提醒 · {paused} 项已暂停"
        self.count_badge.setText(badge)
        if self._editing_index is not None:
            return
        if not self.items:
            self.hint.setText("还没有提醒。点上方快捷时间即可添加，或在聊天里说“十分钟后提醒我喝水”。")
        else:
            self.hint.setText(
                f"待提醒 {active} 项" + (f"（已暂停 {paused} 项）" if paused else "")
                + "。双击条目可编辑，也可以在聊天里直接让流萤创建。"
            )

    def _refresh_list_labels(self):
        selected_row = self.tasks.currentRow()
        now = datetime.now()
        self.tasks.blockSignals(True)
        self.tasks.clear()
        for item in self.items:
            frequency = REPEAT_LABELS.get(item.repeat, "单次")
            stamp = item.due.strftime("%Y-%m-%d %H:%M:%S" if item.due.second else "%Y-%m-%d %H:%M")
            countdown = _format_countdown(item, now)
            prefix = "⏸ " if not item.enabled else ("🔔 " if item.due <= now else "⏰ ")
            row = QListWidgetItem(f"{prefix}{stamp}  ·  {frequency}  ·  {countdown}\n{item.message}")
            row.setToolTip(f"{stamp}（{frequency}）\n{item.message}")
            self.tasks.addItem(row)
        if 0 <= selected_row < self.tasks.count():
            self.tasks.setCurrentRow(selected_row)
        self.tasks.blockSignals(False)
        self._update_selection_controls(self.tasks.currentRow())
        self._update_hint()

    def _refresh(self, *, starting=False):
        self._refresh_list_labels()
        if starting and self.desktop is not None and self.items:
            # Wait for the conversation window and voice controller to attach to the pet.
            self.timer.start(0)
        else:
            self._check()

    def _check(self):
        self.timer.stop()
        now = datetime.now()
        due_indices: list[int] = []
        next_delay: float | None = None
        for idx, item in enumerate(self.items):
            if not item.enabled:
                continue
            if item.due > now:
                delay = (item.due - now).total_seconds()
                if next_delay is None or delay < next_delay:
                    next_delay = delay
                continue
            due_indices.append(idx)
        if next_delay is not None:
            # Recheck wall time after sleep or a system clock change.
            self.timer.start(min(30_000, max(1, int(next_delay * 1000))))

        due = [self.items[idx] for idx in due_indices]
        self._due_indices = due_indices
        self.shown_count = len(due_indices)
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
        if not due:
            self.notice.hide()
            return
        count = len(due)
        self.heading.setText(
            f"流萤 · 任务提醒    {due[0].due:%m-%d %H:%M}" if count == 1
            else f"流萤 · {count} 项任务提醒"
        )
        self.ack_btn.setText("知道了" if count == 1 else "全部确认")
        text = due[0].message if count == 1 else "\n\n".join(
            f"{item.due:%m-%d %H:%M}  {item.message}" for item in due
        )
        if self.notice.isVisible() and self.body.toPlainText() == text:
            return
        self.body.ensurePolished()
        self.body.setPlainText(text)
        self.body.document().setTextWidth(self.notice.width() - 44)
        self.body.setFixedHeight(min(220, int(self.body.document().size().height()) + 8))
        self.notice.adjustSize()
        screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
        if screen is not None:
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
        self._ui_refresh_timer.stop()
        self.notice.close()
        self.close()
