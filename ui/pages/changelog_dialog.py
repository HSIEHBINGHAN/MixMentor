"""
「更新日誌」視窗（「關於我們」頁的「查看更新日誌」按鈕，2026-10-27，V1.5.0）。

內容來自 `ui/changelog.py` 的 `CHANGELOG`（新的在最上面）：每一版一張小卡——版號、更新類型（小型／中型／大型）、
日期、一句話摘要、補充說明、更新項目。版本多了就在框裡捲動；高度跟著主視窗，1280×720（最大化約 642 高）也放得下。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from .. import APP_VERSION, theme, widgets
from ..changelog import CHANGELOG, KIND_DESCRIPTIONS, KIND_MAJOR, KIND_MEDIUM, Release

DIALOG_WIDTH = 620
_LIST_MIN_HEIGHT = 240
_LIST_MAX_HEIGHT = 480
_CHROME_HEIGHT = 240  # 主視窗高度扣掉這麼多才是清單的高度（標題、按鈕、卡片內距、上下留白）

_KIND_COLORS = {  # 更新類型標籤的 (底色, 字色)
    KIND_MAJOR: ("rgba(240, 101, 90, 0.16)", theme.DANGER_TEXT),
    KIND_MEDIUM: ("rgba(155, 107, 255, 0.18)", theme.ACCENT),
}
_KIND_DEFAULT_COLORS = ("rgba(52, 228, 192, 0.14)", theme.ACCENT2)


def _label(text: str, color: str, size: int = 14, bold: bool = False) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setStyleSheet(
        f"color: {color}; font-size: {theme.fs(size)}px; background: transparent; border: none;"
        f"{' font-weight: bold;' if bold else ''}"
    )
    return label


def release_card(release: Release, current: bool) -> QFrame:
    card = widgets.styled_frame(
        f"background-color: {theme.PANEL_ELEVATED}; border: 1px solid "
        f"{theme.BORDER_ACCENT if current else theme.BORDER}; border-radius: 12px;"
    )
    col = QVBoxLayout(card)
    col.setContentsMargins(16, 12, 16, 14)
    col.setSpacing(6)

    head = QHBoxLayout()
    head.setSpacing(8)
    head.addWidget(_label(release.version, theme.TEXT_PRIMARY, 17, bold=True))
    if release.kind:
        bg, fg = _KIND_COLORS.get(release.kind, _KIND_DEFAULT_COLORS)
        badge = widgets.pill_badge(f"{release.kind}更新", bg, fg)
        badge.setToolTip(KIND_DESCRIPTIONS.get(release.kind, ""))
        head.addWidget(badge)
    if current:
        head.addWidget(widgets.pill_badge("目前版本", theme.STATUS_DONE_BG, theme.STATUS_DONE_TEXT))
    head.addStretch()
    date = _label(release.date, theme.TEXT_MUTED)
    date.setWordWrap(False)
    head.addWidget(date)
    col.addLayout(head)

    col.addWidget(_label(release.title, theme.TEXT_SECONDARY, 15, bold=True))
    if release.note:
        col.addWidget(_label(release.note, theme.TEXT_MUTED))
    for change in release.changes:
        row = QHBoxLayout()
        row.setSpacing(8)
        dot = _label("•", theme.ACCENT2)
        dot.setWordWrap(False)
        row.addWidget(dot, alignment=Qt.AlignmentFlag.AlignTop)
        row.addWidget(_label(change, theme.TEXT_SECONDARY), 1)
        col.addLayout(row)
    return card


class ChangelogDialog(widgets.CardDialog):
    """每一版更新了什麼（`ui.changelog.CHANGELOG`）。Esc 或「關閉」關掉。"""

    def __init__(self, parent: QWidget | None) -> None:
        super().__init__(parent, DIALOG_WIDTH, (24, 20, 24, 20))
        layout = self.card_layout
        layout.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(10)
        icon = QLabel("📜")
        icon.setStyleSheet(f"font-size: {theme.fs(20)}px; background: transparent;")
        head.addWidget(icon)
        head.addWidget(_label("更新日誌", theme.TEXT_PRIMARY, 18, bold=True), 1)
        head.addWidget(_label(f"目前版本 {APP_VERSION}", theme.TEXT_MUTED))
        layout.addLayout(head)
        layout.addWidget(_label(
            "版號 V(大).(中).(小)：小型更新＝優化、修正；中型更新＝新增功能；大型更新＝重大改版。",
            theme.TEXT_MUTED,
        ))

        content = QWidget()
        content.setStyleSheet("background: transparent;")
        col = QVBoxLayout(content)
        col.setContentsMargins(0, 0, 10, 0)  # 右邊留給捲軸
        col.setSpacing(10)
        self.cards: list[QFrame] = []
        for i, release in enumerate(CHANGELOG):
            card = release_card(release, current=i == 0)
            self.cards.append(card)
            col.addWidget(card)
        col.addStretch()

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet(f"QScrollArea {{ background: transparent; }}{widgets.THIN_SCROLLBAR_QSS}")
        self.scroll.viewport().setStyleSheet("background: transparent;")
        self.scroll.setWidget(content)
        window_height = parent.window().height() if parent is not None else 720
        self.scroll.setFixedHeight(max(_LIST_MIN_HEIGHT, min(_LIST_MAX_HEIGHT, window_height - _CHROME_HEIGHT)))
        layout.addWidget(self.scroll)

        row = QHBoxLayout()
        row.addStretch()
        self.close_button = widgets.gradient_button("關閉")
        self.close_button.setFixedWidth(140)
        self.close_button.clicked.connect(self.accept)
        row.addWidget(self.close_button)
        layout.addLayout(row)
