"""
設定頁面。

音訊設定（主音量／輸出裝置／輸入裝置／Buffer Size／取樣率）目前先存進 QSettings，
之後接上真正的音訊引擎時直接讀取這些值即可。
介面設定（顯示模式／解析度）點擊「套用」後會立即真的套用到主視窗（全螢幕／
無邊框全螢幕／視窗＋解析度），不是假的下拉選單。
「AI 混音建議」（2026-10-29）：OpenRouter API 金鑰（儲存／測試連線／清除），跟「開發者模式」一樣按了就生效，
不走「套用／返回」。連線與金鑰的規則見 `ui/ai_client.py`。
"""

from __future__ import annotations

from PySide6.QtCore import QSettings, Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .. import ai_client, theme, widgets

try:
    import sounddevice as sd
except Exception:  # pragma: no cover - 防禦性處理，沒有音效裝置的環境也要能開啟設定頁
    sd = None

BUFFER_SIZES = ["64", "128", "256", "512", "1024", "2048", "4096"]
SAMPLE_RATES = ["44100 Hz", "48000 Hz", "88200 Hz", "96000 Hz", "192000 Hz"]

# 輸出裝置清單的第一項：不綁定特定裝置，永遠用「現在的」Windows 預設輸出（見
# `PlaybackEngine.follows_system_default()`）。存進 QSettings 的就是這串文字。
FOLLOW_SYSTEM_DEFAULT = "系統預設（跟隨 Windows）"

# 下載版內建了開發者的金鑰（`ai_client.bundled_api_key()`，2026-11-04 試做版）時，設定頁 AI 區的說明
BUNDLED_KEY_TEXT = "這個試做版內建了開發者提供的金鑰，不用申請就能用 AI 助理（所有測試者共用每天的免費次數）。也可以貼上自己的金鑰，自己的優先。"

DISPLAY_MODES = ["全螢幕", "無邊框全螢幕", "視窗"]
DISPLAY_MODE_KEYS = {"全螢幕": "fullscreen", "無邊框全螢幕": "borderless", "視窗": "windowed"}

RESOLUTIONS = [
    "1280 x 720",
    "1366 x 768",
    "1600 x 900",
    "1920 x 1080",
    "2560 x 1440",
    "3840 x 2160",
]

DEFAULTS = {
    "master_volume": 80,
    "buffer_size": "512",
    "sample_rate": "44100 Hz",
    "display_mode": "全螢幕",
    "resolution": "1920 x 1080",
}


def _font_size_label(offset: int) -> str:
    return next((name for name, o in theme.FONT_SIZE_CHOICES if o == offset), theme.FONT_SIZE_CHOICES[-1][0])


def _font_size_offset(label: str) -> int:
    return next((o for name, o in theme.FONT_SIZE_CHOICES if name == label), theme.DEFAULT_FONT_OFFSET)


