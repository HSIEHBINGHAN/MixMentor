"""
共用自訂元件
純視覺元件，尚未串接任何互動功能。
"""

from __future__ import annotations

import itertools

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .app_paths import resource_dir


_frame_ids = itertools.count()


def styled_frame(qss_body: str) -> QFrame:
    """
    建立一個套用自訂樣式的 QFrame，並用「#objectName」ID選擇器鎖定樣式範圍。

    注意：QLabel 在 Qt 類別繼承上其實是 QFrame 的子類別，如果直接用
    `QFrame { ... }` 這種型別選擇器設樣式，會沿著繼承關係「級聯」套用到
    卡片內所有的 QLabel 子元件（各自依文字大小產生一個貼合文字的方框）。
    改用 ID 選擇器可以讓樣式只鎖定這個特定元件，不會往下影響子元件。
    """
    frame = QFrame()
    name = f"frame{next(_frame_ids)}"
    frame.setObjectName(name)
    frame.setStyleSheet(f"#{name} {{ {qss_body} }}")
    return frame


def apply_glow(widget: QWidget, color: str = theme.ACCENT, blur: int = 36, alpha: int = 130) -> None:
    """套用柔光陰影，逼近漸層發光邊框的質感（Qt原生效果，非CSS模擬）。"""
    effect = QGraphicsDropShadowEffect(widget)
    c = QColor(color)
    c.setAlpha(alpha)
    effect.setColor(c)
    effect.setBlurRadius(blur)
    effect.setOffset(0, 0)
    widget.setGraphicsEffect(effect)


