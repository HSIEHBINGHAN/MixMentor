"""
開發者模式常駐視窗。

在「設定」頁最下方勾選「開發者模式」後開啟。特性：
  - `Qt.Tool` + `WindowStaysOnTopHint`：永遠浮在主視窗上方、不佔工作列，接近
    DAW／繪圖軟體那種「常駐工具面板」。
  - 兩種檢視模式，用按鈕切換：
      ①「完整」（預設，每秒更新）：版本／環境、由外部注入的即時 App 狀態、
        以及已儲存的 QSettings 全部內容。
      ②「只看 De-Esser」（每 250ms 更新）：只顯示 De-Esser 調參相關的即時狀態
        （目前參數、即時偵測的 emphasis_db／衰減、amount 推導值、映射參考、
        `ui/effects.py` 的偵測係數／時間常數），對照 `DEESSER_TUNING.md` 調聽感。
  - 除了「一鍵開關所有插件」（2026-10-28，最上面那排：有插件開著 → 全部旁通；全部旁通 → 開回原本開著的
    那些，給「處理前 vs 處理後」A/B 比較用）和「重置新手教學」（2026-11-17，第二排：清掉新手導覽的紀錄、
    馬上跳出歡迎提示），其餘純檢視，不會改動任何 App 狀態。

關閉本視窗（按右上角 X）會發出 `closed` 訊號，由 `MainWindow` 接手把「設定」頁
的「開發者模式」勾選一起取消，兩邊狀態才不會不同步。
"""

from __future__ import annotations

import platform
from typing import Callable

from PySide6 import __version__ as PYSIDE_VERSION
from PySide6.QtCore import QSettings, Qt, QTimer, Signal, qVersion
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from . import APP_VERSION, theme, widgets
from .ai_client import SETTINGS_KEY_API_KEY, mask_key

REFRESH_MS = 1000
DEESSER_REFRESH_MS = 250  # 「只看 De-Esser」模式刷新快一點，衰減／emphasis 才跟得上齒音

# 外部注入的內容供應器型別：
#   state_provider   —— 回傳「App 狀態」區的欄位（欄位名 → 字串）
#   deesser_provider —— 回傳一串「(區塊標題, 該區塊欄位)」，依序畫出
StateProvider = Callable[[], "dict[str, str]"]
DeesserProvider = Callable[[], "list[tuple[str, dict[str, str]]]"]
#   plugin_counter  —— (開著的插件數, 插件總數)；還沒有混音可以開關時回傳 None
#   plugin_toggler  —— 一鍵開關所有插件（見 `Step2Workspace.toggle_all_plugins()`）
PluginCounter = Callable[[], "tuple[int, int] | None"]
PluginToggler = Callable[[], object]
#   onboarding_status   —— 新手導覽目前的狀態（一行文字）
#   onboarding_resetter —— 「重置新手教學」：清掉導覽紀錄、馬上跳出歡迎提示（見 `TourCoordinator.reset()`）
OnboardingStatus = Callable[[], str]
OnboardingResetter = Callable[[], object]