def _int_or(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _list_devices(direction: str) -> list[str]:
    """回傳真實系統音訊裝置名稱。direction 為 'output' 或 'input'。

    Windows上同一個實體裝置常常會透過好幾種音訊API（MME／DirectSound／
    WASAPI／WDM-KS）各回報一次，其中較舊的API還會把名稱截斷，導致清單
    裡出現一堆看似不同、其實是同一顆裝置的重複項目。這裡先去除完全重複
    的名稱，再把「是另一個完整名稱前綴」的截斷版本濾掉。
    """
    if sd is None:
        return ["系統預設裝置"]

    channel_key = "max_output_channels" if direction == "output" else "max_input_channels"
    try:
        raw: list[str] = []
        seen: set[str] = set()
        for d in sd.query_devices():
            if d.get(channel_key, 0) > 0:
                name = d["name"].strip()
                if name not in seen:
                    seen.add(name)
                    raw.append(name)

        names = [
            name for name in raw
            if not any(other != name and other.startswith(name) for other in raw)
        ]
        return names or ["系統預設裝置"]
    except Exception:
        return ["系統預設裝置"]


def _default_device(devices: list[str], direction: str) -> str:
    if sd is not None:
        try:
            idx = sd.default.device[0 if direction == "input" else 1]
            name = sd.query_devices(idx)["name"].strip()
            for full in devices:
                if full == name or full.startswith(name):
                    return full
        except Exception:
            pass
    return devices[0]


class SettingsPage(QWidget):
    """
    display_apply_requested(mode_key, resolution)：
    使用者按下「套用」時，把顯示模式／解析度交給 MainWindow 實際套用到視窗。

    back_requested：使用者按下「返回」時發出，由 MainWindow 決定要回到哪一頁
    （回到進入設定頁之前所在的那一頁）。
    """

    display_apply_requested = Signal(str, str)
    back_requested = Signal()
    # 「開發者模式」核選方塊。跟音訊／介面設定不同，不走「套用／返回」流程——
    # 一勾一取消都是立即生效，由 MainWindow 接手開關常駐的開發者工具視窗。
    developer_mode_toggled = Signal(bool)

    def __init__(self, settings: QSettings | None = None,
                 client: ai_client.OpenRouterClient | None = None) -> None:
        super().__init__()
        self._settings = settings if settings is not None else QSettings("MixMentor", "MixMentor")
        self._ai_client = client if client is not None else ai_client.shared_client()
        self._ai_test: ai_client.ConnectionTest | None = None
        self._output_devices = [FOLLOW_SYSTEM_DEFAULT] + [
            name for name in _list_devices("output") if name != "系統預設裝置"
        ]
        self._input_devices = _list_devices("input")
        self._saved_snapshot: dict = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._build_scroll_area())

        self._load()

    # ── 版面建構 ────────────────────────────────────────

    def _build_scroll_area(self) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setObjectName("settingsScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet(
            f"QScrollArea#settingsScroll {{ background-color: {theme.BG_MAIN}; }}"
        )

        content = widgets.styled_frame(f"background-color: {theme.BG_MAIN};")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(36, 32, 36, 32)
        # 靠上用結尾的 stretch，不用 setAlignment(AlignTop)：那樣卡片高度只照換行文字的 sizeHint（估兩行）算，
        # AI 測試連線的多行結果會被壓扁切掉（CLAUDE.md「重要的坑」第 29 點）。
        # 置中用兩側 stretch，不用 addWidget(..., AlignHCenter)：給了對齊的元件，高度是照「整排的寬度」
        # 算的（不是卡片自己的 640），字放大之後換行的說明文字會少算一兩行、被切掉（2026-11-02）
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self._build_card())
        row.addStretch(1)
        layout.addLayout(row)
        layout.addStretch(1)

        scroll.setWidget(content)
        return scroll

    def _build_card(self) -> QWidget:
        card = widgets.styled_frame(
            f"background-color: {theme.PANEL}; border: 1px solid {theme.BORDER}; "
            f"border-radius: 16px;"
        )
        card.setFixedWidth(640)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)

        title = QLabel("設定")
        title.setStyleSheet(
            f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(24)}px; font-weight: bold;"
        )
        layout.addWidget(title)
        layout.addWidget(widgets.divider())

        layout.addWidget(widgets.section_label("音訊設定"))
        layout.addLayout(self._build_volume_row())
        layout.addLayout(self._build_row("輸出裝置", self._build_output_device_box()))
        layout.addLayout(self._build_row("輸入裝置", self._build_input_device_box()))
        layout.addLayout(self._build_row("Buffer Size", self._build_buffer_box()))
        layout.addLayout(self._build_row("取樣率", self._build_sample_rate_box()))

        layout.addWidget(widgets.divider())

        layout.addWidget(widgets.section_label("介面設定"))
        layout.addLayout(self._build_row("顯示模式", self._build_display_mode_box()))
        layout.addLayout(self._build_row("解析度", self._build_resolution_box()))
        layout.addLayout(self._build_row("字體大小（重新開啟 App 後生效）", self._build_font_size_box()))

        layout.addSpacing(4)
        layout.addLayout(self._build_button_row())

        self._status_label = QLabel("")
        self._status_label.setStyleSheet(f"color: {theme.ACCENT2}; font-size: {theme.fs(14)}px;")
        layout.addWidget(self._status_label)

        layout.addWidget(widgets.divider())
        layout.addWidget(widgets.section_label("AI 混音建議"))
        layout.addLayout(self._build_ai_section())

        layout.addWidget(widgets.divider())
        layout.addWidget(widgets.section_label("開發者"))
        layout.addLayout(self._build_developer_row())

        return card

    def _build_row(self, label_text: str, control: QWidget) -> QVBoxLayout:
        col = QVBoxLayout()
        col.setSpacing(6)
        col.addWidget(widgets.field_label(label_text))
        col.addWidget(control)
        return col

    def _build_volume_row(self) -> QVBoxLayout:
        col = QVBoxLayout()
        col.setSpacing(6)
        col.addWidget(widgets.field_label("主音量"))

        row = QHBoxLayout()
        row.setSpacing(12)
        self._volume_slider = widgets.slider(0, 100, DEFAULTS["master_volume"])
        self._volume_readout = QLabel(f"{DEFAULTS['master_volume']}%")
        self._volume_readout.setStyleSheet(
            f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(14)}px;"
        )
        readout_font = QFont(self._volume_readout.font())
        readout_font.setPixelSize(theme.fs(14))
        self._volume_readout.setFixedWidth(QFontMetrics(readout_font).horizontalAdvance("100%") + 2)
        self._volume_slider.valueChanged.connect(
            lambda v: self._volume_readout.setText(f"{v}%")
        )
        row.addWidget(self._volume_slider, 1)
        row.addWidget(self._volume_readout)
        col.addLayout(row)
        return col

    def _build_output_device_box(self) -> QComboBox:
        self._output_box = widgets.combo_box(self._output_devices)
        return self._output_box

    def _build_input_device_box(self) -> QComboBox:
        self._input_box = widgets.combo_box(self._input_devices)
        return self._input_box

    def _build_buffer_box(self) -> QComboBox:
        self._buffer_box = widgets.combo_box(BUFFER_SIZES, DEFAULTS["buffer_size"])
        return self._buffer_box

    def _build_sample_rate_box(self) -> QComboBox:
        self._sample_rate_box = widgets.combo_box(SAMPLE_RATES, DEFAULTS["sample_rate"])
        return self._sample_rate_box

    def _build_display_mode_box(self) -> QComboBox:
        self._display_mode_box = widgets.combo_box(DISPLAY_MODES, DEFAULTS["display_mode"])
        self._display_mode_box.currentTextChanged.connect(self._on_display_mode_changed)
        return self._display_mode_box

    def _build_resolution_box(self) -> QComboBox:
        self._resolution_box = widgets.combo_box(RESOLUTIONS, DEFAULTS["resolution"])
        return self._resolution_box

    def _build_font_size_box(self) -> QComboBox:
        """字體大小（2026-11-02）：標準／大（+2）／特大（+4，預設）。全 App 的字級在建畫面時算好，所以要重開才生效。"""
        self._font_size_box = widgets.combo_box([name for name, _o in theme.FONT_SIZE_CHOICES],
                                                _font_size_label(theme.DEFAULT_FONT_OFFSET))
        return self._font_size_box

    def _build_button_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        apply_btn = widgets.gradient_button("套用")
        apply_btn.clicked.connect(self._on_apply)
        back_btn = widgets.outline_button("返回")
        back_btn.clicked.connect(self._on_back)
        row.addWidget(apply_btn)
        row.addStretch()
        row.addWidget(back_btn)
        return row

    def _build_developer_row(self) -> QVBoxLayout:
        col = QVBoxLayout()
        col.setSpacing(6)

        row = QHBoxLayout()
        self._developer_checkbox = widgets.checkbox("開發者模式")
        self._developer_checkbox.toggled.connect(self._on_developer_toggled)
        row.addWidget(self._developer_checkbox)
        row.addStretch()
        col.addLayout(row)

        hint = QLabel(
            "勾選後立即開啟一個常駐（永遠置頂）的開發者工具視窗，顯示即時 App 狀態；"
            "取消勾選或直接關閉該視窗即停用。此選項不受「套用／返回」影響。"
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px;")
        col.addWidget(hint)
        return col

    def _build_ai_section(self) -> QVBoxLayout:
        col = QVBoxLayout()
        col.setSpacing(8)
        col.addWidget(widgets.field_label("OpenRouter API 金鑰"))

        key_row = QHBoxLayout()
        key_row.setSpacing(10)
        self._ai_key_edit = widgets.line_edit("貼上金鑰（sk-or-v1-…）")
        self._ai_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._ai_show_btn = widgets.outline_button("顯示")
        self._ai_show_btn.setCheckable(True)
        self._ai_show_btn.toggled.connect(self._on_ai_show_toggled)
        key_row.addWidget(self._ai_key_edit, 1)
        key_row.addWidget(self._ai_show_btn)
        col.addLayout(key_row)

        button_row = QHBoxLayout()
        button_row.setSpacing(10)
        self._ai_save_btn = widgets.outline_button("儲存金鑰")
        self._ai_save_btn.clicked.connect(self._on_ai_save)
        self._ai_test_btn = widgets.outline_button("測試連線")
        self._ai_test_btn.clicked.connect(self._on_ai_test)
        self._ai_clear_btn = widgets.outline_button("清除金鑰")
        self._ai_clear_btn.clicked.connect(self._on_ai_clear)
        button_row.addWidget(self._ai_save_btn)
        button_row.addWidget(self._ai_test_btn)
        button_row.addWidget(self._ai_clear_btn)
        button_row.addStretch()
        col.addLayout(button_row)

        # 純文字：模型名稱、OpenRouter 的錯誤原文裡有 < > 也不會被當成 HTML
        self._ai_status = QLabel("")
        self._ai_status.setTextFormat(Qt.TextFormat.PlainText)
        self._ai_status.setWordWrap(True)
        self._ai_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        col.addWidget(self._ai_status)
        self._ai_detail = QLabel("")
        self._ai_detail.setTextFormat(Qt.TextFormat.PlainText)
        self._ai_detail.setWordWrap(True)
        self._ai_detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._ai_detail.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px;")
        col.addWidget(self._ai_detail)

        link = f'<a style="color: {theme.ACCENT2};" href="{ai_client.KEYS_PAGE_URL}">openrouter.ai/keys</a>'
        hint = QLabel(
            f"到 {link} 免費申請金鑰。只會使用免費模型：沒儲值的帳號每天 50 次、每分鐘 20 次，"
            "「測試連線」會用掉 1 次。金鑰存在這台電腦的 App 設定裡（Windows 登錄檔，沒有加密），"
            "不會存進專案檔。這一區按了就生效，不受「套用／返回」影響。"
        )
        hint.setWordWrap(True)
        hint.setOpenExternalLinks(True)
        hint.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px;")
        col.addWidget(hint)
        return col

    # ── AI 混音建議：金鑰 ───────────────────────────────

    def _set_ai_status(self, text: str, kind: str = "info", detail: str = "") -> None:
        """kind：ok（薄荷綠）／error（紅）／info（灰）。`detail`：OpenRouter 的原文，小字顯示在下面。"""
        color = {"ok": theme.ACCENT2, "error": theme.DANGER_TEXT}.get(kind, theme.TEXT_SECONDARY)
        self._ai_status.setStyleSheet(f"color: {color}; font-size: {theme.fs(14)}px;")
        self._ai_status.setText(text)
        self._ai_status.setVisible(bool(text))
        self._ai_detail.setText(f"OpenRouter：{detail[:200]}" if detail else "")
        self._ai_detail.setVisible(bool(detail))

    def _load_ai_key(self) -> None:
        self._ai_key_edit.setText(ai_client.stored_api_key(self._settings))  # 只放使用者自己存的，內建的不顯示
        source = ai_client.api_key_source(self._settings)
        if source == "env":
            self._set_ai_status(f"目前使用環境變數 {ai_client.ENV_API_KEY} 的金鑰。")
        elif source == "bundled":
            self._set_ai_status(BUNDLED_KEY_TEXT)
        else:
            self._set_ai_status("")

    def _on_ai_show_toggled(self, shown: bool) -> None:
        self._ai_key_edit.setEchoMode(QLineEdit.EchoMode.Normal if shown else QLineEdit.EchoMode.Password)
        self._ai_show_btn.setText("隱藏" if shown else "顯示")

    def _on_ai_save(self) -> None:
        key = ai_client.clean_api_key(self._ai_key_edit.text())
        problem = ai_client.check_api_key(key)
        if problem:
            self._set_ai_status(problem, "error")
            return
        ai_client.save_api_key(key, self._settings)
        self._ai_key_edit.setText(key)
        if ai_client.looks_like_openrouter_key(key):
            self._set_ai_status("✓ 金鑰已儲存。按「測試連線」確認可以用。", "ok")
        else:
            self._set_ai_status(
                f"金鑰已儲存，但看起來不像 OpenRouter 的金鑰（通常是 {ai_client.KEY_PREFIX} 開頭），請再確認一次。",
                "error",
            )

    def _on_ai_clear(self) -> None:
        if not ai_client.stored_api_key(self._settings):
            self._ai_key_edit.clear()
            self._set_ai_status("沒有已儲存的金鑰。")
            return
        if not widgets.confirm_dialog(
            self, "清除已儲存的 API 金鑰？",
            "清除後要重新貼上金鑰才能用 AI 混音建議。OpenRouter 的金鑰只在建立時顯示一次，"
            "沒有另外留一份的話要重新申請。",
            confirm_text="清除", icon="🔑",
        ):
            return
        ai_client.clear_api_key(self._settings)
        self._ai_key_edit.clear()
        source = ai_client.api_key_source(self._settings)
        if source == "env":
            self._set_ai_status(f"已清除金鑰。之後會改用環境變數 {ai_client.ENV_API_KEY} 的金鑰。")
        elif source == "bundled":
            self._set_ai_status(f"已清除金鑰。{BUNDLED_KEY_TEXT}")
        else:
            self._set_ai_status("已清除金鑰。")

    # ── AI 混音建議：測試連線 ───────────────────────────

    def _on_ai_test(self) -> None:
        typed = ai_client.clean_api_key(self._ai_key_edit.text())
        if typed and typed != ai_client.stored_api_key(self._settings):
            self._set_ai_status("輸入框裡的金鑰還沒儲存，請先按「儲存金鑰」。", "error")
            return
        key = ai_client.api_key(self._settings)
        if not key:
            self._set_ai_status("還沒有金鑰：請先到 openrouter.ai/keys 申請，貼上後按「儲存金鑰」。", "error")
            return
        self._set_ai_busy(True)
        self._ai_test = ai_client.ConnectionTest(self._ai_client, key, self)
        self._ai_test.progress.connect(lambda text: self._set_ai_status(text))
        self._ai_test.finished.connect(self._on_ai_test_finished)
        self._ai_test.start()

    def _set_ai_busy(self, busy: bool) -> None:
        for btn in (self._ai_save_btn, self._ai_test_btn, self._ai_clear_btn):
            btn.setEnabled(not busy)
        self._ai_test_btn.setText("測試中…" if busy else "測試連線")

    def _on_ai_test_finished(self, report: ai_client.ConnectionReport) -> None:
        self._set_ai_busy(False)
        test, self._ai_test = self._ai_test, None
        if test is not None:
            test.deleteLater()
        if not report.ok:
            self._set_ai_status(f"✗ {report.error}", "error", report.detail)
            return
        lines = ["✓ 連線成功"]
        info = report.key_info
        if info is not None and info.free_remaining is not None and info.free_limit is not None:
            lines.append(f"今天的免費次數：剩 {info.free_remaining}／{info.free_limit} 次（台灣時間早上 8 點重置）")
        else:
            lines.append("今天的免費次數：OpenRouter 沒有回報")
        lines.append(f"對話用的模型：{report.text_model.name}")
        if report.image_model is not None:
            lines.append(f"看圖用的模型：{report.image_model.name}（之後擷取 magic.METER 畫面用）")
        else:
            lines.append("看圖用的模型：目前沒有可以看圖的免費模型")
        lines.append(f"模型這次花了 {report.reply_seconds:.1f} 秒回應")
        self._set_ai_status("\n".join(lines), "ok")

    def shutdown(self) -> None:
        """關 App 時：測試連線還在跑就取消。"""
        if self._ai_test is not None:
            self._ai_test.abort()

    # ── 顯示模式 → 解析度欄位只有「視窗」模式才可選 ──────

    def _on_display_mode_changed(self, text: str) -> None:
        self._resolution_box.setEnabled(text == "視窗")

    # ── 讀取 / 套用 / 取消 ──────────────────────────────

    def _current_values(self) -> dict:
        return {
            "master_volume": self._volume_slider.value(),
            "output_device": self._output_box.currentText(),
            "input_device": self._input_box.currentText(),
            "buffer_size": self._buffer_box.currentText(),
            "sample_rate": self._sample_rate_box.currentText(),
            "display_mode": self._display_mode_box.currentText(),
            "resolution": self._resolution_box.currentText(),
            "font_size": self._font_size_box.currentText(),
        }

    def _apply_values(self, values: dict) -> None:
        self._volume_slider.setValue(int(values.get("master_volume", DEFAULTS["master_volume"])))
        output_device = values.get("output_device")
        if output_device in self._output_devices:
            self._output_box.setCurrentText(output_device)
        input_device = values.get("input_device")
        if input_device in self._input_devices:
            self._input_box.setCurrentText(input_device)
        self._buffer_box.setCurrentText(values.get("buffer_size", DEFAULTS["buffer_size"]))
        self._sample_rate_box.setCurrentText(values.get("sample_rate", DEFAULTS["sample_rate"]))
        mode = values.get("display_mode", DEFAULTS["display_mode"])
        self._display_mode_box.setCurrentText(mode)
        self._resolution_box.setCurrentText(values.get("resolution", DEFAULTS["resolution"]))
        self._font_size_box.setCurrentText(values.get("font_size", _font_size_label(theme.DEFAULT_FONT_OFFSET)))
        self._on_display_mode_changed(mode)

    def _load(self) -> None:
        s = self._settings
        default_input = _default_device(self._input_devices, "input")
        values = {
            "master_volume": int(s.value("master_volume", DEFAULTS["master_volume"])),
            "output_device": s.value("output_device", FOLLOW_SYSTEM_DEFAULT),
            "input_device": s.value("input_device", default_input),
            "buffer_size": s.value("buffer_size", DEFAULTS["buffer_size"]),
            "sample_rate": s.value("sample_rate", DEFAULTS["sample_rate"]),
            "display_mode": s.value("display_mode", DEFAULTS["display_mode"]),
            "resolution": s.value("resolution", DEFAULTS["resolution"]),
            "font_size": _font_size_label(_int_or(s.value(theme.SETTINGS_FONT_OFFSET, theme.DEFAULT_FONT_OFFSET),
                                                  theme.DEFAULT_FONT_OFFSET)),
        }
        self._apply_values(values)
        self._saved_snapshot = values

        # 「開發者模式」不進 _saved_snapshot（不受套用／返回影響）。這裡只還原
        # 核選方塊的視覺勾選狀態；常駐視窗本身由 MainWindow 在啟動時依同一個
        # QSettings 值決定要不要開，所以這裡刻意不觸發 developer_mode_toggled。
        self._developer_checkbox.blockSignals(True)
        self._developer_checkbox.setChecked(s.value("developer_mode", False, type=bool))
        self._developer_checkbox.blockSignals(False)

        self._load_ai_key()  # 金鑰也不進 _saved_snapshot（按了就存，不受套用／返回影響）

    def _on_developer_toggled(self, checked: bool) -> None:
        self._settings.setValue("developer_mode", checked)
        self._settings.sync()
        self.developer_mode_toggled.emit(checked)

    def set_developer_mode(self, enabled: bool) -> None:
        """外部（例如使用者直接關閉開發者視窗）要求同步勾選狀態時呼叫。
        只更新核選方塊與 QSettings，不會反過來再觸發 developer_mode_toggled。"""
        if self._developer_checkbox.isChecked() == enabled:
            return
        self._developer_checkbox.blockSignals(True)
        self._developer_checkbox.setChecked(enabled)
        self._developer_checkbox.blockSignals(False)
        self._settings.setValue("developer_mode", enabled)
        self._settings.sync()

    def is_developer_mode(self) -> bool:
        return self._developer_checkbox.isChecked()

    def _on_apply(self) -> None:
        values = self._current_values()
        s = self._settings
        font_offset = _font_size_offset(values["font_size"])
        for key, value in values.items():
            if key == "font_size":  # 存成數字（main.py 啟動時讀）
                s.setValue(theme.SETTINGS_FONT_OFFSET, font_offset)
            else:
                s.setValue(key, value)
        s.sync()
        self._saved_snapshot = values
        restart = "；字體大小要重新開啟 App 才會改變" if font_offset != theme.FONT_OFFSET else ""
        self._status_label.setText(f"設定已套用 ✓{restart}")

        mode_key = DISPLAY_MODE_KEYS.get(values["display_mode"], "fullscreen")
        self.display_apply_requested.emit(mode_key, values["resolution"])

    def _on_back(self) -> None:
        self._apply_values(self._saved_snapshot)
        self._status_label.setText("")
        self.back_requested.emit()
