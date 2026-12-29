"""Desktop-only movement for the Q-version renderer. All positions are Qt logical pixels."""

from __future__ import annotations

import math
import random
import sys
import time

from PySide6.QtCore import QObject, QPoint, QPointF, QRect, QTimer, Qt
from PySide6.QtGui import QCursor, QGuiApplication, QPainterPath


OUTFITS = {"default": "常服", "pajama": "猫耳睡衣", "jk": "制服", "maid": "女仆装",
           "winter": "冬装", "home": "居家服", "holiday": "节日装"}
HORIZONTAL = {"walkLeft", "walkRight", "runLeft", "runRight"}
VERTICAL = {"walkUp", "walkDown", "runUp", "runDown"}
STRIDES = HORIZONTAL | {"walkFront", "walkBack", "runFront", "runBack"}
ROUTES = ("walkDiagonal", "walkArc", "runWave", "runLoop", "chase")
TRAVEL = HORIZONTAL | VERTICAL | {"follow", *ROUTES}


DOCKS = {"perch", "peek", "lean", "taskbar", "edge"}

# The peek renderer clips the character at x=318 in its 560px canvas. The
# window centre is x=280, so placing the Qt window centre on a target edge
# leaves the clipping seam 38 canvas pixels on the wrong side. Keep this
# conversion with the docking calculation so DPI scaling and avatar resizing
# use the same logical-pixel units.
_CHIBI_PEEK_OFFSET = 38
_CHIBI_PEEK_HAND_Y = 256 + 51
_SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
                  "Windows.UI.Core.CoreWindow"}


def chibi_peek_seam_offset(width, height=None):
    """Unrounded distance from the centre, in Qt logical pixels."""
    if height is None:
        height = round(width * .7)  # Live2DWindow.set_width
    scale = min(width / 560, height / 468)
    return _CHIBI_PEEK_OFFSET * scale


