"""
「開始混音」頁面 —— Step 1「選擇音訊」。

這是一個自包含的精靈（wizard）頁面：內部用 QStackedWidget 切換
Step1（選擇音訊，本次實作重點）／Step2（調整參數，暫時佔位），
跟 SettingsPage 一樣「一個 sidebar key = 一個自包含頁面」，不拆成多個
MainWindow 頁面字典項目。

音訊解碼／metadata／波形包絡線一律透過 ui.audio_io.load_audio() 取得，
在背景 QThread 執行避免卡住UI；讀取結果（LoadedAudio）不管是使用者手動
匯入還是選了範例，都走同一套「更新狀態 → 刷新畫面」流程。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from PySide6.QtCore import (
    QEvent, QObject, QPoint, QPointF, QRect, QSettings, QSize, QStandardPaths, Qt, QThread, QTimer, Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPolygonF, QTextLayout, QTextOption
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from .. import ai_client, project_store, theme, widgets
from ..ai_advisor import state_text
from ..audio_export import (
    DEFAULT_FORMAT_KEY,
    EXPORT_FORMATS,
    check_supported,
    format_by_key,
    resolve_export_target,
    safe_file_stem,
)
from ..app_paths import resource_dir
from ..audio_io import AudioLoadError, LoadedAudio, load_audio
from ..playback_engine import is_vst_key
from ..tutorial import tutorial_mode
from ..vst_host import VstLoadError
from .ai_chat import (
    AiChatPanel,
    AiContext,
    AiFloatingButton,
    AnalysisProgressDialog,
    AnalysisThread,
    GuideHighlight,
    place_overlay,
)
from .export_dialog import ExportProgressDialog, ExportResultDialog, ExportThread, format_description
from .mix_workspace import Step2Workspace

# 按鈕上的圖示照 `theme.BUTTON_ICONS`（2026-11-30 起關掉＝只有文字；改回 True 就是原本的「💾  儲存專案」…）
_SAVE_ICON, _EXPORT_ICON, _ANALYZE_ICON = "💾", "📤", "🔍"
_SAVE_BUTTON_DEFAULT_TEXT = theme.button_text(_SAVE_ICON, "儲存專案")
# 匯出音訊（2026-10-27）：在儲存專案右邊；只有 Step2（混音已經載入引擎）才能按
_EXPORT_BUTTON_TEXT = theme.button_text(_EXPORT_ICON, "匯出音訊")
# 混音頁窄的時候（使用者的 1060 寬），頂端那排先讓七個內建分頁全部放得下：兩顆按鈕改短的文字（tooltip 有全名）、
# 專案名稱欄從 220 縮窄（最窄 140）。見 `MixPage._fit_top_row()`。
_SAVE_BUTTON_SHORT_TEXT = theme.button_text(_SAVE_ICON, "儲存")
_EXPORT_BUTTON_SHORT_TEXT = theme.button_text(_EXPORT_ICON, "匯出")
_PROJECT_NAME_WIDTH = 220
_PROJECT_NAME_MIN_WIDTH = 140
_EXPORT_TIP = "匯出音訊：把目前的混音（兩軌＋所有效果器，跟播放時聽到的一樣）算成一個音檔，選擇存放位置後匯出"
_EXPORT_TIP_STEP1 = "匯出音訊：按「開始混音」進入調整參數之後才能匯出"
# 混音分析（2026-10-30）：在匯出音訊右邊。分析完由右下角的 AI 助理報告、給建議；詳細數字在側邊欄的「混音分析」頁
_ANALYZE_BUTTON_TEXT = theme.button_text(_ANALYZE_ICON, "混音分析")
_ANALYZE_BUTTON_SHORT_TEXT = theme.button_text(_ANALYZE_ICON, "分析")
_ANALYZE_TIP = "混音分析：分析目前的混音（跟匯出一樣把整首算一次），AI 助理會報告結果、給改善建議；詳細數字在「混音分析」頁"
_ANALYZE_TIP_STEP1 = "混音分析：按「開始混音」進入調整參數之後才能分析"
# 頂端那排的三段寬度：完整文字 → 短的文字 → 只剩圖示（`MixPage._fit_top_row()`）。按鈕不放圖示時（`theme.BUTTON_ICONS`
# 關著）第三段＝短的文字（沒有圖示可以剩）：還是放不下，分頁照字體放大時的規則搬到下面一行。
_TOP_ROW_LEVEL_FULL, _TOP_ROW_LEVEL_SHORT, _TOP_ROW_LEVEL_ICON = 0, 1, 2
SETTINGS_EXPORT_DIR = "export_dir"        # 上次匯出到哪個資料夾
SETTINGS_EXPORT_FORMAT = "export_format"  # 上次選的格式（`audio_export.EXPORT_FORMATS` 的 key）

# 開發時是專案資料夾；打包成下載版之後是 PyInstaller 解出來的資料夾（見 `ui.app_paths`）
EXAMPLES_DIR = resource_dir() / "assets" / "examples"
EXAMPLES_REGISTRY = EXAMPLES_DIR / "examples.json"

STEP_SUBTITLES = ["選擇你的音訊來源，開始 AI 引導式混音體驗", "調整效果器參數，即時預覽混音效果"]

# Step2右上角流程分頁列的標籤，六個都有真正內容（各自對應一個展開/收合的效果器面板，
# 見 `_StageTabs`）。順序＝訊號鏈順序：修飾EQ 接在去齒音之後、LA-2A（光學壓縮，流程6）
# 是使用者指定接在修飾EQ 之後的最後一段效果器；Reverb（流程4）是旁通軌道（send/return），
# 從 LA-2A 之後的訊號分出去再混回人聲。2026-10-24 加了「飽和」（Saturation，使用者指定放在 Reverb
# 之後）。這是預設順序；分頁可以拖曳改順序（見 `_StageTabs`）。
_STAGE_TAB_LABELS = ["刪減EQ", "壓縮", "去齒音", "修飾EQ", "LA-2A", "Reverb", "飽和"]
_TAB_PADDING_X = 11  # 分頁按鈕左右內距
# 外框＋外距每邊固定 2px：一般狀態是 1px 外框＋1px 外距，「使用中」是 2px 薄荷綠外框、沒有外距
# （2026-10-28），按鈕大小不隨狀態變。寬度跟以前（內距 12＋外框 1）一樣。
_TAB_FRAME = 2
_TAB_HEIGHT = 34
_TAB_ARROW_WIDTH = 24       # 分頁放不下時兩邊的 ‹ › 捲動鈕
_TAB_SCROLL_STEP = 120      # 按一下 ‹ › 捲多少
_TAB_EDGE_SCROLL = 28       # 拖曳到分頁列邊緣這麼近就自動捲
_TAB_MIN_VISIBLE = 160      # 分頁列最窄（扣掉兩個捲動鈕）
_TAB_VST_MAX_TEXT = 120     # VST 分頁文字（插件名稱）最寬，太長的省略
_TAB_DRAG_HINT = "點一下展開／收合面板；按住左右拖曳可改變處理順序（由左到右＝訊號流向）"

SLOT_LABELS = {"instrumental": "伴奏", "vocal": "人聲"}
SLOT_GLYPHS = {"instrumental": "🎵", "vocal": "🎤"}
SLOT_ACCENTS = {"instrumental": theme.ACCENT_BLUE, "vocal": theme.ACCENT}


def _clear_layout(layout: QLayout) -> None:
    """清空一個 layout 底下所有子項目（widget 或巢狀 layout），用於重畫動態內容。"""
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


def _format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    minutes, secs = divmod(total, 60)
    return f"{minutes:02d}:{secs:02d}"


def _format_meta(audio: LoadedAudio, sep: str = "   |   ") -> str:
    khz = audio.sample_rate / 1000
    khz_text = f"{khz:.1f}kHz" if khz % 1 else f"{khz:.0f}kHz"
    channel_text = {1: "Mono", 2: "Stereo"}.get(audio.channels, f"{audio.channels}ch")
    return sep.join((_format_duration(audio.duration_sec), khz_text, channel_text))


def _meta_label(audio: LoadedAudio) -> "_FitLabel":
    """「01:23   |   48kHz   |   Stereo」：放不下先改成緊湊的「01:23 | 48kHz | Stereo」，還是放不下才省略。"""
    return _FitLabel(_format_meta(audio), fallbacks=(_format_meta(audio, " | "),))


def _load_examples_registry() -> list[dict]:
    if not EXAMPLES_REGISTRY.is_file():
        return []
    try:
        data = json.loads(EXAMPLES_REGISTRY.read_text(encoding="utf-8"))
    except Exception:
        return []
    return data if isinstance(data, list) else []


class _AudioLoadThread(QThread):
    """背景執行緒解碼音訊，避免大檔案（尤其MP3）解碼時卡住UI。"""

    loaded = Signal(str, object)  # slot, LoadedAudio
    failed = Signal(str, str)  # slot, 錯誤訊息

    def __init__(self, slot: str, path: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._slot = slot
        self._path = path

    def run(self) -> None:  # noqa: N802 (Qt override)
        try:
            audio = load_audio(self._path)
        except AudioLoadError as exc:
            self.failed.emit(self._slot, str(exc))
        except Exception as exc:  # noqa: BLE001 - 一律轉成使用者看得懂的錯誤，不讓執行緒帶著例外消失
            self.failed.emit(self._slot, f"無法讀取此音訊檔案（{exc}）")
        else:
            self.loaded.emit(self._slot, audio)


class _WaveformSparkline(QWidget):
    """畫真實音訊振幅包絡線的迷你波形（左右對稱剪影），給「目前選擇」面板用。"""

    def __init__(self, color: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = color
        self._envelope = None
        self.setFixedHeight(26)
        self.setMinimumWidth(60)

    def set_envelope(self, envelope) -> None:
        self._envelope = envelope
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        env = self._envelope
        if env is None or len(env) < 2:
            return

        n = len(env)
        mid = h / 2
        amp = max(mid - 2, 1)
        top_points = [
            QPointF(i / (n - 1) * w, mid - amp * float(v)) for i, v in enumerate(env)
        ]
        bottom_points = [
            QPointF(i / (n - 1) * w, mid + amp * float(v))
            for i, v in reversed(list(enumerate(env)))
        ]
        polygon = QPolygonF(top_points + bottom_points)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self._color))
        painter.drawPolygon(polygon)


class _FitLabel(QLabel):
    """Step1 檔名／音訊資訊用的標籤：寬度夠時跟一般 QLabel 完全一樣（`max_lines > 1` 時照字詞換行），
    不夠時才換成 `fallbacks` 裡較短的寫法，再不夠就省略（…），完整文字放進 tooltip。

    重點是**最小寬只有「……」，不會把版面撐寬**：以前匯入卡片裡「01:23   |   48kHz   |   Stereo」那行
    （不換行，175px）讓卡片最小寬 303，Step1 載入範例後最小寬 1138，使用者 1060 寬的螢幕出現橫向捲軸
    （2026-10-20）；沒有空格的英文長檔名用 wordWrap 也斷不開，一樣會撐寬。QLabel 自己的文字一直是完整文字，
    sizeHint／heightForWidth 沿用它的算法（只有放不下時才改用實際畫出來的行數），寬螢幕的版面跟以前一樣。"""

    def __init__(self, text: str, max_lines: int = 1, fallbacks: tuple[str, ...] = (),
                 elide: Qt.TextElideMode = Qt.TextElideMode.ElideRight) -> None:
        super().__init__(text)
        self._max_lines = max(1, max_lines)
        self._candidates = (text, *fallbacks)
        self._elide = elide
        self._cache: dict[int, str | None] = {}  # 文字區寬度 -> 要畫的文字（None＝照 QLabel 原本畫）
        self._display: str | None = None
        self.setWordWrap(self._max_lines > 1)

    # ── 尺寸 ──

    def minimumSizeHint(self) -> QSize:  # noqa: N802 (Qt override)
        base = super().minimumSizeHint()
        return QSize(min(base.width(), self.fontMetrics().horizontalAdvance("……")), base.height())

    def heightForWidth(self, width: int) -> int:  # noqa: N802 (Qt override)
        display = self._display_for(width - self._h_extra())
        if display is None:
            return super().heightForWidth(width)
        return self._text_rect(display, 100000).height() + self._v_extra()

    def _h_extra(self) -> int:
        cm = self.contentsMargins()
        return cm.left() + cm.right() + 2 * self.margin()

    def _v_extra(self) -> int:
        cm = self.contentsMargins()
        return cm.top() + cm.bottom() + 2 * self.margin()

    def _text_rect(self, text: str, width: int, wrap: bool = False) -> QRect:
        flags = int(Qt.AlignmentFlag.AlignLeft) | (int(Qt.TextFlag.TextWordWrap) if wrap else 0)
        return self.fontMetrics().boundingRect(QRect(0, 0, max(1, width), 100000), flags, text)

    # ── 放不放得下 ──

    def _fits(self, text: str, width: int) -> bool:
        """照 QLabel 原本的排法（換行標籤＝照字詞換行）放得進 `width` 寬、`max_lines` 行以內嗎。"""
        rect = self._text_rect(text, width, wrap=self._max_lines > 1)
        max_h = self._text_rect("\n".join(["X"] * self._max_lines), 100000).height()
        return rect.width() <= width and rect.height() <= max_h

    def _display_for(self, width: int) -> str | None:
        if width not in self._cache:
            if len(self._cache) > 64:  # 一直拉視窗大小時不要無限長
                self._cache.clear()
            if self._fits(self._candidates[0], width):
                display = None
            else:
                display = next((t for t in self._candidates[1:] if self._fits(t, width)), None)
                if display is None:
                    display = self._wrap_and_elide(self._candidates[-1], width)
            self._cache[width] = display
        return self._cache[width]

    def _wrap_and_elide(self, text: str, width: int) -> str:
        """前 `max_lines - 1` 行照字詞換行（單字太長就從中間斷），剩下的塞進最後一行、放不下就省略。"""
        fm = self.fontMetrics()
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        lines: list[str] = []
        rest = text
        while len(lines) < self._max_lines - 1 and fm.horizontalAdvance(rest) > width:
            layout = QTextLayout(rest, self.font())
            layout.setTextOption(option)
            layout.beginLayout()
            line = layout.createLine()
            count = 0
            if line.isValid():
                line.setLineWidth(width)
                count = line.textLength()
            layout.endLayout()
            if count <= 0 or count >= len(rest):
                break
            lines.append(rest[:count].rstrip())
            rest = rest[count:].lstrip()
        lines.append(fm.elidedText(rest, self._elide, width))
        return "\n".join(lines)

    # ── 畫 ──

    def _update_display(self) -> None:
        self._display = self._display_for(self.contentsRect().width() - 2 * self.margin())
        self.setToolTip("" if self._display is None else self.text())
        self.update()

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().resizeEvent(event)
        self._update_display()

    def changeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._cache.clear()
            self._update_display()
            self.updateGeometry()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if self._display is None:
            super().paintEvent(event)
            return
        painter = QPainter(self)
        self.drawFrame(painter)
        rect = self.contentsRect().adjusted(self.margin(), self.margin(), -self.margin(), -self.margin())
        self.style().drawItemText(painter, rect, int(self.alignment()), self.palette(), self.isEnabled(),
                                  self._display, self.foregroundRole())


class _StageTabs(QWidget):
    """Step2「調整參數」右上角的流程分頁列，取代原本的1/2/3/4步驟精靈指示器（已移除）。
    Step1「選擇音訊」不顯示這排（`MixPage._go_to_step()`控制可見性），只有進到Step2
    才出現。「刪減EQ」「壓縮」「去齒音」「修飾EQ」「LA-2A」「Reverb」都有真正內容：點下去
    分別切換人聲軌 `_EQPanel`／`_CompressorPanel`／`_DeEsserPanel`／`_ModifyEQPanel`／
    `_LA2APanel`／`_ReverbPanel` 的展開/收合（見 `ui/pages/mix_workspace.py` 的
    `Step2Workspace.set_*_panel_expanded()`）。

    **這幾個效果器分頁彼此互斥**：點開其中一個會自動收合其他已展開的分頁，比較像
    真正的「分頁」（同一時間只顯示一個效果器面板），避免人聲軌卡片同時撐開多個
    面板變得過長。點擊目前已展開的分頁本身一樣會收合它（checkable 按鈕原生行為，
    不受互斥邏輯影響）。互斥用手動維護（不是 `QButtonGroup`，因為要支援「點目前
    選中的分頁會取消它」，radio 語意做不到）。

    **2026-10-20：分頁＝處理順序，可以拖曳＋VST 分頁**。由左到右就是人聲的處理順序（訊號流向）；
    按住分頁左右拖曳可以換位置（放開時發 `order_changed(list)`，`MixPage` 交給
    `Step2Workspace.set_chain_order()`）；點一下（沒拖）照舊是展開/收合。加了 VST
    （「偵測VST插件」頁勾選）會自動多一個分頁（`add_tab()`），移除就拿掉（`remove_tab()`）。
    分頁多到放不下時整排可以左右捲動（兩邊出現 ‹ ›、滑鼠滾輪也能捲），不會把頂端那排撐出視窗。

    **2026-10-28：使用中的插件有薄荷綠外框**（`set_running()`）。「使用中」＝開關開著、沒有旁通
    （`Step2Workspace.active_effect_keys()`；2026-11-02 起不管參數是不是預設值，以前 EQ 沒有增益、Reverb 混響量 0、
    飽和沒轉就不亮，新開始混音時看起來像沒在運作），不用點開就看得到哪些插件開著。"""

    eq_toggled = Signal(bool)
    compressor_toggled = Signal(bool)
    deesser_toggled = Signal(bool)
    modify_eq_toggled = Signal(bool)
    la2a_toggled = Signal(bool)
    reverb_toggled = Signal(bool)
    saturation_toggled = Signal(bool)
    panel_toggled = Signal(str, bool)   # 通用版（內建＋VST），key、展開嗎
    order_changed = Signal(list)        # 拖曳換了順序：新的 key 順序（左→右）

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # 高度固定：分頁搬到自己一行時（`MixPage._fit_top_row()`），頁面比視窗矮的話多的高度不要分給這一行
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(4)

        self._left_arrow = self._make_arrow("‹", -1)
        outer.addWidget(self._left_arrow)

        self._scroll = QScrollArea()
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setWidgetResizable(False)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self._scroll.viewport().setStyleSheet("background: transparent;")
        self._scroll.setFixedHeight(_TAB_HEIGHT)
        self._scroll.horizontalScrollBar().valueChanged.connect(lambda _v: self._update_arrows())
        self._inner = QWidget()
        self._inner.setStyleSheet("background: transparent;")
        self._row = QHBoxLayout(self._inner)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(6)
        self._scroll.setWidget(self._inner)
        outer.addWidget(self._scroll, 1)

        self._right_arrow = self._make_arrow("›", 1)
        outer.addWidget(self._right_arrow)

        # key -> checkable 分頁按鈕（內建七個＋VST）；`_order` 是目前由左到右的 key
        self._panel_btns: dict[str, QPushButton] = {}
        self._order: list[str] = []
        self._tooltips: dict[str, str] = {}
        self._running: set[str] = set()  # 使用中的插件（外框亮起來），見 `set_running()`
        # 拖曳狀態
        self._press_btn: QPushButton | None = None
        self._press_global = QPoint()
        self._dragging = False
        self._drag_start_order: list[str] = []
        self._eq_btn = self._make_panel_btn(_STAGE_TAB_LABELS[0], "eq")
        self._compressor_btn = self._make_panel_btn(_STAGE_TAB_LABELS[1], "compressor")
        self._deesser_btn = self._make_panel_btn(_STAGE_TAB_LABELS[2], "deesser")
        self._modify_eq_btn = self._make_panel_btn(_STAGE_TAB_LABELS[3], "modify_eq")
        self._la2a_btn = self._make_panel_btn(_STAGE_TAB_LABELS[4], "la2a")
        self._reverb_btn = self._make_panel_btn(_STAGE_TAB_LABELS[5], "reverb")
        self._saturation_btn = self._make_panel_btn(_STAGE_TAB_LABELS[6], "saturation")
        self._relayout()

    # ── 建分頁 ──────────────────────────────────────────

    def _make_arrow(self, glyph: str, direction: int) -> QPushButton:
        btn = QPushButton(glyph)
        btn.setFixedSize(_TAB_ARROW_WIDTH, _TAB_HEIGHT)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip("捲動分頁")
        btn.setStyleSheet(
            f"QPushButton {{ background-color: {theme.PANEL}; color: {theme.TEXT_SECONDARY}; "
            f"border: 1px solid {theme.BORDER}; border-radius: 8px; font-size: {theme.fs(16)}px; padding: 0; }}"
            f"QPushButton:hover {{ border-color: {theme.BORDER_ACCENT}; }}"
        )
        btn.clicked.connect(lambda: self._scroll_by(direction * _TAB_SCROLL_STEP))
        btn.setVisible(False)
        return btn

    def _make_panel_btn(self, label: str, name: str, tooltip: str = "", max_text: int | None = None) -> QPushButton:
        bold = QFont(self.font())
        bold.setPixelSize(theme.fs(14))
        bold.setBold(True)
        metrics = QFontMetrics(bold)
        text = label if max_text is None else metrics.elidedText(label, Qt.TextElideMode.ElideRight, max_text)
        btn = QPushButton(text)
        btn.setCheckable(True)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        # 固定尺寸：選中時字變粗體，按鈕寬度如果跟著字走，切換分頁時整排按鈕會左右挪幾 px
        # （插件面板統一規格「切換分頁版面不跳」的一部分）。寬度＝粗體字寬＋左右 padding＋外框／外距。
        btn.setFixedSize(metrics.horizontalAdvance(text) + 2 * (_TAB_PADDING_X + _TAB_FRAME), _TAB_HEIGHT)
        btn.toggled.connect(lambda checked, n=name: self._on_panel_toggled(n, checked))
        btn.installEventFilter(self)
        self._panel_btns[name] = btn
        self._tooltips[name] = tooltip
        self._order.append(name)
        self._row.addWidget(btn)
        # 加進看得到的分頁列時 Qt 是「之後」才顯示新按鈕：還沒顯示的按鈕不算進 sizeHint，`_relayout()` 量到的寬度
        # 少了這一顆，分頁就擠在一起疊住（2026-11-04 字體 +4、分頁在自己一行時加 VST 抓到的）。先顯示再量。
        btn.show()
        self._restyle(name)
        return btn

    def set_running(self, keys) -> None:
        """哪些插件正在處理聲音（使用中）：這些分頁的外框亮起來（薄荷綠 2px）。"""
        keys = set(keys)
        if keys == self._running:
            return
        changed = keys ^ self._running
        self._running = keys
        for key in changed:
            if key in self._panel_btns:
                self._restyle(key)

    def running(self) -> set[str]:
        return set(self._running)

    def _restyle(self, key: str) -> None:
        btn = self._panel_btns[key]
        running = key in self._running
        if not (self._dragging and btn is self._press_btn):  # 拖曳中的那顆維持虛線外框
            btn.setStyleSheet(self._tab_style(selected=btn.isChecked(), running=running))
        tip = self._tooltips.get(key, "")
        status = "● 使用中（開著，正在處理人聲）" if running else "○ 旁通（沒有處理人聲）"
        btn.setToolTip("\n".join(t for t in (tip, status, _TAB_DRAG_HINT) if t))

    def add_tab(self, key: str, label: str, tooltip: str = "") -> None:
        """加一個分頁（VST）。已經有了就不動。"""
        if key in self._panel_btns:
            return
        self._make_panel_btn(theme.button_text("🔌", label, " "), key, tooltip, max_text=_TAB_VST_MAX_TEXT)
        self._relayout()

    def remove_tab(self, key: str) -> None:
        btn = self._panel_btns.pop(key, None)
        if btn is None:
            return
        self._tooltips.pop(key, None)
        self._running.discard(key)
        self._order.remove(key)
        self._row.removeWidget(btn)
        btn.deleteLater()
        self._relayout()

    def order(self) -> list[str]:
        return list(self._order)

    def set_order(self, keys: list[str]) -> None:
        """照 `keys` 重排（不發訊號）。沒列到的分頁維持原本的相對順序排在後面。"""
        new = [k for k in keys if k in self._panel_btns]
        new += [k for k in self._order if k not in new]
        if new == self._order:
            return
        self._order = new
        for i, key in enumerate(new):
            self._row.insertWidget(i, self._panel_btns[key])
        self._relayout()

    # ── 點擊（展開/收合，互斥） ─────────────────────────

    def _signal_for(self, name: str) -> Signal | None:
        return {
            "eq": self.eq_toggled,
            "compressor": self.compressor_toggled,
            "deesser": self.deesser_toggled,
            "modify_eq": self.modify_eq_toggled,
            "la2a": self.la2a_toggled,
            "reverb": self.reverb_toggled,
            "saturation": self.saturation_toggled,
        }.get(name)

    def _emit_toggled(self, name: str, checked: bool) -> None:
        signal = self._signal_for(name)
        if signal is not None:
            signal.emit(checked)
        self.panel_toggled.emit(name, checked)

    def _on_panel_toggled(self, name: str, checked: bool) -> None:
        if checked:
            for other, obtn in self._panel_btns.items():
                if other != name and obtn.isChecked():
                    obtn.blockSignals(True)
                    obtn.setChecked(False)
                    obtn.blockSignals(False)
                    self._restyle(other)
                    self._emit_toggled(other, False)
            self._scroll.ensureWidgetVisible(self._panel_btns[name], 8, 0)
        self._restyle(name)
        self._emit_toggled(name, checked)

    def open_tab(self, key: str) -> bool:
        """點開某個分頁（跟使用者點一樣：其他分頁收合、面板展開；已經開著就不動）。AI 建議「帶我去調」用。"""
        btn = self._panel_btns.get(key)
        if btn is None:
            return False
        if not btn.isChecked():
            btn.setChecked(True)
        self._scroll.ensureWidgetVisible(btn, 8, 0)
        return True

    def reset(self) -> None:
        """`MixPage._on_start_mixing()`重新載入音軌時呼叫，讓分頁的勾選狀態跟
        `Step2Workspace.load_tracks()`內部把面板收合的行為同步（`blockSignals`
        不發訊號——面板本來就已經被`load_tracks()`收合了，不用再多送一次
        `set_*_panel_expanded(False)`）。"""
        for key, btn in self._panel_btns.items():
            btn.blockSignals(True)
            btn.setChecked(False)
            btn.blockSignals(False)
            self._restyle(key)

    # ── 拖曳換順序 ──────────────────────────────────────

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 (Qt override)
        if not isinstance(obj, QPushButton) or obj not in self._panel_btns.values():
            return super().eventFilter(obj, event)
        etype = event.type()
        if etype == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            self._press_btn = obj
            self._press_global = event.globalPosition().toPoint()
            self._dragging = False
            return False  # 按鈕照常顯示按下去的樣子
        if etype == QEvent.Type.MouseMove and self._press_btn is obj and event.buttons() & Qt.MouseButton.LeftButton:
            gpos = event.globalPosition().toPoint()
            if not self._dragging:
                if abs(gpos.x() - self._press_global.x()) < QApplication.startDragDistance():
                    return False
                self._dragging = True
                self._drag_start_order = list(self._order)
                obj.setDown(False)
                obj.setCursor(Qt.CursorShape.ClosedHandCursor)
                obj.setStyleSheet(self._drag_style(obj.isChecked()))
            self._drag_to(obj, gpos)
            return True
        if etype == QEvent.Type.MouseButtonRelease and self._press_btn is obj:
            self._press_btn = None
            if not self._dragging:
                return False  # 沒拖：一般的點擊（展開/收合）
            self._dragging = False
            obj.setDown(False)
            obj.setCursor(Qt.CursorShape.PointingHandCursor)
            self._restyle(next(k for k, b in self._panel_btns.items() if b is obj))
            if self._order != self._drag_start_order:
                self.order_changed.emit(list(self._order))
            return True  # 吃掉放開事件：拖曳不算點擊
        return False

    def _drag_to(self, btn: QPushButton, gpos: QPoint) -> None:
        """拖曳中：依滑鼠在分頁列裡的 x 決定被拖的分頁該排第幾個，跟其他分頁的中點比。"""
        vp = self._scroll.viewport().mapFromGlobal(gpos).x()
        if vp < _TAB_EDGE_SCROLL:
            self._scroll_by(-_TAB_EDGE_SCROLL // 2)
        elif vp > self._scroll.viewport().width() - _TAB_EDGE_SCROLL:
            self._scroll_by(_TAB_EDGE_SCROLL // 2)
        x = self._inner.mapFromGlobal(gpos).x()
        key = next(k for k, b in self._panel_btns.items() if b is btn)
        others = [k for k in self._order if k != key]
        index = sum(1 for k in others if self._panel_btns[k].geometry().center().x() < x)
        if others[:index] + [key] + others[index:] == self._order:
            return
        self._order = others[:index] + [key] + others[index:]
        self._row.insertWidget(index, btn)
        self._row.activate()  # 馬上排好，下一次滑鼠移動才拿得到新的位置

    # ── 放不下時左右捲動 ────────────────────────────────

    def _scroll_by(self, dx: int) -> None:
        bar = self._scroll.horizontalScrollBar()
        bar.setValue(bar.value() + dx)

    def wheelEvent(self, event) -> None:  # noqa: N802 (Qt override)
        bar = self._scroll.horizontalScrollBar()
        if bar.maximum() <= 0:
            event.ignore()  # 不用捲：交給外面（整頁）捲
            return
        delta = event.angleDelta().y() or event.angleDelta().x()
        self._scroll_by(-delta // 2)
        event.accept()

    def _relayout(self) -> None:
        self._inner.adjustSize()
        self.updateGeometry()
        self._update_arrows()

    def _content_width(self) -> int:
        return self._inner.sizeHint().width()

    def builtin_width(self) -> int:
        """只算內建分頁（不含 VST）排起來多寬：頂端那排放不放得下分頁就看這個（`MixPage._fit_top_row()`）。"""
        keys = [k for k in self._order if not is_vst_key(k)]
        return sum(self._panel_btns[k].minimumWidth() for k in keys) + self._row.spacing() * max(0, len(keys) - 1)

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt override)
        return QSize(self._content_width(), _TAB_HEIGHT)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 (Qt override)
        return QSize(min(self._content_width(), 2 * (_TAB_ARROW_WIDTH + 4) + _TAB_MIN_VISIBLE), _TAB_HEIGHT)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().resizeEvent(event)
        self._update_arrows()

    def _update_arrows(self) -> None:
        overflow = self._content_width() > self.width()
        self._left_arrow.setVisible(overflow)
        self._right_arrow.setVisible(overflow)
        if overflow:
            bar = self._scroll.horizontalScrollBar()
            self._left_arrow.setEnabled(bar.value() > 0)
            self._right_arrow.setEnabled(bar.value() < bar.maximum())

    @staticmethod
    def _drag_style(selected: bool) -> str:
        pad = f"padding: 0 {_TAB_PADDING_X}px;"
        bg = theme.GRADIENT_CSS if selected else theme.PANEL_ELEVATED
        return (
            f"QPushButton {{ background: {bg}; color: {'white' if selected else theme.TEXT_PRIMARY}; "
            f"border: 1px dashed {theme.ACCENT2}; margin: 1px; border-radius: 8px; {pad} font-size: {theme.fs(14)}px; "
            f"font-weight: {'bold' if selected else 'normal'}; }}"
        )

    @staticmethod
    def _tab_style(selected: bool, running: bool = False, disabled: bool = False) -> str:
        """`selected`＝面板展開中（漸層底、粗體）；`running`＝插件使用中（2px 薄荷綠外框）。外框＋外距每邊都是
        `_TAB_FRAME`，按鈕大小不隨狀態變（使用中 2px 外框；其他 1px 外框＋1px 外距，選中時外框透明）。"""
        pad = f"padding: 0 {_TAB_PADDING_X}px;"
        ring = (f"border: 2px solid {theme.ACCENT2}; margin: 0px;" if running
                else f"border: 1px solid {'transparent' if selected else theme.BORDER}; margin: 1px;")
        if disabled:
            return (
                f"QPushButton {{ background-color: {theme.PANEL}; color: {theme.TEXT_MUTED}; "
                f"border: 1px solid {theme.BORDER}; margin: 1px; border-radius: 8px; {pad} font-size: {theme.fs(14)}px; }}"
            )
        if selected:
            return (
                f"QPushButton {{ background: {theme.GRADIENT_CSS}; color: white; {ring} "
                f"border-radius: 8px; {pad} font-size: {theme.fs(14)}px; font-weight: bold; }}"
            )
        color = theme.TEXT_PRIMARY if running else theme.TEXT_SECONDARY
        hover = "" if running else f"QPushButton:hover {{ border-color: {theme.BORDER_ACCENT}; }}"
        return (
            f"QPushButton {{ background-color: {theme.PANEL_ELEVATED}; color: {color}; {ring} "
            f"border-radius: 8px; {pad} font-size: {theme.fs(14)}px; }}{hover}"
        )


def _accent_circle(glyph: str, color: str, size: int = 72) -> QFrame:
    frame = widgets.styled_frame(
        f"background-color: rgba({QColor(color).red()}, {QColor(color).green()}, "
        f"{QColor(color).blue()}, 0.18); border-radius: {size // 2}px;"
    )
    frame.setFixedSize(size, size)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(0, 0, 0, 0)
    icon = QLabel(glyph)
    icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
    icon.setStyleSheet(f"font-size: {theme.fs(int(size * 0.4))}px; background: transparent; border: none;")
    layout.addWidget(icon)
    return frame


class MixPage(QWidget):
    """點擊「‹ 返回首頁」會發出 navigate_requested("home")，接法跟 HomePage/SettingsPage 一致。"""

    navigate_requested = Signal(str)
    vst_chain_changed = Signal()  # 混音裡的 VST／處理順序變了（VST 頁同步勾選）
    analysis_changed = Signal(object)  # 最近一次的分析／AI 建議變了（AdviceRecord 或 None）：「混音分析」頁跟著更新
    # 新手引導（2026-11-17）用：音訊載入狀態變了（開始載入、載入完成／失敗、拿掉）、切到 Step1／Step2
    audio_state_changed = Signal()
    step_changed = Signal(int)

    def __init__(self, settings: QSettings | None = None, client: ai_client.OpenRouterClient | None = None) -> None:
        super().__init__()
        # 記「上次匯出的資料夾／格式」、AI 的金鑰／說明看過沒；測試可以換成暫存的設定檔，不弄髒使用者的設定
        self._settings = settings if settings is not None else QSettings("MixMentor", "MixMentor")
        self._export_thread: ExportThread | None = None
        self._export_dialog: ExportProgressDialog | None = None
        self._export_result_dialog: ExportResultDialog | None = None
        # AI 混音建議（2026-10-30）：整首分析的背景執行緒＋進度視窗、「帶我去調」的提示框、開專案時要還原的分析／建議
        self._analysis_thread: AnalysisThread | None = None
        self._analysis_dialog: AnalysisProgressDialog | None = None
        self._guide: GuideHighlight | None = None
        self._pending_ai_state: dict | None = None
        self._top_row_level = _TOP_ROW_LEVEL_FULL  # 頂端那排按鈕用哪一種文字（`_fit_top_row()`）
        self._tabs_below = False  # 分頁搬到頂端那排下面自己一行（`_fit_top_row()`）
        self._audio: dict[str, LoadedAudio | None] = {"instrumental": None, "vocal": None}
        self._loading: dict[str, bool] = {"instrumental": False, "vocal": False}
        self._errors: dict[str, str | None] = {"instrumental": None, "vocal": None}
        self._threads: dict[str, _AudioLoadThread] = {}
        self._example_error: str | None = None
        self._examples = _load_examples_registry()

        self._file_buttons: dict[str, QPushButton] = {}
        self._chip_hosts: dict[str, QVBoxLayout] = {}
        self._import_cards: dict[str, QFrame] = {}  # 新手引導框的目標

        # 專案名稱：預設跟著匯入的伴奏檔名走，一旦使用者自己手動輸入過，
        # 就不再被之後的匯入動作覆蓋（不管使用者輸入什麼、甚至跟別的專案同名，
        # 這裡都只是純文字欄位，不做唯一性檢查，不會因為重複而出錯）。
        self._project_name_auto = True

        # 存檔／開啟已存專案用的狀態：
        # `_current_project_id`是None代表「目前還沒存過、或是全新專案」，第一次按
        # 「儲存」會建立新檔案；非None則代表這次的「儲存」是覆蓋更新既有的專案檔
        # （不是另存新檔）。`_note_manual_track_change()`在使用者手動換掉某一軌已經
        # 成功載入的音訊時，會把這個id清掉，避免存檔誤蓋到不相干的舊專案。
        self._current_project_id: str | None = None
        # 開啟已存專案時，記錄「音訊都載入成功後要套用的音量/靜音/offset/EQ狀態」，
        # 在`_on_start_mixing()`真正呼叫`Step2Workspace.load_tracks()`之後套用一次
        # 就清空。
        self._pending_restore_state: dict | None = None
        # True代表「兩軌都成功載入後要自動前進到Step2」（開啟已存專案的體驗：使用者
        # 不用再手動按一次「開始混音」）。任一軌讀取失敗（例如原始檔案被搬走）就會
        # 停在Step1，讓使用者用既有的「選擇檔案」重新匯入，成功後這個flag還在，會自動
        # 接續完成開啟流程。
        self._auto_advance_on_ready = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._build_scroll_area())
        self._build_ai_overlay(client if client is not None else ai_client.shared_client())

        self._refresh_all()

    # ── 版面骨架 ────────────────────────────────────────

    def _build_scroll_area(self) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setObjectName("mixScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet(f"QScrollArea#mixScroll {{ background-color: {theme.BG_MAIN}; }}")

        content = widgets.styled_frame(f"background-color: {theme.BG_MAIN};")
        self._scroll_content = content
        content.installEventFilter(self)  # 寬度變了 → `_fit_top_row()`
        layout = QVBoxLayout(content)
        layout.setContentsMargins(36, 28, 36, 28)
        layout.setSpacing(18)

        self._top_row = self._build_top_row()
        layout.addLayout(self._top_row)
        # 字體放大、頂端那排連內建分頁都放不下時，分頁搬到這一行（`_fit_top_row()`）；空的時候不佔高度
        self._tabs_row = QHBoxLayout()
        self._tabs_row.setSpacing(0)
        layout.addLayout(self._tabs_row)
        layout.addLayout(self._build_header_row())

        self._stack = QStackedWidget()
        self._stack.addWidget(self._build_step1())
        self._workspace = Step2Workspace()
        self._stack.addWidget(self._workspace)
        # 分頁（內建六個＋VST）→ 展開/收合對應面板；拖曳換順序 → 人聲處理順序
        self._stage_tabs.panel_toggled.connect(self._workspace.set_panel_expanded)
        self._stage_tabs.order_changed.connect(self._workspace.set_chain_order)
        self._workspace.chain_changed.connect(self._sync_stage_tabs)
        # 使用中的插件 → 分頁外框亮起來（2026-10-28）
        self._workspace.active_effects_changed.connect(self._stage_tabs.set_running)
        self._update_stack_size_policies()
        layout.addWidget(self._stack)

        layout.addWidget(self._build_bottom_tip())

        scroll.setWidget(content)
        return scroll

    def _build_top_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(16)

        self._breadcrumb = widgets.link_label("‹  返回首頁")
        self._breadcrumb.clicked.connect(self._on_breadcrumb_clicked)
        row.addWidget(self._breadcrumb)

        self._project_name_input = widgets.line_edit("專案名稱")
        # 220：1280×720＋側邊欄展開時（混音頁 1060 寬），這一排連同效果器分頁要放得下、
        # 不出現橫向捲軸（見 PLUGIN_PANEL_SPEC.md）；2026-10-27 多了「匯出音訊」之後窄的時候會再縮（`_fit_top_row()`）。
        self._project_name_input.setFixedWidth(_PROJECT_NAME_WIDTH)
        self._project_name_input.textEdited.connect(self._on_project_name_edited)
        row.addWidget(self._project_name_input)

        self._save_button = widgets.outline_button(_SAVE_BUTTON_DEFAULT_TEXT)
        self._save_button.clicked.connect(self._on_save_project)
        row.addWidget(self._save_button)

        self._export_button = widgets.outline_button(_EXPORT_BUTTON_TEXT)
        self._export_button.clicked.connect(self._on_export_audio)
        row.addWidget(self._export_button)

        self._analyze_button = widgets.outline_button(_ANALYZE_BUTTON_TEXT)
        self._analyze_button.clicked.connect(self.start_mix_analysis)
        row.addWidget(self._analyze_button)

        # (按鈕, 完整文字, 短的文字, 只剩圖示)；按鈕不放圖示時最後一個＝短的文字
        icons = theme.BUTTON_ICONS
        self._top_buttons = (
            (self._save_button, _SAVE_BUTTON_DEFAULT_TEXT, _SAVE_BUTTON_SHORT_TEXT,
             _SAVE_ICON if icons else _SAVE_BUTTON_SHORT_TEXT),
            (self._export_button, _EXPORT_BUTTON_TEXT, _EXPORT_BUTTON_SHORT_TEXT,
             _EXPORT_ICON if icons else _EXPORT_BUTTON_SHORT_TEXT),
            (self._analyze_button, _ANALYZE_BUTTON_TEXT, _ANALYZE_BUTTON_SHORT_TEXT,
             _ANALYZE_ICON if icons else _ANALYZE_BUTTON_SHORT_TEXT),
        )

        row.addStretch()

        # `eq_toggled`要接到`self._workspace`，但`Step2Workspace`這時候還沒建構
        # （見`_build_scroll_area()`的呼叫順序），接線動作挪到那邊`self._workspace`
        # 建好之後才做。
        self._stage_tabs = _StageTabs()
        self._stage_tabs.setVisible(False)
        row.addWidget(self._stage_tabs)
        return row

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 (Qt override)
        if obj is self._scroll_content and event.type() == QEvent.Type.Resize:
            self._fit_top_row()
        return super().eventFilter(obj, event)

    def _fit_top_row(self) -> None:
        """頂端那排（返回｜專案名稱｜儲存｜匯出｜混音分析｜分頁）放不下時，先讓分頁全部看得到，按鈕分三段縮：
        完整文字（「儲存專案」…，專案名稱 220）→ 短的文字（「儲存」「匯出」「分析」，tooltip 有全名，專案名稱縮窄、
        最窄 `_PROJECT_NAME_MIN_WIDTH`）→ 只剩圖示。使用者的螢幕（混音頁 1060 寬）七個內建分頁要放得下；再加 VST
        分頁才會出現 ‹ › 捲動。內容寬度變了、換步驟（分頁顯示／返回文字變了）、分頁加減的時候呼叫。

        2026-11-02（設定頁「字體大小」）：字放大之後內建分頁連「只剩圖示」都放不下時，分頁搬到頂端那排下面
        自己一行（整行寬度給分頁），按鈕照「這排沒有分頁」重新選文字。"""
        content = getattr(self, "_scroll_content", None)
        if content is None or not hasattr(self, "_top_row"):
            return  # 還在建構中
        margins = content.layout().contentsMargins()
        avail = content.width() - margins.left() - margins.right()
        if avail <= 0:
            return
        tabs_shown = not self._stage_tabs.isHidden()

        def fixed_width(with_tabs: bool) -> int:
            gaps = len(self._top_buttons) + (2 if with_tabs else 1)
            return self._breadcrumb.sizeHint().width() + self._top_row.spacing() * gaps

        def width_with(button: QPushButton, text: str) -> int:
            fm = button.fontMetrics()
            return button.sizeHint().width() - fm.horizontalAdvance(button.text()) + fm.horizontalAdvance(text)

        def buttons_width(level: int) -> int:
            return sum(width_with(entry[0], entry[1 + level]) for entry in self._top_buttons)

        tabs_below = tabs_shown and (fixed_width(True) + _PROJECT_NAME_MIN_WIDTH + buttons_width(_TOP_ROW_LEVEL_ICON)
                                     + self._stage_tabs.builtin_width() > avail)
        self._set_tabs_below(tabs_below)
        inline = tabs_shown and not tabs_below
        tabs = self._stage_tabs.sizeHint().width() if inline else 0
        fixed = fixed_width(inline)

        if fixed + _PROJECT_NAME_WIDTH + buttons_width(_TOP_ROW_LEVEL_FULL) + tabs <= avail:
            level = _TOP_ROW_LEVEL_FULL
        elif fixed + _PROJECT_NAME_MIN_WIDTH + buttons_width(_TOP_ROW_LEVEL_SHORT) + tabs <= avail:
            level = _TOP_ROW_LEVEL_SHORT
        else:
            level = _TOP_ROW_LEVEL_ICON
        name_width = _PROJECT_NAME_WIDTH if level == _TOP_ROW_LEVEL_FULL else max(
            _PROJECT_NAME_MIN_WIDTH, min(_PROJECT_NAME_WIDTH, avail - fixed - buttons_width(level) - tabs))
        if level != self._top_row_level:
            old_save = self._save_label()
            self._top_row_level = level
            for button, full, *variants in self._top_buttons:
                if button is self._save_button and button.text() != old_save:
                    continue  # 正在顯示「✅ 已儲存」之類的就不動，恢復時會用新的文字
                button.setText(([full] + variants)[level])
            self._save_button.setToolTip("儲存專案" if level != _TOP_ROW_LEVEL_FULL else "")
        if self._project_name_input.width() != name_width:
            self._project_name_input.setFixedWidth(name_width)

    def _set_tabs_below(self, below: bool) -> None:
        """分頁放在頂端那排最右邊（`False`），或搬到下面自己一行（`True`，靠左、整行寬）。"""
        if below == self._tabs_below:
            return
        self._tabs_below = below
        if below:
            self._top_row.removeWidget(self._stage_tabs)
            self._tabs_row.addWidget(self._stage_tabs, 1)
        else:
            self._tabs_row.removeWidget(self._stage_tabs)
            self._top_row.addWidget(self._stage_tabs)

    def tabs_on_own_row(self) -> bool:
        """分頁是不是搬到頂端那排下面自己一行（測試用）。"""
        return self._tabs_below

    def _save_label(self) -> str:
        return self._top_buttons[0][1 + self._top_row_level]

    def _on_project_name_edited(self, _text: str) -> None:
        # 使用者自己動手改過了，之後匯入新的伴奏就不再自動覆蓋這個欄位。
        self._project_name_auto = False

    def _apply_default_project_name(self) -> None:
        if not self._project_name_auto:
            return
        instrumental = self._audio["instrumental"]
        if instrumental is not None:
            self._project_name_input.setText(Path(instrumental.filename).stem)
        else:
            self._project_name_input.clear()

    def _build_header_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(20)

        text_col = QVBoxLayout()
        text_col.setSpacing(4)
        title = widgets.GradientLabel("開始混音", size=32)
        self._subtitle_label = QLabel(STEP_SUBTITLES[0])
        self._subtitle_label.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(15)}px;")
        text_col.addWidget(title)
        text_col.addWidget(self._subtitle_label)

        row.addLayout(text_col, 1)
        return row

    def _build_bottom_tip(self) -> QFrame:
        bar = widgets.styled_frame(
            f"background-color: rgba(155, 107, 255, 0.08); "
            f"border: 1px solid {theme.BORDER_ACCENT}; border-radius: 12px;"
        )
        row = QHBoxLayout(bar)
        row.setContentsMargins(16, 12, 16, 12)
        row.setSpacing(10)
        icon = QLabel("💡")
        icon.setStyleSheet(f"font-size: {theme.fs(16)}px; background: transparent;")
        text = QLabel("進到調整參數之後，點右下角的「AI」按鈕：AI 會分析你的混音、給你調整建議，也可以直接問問題！")
        text.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(14)}px;")
        text.setWordWrap(True)
        row.addWidget(icon, alignment=Qt.AlignmentFlag.AlignTop)
        row.addWidget(text, stretch=1)
        return bar

    def _update_stack_size_policies(self) -> None:
        """只讓「目前這一步」決定 `QStackedWidget` 的大小。`QStackedWidget` 預設取所有頁面最小
        尺寸的最大值：Step1 載入檔名很長的音訊（例如範例「夜空中最亮的星-副歌伴奏.wav」）時最小寬
        1138，連帶在 Step2 的時候整個混音頁在 1060 寬（使用者的螢幕）也出現橫向捲軸（2026-10-20
        測 VST 分頁時發現）。看不到的頁面設成 Ignored，就不會撐大目前這一頁。"""
        current = self._stack.currentIndex()
        for i in range(self._stack.count()):
            policy = QSizePolicy.Policy.Preferred if i == current else QSizePolicy.Policy.Ignored
            self._stack.widget(i).setSizePolicy(policy, policy)
        self._stack.updateGeometry()

    def _on_breadcrumb_clicked(self) -> None:
        if self._stack.currentIndex() == 0:
            self.navigate_requested.emit("home")
        else:
            self._go_to_step(0)

    def _go_to_step(self, index: int) -> None:
        if self._stack.currentIndex() == 1 and index != 1:
            # 離開 Step2 時暫停播放，不要讓聲音在切走之後還留在背景播
            self._workspace.shutdown()
        self._stack.setCurrentIndex(index)
        self._update_stack_size_policies()
        # 流程分頁列只在Step2「調整參數」顯示，Step1「選擇音訊」看不到（使用者需求：
        # 右上角這個位置在還沒開始混音之前保持空白）。
        self._stage_tabs.setVisible(index == 1)
        self._breadcrumb.setText("‹  返回首頁" if index == 0 else "‹  返回上一步")
        self._subtitle_label.setText(STEP_SUBTITLES[index])
        self._refresh_action_buttons()  # 「匯出音訊」只有 Step2 能按
        self._fit_top_row()
        # AI 按鈕也只有 Step2 有（要有混音才能分析）；離開 Step2 時對話視窗收起來（對話留著）
        if index != 1:
            self._ai_panel.hide()
            self._stop_guide()
        self._ai_button.setVisible(index == 1 and not self._ai_panel.isVisible())
        self._place_ai_overlay()
        self.step_changed.emit(index)

    # ── Step 1：選擇音訊 ─────────────────────────────────

    def _build_step1(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(18)

        body = QHBoxLayout()
        body.setSpacing(20)

        main_col = QVBoxLayout()
        main_col.setSpacing(18)

        cards_row = QHBoxLayout()
        cards_row.setSpacing(18)
        cards_row.addWidget(
            self._build_file_import_card(
                "instrumental", "匯入伴奏", "匯入伴奏音軌 (WAV / MP3)"
            ),
            1,
        )
        cards_row.addWidget(
            self._build_file_import_card("vocal", "匯入人聲", "匯入人聲音軌 (WAV / MP3)"), 1
        )
        cards_row.addWidget(self._build_example_card(), 1)
        main_col.addLayout(cards_row)

        action_row = QHBoxLayout()
        action_row.setSpacing(20)
        action_row.addWidget(self._build_tip_box(), 1)
        action_row.addWidget(self._build_start_button_area(), 2)
        main_col.addLayout(action_row)

        body.addLayout(main_col, 3)
        body.addWidget(self._build_selection_panel(), 1)

        layout.addLayout(body)
        layout.addStretch()
        return page

    def _build_tip_box(self) -> QFrame:
        box = widgets.styled_frame(
            f"background-color: {theme.PANEL}; border: 1px solid {theme.BORDER}; border-radius: 12px;"
        )
        layout = QVBoxLayout(box)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(6)

        header = QHBoxLayout()
        header.setSpacing(8)
        icon = QLabel("ℹ")
        icon.setStyleSheet(f"color: {theme.ACCENT_BLUE}; font-size: {theme.fs(15)}px; background: transparent;")
        title = QLabel("小提醒")
        title.setStyleSheet(f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(15)}px; font-weight: bold;")
        header.addWidget(icon)
        header.addWidget(title)
        header.addStretch()
        layout.addLayout(header)

        tips = QLabel(
            "• 建議使用 WAV 檔案以獲得最佳音質與分析準確度\n"
            "• 檔案長度建議在 1 分鐘以上，效果會更明顯"
        )
        tips.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(14)}px;")
        tips.setWordWrap(True)
        layout.addWidget(tips)
        return box

    def _build_start_button_area(self) -> QWidget:
        wrap = QWidget()
        layout = QVBoxLayout(wrap)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._start_button = widgets.gradient_button(theme.button_text("▶", "開始混音", "   "))
        self._start_button.setMinimumHeight(64)
        self._start_button.clicked.connect(self._on_start_mixing)
        layout.addWidget(self._start_button)
        return wrap

    # ── Step 1：匯入卡片（伴奏／人聲共用） ──────────────

    def _build_file_import_card(self, slot: str, title: str, subtitle: str) -> QFrame:
        accent = SLOT_ACCENTS[slot]
        card = widgets.styled_frame(
            f"background-color: {theme.PANEL}; border: 1px solid {theme.BORDER}; border-radius: 16px;"
        )
        layout = QVBoxLayout(card)
        layout.setContentsMargins(20, 24, 20, 20)
        layout.setSpacing(10)
        # 靠上用結尾的 addStretch()，不要用 layout.setAlignment(AlignTop)：有對齊的 layout 高度取
        # min(sizeHint, heightForWidth)，檔名／錯誤訊息換行超過 sizeHint 估的行數時（窄螢幕）會被壓扁切掉。

        layout.addWidget(
            _accent_circle(SLOT_GLYPHS[slot], accent), alignment=Qt.AlignmentFlag.AlignHCenter
        )

        title_label = QLabel(title)
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title_label.setStyleSheet(
            f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(19)}px; font-weight: bold;"
        )
        layout.addWidget(title_label)

        # 字體放大時窄螢幕可以換行，不會把三張卡片撐出頁面（2026-11-02）；放得下時照樣一行
        subtitle_label = widgets.WrapLabel(subtitle)
        subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle_label.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px;")
        layout.addWidget(subtitle_label)

        layout.addSpacing(6)

        button = widgets.gradient_button(theme.button_text("📁", "選擇檔案", "   "))
        button.clicked.connect(lambda: self._on_pick_file(slot))
        self._file_buttons[slot] = button
        layout.addWidget(button)

        chip_host = QVBoxLayout()
        chip_host.setContentsMargins(0, 0, 0, 0)
        chip_host.setSpacing(6)
        self._chip_hosts[slot] = chip_host
        layout.addLayout(chip_host)
        layout.addStretch()

        self._import_cards[slot] = card
        return card

    def _on_pick_file(self, slot: str) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, f"選擇{SLOT_LABELS[slot]}音訊檔案", "", "音訊檔案 (*.wav *.mp3)"
        )
        if not path:
            return
        self._note_manual_track_change(slot)
        self._start_load(slot, path)

    # ── Step 1：使用範例卡片 ────────────────────────────

    def _build_example_card(self) -> QFrame:
        card = widgets.styled_frame(
            f"background-color: {theme.PANEL}; border: 1px solid {theme.BORDER}; border-radius: 16px;"
        )
        layout = QVBoxLayout(card)
        layout.setContentsMargins(20, 24, 20, 20)
        layout.setSpacing(10)  # 靠上用結尾的 addStretch()，原因見 `_build_file_import_card()`

        layout.addWidget(
            _accent_circle("🎧", theme.ACCENT2), alignment=Qt.AlignmentFlag.AlignHCenter
        )

        title_label = QLabel("使用範例")
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title_label.setStyleSheet(
            f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(19)}px; font-weight: bold;"
        )
        layout.addWidget(title_label)

        subtitle_label = widgets.WrapLabel("使用系統內建的範例音訊")
        subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle_label.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px;")
        layout.addWidget(subtitle_label)

        layout.addSpacing(6)

        self._example_button = widgets.gradient_button(theme.button_text("✨", "選擇範例", "   "))
        self._example_button.clicked.connect(self._on_pick_example)
        layout.addWidget(self._example_button)

        self._example_combo = QComboBox()
        self._example_combo.setCursor(Qt.CursorShape.PointingHandCursor)
        self._example_combo.setStyleSheet(
            f"QComboBox {{ background-color: {theme.PANEL_ELEVATED}; color: {theme.TEXT_PRIMARY}; "
            f"border: 1px solid {theme.BORDER}; border-radius: 8px; padding: 8px 12px; font-size: {theme.fs(14)}px; }}"
            f"QComboBox:disabled {{ color: {theme.TEXT_MUTED}; }}"
            f"QComboBox QAbstractItemView {{ background-color: {theme.PANEL_ELEVATED}; "
            f"color: {theme.TEXT_PRIMARY}; border: 1px solid {theme.BORDER}; "
            f"selection-background-color: {theme.ACCENT}; selection-color: white; outline: none; }}"
        )
        for entry in self._examples:
            self._example_combo.addItem(entry.get("name", entry.get("id", "範例")))
        # 最小寬不照最長的範例名稱算（字體放大時會撐寬整排卡片）；放不下時名稱自己省略
        self._example_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._example_combo.setMinimumContentsLength(6)
        layout.addWidget(self._example_combo)

        self._example_caption = QLabel()
        self._example_caption.setWordWrap(True)
        self._example_caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._example_caption)
        layout.addStretch()

        if not self._examples:
            self._example_combo.setEnabled(False)
            self._example_button.setEnabled(False)
            self._example_caption.setText("尚未提供範例音訊")
            self._example_caption.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px;")
        else:
            self._example_caption.setText("人聲與伴奏皆為範例檔案")
            self._example_caption.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px;")

        self._example_card = card  # 新手引導框的目標
        return card

    def _current_example_entry(self) -> dict | None:
        idx = self._example_combo.currentIndex()
        if idx < 0 or idx >= len(self._examples):
            return None
        return self._examples[idx]

    def _on_pick_example(self) -> None:
        entry = self._current_example_entry()
        if entry is None:
            return

        vocal_path = EXAMPLES_DIR / entry.get("vocal", "")
        instrumental_path = EXAMPLES_DIR / entry.get("instrumental", "")
        missing = [p for p in (vocal_path, instrumental_path) if not p.is_file()]
        if missing:
            self._example_error = "找不到範例音訊，請確認檔案已放入 assets/examples/"
            self._refresh_example_caption()
            return

        self._example_error = None
        self._refresh_example_caption()
        self._note_manual_track_change("instrumental")
        self._note_manual_track_change("vocal")
        self._start_load("instrumental", str(instrumental_path))
        self._start_load("vocal", str(vocal_path))

    def _refresh_example_caption(self) -> None:
        if self._example_error:
            self._example_caption.setText(self._example_error)
            self._example_caption.setStyleSheet(f"color: {theme.DANGER_TEXT}; font-size: {theme.fs(14)}px;")
        elif self._examples:
            self._example_caption.setText("人聲與伴奏皆為範例檔案")
            self._example_caption.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px;")

    # ── Step 1：右側「目前選擇」面板 ────────────────────

    def _build_selection_panel(self) -> QFrame:
        card = widgets.styled_frame(
            f"background-color: {theme.PANEL}; border: 1px solid {theme.BORDER}; border-radius: 16px;"
        )
        card.setMinimumWidth(260)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(14)

        title = QLabel("目前選擇")
        title.setStyleSheet(f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(17)}px; font-weight: bold;")
        layout.addWidget(title)

        self._selection_rows = QVBoxLayout()
        self._selection_rows.setSpacing(14)
        layout.addLayout(self._selection_rows)

        layout.addWidget(widgets.divider())

        status_title = QLabel("狀態")
        status_title.setStyleSheet(
            f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(15)}px; font-weight: bold;"
        )
        layout.addWidget(status_title)

        self._status_box = widgets.styled_frame(
            f"background-color: {theme.PANEL_ELEVATED}; border-radius: 10px;"
        )
        status_layout = QHBoxLayout(self._status_box)
        status_layout.setContentsMargins(12, 10, 12, 10)
        status_layout.setSpacing(8)
        self._status_icon = QLabel()
        self._status_icon.setStyleSheet(f"font-size: {theme.fs(16)}px; background: transparent;")
        status_text_col = QVBoxLayout()
        status_text_col.setSpacing(0)
        self._status_title_label = QLabel()
        self._status_title_label.setStyleSheet(f"font-size: {theme.fs(14)}px; font-weight: bold; background: transparent;")
        self._status_sub_label = widgets.WrapLabel()
        self._status_sub_label.setStyleSheet(
            f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px; background: transparent;"
        )
        status_text_col.addWidget(self._status_title_label)
        status_text_col.addWidget(self._status_sub_label)
        status_layout.addWidget(self._status_icon, alignment=Qt.AlignmentFlag.AlignTop)
        status_layout.addLayout(status_text_col)
        layout.addWidget(self._status_box)

        layout.addStretch()
        self._selection_card = card  # 新手引導的目標
        return card

    def _on_start_mixing(self) -> None:
        instrumental = self._audio["instrumental"]
        vocal = self._audio["vocal"]
        if not (instrumental and vocal):
            return
        self._workspace.load_tracks(instrumental, vocal)
        self._stage_tabs.reset()  # 「刪減EQ」分頁的勾選狀態跟著load_tracks()收合的EQ面板歸零
        if self._pending_restore_state is not None:
            # 從「我的專案」開啟：套用存檔裡的音量/靜音/offset/EQ，只在真正進入
            # Step2、engine已經建立好之後套用一次。
            self._workspace.apply_state(self._pending_restore_state)
            self._pending_restore_state = None
        # AI 對話：開專案＝還原上次的分析／建議；新的混音（或回 Step1 重新開始，效果器都回預設了）＝清空
        self._ai_panel.restore(self._pending_ai_state)
        self._pending_ai_state = None
        self._go_to_step(1)

    # ── VST（「偵測VST插件」頁勾選，MainWindow 轉接）＋處理順序 ──────────

    def add_vst(self, info) -> str:
        """把一個 VST 加進人聲處理順序最後（右上角自動多一個分頁）。回傳錯誤訊息，成功回空字串。"""
        try:
            self._workspace.add_vst(info)
        except VstLoadError as exc:
            return str(exc)
        return ""

    def remove_vst_plugin(self, plugin_key: str) -> None:
        key = self._workspace.vst_key_for(plugin_key)
        if key is not None:
            self._workspace.remove_vst(key)

    def vst_plugin_keys(self) -> set[str]:
        return self._workspace.vst_plugin_keys()

    # ── 開發者視窗：一鍵開關所有插件（2026-10-28） ────────

    def plugin_switch_counts(self) -> tuple[int, int] | None:
        """(開著的插件數, 插件總數)；不在 Step2（還沒有混音可以開關）回傳 None。"""
        if self._stack.currentIndex() != 1 or not self._workspace.has_engine():
            return None
        return self._workspace.plugin_switch_counts()

    def toggle_all_plugins(self) -> bool | None:
        """見 `Step2Workspace.toggle_all_plugins()`；不在 Step2 什麼都不做、回傳 None。"""
        if self.plugin_switch_counts() is None:
            return None
        return self._workspace.toggle_all_plugins()

    def _sync_stage_tabs(self) -> None:
        """`Step2Workspace` 的處理順序／VST 變了：分頁跟著加減、照順序排，並通知 VST 頁同步勾選。"""
        entries = self._workspace.chain_entries()
        keys = [key for key, _label, _tip in entries]
        for key in list(self._stage_tabs.order()):
            if key not in keys:
                self._stage_tabs.remove_tab(key)
        for key, label, tip in entries:
            if label:  # VST（內建分頁一直都在）
                self._stage_tabs.add_tab(key, label, tip)
        self._stage_tabs.set_order(keys)
        self._fit_top_row()
        self.vst_chain_changed.emit()

    # ── 清理（給 MainWindow 關閉App時呼叫） ──────────────

    def shutdown(self) -> None:
        self._cancel_export_and_wait()
        self._cancel_analysis_and_wait()
        self._ai_panel.shutdown()  # 還在等 AI 回覆的請求取消
        self._workspace.shutdown()

    # ── 存檔 ────────────────────────────────────────────

    def _on_save_project(self) -> None:
        instrumental = self._audio["instrumental"]
        vocal = self._audio["vocal"]
        if not (instrumental and vocal):
            return

        name = self._project_name_input.text().strip() or "未命名專案"
        tracks_state = self._workspace.get_state()
        tracks_state["instrumental"]["path"] = instrumental.path
        tracks_state["vocal"]["path"] = vocal.path

        try:
            self._current_project_id = project_store.save_project(
                self._current_project_id, name, tracks_state, ai_advice=self._ai_panel.saved_state()
            )
        except project_store.ProjectStoreError as exc:
            self._flash_save_button(theme.button_text("❌", str(exc)), revert_ms=2600)
            return
        self._flash_save_button(theme.button_text("✅", "已儲存"))

    def _flash_save_button(self, text: str, revert_ms: int = 1400) -> None:
        """存檔按鈕短暫顯示結果文字（成功／失敗訊息），過一段時間後自動恢復原本文字＋
        重新依目前狀態決定要不要enabled——不另外做一個toast元件，用按鈕本身回饋就夠。"""
        self._save_button.setText(text)
        self._save_button.setEnabled(False)
        QTimer.singleShot(revert_ms, self._restore_save_button)

    def _restore_save_button(self) -> None:
        self._save_button.setText(self._save_label())
        self._refresh_action_buttons()

    # ── 匯出音訊（2026-10-27） ──────────────────────────
    # 流程：暫停播放 → 選存放位置／格式（`_ask_export_target()`）→ 離線引擎（`Step2Workspace.build_export_engine()`）
    # 在背景執行緒算整首（`ExportThread`）、進度視窗擋住其他操作 → 完成／失敗視窗。DSP 與寫檔見 `ui.audio_export`。

    def _on_export_audio(self) -> None:
        if self._export_thread is not None or self._stack.currentIndex() != 1 or not self._workspace.has_engine():
            return
        if self._workspace.is_vst_editor_open():
            # 原廠介面開著（`show_editor()` 卡在主執行緒）：先請它關掉，回來之後再開始
            self._workspace.run_after_vst_editor(self._on_export_audio)
            return
        self._workspace.prepare_for_export()
        target = self._ask_export_target()
        if target is None:
            return
        path, fmt = target
        engine = self._workspace.build_export_engine()
        if engine is None:
            return
        reason = check_supported(fmt, engine.sample_rate)
        if reason:
            self._workspace.finish_export()
            self._show_export_result(error=reason)
            return

        dialog = ExportProgressDialog(self, Path(path).name, format_description(fmt, engine.sample_rate),
                                      engine.sample_rate)
        thread = ExportThread(engine, path, fmt, self)
        thread.progressed.connect(dialog.set_progress)
        thread.succeeded.connect(lambda result, t=thread: self._end_export(t, result=result))
        thread.failed.connect(lambda message, t=thread: self._end_export(t, error=message))
        thread.cancelled.connect(lambda t=thread: self._end_export(t))
        dialog.cancel_requested.connect(thread.cancel)
        self._export_thread = thread
        self._export_dialog = dialog
        self._refresh_action_buttons()
        dialog.open()
        thread.start()

    def _ask_export_target(self):
        """問使用者要存到哪裡、什麼格式。回傳 (路徑, ExportFormat)，取消回傳 None。預設資料夾＝上次匯出的資料夾
        （沒有的話「音樂」資料夾）、檔名＝專案名稱、格式＝上次選的。"""
        folder = str(self._settings.value(SETTINGS_EXPORT_DIR, "") or "")
        if not folder or not os.path.isdir(folder):
            folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.MusicLocation) or str(Path.home())
        fmt = format_by_key(self._settings.value(SETTINGS_EXPORT_FORMAT, DEFAULT_FORMAT_KEY))
        name = safe_file_stem(self._project_name_input.text().strip()) + fmt.ext
        filters = ";;".join(f.file_filter for f in EXPORT_FORMATS)
        chosen, chosen_filter = self._get_save_file_name(os.path.join(folder, name), filters, fmt.file_filter)
        if not chosen:
            return None
        chosen = os.path.normpath(chosen)
        path, fmt = resolve_export_target(chosen, chosen_filter)
        if path != chosen and os.path.exists(path):
            # 對話框只幫忙確認過「沒有副檔名」的那個名字，補上副檔名之後撞到既有檔案要再問一次
            if not widgets.confirm_dialog(self, f"「{Path(path).name}」已經存在", "要用這次匯出的音訊取代它嗎？",
                                          confirm_text="取代"):
                return None
        self._settings.setValue(SETTINGS_EXPORT_DIR, os.path.dirname(path))
        self._settings.setValue(SETTINGS_EXPORT_FORMAT, fmt.key)
        return path, fmt

    def _get_save_file_name(self, default_path: str, filters: str, selected_filter: str) -> tuple[str, str]:
        """原生的「另存新檔」對話框（獨立出來，測試換掉這個就不用真的跳視窗）。"""
        return QFileDialog.getSaveFileName(self, "匯出音訊", default_path, filters, selected_filter)

    def _end_export(self, thread: ExportThread, result=None, error: str = "") -> None:
        """背景執行緒結束（完成／失敗／取消三選一，從 UI 執行緒的 signal 進來）。不是目前這次匯出的（關 App 時
        `_cancel_export_and_wait()` 已經收過尾，之後才排到的 signal）就不理。"""
        if thread is not self._export_thread:
            return
        self._export_thread = None
        thread.wait()  # 發完 signal 就結束了，這裡只是確定 run() 已經回來
        thread.deleteLater()
        if self._export_dialog is not None:
            self._export_dialog.finish()
            self._export_dialog.deleteLater()
            self._export_dialog = None
        self._workspace.finish_export()
        self._refresh_action_buttons()
        if result is not None or error:
            self._show_export_result(result=result, error=error)

    def _show_export_result(self, result=None, error: str = "") -> None:
        if self._export_result_dialog is not None:
            self._export_result_dialog.deleteLater()
        self._export_result_dialog = ExportResultDialog(self, result=result, error=error)
        self._export_result_dialog.open()

    def _cancel_export_and_wait(self) -> None:
        """關 App 時還在匯出：停下來（暫存檔會被刪掉），等背景執行緒結束才繼續關。"""
        thread = self._export_thread
        if thread is None:
            return
        thread.cancel()
        thread.wait(10000)
        self._end_export(thread)

    # ── AI 混音建議（2026-10-30，規劃見 AI_MIX_ADVISOR_PLAN.md） ──────────
    # 右下角浮動按鈕＋對話視窗（`ui/pages/ai_chat.py`）都是這一頁的子元件、疊在捲動區上面（不跟著內容捲）。
    # 分析跟匯出一樣：暫停播放 → 離線引擎 → 背景執行緒 → 進度視窗擋住其他操作（VST 跟播放共用同一個實體）。

    def _build_ai_overlay(self, client: ai_client.OpenRouterClient) -> None:
        self._ai_button = AiFloatingButton(self)
        self._ai_button.clicked.connect(self._toggle_ai_panel)
        self._ai_button.hide()
        self._ai_panel = AiChatPanel(self._settings, client, self)
        self._ai_panel.hide()
        self._ai_panel.set_context_provider(self._ai_context)
        self._ai_panel.close_requested.connect(self.hide_ai_panel)
        self._ai_panel.analysis_requested.connect(self._on_ai_analysis_requested)
        self._ai_panel.guide_requested.connect(self.guide_to)
        self._ai_panel.settings_requested.connect(lambda: self.navigate_requested.emit("settings"))
        self._ai_panel.details_requested.connect(lambda: self.navigate_requested.emit("analysis"))
        self._ai_panel.record_changed.connect(self.analysis_changed.emit)
        self._ai_panel.analysis_updated.connect(self._autosave_analysis)
        self._ai_panel.unread_changed.connect(self._ai_button.set_unread)  # 未讀紅點（2026-11-10）

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().resizeEvent(event)
        self._place_ai_overlay()

    def _place_ai_overlay(self) -> None:
        place_overlay(self, self._ai_button, self._ai_panel)
        self._ai_button.raise_()
        self._ai_panel.raise_()

    def _toggle_ai_panel(self) -> None:
        if self._ai_panel.isVisible():
            self.hide_ai_panel()
            return
        self.show_ai_panel()

    def show_ai_panel(self) -> None:
        """打開 AI 助理（對話視窗）。不在 Step2 就不動（按鈕也看不到）。對話視窗蓋住右下角，「AI」按鈕先藏起來。"""
        if self._stack.currentIndex() != 1:
            return
        self._stop_guide()
        self._place_ai_overlay()
        self._ai_panel.show()
        self._ai_panel.raise_()
        self._ai_button.hide()
        self._ai_panel.mark_read()

    def hide_ai_panel(self) -> None:
        """收起 AI 助理（對話留著），Step2 的話「AI」按鈕回來。"""
        self._ai_panel.hide()
        self._ai_button.setVisible(self._stack.currentIndex() == 1)

    def can_analyze(self) -> bool:
        """現在能不能按「混音分析」（Step2、引擎好了、沒在匯出／分析）。"""
        return self._analyze_button.isEnabled()

    def start_mix_analysis(self) -> None:
        """頂端的「混音分析」（或「混音分析」頁的「重新分析」）：打開 AI 助理、開始分析。分析完 AI 助理報告結果、
        給建議；第一次用要先看完說明、按「了解」才開始（`AiChatPanel.request_analysis()`）。"""
        if not self.can_analyze():
            return
        self.show_ai_panel()
        self._ai_panel.request_analysis()

    def project_name(self) -> str:
        return self._project_name_input.text().strip() or "未命名專案"

    def current_project_id(self) -> str | None:
        """目前這個混音對應的已存專案（還沒存過、或換過音軌是 None）。"""
        return self._current_project_id

    def _autosave_analysis(self, record) -> None:
        """有新的分析／AI 建議：已經存過的專案直接寫進專案檔（只動 `ai_advice`，2026-11-02 使用者選的）；
        還沒存過的新混音等「儲存專案」時一起存。寫不進去不影響使用（下次按「儲存專案」還會再存）。"""
        if self._current_project_id is None or record is None:
            return
        try:
            project_store.save_ai_advice(self._current_project_id, record.to_dict())
        except project_store.ProjectStoreError:
            pass

    def analysis_record(self):
        """最近一次的分析＋AI 建議（`ai_advisor.AdviceRecord`；沒分析過是 None）。"""
        return self._ai_panel.record()

    def _ai_context(self) -> AiContext:
        """對話視窗每次送出前來拿：目前的混音設定（面板上的單位）＋引導教學模式。"""
        ws = self._workspace
        vst_names = {key: label for key, label, _tip in ws.chain_entries() if label}
        state = ws.get_state()
        return AiContext(state_text(state, ws.effective_effect_keys(), vst_names), tutorial_mode().is_enabled(), state)

    def _on_ai_analysis_requested(self) -> None:
        if self._analysis_thread is not None or self._export_thread is not None:
            return
        ws = self._workspace
        if self._stack.currentIndex() != 1 or not ws.has_engine():
            self._ai_panel.analysis_failed("要先按「開始混音」載入兩軌，才能分析。")
            return
        if ws.is_vst_editor_open():
            # 原廠介面開著（`show_editor()` 卡在主執行緒）：先請它關掉，回來之後再開始
            ws.run_after_vst_editor(self._on_ai_analysis_requested)
            return
        ws.prepare_for_export()  # 暫停播放：分析跟播放共用同一個 VST 實體
        engine = ws.build_export_engine()
        if engine is None:
            self._ai_panel.analysis_failed("混音引擎還沒準備好。")
            return
        dialog = AnalysisProgressDialog(self)
        thread = AnalysisThread(engine, self)
        thread.progressed.connect(dialog.set_progress)
        thread.succeeded.connect(lambda analysis, t=thread: self._end_analysis(t, analysis=analysis))
        thread.failed.connect(lambda message, t=thread: self._end_analysis(t, error=message))
        thread.cancelled.connect(lambda t=thread: self._end_analysis(t))
        dialog.cancel_requested.connect(thread.cancel)
        self._analysis_thread = thread
        self._analysis_dialog = dialog
        self._ai_panel.analysis_started()
        self._refresh_action_buttons()
        dialog.open()
        thread.start()

    def _end_analysis(self, thread: AnalysisThread, analysis=None, error: str = "") -> None:
        """分析結束（完成／失敗／取消三選一）。不是目前這次的（關 App 時已經收過尾）就不理。"""
        if thread is not self._analysis_thread:
            return
        self._analysis_thread = None
        thread.wait()
        thread.deleteLater()
        if self._analysis_dialog is not None:
            self._analysis_dialog.finish()
            self._analysis_dialog.deleteLater()
            self._analysis_dialog = None
        self._workspace.finish_export()
        self._refresh_action_buttons()
        if analysis is not None:
            self._ai_panel.analysis_ready(analysis)
        elif error:
            self._ai_panel.analysis_failed(error)
        else:
            self._ai_panel.analysis_cancelled()

    def _cancel_analysis_and_wait(self) -> None:
        thread = self._analysis_thread
        if thread is None:
            return
        thread.cancel()
        thread.wait(10000)
        self._end_analysis(thread)

    def guide_to(self, effect: str, param: str, hint: str = "") -> bool:
        """AI 建議的「帶我去調」：收起對話視窗、打開對應的效果器分頁、捲到那個控制，在外面閃一圈框＋提示。
        找不到那個控制（例如分頁不存在）回傳 False。"""
        if self._stack.currentIndex() != 1:
            return False
        if effect != "mixer" and not self._stage_tabs.open_tab(effect):
            return False
        self.hide_ai_panel()
        # 面板剛展開，版面下一輪事件才排好：等一下再量位置
        QTimer.singleShot(0, lambda: self._show_guide(effect, param, hint))
        return True

    def _show_guide(self, effect: str, param: str, hint: str) -> None:
        target = self._workspace.guide_target(effect, param)
        if target is None:
            return
        widget, rect = target
        self._stop_guide()
        scroll = self.findChild(QScrollArea, "mixScroll")
        scroll.ensureWidgetVisible(widget, 40, 80)
        self._guide = GuideHighlight(self, widget, rect, hint, clip=scroll.viewport())
        self._guide.finished.connect(lambda g=self._guide: self._on_guide_finished(g))

    def _on_guide_finished(self, guide: GuideHighlight) -> None:
        if self._guide is guide:
            self._guide = None

    def _stop_guide(self) -> None:
        guide, self._guide = self._guide, None
        if guide is not None:
            guide.stop()

    # ── 開啟已存專案（從「我的專案」頁面點「開啟」時，MainWindow會呼叫這個） ──

    def open_project(self, project_id: str) -> None:
        """重新匯入這個專案記錄的伴奏／人聲路徑，成功後自動前進到Step2並還原音量/
        靜音/offset/EQ。任一路徑讀取失敗（例如原始檔案被搬走或刪除）會停在Step1，
        照Step1既有的紅字錯誤＋「選擇檔案」流程，讓使用者自己重新匯入取代掉失效的
        路徑——不需要額外的「重新連結」介面，選新檔案讀取成功後就會自動接續完成
        剩下的開啟流程（見 `_maybe_auto_advance()`）。"""
        record = project_store.load_project(project_id)
        if record is None:
            return  # 理論上不會發生，除非專案檔案在使用者按下「開啟」之後被手動刪除

        self._current_project_id = project_id
        self._pending_restore_state = record.get("tracks") or {}
        self._pending_ai_state = record.get("ai_advice")  # 上次的 AI 分析／建議（2026-10-30；舊專案沒有）
        self._auto_advance_on_ready = True

        self._audio = {"instrumental": None, "vocal": None}
        self._errors = {"instrumental": None, "vocal": None}
        self._project_name_input.setText(record.get("name", ""))
        self._project_name_auto = False

        self._go_to_step(0)
        self._refresh_all()

        instrumental_path = (self._pending_restore_state.get("instrumental") or {}).get("path", "")
        vocal_path = (self._pending_restore_state.get("vocal") or {}).get("path", "")
        if instrumental_path:
            self._start_load("instrumental", instrumental_path)
        if vocal_path:
            self._start_load("vocal", vocal_path)

    def _maybe_auto_advance(self) -> None:
        if not self._auto_advance_on_ready:
            return
        if self._loading["instrumental"] or self._loading["vocal"]:
            return
        if self._errors["instrumental"] or self._errors["vocal"]:
            return  # 有檔案讀取失敗，停在Step1等使用者用「選擇檔案」重新匯入
        if self._audio["instrumental"] is None or self._audio["vocal"] is None:
            return
        self._auto_advance_on_ready = False
        self._on_start_mixing()

    def _note_manual_track_change(self, slot: str) -> None:
        """使用者手動幫某一軌選了新檔案／新範例之前呼叫。如果這一軌先前已經成功載入
        過音訊（不是在修復開啟已存專案時失敗的路徑），代表使用者是要換掉這一軌、
        偏離原本開啟的專案——這時候要把「目前對應哪個已存專案」的關聯清掉，避免
        之後按「儲存」誤把不相干的新內容蓋掉舊專案檔。"""
        if self._audio[slot] is not None and self._errors[slot] is None:
            self._current_project_id = None
            self._pending_restore_state = None
            self._pending_ai_state = None
            self._auto_advance_on_ready = False

    # ── 載入音訊（背景執行緒） ──────────────────────────

    def _start_load(self, slot: str, path: str) -> None:
        if self._loading[slot]:
            return
        self._loading[slot] = True
        self._errors[slot] = None
        self._refresh_all()

        thread = _AudioLoadThread(slot, path, self)
        thread.loaded.connect(self._on_audio_loaded)
        thread.failed.connect(self._on_audio_failed)
        thread.finished.connect(thread.deleteLater)
        self._threads[slot] = thread
        thread.start()

    def _on_audio_loaded(self, slot: str, audio: LoadedAudio) -> None:
        self._loading[slot] = False
        self._errors[slot] = None
        self._audio[slot] = audio
        self._refresh_all()
        self._maybe_auto_advance()

    def _on_audio_failed(self, slot: str, message: str) -> None:
        self._loading[slot] = False
        self._errors[slot] = message
        self._audio[slot] = None
        self._refresh_all()

    def _on_remove(self, slot: str) -> None:
        self._note_manual_track_change(slot)
        self._audio[slot] = None
        self._errors[slot] = None
        self._refresh_all()

    # ── 畫面刷新 ────────────────────────────────────────

    def _refresh_all(self) -> None:
        for slot in ("instrumental", "vocal"):
            self._refresh_card(slot)
        self._refresh_example_buttons()
        self._refresh_selection_panel()
        self._refresh_action_buttons()
        self._apply_default_project_name()
        self.audio_state_changed.emit()

    # ── 新手引導（2026-11-17）：只回答狀態、交出要框的元件，不做任何混音操作 ──

    def is_audio_ready(self) -> bool:
        """伴奏、人聲都載入成功了沒（＝「開始混音」可以按）。"""
        return self._audio["instrumental"] is not None and self._audio["vocal"] is not None

    def current_step(self) -> int:
        """0＝Step1 選擇音訊、1＝Step2 調整參數。"""
        return self._stack.currentIndex()

    def tutorial_target(self, name: str) -> QWidget | None:
        """新手引導要框的元件（`ui/tutorial_content.py` 的目標名稱去掉 "mix." 前綴）；不認得回傳 None。"""
        if name == "ai_button":
            # AI 助理開著時按鈕會先收起來：改框對話視窗
            if self._ai_button.isHidden() and self._ai_panel.isVisible():
                return self._ai_panel
            return self._ai_button
        targets = {
            "import_instrumental": self._import_cards.get("instrumental"),
            "import_vocal": self._import_cards.get("vocal"),
            "import_instrumental_button": self._file_buttons.get("instrumental"),
            "import_vocal_button": self._file_buttons.get("vocal"),
            "example": getattr(self, "_example_card", None),
            "example_button": self._example_button,
            "selection_panel": getattr(self, "_selection_card", None),
            "start_button": self._start_button,
            "save_button": self._save_button,
            "export_button": self._export_button,
            "tab_eq": self._stage_tabs._panel_btns.get("eq"),
            "stage_tabs": self._stage_tabs,
            "ai_fab": self._ai_button,     # 只有右下角的按鈕（常駐提示用；對話視窗開著時按鈕收起來＝看不到）
            "ai_panel": self._ai_panel,
        }
        if name in targets:
            return targets[name]
        if name.startswith("tab_"):  # 右上角的效果器分頁（混音實戰教學：請使用者自己點開，2026-11-30）
            return self._stage_tabs._panel_btns.get(name[len("tab_"):])
        return self._workspace.tutorial_target(name)

    def tutorial_condition(self, name: str) -> bool:
        """常駐提示的顯示條件（`Hint.when` 的 "mix.xxx"）；"panel_open:<key>"＝那個效果器面板打開著（實戰教學用）。"""
        if name in ("instrumental_loaded", "vocal_loaded"):
            return self._audio[name.partition("_")[0]] is not None
        if name == "ai_panel_open":
            return self._ai_panel.isVisible()
        if name.startswith("panel_open:"):
            panel = self._workspace.tutorial_target(f"panel_{name.partition(':')[2]}")
            return self._stack.currentIndex() == 1 and panel is not None and not panel.isHidden()
        return False

    # ── 混音實戰教學（2026-11-30）：使用者按了卡片上的按鈕才做的事 ──

    def has_examples(self) -> bool:
        return bool(self._examples)

    def load_example(self) -> bool:
        """實戰教學準備時的「用範例」：跟按「選擇範例」一樣（下拉選單目前選的那個）。載入中、沒有範例回傳 False。"""
        if not self._examples or any(self._loading.values()) or self._stack.currentIndex() != 0:
            return False
        self._on_pick_example()
        return True

    def reveal_tutorial_target(self, name: str) -> None:
        """把實戰教學要框的東西捲進畫面（`name` 跟 `tutorial_target()` 一樣）：效果器面板在人聲軌下面、分頁在最上面，
        視窗矮（1280×720＋字體特大）的時候會在畫面外。跟「混音教學」頁的「打開○○」一樣只捲動，不改參數。"""
        widget = self.tutorial_target(name)
        scroll = self.findChild(QScrollArea, "mixScroll")
        if widget is None or scroll is None or widget.isHidden() or not self._scroll_content.isAncestorOf(widget):
            return
        # 剛展開的面板，版面下一輪事件才排好
        QTimer.singleShot(0, lambda: scroll.ensureWidgetVisible(widget, 40, 40) if isValid(widget) else None)

    def tutorial_occluders(self, host: QWidget) -> list[QRect]:
        """常駐提示的氣泡不能蓋到、也不在它們底下畫提示的範圍（`host` 座標）：開著的 AI 助理對話視窗、
        「帶我去調」的框和提示（AI 的 `GuideHighlight` 優先，教學氣泡讓開，兩個不會疊在一起）。"""
        offset = self.mapTo(host, QPoint(0, 0))
        rects: list[QRect] = []
        if self._ai_panel.isVisible():
            rects.append(QRect(self._ai_panel.pos() + offset, self._ai_panel.size()))
        guide = self._guide
        if guide is not None and isValid(guide):
            ring = guide.ring_rect()
            if ring is not None:
                rects.append(ring.translated(offset))
                callout = guide.callout_rect(ring)
                if callout is not None:
                    rects.append(callout.translated(offset))
        return rects

    def tutorial_on_top(self, host: QWidget) -> list[QRect]:
        """要蓋在教學的框、氣泡上面的視窗（`host` 座標）：開著的 AI 助理對話視窗（2026-12-01 使用者：「混音實戰時，
        綠色的提示框的圖層在 AI 助理介面之上，讓助理視窗在最上層」）。框在這些範圍裡不畫、氣泡不放在這裡。"""
        if not self._ai_panel.isVisible():
            return []
        return [QRect(self._ai_panel.mapTo(host, QPoint(0, 0)), self._ai_panel.size())]

    def open_effect(self, key: str) -> bool:
        """「混音教學」頁的「打開○○」：點開那個效果器分頁（跟使用者點一樣）、把面板捲進畫面。
        不在混音工作區（分頁還沒出現）或沒有這個分頁回傳 False。不改任何參數。"""
        if self._stack.currentIndex() != 1 or not self._stage_tabs.open_tab(key):
            return False
        panel = self._workspace.tutorial_target(f"panel_{key}")
        if panel is not None:
            scroll = self.findChild(QScrollArea, "mixScroll")
            # 面板剛展開，版面下一輪事件才排好
            QTimer.singleShot(0, lambda: scroll.ensureWidgetVisible(panel, 40, 40) if isValid(panel) else None)
        return True

    def _refresh_card(self, slot: str) -> None:
        button = self._file_buttons[slot]
        button.setEnabled(not self._loading[slot])

        host = self._chip_hosts[slot]
        _clear_layout(host)

        if self._loading[slot]:
            label = QLabel("讀取中…")
            label.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px;")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            host.addWidget(label)
        elif self._errors[slot]:
            # 錯誤訊息可能帶很長、沒有空格的檔案路徑，一般 wordWrap 斷不開會把卡片撐寬；
            # 真的放不下從中間省略，保留結尾的錯誤原因（例如「Format not recognised.」）
            label = _FitLabel(self._errors[slot], max_lines=8, elide=Qt.TextElideMode.ElideMiddle)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setStyleSheet(f"color: {theme.DANGER_TEXT}; font-size: {theme.fs(14)}px;")
            host.addWidget(label)
        elif self._audio[slot] is not None:
            host.addWidget(self._build_chip(slot, self._audio[slot]))

    def _build_chip(self, slot: str, audio: LoadedAudio) -> QFrame:
        chip = widgets.styled_frame(f"background-color: {theme.PANEL_ELEVATED}; border-radius: 10px;")
        row = QHBoxLayout(chip)
        row.setContentsMargins(10, 8, 10, 8)
        row.setSpacing(8)
        row.addWidget(widgets.icon_badge(SLOT_GLYPHS[slot], size=26, bg=theme.BG_MAIN, font_size=12))

        text_col = QVBoxLayout()
        text_col.setSpacing(0)
        # 檔名照字詞換行（跟以前一樣），最多三行，再長才從中間省略（保留副檔名跟結尾），完整檔名在 tooltip
        name = _FitLabel(audio.filename, max_lines=3, elide=Qt.TextElideMode.ElideMiddle)
        name.setStyleSheet(f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(14)}px; font-weight: bold;")
        meta = _meta_label(audio)
        meta.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px;")
        text_col.addWidget(name)
        text_col.addWidget(meta)
        row.addLayout(text_col, 1)

        remove_btn = widgets.chevron_button("✕")
        remove_btn.clicked.connect(lambda: self._on_remove(slot))
        row.addWidget(remove_btn, alignment=Qt.AlignmentFlag.AlignTop)
        return chip

    def _refresh_example_buttons(self) -> None:
        any_loading = any(self._loading.values())
        if self._examples:
            self._example_button.setEnabled(not any_loading)
            self._example_combo.setEnabled(not any_loading)
        self._refresh_example_caption()

    def _refresh_selection_panel(self) -> None:
        _clear_layout(self._selection_rows)
        for slot in ("instrumental", "vocal"):
            self._selection_rows.addWidget(self._build_selection_row(slot))

        ready = self._audio["instrumental"] is not None and self._audio["vocal"] is not None
        if ready:
            self._status_icon.setText("✅")
            self._status_title_label.setText("檔案已就緒")
            self._status_title_label.setStyleSheet(
                f"color: {theme.STATUS_DONE_TEXT}; font-size: {theme.fs(14)}px; font-weight: bold; background: transparent;"
            )
            self._status_sub_label.setText("可以開始混音！")
        else:
            self._status_icon.setText("ℹ")
            self._status_title_label.setText("尚未匯入完成")
            self._status_title_label.setStyleSheet(
                f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(14)}px; font-weight: bold; background: transparent;"
            )
            self._status_sub_label.setText("請完成伴奏與人聲的匯入")

    def _build_selection_row(self, slot: str) -> QWidget:
        wrap = QWidget()
        col = QVBoxLayout(wrap)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(6)

        label = QLabel(f"—  {SLOT_LABELS[slot]}")
        label.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px; font-weight: bold;")
        col.addWidget(label)

        audio = self._audio[slot]
        if audio is None:
            empty = QLabel("尚未選擇")
            empty.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px;")
            col.addWidget(empty)
            return wrap

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(widgets.icon_badge(SLOT_GLYPHS[slot], size=24, bg=theme.BG_MAIN, font_size=11))
        text_col = QVBoxLayout()
        text_col.setSpacing(0)
        name = _FitLabel(f"{SLOT_LABELS[slot]} - {audio.filename}", max_lines=3,
                         elide=Qt.TextElideMode.ElideMiddle)
        name.setStyleSheet(f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(14)}px; font-weight: bold;")
        meta = _meta_label(audio)
        meta.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px;")
        text_col.addWidget(name)
        text_col.addWidget(meta)
        row.addLayout(text_col, 1)
        col.addLayout(row)

        sparkline = _WaveformSparkline(SLOT_ACCENTS[slot])
        sparkline.set_envelope(audio.envelope)
        col.addWidget(sparkline)
        return wrap

    def _refresh_action_buttons(self) -> None:
        ready = self._audio["instrumental"] is not None and self._audio["vocal"] is not None
        self._start_button.setEnabled(ready)
        self._save_button.setEnabled(ready)
        in_step2 = self._stack.currentIndex() == 1
        idle = in_step2 and self._workspace.has_engine() and self._export_thread is None and self._analysis_thread is None
        self._export_button.setEnabled(idle)
        self._export_button.setToolTip(_EXPORT_TIP if in_step2 else _EXPORT_TIP_STEP1)
        self._analyze_button.setEnabled(idle)
        self._analyze_button.setToolTip(_ANALYZE_TIP if in_step2 else _ANALYZE_TIP_STEP1)
