"""
首頁內容（不含側邊欄，側邊欄由 MainWindow 常駐管理）。
"""

from __future__ import annotations

import time

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .. import project_store, theme, widgets
from ..tutorial_content import HOME_TAG_TOPICS

# 「混音教學」卡片的四個標籤（2026-11-17 起可以點：到「混音教學」頁的那個主題，對照表在 tutorial_content）
TUTORIAL_TAGS = [label for label, _topic in HOME_TAG_TOPICS]

_RECENT_PROJECTS_LIMIT = 4


def _clear_layout(layout: QLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        child_widget = item.widget()
        if child_widget is not None:
            child_widget.setParent(None)
            child_widget.deleteLater()
            continue
        child_layout = item.layout()
        if child_layout is not None:
            _clear_layout(child_layout)


def _format_updated_at(ts: float) -> str:
    try:
        return time.strftime("%Y/%m/%d %H:%M", time.localtime(ts))
    except Exception:  # noqa: BLE001 - 時間格式異常就不顯示，不讓整頁壞掉
        return ""


class HomePage(QWidget):
    """點擊「立即開始」會發出 navigate_requested("mix")，由 MainWindow 接手切換頁面。"""

    navigate_requested = Signal(str)
    topic_requested = Signal(str)  # 點了「混音教學」卡片的標籤：主題 ID（tutorial_content.TOPICS）

    def __init__(self) -> None:
        super().__init__()
        self.tag_buttons: dict[str, QPushButton] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._build_scroll_area())
        self.on_activated()

    # ── 對外：MainWindow 每次導覽進首頁都會呼叫，重新讀一次已存專案清單 ──

    def on_activated(self) -> None:
        records = project_store.list_projects()
        self._refresh_nested_song_card(records)
        self._refresh_projects_panel(records)

    def _build_scroll_area(self) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setObjectName("homeScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet(f"QScrollArea#homeScroll {{ background-color: {theme.BG_MAIN}; }}")

        content = widgets.styled_frame(f"background-color: {theme.BG_MAIN};")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(36, 28, 36, 28)
        layout.setSpacing(26)

        layout.addLayout(self._build_hero())
        layout.addLayout(self._build_cards_row())
        layout.addWidget(self._build_tip_bar())

        scroll.setWidget(content)
        return scroll

    def _build_hero(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(32)

        text_col = QVBoxLayout()
        text_col.setSpacing(8)

        welcome = QLabel("歡迎使用")
        welcome.setStyleSheet(
            f"color: {theme.ACCENT}; font-size: {theme.fs(15)}px; font-weight: bold;"
        )
        text_col.addWidget(welcome)

        title = widgets.GradientLabel("MixMentor", size=40)
        text_col.addWidget(title)

        subtitle = QLabel("AI 互動式混音教學平台")
        subtitle.setStyleSheet(
            f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(21)}px; font-weight: bold;"
        )
        text_col.addWidget(subtitle)

        desc = QLabel(
            "上傳人聲與伴奏檔案，透過 AI 即時分析與回饋，\n一步步引導你完成專業級的人聲混音。"
        )
        desc.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(15)}px;")
        desc.setWordWrap(True)
        text_col.addWidget(desc)
        text_col.addStretch()

        decor_wrap = widgets.styled_frame(
            f"background-color: {theme.PANEL}; border-radius: 16px;"
        )
        decor_layout = QVBoxLayout(decor_wrap)
        decor_layout.setContentsMargins(20, 20, 20, 20)
        self.hero_banner = widgets.HeroBanner()  # 2026-11-30 起是使用者給的「MXM」橫幅（以前是程式畫的波形）
        decor_layout.addWidget(self.hero_banner)
        decor_wrap.setMinimumWidth(360)

        row.addLayout(text_col, 3)
        row.addWidget(decor_wrap, 2)
        return row

    def _build_cards_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(20)
        row.addWidget(self._build_primary_card(), 4)
        row.addWidget(self._build_secondary_column(), 3)
        row.addWidget(self._build_projects_panel(), 3)
        return row

    # ── 開始混音（主要卡片） ────────────────────────────

    def _build_primary_card(self) -> QFrame:
        card = widgets.styled_frame(
            f"background-color: {theme.PANEL}; border: 2px solid {theme.BORDER_ACCENT}; "
            f"border-radius: 16px;"
        )
        widgets.apply_glow(card, color=theme.ACCENT, blur=44, alpha=60)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(14)

        title = QLabel("開始混音")
        title.setStyleSheet(
            f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(22)}px; font-weight: bold;"
        )
        subtitle = QLabel("上傳人聲與伴奏檔案，開始 AI 引導式混音體驗")
        subtitle.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(14)}px;")
        subtitle.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(subtitle)

        body_row = QHBoxLayout()
        body_row.setSpacing(20)
        body_row.addWidget(widgets.play_button_circle(96))

        info_col = QVBoxLayout()
        info_col.setSpacing(14)
        info_col.addWidget(self._build_info_row("🎤", "人聲音軌", "支援 WAV / MP3"))
        info_col.addWidget(self._build_info_row("🎵", "伴奏音軌", "支援 WAV / MP3"))
        info_col.addStretch()
        body_row.addLayout(info_col)
        body_row.addStretch()

        layout.addLayout(body_row)
        layout.addStretch()

        start_btn = widgets.gradient_button("立即開始   ›")
        start_btn.clicked.connect(lambda: self.navigate_requested.emit("mix"))
        layout.addWidget(start_btn)

        return card

    def _build_info_row(self, glyph: str, title: str, subtitle: str) -> QWidget:
        wrap = QWidget()
        row = QHBoxLayout(wrap)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        row.addWidget(widgets.icon_badge(glyph, size=32, font_size=14))

        text_col = QVBoxLayout()
        text_col.setSpacing(0)
        title_label = QLabel(title)
        title_label.setStyleSheet(
            f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(15)}px; font-weight: bold;"
        )
        sub_label = QLabel(subtitle)
        sub_label.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px;")
        text_col.addWidget(title_label)
        text_col.addWidget(sub_label)

        row.addLayout(text_col)
        return wrap

    # ── 中欄：繼續上次混音 / 混音教學 ────────────────────

    def _build_secondary_column(self) -> QWidget:
        wrap = QWidget()
        col = QVBoxLayout(wrap)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(20)

        col.addWidget(
            self._build_section_card(
                icon="↺",
                title="繼續上次混音",
                subtitle="繼續你未完成的混音專案",
                nested=self._build_nested_song_card(),
                nav_key="projects",
            )
        )
        col.addWidget(
            self._build_section_card(
                icon="🎓",
                title="混音教學",
                subtitle="學習混音技巧與基礎知識",
                nested=self._build_tag_grid(),
                nav_key="tutorial",
            )
        )
        col.addStretch()
        return wrap

    def _build_section_card(
        self, icon: str, title: str, subtitle: str, nested: QWidget, nav_key: str
    ) -> QFrame:
        card = widgets.styled_frame(f"background-color: {theme.PANEL}; border-radius: 14px;")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(14)

        header = QHBoxLayout()
        header.setSpacing(12)
        header.addWidget(widgets.icon_badge(icon, size=36, font_size=15))

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        title_label = QLabel(title)
        title_label.setStyleSheet(
            f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(16)}px; font-weight: bold;"
        )
        sub_label = QLabel(subtitle)
        sub_label.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px;")
        sub_label.setWordWrap(True)
        text_col.addWidget(title_label)
        text_col.addWidget(sub_label)
        header.addLayout(text_col)
        header.addStretch()

        chevron_btn = widgets.chevron_button()
        chevron_btn.clicked.connect(lambda: self.navigate_requested.emit(nav_key))
        header.addWidget(chevron_btn, alignment=Qt.AlignmentFlag.AlignTop)

        layout.addLayout(header)
        layout.addWidget(nested)
        return card

    def _build_nested_song_card(self) -> QFrame:
        card = widgets.styled_frame(f"background-color: {theme.PANEL_ELEVATED}; border-radius: 10px;")
        row = QHBoxLayout(card)
        row.setContentsMargins(10, 10, 10, 10)
        row.setSpacing(10)
        row.addWidget(widgets.icon_badge("🎵", size=26, bg=theme.BG_MAIN, font_size=12))

        text_col = QVBoxLayout()
        text_col.setSpacing(0)
        self._nested_song_name = QLabel("")
        self._nested_song_name.setStyleSheet(
            f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(14)}px; font-weight: bold;"
        )
        self._nested_song_edited = QLabel("")
        self._nested_song_edited.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px;")
        text_col.addWidget(self._nested_song_name)
        text_col.addWidget(self._nested_song_edited)
        row.addLayout(text_col)
        row.addStretch()
        return card

    def _refresh_nested_song_card(self, records: list[dict]) -> None:
        if records:
            latest = records[0]
            self._nested_song_name.setText(latest.get("name") or "未命名專案")
            self._nested_song_edited.setText(f"最後編輯：{_format_updated_at(latest.get('updated_at', 0))}")
        else:
            self._nested_song_name.setText("尚無進行中的混音")
            self._nested_song_edited.setText("開始你的第一個混音專案吧")

    def _build_tag_grid(self) -> QWidget:
        wrap = QWidget()
        grid = QGridLayout(wrap)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(8)
        for i, (tag, topic_id) in enumerate(HOME_TAG_TOPICS):
            btn = widgets.tag_button(tag)
            btn.setToolTip(f"到「混音教學」看「{tag}」")
            btn.clicked.connect(lambda _c=False, t=topic_id: self.topic_requested.emit(t))
            self.tag_buttons[topic_id] = btn
            grid.addWidget(btn, i // 2, i % 2)
        return wrap

    # ── 右欄：最近專案 ──────────────────────────────────

    def _build_projects_panel(self) -> QFrame:
        card = widgets.styled_frame(f"background-color: {theme.PANEL}; border-radius: 14px;")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)

        header = QHBoxLayout()
        title = QLabel("最近專案")
        title.setStyleSheet(
            f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(16)}px; font-weight: bold;"
        )
        see_all = widgets.link_label("查看全部  ›")
        see_all.clicked.connect(lambda: self.navigate_requested.emit("projects"))
        header.addWidget(title)
        header.addStretch()
        header.addWidget(see_all)
        layout.addLayout(header)

        self._recent_projects_col = QVBoxLayout()
        self._recent_projects_col.setSpacing(10)
        layout.addLayout(self._recent_projects_col)

        layout.addStretch()
        open_btn = widgets.outline_button(theme.button_text("📁", "開啟專案"))
        open_btn.clicked.connect(lambda: self.navigate_requested.emit("projects"))
        layout.addWidget(open_btn)
        return card

    def _refresh_projects_panel(self, records: list[dict]) -> None:
        _clear_layout(self._recent_projects_col)
        if not records:
            empty = QLabel("尚無已儲存的專案")
            empty.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px;")
            self._recent_projects_col.addWidget(empty)
            return
        for record in records[:_RECENT_PROJECTS_LIMIT]:
            name = record.get("name") or "未命名專案"
            date_text = _format_updated_at(record.get("updated_at", 0))
            self._recent_projects_col.addWidget(self._build_project_row(name, date_text))

    def _build_project_row(self, name: str, date: str) -> QWidget:
        wrap = QWidget()
        row = QHBoxLayout(wrap)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        row.addWidget(widgets.icon_badge("🎵", size=30, font_size=13))

        text_col = QVBoxLayout()
        text_col.setSpacing(0)
        name_label = QLabel(name)
        name_label.setStyleSheet(
            f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(14)}px; font-weight: bold;"
        )
        date_label = QLabel(date)
        date_label.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px;")
        text_col.addWidget(name_label)
        text_col.addWidget(date_label)
        row.addLayout(text_col)
        row.addStretch()
        return wrap

    # ── 底部提示列 ──────────────────────────────────────

    def _build_tip_bar(self) -> QFrame:
        bar = widgets.styled_frame(
            f"background-color: rgba(155, 107, 255, 0.08); "
            f"border: 1px solid {theme.BORDER_ACCENT}; border-radius: 12px;"
        )
        row = QHBoxLayout(bar)
        row.setContentsMargins(16, 12, 16, 12)
        row.setSpacing(10)

        icon = QLabel("💡")
        icon.setStyleSheet(f"font-size: {theme.fs(16)}px; background: transparent;")
        text = QLabel(
            "小提示：調整參數後，記得仔細聆聽變化並參考右側的即時建議，會讓你的混音更進步！"
        )
        text.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(14)}px;")
        text.setWordWrap(True)

        row.addWidget(icon, alignment=Qt.AlignmentFlag.AlignTop)
        row.addWidget(text, stretch=1)
        return bar
