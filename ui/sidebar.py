"""
側邊欄導覽（App內所有頁面共用，常駐不隨頁面切換而重建）。

支援收合：按品牌列右上角的箭頭按鈕，側邊欄會用動畫往左收起，只留一條窄窄的
圖示列＋箭頭（再按一次箭頭展開）。因為外層 MainWindow 的 QHBoxLayout 裡
工作區（QStackedWidget）是 stretch=1，側邊欄變窄時工作區會自動補滿剩下的
空間，不用額外處理。
"""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QParallelAnimationGroup, QPropertyAnimation, Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from . import APP_VERSION, theme, widgets
from .tutorial import tutorial_mode

# (key, icon, 顯示文字)
# 「設定」原本只放在首頁右上角的獨立按鈕（避免兩個入口造成混淆），使用者後來
# 要求改成側邊欄項目之一、原本的首頁按鈕捨棄——所以「設定」現在跟其他頁面一樣
# 走 Sidebar.navigate → MainWindow.go_to 這條路，不用額外接線（"settings" key
# 本來就已經在 MainWindow 註冊過對應頁面）。放在清單最後，跟其他內容型導覽項目
# 區隔開來。
NAV_ENTRIES = [
    ("home", "🏠", "首頁"),
    ("mix", "🎚", "開始混音"),
    ("tutorial", "📖", "混音教學"),
    ("projects", "📁", "我的專案"),
    ("analysis", "📊", "混音分析"),
    ("about", "ℹ", "關於我們"),
    ("vst", "🔌", "偵測VST插件"),
    ("settings", "⚙", "設定"),
]

EXIT_GLYPH = "🚪"

EXPANDED_WIDTH = 220
COLLAPSED_WIDTH = 72
EXPANDED_MARGINS = (20, 24, 20, 20)
COLLAPSED_MARGINS = (16, 24, 16, 20)
# 收合時側邊欄裡面能用的寬度：圖示、收合鈕、底部標誌都放在這一欄的正中間（同一條中線）。
COLLAPSED_INNER_WIDTH = COLLAPSED_WIDTH - COLLAPSED_MARGINS[0] - COLLAPSED_MARGINS[2]
ITEM_PAD_X = 12        # 展開時項目（紫色底）左右內距
ITEM_SPACING = 10      # 圖示欄和文字的間距
ITEM_HEIGHT = 40
ANIM_DURATION_MS = 220

# 圖示（2026-11-30 使用者：「目前文字會裁切到圖示，確保圖示對齊」）：以前圖示欄寫死 18px，emoji 的字寬比字級寬
# （20px 的字要 28px），右半邊被切掉；「ℹ」用一般字型畫成細細的「i」。現在一律用 Windows 的彩色 emoji 字型、
# 圖示欄寬＝最寬那個圖示（`icon_box_width()`，跟著字體大小變）、圖示在欄裡置中——每個圖示的中心差不到 1px。
ICON_FONT_FAMILY = "Segoe UI Emoji"
ICON_FONT_PX = 16      # 標準字級，實際是 theme.fs(16)
BRAND_LOGO_PX = 36
FOOTER_LOGO_PX = 28
COLLAPSE_BUTTON_PX = 24
# widgets.checkbox() 的方框：15px＋外框每邊 1px
CHECKBOX_INDICATOR_PX = 17


def icon_font() -> QFont:
    font = QFont(ICON_FONT_FAMILY)
    font.setPixelSize(theme.fs(ICON_FONT_PX))
    return font


def icon_box_width() -> int:
    """圖示欄的寬度：放得下側邊欄最寬的圖示（字寬和實際畫出來的範圍都算）。"""
    fm = QFontMetrics(icon_font())
    glyphs = [glyph for _, glyph, _ in NAV_ENTRIES] + [EXIT_GLYPH]
    return max(max(fm.horizontalAdvance(g), fm.tightBoundingRect(g).right() + 1) for g in glyphs)


