import os
import sys
import math
import time
import signal
import random
from PyQt6.QtWidgets import (
    QApplication, QWidget, QLabel, QVBoxLayout, QMenu, QLayout, QSystemTrayIcon, QMessageBox
)
from PyQt6.QtCore import Qt, QPoint, QRect, QRectF, QTimer
from PyQt6.QtGui import QPixmap, QImage, QAction, QIcon, QPainter, QTransform

# 꼬리가 몸에 붙는 위치 (몸 크기 대비 비율)
TAIL_X = 0.16  # 클수록 오른쪽
TAIL_Y = 0.17  # 클수록 위쪽
MAX_TILT = 15.0  # 드래그할 때 최대 기울기(도)


def resource_path(filename):
    """일반 실행 및 PyInstaller 앱 빌드 시 모두 assets/ 경로를 찾도록 처리"""
    base_path = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base_path, "assets", filename)


def get_alpha_bbox(pixmap):
    """이미지에서 투명하지 않은 실제 그림 영역(Bounding Box)을 빠르게 계산 (전부 투명하면 빈 QRect)"""
    img = pixmap.toImage().convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = img.width(), img.height()
    step = max(1, max(w, h) // 300)
    min_x, min_y, max_x, max_y = w, h, 0, 0
    found = False

    for y in range(0, h, step):
        for x in range(0, w, step):
            if img.pixelColor(x, y).alpha() > 15:
                if x < min_x: min_x = x
                if y < min_y: min_y = y
                if x > max_x: max_x = x
                if y > max_y: max_y = y
                found = True

    if not found:
        return QRect()
    min_x = max(0, min_x - step)
    min_y = max(0, min_y - step)
    max_x = min(w - 1, max_x + step)
    max_y = min(h - 1, max_y + step)
    return QRect(min_x, min_y, max_x - min_x + 1, max_y - min_y + 1)


def image_ok(filename):
    """assets의 이미지를 열 수 있고 그림이 들어 있는지 확인"""
    pm = QPixmap(resource_path(filename))
    return not pm.isNull() and not get_alpha_bbox(pm).isNull()


def hide_from_dock():
    """macOS 독(Dock)에서 아이콘 숨기고 상단 메뉴바에만 표시"""
    if sys.platform != "darwin":
        return
    import ctypes

    objc = ctypes.cdll.LoadLibrary("/usr/lib/libobjc.A.dylib")
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p

    msg_send = ctypes.cast(
        objc.objc_msgSend,
        ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p),
    )
    msg_send_long = ctypes.cast(
        objc.objc_msgSend,
        ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long),
    )

    ns_app_cls = objc.objc_getClass(b"NSApplication")
    ns_app = msg_send(ns_app_cls, objc.sel_registerName(b"sharedApplication"))
    # 1 = NSApplicationActivationPolicyAccessory
    msg_send_long(ns_app, objc.sel_registerName(b"setActivationPolicy:"), 1)


def overlay_window_flags():
    """테두리 없이 항상 위에 뜨는 창 플래그 (Windows에서는 작업표시줄 아이콘도 숨김)"""
    flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
    if sys.platform == "win32":
        flags |= Qt.WindowType.Tool
    return flags


class SpeechBubble(QWidget):
    def __init__(self, on_click_callback):
        super().__init__()
        self.on_click_callback = on_click_callback

        self.setWindowFlags(overlay_window_flags() | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)

        self.label = QLabel("")
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setStyleSheet("""
            QLabel {
                background-color: rgba(255, 255, 255, 248);
                color: #222222;
                border: 2px solid #e0d6cc;
                border-radius: 14px;
                padding: 10px 16px;
                font-size: 14px;
                font-weight: 600;
            }
        """)
        layout.addWidget(self.label)

    def set_message(self, text):
        if len(text) > 18 or "\n" in text:
            self.label.setWordWrap(True)
            self.label.setFixedWidth(220)
        else:
            self.label.setWordWrap(False)
            self.label.setMinimumWidth(0)
            self.label.setMaximumWidth(16777215)

        self.label.setText(text)
        self.label.adjustSize()
        self.adjustSize()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.on_click_callback()
            event.accept()