class GradientLabel(QLabel):
    """左至右漸層文字，用於大標題（如首頁的「MixMentor」）。"""

    def __init__(
        self,
        text: str,
        start: str = theme.ACCENT_BLUE,
        end: str = theme.ACCENT,
        size: int = 40,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(text, parent)
        self._start = QColor(start)
        self._end = QColor(end)
        # 標題用 point（1pt＝4/3px）：字體大小的設定照比例加（+4px ≈ +3pt）
        font = QFont(theme.FONT_FAMILY, size + round(theme.FONT_OFFSET * 0.75), QFont.Weight.Bold)
        self.setFont(font)
        self.setMinimumHeight(int(size * 1.35))

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        gradient = QLinearGradient(0, 0, self.width(), 0)
        gradient.setColorAt(0, self._start)
        gradient.setColorAt(1, self._end)
        painter.setFont(self.font())
        painter.setPen(QPen(gradient, 0))
        painter.drawText(
            self.rect(),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self.text(),
        )


class WrapLabel(QLabel):
    """空間夠時跟一般 QLabel 一樣排成一行，不夠時才換行（純文字）。

    一般的 `setWordWrap(True)` 標籤，sizeHint 是 Qt 估的「好看的比例」，放在後面有 stretch 的排版裡
    空間明明夠也會被折成兩行；這個的 sizeHint 是整行的寬度，排版縮窄（字體大小放大、視窗窄）時才往
    最小寬度縮、換行（2026-11-02，設定頁「字體大小」）。"""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setWordWrap(True)

    def sizeHint(self):  # noqa: N802 (Qt override)
        hint = super().sizeHint()
        margins = self.contentsMargins()
        width = self.fontMetrics().horizontalAdvance(self.text()) + margins.left() + margins.right() + 2
        hint.setWidth(width)
        hint.setHeight(self.heightForWidth(width))
        return hint


HERO_FILE = ("assets", "icon", "mixmentor_hero.png")


class HeroBanner(QWidget):
    """首頁右上角的橫幅（2026-11-30 使用者給的黑底發光「MXM」＋兩側音量條，取代以前程式畫的漸層波形）。

    等比例縮小、置中（照實際大小×螢幕縮放縮一次、快取），用「加亮」（`CompositionMode_Plus`）疊在卡片上：黑色＝不加
    任何東西，所以看不到黑色方框，只留下發光的部分，跟卡片的底色融在一起。圖檔由 `packaging/make_icon.py` 從原圖裁好
    （外面是真正的 0）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(300, 160)  # 跟以前的波形一樣：首頁上方那排的高度不變
        image = QImage(str(resource_dir().joinpath(*HERO_FILE)))
        self._image = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied) if not image.isNull() else image
        self._cache: tuple[tuple, QPixmap] | None = None

    def image_rect(self) -> QRectF:
        """圖實際畫在哪裡（元件座標）；沒有圖是空的。"""
        if self._image.isNull() or self.width() <= 0 or self.height() <= 0:
            return QRectF()
        scale = min(self.width() / self._image.width(), self.height() / self._image.height())
        w, h = self._image.width() * scale, self._image.height() * scale
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        rect = self.image_rect()
        if rect.isEmpty():
            return
        dpr = self.devicePixelRatioF()
        key = (round(rect.width() * dpr), round(rect.height() * dpr), dpr)
        if self._cache is None or self._cache[0] != key:
            pixmap = QPixmap.fromImage(self._image.scaled(key[0], key[1], Qt.AspectRatioMode.IgnoreAspectRatio,
                                                          Qt.TransformationMode.SmoothTransformation))
            pixmap.setDevicePixelRatio(dpr)
            self._cache = (key, pixmap)
        painter = QPainter(self)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
        painter.drawPixmap(rect.topLeft(), self._cache[1])


# 品牌標誌（2026-11-30 使用者給的「MXM」霓虹圓角方塊，取代以前的「漸層方塊＋三條白色音量條」）。母檔 1024×1024，
# 由 `packaging/make_icon.py` 從使用者的原圖產生（同時產生視窗／exe／桌面捷徑用的 mixmentor.ico）。
LOGO_FILE = ("assets", "icon", "mixmentor.png")
_logo_image: QImage | None = None


def logo_image() -> QImage:
    """品牌標誌的母檔（只讀一次）；檔案不見了是空的 QImage（`isNull()`）。"""
    global _logo_image
    if _logo_image is None:
        image = QImage(str(resource_dir().joinpath(*LOGO_FILE)))
        _logo_image = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied) if not image.isNull() else image
    return _logo_image


class LogoMark(QFrame):
    """品牌標誌：照「實際大小×螢幕縮放」從母檔縮小一次（平滑縮放）、快取起來，換到不同縮放的螢幕才重做。
    使用者的螢幕是 300%，36px 的標誌實際畫 108px，所以不能先縮成 36px 再放大。"""

    def __init__(self, size: int) -> None:
        super().__init__()
        self.setFixedSize(size, size)
        self._cache: tuple[float, QPixmap] | None = None

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        image = logo_image()
        if image.isNull():  # 檔案不見了：至少畫一個品牌漸層的圓角方塊
            grad = QLinearGradient(0, 0, self.width(), self.height())
            grad.setColorAt(0.0, QColor(theme.ACCENT_BLUE))
            grad.setColorAt(1.0, QColor(theme.ACCENT))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(grad)
            painter.drawRoundedRect(QRectF(self.rect()), self.width() / 4, self.height() / 4)
            return
        dpr = self.devicePixelRatioF()
        if self._cache is None or self._cache[0] != dpr:
            px = max(1, round(self.width() * dpr))
            pixmap = QPixmap.fromImage(image.scaled(px, px, Qt.AspectRatioMode.KeepAspectRatio,
                                                    Qt.TransformationMode.SmoothTransformation))
            pixmap.setDevicePixelRatio(dpr)
            self._cache = (dpr, pixmap)
        painter.drawPixmap(0, 0, self._cache[1])


def logo_mark(size: int = 36) -> QFrame:
    """品牌標誌（`size`×`size`）：側邊欄上下、「關於我們」都用這個。"""
    return LogoMark(size)


def icon_badge(
    glyph: str,
    size: int = 32,
    bg: str = theme.PANEL_ELEVATED,
    fg: str = theme.TEXT_PRIMARY,
    font_size: int = 14,
) -> QLabel:
    label = QLabel(glyph)
    label.setFixedSize(size, size)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setStyleSheet(
        f"background-color: {bg}; color: {fg}; border-radius: {size // 2}px; "
        f"font-size: {theme.fs(font_size)}px; border: none;"
    )
    return label


def pill_badge(text: str, bg: str, fg: str, font_size: int = 14) -> QLabel:
    label = QLabel(text)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setStyleSheet(
        f"background-color: {bg}; color: {fg}; border-radius: 10px; "
        f"font-size: {theme.fs(font_size)}px; padding: 3px 10px; border: none;"
    )
    return label


def tag_chip(text: str) -> QLabel:
    label = QLabel(text)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setStyleSheet(
        f"background-color: {theme.PANEL_ELEVATED}; color: {theme.TEXT_SECONDARY}; "
        f"border: 1px solid {theme.BORDER}; border-radius: 8px; "
        f"font-size: {theme.fs(14)}px; padding: 8px 10px;"
    )
    return label


def tag_button(text: str) -> QPushButton:
    """長得跟 `tag_chip()` 一樣、但可以點的標籤（首頁「混音教學」卡片的主題，2026-11-17）。"""
    btn = QPushButton(text)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setStyleSheet(
        f"QPushButton {{ background-color: {theme.PANEL_ELEVATED}; color: {theme.TEXT_SECONDARY}; "
        f"border: 1px solid {theme.BORDER}; border-radius: 8px; font-size: {theme.fs(14)}px; padding: 8px 10px; }}"
        f"QPushButton:hover {{ color: {theme.TEXT_PRIMARY}; border-color: {theme.BORDER_ACCENT}; }}"
    )
    return btn


def combo_box(items: list[str], current: str | None = None) -> QComboBox:
    box = QComboBox()
    box.addItems(items)
    if current is not None and current in items:
        box.setCurrentText(current)
    box.setCursor(Qt.CursorShape.PointingHandCursor)
    box.setStyleSheet(
        f"QComboBox {{ background-color: {theme.PANEL_ELEVATED}; color: {theme.TEXT_PRIMARY}; "
        f"border: 1px solid {theme.BORDER}; border-radius: 8px; padding: 8px 12px; "
        f"font-size: {theme.fs(15)}px; }}"
        f"QComboBox:hover {{ border-color: {theme.BORDER_ACCENT}; }}"
        f"QComboBox:disabled {{ color: {theme.TEXT_MUTED}; border-color: {theme.BORDER}; }}"
        f"QComboBox::drop-down {{ border: none; width: 28px; }}"
        f"QComboBox QAbstractItemView {{ background-color: {theme.PANEL_ELEVATED}; "
        f"color: {theme.TEXT_PRIMARY}; border: 1px solid {theme.BORDER}; "
        f"selection-background-color: {theme.ACCENT}; selection-color: white; outline: none; }}"
    )
    return box


def line_edit(placeholder: str = "") -> QLineEdit:
    edit = QLineEdit()
    edit.setPlaceholderText(placeholder)
    edit.setStyleSheet(
        f"QLineEdit {{ background-color: {theme.PANEL_ELEVATED}; color: {theme.TEXT_PRIMARY}; "
        f"border: 1px solid {theme.BORDER}; border-radius: 8px; padding: 8px 12px; font-size: {theme.fs(15)}px; }}"
        f"QLineEdit:focus {{ border-color: {theme.BORDER_ACCENT}; }}"
    )
    return edit


def checkbox(text: str) -> QCheckBox:
    box = QCheckBox(text)
    box.setCursor(Qt.CursorShape.PointingHandCursor)
    box.setStyleSheet(
        f"QCheckBox {{ color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(14)}px; spacing: 8px; background: transparent; }}"
        f"QCheckBox::indicator {{ width: 15px; height: 15px; border-radius: 4px; "
        f"border: 1px solid {theme.BORDER}; background: {theme.PANEL_ELEVATED}; }}"
        f"QCheckBox::indicator:hover {{ border-color: {theme.BORDER_ACCENT}; }}"
        f"QCheckBox::indicator:checked {{ background: {theme.GRADIENT_CSS}; border: none; }}"
    )
    return box


class NoWheelSlider(QSlider):
    """不吃滑鼠滾輪的 QSlider。滾輪事件 `ignore()` 掉，Qt 會把它往父層傳，所以游標剛好
    停在滑桿上滾動頁面時，頁面照常捲動、滑桿數值不會被誤動。仍可用拖曳／點擊／鍵盤調整。"""

    def wheelEvent(self, event) -> None:  # noqa: N802 (Qt override)
        event.ignore()


def slider(minimum: int, maximum: int, value: int, wheel: bool = True) -> QSlider:
    """`wheel=False` 時改用 `NoWheelSlider`（滾輪不會改變數值，給放在可捲動頁面裡、
    容易被捲動誤觸的滑桿用，例如刪減EQ／修飾EQ 的頻率／增益／Q 拉桿）。"""
    s = QSlider(Qt.Orientation.Horizontal) if wheel else NoWheelSlider(Qt.Orientation.Horizontal)
    s.setMinimum(minimum)
    s.setMaximum(maximum)
    s.setValue(value)
    s.setCursor(Qt.CursorShape.PointingHandCursor)
    s.setStyleSheet(
        f"QSlider::groove:horizontal {{ height: 4px; background: {theme.BORDER}; border-radius: 2px; }}"
        f"QSlider::sub-page:horizontal {{ background: {theme.GRADIENT_CSS}; border-radius: 2px; }}"
        f"QSlider::handle:horizontal {{ background: {theme.ACCENT}; width: 16px; height: 16px; "
        f"margin: -6px 0; border-radius: 8px; }}"
    )
    return s


def section_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setStyleSheet(
        f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(17)}px; font-weight: bold;"
    )
    return label


def field_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(14)}px;")
    return label


def outline_button(text: str) -> QPushButton:
    btn = QPushButton(text)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setStyleSheet(
        f"QPushButton {{ background-color: {theme.PANEL_ELEVATED}; color: {theme.TEXT_PRIMARY}; "
        f"border: 1px solid {theme.BORDER}; border-radius: 10px; padding: 9px 16px; "
        f"font-size: {theme.fs(15)}px; text-align: left; }}"
        f"QPushButton:hover {{ border-color: {theme.BORDER_ACCENT}; }}"
        f"QPushButton:disabled {{ background-color: {theme.PANEL}; color: {theme.TEXT_MUTED}; "
        f"border-color: {theme.BORDER}; }}"
    )
    return btn


def chevron_button(text: str = "›") -> QPushButton:
    """卡片右上角的小箭頭，點擊可導覽到該卡片對應的分頁。"""
    btn = QPushButton(text)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setFixedSize(24, 24)
    btn.setStyleSheet(
        f"QPushButton {{ background: transparent; border: none; color: {theme.TEXT_MUTED}; "
        f"font-size: {theme.fs(20)}px; }}"
        f"QPushButton:hover {{ color: {theme.TEXT_PRIMARY}; }}"
    )
    return btn


def link_label(text: str) -> QPushButton:
    """看起來像連結文字的可點擊按鈕（例如「查看全部 ›」）。"""
    btn = QPushButton(text)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setStyleSheet(
        f"QPushButton {{ background: transparent; border: none; color: {theme.ACCENT2}; "
        f"font-size: {theme.fs(14)}px; padding: 0; }}"
        f"QPushButton:hover {{ color: {theme.TEXT_PRIMARY}; }}"
    )
    return btn


def gradient_button(text: str) -> QPushButton:
    btn = QPushButton(text)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setStyleSheet(
        f"QPushButton {{ background: {theme.GRADIENT_CSS}; color: white; border: none; "
        f"border-radius: 10px; padding: 13px 20px; font-size: {theme.fs(16)}px; font-weight: bold; }}"
        f"QPushButton:disabled {{ background: {theme.PANEL_ELEVATED}; color: {theme.TEXT_MUTED}; }}"
    )
    return btn


def danger_button(text: str) -> QPushButton:
    """紅色系實心按鈕，給破壞性／終止性動作用（例如確認結束程式）。"""
    btn = QPushButton(text)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setStyleSheet(
        f"QPushButton {{ background-color: {theme.DANGER_TEXT}; color: white; border: none; "
        f"border-radius: 10px; padding: 13px 20px; font-size: {theme.fs(16)}px; font-weight: bold; }}"
        f"QPushButton:hover {{ background-color: #D9534A; }}"
    )
    return btn


def confirm_dialog(
    parent: QWidget | None,
    title: str,
    message: str = "",
    confirm_text: str = "確認",
    cancel_text: str = "取消",
    icon: str = "⚠",
) -> bool:
    """跳出一個跟App主題一致的確認視窗（取代原生 QMessageBox，樣式才不會跟深色介面衝突）。
    使用者按「確認」回傳 True，按「取消」或直接關閉視窗一律視同取消（回傳 False）。
    """
    dialog = QDialog(parent)
    dialog.setWindowFlag(Qt.WindowType.FramelessWindowHint)
    dialog.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    dialog.setModal(True)

    outer = QVBoxLayout(dialog)
    outer.setContentsMargins(0, 0, 0, 0)

    card = styled_frame(
        f"background-color: {theme.PANEL}; border: 1px solid {theme.BORDER_ACCENT}; border-radius: 16px;"
    )
    card.setFixedWidth(360)
    apply_glow(card, color=theme.ACCENT, blur=36, alpha=90)
    outer.addWidget(card)

    layout = QVBoxLayout(card)
    layout.setContentsMargins(28, 24, 28, 22)
    layout.setSpacing(8)

    header = QHBoxLayout()
    header.setSpacing(10)
    icon_label = QLabel(icon)
    icon_label.setStyleSheet(f"font-size: {theme.fs(20)}px; background: transparent;")
    title_label = QLabel(title)
    title_label.setStyleSheet(f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(18)}px; font-weight: bold;")
    title_label.setWordWrap(True)
    header.addWidget(icon_label, alignment=Qt.AlignmentFlag.AlignTop)
    header.addWidget(title_label, 1)
    layout.addLayout(header)

    if message:
        message_label = QLabel(message)
        message_label.setWordWrap(True)
        message_label.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(15)}px;")
        layout.addWidget(message_label)

    layout.addSpacing(8)

    button_row = QHBoxLayout()
    button_row.setSpacing(10)
    cancel_btn = outline_button(cancel_text)
    confirm_btn = danger_button(confirm_text)
    button_row.addWidget(cancel_btn, 1)
    button_row.addWidget(confirm_btn, 1)
    layout.addLayout(button_row)

    cancel_btn.clicked.connect(dialog.reject)
    confirm_btn.clicked.connect(dialog.accept)

    return dialog.exec() == QDialog.DialogCode.Accepted


class CardDialog(QDialog):
    """無邊框深色卡片對話框的骨架（跟 `confirm_dialog()` 同一個樣子），內容加在 `self.card_layout`。
    視窗層級 modal；用 `open()`（不會卡在巢狀事件迴圈，測試好操作）或 `exec()`。"""

    def __init__(self, parent: QWidget | None, width: int = 420, margins: tuple = (28, 24, 28, 22)) -> None:
        super().__init__(parent)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = styled_frame(
            f"background-color: {theme.PANEL}; border: 1px solid {theme.BORDER_ACCENT}; border-radius: 16px;"
        )
        card.setFixedWidth(width)
        apply_glow(card, color=theme.ACCENT, blur=36, alpha=90)
        outer.addWidget(card)
        self.card_layout = QVBoxLayout(card)
        self.card_layout.setContentsMargins(*margins)
        self.card_layout.setSpacing(8)


# 細的直向捲軸（框內捲動的清單用：VST 參數列表、更新日誌）
THIN_SCROLLBAR_QSS = (
    f"QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px 0; }}"
    f"QScrollBar::handle:vertical {{ background: {theme.BORDER}; border-radius: 4px; min-height: 24px; }}"
    f"QScrollBar::handle:vertical:hover {{ background: {theme.BORDER_ACCENT}; }}"
    f"QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}"
    f"QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}"
)


def divider() -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setFixedHeight(1)
    line.setStyleSheet(f"background-color: {theme.BORDER}; border: none;")
    return line


def vertical_divider() -> QFrame:
    """直式分隔線，給橫向排列的區塊之間用（例如刪減EQ面板裡分隔三個頻段控制組）。"""
    line = QFrame()
    line.setFrameShape(QFrame.Shape.VLine)
    line.setFixedWidth(1)
    line.setStyleSheet(f"background-color: {theme.BORDER}; border: none;")
    return line


class NavItem(QFrame):
    """側邊欄導覽項目（純視覺，尚未串接切換功能）。"""

    def __init__(self, glyph: str, text: str, active: bool = False) -> None:
        super().__init__()
        self.setFixedHeight(40)
        bg = theme.GRADIENT_CSS if active else "transparent"
        text_color = "#FFFFFF" if active else theme.TEXT_SECONDARY
        name = f"nav{next(_frame_ids)}"
        self.setObjectName(name)
        self.setStyleSheet(f"#{name} {{ background: {bg}; border-radius: 8px; }}")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 0, 12, 0)
        layout.setSpacing(10)

        icon = QLabel(glyph)
        icon.setFixedWidth(18)
        icon.setStyleSheet(f"color: {text_color}; font-size: {theme.fs(16)}px; background: transparent;")

        label = QLabel(text)
        weight = "bold" if active else "normal"
        label.setStyleSheet(
            f"color: {text_color}; font-size: {theme.fs(15)}px; font-weight: {weight}; background: transparent;"
        )

        layout.addWidget(icon)
        layout.addWidget(label)
        layout.addStretch()


def play_button_circle(size: int = 100) -> QFrame:
    frame = styled_frame(
        f"background-color: rgba(155, 107, 255, 0.12); "
        f"border: 2px solid rgba(155, 107, 255, 0.55); border-radius: {size // 2}px;"
    )
    frame.setFixedSize(size, size)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(0, 0, 0, 0)
    icon = QLabel("▶")
    icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
    icon.setStyleSheet(
        f"color: {theme.ACCENT}; font-size: {theme.fs(int(size * 0.32))}px; "
        f"background: transparent; border: none;"
    )
    layout.addWidget(icon)
    apply_glow(frame, color=theme.ACCENT, blur=40, alpha=110)
    return frame