class DeveloperWindow(QWidget):
    """開發者工具常駐視窗。內容由 `MainWindow` 注入的兩個供應器提供（見上方型別
    註解）；本類別只負責排版、刷新節奏、兩種檢視模式的切換。"""

    closed = Signal()

    def __init__(
        self,
        parent: QWidget | None = None,
        state_provider: StateProvider | None = None,
        deesser_provider: DeesserProvider | None = None,
        plugin_counter: PluginCounter | None = None,
        plugin_toggler: PluginToggler | None = None,
        onboarding_status: OnboardingStatus | None = None,
        onboarding_resetter: OnboardingResetter | None = None,
    ) -> None:
        super().__init__(parent)
        self._state_provider = state_provider
        self._deesser_provider = deesser_provider
        self._plugin_counter = plugin_counter
        self._plugin_toggler = plugin_toggler
        self._onboarding_status = onboarding_status
        self._onboarding_resetter = onboarding_resetter
        self._deesser_only = False
        self._settings = QSettings("MixMentor", "MixMentor")

        self.setWindowTitle("MixMentor 開發者工具")
        # Tool：不佔工作列、永遠浮在主視窗上方；StaysOnTop：連其他 App 也蓋不住。
        self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
        self.resize(430, 540)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        # 一般 QWidget 不會照 QSS 畫背景，包一層 styled_frame 才有底色。
        body = widgets.styled_frame(f"background-color: {theme.BG_MAIN};")
        outer.addWidget(body)

        layout = QVBoxLayout(body)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)

        self._title = QLabel("開發者工具")
        self._title.setStyleSheet(
            f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(18)}px; font-weight: bold; "
            f"background: transparent;"
        )
        layout.addWidget(self._title)

        self._hint = QLabel()
        self._hint.setWordWrap(True)
        self._hint.setStyleSheet(
            f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px; background: transparent;"
        )
        layout.addWidget(self._hint)

        # 一鍵開關所有插件（2026-10-28）
        plugin_row = QHBoxLayout()
        plugin_row.setSpacing(10)
        self._plugins_label = QLabel()
        self._plugins_label.setStyleSheet(
            f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(14)}px; background: transparent;"
        )
        self._plugins_btn = widgets.outline_button(theme.button_text("⏻", "關閉所有插件"))
        self._plugins_btn.setToolTip(
            "有插件開著 → 全部旁通；全部旁通時 → 開回原本開著的那些。\n"
            "播放中也可以按，用來比較處理前／處理後的聲音。"
        )
        self._plugins_btn.clicked.connect(self._toggle_all_plugins)
        plugin_row.addWidget(self._plugins_label, 1)
        plugin_row.addWidget(self._plugins_btn)
        layout.addLayout(plugin_row)

        # 重置新手教學（2026-11-17）
        onboarding_row = QHBoxLayout()
        onboarding_row.setSpacing(10)
        self._onboarding_label = QLabel()
        self._onboarding_label.setWordWrap(True)
        self._onboarding_label.setStyleSheet(
            f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(14)}px; background: transparent;"
        )
        self._onboarding_btn = widgets.outline_button("↺  重置新手教學")
        self._onboarding_btn.setToolTip(
            "清掉新手導覽的紀錄（看完／跳過、「不再自動顯示」）和混音實戰教學的「做過了」，"
            "馬上跳出歡迎提示，跟第一次啟動一樣。\n"
            "只動這三個紀錄，引導教學模式、API 金鑰、其他設定都不會變。"
        )
        self._onboarding_btn.clicked.connect(self._reset_onboarding)
        self._onboarding_btn.setEnabled(onboarding_resetter is not None)
        onboarding_row.addWidget(self._onboarding_label, 1)
        onboarding_row.addWidget(self._onboarding_btn)
        layout.addLayout(onboarding_row)

        self._output = QPlainTextEdit()
        self._output.setReadOnly(True)
        self._output.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._output.setStyleSheet(
            f"QPlainTextEdit {{ background-color: {theme.PANEL}; color: {theme.TEXT_SECONDARY}; "
            f"border: 1px solid {theme.BORDER}; border-radius: 8px; padding: 8px; "
            f"font-family: Consolas, 'Courier New', monospace; font-size: {theme.fs(14)}px; }}"
        )
        layout.addWidget(self._output, 1)

        button_row = QHBoxLayout()
        button_row.setSpacing(10)
        self._mode_btn = widgets.outline_button("只看 De-Esser")
        self._mode_btn.clicked.connect(self._toggle_deesser_only)
        refresh_btn = widgets.outline_button("重新整理")
        refresh_btn.clicked.connect(self.refresh)
        copy_btn = widgets.outline_button("複製全部")
        copy_btn.clicked.connect(self._copy_to_clipboard)
        button_row.addWidget(self._mode_btn)
        button_row.addWidget(refresh_btn)
        button_row.addWidget(copy_btn)
        button_row.addStretch()
        layout.addLayout(button_row)

        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()

        self._sync_mode_chrome()
        self.refresh()

    # ── 檢視模式切換 ────────────────────────────────────

    def _toggle_deesser_only(self) -> None:
        self._deesser_only = not self._deesser_only
        self._timer.setInterval(DEESSER_REFRESH_MS if self._deesser_only else REFRESH_MS)
        self._sync_mode_chrome()
        self.refresh()

    def _sync_mode_chrome(self) -> None:
        """按鈕文字、標題、說明列跟著目前模式走。"""
        if self._deesser_only:
            self._mode_btn.setText("顯示全部")
            self._title.setText("開發者工具 · De-Esser")
            self._hint.setText(
                "只顯示 De-Esser 調參相關的即時狀態（每 250ms 更新）。對照 "
                "DEESSER_TUNING.md 調聽感；本視窗僅供檢視。"
            )
        else:
            self._mode_btn.setText("只看 De-Esser")
            self._title.setText("開發者工具")
            self._hint.setText(
                "即時 App 狀態快照（每秒更新）。除了「開關所有插件」「重置新手教學」，此視窗僅供檢視，不會改動任何設定。"
            )

    # ── 一鍵開關所有插件 ────────────────────────────────

    def _toggle_all_plugins(self) -> None:
        if self._plugin_toggler is not None:
            self._plugin_toggler()
        self._sync_plugin_row()

    def _sync_plugin_row(self) -> None:
        """「插件：x／y 開著」＋按鈕文字（有開著的 → 關閉所有插件；全部旁通 → 開啟所有插件）。"""
        counts = None
        if self._plugin_counter is not None:
            try:
                counts = self._plugin_counter()
            except Exception:  # noqa: BLE001 - 跟其他供應器一樣：讀不到就當作沒有
                counts = None
        if counts is None:
            self._plugins_label.setText("插件：進入混音（Step2）後才能開關")
            self._plugins_btn.setText(theme.button_text("⏻", "關閉所有插件"))
            self._plugins_btn.setEnabled(False)
            return
        on, total = counts
        self._plugins_label.setText(f"插件：{on}／{total} 個開著")
        self._plugins_btn.setText(theme.button_text("⏻", "關閉所有插件" if on else "開啟所有插件"))
        self._plugins_btn.setEnabled(total > 0)

    # ── 重置新手教學 ────────────────────────────────────

    def _reset_onboarding(self) -> None:
        if self._onboarding_resetter is not None:
            self._onboarding_resetter()
        self._sync_onboarding_row()

    def _sync_onboarding_row(self) -> None:
        text = "—"
        if self._onboarding_status is not None:
            try:
                text = self._onboarding_status()
            except Exception:  # noqa: BLE001 - 讀不到就顯示 —
                text = "—"
        self._onboarding_label.setText(f"新手教學：{text}")

    # ── 內容組裝 ────────────────────────────────────────

    @staticmethod
    def _section(lines: list[str], title: str, rows: dict[str, str]) -> None:
        lines.append(f"── {title} ──")
        if rows:
            width = max(len(k) for k in rows)
            for key, value in rows.items():
                lines.append(f"{key.ljust(width)} : {value}")
        else:
            lines.append("（無）")
        lines.append("")

    def refresh(self) -> None:
        self._sync_plugin_row()
        self._sync_onboarding_row()
        lines: list[str] = []
        if self._deesser_only:
            self._render_deesser(lines)
        else:
            self._render_full(lines)

        # 保留捲動位置，避免每次刷新都把畫面拉回頂端。
        scrollbar = self._output.verticalScrollBar()
        previous = scrollbar.value()
        self._output.setPlainText("\n".join(lines).rstrip())
        scrollbar.setValue(min(previous, scrollbar.maximum()))

    def _render_full(self, lines: list[str]) -> None:
        self._section(
            lines,
            "版本／環境",
            {
                "MixMentor": APP_VERSION,
                "Qt": qVersion(),
                "PySide6": PYSIDE_VERSION,
                "Python": platform.python_version(),
                "OS": platform.platform(),
            },
        )

        if self._state_provider is not None:
            try:
                provided = self._state_provider()
            except Exception as exc:  # 防禦性：狀態收集失敗不該讓整個視窗壞掉
                provided = {"（狀態收集失敗）": repr(exc)}
            self._section(lines, "App 狀態", provided)

        self._section(
            lines,
            "已儲存設定 (QSettings)",
            {key: self._setting_text(key) for key in sorted(self._settings.allKeys())},
        )

    def _setting_text(self, key: str) -> str:
        """API 金鑰只顯示遮過的樣子（這個視窗有「複製全部」，截圖／貼給別人時不會外流）。"""
        value = str(self._settings.value(key))
        return mask_key(value) if key == SETTINGS_KEY_API_KEY else value

    def _render_deesser(self, lines: list[str]) -> None:
        if self._deesser_provider is None:
            self._section(lines, "De-Esser", {"狀態": "無資料供應器"})
            return
        try:
            sections = self._deesser_provider()
        except Exception as exc:  # 防禦性：同 _render_full
            sections = [("（狀態收集失敗）", {"錯誤": repr(exc)})]
        if not sections:
            self._section(lines, "De-Esser", {"狀態": "尚未有可顯示的資料"})
            return
        for title, rows in sections:
            self._section(lines, title, rows)

    def _copy_to_clipboard(self) -> None:
        QApplication.clipboard().setText(self._output.toPlainText())

    # ── 關閉時通知外部 ──────────────────────────────────

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._timer.stop()
        self.closed.emit()
        super().closeEvent(event)
