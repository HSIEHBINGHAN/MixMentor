"""
通用空白頁面。
給尚未實作內容的分頁（開始混音／混音教學／我的專案／混音分析／設定／關於我們）先佔位用，
之後逐一替換成該分頁真正的內容即可，不影響導覽架構。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from .. import theme, widgets


class PlaceholderPage(QWidget):
    def __init__(self, title: str, subtitle: str = "此功能開發中，敬請期待。") -> None:
        super().__init__()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        # 一般 QWidget 預設不會照 QSS 畫背景，這裡用專案共用的 styled_frame（QFrame）
        # 來確保背景色會真的被畫出來，並填滿整個頁面。
        body = widgets.styled_frame(f"background-color: {theme.BG_MAIN};")
        outer.addWidget(body)

        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(8)

        title_label = QLabel(title)
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title_label.setStyleSheet(
            f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(24)}px; font-weight: bold; "
            f"background: transparent;"
        )

        subtitle_label = QLabel(subtitle)
        subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle_label.setStyleSheet(
            f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(15)}px; background: transparent;"
        )

        layout.addWidget(title_label)
        layout.addWidget(subtitle_label)
