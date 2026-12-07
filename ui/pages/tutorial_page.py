"""
「混音教學」頁（2026-11-17，新手引導第 3 階段，取代原本的空白頁）。

- 上面：「新手導覽」卡片（「▶ 開始新手導覽」→ `start_tour_requested`，`MainWindow` 叫 `TourCoordinator.start()`），
  旁邊一句看過了沒；「混音實戰教學」卡片（2026-11-30，同一種樣子：「▶ 開始混音實戰教學」→ `start_practice_requested`，
  旁邊一句做過了沒）；再來一段「引導教學模式」的說明＋目前開著沒（開關一律在側邊欄，這一頁不另外做開關）。
- 下面：左邊主題清單、右邊主題內容（名稱、用途、白話說明、使用注意事項、「前往實際功能」）。
  主題文字都在 `ui/tutorial_content.py` 的 `TOPICS`。
- 「前往實際功能」只放 App 真的找得到的地方（`Topic.goto`）；現在去不了（例如還沒進混音工作區，效果器分頁還沒出現）
  → 按鈕停用＋說明為什麼。能不能去由 `goto_checker(種類, 目標)` 回答（回傳 "" ＝可以，否則是原因）。
- 這一頁不碰混音：只有按「前往…」才會切頁／打開分頁（`goto_requested`，由 `MainWindow` 做）。沒有要存的狀態。
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .. import theme, widgets
from ..tutorial import tutorial_mode
from ..tutorial_content import (
    PRACTICE_CARD_BODY,
    PRACTICE_CARD_BUTTON,
    PRACTICE_CARD_TITLE,
    PRACTICE_STATUS_DONE,
    PRACTICE_STATUS_TODO,
    TOPICS,
    TOUR_CARD_BODY,
    TOUR_CARD_BUTTON,
    TOUR_CARD_TITLE,
    TOUR_STATUS_DONE,
    TOUR_STATUS_TODO,
    TUTORIAL_MODE_NOTE,
    TUTORIAL_MODE_OFF,
    TUTORIAL_MODE_ON,
    Topic,
    topic_by_id,
)


def _label(text: str, color: str, size: int, bold: bool = False) -> widgets.WrapLabel:
    label = widgets.WrapLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setStyleSheet(f"color: {color}; font-size: {theme.fs(size)}px; background: transparent;"
                        + (" font-weight: bold;" if bold else ""))
    return label


def _clear(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        elif item.layout() is not None:
            _clear(item.layout())


class TutorialPage(QWidget):
    start_tour_requested = Signal()
    start_practice_requested = Signal()  # 2026-11-30：「▶ 開始混音實戰教學」
    goto_requested = Signal(str, str)  # 種類（tutorial_content.GOTO_*）、目標

    def __init__(self, goto_checker: Callable[[str, str], str] | None = None,
                 tour_done: Callable[[], bool] | None = None,
                 practice_done: Callable[[], bool] | None = None) -> None:
        super().__init__()
        self._goto_checker = goto_checker or (lambda _kind, _arg: "")
        self._tour_done = tour_done or (lambda: False)
        self._practice_done = practice_done or (lambda: False)
        self._topic: Topic = TOPICS[0]
        self.topic_buttons: dict[str, QPushButton] = {}
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._build_scroll_area())
        tutorial_mode().changed.connect(self._refresh_mode_note)
        self._render_topic()

    # ── 對外 ──────────────────────────────────────────────

    def on_activated(self) -> None:
        """每次導覽進來：看過導覽／做過實戰教學了沒、引導教學模式、「前往」按鈕能不能按（混音頁的狀態可能變了）。"""
        self._refresh_tour_status()
        self._refresh_mode_note()
        self._refresh_goto()

    def show_topic(self, topic_id: str) -> bool:
        topic = topic_by_id(topic_id)
        if topic is None:
            return False
        self._topic = topic
        self._render_topic()
        return True

    def current_topic(self) -> str:
        return self._topic.id

    # ── 版面 ──────────────────────────────────────────────

    def _build_scroll_area(self) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setObjectName("tutorialScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet(f"QScrollArea#tutorialScroll {{ background-color: {theme.BG_MAIN}; }}"
                             + widgets.THIN_SCROLLBAR_QSS)

        content = widgets.styled_frame(f"background-color: {theme.BG_MAIN};")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(36, 28, 36, 28)
        layout.setSpacing(18)

        layout.addWidget(widgets.GradientLabel("混音教學", size=28))
        layout.addWidget(_label("一次看一個主題，搞懂每個效果器在做什麼；也可以重新看一次新手導覽、"
                                "再做一次混音實戰教學。", theme.TEXT_SECONDARY, 15))
        layout.addWidget(self._build_tour_card())
        layout.addWidget(self._build_practice_card())
        layout.addWidget(self._build_mode_note())

        body = QHBoxLayout()
        body.setSpacing(18)
        body.addWidget(self._build_topic_list(), 0, Qt.AlignmentFlag.AlignTop)
        body.addWidget(self._build_detail_card(), 1)
        layout.addLayout(body)
        layout.addStretch()

        scroll.setWidget(content)
        return scroll

    def _build_entry_card(self, icon: str, title: str, body: str, button_text: str) -> tuple[QFrame, QLabel, QPushButton]:
        """新手導覽／混音實戰教學的入口卡片（同一種樣子）：圖示、標題、說明、做過了沒、開始按鈕。"""
        card = widgets.styled_frame(
            f"background-color: {theme.PANEL}; border: 1px solid {theme.BORDER_ACCENT}; border-radius: 14px;"
        )
        row = QHBoxLayout(card)
        row.setContentsMargins(18, 16, 18, 16)
        row.setSpacing(14)
        row.addWidget(widgets.icon_badge(icon, size=40, font_size=17), 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(4)
        col.addWidget(_label(title, theme.TEXT_PRIMARY, 17, bold=True))
        col.addWidget(_label(body, theme.TEXT_SECONDARY, 14))
        status = _label("", theme.ACCENT2, 14)
        col.addWidget(status)
        row.addLayout(col, 1)
        button = widgets.gradient_button(button_text)
        row.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        return card, status, button

    def _build_tour_card(self) -> QFrame:
        card, self.tour_status_label, self.start_tour_button = self._build_entry_card(
            "🧭", TOUR_CARD_TITLE, TOUR_CARD_BODY, TOUR_CARD_BUTTON)
        self.start_tour_button.clicked.connect(self.start_tour_requested.emit)
        return card

    def _build_practice_card(self) -> QFrame:
        """混音實戰教學的入口（2026-11-30 使用者要的：可以重新開始，旁邊顯示做過了沒，跟新手導覽一樣）。"""
        card, self.practice_status_label, self.start_practice_button = self._build_entry_card(
            "🎛", PRACTICE_CARD_TITLE, PRACTICE_CARD_BODY, PRACTICE_CARD_BUTTON)
        self.start_practice_button.clicked.connect(self.start_practice_requested.emit)
        return card

    def _build_mode_note(self) -> QFrame:
        bar = widgets.styled_frame(
            f"background-color: rgba(155, 107, 255, 0.08); border: 1px solid {theme.BORDER}; border-radius: 12px;"
        )
        row = QHBoxLayout(bar)
        row.setContentsMargins(16, 12, 16, 12)
        row.setSpacing(10)
        icon = QLabel("💡")
        icon.setStyleSheet(f"font-size: {theme.fs(16)}px; background: transparent;")
        row.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(_label(TUTORIAL_MODE_NOTE, theme.TEXT_SECONDARY, 14))
        self.mode_state_label = _label("", theme.TEXT_MUTED, 14, bold=True)
        col.addWidget(self.mode_state_label)
        row.addLayout(col, 1)
        return bar

    def _build_topic_list(self) -> QFrame:
        card = widgets.styled_frame(f"background-color: {theme.PANEL}; border-radius: 14px;")
        col = QVBoxLayout(card)
        col.setContentsMargins(10, 12, 10, 12)
        col.setSpacing(4)
        col.addWidget(_label("主題", theme.TEXT_MUTED, 14, bold=True))
        self._topic_group = QButtonGroup(self)
        self._topic_group.setExclusive(True)
        for i, topic in enumerate(TOPICS, start=1):
            btn = QPushButton(f"{i}. {topic.title}")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(
                f"QPushButton {{ background: transparent; color: {theme.TEXT_SECONDARY}; border: 1px solid transparent; "
                f"border-radius: 8px; padding: 7px 10px; text-align: left; font-size: {theme.fs(14)}px; }}"
                f"QPushButton:hover {{ color: {theme.TEXT_PRIMARY}; border-color: {theme.BORDER}; }}"
                f"QPushButton:checked {{ background-color: rgba(155, 107, 255, 0.16); color: {theme.TEXT_PRIMARY}; "
                f"border-color: {theme.BORDER_ACCENT}; font-weight: bold; }}"
            )
            btn.clicked.connect(lambda _c=False, t=topic.id: self.show_topic(t))
            self._topic_group.addButton(btn)
            self.topic_buttons[topic.id] = btn
            col.addWidget(btn)
        # 寬度照最長的主題（粗體）算，選中變粗體時清單不會變寬、右邊不會跳
        bold = QFont(theme.FONT_FAMILY)
        bold.setBold(True)
        bold.setPixelSize(theme.fs(14))
        fm = QFontMetrics(bold)
        widest = max(fm.horizontalAdvance(b.text()) for b in self.topic_buttons.values())
        card.setFixedWidth(widest + 2 * 10 + 2 * 11 + 4)
        return card

    def _build_detail_card(self) -> QFrame:
        card = widgets.styled_frame(f"background-color: {theme.PANEL}; border-radius: 14px;")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(24, 20, 24, 22)
        layout.setSpacing(10)
        self.topic_title = _label("", theme.TEXT_PRIMARY, 22, bold=True)
        layout.addWidget(self.topic_title)
        self.topic_purpose = _label("", theme.ACCENT2, 15, bold=True)
        layout.addWidget(self.topic_purpose)
        layout.addSpacing(4)
        layout.addWidget(_label("白話說明", theme.TEXT_MUTED, 14, bold=True))
        self._explain_col = QVBoxLayout()
        self._explain_col.setSpacing(8)
        layout.addLayout(self._explain_col)
        layout.addSpacing(4)
        layout.addWidget(_label("使用注意事項", theme.TEXT_MUTED, 14, bold=True))
        self._caution_col = QVBoxLayout()
        self._caution_col.setSpacing(6)
        layout.addLayout(self._caution_col)
        layout.addSpacing(6)
        goto_row = QHBoxLayout()
        goto_row.setSpacing(12)
        self.goto_button = widgets.outline_button("")
        self.goto_button.setStyleSheet(self.goto_button.styleSheet() + "QPushButton { text-align: center; }")
        self.goto_button.clicked.connect(self._on_goto)
        goto_row.addWidget(self.goto_button, 0, Qt.AlignmentFlag.AlignTop)
        self.goto_note = _label("", theme.TEXT_MUTED, 14)
        goto_row.addWidget(self.goto_note, 1)
        goto_row.addStretch()  # 說明藏起來時，按鈕維持原本的寬度（不撐滿整排）
        layout.addLayout(goto_row)
        layout.addStretch()
        return card

    # ── 內容 ──────────────────────────────────────────────

    def _render_topic(self) -> None:
        topic = self._topic
        btn = self.topic_buttons.get(topic.id)
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)
        self.topic_title.setText(topic.title)
        self.topic_purpose.setText(f"用途：{topic.purpose}")
        _clear(self._explain_col)
        for paragraph in topic.explain.split("\n"):
            self._explain_col.addWidget(_label(paragraph, theme.TEXT_PRIMARY, 15))
        _clear(self._caution_col)
        for caution in topic.cautions:
            row = QHBoxLayout()
            row.setSpacing(8)
            dot = QLabel("•")
            dot.setStyleSheet(f"color: {theme.ACCENT2}; font-size: {theme.fs(15)}px; background: transparent;")
            row.addWidget(dot, 0, Qt.AlignmentFlag.AlignTop)
            row.addWidget(_label(caution, theme.TEXT_SECONDARY, 14), 1)
            self._caution_col.addLayout(row)
        self._refresh_goto()

    def _refresh_goto(self) -> None:
        goto = self._topic.goto
        if not goto:
            self.goto_button.hide()
            self.goto_note.hide()
            return
        kind, arg, text = goto
        reason = self._goto_checker(kind, arg)
        self.goto_button.setText(f"{text}  ›")
        self.goto_button.setEnabled(not reason)
        self.goto_button.setToolTip(reason or text)
        self.goto_button.show()
        self.goto_note.setText(reason)
        self.goto_note.setVisible(bool(reason))

    def _on_goto(self) -> None:
        goto = self._topic.goto
        if goto and not self._goto_checker(goto[0], goto[1]):
            self.goto_requested.emit(goto[0], goto[1])

    def _refresh_tour_status(self) -> None:
        self.tour_status_label.setText(TOUR_STATUS_DONE if self._tour_done() else TOUR_STATUS_TODO)
        self.practice_status_label.setText(PRACTICE_STATUS_DONE if self._practice_done() else PRACTICE_STATUS_TODO)

    def _refresh_mode_note(self, _on: bool | None = None) -> None:
        on = tutorial_mode().is_enabled()
        self.mode_state_label.setText(TUTORIAL_MODE_ON if on else TUTORIAL_MODE_OFF)
        self.mode_state_label.setStyleSheet(
            f"color: {theme.ACCENT2 if on else theme.TEXT_MUTED}; font-size: {theme.fs(14)}px; font-weight: bold; "
            f"background: transparent;"
        )
