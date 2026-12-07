"""
「我的專案」頁面 —— 列出所有已存的混音專案（`ui/project_store.py` 管理的JSON存檔），
可以點「開啟」重新載入回開始混音頁的Step2繼續編輯，或刪除不要的專案。

純顯示／導覽邏輯：實際的「重新匯入音訊＋還原音量/靜音/offset/EQ」由
`MixPage.open_project()` 負責，這裡只發 `open_project_requested(project_id)` 訊號，
由 `MainWindow` 接手切換到「mix」分頁＋呼叫 `MixPage.open_project()`。
"""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLayout, QScrollArea, QVBoxLayout, QWidget

from .. import project_store, theme, widgets

SLOT_LABELS = {"instrumental": "伴奏", "vocal": "人聲"}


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


def _track_summary(tracks: dict) -> str:
    parts = []
    for slot in ("instrumental", "vocal"):
        path = (tracks.get(slot) or {}).get("path", "")
        name = Path(path).name if path else "（未設定）"
        parts.append(f"{SLOT_LABELS[slot]}：{name}")
    return "　·　".join(parts)


def _has_missing_file(tracks: dict) -> bool:
    for slot in ("instrumental", "vocal"):
        path = (tracks.get(slot) or {}).get("path", "")
        if path and not Path(path).is_file():
            return True
    return False


class ProjectsPage(QWidget):
    """點「開啟」發出 open_project_requested(project_id)；空清單時的「開始混音」
    按鈕發出 navigate_requested("mix")，接法跟 HomePage 一致。"""

    open_project_requested = Signal(str)
    navigate_requested = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._build_scroll_area())
        self.on_activated()

    def _build_scroll_area(self) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setObjectName("projectsScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet(f"QScrollArea#projectsScroll {{ background-color: {theme.BG_MAIN}; }}")

        content = widgets.styled_frame(f"background-color: {theme.BG_MAIN};")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(36, 28, 36, 28)
        layout.setSpacing(18)

        title = widgets.GradientLabel("我的專案", size=28)
        subtitle = QLabel("開啟先前儲存的混音專案，繼續調整參數")
        subtitle.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(15)}px;")
        layout.addWidget(title)
        layout.addWidget(subtitle)

        self._list_col = QVBoxLayout()
        self._list_col.setSpacing(12)
        layout.addLayout(self._list_col)
        layout.addStretch()

        scroll.setWidget(content)
        return scroll

    # ── 對外：MainWindow 每次導覽進這頁都會呼叫，重新讀一次存檔清單 ──────

    def on_activated(self) -> None:
        self._refresh()

    def _refresh(self) -> None:
        _clear_layout(self._list_col)
        records = project_store.list_projects()
        if not records:
            self._list_col.addWidget(self._build_empty_state())
            return
        for record in records:
            self._list_col.addWidget(self._build_project_card(record))

    # ── 空清單狀態 ──────────────────────────────────────

    def _build_empty_state(self) -> QFrame:
        card = widgets.styled_frame(
            f"background-color: {theme.PANEL}; border: 1px solid {theme.BORDER}; border-radius: 16px;"
        )
        layout = QVBoxLayout(card)
        layout.setContentsMargins(28, 32, 28, 32)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        icon = QLabel("📁")
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setStyleSheet(f"font-size: {theme.fs(32)}px; background: transparent;")
        layout.addWidget(icon)

        text = QLabel("尚未有已儲存的專案")
        text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        text.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(15)}px; background: transparent;")
        layout.addWidget(text)

        go_btn = widgets.gradient_button(theme.button_text("▶", "開始混音", "   "))
        go_btn.clicked.connect(lambda: self.navigate_requested.emit("mix"))
        layout.addWidget(go_btn, alignment=Qt.AlignmentFlag.AlignHCenter)
        return card

    # ── 專案列表項目 ────────────────────────────────────

    def _build_project_card(self, record: dict) -> QFrame:
        project_id = record.get("id", "")
        name = record.get("name") or "未命名專案"
        tracks = record.get("tracks") or {}
        updated_at = record.get("updated_at", 0)

        card = widgets.styled_frame(
            f"background-color: {theme.PANEL}; border: 1px solid {theme.BORDER}; border-radius: 14px;"
        )
        row = QHBoxLayout(card)
        row.setContentsMargins(18, 14, 18, 14)
        row.setSpacing(14)

        row.addWidget(widgets.icon_badge("🎵", size=36, font_size=15))

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        name_label = QLabel(name)
        name_label.setStyleSheet(f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(16)}px; font-weight: bold;")
        meta_label = QLabel(f"最後編輯：{_format_updated_at(updated_at)}")
        meta_label.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px;")
        files_label = QLabel(_track_summary(tracks))
        files_label.setWordWrap(True)
        files_label.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(14)}px;")
        text_col.addWidget(name_label)
        text_col.addWidget(meta_label)
        text_col.addWidget(files_label)
        row.addLayout(text_col, 1)

        if _has_missing_file(tracks):
            warn = QLabel("⚠ 找不到原始音訊檔案")
            warn.setStyleSheet(
                f"color: {theme.DANGER_TEXT}; font-size: {theme.fs(14)}px; font-weight: bold; "
                f"background-color: rgba(240, 101, 90, 0.12); border-radius: 8px; padding: 4px 8px;"
            )
            row.addWidget(warn, alignment=Qt.AlignmentFlag.AlignVCenter)

        open_btn = widgets.outline_button("開啟  ›")
        open_btn.clicked.connect(lambda: self.open_project_requested.emit(project_id))
        row.addWidget(open_btn, alignment=Qt.AlignmentFlag.AlignVCenter)

        delete_btn = widgets.chevron_button("🗑")
        delete_btn.setToolTip("刪除專案")
        delete_btn.clicked.connect(lambda: self._on_delete(project_id, name))
        row.addWidget(delete_btn, alignment=Qt.AlignmentFlag.AlignVCenter)

        return card

    def _on_delete(self, project_id: str, name: str) -> None:
        if not widgets.confirm_dialog(
            self,
            "刪除專案",
            f"確定要刪除「{name}」嗎？此動作無法復原。",
            confirm_text="刪除",
            cancel_text="取消",
            icon="🗑",
        ):
            return
        project_store.delete_project(project_id)
        self._refresh()
