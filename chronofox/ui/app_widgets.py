"""여러 창이 공유하는 커스텀 Qt 위젯(둥근 창, 아이콘 버튼, 화살표 콤보박스, 스위치, 테마 버튼)."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QComboBox, QFrame, QGraphicsEffect, QPushButton, QWidget

from chronofox.ui.app_corners import corner
from chronofox.ui.app_icons import ICON_CANVAS, paint_icon
from chronofox.ui.app_resize import CornerResizeHandle, ResizeHandle
from chronofox.ui.app_ui import app_font


class _RoundedContentEffect(QGraphicsEffect):
    """자식까지 합성한 표면에 부드러운 알파 경계를 적용한다."""

    def draw(self, painter: QPainter) -> None:
        offset = QPoint()
        source = self.sourcePixmap(Qt.LogicalCoordinates, offset, QGraphicsEffect.NoPad)
        if source.isNull():
            return
        result = source.copy()
        mask = QPixmap(source.size())
        mask.setDevicePixelRatio(source.devicePixelRatio())
        mask.fill(Qt.transparent)
        edge = QPainter(mask)
        edge.setRenderHint(QPainter.Antialiasing)
        edge.setPen(Qt.NoPen)
        edge.setBrush(Qt.white)
        frame = self.parent()
        radius = corner(frame.radius)
        edge.drawRoundedRect(QRectF(frame.rect()).translated(-offset), radius, radius)
        edge.end()
        composite = QPainter(result)
        composite.setCompositionMode(QPainter.CompositionMode_DestinationIn)
        composite.drawPixmap(0, 0, mask)
        composite.end()
        painter.drawPixmap(offset, result)


class RoundedContentFrame(QFrame):
    """자식 배경까지 실제 둥근 경계 안으로 제한하는 콘텐츠 프레임."""

    def __init__(self, radius: int = 14, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.radius = radius
        self.setGraphicsEffect(_RoundedContentEffect(self))
        self.update_content_clip()

    def update_content_clip(self) -> None:
        if self.width() <= 0 or self.height() <= 0:
            return
        # QRegion은 알파가 없는 정수 영역이라 곡선의 반투명 픽셀을 잘라낸다.
        self.graphicsEffect().update()

    def resizeEvent(self, event) -> None:
        self.update_content_clip()
        super().resizeEvent(event)


class RoundedWindow(QWidget):
    """둥근 모서리와 드래그 이동을 공통으로 제공하는 기본 창입니다."""

    def __init__(self, colors: dict[str, str], radius: int = 14) -> None:
        super().__init__()
        self.colors = colors
        self.radius = radius
        self.shadow_margin = 8
        self.draw_window_border = True
        # 창은 처음부터 반투명 표면을 사용한다. 그리기만 끄면 네이티브 창을
        # 재생성하지 않고도 이머시브 프리셋의 완전 투명 패널로 전환할 수 있다.
        self.draw_window_panel = True
        self.drag_start: QPoint | None = None
        self.resize_start: QPoint | None = None
        self.resize_origin: tuple[int, int] | None = None
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setContentsMargins(self.shadow_margin, self.shadow_margin, self.shadow_margin, self.shadow_margin)
        self.resize_handle = ResizeHandle(self.colors, self)
        self.position_resize_handle()

    def paintEvent(self, _event) -> None:
        if not self.draw_window_panel:
            # 반투명 표면에서는 아무것도 그리지 않는 것이 완전 투명 패널을 뜻한다.
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)

        rect = self.rect().adjusted(self.shadow_margin, self.shadow_margin, -self.shadow_margin - 1, -self.shadow_margin - 1)
        bg = QColor(self.colors["bg"])
        is_dark = bg.lightness() < 95
        shadow_color = QColor("#000000")
        shadow_layers = ((6, 4, 34), (3, 2, 28)) if is_dark else ((7, 5, 22), (4, 3, 30), (2, 1, 24))
        for spread, offset_y, alpha in shadow_layers:
            shadow_color.setAlpha(alpha)
            shadow_path = QPainterPath()
            shadow_rect = rect.adjusted(-spread, -spread + offset_y, spread, spread + offset_y)
            shadow_path.addRoundedRect(shadow_rect, corner(self.radius + spread), corner(self.radius + spread))
            painter.fillPath(shadow_path, shadow_color)

        path = QPainterPath()
        path.addRoundedRect(rect, corner(self.radius), corner(self.radius))
        painter.setPen(Qt.NoPen)
        painter.fillPath(path, bg)
        if self.draw_window_border:
            border = QColor(self.colors.get("border", "#8fb1b8"))
            border.setAlpha(35 if is_dark else 160)
            painter.setPen(QPen(border, 0.6 if is_dark else 1.0))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(rect, corner(self.radius), corner(self.radius))

    def position_resize_handle(self) -> None:
        """리사이즈 핸들을 창 우측 하단 모서리에 배치합니다."""
        if hasattr(self, "corner_resize_handles"):
            self.resize_handle.hide()
            inset = max(0, self.shadow_margin - 2)
            for corner, handle in self.corner_resize_handles.items():
                x = inset if corner.endswith('left') else self.width() - inset - handle.width()
                y = inset if corner.startswith('top') else self.height() - inset - handle.height()
                handle.move(x, y)
                handle.setVisible(not self.drag_locked())
                handle.raise_()
            return
        if hasattr(self, "resize_handle"):
            self.resize_handle.move(self.width() - self.shadow_margin - 20, self.height() - self.shadow_margin - 20)
            self.resize_handle.raise_()

    def enable_corner_resize(self) -> None:
        """기존 창은 그대로 두고 요청한 창만 네 모서리 입력으로 전환한다."""
        if not hasattr(self, "corner_resize_handles"):
            self.corner_resize_handles = {
                corner: CornerResizeHandle(corner, self)
                for corner in ('top_left', 'top_right', 'bottom_left', 'bottom_right')
            }
        self.position_resize_handle()

    def resizeEvent(self, event) -> None:
        self.position_resize_handle()
        super().resizeEvent(event)

    def drag_locked(self) -> bool:
        """서브클래스가 창 드래그와 리사이즈를 잠글 때 재정의합니다."""
        return False

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and not self.drag_locked():
            self.drag_start = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self.grabMouse()

    def mouseMoveEvent(self, event) -> None:
        if self.drag_start is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPosition().toPoint() - self.drag_start)

    def mouseReleaseEvent(self, _event) -> None:
        if self.drag_start is not None:
            self.drag_start = None
            self.releaseMouse()

    def begin_resize(self, global_pos: QPoint) -> None:
        """마우스 드래그로 창 크기 조절을 시작하고 시작 지점을 기록합니다."""
        self.resize_start = global_pos
        self.resize_origin = (self.width(), self.height())

    def update_resize(self, global_pos: QPoint) -> None:
        """resize를 갱신합니다."""
        if self.resize_start is None or self.resize_origin is None:
            return
        delta = global_pos - self.resize_start
        min_width = max(self.minimumWidth(), 180)
        min_height = max(self.minimumHeight(), 160)
        self.resize(max(min_width, self.resize_origin[0] + delta.x()), max(min_height, self.resize_origin[1] + delta.y()))

    def end_resize(self) -> None:
        """창 크기 조절 드래그를 종료합니다."""
        self.resize_start = None
        self.resize_origin = None


class IconButton(QPushButton):
    """이미지 파일 없이 QPainter로 그리는 작은 아이콘 버튼입니다."""

    def __init__(self, kind: str, colors: dict[str, str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.kind = kind
        self.colors = colors
        # 이머시브 프리셋만 벽지 밝기에 맞춘 획 색을 주입한다.
        self.ink_override: str | None = None
        self.setFixedSize(32, 30)
        self.setCursor(Qt.PointingHandCursor)
        self.refresh_style()

    def refresh_style(self) -> None:
        """현재 상태에 맞춰 스타일을 다시 적용합니다."""
        self.setStyleSheet(
            "QPushButton { border: none; background: transparent; }"
            f"QPushButton:hover {{ background: {self.colors.get('button_hover', self.colors['panel2'])}; border-radius: {corner(6)}px; }}"
        )

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        color = QColor(self.ink_override or self.colors["text"])
        painter.translate((self.width() - ICON_CANVAS[0]) / 2, (self.height() - ICON_CANVAS[1]) / 2)
        paint_icon(painter, self.kind, color, QColor(self.colors["bg"]))

class ArrowComboBox(QComboBox):
    """Qt 스타일시트 대신 직접 아래 화살표를 그리는 콤보박스입니다."""

    def __init__(self, colors: dict[str, str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.colors = colors

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QColor(self.colors["muted"]))
        painter.setFont(app_font(8, QFont.Bold))
        painter.drawText(QRect(self.width() - 28, 0, 20, self.height()), Qt.AlignCenter, "▼")

class Switch(QWidget):
    """on/off 상태를 표시하고 클릭으로 토글하는 스위치 위젯입니다."""
    toggled = Signal(bool)

    def __init__(self, checked: bool, colors: dict[str, str]) -> None:
        super().__init__()
        self.checked = checked
        self.colors = colors
        self.setFixedSize(42, 24)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)

    def mousePressEvent(self, event) -> None:
        if self.isEnabled() and event.button() == Qt.LeftButton:
            self.checked = not self.checked
            self.toggled.emit(self.checked)
            self.update()

    def keyPressEvent(self, event) -> None:
        if self.isEnabled() and event.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
            if not event.isAutoRepeat():
                self.checked = not self.checked
                self.toggled.emit(self.checked)
                self.update()
            event.accept()
            return
        super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        track = QColor(self.colors["accent"] if self.checked else self.colors["panel2"])
        painter.setBrush(track)
        painter.setPen(Qt.NoPen)
        painter.drawRoundedRect(self.rect(), 12, 12)
        painter.setBrush(QColor("white" if self.checked else self.colors["muted"]))
        x = 22 if self.checked else 4
        painter.drawEllipse(QRect(x, 5, 14, 14))
        if self.hasFocus():
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor(self.colors["text"]), 1, Qt.DotLine))
            painter.drawRoundedRect(self.rect().adjusted(1, 1, -2, -2), 10, 10)

class ThemeButton(QPushButton):
    """라이트/다크/시스템 중 하나의 테마 모드를 선택하는 아이콘 버튼입니다."""
    def __init__(self, mode: str, label: str, colors: dict[str, str]) -> None:
        super().__init__()
        self.mode = mode
        self.label = label
        self.colors = colors
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(30)
        self.setFixedWidth({"light": 108, "dark": 96, "system": 84}[mode])
        self.setStyleSheet("QPushButton { border: none; background: transparent; }")

    def paintEvent(self, _event) -> None:
        c = self.colors
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = self.rect().adjusted(1, 2, -1, -2)

        if self.isChecked() or self.underMouse():
            painter.setPen(QPen(QColor(c["border"]), 1 if self.isChecked() else 0))
            painter.setBrush(QColor(c["panel2"]))
            painter.drawRoundedRect(rect, corner(10), corner(10))

        icon_color = QColor(c["text"] if self.isChecked() else c["muted"])
        text_color = QColor(c["text"] if self.isChecked() else c["muted"])
        self.draw_icon(painter, icon_color)

        painter.setPen(text_color)
        painter.setFont(app_font(9, QFont.Bold))
        painter.drawText(QRect(31, 0, self.width() - 34, self.height()), Qt.AlignVCenter | Qt.AlignLeft, self.label)

    def draw_icon(self, painter: QPainter, color: QColor) -> None:
        """테마 모드(라이트/다크/시스템)를 나타내는 아이콘을 그립니다."""
        pen = QPen(color, 1.15)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)

        if self.mode == "light":
            center = QPoint(16, 15)
            painter.drawEllipse(center, 3, 3)
            for x1, y1, x2, y2 in (
                (16, 6, 16, 8),
                (16, 22, 16, 24),
                (7, 15, 9, 15),
                (23, 15, 25, 15),
                (10, 9, 12, 11),
                (20, 19, 22, 21),
                (10, 21, 12, 19),
                (20, 11, 22, 9),
            ):
                painter.drawLine(x1, y1, x2, y2)
        elif self.mode == "dark":
            moon = QPainterPath()
            moon.addEllipse(QRectF(10.5, 8.0, 11.0, 14.0))
            cut = QPainterPath()
            cut.addEllipse(QRectF(15.0, 6.5, 10.5, 15.0))
            painter.fillPath(moon.subtracted(cut), color)
        elif self.mode == "system":
            painter.drawRoundedRect(QRect(9, 10, 15, 10), 2, 2)
            painter.drawLine(12, 20, 21, 20)
            painter.drawLine(16, 20, 16, 23)
            painter.drawLine(13, 23, 19, 23)