class ScreenPet(QWidget):
    def __init__(self):
        super().__init__()
        self.drag_pos = QPoint()
        self.press_pos = QPoint()
        self.last_mouse_x = 0
        self.is_dragging = False
        self.is_happy = False
        self.is_scratching = False
        self.current_state = "idle"

        # 애니메이션 상태 변수
        self.start_time = time.monotonic()
        self.scale_x = 1.0
        self.scale_y = 1.0
        self.jump_y = 0.0
        self.tilt_angle = 0.0
        self.target_tilt = 0.0
        self.tail_angle = 0.0

        self.jump_start_time = None
        self.jump_duration = 0.52

        # 유리창 긁기 애니메이션 변수
        self.scratch_start_time = 0.0
        self.scratch_duration = 0.0
        self.scratch_frame_interval = 0.095  # 한 프레임당 약 0.095초 (숫자 줄이면 더 빠르게 긁음)

        self.setWindowFlags(overlay_window_flags())
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        # macOS 레티나 디스플레이 배율 감지
        primary_screen = QApplication.primaryScreen()
        self.dpr = max(
            1.0,
            primary_screen.devicePixelRatio() if primary_screen else self.devicePixelRatioF(),
        )

        # 7장 통합 크롭 후 레티나 고해상도로 로드
        self.pixmaps = self.load_all_pixmaps(target_h=240)
        self.scratch_states = [
            s for s in ("scratch1", "scratch2", "scratch3", "scratch4")
            if s in self.pixmaps and not self.pixmaps[s].isNull()
        ]

        # 꼬리 이미지 로드 (assets/tail.png가 없으면 무시)
        self.tail_pixmap = self.load_tail_pixmap()

        # 창 크기 계산 (논리 픽셀 기준, 긁기 프레임까지 잘리지 않게 최대 너비 기준)
        valid_pms = [pm for pm in self.pixmaps.values() if not pm.isNull()]
        base_w = max(
            (int(math.ceil(pm.width() / pm.devicePixelRatio())) for pm in valid_pms),
            default=180,
        )
        base_h = max(
            (int(math.ceil(pm.height() / pm.devicePixelRatio())) for pm in valid_pms),
            default=240,
        )

        # 꼬리 부착 기준은 idle 몸통의 실제 너비·높이 기준 유지
        idle_pm = self.pixmaps.get("idle", QPixmap())
        if not idle_pm.isNull():
            idle_dpr = idle_pm.devicePixelRatio()
            self.idle_w = get_alpha_bbox(idle_pm).width() / idle_dpr
            self.idle_h = idle_pm.height() / idle_dpr
        else:
            self.idle_w, self.idle_h = base_w, base_h

        # 점프하거나 기울거나 꼬리를 흔들어도 그림이 잘리지 않는 여백
        area = self.motion_bounds(base_w, base_h)
        self.pad_left = int(math.ceil(-area.left() - base_w / 2.0)) + 4
        self.pad_right = int(math.ceil(area.right() - base_w / 2.0)) + 4
        self.pad_top = int(math.ceil(-area.top() - base_h)) + 4
        self.pad_bottom = int(math.ceil(area.bottom())) + 4

        self.body_center_x = self.pad_left + base_w / 2.0
        self.setFixedSize(
            self.pad_left + base_w + self.pad_right,
            self.pad_top + base_h + self.pad_bottom,
        )

        self.bubble = SpeechBubble(self.hide_notification)

        # 초기 위치 (화면 우측 하단)
        if primary_screen:
            screen = primary_screen.availableGeometry()
            self.move(
                screen.x() + screen.width() - self.width(),
                screen.y() + screen.height() - self.height(),
            )

        # 60fps 메인 애니메이션 루프
        self.anim_timer = QTimer(self)
        self.anim_timer.timeout.connect(self.update_animation)
        self.anim_timer.start(16)

        # 눈 깜빡임 타이머
        self.blink_timer = QTimer(self)
        self.blink_timer.timeout.connect(self.trigger_blink)
        self.blink_timer.start(2800)

        # 랜덤 유리창 긁기 타이머 (10초마다 체크)
        self.scratch_timer = QTimer(self)
        self.scratch_timer.timeout.connect(self.maybe_start_scratch)
        self.scratch_timer.start(10000)

        # 말풍선 자동 숨김 타이머
        self.bubble_timer = QTimer(self)
        self.bubble_timer.setSingleShot(True)
        self.bubble_timer.timeout.connect(self.hide_notification)

        self.setup_tray()

    def motion_bounds(self, base_w, base_h):
        """발바닥 중심을 (0, 0)으로 볼 때 몸통과 꼬리가 움직이며 차지하는 최대 영역"""
        area = QRectF()
        for tilt in (-MAX_TILT - 2, 0, MAX_TILT + 2):  # 긁을 때의 흔들림까지 포함
            for jump_y, sx, sy in ((0, 1.07, 1.0), (-40, 1.0, 1.07)):
                body = QTransform().translate(0, jump_y).rotate(tilt).scale(sx, sy)
                area = area.united(body.mapRect(QRectF(-base_w / 2.0, -base_h, base_w, base_h)))
                if self.tail_pixmap.isNull():
                    continue
                tw = self.tail_pixmap.width() / self.dpr
                th = self.tail_pixmap.height() / self.dpr
                for swing in (-14, 14):
                    tail = QTransform(body).translate(self.idle_w * TAIL_X, -self.idle_h * TAIL_Y).rotate(swing)
                    area = area.united(tail.mapRect(QRectF(-tw * 0.2, -th * 0.92, tw, th)))
        return area

    def load_group(self, file_pairs, target_h):
        raw = {}
        union_rect = QRect()

        for state, fname in file_pairs:
            path = resource_path(fname)
            if not os.path.exists(path):
                raw[state] = QPixmap()
                continue
            pm = QPixmap(path)
            if pm.isNull():
                raw[state] = QPixmap()
                continue
            bbox = get_alpha_bbox(pm)
            if bbox.isNull():  # 전부 투명한 이미지는 없는 것으로 처리
                raw[state] = QPixmap()
                continue
            raw[state] = pm
            union_rect = bbox if union_rect.isNull() else union_rect.united(bbox)

        phys_h = int(round(target_h * self.dpr))
        cropped_scaled = {}
        for state, pm in raw.items():
            if pm.isNull() or union_rect.isNull():
                cropped_scaled[state] = QPixmap()
            else:
                cropped = pm.copy(union_rect)
                scaled = cropped.scaledToHeight(
                    phys_h,
                    Qt.TransformationMode.SmoothTransformation,
                )
                scaled.setDevicePixelRatio(self.dpr)
                cropped_scaled[state] = scaled
        return cropped_scaled

    def load_all_pixmaps(self, target_h=240):
        return self.load_group([
            ("idle", "idle.png"),
            ("blink", "blink.png"),
            ("happy", "happy.png"),
            ("scratch1", "scratch1.png"),
            ("scratch2", "scratch2.png"),
            ("scratch3", "scratch3.png"),
            ("scratch4", "scratch4.png"),
        ], target_h=target_h)

    def load_tail_pixmap(self):
        path = resource_path("tail.png")
        if not os.path.exists(path):
            return QPixmap()
        pm = QPixmap(path)
        if pm.isNull():
            return QPixmap()
        bbox = get_alpha_bbox(pm)
        if bbox.isNull():
            return QPixmap()
        cropped = pm.copy(bbox)
        scaled = cropped.scaled(
            int(round(140 * self.dpr)),
            int(round(175 * self.dpr)),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        scaled.setDevicePixelRatio(self.dpr)
        return scaled

    def setup_tray(self):
        icon_path = resource_path("icon.png" if image_ok("icon.png") else "idle.png")

        self.tray = QSystemTrayIcon(QIcon(icon_path), self)
        self.tray_menu = QMenu()  # 메뉴가 사라지지 않도록 self에 보관

        self.toggle_action = QAction("펫 숨기기", self)
        self.toggle_action.triggered.connect(self.toggle_visibility)
        self.tray_menu.addAction(self.toggle_action)

        self.tray_menu.addSeparator()

        quit_action = QAction("종료", self)
        quit_action.triggered.connect(QApplication.instance().quit)
        self.tray_menu.addAction(quit_action)

        self.tray.setContextMenu(self.tray_menu)
        if sys.platform == "win32":
            self.tray.activated.connect(self.on_tray_activated)
        self.tray.show()

    def on_tray_activated(self, reason):
        """Windows 트레이 아이콘 좌클릭으로 숨기기/다시 부르기 (메뉴는 우클릭)"""
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.toggle_visibility()

    def toggle_visibility(self):
        if self.isVisible():
            self.stop_scratch()
            self.bubble.hide()
            self.hide()
            self.toggle_action.setText("펫 다시 부르기")
        else:
            self.show()
            self.raise_()
            self.toggle_action.setText("펫 숨기기")

    def set_state(self, state):
        if state in self.pixmaps and not self.pixmaps[state].isNull():
            self.current_state = state

    def maybe_start_scratch(self):
        if (
            not self.isVisible()
            or self.is_happy
            or self.is_dragging
            or self.is_scratching
            or len(self.scratch_states) < 2
        ):
            return
        # 10초마다 약 30% 확률로 유리창 긁기 시작
        if random.random() < 0.30:
            self.start_scratch()

    def start_scratch(self, duration=None):
        if len(self.scratch_states) < 2:
            return
        self.hide_notification()
        self.is_scratching = True
        self.scratch_start_time = time.monotonic()
        self.scratch_duration = duration if duration is not None else random.uniform(2.5, 4.2)
        self.set_state(self.scratch_states[0])

    def stop_scratch(self):
        if self.is_scratching:
            self.is_scratching = False
            if not self.is_happy:
                self.set_state("idle")

    def update_animation(self):
        if not self.isVisible():
            return

        now = time.monotonic()
        t = now - self.start_time

        # 1. 차분하고 미세한 숨쉬기
        breath = math.sin(t * 1.5)
        sx = 1.0
        sy = 1.0 + breath * 0.008
        jy = 0.0
        extra_tilt = 0.0

        # 2. 유리창 긁기 루프
        if self.is_scratching:
            elapsed = now - self.scratch_start_time
            if elapsed >= self.scratch_duration:
                self.stop_scratch()
            else:
                idx = int(elapsed / self.scratch_frame_interval) % len(self.scratch_states)
                self.set_state(self.scratch_states[idx])
                # 긁을 때 몸이 미세하게 리듬감 있게 흔들림
                wiggle = math.sin(elapsed * 16.0)
                extra_tilt = wiggle * 1.6
                sy = 1.0 + abs(wiggle) * 0.012

        # 3. 발바닥 기준 스쿼시 & 스트레치 점프
        if self.jump_start_time is not None:
            p = (now - self.jump_start_time) / self.jump_duration
            if p >= 1.0:
                self.jump_start_time = None
            elif p < 0.18:
                k = math.sin((p / 0.18) * math.pi * 0.5)
                sx = 1.0 + 0.07 * k
                sy = 1.0 - 0.07 * k
                jy = 0.0
            elif p < 0.78:
                air_p = (p - 0.18) / 0.60
                arc = math.sin(air_p * math.pi)
                jy = -40.0 * arc
                sx = 1.0 - 0.05 * arc
                sy = 1.0 + 0.07 * arc
            else:
                land_p = (p - 0.78) / 0.22
                squash = math.sin(land_p * math.pi)
                sx = 1.0 + 0.06 * squash
                sy = 1.0 - 0.06 * squash
                jy = 0.0

        # 4. 드래그 기울기 부드럽게 복귀
        self.tilt_angle += (self.target_tilt - self.tilt_angle) * 0.22
        self.target_tilt *= 0.85

        # 5. 꼬리 살랑살랑 (기쁘거나 긁을 때는 빠르게!)
        if self.is_happy:
            self.tail_angle = math.sin(t * 9.0) * 14.0
        elif self.is_scratching:
            self.tail_angle = math.sin(t * 7.0) * 11.0
        else:
            self.tail_angle = math.sin(t * 2.0) * 8.0

        self.scale_x = sx
        self.scale_y = sy
        self.jump_y = jy
        self.render_tilt = self.tilt_angle + extra_tilt

        self.update_bubble_pos()
        self.update()

    def paintEvent(self, event):
        pm = self.pixmaps.get(self.current_state)
        if not pm or pm.isNull():
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        pivot_x = self.body_center_x
        pivot_y = self.height() - self.pad_bottom

        painter.translate(pivot_x, pivot_y + self.jump_y)
        painter.rotate(getattr(self, "render_tilt", self.tilt_angle))
        painter.scale(self.scale_x, self.scale_y)

        # 꼬리 먼저 그리기 (몸통 뒤쪽, idle 크기 기준 고정)
        if not self.tail_pixmap.isNull():
            tdpr = self.tail_pixmap.devicePixelRatio()
            tw = self.tail_pixmap.width() / tdpr
            th = self.tail_pixmap.height() / tdpr
            painter.save()
            painter.translate(self.idle_w * TAIL_X, -self.idle_h * TAIL_Y)
            painter.rotate(self.tail_angle)
            painter.drawPixmap(int(-tw * 0.2), int(-th * 0.92), self.tail_pixmap)
            painter.restore()

        # 몸통 그리기
        pdpr = pm.devicePixelRatio()
        pw = pm.width() / pdpr
        ph = pm.height() / pdpr
        painter.drawPixmap(int(-pw / 2), int(-ph), pm)

    def update_bubble_pos(self):
        if not self.bubble.isVisible():
            return
        bx = int(self.x() + self.body_center_x - self.bubble.width() / 2.0)
        by = int(self.y() + self.pad_top - self.bubble.height() - 6 + self.jump_y * 0.5)
        self.bubble.move(bx, by)

    def moveEvent(self, event):
        super().moveEvent(event)
        self.update_bubble_pos()

    def trigger_blink(self):
        if self.is_happy or self.is_scratching or not self.isVisible():
            return
        if random.random() < 0.65:
            self.set_state("blink")
            QTimer.singleShot(
                200,
                lambda: self.set_state("idle") if not (self.is_happy or self.is_scratching) else None,
            )

    def show_notification(self, message):
        self.stop_scratch()
        self.is_happy = True
        self.set_state("idle")  # happy.png가 없으면 기본 표정 유지
        self.set_state("happy")
        self.jump_start_time = time.monotonic()

        self.bubble.set_message(message)
        self.bubble.show()
        self.update_bubble_pos()
        self.bubble_timer.start(4000)

    def hide_notification(self):
        self.bubble_timer.stop()
        self.bubble.hide()
        self.is_happy = False
        if not self.is_scratching:
            self.set_state("idle")

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self.press_pos = event.globalPosition().toPoint()
            self.last_mouse_x = event.globalPosition().x()
            self.is_dragging = False
            event.accept()

    def mouseMoveEvent(self, event):
        if event.buttons() == Qt.MouseButton.LeftButton:
            # 클릭 중 손이 살짝 떨린 정도는 드래그로 보지 않음
            moved = (event.globalPosition().toPoint() - self.press_pos).manhattanLength()
            if not self.is_dragging and moved < QApplication.startDragDistance():
                return
            self.stop_scratch()
            self.is_dragging = True
            cur_x = event.globalPosition().x()
            dx = cur_x - self.last_mouse_x
            self.last_mouse_x = cur_x
            # 관성 방향: 오른쪽으로 끌면 왼쪽으로 기울어짐
            self.target_tilt = max(-MAX_TILT, min(MAX_TILT, -dx * 0.8))

            self.move(event.globalPosition().toPoint() - self.drag_pos)
            event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.target_tilt = 0.0
            was_dragging = self.is_dragging
            self.is_dragging = False
            if not was_dragging:
                if self.bubble.isVisible():
                    self.hide_notification()
                else:
                    self.show_notification(random.choice(["야옹! 🐾", "골골골... 💛", "쓰다듬어줘!", "냥! ✨"]))
            event.accept()

    def contextMenuEvent(self, event):
        menu = QMenu(self)

        if len(self.scratch_states) >= 2:
            scratch_action = QAction("유리창 긁기 🐾", self)
            scratch_action.triggered.connect(lambda: self.start_scratch(3.5))
            menu.addAction(scratch_action)
            menu.addSeparator()

        hide_action = QAction("잠깐 숨기기", self)
        hide_action.triggered.connect(self.toggle_visibility)
        menu.addAction(hide_action)

        quit_action = QAction("종료", self)
        quit_action.triggered.connect(QApplication.instance().quit)
        menu.addAction(quit_action)
        menu.exec(event.globalPos())


if __name__ == "__main__":
    app = QApplication(sys.argv)
    hide_from_dock()
    app.setQuitOnLastWindowClosed(False)

    if not image_ok("idle.png"):
        message = "assets 폴더의 idle.png가 없거나, 열 수 없거나, 비어 있습니다. 그림을 확인해 주세요."
        print(message)
        QMessageBox.critical(None, "ScreenPet", message)
        sys.exit(1)

    pet = ScreenPet()
    pet.show()

    signal.signal(signal.SIGINT, lambda *args: app.quit())
    sig_timer = QTimer()
    sig_timer.start(200)
    sig_timer.timeout.connect(lambda: None)

    sys.exit(app.exec())