def window_rect(handle):
    """Resolve a native frame without stealing focus or reading its contents."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes.wintypes import DWORD, RECT, HWND
    api = ctypes.windll.user32
    hwnd = HWND(handle)
    if not handle or not api.IsWindowVisible(hwnd) or api.IsIconic(hwnd):
        return None
    dwm = ctypes.windll.dwmapi.DwmGetWindowAttribute
    cloaked = DWORD()
    if not dwm(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) and cloaked.value != 0:
        return None
    raw = RECT()
    if dwm(hwnd, 9, ctypes.byref(raw), ctypes.sizeof(raw)):
        if not api.GetWindowRect(hwnd, ctypes.byref(raw)):
            return None
    return logical_rect(raw, QGuiApplication.screens())


def logical_rect(raw, screens):
    # Qt on Windows preserves native monitor origins but scales local offsets.
    # Pick the largest visible portion, including windows straddling monitors.
    frame = QRect(raw.left, raw.top, raw.right-raw.left, raw.bottom-raw.top)
    best = 0
    result = None
    for screen in screens:
        origin = screen.geometry().topLeft()
        ratio = screen.devicePixelRatio()
        visible = frame.intersected(QRect(origin, screen.size()*ratio))
        overlap = visible.width() * visible.height()
        if overlap > best:
            best = overlap
            # Win32 right/bottom are exclusive. Round both boundaries before
            # forming the size so adjoining windows share one logical edge.
            left = origin.x() + round((raw.left-origin.x()) / ratio)
            top = origin.y() + round((raw.top-origin.y()) / ratio)
            right = origin.x() + round((raw.right-origin.x()) / ratio)
            bottom = origin.y() + round((raw.bottom-origin.y()) / ratio)
            result = QRect(left, top, right-left, bottom-top)
    return result


def foreground():
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes.wintypes import HWND
    api = ctypes.windll.user32
    api.GetForegroundWindow.restype = HWND
    api.GetWindow.restype = HWND
    handle = api.GetForegroundWindow()
    own = {int(w.winId()) for w in QGuiApplication.topLevelWindows() if w.isVisible()}
    name = ctypes.create_unicode_buffer(256)
    for _ in range(40):
        if not handle:
            break
        hwnd = HWND(handle)
        if (handle not in own and not (api.GetWindowLongW(hwnd, -20) & 0x80)
                and api.GetClassNameW(hwnd, name, len(name)) and name.value
                and name.value not in _SHELL_CLASSES):
            rect = window_rect(handle)
            if rect and rect.width() >= 200 and rect.height() >= 160:
                return handle
        handle = api.GetWindow(HWND(handle), 2)
    return None


class ChibiLife(QObject):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.advance)
        self.mode = ""
        self._peek_flipped = False
        self.facing = ""
        self._placed_target = None
        self._previous_placed = None
        self.task = ""
        self.limit = owner.settings.value("chibi/limit", 1.0, type=float)
        if self.limit not in (0.15,0.35,1.0):
            self.limit = 1.0
        self.period = owner.settings.value("chibi/period", 90, type=int)
        if self.period not in (45,90,180):
            self.period = 90
        self.roam = owner.settings.value("chibi/roam", False, type=bool)
        self.auto_change = owner.settings.value("chibi/auto_change", False, type=bool)
        self.recent = []
        self.speaking = False
        self.clock = QTimer(self, interval=5000)
        self.clock.timeout.connect(self.routine)
        saved = owner.settings.value("chibi/outfit", "default")
        self.outfit = saved if saved in OUTFITS else "default"
        self.movement = owner.settings.value("chibi/movement", True, type=bool)
        self.quiet = owner.settings.value("chibi/quiet", False, type=bool)

        self.saved_outfit = self.outfit
        self.postpone()

    def postpone(self):
        self.due = time.monotonic() + self.period

    def routine(self, hour=None):
        pet = self.owner
        if not pet.ready or pet.form != "chibi" or not pet.isVisible() or pet.isMinimized():
            return
        if self.task or self.speaking or pet._is_drag_in_progress() or pet._low_load:
            self.postpone()
            return
        if self.quiet:
            if self.movement and pet.current_mood == "idle" and time.monotonic() >= self.due:
                self.dock("edge")
            return
        if time.monotonic() < self.due or pet.current_mood != "idle":
            return
        self.postpone()
        hour = time.localtime().tm_hour if hour is None else hour
        night = hour >= 23 or hour < 7
        if self.auto_change:
            chosen = "pajama" if night else self.saved_outfit
            if chosen != self.outfit:
                self.outfit = chosen
                pet.command("setOutfit", chosen)
                if pet.desktop_menu is not None:
                    pet.desktop_menu.sync_skin()
        # Only finite actions may be picked here. Sleep, docking and sitting
        # should never take over until the user explicitly asks for them.
        choices = ["hair", "daydream", "smile", "book", "hear", "watch"]
        if night:
            choices.extend(["yawn", "doze", "pillow", "stretch", "phone"])
        else:
            choices.extend(["wave", "stretch", "phone", "draw", "write", "cute",
                            "cat", "shy", "expect", "confused", "game", "happy"])
            if hour < 10:
                choices.extend(["yawn", "stretch", "hair", "wave"])
            elif 12 <= hour < 14:
                choices.extend(["cake", "daydream", "doze", "pillow"])
            elif hour >= 19:
                choices.extend(["pillow", "doze", "yawn", "game"])
            else:
                choices.extend(["cake", "proud", "love"])
        if self.movement and self.roam and not night:
            choices.extend(ROUTES)
        action = random.choice([a for a in choices if a not in self.recent])
        self.recent = [*self.recent[-4:], action]
        if not self.choose(action):
            pet.set_mood(action)

    def setting(self, mode):
        if mode == "period":
            self.period = {45:90,90:180,180:45}.get(self.period,90)
        elif mode == "limit":
            self.limit = {1.0:0.15,0.15:0.35,0.35:1.0}.get(self.limit,1.0)
            if self.mode in TRAVEL:
                self.owner.set_mood("idle")
        else:
            setattr(self,mode,not getattr(self,mode))
        self.owner.settings.setValue("chibi/"+mode,getattr(self,mode))
        self.owner.settings.sync()
        if mode == "auto_change" and not self.auto_change:
            self.outfit = self.saved_outfit
            self.owner.command("setOutfit",self.outfit)
        self.postpone()

    def options(self):
        return {"period": f"{self.period}秒", "limit": f"{round(self.limit*100)}%",
                "roam": "开" if self.roam else "关",
                "auto_change": "开" if self.auto_change else "关"}

    def deactivate(self):
        self.clock.stop()
        self.stop()
        self.speaking = False
        self.task = ""

    def set_outfit(self, key):
        self.outfit = self.saved_outfit = key
        self.postpone()
        if not self.owner.check:
            self.owner.settings.setValue("chibi/outfit", key)
            self.owner.settings.sync()
        self.owner.command("setOutfit", key)

    def configure(self):
        self.postpone()
        self.clock.start()
        self.owner.command("setOutfit", self.outfit)
        self.owner.command("setQuiet", self.quiet)
        if self.quiet and self.movement:
            self.dock("edge")

    def toggle(self, name):
        value = not getattr(self,name)
        setattr(self,name,value)
        self.owner.settings.setValue("chibi/"+name, value)
        self.owner.settings.sync()
        self.owner.set_mood("idle")
        self.configure()

    def _place(self, position):
        target = position.toPoint() if isinstance(position, QPointF) else QPoint(position)
        self._previous_placed = self._placed_target
        self._placed_target = target
        move = getattr(self.owner, "_move_chibi_window", None)
        if move is not None:
            move(target)
        else:
            self.owner.move(target)

    def _pet_pos(self):
        pos_fn = getattr(self.owner, "_chibi_visual_pos", None)
        return pos_fn() if callable(pos_fn) else self.owner.pos()

    def stop(self, *, end_motion_surface: bool = True):
        mode = self.mode
        self.timer.stop()
        if self._peek_flipped:
            self.owner.command("setMirrored", self.owner.mirrored)
            self._peek_flipped = False
        if mode == "chase" and self.owner.ready:
            self.owner.command("setFirefly", 0)
        self.mode = ""
        self.facing = ""
        if mode in TRAVEL or mode in DOCKS:
            handled_motion = False
            if mode in TRAVEL and end_motion_surface:
                end = getattr(self.owner, "_end_chibi_motion_surface", None)
                if callable(end):
                    end(self._pet_pos())
                    handled_motion = True
            schedule = getattr(self.owner, "_schedule_hit_mask_refresh", None)
            if callable(schedule) and not handled_motion:
                schedule(150, force=True)

    def dock(self, mode):
        pet = self.owner
        self.stop()
        self.mode = mode
        self.home = pet.pos()
        self.handle = foreground() if mode in {"perch", "peek"} else None
        self.align()
        # Only poll at 200ms when tracking a live foreign window handle ("perch"/"peek").
        if self.mode and self.handle:
            self.timer.start(200)

    def align(self):
        pet = self.owner
        rect = window_rect(self.handle)
        if self.handle and rect is None:
            # The target was closed, minimized, or moved off-screen. Return
            # to the saved position once and stop the dock timer so a stale
            # HWND cannot keep reapplying the old peek pose.
            home = self.home
            self.stop()
            self._place(home)
            pet.set_mood("idle")
            return
        screen = QGuiApplication.screenAt(rect.center()) if rect else None
        if rect and not screen:
            # A partially visible frame can be centred in a mixed-DPI gap.
            screen = next((s for s in QGuiApplication.screens()
                           if s.geometry().intersects(rect)), None)
        screen = screen or pet.screen()
        area = screen.availableGeometry()
        h = pet.height()
        half = pet.width()//2
        # chibi.fit centres the stage horizontally and anchors its feet to the
        # bottom. In a 330 x 231 desktop window it is the height that limits it.
        scale = min(pet.width()/560, h/468)
        floor = area.bottom()+1
        side = -1 if pet.mirrored else 1
        key = self.mode
        pos = None
        flip = False
        if key == "taskbar":
            ground = min(screen.geometry().bottom()+1, floor+round(h*0.241))
            pos = QPoint(pet.x(), ground-h)
            key = "sit"
        elif key == "perch" and rect and rect.top()-area.top() >= h*0.56:
            x = min(area.right()-round(0.35*h), max(area.left()+round(0.35*h), rect.center().x()))
            pos = QPoint(x-half, rect.top()-round(h-184*scale))
        elif key == "peek":
            need = round(205 * scale)
            edge = area.right()+1 if side > 0 else area.left()
            upper, lower = area.top(), floor
            visible = area.intersected(rect) if rect else None
            if visible and not visible.isEmpty():
                edges = {1: rect.left(), -1: rect.right()+1}
                # Only auto mode may temporarily turn to the opposite jamb.
                auto = getattr(pet, "mirror_mode", None) == "auto"
                candidates = (side, -side) if auto else (side,)
                for facing in candidates:
                    x = edges[facing]
                    if area.left() <= x - facing*need <= area.right()+1:
                        flip = facing != side
                        side, edge = facing, x
                        upper, lower = visible.top(), visible.bottom()+1
                        break
            seam = pet.width()/2 + side*chibi_peek_seam_offset(pet.width(), h)
            hand = h - (468 - _CHIBI_PEEK_HAND_Y)*scale
            y = max(area.top(), min(floor-h, round(upper + (lower-upper)*.38 - hand)))
            pos = QPoint(edge-round(seam), y)
        if pos is None:
            # Fullscreen, flush windows and absent targets have no usable ledge.
            key = "idle" if key == "edge" else "lean"
            edge = area.right()+1 if side > 0 else area.left()
            edge_margin = math.ceil(179*scale)+3
            pos = QPoint(edge-half-side*edge_margin, floor-h)
        moved = pet.pos() != pos
        if moved:
            self._place(pos)
        # moveEvent can resync the normal orientation. Only override the
        # renderer for this dock, never the user's mirror preference.
        if flip != self._peek_flipped or (flip and moved):
            pet.command("setMirrored", pet.mirrored ^ flip)
            self._peek_flipped = flip
        if pet.current_mood != key:
            pet.set_mood(key)

    def choose(self, mode):
        self.postpone()
        if mode in self.options():
            self.setting(mode)
            return True
        if mode == "wakeUp":
            self.owner.set_mood("idle")
            return True
        if mode in {"quiet", "movement"}:
            self.toggle(mode)
            return True
        if mode not in DOCKS | TRAVEL:
            self.stop()
            return False
        if not self.movement:
            return True
        if mode in DOCKS:
            self.dock(mode)
            return True
        self.stop()
        pet = self.owner
        self.mode = mode
        begin = getattr(pet, "_begin_chibi_motion_surface", None)
        if callable(begin):
            begin("travel")
        self.area = pet.screen().availableGeometry()
        self.size = pet.size()
        current_pos = self._pet_pos()
        self.position = QPointF(current_pos)
        self._placed_target = QPoint(current_pos)
        self._previous_placed = self._placed_target
        # Clamp the window and the user-selected roaming range on both axes.
        self.bounds = QRect(self.area.left(), self.area.top(),
                            max(1, self.area.width()-pet.width()+1),
                            max(1, self.area.height()-pet.height()+1))
        origin = self._bounded(self.position).toPoint()
        rx = int(self.area.width()*self.limit)
        ry = int(self.area.height()*self.limit)
        self.bounds = self.bounds.intersected(QRect(origin, origin).adjusted(-rx, -ry, rx, ry))
        self.height = pet.height()*1256/1420
        walking = mode.startswith("walk")
        # One step takes 500 ms walking or 333 ms running, along the path.
        self.speed = self.height * (0.28*2 if walking else 0.48*3)
        self.started = self.last = time.monotonic()
        if mode == "follow":
            delta = self._bounded(self._cursor_target()) - self.position
        else:
            self._plot()
            delta = self.path.pointAtPercent(0.025) - self.position
        self.resume_at = self.started + .11
        self.turn(delta)
        self.timer.start(25 if walking else 17)
        return True

    def _bounded(self, point):
        return QPointF(min(self.bounds.right(), max(self.bounds.left(), point.x())),
                       min(self.bounds.bottom(), max(self.bounds.top(), point.y())))

    def _cursor_target(self):
        return QPointF(QCursor.pos()) - QPointF(self.size.width()/2, self.size.height()/2)

    def _plot(self):
        # Keep Bézier controls inside the permitted rectangle. Convexity then
        # keeps the entire curve inside, without flattening it at the edges.
        self.path = path = QPainterPath(self.position)
        path.setCachingEnabled(True)
        self.distance = 0.0
        start = self._bounded(self.position)
        path.lineTo(start)  # A docked window can start partly outside the desktop.
        x, y = start.x(), start.y()
        left, right = self.bounds.left() - x, self.bounds.right() - x
        up, down = self.bounds.top() - y, self.bounds.bottom() - y
        mode = self.mode
        if mode in HORIZONTAL:
            path.lineTo(x + (left if mode.endswith("Left") else right), y)
            return
        if mode in VERTICAL:
            path.lineTo(x, y + (up if mode.endswith("Up") else down))
            return

        # Reserve time for the turn and the last step before the 7.5 s timeout.
        budget = self.speed*6.5

        def span(a, b, fraction):
            room = max(a, b, key=abs)
            return math.copysign(min(abs(room), budget*fraction), room)

        if mode == "walkDiagonal":
            path.lineTo(x+span(left, right, .75), y+span(up, down, .58))
        elif mode in ("walkArc", "chase"):
            dx = span(left, right, .42 if mode == "chase" else .78)
            dy = span(up, down, .28 if mode == "chase" else .44)
            path.quadTo(x+dx/2, y+dy, x+dx, y+dy*.18)
        elif mode == "runWave":
            dx, dy = span(left, right, .65), span(up, down, .16)
            for i in range(4):
                y0, y1 = (y, y+dy) if i%2 == 0 else (y+dy, y)
                mid = x+dx*(i+.5)/4
                path.cubicTo(mid, y0, mid, y1, x+dx*(i+1)/4, y1)
        elif mode == "runLoop":
            dx, dy = span(left, right, .29), span(up, down, .23)
            path.cubicTo(x+dx*.6, y, x+dx, y+dy*.12, x+dx, y+dy*.5)
            path.cubicTo(x+dx, y+dy*.78, x+dx*.78, y+dy, x+dx*.5, y+dy)
            path.cubicTo(x+dx*.22, y+dy, x, y+dy*.85, x, y)

    def turn(self, delta):
        pet = self.owner
        dx, dy = delta.x(), delta.y()
        # Hysteresis at diagonal headings keeps a moving cursor from flipping
        # the character between two views on consecutive ticks.
        if self.mode in VERTICAL:
            facing = "Back" if self.mode.endswith("Up") else "Front"
        elif self.mode in HORIZONTAL:
            facing = "Left" if self.mode.endswith("Left") else "Right"
        else:
            bias = .80 if self.facing in ("Front", "Back") else 1.25 if self.facing else 1
            if abs(dy) > abs(dx)*bias:
                facing = "Back" if dy < 0 else "Front"
            else:
                facing = "Left" if dx < 0 else "Right"
        if facing == self.facing:
            return
        self.facing = facing
        if pet.mirrored:
            facing = {"Left": "Right", "Right": "Left"}.get(facing, facing)
        self.gait = ("walk" if self.mode.startswith("walk") else "run") + facing
        pet.set_mood(self.gait)
        if self.mode == "chase":
            pet.command("setFirefly", {"Left": -1, "Right": 1, "Back": -2, "Front": 2}[facing])

    def advance(self):
        pet = self.owner
        if not self.mode or not pet.ready or pet.form != "chibi":
            self.stop()
            return
        if not pet.isVisible() or pet.isMinimized():
            pet.set_mood("idle")
            return
        if self.mode in DOCKS:
            self.align()
            return
        now = time.monotonic()
        current_pos = self._pet_pos()
        placed = (getattr(self, "_placed_target", None), getattr(self, "_previous_placed", None))
        expected = self.position.toPoint()
        close_to_expected = max(abs(current_pos.x() - expected.x()), abs(current_pos.y() - expected.y())) <= 1
        close_to_placed = any(
            p is not None and max(abs(current_pos.x() - p.x()), abs(current_pos.y() - p.y())) <= 1
            for p in placed
        )
        if (now-self.started >= 7.5 or self.size != pet.size()
                or self.area != pet.screen().availableGeometry()
                or (not close_to_expected and not close_to_placed)):
            # A resize or external move establishes a new anchor. Never snap back.
            pet.set_mood("idle")
            return
        dt = min(0.08, now-self.last)
        self.last = now
        if now < self.resume_at:
            return
        step = self.speed*dt
        if self.mode == "follow":
            cursor = self._cursor_target()
            target = self._bounded(cursor)
            delta = target-self.position
            distance = math.hypot(delta.x(), delta.y())
            if math.hypot(cursor.x()-self.position.x(), cursor.y()-self.position.y()) <= 0.24*self.height:
                pet.set_mood("wave")
                return
            if distance < 1:
                pet.set_mood("idle")
                return
            self.turn(delta)
            # Small avatars must be able to catch a distant pointer, too.
            step = max(step, distance*dt*.85)
            self.position += delta*min(1, step/distance)
            self._place(self.position)
            return

        self.distance = min(self.distance+step, self.path.length())
        point = self.path.pointAtPercent(self.path.percentAtLength(self.distance))
        if point != self.position:
            self.turn(point-self.position)
        self.position = point
        self._place(point)
        if self.distance >= self.path.length():
            if self.mode == "chase" and self.path.length() > 20:
                self._plot()
            else:
                pet.set_mood("idle")