def collapsed_left(width: int) -> int:
    """收合時，寬 `width` 的東西要離左邊多少才會在側邊欄正中間。"""
    return max(0, (COLLAPSED_INNER_WIDTH - width) // 2)


class _SideItem(QFrame):
    """側邊欄的一列：固定寬的圖示欄（圖示置中）＋文字。收合時只留圖示、放在正中間，文字改成 tooltip。"""

    def __init__(self, object_name: str, glyph: str, text: str, icon_box: int) -> None:
        super().__init__()
        self.setFixedHeight(ITEM_HEIGHT)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._id = object_name
        self.setObjectName(object_name)
        self._icon_box = icon_box

        layout = QHBoxLayout(self)
        layout.setContentsMargins(ITEM_PAD_X, 0, ITEM_PAD_X, 0)
        layout.setSpacing(ITEM_SPACING)

        self._icon = QLabel(glyph)
        self._icon.setFixedWidth(icon_box)
        self._icon.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._label = QLabel(text)

        layout.addWidget(self._icon)
        layout.addWidget(self._label)
        layout.addStretch()

    def _icon_qss(self, color: str = theme.TEXT_SECONDARY) -> str:
        return (f"color: {color}; font-family: '{ICON_FONT_FAMILY}'; font-size: {theme.fs(ICON_FONT_PX)}px; "
                f"background: transparent;")

    def set_collapsed(self, collapsed: bool) -> None:
        """收合時只留圖示（置中），文字隱藏、改用tooltip顯示完整名稱。"""
        self._label.setVisible(not collapsed)
        self.setToolTip(self._label.text() if collapsed else "")
        if collapsed:
            self.layout().setContentsMargins(collapsed_left(self._icon_box), 0, 0, 0)
        else:
            self.layout().setContentsMargins(ITEM_PAD_X, 0, ITEM_PAD_X, 0)


class NavItem(_SideItem):
    """單一導覽項目，點擊會發出 clicked(key) 訊號。"""

    clicked = Signal(str)

    def __init__(self, key: str, glyph: str, text: str, icon_box: int | None = None) -> None:
        super().__init__(f"nav_{key}", glyph, text, icon_box if icon_box is not None else icon_box_width())
        self._key = key
        self.set_active(False)

    def set_active(self, active: bool) -> None:
        bg = theme.GRADIENT_CSS if active else "transparent"
        text_color = "#FFFFFF" if active else theme.TEXT_SECONDARY
        weight = "bold" if active else "normal"
        self.setStyleSheet(f"#{self._id} {{ background: {bg}; border-radius: 8px; }}")
        self._icon.setStyleSheet(self._icon_qss(text_color))
        self._label.setStyleSheet(
            f"color: {text_color}; font-size: {theme.fs(15)}px; font-weight: {weight}; background: transparent;"
        )

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self.clicked.emit(self._key)
        super().mousePressEvent(event)


class ExitItem(_SideItem):
    """「結束程式」項目。跟一般導覽項目不同（不是切頁面，是關閉App），
    用偏紅色文字跟其他項目做出區隔。點擊會發出 clicked 訊號。"""

    clicked = Signal()

    def __init__(self, icon_box: int | None = None) -> None:
        super().__init__("nav_exit", EXIT_GLYPH, "結束程式",
                         icon_box if icon_box is not None else icon_box_width())
        self.setStyleSheet("#nav_exit { background: transparent; border-radius: 8px; }")
        self._icon.setStyleSheet(self._icon_qss())
        self._label.setStyleSheet(
            f"color: {theme.DANGER_TEXT}; font-size: {theme.fs(15)}px; background: transparent;"
        )

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self.clicked.emit()
        super().mousePressEvent(event)


class Sidebar(QFrame):
    """常駐側邊欄。點擊項目會發出 navigate(key) 訊號，由外層決定要切換到哪個頁面。
    點擊「結束程式」會發出 exit_requested 訊號，由外層負責存檔+關閉App。"""

    navigate = Signal(str)
    exit_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumWidth(EXPANDED_WIDTH)
        self.setMaximumWidth(EXPANDED_WIDTH)
        self.setObjectName("sidebar")
        self.setStyleSheet(f"#sidebar {{ background-color: {theme.BG_SIDEBAR}; }}")

        self._items: dict[str, NavItem] = {}
        self._collapsed = False
        self._collapse_anim: QParallelAnimationGroup | None = None
        self._icon_box = icon_box_width()

        self._root_layout = QVBoxLayout(self)
        self._root_layout.setContentsMargins(*EXPANDED_MARGINS)
        self._root_layout.setSpacing(28)

        self._root_layout.addLayout(self._build_brand_row())
        self._root_layout.addLayout(self._build_nav_column())
        self._root_layout.addStretch()
        self._root_layout.addWidget(widgets.divider())
        self._guided_tutorial_wrap = self._build_guided_tutorial_checkbox()
        self._root_layout.addWidget(self._guided_tutorial_wrap)
        self._exit_item = self._build_exit_item()
        self._root_layout.addWidget(self._exit_item)
        self._root_layout.addLayout(self._build_footer_row())

    def _build_brand_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)
        self._brand_row = row
        self._brand_logo = widgets.logo_mark(BRAND_LOGO_PX)
        row.addWidget(self._brand_logo)
        self._brand_label = QLabel("MixMentor")
        # 品牌字樣跟左邊的標誌一樣固定大小、不跟著設定頁的「字體大小」放大（側邊欄固定 220 寬，
        # 22px 放不下「MixMentor」＋收合鈕）
        self._brand_label.setStyleSheet(
            f"color: {theme.TEXT_PRIMARY}; font-size: 18px; font-weight: bold;"
        )
        row.addWidget(self._brand_label)
        row.addStretch()

        self._collapse_btn = QPushButton("‹")
        self._collapse_btn.setFixedSize(COLLAPSE_BUTTON_PX, COLLAPSE_BUTTON_PX)
        self._collapse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._collapse_btn.setToolTip("收起側邊欄")
        self._collapse_btn.setStyleSheet(
            f"QPushButton {{ background-color: {theme.PANEL_ELEVATED}; color: {theme.TEXT_SECONDARY}; "
            f"border: 1px solid {theme.BORDER}; border-radius: 12px; font-size: {theme.fs(15)}px; }}"
            f"QPushButton:hover {{ border-color: {theme.BORDER_ACCENT}; color: {theme.TEXT_PRIMARY}; }}"
        )
        self._collapse_btn.clicked.connect(self._toggle_collapse)
        row.addWidget(self._collapse_btn)
        return row

    def _build_nav_column(self) -> QVBoxLayout:
        col = QVBoxLayout()
        col.setSpacing(4)
        for key, glyph, text in NAV_ENTRIES:
            item = NavItem(key, glyph, text, self._icon_box)
            item.clicked.connect(self.navigate.emit)
            self._items[key] = item
            col.addWidget(item)
        return col

    def _build_guided_tutorial_checkbox(self) -> QFrame:
        """
        「引導教學模式」核選方塊。

        2026-10-26 接上功能：勾選狀態就是 `ui.tutorial.tutorial_mode()`（全 App 共用、存在 QSettings），
        所有教學內容都跟著它顯示／隱藏（目前：刪減EQ／修飾EQ 曲線上的建議範圍色塊＋文字、混音頁的提示氣泡）。規劃中的
        混音流程每個步驟的「用途／注意事項」解說，之後也一律掛在這個開關上（`bind_visible()`）。
        """
        wrap = QFrame()
        wrap.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout(wrap)
        # 方框跟上面的圖示在同一條中線、文字跟上面的文字切齊
        icon_center = ITEM_PAD_X + self._icon_box / 2
        box_left = round(icon_center - CHECKBOX_INDICATOR_PX / 2)
        text_left = ITEM_PAD_X + self._icon_box + ITEM_SPACING
        row.setContentsMargins(box_left, 4, 0, 4)
        self._guided_tutorial_checkbox = widgets.checkbox("引導教學模式")
        self._guided_tutorial_checkbox.setStyleSheet(
            self._guided_tutorial_checkbox.styleSheet()
            + f"QCheckBox {{ spacing: {max(4, text_left - box_left - CHECKBOX_INDICATOR_PX)}px; }}"
        )
        self._guided_tutorial_checkbox.setToolTip("勾選後顯示教學提示：混音頁按鈕旁邊的說明氣泡、"
                                                  "刪減EQ／修飾EQ 曲線上的建議範圍")
        mode = tutorial_mode()
        self._guided_tutorial_checkbox.setChecked(mode.is_enabled())
        self._guided_tutorial_checkbox.toggled.connect(mode.set_enabled)
        mode.changed.connect(self._on_tutorial_changed)
        row.addWidget(self._guided_tutorial_checkbox)
        row.addStretch()
        return wrap

    def _on_tutorial_changed(self, on: bool) -> None:
        """別的地方切換了教學模式：核取方塊跟著（不再發訊號）。"""
        if self._guided_tutorial_checkbox.isChecked() != on:
            self._guided_tutorial_checkbox.blockSignals(True)
            self._guided_tutorial_checkbox.setChecked(on)
            self._guided_tutorial_checkbox.blockSignals(False)

    def _build_exit_item(self) -> ExitItem:
        item = ExitItem(self._icon_box)
        item.clicked.connect(self.exit_requested.emit)
        return item

    def _build_footer_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)
        self._footer_row = row
        self._footer_logo = widgets.logo_mark(FOOTER_LOGO_PX)
        row.addWidget(self._footer_logo)
        text_col = QVBoxLayout()
        text_col.setSpacing(0)
        self._footer_name_label = QLabel("MixMentor")
        self._footer_name_label.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(14)}px;")
        self._footer_version_label = QLabel(APP_VERSION)
        self._footer_version_label.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px;")
        text_col.addWidget(self._footer_name_label)
        text_col.addWidget(self._footer_version_label)
        row.addLayout(text_col)
        row.addStretch()
        return row

    def set_active(self, key: str) -> None:
        for item_key, item in self._items.items():
            item.set_active(item_key == key)

    def tutorial_target(self, name: str) -> QWidget | None:
        """新手引導指著的側邊欄元件（"sidebar.xxx" 去掉前綴）；不認得回傳 None。收合時核取方塊藏起來＝看不到。"""
        return {"guided_tutorial": self._guided_tutorial_checkbox}.get(name)

    # ── 收合／展開 ──────────────────────────────────────

    def _toggle_collapse(self) -> None:
        self.set_collapsed(not self._collapsed)

    def set_collapsed(self, collapsed: bool, animate: bool = True) -> None:
        if collapsed == self._collapsed:
            return
        self._collapsed = collapsed

        target_width = COLLAPSED_WIDTH if collapsed else EXPANDED_WIDTH
        self._root_layout.setContentsMargins(*(COLLAPSED_MARGINS if collapsed else EXPANDED_MARGINS))
        self._collapse_btn.setText("›" if collapsed else "‹")
        self._collapse_btn.setToolTip("展開側邊欄" if collapsed else "收起側邊欄")

        if collapsed:
            # 收合時先隱藏文字再開始動畫，不然變窄的過程中文字會被擠壓變形。
            self._apply_item_collapsed_state(True)

        if not animate:
            self.setMinimumWidth(target_width)
            self.setMaximumWidth(target_width)
            if not collapsed:
                self._apply_item_collapsed_state(False)
            return

        group = QParallelAnimationGroup(self)
        for prop in (b"minimumWidth", b"maximumWidth"):
            anim = QPropertyAnimation(self, prop)
            anim.setDuration(ANIM_DURATION_MS)
            anim.setStartValue(self.width())
            anim.setEndValue(target_width)
            anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
            group.addAnimation(anim)
        if not collapsed:
            # 展開時等寬度動畫真的跑完再顯示文字，不然文字會在還很窄的欄位裡先擠出來。
            group.finished.connect(lambda: self._apply_item_collapsed_state(False))
        self._collapse_anim = group  # 保留參照，動畫跑到一半才不會被GC提早回收
        group.start()

    def _apply_item_collapsed_state(self, collapsed: bool) -> None:
        self._brand_logo.setVisible(not collapsed)
        self._brand_label.setVisible(not collapsed)
        # 收合時：收合鈕（標誌、字樣藏起來之後靠右）、底部標誌也放到正中間，跟圖示同一條中線
        self._brand_row.setContentsMargins(0, 0, collapsed_left(COLLAPSE_BUTTON_PX) if collapsed else 0, 0)
        self._footer_row.setContentsMargins(collapsed_left(FOOTER_LOGO_PX) if collapsed else 0, 0, 0, 0)
        for item in self._items.values():
            item.set_collapsed(collapsed)
        self._guided_tutorial_wrap.setVisible(not collapsed)
        self._exit_item.set_collapsed(collapsed)
        self._footer_name_label.setVisible(not collapsed)
        self._footer_version_label.setVisible(not collapsed)
