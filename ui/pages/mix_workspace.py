"""
「開始混音」Step2「調整參數」的工作區域 —— 模仿真實DAW的音軌介面。

預設顯示伴奏／人聲兩軌：左側track header（檔名＋音量±15dB＋靜音鈕），
右側track lane畫真實波形、可左右拖曳做時間對齊。搭配 `ui.playback_engine.PlaybackEngine`
做真的即時混音播放，音量/靜音/拖曳對齊都聽得到效果。

兩軌共用同一個時間軸座標系（見 `DISPLAY_PADDING_SEC`）：可拖曳範圍統一是
`[-DISPLAY_PADDING_SEC, 最長那軌的時長 + DISPLAY_PADDING_SEC]`，不管是哪一軌、
也不管該軌自己多長，都用同一個範圍——這樣比較短的那軌才能自由拖到比較長那軌
的任何位置對齊（不會因為自己比較短就被侷限在一個小範圍內動不了）。offset為負
代表這軌比全域時間0還早開始，播放時前面那段會被跳過。

右側欄是「混音摘要」面板：仿造真實混音台的直式電平表（OBS風格：綠→黃→紅），
即時顯示每軌的輸出音量(dB)，取代原本規劃的AI對話框位置——AI工具改成右下角
浮動按鈕開關對話視窗（2026-10-30 做了，在 `ui/pages/ai_chat.py`，由 `MixPage` 疊在混音頁上；
這裡只提供「帶我去調」要標的控制：`Step2Workspace.guide_target()`）。
"""

from __future__ import annotations

import gc
import math
import threading
import time
import uuid
from dataclasses import asdict, dataclass, fields, replace

import numpy as np
from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from .. import theme, widgets
from ..audio_io import LoadedAudio
from ..effects import (
    ATTACK_RANGE_MS,
    DEFAULT_ATTACK_MS,
    DEESS_MODES,
    DEFAULT_DEESS_AMOUNT,
    DEFAULT_DEESS_MODE,
    DEFAULT_INPUT_GAIN_DB,
    DEFAULT_LA2A_GAIN_DB,
    DEFAULT_LA2A_MODE,
    DEFAULT_LA2A_PEAK_REDUCTION,
    DEFAULT_OUTPUT_GAIN_DB,
    DEFAULT_Q,
    DEFAULT_RATIO,
    DEFAULT_RELEASE_MS,
    DEFAULT_REVERB_AMOUNT,
    DEFAULT_REVERB_PRE_DELAY_MS,
    DEFAULT_REVERB_TYPE,
    EQ_GAIN_RANGE_DB,
    EQ_MIN_BAND_RATIO,
    EQ_MIN_FREQ_HZ,
    EQ_Q_RANGE,
    INPUT_GAIN_RANGE_DB,
    LA2A_GAIN_RANGE_DB,
    LA2A_MODES,
    MODIFY_EQ_BANDS,
    MODIFY_EQ_DEFAULT_Q,
    OUTPUT_GAIN_RANGE_DB,
    RATIO_CHOICES,
    RATIO_LABELS,
    RELEASE_RANGE_MS,
    REVERB_PRE_DELAY_RANGE_MS,
    REVERB_TYPE_LABELS,
    REVERB_TYPES,
    DEFAULT_SATURATION_LOW,
    DEFAULT_SATURATION_TAPE,
    DEFAULT_SATURATION_TUBE,
    SATURATION_TAPE_BAND_HZ,
    SATURATION_TUBE_BAND_HZ,
    SURGICAL_EQ_NODE_NAMES,
    Compressor1176Params,
    DeEsserParams,
    LA2AParams,
    ModifyEQParams,
    ReverbParams,
    SaturationParams,
    SurgicalEQParams,
    frequency_response_db,
    is_bypassed,
    is_deesser_bypassed,
    is_la2a_bypassed,
    is_modify_eq_bypassed,
    is_reverb_bypassed,
    is_saturation_bypassed,
    eq_max_freq,
    eq_neighbor_limits,
    low_band,
    modify_frequency_response_db,
    saturation_response_db,
)
from ..playback_engine import (
    BUILTIN_CHAIN,
    DEFAULT_SAMPLE_RATE,
    VST_KEY_PREFIX,
    is_vst_key,
    normalize_chain,
    METER_COMP_GR,
    METER_DEESS_GR,
    METER_DEESS_LEVEL,
    METER_LA2A_GR,
    METER_LA2A_LEVEL,
    METER_LEVEL,
    METER_SPECTRUM,
    MIN_LEVEL_DB,
    VOLUME_RANGE_DB,
    PlaybackEngine,
    PlaybackEngineError,
)
from ..spectrum import (
    SPECTRUM_BOTTOM_DB,
    SPECTRUM_FREQ_RANGE_HZ,
    SPECTRUM_TOP_DB,
    SpectrumAnalyzer,
    SpectrumBallistics,
    SpectrumTap,
    spectrum_freqs,
)
from ..tutorial import tutorial_mode
from ..vst_host import (
    VstInfo,
    VstLoadError,
    VstProcessor,
    arrange_editor_window,
    capture_state,
    editor_windows,
    format_param_value,
    load_plugin,
    plugin_parameters,
    reset_parameters,
    restore_state,
)
from .settings_page import FOLLOW_SYSTEM_DEFAULT

try:
    import sounddevice as sd
except Exception:  # pragma: no cover - 防禦性處理
    sd = None

try:
    from PySide6.QtMultimedia import QMediaDevices
except Exception:  # pragma: no cover - 沒有 QtMultimedia 就只剩「下次播放才換預設輸出」
    QMediaDevices = None

# Windows 切換預設輸出後，等一下再把 stream 搬過去（新裝置剛出現時常常還沒準備好）。
DEFAULT_OUTPUT_SWITCH_DELAY_MS = 400

TRACK_HEADER_WIDTH = 180
POSITION_POLL_MS = 60  # 時間文字（分:秒）＋自然播完的收尾，不必到 60fps
# 所有錶（混音摘要電平、1176／De-Esser／LA-2A）＋播放頭的輪詢（~60fps）：齒音、爆音只有幾十
# ms，60ms 的輪詢間隔平均就讓錶晚 30ms、最差 60ms 才動。播放頭只重畫附近的窄條、波形有
# 快取（`_TrackLane`），所以 60fps 也很便宜。
METER_POLL_MS = 16
# 輪詢是離散的：一個 block 在 t 開始出聲，要等到 t 之後的第一次輪詢才會顯示，平均晚半個
# 間隔。提早半個間隔讀「已出聲」時間軸，顯示誤差就以 0 為中心（±8ms）；畫面重畫＋螢幕合成
# 本身還要 ~1 個畫面，所以寧可略早、不要晚。
_METER_LOOKAHEAD_SEC = METER_POLL_MS / 2000.0

# 錶的彈道：瞬間衝高、依「實際經過的時間」緩降（每秒幾 dB），跟輪詢頻率無關。
# 電平錶 40 dB/s：峰值錶（PPM／OBS）慣用的落下速度，舊版每 60ms 降 2.4~2.5dB 也是這個速度。
# 衰減（GR）錶 150 dB/s：顯示的是壓縮器「現在壓多少」，錶落下不能比 DSP 自己的 release 慢，
# 不然壓縮早就放開了錶還掛著（1176 最快 release 50ms、De-Esser 55ms、LA-2A 快段 60ms，剛放開
# 時都是 ~100~130 dB/s）。舊版 1176／LA-2A 每 60ms 只降 1.1dB＝18 dB/s。
_LEVEL_FALL_DB_PER_S = 40.0
_GR_FALL_DB_PER_S = 150.0
_METER_MAX_DT_S = 0.25  # 久沒更新（視窗被擋住、暫停後重播）不要一次降到底
_METER_REDRAW_EPS_DB = 0.01  # 錶值變化小於這個就不重畫（沒訊號／沒在壓時 60fps 不要白畫）


class _MeterClock:
    """錶用：兩次更新之間實際經過幾秒。"""

    def __init__(self) -> None:
        self._at: float | None = None

    def tick(self) -> float:
        now = time.monotonic()
        dt = 0.0 if self._at is None else min(_METER_MAX_DT_S, now - self._at)
        self._at = now
        return dt

    def reset(self) -> None:
        self._at = None


def _meter_step(display: float, target: float, fall_db_per_s: float, dt: float) -> float:
    """錶的彈道：目標比目前高就立刻跳上去，比目前低就依經過時間往下降（不低於目標）。"""
    if target >= display:
        return target
    return max(target, display - fall_db_per_s * dt)


_gc_frozen = False


def _freeze_gc_during_playback(playing: bool) -> None:
    """播放期間把 Python 循環 GC 的「老一代」凍結（`gc.freeze()`），停止時解凍（`gc.unfreeze()`）。

    第 2 代回收要掃過所有被追蹤的物件（整個 UI 的 Qt 包裝物件…），實測每次 22~30ms、每 ~3 秒
    一次，期間一直持有 GIL，audio callback 只能乾等——輸出延遲壓到 ~53ms 之後，這是 callback
    最差間隔（~39ms）的主因。凍結後回收只掃播放期間新產生的物件；停止時解凍，凍結期間變成
    垃圾的循環參照照樣會在之後被回收，不會漏。冪等：重複呼叫同一個狀態沒有作用。"""
    global _gc_frozen
    if playing == _gc_frozen:
        return
    _gc_frozen = playing
    if playing:
        gc.freeze()
    else:
        gc.unfreeze()


# ═══════════════════════════════════════════════════════════════════════
# 插件面板統一規格（完整說明見 PLUGIN_PANEL_SPEC.md）
# ═══════════════════════════════════════════════════════════════════════
# 六個效果器面板（刪減EQ／1176／去齒音／修飾EQ／LA-2A／Reverb）共用人聲軌卡片下方同一個位置，
# `_StageTabs` 一次只開一個。以前每個面板尺寸不同（高 258~540px，1176 還比卡片寬 194px），
# 每切一次分頁，人聲卡片、播放列、混音摘要、整頁高度、捲軸全部跟著跳，1176 甚至把整頁撐出
# 視窗。所以外框尺寸、標題列、內距、元件大小都在這裡統一決定，面板一律繼承 `_PluginPanel`，
# 自己只負責把控制項排進 `self.body`。
# 字體大小（設定頁，2026-11-02）：字放大時面板跟著加高（+4＝332），七個面板照樣同一個高度；`theme.FONT_OFFSET`
# 在 import 之前就設好了（main.py），所以這些尺寸在模組載入時算一次就好（改字體大小要重開 App）。
PLUGIN_PANEL_HEIGHT = 300 + 8 * theme.FONT_OFFSET  # 七個面板固定同一個高度（切分頁版面不跳）
PLUGIN_PANEL_MARGINS = (12, 10, 12, 12)   # left, top, right, bottom
PLUGIN_PANEL_SPACING = 8                  # 標題列 ↔ 本體
PLUGIN_HEADER_HEIGHT = 28
PLUGIN_BODY_HEIGHT = (
    PLUGIN_PANEL_HEIGHT - PLUGIN_PANEL_MARGINS[1] - PLUGIN_PANEL_MARGINS[3]
    - PLUGIN_HEADER_HEIGHT - PLUGIN_PANEL_SPACING
)                                         # = 242
PLUGIN_BODY_MAX_WIDTH = 760               # 寬螢幕時本體置中、不整條拉滿（「插件視窗」比例）
# 本體內容（各分區＋間距）加起來的寬度上限。最小支援的版面是 1280×720、側邊欄展開：混音頁
# 1060 寬，扣掉直向捲軸、頁面內距、混音摘要（最小 260）後人聲卡片 ~692 → 本體 ~668；再留一點
# 餘裕，整頁才不會出現橫向捲軸。
PLUGIN_BODY_DESIGN_WIDTH = 650
PLUGIN_ZONE_SPACING = 12                  # 左控制區 ↔ 右回饋區
PLUGIN_ZONE_MARGINS = (12, 10, 12, 10)
PLUGIN_POWER_SIZE = 28                    # 電源／旁通鈕（標題列最右邊的圓形 LED）
KNOB_HERO_D = 112.0                       # 主旋鈕：只有一個主控的插件（去齒強度）
KNOB_LARGE_D = 54.0                       # 大旋鈕：1176 Input/Output、LA-2A 兩顆、Reverb 兩顆
KNOB_SMALL_D = 40.0                       # 小旋鈕：1176 Attack/Release
# 1176 指針錶（原本 360×200）。字放大時旋鈕下的字變寬，錶縮一點讓 1176 在 1060 寬的混音頁照樣放得下
VU_METER_SIZE = (278 - 4 * theme.FONT_OFFSET, 154 - 2 * theme.FONT_OFFSET)
_KNOB_TEXT_TOP = 12                       # 旋鈕下方標籤距離旋鈕直徑底的位置（避開底部刻度線）
_METER_TRACK_INSET = 10                   # 長條錶底槽上下內縮：最上／最下的刻度字才不會超出元件被切掉
# （EQ 面板 2026-10-26 起只剩曲線編輯器＋資訊列，原本左邊頻段列表的 EQ_BAND_LIST_WIDTH 拿掉了）


def _plugin_zone(kind: str = "controls") -> QFrame:
    """本體的分區外框：`controls`（控制區，深底）／`feedback`（回饋區：錶，淡藍底）。圓角、
    邊框統一；內距由呼叫端用 `PLUGIN_ZONE_MARGINS` 設在自己的 layout 上。"""
    bg = theme.BG_MAIN if kind == "controls" else "rgba(59, 130, 246, 0.10)"
    return widgets.styled_frame(
        f"background-color: {bg}; border: 1px solid {theme.BORDER}; border-radius: 10px;"
    )


def _power_button_style(on: bool) -> str:
    """電源／旁通鈕（`PLUGIN_POWER_SIZE` 圓形 LED）：開＝薄荷綠實心、關＝面板色＋邊框。
    1176／去齒音／LA-2A 共用。"""
    radius = PLUGIN_POWER_SIZE // 2
    if on:
        return (
            f"QPushButton {{ background-color: {theme.ACCENT2}; color: #06231C; "
            f"border: none; border-radius: {radius}px; font-size: {theme.fs(14)}px; font-weight: bold; }}"
        )
    return (
        f"QPushButton {{ background-color: {theme.PANEL_ELEVATED}; color: {theme.TEXT_MUTED}; "
        f"border: 1px solid {theme.BORDER}; border-radius: {radius}px; font-size: {theme.fs(14)}px; }}"
        f"QPushButton:hover {{ border-color: {theme.BORDER_ACCENT}; }}"
    )


class _PluginPanel(QFrame):
    """六個效果器面板共用的外框（插件面板統一規格，見 PLUGIN_PANEL_SPEC.md）：

    - 固定高度 `PLUGIN_PANEL_HEIGHT`，寬度跟著人聲卡片；
    - 標題列固定 `PLUGIN_HEADER_HEIGHT`：左邊「圖示＋標題」，右邊依序是「重置」、統一開關
      （「啟用中／旁通」狀態文字＋電源鈕，`_add_bypass()`，六個插件都有）；
    - 本體 `self.body`（橫向）固定 `PLUGIN_BODY_HEIGHT`、最寬 `PLUGIN_BODY_MAX_WIDTH` 並置中，
      一般排法是「左控制區＋右回饋區」（`_plugin_zone()`）。

    子類別**不要**自己設高度、外距或另外加標題列——尺寸只在這裡決定，切換分頁時版面才不會跳。"""

    def __init__(self, object_name: str, title: str, with_reset: bool = True,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName(object_name)
        self.setStyleSheet(
            f"#{object_name} {{ background-color: {theme.PANEL_ELEVATED}; "
            f"border-top: 1px solid {theme.BORDER}; "
            f"border-bottom-left-radius: 12px; border-bottom-right-radius: 12px; }}"
        )
        self.setFixedHeight(PLUGIN_PANEL_HEIGHT)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(*PLUGIN_PANEL_MARGINS)
        outer.setSpacing(PLUGIN_PANEL_SPACING)

        header = QWidget()
        header.setFixedHeight(PLUGIN_HEADER_HEIGHT)
        self.header_row = QHBoxLayout(header)
        self.header_row.setContentsMargins(0, 0, 0, 0)
        self.header_row.setSpacing(8)
        title_label = QLabel(title)
        title_label.setStyleSheet(
            f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(14)}px; font-weight: bold; background: transparent;"
        )
        self.header_row.addWidget(title_label)
        self.header_row.addStretch()
        if with_reset:
            reset_btn = widgets.link_label("重置")
            reset_btn.clicked.connect(self.reset)
            self.header_row.addWidget(reset_btn)
        outer.addWidget(header)

        # 本體置中：本體 stretch 1000、兩側 stretch 1——比上限窄的時候本體吃滿，比上限寬的時候
        # 本體停在上限、多的寬度平分給兩側。
        self.body_host = QWidget()
        self.body_host.setMaximumWidth(PLUGIN_BODY_MAX_WIDTH)
        self.body_host.setFixedHeight(PLUGIN_BODY_HEIGHT)
        self.body_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.body = QHBoxLayout(self.body_host)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(PLUGIN_ZONE_SPACING)
        body_row = QHBoxLayout()
        body_row.setSpacing(0)
        body_row.addStretch(1)
        body_row.addWidget(self.body_host, 1000)
        body_row.addStretch(1)
        outer.addLayout(body_row)

    # ── 統一開關（bypass）：六個插件都有，見 PLUGIN_PANEL_SPEC.md §3 ──────────

    def _add_bypass(self, name: str) -> None:
        """標題列右邊加上統一的開關：「啟用中／旁通」狀態文字＋電源鈕（`PLUGIN_POWER_SIZE`
        圓形 LED，預設開）。按下去只切換狀態並呼叫子類別的 `_emit_params()`；子類別在
        `_current_params()` 用 `self.is_enabled()` 填 `enabled`，`reset()`／
        `apply_saved_params()` 用 `_set_enabled_silent()` 設回去。"""
        self._bypass_name = name
        self._bypass_label = QLabel()
        self._bypass_label.setStyleSheet(
            f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(14)}px; background: transparent;"
        )
        self.header_row.addWidget(self._bypass_label)
        self._power_btn = QPushButton("⏻")
        self._power_btn.setCheckable(True)
        self._power_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._power_btn.setFixedSize(PLUGIN_POWER_SIZE, PLUGIN_POWER_SIZE)
        self._power_btn.setChecked(True)
        self._power_btn.toggled.connect(self._on_bypass_toggled)
        self.header_row.addWidget(self._power_btn)
        self._show_enabled(True)

    def is_enabled(self) -> bool:
        """開關是不是開著（`False`＝旁通）。"""
        return self._power_btn.isChecked()

    def _show_enabled(self, on: bool) -> None:
        self._power_btn.setStyleSheet(_power_button_style(on))
        self._power_btn.setToolTip(
            f"點擊旁通 {self._bypass_name}" if on else f"點擊啟用 {self._bypass_name}"
        )
        self._bypass_label.setText("啟用中" if on else "旁通")

    def _set_enabled_silent(self, on: bool) -> None:
        """設定開關但不發訊號（重置／還原存檔時用，呼叫端最後統一 `_emit_params()` 一次）。"""
        self._power_btn.blockSignals(True)
        self._power_btn.setChecked(on)
        self._power_btn.blockSignals(False)
        self._show_enabled(on)

    def _on_bypass_toggled(self, on: bool) -> None:
        self._show_enabled(on)
        self._emit_params()

    def set_enabled(self, on: bool) -> None:
        """跟使用者按電源鈕一樣（會發參數、推進引擎）；已經是這個狀態就什麼都不做。"""
        self._power_btn.setChecked(on)

    # ── AI 建議「帶我去調」（2026-10-30）：參數名稱（`*Params` 欄位）→ 面板上的控制（屬性名稱） ──
    GUIDE_WIDGETS: dict = {}

    def guide_target(self, param: str):
        """要標出來的控制：(元件, 元件裡的範圍或 None)。`enabled`＝電源鈕；不認得的參數標整個面板本體。"""
        if param == "enabled" and hasattr(self, "_power_btn"):
            return self._power_btn, None
        widget = getattr(self, self.GUIDE_WIDGETS.get(param, ""), None)
        return (widget, None) if isinstance(widget, QWidget) else (self.body_host, None)

    def _keep_controls_width(self, controls: QWidget, feedback: QWidget) -> None:
        """控制區／回饋區用 stretch 分寬度時，stretch 只保證最小寬、不保證 sizeHint：控制區裡的說明文字
        （`widgets.WrapLabel`）會在空間明明夠的時候就被折成兩行。這裡讓控制區至少拿到自己想要的寬度（說明
        一行），但不超過內容寬度預算 `PLUGIN_BODY_DESIGN_WIDTH`——字放大（設定頁「字體大小」）放不下時才換行。"""
        controls.ensurePolished()
        feedback.ensurePolished()
        budget = PLUGIN_BODY_DESIGN_WIDTH - feedback.sizeHint().width() - self.body.spacing()
        controls.setMinimumWidth(max(controls.minimumSizeHint().width(), min(controls.sizeHint().width(), budget)))

    def _emit_params(self) -> None:  # 子類別實作
        raise NotImplementedError

    def reset(self) -> None:  # 子類別實作（標題列的「重置」接到這裡）
        raise NotImplementedError


def _draw_meter_ticks(painter: QPainter, track: QRectF, ticks, tick_y) -> None:
    """長條錶的刻度：底槽右邊小橫槓＋數字，數字以刻度線為中心上下置中（14px）。底槽上下要內縮
    `_METER_TRACK_INSET`，最上／最下那個數字才不會超出元件被切掉（以前「0」只剩下半截）。"""
    font = painter.font()
    font.setPixelSize(theme.fs(14))
    painter.setFont(font)
    metrics = QFontMetrics(font)
    center = (metrics.ascent() - metrics.descent()) / 2.0
    painter.setPen(QPen(QColor(theme.TEXT_MUTED), 1))
    ys = [tick_y(db) for db in ticks]
    stride = _tick_label_stride(ys, metrics.capHeight() + 4)
    for i, (db, y) in enumerate(zip(ticks, ys)):
        painter.drawLine(QPointF(track.right() + 1, y), QPointF(track.right() + 4, y))
        if i % stride == 0:
            painter.drawText(QPointF(track.right() + 6, y + center), str(db))


def _tick_label_stride(ys: list, min_gap: float) -> int:
    """刻度字隔幾個標一個：字放大（設定頁「字體大小」）之後刻度字會疊在一起，挑最小的間隔讓標出來的字
    上下至少差 `min_gap`（數字高＋4）。刻度線照樣每個都畫。"""
    stride = 1
    while stride < len(ys) and any(abs(ys[i + stride] - ys[i]) < min_gap for i in range(0, len(ys) - stride, stride)):
        stride += 1
    return stride


def _meter_width(bar_left: int, bar_w: int) -> int:
    """長條錶的寬度：底槽＋刻度線＋最寬的刻度字（"-60"）。照字級算（以前寫死 48／54，字放大之後數字被切掉）。"""
    font = QFont()
    font.setPixelSize(theme.fs(14))
    return bar_left + bar_w + 6 + QFontMetrics(font).horizontalAdvance("-60") + 2


def _update_bar_meter(widget: QWidget, new: tuple, track: QRectF) -> None:
    """長條錶的 (顯示值, 峰值) 跟**上一次畫出來的**差超過 `_METER_REDRAW_EPS_DB` 才重畫，而且只重畫
    色條那一欄（刻度文字不動）。

    2026-10-27 修：以前是跟「上一次呼叫」比——數值慢慢飄的時候（LA-2A release 慢段的尾巴，每 16ms
    只降 ~0.003dB）每一次都小於門檻、永遠不重畫，螢幕上的色條就卡在開始慢下來那個高度（例如 0.9dB），
    數字讀數卻一路降到 0.0dB（使用者回報「數字已經沒在壓縮了，紅色量條還殘留」）。改成跟畫出來的那份比，
    小變化會累積，累積到門檻就重畫。錶的 `reset()` 要把 `_bar_drawn` 清成 None（強制下次重畫）。"""
    drawn = getattr(widget, "_bar_drawn", None)
    if drawn is not None and all(abs(a - b) < _METER_REDRAW_EPS_DB for a, b in zip(drawn, new)):
        return
    widget._bar_drawn = new
    widget.update(track.toAlignedRect().adjusted(-1, -2, 1, 2))  # 峰值橫槓筆寬 2px


def _cached_layer(widget: QWidget, attr: str, draw, extra_key: tuple = ()) -> QPixmap:
    """自繪元件不會變的部分（錶面、刻度、波形…）畫成一張透明底的圖快取在 `widget.<attr>`，
    只有尺寸／縮放比例（＋`extra_key`）變了才重畫。播放中錶和播放頭每 16ms 重畫一次，每次都
    重畫刻度文字／漸層／波形，會一直佔著 UI 執行緒（＝GIL）跟 audio callback 搶（實測 1176
    VU 錶每次 2.75ms、開著面板時光畫錶就吃掉 UI 執行緒 ~26%）。`draw(painter)` 拿到的
    painter 已開抗鋸齒、字型跟元件一樣。"""
    dpr = widget.devicePixelRatioF()
    key = (widget.width(), widget.height(), dpr) + extra_key
    cached = getattr(widget, attr, None)
    if cached is not None and cached[0] == key:
        return cached[1]
    pixmap = QPixmap(max(1, round(widget.width() * dpr)), max(1, round(widget.height() * dpr)))
    pixmap.setDevicePixelRatio(dpr)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setFont(widget.font())
    draw(painter)
    painter.end()
    setattr(widget, attr, (key, pixmap))
    return pixmap

# 兩軌共用的時間軸緩衝：可拖曳／顯示範圍 = [-此值, 最長那軌時長+此值]
DISPLAY_PADDING_SEC = 30.0
# 點選音軌後 ← → 微調偏移（2026-11-30，混音實戰教學 §3.1）：每按一次 10 毫秒，按住 Shift 每次 0.1 秒
NUDGE_FINE_SEC = 0.01
NUDGE_COARSE_SEC = 0.1

SLOT_LABELS = {"instrumental": "伴奏", "vocal": "人聲"}
SLOT_GLYPHS = {"instrumental": "🎵", "vocal": "🎤"}
SLOT_ACCENTS = {"instrumental": theme.ACCENT_BLUE, "vocal": theme.ACCENT}

_TICK_STEPS = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600]


def _format_duration(seconds: float) -> str:
    sign = "-" if seconds < 0 else ""
    total = int(round(abs(seconds)))
    minutes, secs = divmod(total, 60)
    return f"{sign}{minutes:02d}:{secs:02d}"


def _pick_tick_step(display_seconds: float, target_ticks: int = 8) -> float:
    raw = display_seconds / target_ticks
    for step in _TICK_STEPS:
        if step >= raw:
            return step
    return _TICK_STEPS[-1]


def _parse_sample_rate(value) -> int:
    try:
        return int(str(value).split()[0])
    except Exception:
        return DEFAULT_SAMPLE_RATE


def _parse_int(value, default: int) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _default_output_id() -> bytes | None:
    """Windows 目前的預設輸出裝置 ID（Qt 的 `QMediaDevices`），查不到就回傳None。"""
    if QMediaDevices is None:
        return None
    try:
        return bytes(QMediaDevices.defaultAudioOutput().id())
    except Exception:
        return None


def _resolve_output_device(name) -> int | None:
    """把 SettingsPage 存的裝置名稱轉成 sounddevice 的裝置index，找不到就回傳None（系統預設）。
    「跟隨系統預設」（`FOLLOW_SYSTEM_DEFAULT`）一律回傳None，引擎才會每次播放都重新問
    Windows 現在的預設輸出是哪個。"""
    if not name or name == FOLLOW_SYSTEM_DEFAULT or sd is None:
        return None
    try:
        for idx, info in enumerate(sd.query_devices()):
            if info.get("max_output_channels", 0) <= 0:
                continue
            dev_name = info["name"].strip()
            if dev_name == name or dev_name.startswith(name) or str(name).startswith(dev_name):
                return idx
    except Exception:
        pass
    return None


class _TrackHeader(QWidget):
    """音軌左側區塊：檔名（過長省略）＋音量條(±15dB，hover顯示目前dB)＋靜音鈕。
    （原本這裡人聲軌還有一顆「🎚 EQ」展開/收合鈕，2026-08-21改成搬到`MixPage`右上角
    的`_StageTabs`流程分頁列，這裡不再持有EQ相關的按鈕/訊號。）"""

    volume_changed = Signal(float)
    mute_toggled = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedWidth(TRACK_HEADER_WIDTH)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)

        self._name_label = QLabel("")
        self._name_label.setStyleSheet(
            f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(14)}px; font-weight: bold; background: transparent;"
        )
        layout.addWidget(self._name_label)

        self._slider = widgets.slider(int(VOLUME_RANGE_DB[0]), int(VOLUME_RANGE_DB[1]), 0)
        self._slider.setToolTip("+0 dB")
        self._slider.valueChanged.connect(self._on_slider_changed)
        layout.addWidget(self._slider)

        self._mute_btn = QPushButton(theme.button_text("🔈", "靜音"))
        self._mute_btn.setCheckable(True)
        self._mute_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mute_btn.setStyleSheet(self._mute_style(False))
        self._mute_btn.toggled.connect(self._on_mute_toggled)
        layout.addWidget(self._mute_btn)

        layout.addStretch()

    def set_track_name(self, name: str) -> None:
        metrics = QFontMetrics(self._name_label.font())
        elided = metrics.elidedText(name, Qt.TextElideMode.ElideRight, TRACK_HEADER_WIDTH - 24)
        self._name_label.setText(elided)
        self._name_label.setToolTip(name)

    # ── 存檔用：讀取／套用目前的音量＋靜音狀態 ──────────────

    def get_volume_db(self) -> float:
        return float(self._slider.value())

    def get_muted(self) -> bool:
        return self._mute_btn.isChecked()

    def set_volume_db(self, db: float) -> None:
        """套用一個存檔存的音量值：直接呼叫`setValue`（不blockSignals），沿用滑桿原本
        的`valueChanged`訊號鏈（`_on_slider_changed`→`volume_changed`）推進engine＋更新
        混音摘要面板，不用另外重寫一份套用邏輯。"""
        self._slider.setValue(int(round(db)))

    def set_muted(self, muted: bool) -> None:
        """同上，沿用`toggled`訊號鏈（`_on_mute_toggled`→`mute_toggled`）。"""
        self._mute_btn.setChecked(muted)

    def reset(self) -> None:
        self._slider.blockSignals(True)
        self._slider.setValue(0)
        self._slider.setToolTip("+0 dB")
        self._slider.blockSignals(False)
        self._mute_btn.blockSignals(True)
        self._mute_btn.setChecked(False)
        self._mute_btn.setText(theme.button_text("🔈", "靜音"))
        self._mute_btn.setStyleSheet(self._mute_style(False))
        self._mute_btn.blockSignals(False)

    def _on_slider_changed(self, value: int) -> None:
        text = f"{value:+d} dB"
        self._slider.setToolTip(text)
        QToolTip.showText(QCursor.pos(), text, self._slider)
        self.volume_changed.emit(float(value))

    def _on_mute_toggled(self, checked: bool) -> None:
        self._mute_btn.setText(theme.button_text("🔇", "已靜音") if checked else theme.button_text("🔈", "靜音"))
        self._mute_btn.setStyleSheet(self._mute_style(checked))
        self.mute_toggled.emit(checked)

    @staticmethod
    def _mute_style(active: bool) -> str:
        if active:
            return (
                f"QPushButton {{ background-color: {theme.DANGER_TEXT}; color: white; border: none; "
                f"border-radius: 8px; padding: 6px 10px; font-size: {theme.fs(14)}px; }}"
            )
        return (
            f"QPushButton {{ background-color: {theme.PANEL_ELEVATED}; color: {theme.TEXT_SECONDARY}; "
            f"border: 1px solid {theme.BORDER}; border-radius: 8px; padding: 6px 10px; font-size: {theme.fs(14)}px; }}"
            f"QPushButton:hover {{ border-color: {theme.BORDER_ACCENT}; }}"
        )


_CURVE_FREQ_MIN_HZ = 20.0
_CURVE_FREQ_MAX_HZ = 20000.0
# 兩種 EQ 的增益軸都是 ±12dB（2026-10-26 使用者要求；刪減EQ 原本是 -24~+6，高通的滾降現在低於 -12dB
# 的部分貼在底邊）。可以調的增益 2026-10-27 也放寬成 ±12dB（`EQ_GAIN_RANGE_DB`）＝節點可以拖到上下邊。
_CURVE_GAIN_RANGE_DB = (-12.0, 12.0)
_CURVE_GRID_FREQS_HZ = (20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000)
_CURVE_GRID_GAINS_DB = (-12, -6, -3, 0, 3, 6, 12)
_CURVE_MINOR_GAINS_DB = (-3, 3)  # 2026-10-27 使用者要求加 ±3dB 標示：細的點線，跟主格線區分
# left, top, right, bottom。兩種 EQ 的建議範圍標註（引導教學模式才顯示）畫在繪圖區上方，要留 44
# （兩行：曲線圖窄的時候標註會互相重疊，重疊的排到第二行，不會壓到 0dB 線上的節點）；沒有標註時 12。
# 字放大（設定頁「字體大小」，`theme.FONT_OFFSET`）時左邊的增益字、下面的頻率字、上方兩行標註都要多留位置。
_CURVE_MARGIN = (30 + 2 * theme.FONT_OFFSET, 44 + 3 * theme.FONT_OFFSET, 8, 18 + theme.FONT_OFFSET)
_CURVE_MARGIN_PLAIN = (30 + 2 * theme.FONT_OFFSET, 12 + theme.FONT_OFFSET, 8, 18 + theme.FONT_OFFSET)
_CURVE_NODE_RADIUS = 5.5
_BYPASSED_CURVE_OPACITY = 0.3  # EQ 旁通時曲線／節點的不透明度
_CURVE_NODE_HIT_RADIUS = 13.0
_CURVE_RESPONSE_POINTS = 240
# 即時頻譜（2026-10-28，`ui.spectrum`）：填色由上往下變淡。2026-10-30 使用者要求醒目一點：淡紫灰（填色 64→14、
# 線 150）→ 淡藍 `theme.SPECTRUM`、填色加深，跟紫色的 EQ 曲線、彩色節點照樣分得開。
# 2026-11-30 外框線改成品牌藍 `theme.ACCENT_BLUE`（使用者：「頻譜的曲線外框現在是白色，改成與風格相符的藍色」：
# 淡藍 #7DA6F5 的細線在深色底上看起來接近白色），填色照舊淡藍。
_SPECTRUM_COLOR = theme.SPECTRUM
_SPECTRUM_LINE_COLOR = theme.ACCENT_BLUE
_SPECTRUM_FILL_ALPHA = (120, 36)  # 繪圖區頂端、底端
_SPECTRUM_LINE_ALPHA = 255
_SPECTRUM_EQ_KEYS = ("eq", "modify_eq")  # 有即時頻譜的處理器（兩種 EQ，人聲軌）

# ── EQ 曲線編輯（2026-10-26：拉桿取消，直接在曲線上操作） ────────────────────
# 使用者要求：①兩種 EQ 的拉桿介面取消，直接在曲線圖上操作；②滑鼠移到節點上時，圖下方用文字顯示
# ±dB 跟 Hz；③頻段不再限制在各自的頻率範圍，只要不撞到相鄰的頻段就能任意拖；④Q 改成「滑鼠在節點
# 上時用滾輪調」，敏感度偏低。
_EQ_MIN_BAND_RATIO = EQ_MIN_BAND_RATIO  # 相鄰兩個頻段至少差 1/6 八度（規則在 effects，AI 建議也用同一套）
_EQ_Q_WHEEL_STEP = 1.05                  # 滾輪一格（120）Q ×1.05／÷1.05：0.3→5.0 要 ~58 格
_EQ_INFO_HINT = "把滑鼠移到節點上看數值　·　拖曳：頻率／增益　·　滾輪：Q　·　雙擊：增益歸零"

_ZONE_RUMBLE_COLOR = "#FACC15"  # 琥珀黃：跟藍、紫、薄荷綠分得開（修飾EQ 的節點也用這個顏色）
# 刪減EQ 四個節點的顏色＝預設所在那段建議範圍的顏色（2026-12-01：Band 1 藍／2 黃／3 紫／4 綠；以前混濁度紫、
# 鼻音綠、咬字攻擊性紅，換了位置之後節點跟色塊顏色會對不上）。key 跟 `SurgicalEQParams` 欄位前綴一致。
_CURVE_BAND_COLORS = {
    "highpass": theme.ACCENT_BLUE,
    "mud": _ZONE_RUMBLE_COLOR,
    "nasal": theme.ACCENT,
    "attack": theme.ACCENT2,
}
# 刪減EQ 的「建議範圍」：曲線圖上的淡色塊＋文字（教學用，告訴學員這類問題通常在哪；節點可以拖出去；**只在引導教學模式
# 開著時顯示**）。(起 Hz, 迄 Hz, 文字, 顏色)，起＝None＝從圖的最左邊開始。
# 2026-12-01 使用者改成「80Hz 以下 多為無用噪音／80~200Hz 轟鳴／200~500Hz 混濁感／500~1000Hz 鼻音、盒子音」，
# 「咬字攻擊性」（3k~5k）拿掉（以前是 80~120／200~300／500~800／3k~5k，綁在各節點上）；「把各個 band 放在合適的位置，
# 應該有 4 個」→ 一段一個節點：預設位置（`effects.DEFAULT_*_HZ`）各在一段裡、節點跟那段同色（`_CURVE_BAND_COLORS`）。
# 節點可以自由拖出去，這張表只是教學提示。
_SURGICAL_ZONES = (
    (None, 80.0, "多為無用噪音", theme.ACCENT_BLUE),
    (80.0, 200.0, "轟鳴", _ZONE_RUMBLE_COLOR),
    (200.0, 500.0, "混濁感", theme.ACCENT),
    (500.0, 1000.0, "鼻音、盒子音", theme.ACCENT2),
)
# 7 段的節點顏色（低頻→高頻的光譜排序）。刪減EQ 只有 4 段、剛好用得完 4 個品牌色；修飾EQ 7 段只能
# 另外配一組，這是刻意挑的可視色，不是 `theme.py` 的品牌色票。
_MODIFY_BAND_COLORS = {
    "chest": "#60A5FA",       # 藍
    "proximity": "#22D3EE",   # 青
    "boxy": "#4ADE80",        # 綠
    "effort": "#FACC15",      # 黃
    "presence": "#FB923C",    # 橘
    "brightness": "#F472B6",  # 粉
    "air": "#C084FC",         # 紫
}
# 修飾EQ 的「建議範圍」（2026-12-06 使用者：「新增修飾EQ 在引導教學模式下的介面，如同刪減EQ 一樣將區塊顯示在頻譜」，
# 七段照使用者給的：100~200 厚度／200~300 飽滿度／300~500 溫暖感／1k~3k 中頻清晰度／3k~5k 穿透力／5k~10k 明亮度／
# 10k 以上 空氣感）：跟刪減EQ 一樣只在引導教學模式開著時畫，(起 Hz, 迄 Hz, 文字, 顏色)，迄＝None＝畫到圖的最右邊。
# 500~1000Hz 沒有（使用者沒列）。2026-12-07 起一段＝一個節點（使用者：「把修飾EQ 節點挪進各段，名稱也改成色塊文字」），
# 所以直接從 `MODIFY_EQ_BANDS`（名稱、建議範圍）產生，顏色＝那個節點的顏色；節點照樣可以自由拖出去。
_MODIFY_ZONES = tuple(
    (lo, None if hi >= 20000.0 else hi, name, _MODIFY_BAND_COLORS[slug])
    for slug, name, _kind, (lo, hi), _default in MODIFY_EQ_BANDS
)


def _format_hz_label(hz: float) -> str:
    return f"{hz / 1000:g}k" if hz >= 1000 else f"{hz:g}"


def _format_freq(hz: float) -> str:
    """節點資訊列用的頻率文字：650 Hz／4.00 kHz／12.5 kHz。"""
    if hz < 1000:
        return f"{hz:.0f} Hz"
    return f"{hz / 1000:.2f} kHz" if hz < 10000 else f"{hz / 1000:.1f} kHz"


_neighbor_freq_limits = eq_neighbor_limits  # 第 index 個頻段可以拖到的頻率範圍（見 `effects.eq_neighbor_limits()`）


def _enforce_band_order(freqs: list[float], sample_rate: int) -> list[float]:
    """存檔讀回來（或程式設定）的頻率：夾在 20Hz~上限、由低到高、相鄰至少差 `_EQ_MIN_BAND_RATIO`。"""
    top = eq_max_freq(sample_rate)
    out = [min(max(f, EQ_MIN_FREQ_HZ), top) for f in freqs]
    for i in range(1, len(out)):
        out[i] = max(out[i], out[i - 1] * _EQ_MIN_BAND_RATIO)
    if out and out[-1] > top:
        out[-1] = top
        for i in range(len(out) - 2, -1, -1):
            out[i] = min(out[i], out[i + 1] / _EQ_MIN_BAND_RATIO)
    return out


def _finite(value, default: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) else default


class _EQCurveBase(QFrame):
    """兩種 EQ 共用的曲線編輯器（Pro-Q 風格，2026-10-26 起是唯一的操作方式，拉桿取消）：

    - 拖曳節點：左右＝頻率、上下＝增益（`band_dragged`）。頻率只受「左右鄰居」限制（`_neighbor_freq_limits()`，
      不會撞在一起），不再有各頻段的固定範圍；增益 ±12dB（2026-10-27 從 ±6 放寬）。高通（刪減EQ）只能左右拖。
    - 滑鼠停在節點上滾滾輪：Q（`band_q_changed`，一格 ×/÷`_EQ_Q_WHEEL_STEP`，敏感度刻意偏低）。只有
      「滑鼠真的移到節點上」（`_hovered`）才吃滾輪——捲動整頁時節點剛好捲到游標底下不會誤改 Q，
      事件照樣往外傳讓頁面捲動（跟「重要的坑」第 24 點同一個精神）。
    - 雙擊節點：增益歸零、Q 回預設（`band_reset`）。
    - 滑鼠停在／拖著哪個節點（`active_band()`）改變時發 `hover_changed`，面板在圖下方用文字顯示數值。
    - 背後的即時頻譜（2026-10-28）：面板播放時每 16ms `set_spectrum()` 一次（已經分析＋平滑好的 dB，`ui.spectrum`），
      畫在格線之後、0dB 線／曲線之前，縱軸是自己的 dB 範圍（`SPECTRUM_TOP_DB`～`SPECTRUM_BOTTOM_DB`），跟 ±12dB 無關。
      因為要 60fps 重畫：格線＋座標字＋建議範圍快取成一張圖（`_cached_layer()`），響應曲線依參數快取。

    - 建議範圍（`ZONES`＝(起 Hz, 迄 Hz, 文字, 顏色)，起／迄＝None＝圖的最左／最右；刪減EQ `_SURGICAL_ZONES`、
      2026-12-06 起修飾EQ `_MODIFY_ZONES`）：淡色塊＋上方文字，是教學內容，**只在引導教學模式開著時畫**
      （`ui.tutorial`），關掉時連上方留給文字的空間也收起來、繪圖區變高。跟節點沒有一對一，節點照樣可以拖出去。

    曲線圖本身不存會餵引擎的狀態：數值的唯一來源是面板的 `_params`，這裡只保存 `set_params()` 給的
    最後一份拿來畫圖／算鄰居範圍。子類別提供頻段表 `BANDS`＝(key, 名稱, 顏色, 有增益, 有Q) 與響應函式。"""

    band_dragged = Signal(str, float, float)  # key, freq_hz, gain_db
    band_q_changed = Signal(str, float)       # key, q
    band_reset = Signal(str)                  # key
    hover_changed = Signal(str)               # key（""＝沒有）

    BANDS: tuple = ()
    ZONES: tuple = ()
    GAIN_RANGE_DB = _CURVE_GAIN_RANGE_DB
    GRID_GAINS_DB = _CURVE_GRID_GAINS_DB
    MARGIN = _CURVE_MARGIN_PLAIN

    def __init__(self, object_name: str, params, min_height: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName(object_name)
        self.setStyleSheet(
            f"#{object_name} {{ background-color: {theme.BG_MAIN}; border: 1px solid {theme.BORDER}; "
            f"border-radius: 10px; }}"
        )
        self.setMinimumHeight(min_height)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self._params = params
        self._sample_rate = DEFAULT_SAMPLE_RATE
        self._dragging: str | None = None
        self._hovered: str | None = None
        self._active: str | None = None
        self._keys = tuple(b[0] for b in self.BANDS)
        self._spec = {b[0]: b for b in self.BANDS}
        # 依參數快取（`set_params()` 清掉）：響應曲線 (繪圖區, 曲線, 填色) 與各節點的高度
        self._response_cache: tuple | None = None
        self._node_gains: dict[str, float] = {}
        self._spectrum: np.ndarray | None = None  # 即時頻譜（各點 dB）；None＝不畫
        self._spectrum_x: tuple | None = None     # (繪圖區, 各點 x)
        self._zone_label_boxes: list[tuple[str, QRectF]] = []  # 給測試看：每個標註畫在哪（文字、範圍）
        if self.ZONES:
            tutorial_mode().changed.connect(self.update)

    # ── 給子類別覆寫 ────────────────────────────────────

    def _response_db(self, freqs: np.ndarray) -> np.ndarray:
        raise NotImplementedError

    def _node_gain(self, key: str) -> float:
        return float(getattr(self._params, f"{key}_gain_db"))

    # ── 建議範圍（引導教學模式） ─────────────────────────

    def zones_visible(self) -> bool:
        return bool(self.ZONES) and tutorial_mode().is_enabled()

    def zone_spans(self, rect: QRectF) -> list[tuple[float, float, str, str]]:
        """建議範圍在繪圖區的 x 範圍：(左, 右, 文字, 顏色)。"""
        spans = []
        for flo, fhi, text, color in self.ZONES:
            x0 = rect.left() if flo is None else self._freq_to_x(flo, rect)
            x1 = rect.right() if fhi is None else self._freq_to_x(fhi, rect)
            spans.append((x0, x1, text, color))
        return spans

    def _draw_zones(self, painter: QPainter, rect: QRectF) -> None:
        """畫在格線之後、曲線之前：建議範圍的淡色塊＋繪圖區上方的文字。"""
        self._zone_label_boxes = []
        if not self.zones_visible():
            return  # 建議範圍是教學內容
        spans = self.zone_spans(rect)
        for x0, x1, _text, color in spans:
            zone_color = QColor(color)
            zone_color.setAlpha(22)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(zone_color)
            painter.drawRect(QRectF(x0, rect.top(), max(x1 - x0, 1.0), rect.height()))
        # 文字以建議範圍中心為準，左右不超出繪圖區；跟同一行前面的標註重疊就往下排一行
        metrics = QFontMetrics(painter.font())
        placed: list[tuple[int, float, float]] = []
        for x0, x1, text, color in spans:
            text_w = metrics.horizontalAdvance(text)
            center_x = (x0 + x1) / 2.0
            left = max(rect.left() + 2, min(center_x - text_w / 2.0, rect.right() - 2 - text_w))
            right = left + text_w
            line = 0
            while any(r == line and left < b + 8 and right + 8 > a for r, a, b in placed):
                line += 1
            placed.append((line, left, right))
            box = QRectF(left, 3 + line * (metrics.height() + 1), text_w + 2, metrics.height() + 2)
            self._zone_label_boxes.append((text, box))
            label_color = QColor(color)
            label_color.setAlpha(220)
            painter.setPen(QPen(label_color))
            painter.drawText(box, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop), text)

    # ── 對外 ────────────────────────────────────────────

    def set_params(self, params, sample_rate: int | None = None) -> None:
        self._params = params
        if sample_rate is not None:
            self._sample_rate = sample_rate
        self._response_cache = None
        self._node_gains = {}
        self.update()

    def set_spectrum(self, values: np.ndarray | None) -> None:
        """即時頻譜（`ui.spectrum.SPECTRUM_FREQ_RANGE_HZ` 上每個顯示點的 dB）；None＝不畫。只重畫繪圖區。"""
        if values is None and self._spectrum is None:
            return
        self._spectrum = values
        self.update(self._plot_rect().toAlignedRect().adjusted(-2, -2, 2, 2))

    def spectrum(self) -> np.ndarray | None:
        return self._spectrum

    def active_band(self) -> str | None:
        """現在拖著或滑鼠停著的節點（給面板的資訊列用）。"""
        return self._dragging or self._hovered

    def node_rect(self, key: str, radius: int = 14) -> QRect | None:
        """節點在這個元件裡的位置（AI 建議「帶我去調」標這裡）。"""
        if key not in self._spec:
            return None
        pos = self._node_position(key, self._plot_rect()).toPoint()
        return QRect(pos.x() - radius, pos.y() - radius, 2 * radius, 2 * radius)

    def _update_active(self) -> None:
        active = self.active_band()
        if active != self._active:
            self._active = active
            self.hover_changed.emit(active or "")

    # ── 座標 ────────────────────────────────────────────

    def _margin(self) -> tuple:
        return _CURVE_MARGIN if self.zones_visible() else self.MARGIN

    def _plot_rect(self) -> QRectF:
        left, top, right, bottom = self._margin()
        return QRectF(left, top, max(self.width() - left - right, 1), max(self.height() - top - bottom, 1))

    def _freq_to_x(self, freq_hz: float, rect: QRectF) -> float:
        freq_hz = max(_CURVE_FREQ_MIN_HZ, min(_CURVE_FREQ_MAX_HZ, freq_hz))
        t = math.log10(freq_hz / _CURVE_FREQ_MIN_HZ) / math.log10(_CURVE_FREQ_MAX_HZ / _CURVE_FREQ_MIN_HZ)
        return rect.left() + t * rect.width()

    def _x_to_freq(self, x: float, rect: QRectF) -> float:
        t = max(0.0, min(1.0, (x - rect.left()) / rect.width()))
        return _CURVE_FREQ_MIN_HZ * (_CURVE_FREQ_MAX_HZ / _CURVE_FREQ_MIN_HZ) ** t

    def _gain_to_y(self, gain_db: float, rect: QRectF) -> float:
        lo, hi = self.GAIN_RANGE_DB
        t = (gain_db - lo) / (hi - lo)
        return rect.bottom() - max(0.0, min(1.0, t)) * rect.height()

    def _y_to_gain(self, y: float, rect: QRectF) -> float:
        lo, hi = self.GAIN_RANGE_DB
        t = 1.0 - max(0.0, min(1.0, (y - rect.top()) / rect.height()))
        return lo + t * (hi - lo)

    def _freqs(self) -> list[float]:
        return [float(getattr(self._params, f"{k}_hz")) for k in self._keys]

    def _node_position(self, key: str, rect: QRectF) -> QPointF:
        freq = float(getattr(self._params, f"{key}_hz"))
        gain = self._node_gains.get(key)
        if gain is None:
            gain = self._node_gains[key] = self._node_gain(key)
        return QPointF(self._freq_to_x(freq, rect), self._gain_to_y(gain, rect))

    def _hit_test(self, pos: QPointF, rect: QRectF) -> str | None:
        best, best_dist = None, _CURVE_NODE_HIT_RADIUS
        for key in self._keys:
            node = self._node_position(key, rect)
            dist = math.hypot(pos.x() - node.x(), pos.y() - node.y())
            if dist <= best_dist:
                best, best_dist = key, dist
        return best

    # ── 滑鼠 ────────────────────────────────────────────

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if event.button() != Qt.MouseButton.LeftButton:
            return
        hit = self._hit_test(event.position(), self._plot_rect())
        if hit is not None:
            self._dragging = hit
            self._hovered = hit
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self._update_active()
            self.update()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        rect = self._plot_rect()
        pos = event.position()
        if self._dragging is None:
            hovered = self._hit_test(pos, rect)
            if hovered != self._hovered:
                self._hovered = hovered
                self.setCursor(Qt.CursorShape.OpenHandCursor if hovered else Qt.CursorShape.ArrowCursor)
                self._update_active()
                self.update()
            return
        key = self._dragging
        index = self._keys.index(key)
        lo, hi = _neighbor_freq_limits(self._freqs(), index, self._sample_rate)
        freq = max(lo, min(hi, self._x_to_freq(pos.x(), rect)))
        if self._spec[key][3]:
            glo, ghi = EQ_GAIN_RANGE_DB
            gain = max(glo, min(ghi, self._y_to_gain(pos.y(), rect)))
        else:
            gain = 0.0  # 高通沒有增益，這個值會被忽略
        self.band_dragged.emit(key, freq, gain)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._dragging = None
        hovered = self._hit_test(event.position(), self._plot_rect())
        self._hovered = hovered
        self.setCursor(Qt.CursorShape.OpenHandCursor if hovered else Qt.CursorShape.ArrowCursor)
        self._update_active()
        self.update()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 (Qt override)
        hit = self._hit_test(event.position(), self._plot_rect())
        if hit is not None and event.button() == Qt.MouseButton.LeftButton:
            self.band_reset.emit(hit)

    def wheelEvent(self, event) -> None:  # noqa: N802 (Qt override)
        hit = self._hit_test(event.position(), self._plot_rect())
        # 只有滑鼠真的移到節點上（`_hovered`）才調 Q；捲頁時節點剛好捲到游標底下不算（事件往外傳，頁面照捲）
        if hit is None or hit != self._hovered or not self._spec[hit][4]:
            event.ignore()
            return
        delta = event.angleDelta().y() or event.angleDelta().x()
        if delta:
            q = float(getattr(self._params, f"{hit}_q"))
            self.band_q_changed.emit(hit, q * (_EQ_Q_WHEEL_STEP ** (delta / 120.0)))
        event.accept()

    def leaveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if self._dragging is None:
            self._hovered = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self._update_active()
            self.update()

    # ── 繪圖 ────────────────────────────────────────────

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self._plot_rect()
        # 格線＋座標字＋建議範圍：播放時頻譜每 16ms 重畫一次，這些不會變的快取成一張圖
        grid_key = (self._margin(), tutorial_mode().is_enabled())
        painter.drawPixmap(0, 0, _cached_layer(self, "_grid_cache", self._draw_grid, grid_key))
        self._draw_spectrum(painter, rect)

        zero_y = self._gain_to_y(0.0, rect)
        painter.setPen(QPen(QColor(theme.BORDER_ACCENT), 1))
        painter.drawLine(QPointF(rect.left(), zero_y), QPointF(rect.right(), zero_y))

        # 旁通時曲線／節點畫淡（設定值照樣看得到、照樣可以拖）
        if not self._params.enabled:
            painter.setOpacity(_BYPASSED_CURVE_OPACITY)

        line, fill = self._response_polygons(rect)
        fill_color = QColor(theme.ACCENT)
        fill_color.setAlpha(26)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill_color)
        painter.drawPolygon(fill)
        painter.setPen(QPen(QColor(theme.ACCENT), 2.2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolyline(line)

        active = self.active_band()
        for key, _name, color, *_ in self.BANDS:
            node = self._node_position(key, rect)
            radius = _CURVE_NODE_RADIUS + (2.5 if key == active else 0)
            if key == active:  # 現在操作的節點加一圈外框，對應下方資訊列
                ring = QColor(color)
                ring.setAlpha(90)
                painter.setPen(QPen(ring, 6))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(node, radius + 2, radius + 2)
            painter.setPen(QPen(QColor(theme.BG_MAIN), 2))
            painter.setBrush(QColor(color))
            painter.drawEllipse(node, radius, radius)

    def _response_polygons(self, rect: QRectF) -> tuple[QPolygonF, QPolygonF]:
        """響應曲線（折線）＋填色（曲線到 0dB 線）。參數或繪圖區沒變就用上次算好的（`sosfreqz` 240 點）。"""
        key = (rect.left(), rect.top(), rect.width(), rect.height())
        cached = self._response_cache
        if cached is not None and cached[0] == key:
            return cached[1], cached[2]
        freqs = np.geomspace(_CURVE_FREQ_MIN_HZ, _CURVE_FREQ_MAX_HZ, _CURVE_RESPONSE_POINTS)
        gains = self._response_db(freqs)
        points = [QPointF(self._freq_to_x(f, rect), self._gain_to_y(g, rect)) for f, g in zip(freqs, gains)]
        zero_y = self._gain_to_y(0.0, rect)
        line = QPolygonF(points)
        fill = QPolygonF(points + [QPointF(rect.right(), zero_y), QPointF(rect.left(), zero_y)])
        self._response_cache = (key, line, fill)
        return line, fill

    def _draw_spectrum(self, painter: QPainter, rect: QRectF) -> None:
        """即時頻譜：由上往下變淡的填色＋一條細線。旁通時照常畫（那就是現在聽到的聲音）。"""
        values = self._spectrum
        if values is None:
            return
        key = (rect.left(), rect.top(), rect.width(), rect.height(), values.shape[0])
        if self._spectrum_x is None or self._spectrum_x[0] != key:
            lo, hi = SPECTRUM_FREQ_RANGE_HZ
            t = np.log10(spectrum_freqs() / lo) / math.log10(hi / lo)
            self._spectrum_x = (key, (rect.left() + t * rect.width()).tolist())
        xs = self._spectrum_x[1]
        level = np.clip((values - SPECTRUM_BOTTOM_DB) / (SPECTRUM_TOP_DB - SPECTRUM_BOTTOM_DB), 0.0, 1.0)
        ys = (rect.bottom() - level * rect.height()).tolist()
        points = [QPointF(x, y) for x, y in zip(xs, ys)]
        gradient = QLinearGradient(0.0, rect.top(), 0.0, rect.bottom())
        for stop, alpha in zip((0.0, 1.0), _SPECTRUM_FILL_ALPHA):
            color = QColor(_SPECTRUM_COLOR)
            color.setAlpha(alpha)
            gradient.setColorAt(stop, color)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gradient)
        painter.drawPolygon(QPolygonF(points + [QPointF(rect.right(), rect.bottom()), QPointF(rect.left(), rect.bottom())]))
        line_color = QColor(_SPECTRUM_LINE_COLOR)
        line_color.setAlpha(_SPECTRUM_LINE_ALPHA)
        painter.setPen(QPen(line_color, 1.0))  # 剛好 1px 走 Qt 的快速路徑：1.2px 的折線每次重畫要多 ~0.8ms
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolyline(QPolygonF(points))

    def _draw_grid(self, painter: QPainter) -> None:
        """格線＋座標軸文字＋建議範圍（引導教學模式），畫進 `_cached_layer()` 的快取圖。"""
        rect = self._plot_rect()
        font = painter.font()
        font.setPixelSize(theme.fs(14))
        painter.setFont(font)

        painter.setPen(QPen(QColor(theme.BORDER), 1))
        for db in self.GRID_GAINS_DB:
            y = self._gain_to_y(db, rect)
            grid_pen = QPen(QColor(theme.BORDER), 1)
            if db in _CURVE_MINOR_GAINS_DB:
                grid_pen.setStyle(Qt.PenStyle.DotLine)
            painter.setPen(grid_pen)
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            painter.setPen(QPen(QColor(theme.TEXT_MUTED)))
            painter.drawText(QPointF(2, y + 3 + theme.FONT_OFFSET // 2), f"{db:+d}")
            painter.setPen(QPen(QColor(theme.BORDER), 1))
        axis_metrics = QFontMetrics(painter.font())
        last_right = -1e9
        for f in _CURVE_GRID_FREQS_HZ:
            x = self._freq_to_x(f, rect)
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            label = _format_hz_label(f)
            label_w = axis_metrics.horizontalAdvance(label)
            # 最右邊的「20k」不能超出元件；跟前一個標籤擠在一起就不畫這個標籤（格線照畫）
            tx = min(x - 8, self.width() - 2 - label_w)
            if tx >= last_right + 4:
                painter.setPen(QPen(QColor(theme.TEXT_MUTED)))
                painter.drawText(QPointF(tx, rect.bottom() + 13 + theme.FONT_OFFSET), label)
                last_right = tx + label_w
            painter.setPen(QPen(QColor(theme.BORDER), 1))

        self._draw_zones(painter, rect)


class _EQCurveView(_EQCurveBase):
    """刪減EQ 的曲線編輯器：4 個節點 Band 1～4（Band 1＝高通；2026-12-01 起節點只叫 Band＋編號，見
    `effects.SURGICAL_EQ_NODE_NAMES`）。高通沒有增益，節點畫在**曲線本身**在 cutoff 的高度、只能左右拖。各問題的
    「建議範圍」（淡色塊＋文字，`_SURGICAL_ZONES`，跟節點沒有一對一）是教學內容：**只在引導教學模式開著時顯示**
    （`ui.tutorial`），關掉時連上方留給文字的空間也收起來、繪圖區變高。"""

    BANDS = (
        ("highpass", SURGICAL_EQ_NODE_NAMES["highpass"], _CURVE_BAND_COLORS["highpass"], False, False),
        ("mud", SURGICAL_EQ_NODE_NAMES["mud"], _CURVE_BAND_COLORS["mud"], True, True),
        ("nasal", SURGICAL_EQ_NODE_NAMES["nasal"], _CURVE_BAND_COLORS["nasal"], True, True),
        ("attack", SURGICAL_EQ_NODE_NAMES["attack"], _CURVE_BAND_COLORS["attack"], True, True),
    )
    ZONES = _SURGICAL_ZONES

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("eqCurve", SurgicalEQParams(), 190, parent)

    def _response_db(self, freqs: np.ndarray) -> np.ndarray:
        return frequency_response_db(self._params, self._sample_rate, freqs)

    def _node_gain(self, key: str) -> float:
        if key == "highpass":
            return float(frequency_response_db(self._params, self._sample_rate, self._params.highpass_hz)[0])
        return super()._node_gain(key)


class _ModifyEQCurveView(_EQCurveBase):
    """修飾EQ 的曲線編輯器：7 個節點（頭尾 shelf、中間 5 段 bell）。shelf 節點畫在設定增益的高度（shelf 在轉角約
    半增益，所以會離曲線一點，跟 Pro-Q 一樣）。平常沒有文字標註（2026-08-28 使用者要求「不須加入文字說明」）；
    2026-12-06 起引導教學模式開著時跟刪減EQ 一樣畫音色的建議範圍（`_MODIFY_ZONES`）；2026-12-07 起節點名稱＝色塊文字、
    預設位置在各自那段裡面。"""

    BANDS = tuple(
        (slug, name, _MODIFY_BAND_COLORS[slug], True, True) for slug, name, *_rest in MODIFY_EQ_BANDS
    )
    ZONES = _MODIFY_ZONES

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("modifyEqCurve", ModifyEQParams(), 180, parent)

    def _response_db(self, freqs: np.ndarray) -> np.ndarray:
        return modify_frequency_response_db(self._params, self._sample_rate, freqs)


_THIN_SCROLLBAR_QSS = widgets.THIN_SCROLLBAR_QSS


class _EQPanelBase(_PluginPanel):
    """兩種 EQ 面板共用（2026-10-26 改版：拉桿取消，只剩曲線編輯器＋下方資訊列）。

    數值的唯一來源是 `self._params`（`SurgicalEQParams`／`ModifyEQParams`）：曲線拖曳／滾輪／雙擊
    → `_on_curve_dragged()`／`_on_curve_q()`／`_on_band_reset()` 改 `_params` → `_emit_params()` 一次
    （曲線圖重畫、資訊列更新、發 `params_changed`，每次都是新的物件）。頻率的鄰居限制在這裡再檢查
    一次（程式直接呼叫 `_on_curve_dragged()` 的時候也一樣），存檔讀回來的值用 `_enforce_band_order()`
    清洗。版面照插件面板統一規格：本體＝曲線圖（吃滿）＋下方一行資訊列。"""

    params_changed = Signal(object)

    PARAMS_CLS: type = SurgicalEQParams
    DEFAULT_Q_VALUE = DEFAULT_Q

    def __init__(self, object_name: str, title: str, bypass_name: str, curve: _EQCurveBase,
                 parent: QWidget | None = None) -> None:
        super().__init__(object_name, title, parent=parent)
        self._add_bypass(bypass_name)  # 統一開關（2026-10-20 新增）
        self._sample_rate = DEFAULT_SAMPLE_RATE
        self._params = self.PARAMS_CLS()
        self._curve = curve
        self._bands = curve.BANDS
        self._keys = tuple(b[0] for b in self._bands)
        self._spec = {b[0]: b for b in self._bands}
        curve.band_dragged.connect(self._on_curve_dragged)
        curve.band_q_changed.connect(self._on_curve_q)
        curve.band_reset.connect(self._on_band_reset)
        curve.hover_changed.connect(lambda _key: self._refresh_info())

        host = QWidget()
        col = QVBoxLayout(host)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(6)
        col.addWidget(curve, 1)
        self._info = QLabel()
        self._info.setTextFormat(Qt.TextFormat.RichText)
        self._info.setFixedHeight(QFontMetrics(self._info.font()).height() + 4)
        self._info.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(14)}px; background: transparent;")
        col.addWidget(self._info)
        self.body.addWidget(host, 1)

        # 即時頻譜（2026-10-28）：`update_spectrum()` 讀引擎的分接頭 → 分析 → 彈道 → 曲線圖
        self._analyzer = SpectrumAnalyzer(self._sample_rate)
        self._ballistics = SpectrumBallistics()
        self._spectrum_clock = _MeterClock()
        self._spectrum_end: int | None = None  # 上次分析到分接頭的哪裡
        self._spectrum_dt = 0.0                # 上次更新之後經過的時間（同一個 block 還在出聲時累積）
        # 暫停後頻譜 0.5 秒內落下（`release_spectrum()`；播放時的錶計時器那時已經停了，自己跑一個）
        self._release_timer = QTimer(self)
        self._release_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._release_timer.setInterval(16)
        self._release_timer.timeout.connect(self._on_release_tick)
        self._release_clock = _MeterClock()

        curve.set_params(self._current_params(), self._sample_rate)
        self._refresh_info()

    # ── 數值 ────────────────────────────────────────────

    def _current_params(self):
        return replace(self._params, enabled=self.is_enabled())

    def current_params(self):
        """`_current_params()` 的公開版本，給存檔與「使用中」判斷（`_active_effects()`）用。"""
        return self._current_params()

    def guide_target(self, param: str):
        """AI 建議「帶我去調」：頻段的參數（`mud_gain_db`、`air_hz`…）標曲線上那個節點；其他照 `_PluginPanel`。"""
        band = param.split("_", 1)[0]
        rect = self._curve.node_rect(band) if band in self._spec else None
        if rect is not None:
            return self._curve, rect
        return super().guide_target(param)

    def _freqs(self) -> list[float]:
        return [float(getattr(self._params, f"{k}_hz")) for k in self._keys]

    def _emit_params(self) -> None:
        params = self._current_params()
        self._curve.set_params(params, self._sample_rate)
        self._refresh_info()
        self.params_changed.emit(params)

    def _on_curve_dragged(self, band: str, freq: float, gain: float) -> None:
        """拖曳節點（或程式設定）：頻率夾在左右鄰居之間（不撞到相鄰的頻段）、增益 ±12dB。"""
        if band not in self._spec:
            return
        lo, hi = _neighbor_freq_limits(self._freqs(), self._keys.index(band), self._sample_rate)
        changes = {f"{band}_hz": max(lo, min(hi, _finite(freq, lo)))}
        if self._spec[band][3]:
            glo, ghi = EQ_GAIN_RANGE_DB
            changes[f"{band}_gain_db"] = max(glo, min(ghi, _finite(gain, 0.0)))
        self._params = replace(self._params, **changes)
        self._emit_params()

    def _on_curve_q(self, band: str, q: float) -> None:
        if band not in self._spec or not self._spec[band][4]:
            return
        qlo, qhi = EQ_Q_RANGE
        self._params = replace(self._params, **{f"{band}_q": max(qlo, min(qhi, _finite(q, self.DEFAULT_Q_VALUE)))})
        self._emit_params()

    def _on_band_reset(self, band: str) -> None:
        """雙擊節點：增益歸零、Q 回預設（頻率不動）。高通沒有增益／Q，雙擊沒有作用。"""
        if band not in self._spec or not self._spec[band][3]:
            return
        self._params = replace(self._params, **{f"{band}_gain_db": 0.0, f"{band}_q": self.DEFAULT_Q_VALUE})
        self._emit_params()

    def apply_saved_params(self, params) -> None:
        """套用存檔讀回來的參數：頻率照「由低到高、不撞到鄰居」清洗（`_enforce_band_order()`），增益／Q
        夾進範圍、NaN 回預設。不動展開/收合。"""
        defaults = self.PARAMS_CLS()
        freqs = [_finite(getattr(params, f"{k}_hz"), getattr(defaults, f"{k}_hz")) for k in self._keys]
        changes: dict = dict(zip((f"{k}_hz" for k in self._keys), _enforce_band_order(freqs, self._sample_rate)))
        glo, ghi = EQ_GAIN_RANGE_DB
        qlo, qhi = EQ_Q_RANGE
        for key, _name, _color, has_gain, has_q in self._bands:
            if has_gain:
                changes[f"{key}_gain_db"] = max(glo, min(ghi, _finite(getattr(params, f"{key}_gain_db"), 0.0)))
            if has_q:
                changes[f"{key}_q"] = max(qlo, min(qhi, _finite(getattr(params, f"{key}_q"), self.DEFAULT_Q_VALUE)))
        self._params = replace(defaults, **changes)
        self._set_enabled_silent(bool(params.enabled))
        self._emit_params()

    def set_sample_rate(self, sample_rate: int) -> None:
        """引擎的取樣率會影響曲線圖的頻率響應計算跟最高可拖的頻率，由 `Step2Workspace.load_tracks()` 呼叫。"""
        self._sample_rate = sample_rate
        freqs = _enforce_band_order(self._freqs(), sample_rate)
        self._params = replace(self._params, **dict(zip((f"{k}_hz" for k in self._keys), freqs)))
        self._curve.set_params(self._current_params(), sample_rate)
        if self._analyzer.sample_rate != sample_rate:
            self._analyzer = SpectrumAnalyzer(sample_rate)
        self.reset_spectrum()

    # ── 即時頻譜 ────────────────────────────────────────

    def update_spectrum(self, tap: SpectrumTap | None, end: int | None) -> None:
        """由 `Step2Workspace._on_meter_tick()` 餵（~16ms 一次，只有面板打開時）。`end`＝現在聽到的那個 block 寫完時
        分接頭的累計樣本數（`drain_audible_meters()` 的 `(METER_SPECTRUM, "vocal", key)`；None＝這段期間 EQ 沒在處理，
        例如人聲還沒開始／已經唱完），往回讀 FFT 長度 → 分析 → 彈道 → 曲線圖。同一個 block 還在出聲（輪詢比 block
        快）就不動，經過的時間留給下一次。"""
        self._release_timer.stop()  # 落下到一半又開始播：接著現在的高度走一般彈道
        self._spectrum_dt = min(_METER_MAX_DT_S, self._spectrum_dt + self._spectrum_clock.tick())
        if end is not None and end == self._spectrum_end:
            return
        new_db = None
        if tap is not None and end is not None:
            samples = tap.read(end, self._analyzer.fft_size)
            if samples is None:
                return  # 那段已經被蓋掉（UI 卡太久）：這一格不動
            self._spectrum_end = end
            new_db = self._analyzer.analyze(samples)
        self._curve.set_spectrum(self._ballistics.step(new_db, self._spectrum_dt))
        self._spectrum_dt = 0.0

    def release_spectrum(self) -> None:
        """播放暫停（或播完、出錯停下來）：頻譜從現在的樣子在 `SPECTRUM_RELEASE_SEC`（0.5 秒）內平滑落下再消失
        （2026-11-30 使用者要求；以前跟錶一樣立刻清掉）。面板看不到或本來就沒在畫：直接清掉。"""
        self._spectrum_end = None
        self._spectrum_dt = 0.0
        self._spectrum_clock.reset()
        if not self.isVisible() or not self._ballistics.start_release():
            self.reset_spectrum()
            return
        self._release_clock.reset()
        self._release_clock.tick()
        self._release_timer.start()

    def _on_release_tick(self) -> None:
        values = self._ballistics.step_release(self._release_clock.tick())
        self._curve.set_spectrum(values)
        if values is None:
            self._release_timer.stop()

    def is_spectrum_releasing(self) -> bool:
        return self._release_timer.isActive()

    def reset_spectrum(self) -> None:
        """面板收合、載入新的音軌：頻譜立刻消失（不走落下），下次從頭開始。"""
        self._release_timer.stop()
        self._ballistics.reset()
        self._spectrum_clock.reset()
        self._spectrum_end = None
        self._spectrum_dt = 0.0
        self._curve.set_spectrum(None)

    def hideEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self.reset_spectrum()  # 收合（切到別的分頁、換專案）後再打開，不要先閃一下舊的頻譜
        super().hideEvent(event)

    def reset(self) -> None:
        """全部歸回預設值（各頻段預設頻率、增益 0dB、Q 預設）、開關打開，並發一次訊號。"""
        self._set_enabled_silent(True)
        self._params = self.PARAMS_CLS()
        self._emit_params()

    # ── 圖下方的資訊列 ──────────────────────────────────

    def _refresh_info(self) -> None:
        key = self._curve.active_band()
        if key is None or key not in self._spec:
            self._info.setText(f"<span style='color:{theme.TEXT_MUTED}'>{_EQ_INFO_HINT}</span>")
            return
        _key, name, color, has_gain, has_q = self._spec[key]
        value = f"color:{theme.TEXT_PRIMARY}"
        parts = [
            f"<span style='color:{color}'>●</span>&nbsp;<b style='{value}'>{name}</b>",
            f"<span style='{value}'>{_format_freq(float(getattr(self._params, f'{key}_hz')))}</span>",
        ]
        if has_gain:
            parts.append(f"<span style='{value}'>{float(getattr(self._params, f'{key}_gain_db')):+.1f} dB</span>")
        if has_q:
            parts.append(f"Q&nbsp;<span style='{value}'>{float(getattr(self._params, f'{key}_q')):.2f}</span>")
        else:
            parts.append(f"<span style='color:{theme.TEXT_MUTED}'>高通，只能左右拖</span>")
        sep = f"&nbsp;&nbsp;<span style='color:{theme.TEXT_MUTED}'>·</span>&nbsp;&nbsp;"
        self._info.setText(sep.join(parts))


class _EQPanel(_EQPanelBase):
    """人聲軌卡片下方的刪減EQ（流程1，只套用在人聲軌）：4 個頻段 Band 1～4——Band 1＝高通（只有頻率）、
    Band 2～4（頻率／增益 ±12dB／Q）。2026-10-26 起拉桿取消、頻段不再限制在各自的範圍（曲線上的色塊變成
    「建議範圍」），見 `_EQCurveBase`。預設收合（由 `MixPage` 右上角「刪減EQ」分頁切換），收合不影響 EQ 生效。"""

    PARAMS_CLS = SurgicalEQParams
    DEFAULT_Q_VALUE = DEFAULT_Q

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("eqPanel", "🎚 刪減EQ", "刪減EQ", _EQCurveView(), parent)


class _ModifyEQPanel(_EQPanelBase):
    """人聲軌卡片下方的修飾EQ（流程5，只套用在人聲軌）：7 段（頭尾 shelf、中間 5 段 bell），每段頻率／
    增益 ±12dB／Q 都可調。2026-10-26 起拉桿取消、頻段不再限制在各自的範圍，見 `_EQCurveBase`。"""

    PARAMS_CLS = ModifyEQParams
    DEFAULT_Q_VALUE = MODIFY_EQ_DEFAULT_Q

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("modifyEqPanel", "✨ 修飾EQ", "修飾EQ", _ModifyEQCurveView(), parent)


_KNOB_START_ANGLE_DEG = -135.0  # 旋鈕最小值指向的角度（相對「正上方」，順時針為正）
_KNOB_SWEEP_DEG = 270.0         # 旋鈕總轉動角度（最小值~最大值）


class _Knob1176(QWidget):
    """仿CLA-76/1176黑面板的旋鈕元件：圓形旋鈕本體＋指針＋周圍刻度，垂直拖曳調整
    數值（比照大多數DAW外掛的旋鈕操作習慣——拖曳角度算法在小尺寸元件上不好操作，
    垂直拖曳「往上=增加、往下=減少」更直覺），雙擊歸回預設值。`log_scale=True`
    時用對數映射（給Attack/Release這種橫跨40倍以上範圍的時間參數用，線性映射
    的話大部分拖曳範圍都會擠在數值很大的那一段，小數值反而很難微調）。

    `large=True`給Input/Output用——真實1176／CLA-76面板上Input/Output是最顯眼的
    大旋鈕，Attack/Release是中間偏小的輔助旋鈕，這裡用旋鈕直徑跟著放大來呼應
    這個比例關係（2026-08-25改版成CLA-76版面配置時加的）。"""

    value_changed = Signal(float)

    _DRAG_SENSITIVITY = 0.0045  # 每像素對應多少「歸一化比例(0~1)」的變化量

    def __init__(
        self,
        label: str,
        value_range: tuple[float, float],
        default: float,
        unit: str,
        log_scale: bool = False,
        large: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._range = value_range
        self._default = default
        self._value = default
        self._unit = unit
        self._log_scale = log_scale
        self._label_text = label
        self._drag_start_y: float | None = None
        self._drag_start_value = default
        self._hovering = False
        # 尺寸照插件面板統一規格（大旋鈕 `KNOB_LARGE_D`／小旋鈕 `KNOB_SMALL_D`）。寬度至少要放得下
        # 下方的標籤與數值文字（以前寬度寫死，LA-2A 的「PEAK REDUCTION」會被切掉頭尾）。
        self._knob_d = KNOB_LARGE_D if large else KNOB_SMALL_D
        font = QFont(self.font())
        font.setPixelSize(theme.fs(14))  # 跟 paintEvent 畫標籤／數值用的字級一致
        metrics = QFontMetrics(font)
        texts = [label] + [self._format_for(v) for v in (value_range[0], value_range[1], default)]
        widget_w = max(int(self._knob_d) + 26, max(metrics.horizontalAdvance(t) for t in texts) + 10)
        # 標籤／數值各一行、行高照字型實際高度（以前寫死 14px 高的框，字的下緣會被切掉）
        self._text_h = metrics.height()
        widget_h = int(self._knob_d + _KNOB_TEXT_TOP + 2 * self._text_h)
        self.setFixedSize(widget_w, widget_h)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self.setToolTip(f"拖曳調整{label}（雙擊歸回預設值）")

    def value(self) -> float:
        return self._value

    def set_value(self, value: float, emit: bool = True) -> None:
        lo, hi = self._range
        self._value = max(lo, min(hi, value))
        self.update()
        if emit:
            self.value_changed.emit(self._value)

    def set_value_silent(self, value: float) -> None:
        self.set_value(value, emit=False)

    def reset(self) -> None:
        self.set_value(self._default)

    def _value_to_t(self, value: float) -> float:
        lo, hi = self._range
        if self._log_scale:
            return (math.log(value) - math.log(lo)) / (math.log(hi) - math.log(lo))
        return (value - lo) / (hi - lo)

    def _t_to_value(self, t: float) -> float:
        lo, hi = self._range
        t = max(0.0, min(1.0, t))
        if self._log_scale:
            return math.exp(math.log(lo) + t * (math.log(hi) - math.log(lo)))
        return lo + t * (hi - lo)

    def _format_value(self) -> str:
        return self._format_for(self._value)

    def _format_for(self, value: float) -> str:
        if self._unit == "ms":
            return f"{value * 1000:.0f}µs" if value < 1.0 else f"{value:.0f} ms"
        if self._unit == "ms_int":  # Reverb 的 Pre-delay：毫秒整數（「ms」會把 <1 顯示成微秒，0 變成「0µs」）
            return f"{value:.0f} ms"
        if self._unit == "dB":
            return f"{value:+.1f} dB"
        if self._unit == "":  # 純整數刻度（LA-2A 的 Peak Reduction 0~100、Reverb 的混響量 0~100）
            return f"{value:.0f}"
        return f"{value:.1f} {self._unit}"

    # ── 滑鼠互動：垂直拖曳調整數值，雙擊歸回預設值 ──────────

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_y = event.position().y()
            self._drag_start_value = self._value
            self.setCursor(Qt.CursorShape.SizeVerCursor)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if self._drag_start_y is None:
            return
        dy = self._drag_start_y - event.position().y()  # 往上拖為正值＝增加
        t0 = self._value_to_t(self._drag_start_value)
        t = t0 + dy * self._DRAG_SENSITIVITY
        self.set_value(self._t_to_value(t))
        QToolTip.showText(event.globalPosition().toPoint(), self._format_value(), self)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._drag_start_y = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self.reset()

    def enterEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._hovering = True
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._hovering = False
        self.update()

    # ── 繪圖 ────────────────────────────────────────────

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        knob_d = self._knob_d
        cx, cy = w / 2.0, knob_d / 2.0 + 8.0
        rect = QRectF(cx - knob_d / 2, cy - knob_d / 2, knob_d, knob_d)

        # 底座陰影圈：用側邊欄底色（比面板背景更深），維持深色但跟主題同一套色階
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.BG_SIDEBAR))
        painter.drawEllipse(rect.adjusted(-3, -3, 3, 3))

        # 旋鈕面：放射狀漸層，用面板色階（PANEL_ELEVATED→PANEL→BG_MAIN）取代原本
        # 中性灰階，讓旋鈕帶一點主題的紫色調，不是純黑白的brushed metal
        gradient = QRadialGradient(rect.center(), knob_d / 2)
        gradient.setColorAt(0.0, QColor(theme.PANEL_ELEVATED))
        gradient.setColorAt(0.75, QColor(theme.PANEL))
        gradient.setColorAt(1.0, QColor(theme.BG_MAIN))
        ring_color = QColor(theme.ACCENT) if self._hovering else QColor(theme.BORDER)
        painter.setBrush(gradient)
        painter.setPen(QPen(ring_color, 1.6 if self._hovering else 1.2))
        painter.drawEllipse(rect)

        # 周圍刻度線
        painter.setPen(QPen(QColor(theme.TEXT_MUTED), 1.2))
        for i in range(11):
            t = i / 10.0
            angle_from_up = math.radians(_KNOB_START_ANGLE_DEG + t * _KNOB_SWEEP_DEG - 90.0)
            r1, r2 = knob_d / 2 + 2.5, knob_d / 2 + 6.5
            x1, y1 = cx + r1 * math.cos(angle_from_up), cy + r1 * math.sin(angle_from_up)
            x2, y2 = cx + r2 * math.cos(angle_from_up), cy + r2 * math.sin(angle_from_up)
            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))

        # 指針
        t = max(0.0, min(1.0, self._value_to_t(self._value)))
        angle_from_up = math.radians(_KNOB_START_ANGLE_DEG + t * _KNOB_SWEEP_DEG - 90.0)
        pointer_len = knob_d / 2 - 5
        px = cx + pointer_len * math.cos(angle_from_up)
        py = cy + pointer_len * math.sin(angle_from_up)
        pointer_pen = QPen(QColor(theme.TEXT_PRIMARY), 2.4)
        pointer_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pointer_pen)
        painter.drawLine(QPointF(cx, cy), QPointF(px, py))

        # 標籤與目前數值（旋鈕放大後字級跟著放大一點，不然文字比例會顯得太小）
        painter.setPen(QColor(theme.TEXT_MUTED))
        font = painter.font()
        font.setPixelSize(theme.fs(14))
        painter.setFont(font)
        text_top = knob_d + _KNOB_TEXT_TOP
        painter.drawText(
            QRectF(0, text_top, w, self._text_h), Qt.AlignmentFlag.AlignHCenter, self._label_text
        )
        painter.setPen(QColor(theme.TEXT_PRIMARY))
        painter.drawText(
            QRectF(0, text_top + self._text_h, w, self._text_h), Qt.AlignmentFlag.AlignHCenter,
            self._format_value(),
        )


_RATIO_DISPLAY_ORDER = ("20", "12", "8", "4", "all")  # 由上到下——照CLA-76參考圖的直排順序


class _RatioButtons1176(QWidget):
    """仿1176的Ratio按鈕排：4:1／8:1／12:1／20:1四個標準比例＋「ALL」（全部按下／
    All Buttons In／英式暴力壓縮）。真實硬體是四顆獨立按鈕，要同時「物理按下
    全部四顆」才會觸發ALL模式；這裡簡化成獨立的第五個按鈕，跟其他四個互斥（同一
    時間只有一個生效）——比較好操作也好懂，不是100%還原真實按鈕的機構設計，但
    保留「這是一個特殊/極端模式」的概念（ALL用警示色標示＋tooltip解釋典故）。

    **2026-08-25改成直排**（照CLA-76參考圖的版面：Ratio是垂直一排按鈕，由上到下
    20/12/8/4/ALL，位置在Attack/Release旋鈕右邊，不是水平排在Input旁邊）。"""

    ratio_changed = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(4)

        self._group = QButtonGroup(self)
        self._group.setExclusive(True)  # 5選1，跟QButtonGroup要求同一時間只有一個按鈕生效
        self._buttons: dict[str, QPushButton] = {}
        for key in _RATIO_DISPLAY_ORDER:
            warn = key == "all"
            btn = self._make_button(RATIO_LABELS[key], warn=warn)
            if warn:
                btn.setToolTip(
                    "全部按下（All Buttons In／英式暴力壓縮）：真實1176要同時按下全部四顆\n"
                    "Ratio按鈕才會觸發，這裡簡化成一顆獨立按鈕。音色會變得更兇、更破——\n"
                    "是1176玩家間流傳的經典彩蛋玩法，不是精確電路模擬。"
                )
            self._buttons[key] = btn
            self._group.addButton(btn)
            col.addWidget(btn)

        for key, btn in self._buttons.items():
            btn.toggled.connect(lambda checked, k=key: self._on_toggled(k, checked))
        self._buttons[DEFAULT_RATIO].setChecked(True)

    def _make_button(self, text: str, warn: bool) -> QPushButton:
        btn = QPushButton(text)
        btn.setCheckable(True)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setFixedSize(52, 32)  # 2026-08-25改成直排時順便統一尺寸
        btn.setProperty("_warn", warn)
        btn.setStyleSheet(self._style(checked=False, warn=warn))
        return btn

    def _on_toggled(self, key: str, checked: bool) -> None:
        btn = self._buttons[key]
        btn.setStyleSheet(self._style(checked=checked, warn=bool(btn.property("_warn"))))
        if checked:
            self.ratio_changed.emit(key)

    def current_ratio(self) -> str:
        for key, btn in self._buttons.items():
            if btn.isChecked():
                return key
        return DEFAULT_RATIO

    def set_ratio_silent(self, key: str) -> None:
        if key not in self._buttons:
            return
        for k, btn in self._buttons.items():
            btn.blockSignals(True)
            btn.setChecked(k == key)
            btn.setStyleSheet(self._style(checked=(k == key), warn=bool(btn.property("_warn"))))
            btn.blockSignals(False)

    @staticmethod
    def _style(checked: bool, warn: bool) -> str:
        # 配色沿用theme.py的品牌色票：一般ratio選中用品牌漸層（跟_StageTabs active分頁
        # 同一套視覺語言），ALL選中維持警示紅（theme.DANGER_TEXT），沒有另外發明新色號。
        if checked:
            if warn:
                return (
                    f"QPushButton {{ background-color: {theme.DANGER_TEXT}; color: white; "
                    f"border: 1px solid {theme.DANGER_TEXT}; border-radius: 6px; "
                    f"font-size: {theme.fs(15)}px; font-weight: bold; }}"
                )
            return (
                f"QPushButton {{ background: {theme.GRADIENT_CSS}; color: white; "
                f"border: none; border-radius: 6px; font-size: {theme.fs(15)}px; font-weight: bold; }}"
            )
        return (
            f"QPushButton {{ background-color: {theme.PANEL_ELEVATED}; color: {theme.TEXT_SECONDARY}; "
            f"border: 1px solid {theme.BORDER}; border-radius: 6px; font-size: {theme.fs(15)}px; font-weight: bold; }}"
            f"QPushButton:hover {{ border-color: {theme.BORDER_ACCENT}; }}"
        )


_GR_METER_MAX_DB = 20.0

# 復古VU錶面刻度（2026-10-05照使用者貼的CLA-76錶頭圖片）：-20 -10 -7 -5 -3 -2 -1 0 1 2 3，
# 0以後是紅色區。刻度間距是標準VU錶的非線性（指針偏轉正比於電壓振幅，所以越接近0刻度
# 越寬、-20到-10擠在一起），不是等距。
_GR_VU_LABELS_DB = (-20, -10, -7, -5, -3, -2, -1, 0, 1, 2, 3)
# 刻度字放不下時先保留哪些（兩端、0、整數大格優先；-2／-7 這種擠在中間的先拿掉）
_GR_VU_LABEL_PRIORITY = (-20, 0, 3, -10, -5, -1, 1, -3, 2, -7, -2)
_GR_VU_MINOR_TICKS_DB = (-15, -9, -8, -6, -4)
_GR_VU_MIN_DB = -20.0
_GR_VU_MAX_DB = 3.0


def _gr_vu_scale_pos(db: float) -> float:
    """VU刻度值(dB) → 沿弧線的位置 0~1（-20dB在最左=0、+3dB在最右=1）。"""
    lo = 10.0 ** ((_GR_VU_MIN_DB - _GR_VU_MAX_DB) / 20.0)
    pos = 10.0 ** ((db - _GR_VU_MAX_DB) / 20.0)
    return (pos - lo) / (1.0 - lo)


class _GainReductionMeter1176(QWidget):
    """1176壓縮器的Gain Reduction復古VU指針錶（照使用者貼的CLA-76錶頭圖片畫）：深藍
    錶框＋米黃色錶面（四周帶暗角）＋非線性VU刻度弧（-20…0黑色、0…+3紅色粗弧）＋
    紅色指針（帶淡淡陰影）＋下方黑色底板與中間的調零螺絲。

    **GR怎麼對應到這個刻度**：跟真實1176的GR模式一樣，指針平常停在「0」，壓縮量
    越大指針越往**左**擺——GR 6dB就指向「-6」的位置，20dB就擺到最左的「-20」。刻度是
    VU的非線性刻度，所以小量壓縮（0~-5）佔掉弧線的大半、-10~-20擠在左端；右邊
    0~+3的紅色區只是裝飾（GR永遠>=0，指針不會進去）。

    指針瞬間衝高、依實際經過時間落下（`_GR_FALL_DB_PER_S`，跟得上壓縮器自己的 release，
    錶才不會在壓縮放開後還掛著）；`display_db()`回傳畫面上目前顯示的值，給面板的dB數字用，
    讓數字跟指針同步。配色是這個元件自己的復古硬體配色（米黃錶面不在theme.py裡，是
    使用者貼圖指定的樣式）。字級維持≥14px。"""

    _SWEEP_DEG = 80.0   # 整條刻度弧的張角（-20dB到+3dB）
    _BEZEL = 8

    _C_FRAME = "#1F4E79"
    _C_INK = "#2A2418"
    _C_RED = "#C9301F"
    _C_NEEDLE = "#D8341F"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(*VU_METER_SIZE)  # 插件面板統一規格（原本 360×200，放不進統一的面板高度／寬度）
        self._display_db = 0.0
        self._clock = _MeterClock()

    def set_gain_reduction_db(self, db: float) -> None:
        target = max(0.0, min(_GR_METER_MAX_DB, db))
        new = _meter_step(self._display_db, target, _GR_FALL_DB_PER_S, self._clock.tick())
        if abs(new - self._display_db) < _METER_REDRAW_EPS_DB:
            return  # 指針沒動（例如沒在壓）：60fps 下不要白白重畫
        dirty = self._needle_rect(self._display_db)
        self._display_db = new
        self.update(dirty.united(self._needle_rect(new)))  # 只重畫舊、新指針掃過的範圍

    def _needle_rect(self, gr_db: float) -> QRect:
        """指針（含陰影）在錶面內可見部分的外框。"""
        face, cx, radius, py = self._geometry()
        a = math.radians(self._angle_deg(-gr_db))
        tip_x = cx + (radius + 34) * math.sin(a)
        tip_y = py - (radius + 34) * math.cos(a)
        bottom_x = cx + (py - face.bottom()) * math.tan(a)  # 指針穿過錶面下緣的位置
        rect = QRectF(QPointF(min(tip_x, bottom_x), max(face.top(), tip_y)),
                      QPointF(max(tip_x, bottom_x), face.bottom()))
        return rect.toAlignedRect().adjusted(-4, -4, 7, 6)  # 筆寬＋陰影位移（3,2）

    def display_db(self) -> float:
        return self._display_db

    def reset(self) -> None:
        self._display_db = 0.0
        self._clock.reset()
        self.update()

    def _angle_deg(self, scale_db: float) -> float:
        """刻度值 → 偏離正上方的角度（正值＝往右）。"""
        return (_gr_vu_scale_pos(scale_db) - 0.5) * self._SWEEP_DEG

    def _geometry(self) -> tuple[QRectF, float, float, float]:
        """(錶面矩形, 樞軸 x, 刻度弧半徑, 樞軸 y)——底圖、指針、上層共用同一組。"""
        w, h = float(self.width()), float(self.height())
        m = float(self._BEZEL)
        face = QRectF(m, m, w - 2 * m, h * 0.72)
        cx = w / 2.0
        radius = w * 0.56
        arc_top = face.top() + h * 0.25
        return face, cx, radius, arc_top + radius  # 指針樞軸在錶面下方很遠的地方，看不到

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        """錶面／刻度（`_draw_under`）跟外框描邊＋底板（`_draw_over`）都不會變，各自快取成
        一張圖；每次重畫只畫指針，照原本的先後順序疊：底圖 → 指針（限制在錶面內）→ 上層。"""
        painter = QPainter(self)
        painter.drawPixmap(0, 0, _cached_layer(self, "_under_cache", self._draw_under))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        face, cx, radius, py = self._geometry()
        painter.save()
        painter.setClipRect(face)
        # 指針：GR 0dB停在「0」，GR越大往左擺到「-GR」
        a = math.radians(self._angle_deg(-self._display_db))
        base = QPointF(cx, py)
        tip = QPointF(cx + (radius + 34) * math.sin(a), py - (radius + 34) * math.cos(a))
        painter.setPen(QPen(QColor(0, 0, 0, 60), 3.2))
        painter.drawLine(base + QPointF(3, 2), tip + QPointF(3, 2))
        needle_pen = QPen(QColor(self._C_NEEDLE), 2.4)
        needle_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(needle_pen)
        painter.drawLine(base, tip)
        painter.restore()
        painter.drawPixmap(0, 0, _cached_layer(self, "_over_cache", self._draw_over))

    def tick_label_rects(self, metrics: QFontMetrics) -> dict:
        """刻度值 → 刻度字的框。框照字型實際大小；字放大（設定頁「字體大小」）之後「-3 -2 -1」會擠在一起，
        照 `_GR_VU_LABEL_PRIORITY` 一個一個放，跟已經放好的字重疊就不標（刻度線照畫）。"""
        _face, cx, radius, py = self._geometry()
        rects: dict[int, QRectF] = {}
        for v in _GR_VU_LABEL_PRIORITY:
            a = math.radians(self._angle_deg(v))
            c = QPointF(cx + (radius + 21) * math.sin(a), py - (radius + 21) * math.cos(a))
            w, h = metrics.horizontalAdvance(str(v)), metrics.height()
            rect = QRectF(c.x() - w / 2.0, c.y() - h / 2.0, w, h)
            if not any(rect.adjusted(-2, 0, 2, 0).intersects(r) for r in rects.values()):
                rects[v] = rect
        return rects

    def _draw_under(self, painter: QPainter) -> None:
        """錶框、米黃錶面、刻度弧／刻度字、「GR」字樣（指針底下的部分）。"""
        w, h = float(self.width()), float(self.height())

        # ── 錶框 ──
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self._C_FRAME))
        painter.drawRoundedRect(QRectF(0, 0, w, h), 10, 10)

        # ── 米黃錶面（含暗角）：面板下緣會被黑色底板蓋掉，所以多畫10px藏起圓角 ──
        face, cx, radius, py = self._geometry()
        face_draw = QRectF(face.left(), face.top(), face.width(), face.height() + 10)
        glow = QRadialGradient(QPointF(w / 2.0, face.top() + face.height() * 0.55), w * 0.62)
        glow.setColorAt(0.0, QColor("#F2EAB9"))
        glow.setColorAt(0.75, QColor("#E2D69A"))
        glow.setColorAt(1.0, QColor("#B8A765"))
        painter.setBrush(glow)
        painter.drawRoundedRect(face_draw, 6, 6)
        shade = QLinearGradient(0, face.top(), 0, face.top() + 16)
        shade.setColorAt(0.0, QColor(0, 0, 0, 80))
        shade.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.setBrush(shade)
        painter.drawRoundedRect(QRectF(face.left(), face.top(), face.width(), 16), 6, 6)

        # ── 刻度弧＋刻度字（限制在錶面範圍內；指針在 paintEvent 另外畫） ──
        painter.save()
        painter.setClipRect(face)

        def pt(angle_deg: float, r: float) -> QPointF:
            a = math.radians(angle_deg)
            return QPointF(cx + r * math.sin(a), py - r * math.cos(a))

        def arc_between(db_lo: float, db_hi: float, r: float) -> None:
            lo, hi = self._angle_deg(db_lo), self._angle_deg(db_hi)
            rect = QRectF(cx - r, py - r, 2 * r, 2 * r)
            # Qt角度：3點鐘方向為0°、逆時針為正；hi在右邊，從它開始逆時針掃到lo
            painter.drawArc(rect, int((90.0 - hi) * 16), int((hi - lo) * 16))

        ink = QColor(self._C_INK)
        red = QColor(self._C_RED)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(ink, 2.2))
        arc_between(_GR_VU_MIN_DB, 0.0, radius)
        painter.setPen(QPen(ink, 1.0))
        arc_between(_GR_VU_MIN_DB, 0.0, radius - 6)
        painter.setPen(QPen(red, 4.6))
        arc_between(0.0, _GR_VU_MAX_DB, radius)

        for v in _GR_VU_MINOR_TICKS_DB:
            ang = self._angle_deg(v)
            painter.setPen(QPen(ink, 1.2))
            painter.drawLine(pt(ang, radius), pt(ang, radius + 4))

        font = painter.font()
        font.setPixelSize(theme.fs(14))
        painter.setFont(font)
        label_rects = self.tick_label_rects(QFontMetrics(font))
        for v in _GR_VU_LABELS_DB:
            ang = self._angle_deg(v)
            color = red if v >= 0 else ink
            painter.setPen(QPen(color, 1.6))
            painter.drawLine(pt(ang, radius), pt(ang, radius + 8))
            if v in label_rects:
                painter.setPen(color)
                painter.drawText(label_rects[v], Qt.AlignmentFlag.AlignCenter, str(v))

        # 「GR」字樣（對應參考圖錶面中央的商標位置）
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor(self._C_INK))
        gr_h = QFontMetrics(font).height()
        painter.drawText(
            QRectF(cx - 30, face.top() + face.height() * 0.66 + 10 - gr_h / 2.0, 60, gr_h),
            Qt.AlignmentFlag.AlignCenter,
            "GR",
        )
        painter.restore()

    def _draw_over(self, painter: QPainter) -> None:
        """錶面外框描邊、黑色底板＋調零螺絲（畫在指針上面的部分）。"""
        w, h = float(self.width()), float(self.height())
        m = float(self._BEZEL)
        face, cx, _radius, _py = self._geometry()

        # ── 錶面外框描邊 ──
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(0, 0, 0, 110), 1.2))
        painter.drawRoundedRect(face, 6, 6)

        # ── 黑色底板＋調零螺絲 ──
        plate = QRectF(m, face.bottom(), w - 2 * m, h - m - face.bottom())
        plate_shape = QPainterPath()
        plate_shape.addRoundedRect(QRectF(plate.left(), plate.top() - 12, plate.width(), plate.height() + 12), 6, 6)
        plate_clip = QPainterPath()
        plate_clip.addRect(plate)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#0B0B0D"))
        painter.drawPath(plate_shape.intersected(plate_clip))
        painter.setPen(QPen(QColor("#2A2A2D"), 1.0))
        painter.drawLine(QPointF(plate.left() + 2, plate.top() + 0.5), QPointF(plate.right() - 2, plate.top() + 0.5))
        knob_c = QPointF(cx, plate.center().y())
        knob = QRadialGradient(QPointF(knob_c.x() - 2.5, knob_c.y() - 2.5), 11)
        knob.setColorAt(0.0, QColor("#7A7A7A"))
        knob.setColorAt(1.0, QColor("#121212"))
        painter.setPen(QPen(QColor("#000000"), 1.0))
        painter.setBrush(knob)
        painter.drawEllipse(knob_c, 8.5, 8.5)
        painter.setPen(QPen(QColor("#050505"), 1.4))
        painter.drawLine(QPointF(knob_c.x() - 5, knob_c.y() + 1), QPointF(knob_c.x() + 5, knob_c.y() - 1))


class _CompressorPanel(_PluginPanel):
    """人聲軌卡片下方的1176風格壓縮器控制面板（流程2，只套用在人聲軌）。**2026-08-25
    第四次調整**：改成直接照使用者提供的CLA-76（Waves的1176模擬外掛）截圖重排版面
    ──不是自己抓大概比例的「CLA-76風格」，是照截圖的實際區塊配置分成左右兩塊：

    - **左側「控制區」**（`theme.BG_MAIN`背景，對應截圖的銀灰色旋鈕區）：
      Input（大旋鈕）→ Output（大旋鈕）→ 分隔線 → Attack/Release（小旋鈕，
      **上下疊放同一欄**，不是像上一版左右並排）→ 分隔線 → Ratio**直排按鈕**
      （由上到下 20/12/8/4/ALL，`_RatioButtons1176`這次改成直排＋這個順序，
      照截圖上的排列，不是我們原本的4/8/12/20由小到大）。
    - **右側「錶頭區」**（半透明藍色調背景，呼應截圖的藍色錶頭區塊，用
      `theme.ACCENT_BLUE`的RGB值配上低透明度，不是另外發明新色號）：電源LED
      圓鈕在最上面、GR錶在下面置中——**電源開關搬到這裡**（原本在標題列，
      現在跟截圖一樣貼著錶頭），標題列只留標題文字＋重置連結兩個。（後續又把電源
      鈕搬回標題列；2026-10-05 GR錶改成照使用者貼圖畫的復古VU指針錶＋下方
      `-x.x dB`小字讀數，見`_GainReductionMeter1176`。）

    左右兩塊緊鄰、中間沒有間距（`body.setSpacing(0)`），左區只畫外圈＋右邊不畫
    border、右區只畫外圈＋左邊不畫border，兩色區塊中間不會有雙重疊線，是一條
    乾淨的顏色分界，比照截圖的圖版分色方式。

    展開/收合由`MixPage`右上角`_StageTabs`的「壓縮」分頁控制（跟`_EQPanel`同一套
    模式），收合面板不影響電源開關狀態或處理器是否生效——跟刪減EQ「收合≠移除
    效果」是同一種行為，只是壓縮器另外有一個明確的on/off開關
    （`Compressor1176Params.enabled`，**預設ON**）。

    參數模型是「道地1176邏輯」（見`ui/effects.py`的`Compressor1176`文件字串）：
    沒有獨立Threshold，靠Input旋鈕把訊號推過內部固定門檻；Output旋鈕做makeup；
    Ratio四顆按鈕+ALL全按模式；Attack/Release旋鈕直接對應真實硬體規格
    （20微秒~800微秒／50毫秒~1.1秒）。
    """

    params_changed = Signal(object)  # Compressor1176Params

    GUIDE_WIDGETS = {"input_gain_db": "_input_knob", "output_gain_db": "_output_knob", "attack_ms": "_attack_knob",
                     "release_ms": "_release_knob", "ratio": "_ratio_buttons"}

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("compressorPanel", "🎛 1176風格壓縮器", parent=parent)
        # 開關在標題列、「重置」右邊（統一開關，六個插件同一套；預設開啟）。
        self._add_bypass("1176")

        # 尺寸照插件面板統一規格（2026-10-12：原本 886×345，比人聲卡片寬、會把整頁撐出視窗）。
        # 1176 唯一的例外是控制區跟錶頭區相連（間距 0、相鄰邊不畫線），保留仿 CLA-76 的分色。
        body = self.body
        body.setSpacing(0)

        # ── 左側控制區：Input/Output大旋鈕 + Attack/Release疊放一欄 + Ratio直排 ──
        controls = widgets.styled_frame(
            f"background-color: {theme.BG_MAIN}; border: 1px solid {theme.BORDER}; "
            f"border-right: none; border-top-left-radius: 10px; border-bottom-left-radius: 10px;"
        )
        controls_layout = QHBoxLayout(controls)
        controls_layout.setContentsMargins(*PLUGIN_ZONE_MARGINS)
        controls_layout.setSpacing(8)

        self._input_knob = _Knob1176(
            "INPUT", INPUT_GAIN_RANGE_DB, DEFAULT_INPUT_GAIN_DB, "dB", large=True
        )
        self._input_knob.value_changed.connect(lambda _v: self._emit_params())
        controls_layout.addWidget(self._input_knob, alignment=Qt.AlignmentFlag.AlignVCenter)

        self._output_knob = _Knob1176(
            "OUTPUT", OUTPUT_GAIN_RANGE_DB, DEFAULT_OUTPUT_GAIN_DB, "dB", large=True
        )
        self._output_knob.value_changed.connect(lambda _v: self._emit_params())
        controls_layout.addWidget(self._output_knob, alignment=Qt.AlignmentFlag.AlignVCenter)

        controls_layout.addWidget(widgets.vertical_divider())

        # Attack/Release上下疊放同一欄（不是左右並排）——照參考截圖的版面。
        ar_col = QVBoxLayout()
        ar_col.setSpacing(2)
        self._attack_knob = _Knob1176("ATTACK", ATTACK_RANGE_MS, DEFAULT_ATTACK_MS, "ms", log_scale=True)
        self._attack_knob.value_changed.connect(lambda _v: self._emit_params())
        ar_col.addWidget(self._attack_knob, alignment=Qt.AlignmentFlag.AlignHCenter)

        self._release_knob = _Knob1176(
            "RELEASE", RELEASE_RANGE_MS, DEFAULT_RELEASE_MS, "ms", log_scale=True
        )
        self._release_knob.value_changed.connect(lambda _v: self._emit_params())
        ar_col.addWidget(self._release_knob, alignment=Qt.AlignmentFlag.AlignHCenter)
        controls_layout.addLayout(ar_col)
        controls_layout.setAlignment(ar_col, Qt.AlignmentFlag.AlignVCenter)

        controls_layout.addWidget(widgets.vertical_divider())

        # Ratio直排（由上到下 20/12/8/4/ALL，照參考截圖的順序）。
        ratio_col = QVBoxLayout()
        ratio_col.setSpacing(4)
        ratio_label = QLabel("RATIO")
        ratio_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ratio_label.setStyleSheet(
            f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px; font-weight: bold; background: transparent;"
        )
        ratio_col.addWidget(ratio_label)
        self._ratio_buttons = _RatioButtons1176()
        self._ratio_buttons.ratio_changed.connect(lambda _r: self._emit_params())
        ratio_col.addWidget(self._ratio_buttons)
        controls_layout.addLayout(ratio_col)
        controls_layout.setAlignment(ratio_col, Qt.AlignmentFlag.AlignVCenter)

        # 這裡刻意不加addStretch()——控制區要貼合內容寬度（旋鈕+Ratio排多寬，這塊
        # 就多寬），不留死空間；多出來的寬度全部讓右邊錶頭區（stretch=1）去吃，
        # 呼應「靠右對齊、錶頭區更大」的需求，不是控制區自己內部再留白。
        body.addWidget(controls)

        # ── 右側錶頭區：標題 + GR電平表 + dB讀數，半透明藍色調背景呼應參考截圖 ──
        meter_zone = widgets.styled_frame(
            # rgba(59,130,246,...) = theme.ACCENT_BLUE("#3B82F6")換算成rgb，不是另外發明的色號，
            # 只是QSS的rgba()語法需要十進位而不能直接吃hex+alpha。
            f"background-color: rgba(59, 130, 246, 0.14); border: 1px solid {theme.BORDER}; "
            f"border-left: none; border-top-right-radius: 10px; border-bottom-right-radius: 10px;"
        )
        meter_layout = QVBoxLayout(meter_zone)
        meter_layout.setContentsMargins(*PLUGIN_ZONE_MARGINS)
        meter_layout.setSpacing(4)
        meter_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        # 2026-10-05：GR顯示改回指針式刻度表，樣式照使用者貼的CLA-76錶頭圖片（復古VU錶，
        # 見`_GainReductionMeter1176`）。中間曾改過LA-2A式縱向電平表／橫向長條，都已
        # 丟棄。標題「GAIN REDUCTION (dB)」維持在錶面正上方（使用者2026-08-25要求），
        # 錶面下方保留一行`-x.x dB`小字讀數（使用者先前要求「顯示GR和DB」），讀數吃的是
        # 指針目前顯示的值，跟指針同步。
        meter_title = QLabel("GAIN REDUCTION (dB)")
        meter_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        meter_title.setStyleSheet(
            f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px; font-weight: bold; background: transparent;"
        )
        meter_layout.addWidget(meter_title, alignment=Qt.AlignmentFlag.AlignHCenter)

        self._meter = _GainReductionMeter1176()
        meter_layout.addWidget(self._meter, alignment=Qt.AlignmentFlag.AlignHCenter)

        self._gr_value = QLabel()
        self._gr_value.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._gr_value.setStyleSheet(
            f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px; background: transparent;"
        )
        meter_layout.addWidget(self._gr_value, alignment=Qt.AlignmentFlag.AlignHCenter)
        self._refresh_gr_readout()

        body.addWidget(meter_zone, 1)  # 吃掉控制區之外的所有剩餘寬度

    def _current_params(self) -> Compressor1176Params:
        return Compressor1176Params(
            enabled=self.is_enabled(),
            input_gain_db=self._input_knob.value(),
            output_gain_db=self._output_knob.value(),
            attack_ms=self._attack_knob.value(),
            release_ms=self._release_knob.value(),
            ratio=self._ratio_buttons.current_ratio(),
        )

    def current_params(self) -> Compressor1176Params:
        """`_current_params()`的公開版本，給外部（存檔／混音摘要文字判斷）讀取用。"""
        return self._current_params()

    def apply_saved_params(self, params: Compressor1176Params) -> None:
        """套用一組存檔讀回來的參數：跟`reset()`同樣的「靜默設值→統一`_emit_params()`
        一次」模式（電源鈕／旋鈕／Ratio都先不發訊號，最後才推進engine＋摘要文字）。
        不動面板的展開/收合狀態。"""
        self._set_enabled_silent(bool(params.enabled))
        self._input_knob.set_value_silent(params.input_gain_db)
        self._output_knob.set_value_silent(params.output_gain_db)
        self._attack_knob.set_value_silent(params.attack_ms)
        self._release_knob.set_value_silent(params.release_ms)
        self._ratio_buttons.set_ratio_silent(params.ratio)
        self.reset_meter()
        self._emit_params()

    def _emit_params(self) -> None:
        self.params_changed.emit(self._current_params())

    def _refresh_gr_readout(self) -> None:
        """錶面下方的dB讀數：吃指針「畫面上顯示的值」（含緩降），數字跟指針同步。"""
        db = self._meter.display_db()
        self._gr_value.setText(f"-{db:.1f} dB" if db >= 0.1 else "0.0 dB")

    def update_gain_reduction(self, db: float) -> None:
        """由`Step2Workspace._on_meter_tick()`餵入（~16ms 一次）：`Compressor1176`真實DSP
        算出的GR，取「聲音已經出來」的那些 block（`PlaybackEngine.drain_audible_meters()`），
        指針跟耳朵聽到的同步。"""
        self._meter.set_gain_reduction_db(db)
        self._refresh_gr_readout()

    def reset_meter(self) -> None:
        """播放停止時呼叫，讓GR指針立刻歸零、讀數清成0.0 dB，不要卡在半空中（比照
        `_MixerSummaryPanel.reset_level()`的用途）。"""
        self._meter.reset()
        self._refresh_gr_readout()

    def reset(self) -> None:
        """全部歸回預設值（電源開啟、Input/Output回0dB、Attack/Release回預設值、
        Ratio回4:1）並發一次訊號。"""
        self._set_enabled_silent(True)
        self._input_knob.set_value_silent(DEFAULT_INPUT_GAIN_DB)
        self._output_knob.set_value_silent(DEFAULT_OUTPUT_GAIN_DB)
        self._attack_knob.set_value_silent(DEFAULT_ATTACK_MS)
        self._release_knob.set_value_silent(DEFAULT_RELEASE_MS)
        self._ratio_buttons.set_ratio_silent(DEFAULT_RATIO)
        self.reset_meter()
        self._emit_params()


# ═══════════════════════════════════════════════════════════════════════
# De-Esser（去齒音，流程3）UI —— 橫向 16:9「音訊插件面板」風格
# ═══════════════════════════════════════════════════════════════════════

_DEESS_KNOB_DIAMETER = KNOB_HERO_D  # 插件面板統一規格的「主旋鈕」
_DEESS_KNOB_LABEL_GAP = 14            # 旋鈕直徑底 → 「去齒強度」標籤
_DEESS_KNOB_HINT = "較少 ←        → 較強"
_DEESS_LEVEL_MIN_DB = -60.0
# 衰減錶 0~10 dB（2026-11-03 使用者要求，原本 0~12）：跟 DSP 的上限 `_DEESS_MAX_REDUCTION_DB`（10）一樣，壓到最多就是滿格
_DEESS_REDUCTION_MAX_DB = 10.0
_DEESS_LEVEL_TICKS_DB = (0, -6, -12, -24, -36, -48, -60)
_DEESS_REDUCTION_TICKS_DB = (0, -2, -4, -6, -8, -10)


class _DeEssKnob(QWidget):
    """「去齒強度」大旋鈕。內部值 0.0~1.0（跟 backend/API 的 `amount` 同格式），
    中央顯示 0~100 的整數（= 值 × 100 四捨五入）。**不顯示 dB、不顯示 threshold**
    ——這顆旋鈕代表偵測靈敏度／去齒積極度，不是「壓幾 dB」。

    操作：垂直拖曳（往上＝強、往下＝弱）／滑鼠滾輪微調（每格 ±1）／方向鍵 ±1、
    PageUp/Down ±10、Home/End 到兩端／雙擊歸回預設值。可取得鍵盤焦點（有焦點時
    畫一圈強調色外框）。"""

    value_changed = Signal(float)  # 0.0~1.0

    _DRAG_SENSITIVITY = 0.0052  # 每像素對應的歸一化(0~1)變化量
    _WHEEL_STEP = 0.01
    _KEY_STEP = 0.01
    _KEY_PAGE_STEP = 0.10

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._value = DEFAULT_DEESS_AMOUNT
        self._drag_start_y: float | None = None
        self._drag_start_value = self._value
        self._hovering = False

        # 下方兩行字（「去齒強度」＋「較少 ← → 較強」）的高度照字型算（設定頁「字體大小」放大時才不會被切）
        self._label_font, self._hint_font = QFont(self.font()), QFont(self.font())
        self._label_font.setPixelSize(theme.fs(15))
        self._label_font.setBold(True)
        self._hint_font.setPixelSize(theme.fs(14))
        self._label_h = QFontMetrics(self._label_font).height()
        self._hint_h = QFontMetrics(self._hint_font).height()
        hint_w = QFontMetrics(self._hint_font).horizontalAdvance(_DEESS_KNOB_HINT)
        self.setFixedSize(max(172, hint_w + 8),
                          int(_DEESS_KNOB_DIAMETER) + _DEESS_KNOB_LABEL_GAP + self._label_h + 1 + self._hint_h + 2)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self.setToolTip("去齒強度：拖曳／滾輪／方向鍵調整（雙擊歸回預設值）")

    def value(self) -> float:
        return self._value

    def display_number(self) -> int:
        return int(round(self._value * 100))

    def set_value(self, value: float, emit: bool = True) -> None:
        # 量化到 1/100 一格，中央數字才不會因為浮點誤差跳動；amount 仍在 0.0~1.0
        v = round(max(0.0, min(1.0, float(value))) * 100) / 100
        if v == self._value:
            self.update()
            return
        self._value = v
        self.update()
        if emit:
            self.value_changed.emit(self._value)

    def set_value_silent(self, value: float) -> None:
        self.set_value(value, emit=False)

    def reset(self) -> None:
        self.set_value(DEFAULT_DEESS_AMOUNT)

    # ── 滑鼠／滾輪／鍵盤 ──────────────────────────────────
    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self._drag_start_y = event.position().y()
            self._drag_start_value = self._value
            self.setCursor(Qt.CursorShape.SizeVerCursor)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if self._drag_start_y is None:
            return
        dy = self._drag_start_y - event.position().y()  # 往上拖為正＝增加
        self.set_value(self._drag_start_value + dy * self._DRAG_SENSITIVITY)
        QToolTip.showText(event.globalPosition().toPoint(), f"去齒強度 {self.display_number()}", self)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._drag_start_y = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self.set_value(DEFAULT_DEESS_AMOUNT)

    def wheelEvent(self, event) -> None:  # noqa: N802 (Qt override)
        step = self._WHEEL_STEP if event.angleDelta().y() > 0 else -self._WHEEL_STEP
        self.set_value(self._value + step)
        event.accept()

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        key = event.key()
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Right):
            self.set_value(self._value + self._KEY_STEP)
        elif key in (Qt.Key.Key_Down, Qt.Key.Key_Left):
            self.set_value(self._value - self._KEY_STEP)
        elif key == Qt.Key.Key_PageUp:
            self.set_value(self._value + self._KEY_PAGE_STEP)
        elif key == Qt.Key.Key_PageDown:
            self.set_value(self._value - self._KEY_PAGE_STEP)
        elif key == Qt.Key.Key_Home:
            self.set_value(0.0)
        elif key == Qt.Key.Key_End:
            self.set_value(1.0)
        else:
            super().keyPressEvent(event)

    def enterEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._hovering = True
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._hovering = False
        self.update()

    def focusInEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self.update()
        super().focusOutEvent(event)

    # ── 繪圖 ────────────────────────────────────────────
    @staticmethod
    def _knob_arc_points(cx: float, cy: float, radius: float, t0: float, t1: float) -> QPolygonF:
        """從歸一化值 t0 掃到 t1 的一串弧上點（角度公式跟指針一致）。t1<=t0 回傳
        單點（drawPolyline 畫不出東西，等於空弧）。"""
        if t1 <= t0:
            return QPolygonF([QPointF(cx, cy)])
        steps = max(2, int((t1 - t0) * 96))
        pts = []
        for i in range(steps + 1):
            t = t0 + (t1 - t0) * i / steps
            a = math.radians(_KNOB_START_ANGLE_DEG + t * _KNOB_SWEEP_DEG - 90.0)
            pts.append(QPointF(cx + radius * math.cos(a), cy + radius * math.sin(a)))
        return QPolygonF(pts)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        d = _DEESS_KNOB_DIAMETER
        cx, cy = w / 2.0, d / 2.0 + 10.0
        rect = QRectF(cx - d / 2, cy - d / 2, d, d)

        # 底座圈
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.BG_SIDEBAR))
        painter.drawEllipse(rect.adjusted(-4, -4, 4, 4))

        # 值弧：用跟指針同一條角度公式畫成一段段短線（drawPolyline），保證弧的終點
        # 跟指針對齊——drawArc 的角度系統跟這裡的指針數學不完全一致，直接共用公式
        # 最不會出錯。底軌走整圈可調範圍，值弧從最小值疊到目前值。
        arc_r = d / 2 + 2
        painter.setPen(QPen(QColor(theme.BORDER), 4))
        painter.drawPolyline(self._knob_arc_points(cx, cy, arc_r, 0.0, 1.0))
        painter.setPen(QPen(QColor(theme.ACCENT), 4))
        painter.drawPolyline(self._knob_arc_points(cx, cy, arc_r, 0.0, self._value))

        # 旋鈕面：放射狀漸層（沿用 _Knob1176 的色階慣例）。有鍵盤焦點時邊框加粗改
        # 強調色（不另外畫一整圈外框，避免跟值弧搞混）。
        grad = QRadialGradient(rect.center(), d / 2)
        grad.setColorAt(0.0, QColor(theme.PANEL_ELEVATED))
        grad.setColorAt(0.72, QColor(theme.PANEL))
        grad.setColorAt(1.0, QColor(theme.BG_MAIN))
        painter.setBrush(grad)
        if self.hasFocus():
            painter.setPen(QPen(QColor(theme.ACCENT2), 2.4))
        elif self._hovering:
            painter.setPen(QPen(QColor(theme.ACCENT), 1.6))
        else:
            painter.setPen(QPen(QColor(theme.BORDER), 1.4))
        painter.drawEllipse(rect)

        # 指針（角度算法沿用 _Knob1176）
        ang = math.radians(_KNOB_START_ANGLE_DEG + self._value * _KNOB_SWEEP_DEG - 90.0)
        px = cx + (d / 2 - 10) * math.cos(ang)
        py = cy + (d / 2 - 10) * math.sin(ang)
        pointer_pen = QPen(QColor(theme.ACCENT), 3.0)
        pointer_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pointer_pen)
        painter.drawLine(QPointF(cx, cy), QPointF(px, py))

        # 中央大數字（0~100）
        painter.setPen(QColor(theme.TEXT_PRIMARY))
        font = painter.font()
        font.setPointSizeF(23.0)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, str(self.display_number()))

        # 端點提示「輕」「強」——擺在值弧兩個端點（左下／右下）旁邊。框的高度照字型（以前寫死 15，字會被切）
        painter.setPen(QColor(theme.TEXT_MUTED))
        painter.setFont(self._hint_font)
        end_y = cy + (d / 2) * 0.72
        end_w = QFontMetrics(self._hint_font).horizontalAdvance("輕") + 4
        painter.drawText(
            QRectF(cx - d / 2 + 4 - end_w, end_y, end_w, self._hint_h), Qt.AlignmentFlag.AlignRight, "輕"
        )
        painter.drawText(
            QRectF(cx + d / 2 - 4, end_y, end_w, self._hint_h), Qt.AlignmentFlag.AlignLeft, "強"
        )

        # 標籤：去齒強度
        label_y = d + _DEESS_KNOB_LABEL_GAP
        painter.setPen(QColor(theme.TEXT_SECONDARY))
        painter.setFont(self._label_font)
        painter.drawText(QRectF(0, label_y, w, self._label_h), Qt.AlignmentFlag.AlignHCenter, "去齒強度")

        # 次提示：較少 ← → 較強
        painter.setPen(QColor(theme.TEXT_MUTED))
        painter.setFont(self._hint_font)
        painter.drawText(QRectF(0, label_y + self._label_h + 1, w, self._hint_h),
                         Qt.AlignmentFlag.AlignHCenter, _DEESS_KNOB_HINT)


class _DeEssModeSelector(QWidget):
    """「處理模式」：寬頻（wide，預設）／分離頻段（split）二選一，各附一句短說明
    （寬頻＝整體人聲一起降低；分離頻段＝只降低刺耳高頻）。顯示順序是寬頻在前、
    分離頻段在後；預設選中的由 `DEFAULT_DEESS_MODE` 決定。"""

    mode_changed = Signal(str)  # "split" | "wide"

    _OPTIONS = (
        ("wide", "寬頻", "整體人聲一起降低"),
        ("split", "分離頻段", "只降低刺耳高頻"),
    )

    def __init__(self, vertical: bool = False, parent: QWidget | None = None) -> None:
        """`vertical=True`：兩個選項上下排（去齒音面板放在主旋鈕右邊時用，統一規格的寬度放得下）。"""
        super().__init__(parent)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(8)

        title = QLabel("處理模式")
        title.setStyleSheet(
            f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(14)}px; font-weight: bold; background: transparent;"
        )
        col.addWidget(title)

        options_row = QVBoxLayout() if vertical else QHBoxLayout()
        options_row.setSpacing(10 if vertical else 24)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[str, QRadioButton] = {}
        for key, label, hint in self._OPTIONS:
            opt_col = QVBoxLayout()
            opt_col.setSpacing(2)
            radio = QRadioButton(label)
            radio.setCursor(Qt.CursorShape.PointingHandCursor)
            radio.setStyleSheet(self._radio_style())
            self._buttons[key] = radio
            self._group.addButton(radio)
            # 字放大時可以換行，不會把面板撐出 1060 寬的混音頁；放得下時照樣一行
            hint_label = widgets.WrapLabel(hint)
            hint_label.setStyleSheet(
                f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px; background: transparent;"
            )
            hint_label.setContentsMargins(22, 0, 0, 0)
            opt_col.addWidget(radio)
            opt_col.addWidget(hint_label)
            options_row.addLayout(opt_col)
        options_row.addStretch()
        col.addLayout(options_row)

        for key, radio in self._buttons.items():
            radio.toggled.connect(lambda checked, k=key: self._on_toggled(k, checked))
        self._buttons[DEFAULT_DEESS_MODE].setChecked(True)

    def _on_toggled(self, key: str, checked: bool) -> None:
        if checked:
            self.mode_changed.emit(key)

    def current_mode(self) -> str:
        for key, radio in self._buttons.items():
            if radio.isChecked():
                return key
        return DEFAULT_DEESS_MODE

    def set_mode_silent(self, mode: str) -> None:
        if mode not in self._buttons:
            return
        for k, radio in self._buttons.items():
            radio.blockSignals(True)
            radio.setChecked(k == mode)
            radio.blockSignals(False)

    def reset(self) -> None:
        self.set_mode_silent(DEFAULT_DEESS_MODE)

    @staticmethod
    def _radio_style() -> str:
        return (
            f"QRadioButton {{ color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(14)}px; spacing: 8px; "
            f"background: transparent; }}"
            f"QRadioButton::indicator {{ width: 14px; height: 14px; border-radius: 8px; "
            f"border: 1px solid {theme.BORDER}; background: {theme.PANEL}; }}"
            f"QRadioButton::indicator:hover {{ border-color: {theme.BORDER_ACCENT}; }}"
            f"QRadioButton::indicator:checked {{ width: 8px; height: 8px; border: 4px solid {theme.ACCENT}; "
            f"background: {theme.TEXT_PRIMARY}; }}"
        )


class _DeEssMeter(QWidget):
    """縱向音訊 meter（不是橫向進度條）。`kind="level"`：De-Esser 輸出電平
    （dBFS，-60~0，由下往上填、OBS 綠→黃→紅漸層＋峰值橫槓，頂端 0 為 0dBFS 參考）。
    `kind="reduction"`：目前的增益衰減量（0~10dB，由上往下填、警示色）。兩種 kind
    尺寸／刻度樣式一致，並排時等高等寬對齊。數值瞬間衝高、依實際經過時間緩降，跟
    `_LevelMeter`／`_LA2AMeter` 同一套彈道（`_meter_step()`）。

    緩降速度用「每秒幾 dB」算、依兩次 `set_db()` 之間實際經過的時間換算，不依賴呼叫
    頻率（改輪詢間隔不會讓錶變快或變慢）。「衰減」錶的下降速度（`_GR_FALL_DB_PER_S`）
    不能比 De-Esser 自己的 release（~55ms 時間常數，剛放開時 ~100dB/s）慢：錶的緩降如果
    比 DSP 實際回復慢，視覺上就是「齒音早就過了、衰減還掛在那邊」的延遲感（最早的版本
    每 60ms 只降 1.1dB＝18dB/s，實測比真實衰減晚 ~176ms 才收尾）。"""

    _PEAK_HOLD_S = 1.6
    _BAR_W = 20
    _BAR_LEFT = 6

    def __init__(self, kind: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._kind = kind  # "level" | "reduction"
        self._display = _DEESS_LEVEL_MIN_DB if kind == "level" else 0.0
        self._peak_db = _DEESS_LEVEL_MIN_DB
        self._peak_at = 0.0
        self._clock = _MeterClock()
        self.setFixedWidth(_meter_width(self._BAR_LEFT, self._BAR_W))
        self.setMinimumHeight(150)
        self.setMaximumHeight(248)  # 不讓 meter 長到比旋鈕還醒目（見 _DeEsserPanel 視覺優先序）
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)

    def set_db(self, db: float) -> None:
        dt = self._clock.tick()
        if self._kind == "level":
            target = max(_DEESS_LEVEL_MIN_DB, min(0.0, db))
            self._display = _meter_step(self._display, target, _LEVEL_FALL_DB_PER_S, dt)
            now = time.monotonic()
            if target >= self._peak_db or now - self._peak_at >= self._PEAK_HOLD_S:
                self._peak_db = target
                self._peak_at = now
        else:
            target = max(0.0, min(_DEESS_REDUCTION_MAX_DB, db))
            self._display = _meter_step(self._display, target, _GR_FALL_DB_PER_S, dt)
        _update_bar_meter(self, (self._display, self._peak_db), self._track_rect())

    def reset(self) -> None:
        self._display = _DEESS_LEVEL_MIN_DB if self._kind == "level" else 0.0
        self._peak_db = _DEESS_LEVEL_MIN_DB
        self._peak_at = 0.0
        self._clock.reset()
        self._bar_drawn = None
        self.update()

    def _level_ratio(self, db: float) -> float:
        return max(0.0, min(1.0, (db - _DEESS_LEVEL_MIN_DB) / (0.0 - _DEESS_LEVEL_MIN_DB)))

    def _track_rect(self) -> QRectF:
        return QRectF(self._BAR_LEFT, _METER_TRACK_INSET, self._BAR_W, self.height() - 2 * _METER_TRACK_INSET)

    def _draw_static(self, painter: QPainter) -> None:
        """底槽＋刻度（在底槽右邊、跟色條不重疊，快取起來，色條再疊上去）。"""
        track = self._track_rect()
        painter.setPen(QPen(QColor(theme.BORDER), 1))
        painter.setBrush(QColor(theme.BG_MAIN))
        painter.drawRoundedRect(track, 4, 4)
        if self._kind == "level":
            ticks = _DEESS_LEVEL_TICKS_DB

            def tick_y(db: float) -> float:
                return track.bottom() - track.height() * self._level_ratio(db)
        else:
            ticks = _DEESS_REDUCTION_TICKS_DB

            def tick_y(db: float) -> float:
                return track.top() + track.height() * (abs(db) / _DEESS_REDUCTION_MAX_DB)

        _draw_meter_ticks(painter, track, ticks, tick_y)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        painter.drawPixmap(0, 0, _cached_layer(self, "_layer_cache", self._draw_static))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = self._track_rect()

        if self._kind == "level":
            ratio = self._level_ratio(self._display)
            fill_h = track.height() * ratio
            if fill_h > 1:
                fill = QRectF(track.x(), track.bottom() - fill_h, track.width(), fill_h)
                grad = QLinearGradient(0, track.bottom(), 0, track.top())
                grad.setColorAt(0.0, QColor(theme.ACCENT2))
                grad.setColorAt(0.72, QColor("#F5C24D"))
                grad.setColorAt(0.9, QColor(theme.DANGER_TEXT))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(grad)
                painter.drawRoundedRect(fill, 3, 3)
            if self._peak_db > _DEESS_LEVEL_MIN_DB:
                py = track.bottom() - track.height() * self._level_ratio(self._peak_db)
                painter.setPen(QPen(QColor(theme.TEXT_PRIMARY), 2))
                painter.drawLine(QPointF(track.left(), py), QPointF(track.right(), py))
        else:
            ratio = max(0.0, min(1.0, self._display / _DEESS_REDUCTION_MAX_DB))
            fill_h = track.height() * ratio
            if fill_h > 1:
                fill = QRectF(track.x(), track.top(), track.width(), fill_h)  # 由上往下填
                grad = QLinearGradient(0, track.top(), 0, track.bottom())
                grad.setColorAt(0.0, QColor(theme.DANGER_TEXT))
                grad.setColorAt(1.0, QColor("#F5C24D"))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(grad)
                painter.drawRoundedRect(fill, 3, 3)


class _DeEsserPanel(_PluginPanel):
    """人聲軌卡片下方的 De-Esser（去齒音，流程3）控制面板，只套用在人聲軌。
    尺寸照插件面板統一規格：左側是主要操作區（主旋鈕「去齒強度」＋右邊直排的處理
    模式），右側是即時回饋區（「音量」「衰減」兩支縱向 meter）；旁通開關跟其他插件
    一樣在標題列右邊（旁邊有「啟用中／旁通」狀態文字）。視覺優先序：去齒強度旋鈕 >
    處理模式 > 音量/衰減 meter > 旁通。

    展開/收合由 `MixPage` 右上角 `_StageTabs` 的「去齒音」分頁控制（跟 `_EQPanel`／
    `_CompressorPanel` 同一套模式），收合面板不影響旁通狀態或處理器是否生效。

    參數模型見 `ui/effects.py` 的 `DeEsser`：唯一主控是「去齒強度」amount(0~1)，
    是偵測靈敏度／去齒積極度的合成控制，**不是** threshold、**不是** 固定的 dB
    衰減量；實際壓幾 dB 由側鏈「相對電平」偵測器看當下訊號的頻譜形狀自動決定
    （跟訊號大小無關，所以大聲的母音不會被誤壓）。"""

    params_changed = Signal(object)  # DeEsserParams
    GUIDE_WIDGETS = {"amount": "_knob", "mode": "_mode"}

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("deEsserPanel", "🦷  去齒音", parent=parent)
        self._add_bypass("De-Esser")  # 統一開關（「啟用中／旁通」＋電源鈕）
        body = self.body

        # ── 左：主要操作區（去齒強度主旋鈕＋右邊直排的處理模式） ──
        controls = _plugin_zone("controls")
        controls_row = QHBoxLayout(controls)
        controls_row.setContentsMargins(*PLUGIN_ZONE_MARGINS)
        controls_row.setSpacing(16)

        self._knob = _DeEssKnob()
        self._knob.value_changed.connect(lambda _v: self._emit_params())
        controls_row.addWidget(self._knob, alignment=Qt.AlignmentFlag.AlignVCenter)

        self._mode = _DeEssModeSelector(vertical=True)
        self._mode.mode_changed.connect(lambda _m: self._emit_params())
        controls_row.addWidget(self._mode, alignment=Qt.AlignmentFlag.AlignVCenter)
        controls_row.addStretch()

        body.addWidget(controls, 3)

        # ── 右：即時回饋（音量 / 衰減 兩支等高等寬縱向 meter） ──
        meter_zone = _plugin_zone("feedback")
        meter_col = QVBoxLayout(meter_zone)
        meter_col.setContentsMargins(*PLUGIN_ZONE_MARGINS)
        meter_col.setSpacing(8)

        meters_row = QHBoxLayout()
        meters_row.setSpacing(24)
        meters_row.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self._level_meter = _DeEssMeter("level")
        self._reduction_meter = _DeEssMeter("reduction")
        self._level_value = QLabel("-∞ dB")
        self._reduction_value = QLabel("0.0 dB")
        # 讀數標籤用固定寬度：欄位寬度＝max(meter, 標籤)，標籤寬度隨文字變（"0.0 dB"→"-23.4 dB"
        # 差 1px 以上），而這一排是置中的，欄位一變寬整排 meter 就跟著左右抖。固定成「最寬可能
        # 的讀數」的寬度，欄位寬度就不再隨數字變。
        readout_font = QFont(self.font())
        readout_font.setPixelSize(theme.fs(14))  # 跟下面 stylesheet 的 font-size 一致
        readout_w = max(
            QFontMetrics(readout_font).horizontalAdvance(text)
            for text in ("-60.0 dB", "-10.0 dB", "-∞ dB", "0.0 dB")
        ) + 8
        for cap_text, meter, value_label in (
            ("音量", self._level_meter, self._level_value),
            ("衰減", self._reduction_meter, self._reduction_value),
        ):
            mcol = QVBoxLayout()
            mcol.setSpacing(6)
            cap = QLabel(cap_text)
            cap.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            cap.setStyleSheet(
                f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(14)}px; font-weight: bold; background: transparent;"
            )
            value_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            value_label.setFixedWidth(readout_w)
            value_label.setStyleSheet(
                f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px; background: transparent;"
            )
            mcol.addWidget(cap)
            # stretch=1 讓 meter 縱向填滿；只指定水平置中（欄位比 meter 寬時 meter 要在欄位正中間，
            # 跟上下的標題／讀數對齊），不指定垂直對齊所以高度仍然填滿。
            mcol.addWidget(meter, 1, Qt.AlignmentFlag.AlignHCenter)
            mcol.addWidget(value_label)
            meters_row.addLayout(mcol)
        meter_col.addLayout(meters_row, 1)

        body.addWidget(meter_zone, 2)
        self._keep_controls_width(controls, meter_zone)

    def _current_params(self) -> DeEsserParams:
        return DeEsserParams(
            enabled=self.is_enabled(),
            amount=self._knob.value(),
            mode=self._mode.current_mode(),
        )

    def current_params(self) -> DeEsserParams:
        """`_current_params()` 的公開版本，給外部（存檔／混音摘要文字判斷）讀取用。"""
        return self._current_params()

    def apply_saved_params(self, params: DeEsserParams) -> None:
        """套用一組存檔讀回來的參數（靜默設值→統一 emit 一次，跟 `reset()` 同模式）。
        不動面板的展開/收合狀態。"""
        self._set_enabled_silent(bool(params.enabled))
        self._knob.set_value_silent(params.amount)
        self._mode.set_mode_silent(params.mode)
        self.reset_meters()
        self._emit_params()

    def _emit_params(self) -> None:
        self.params_changed.emit(self._current_params())

    def update_meters(self, reduction_db: float, output_level_db: float) -> None:
        """由 `Step2Workspace._on_meter_tick()` 輪詢餵入（~16ms 一次，見 `METER_POLL_MS`）——
        兩個值都是 `DeEsser` 真實 DSP 算出來的，取「聲音已經出來」的那些 block 的峰值
        （`PlaybackEngine.drain_audible_meters()`），跟耳朵聽到的同步，不是 mock。"""
        self._level_meter.set_db(output_level_db)
        self._reduction_meter.set_db(reduction_db)
        self._level_value.setText(
            f"{output_level_db:.1f} dB" if output_level_db > _DEESS_LEVEL_MIN_DB else "-∞ dB"
        )
        self._reduction_value.setText(
            f"-{reduction_db:.1f} dB" if reduction_db >= 0.1 else "0.0 dB"
        )

    def reset_meters(self) -> None:
        """播放停止時呼叫，兩支 meter 立刻歸零、讀數清空。"""
        self._level_meter.reset()
        self._reduction_meter.reset()
        self._level_value.setText("-∞ dB")
        self._reduction_value.setText("0.0 dB")

    def reset(self) -> None:
        """全部歸回預設值（旁通＝啟用、去齒強度＝預設、模式＝分離頻段）並發一次訊號。"""
        self._set_enabled_silent(True)
        self._knob.set_value_silent(DEFAULT_DEESS_AMOUNT)
        self._mode.set_mode_silent(DEFAULT_DEESS_MODE)
        self.reset_meters()
        self._emit_params()


# ═══════════════════════════════════════════════════════════════════════
# LA-2A 光學壓縮器（流程6）UI —— 純 theme.py 扁平「插件面板」風格
# ═══════════════════════════════════════════════════════════════════════

_LA2A_GR_METER_MAX_DB = 24.0
_LA2A_LEVEL_MIN_DB = -60.0
_LA2A_GR_TICKS_DB = (0, -3, -6, -12, -18, -24)
_LA2A_LEVEL_TICKS_DB = (0, -6, -12, -24, -36, -48, -60)


class _LA2AMeter(QWidget):
    """縱向音訊 meter（跟 `_DeEssMeter` 同一種視覺語言，但範圍是 LA-2A 專用）。
    `kind="reduction"`：增益衰減量（0~24dB，由上往下填、警示色）。
    `kind="level"`：LA-2A 輸出電平（dBFS，-60~0，由下往上填、OBS 綠→黃→紅漸層
    ＋峰值橫槓）。數值瞬間衝高、依實際經過時間緩降（`_meter_step()`；衰減錶用
    `_GR_FALL_DB_PER_S`，跟得上 LA-2A release 快段）。"""

    _PEAK_HOLD_S = 1.6
    _BAR_W = 20
    _BAR_LEFT = 6

    def __init__(self, kind: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._kind = kind  # "reduction" | "level"
        self._display = _LA2A_LEVEL_MIN_DB if kind == "level" else 0.0
        self._peak_db = _LA2A_LEVEL_MIN_DB
        self._peak_at = 0.0
        self._clock = _MeterClock()
        self.setFixedWidth(_meter_width(self._BAR_LEFT, self._BAR_W))
        self.setMinimumHeight(150)
        self.setMaximumHeight(248)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)

    def set_db(self, db: float) -> None:
        dt = self._clock.tick()
        if self._kind == "level":
            target = max(_LA2A_LEVEL_MIN_DB, min(0.0, db))
            self._display = _meter_step(self._display, target, _LEVEL_FALL_DB_PER_S, dt)
            now = time.monotonic()
            if target >= self._peak_db or now - self._peak_at >= self._PEAK_HOLD_S:
                self._peak_db = target
                self._peak_at = now
        else:
            target = max(0.0, min(_LA2A_GR_METER_MAX_DB, db))
            self._display = _meter_step(self._display, target, _GR_FALL_DB_PER_S, dt)
        _update_bar_meter(self, (self._display, self._peak_db), self._track_rect())

    def reset(self) -> None:
        self._display = _LA2A_LEVEL_MIN_DB if self._kind == "level" else 0.0
        self._peak_db = _LA2A_LEVEL_MIN_DB
        self._peak_at = 0.0
        self._clock.reset()
        self._bar_drawn = None
        self.update()

    def _level_ratio(self, db: float) -> float:
        return max(0.0, min(1.0, (db - _LA2A_LEVEL_MIN_DB) / (0.0 - _LA2A_LEVEL_MIN_DB)))

    def _track_rect(self) -> QRectF:
        return QRectF(self._BAR_LEFT, _METER_TRACK_INSET, self._BAR_W, self.height() - 2 * _METER_TRACK_INSET)

    def _draw_static(self, painter: QPainter) -> None:
        """底槽＋刻度（在底槽右邊、跟色條不重疊，快取起來，色條再疊上去）。"""
        track = self._track_rect()
        painter.setPen(QPen(QColor(theme.BORDER), 1))
        painter.setBrush(QColor(theme.BG_MAIN))
        painter.drawRoundedRect(track, 4, 4)
        if self._kind == "level":
            ticks = _LA2A_LEVEL_TICKS_DB

            def tick_y(db: float) -> float:
                return track.bottom() - track.height() * self._level_ratio(db)
        else:
            ticks = _LA2A_GR_TICKS_DB

            def tick_y(db: float) -> float:
                return track.top() + track.height() * (abs(db) / _LA2A_GR_METER_MAX_DB)

        _draw_meter_ticks(painter, track, ticks, tick_y)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        painter.drawPixmap(0, 0, _cached_layer(self, "_layer_cache", self._draw_static))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = self._track_rect()

        if self._kind == "level":
            ratio = self._level_ratio(self._display)
            fill_h = track.height() * ratio
            if fill_h > 1:
                fill = QRectF(track.x(), track.bottom() - fill_h, track.width(), fill_h)
                grad = QLinearGradient(0, track.bottom(), 0, track.top())
                grad.setColorAt(0.0, QColor(theme.ACCENT2))
                grad.setColorAt(0.72, QColor("#F5C24D"))
                grad.setColorAt(0.9, QColor(theme.DANGER_TEXT))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(grad)
                painter.drawRoundedRect(fill, 3, 3)
            if self._peak_db > _LA2A_LEVEL_MIN_DB:
                py = track.bottom() - track.height() * self._level_ratio(self._peak_db)
                painter.setPen(QPen(QColor(theme.TEXT_PRIMARY), 2))
                painter.drawLine(QPointF(track.left(), py), QPointF(track.right(), py))
        else:
            ratio = max(0.0, min(1.0, self._display / _LA2A_GR_METER_MAX_DB))
            fill_h = track.height() * ratio
            if fill_h > 1:
                fill = QRectF(track.x(), track.top(), track.width(), fill_h)  # 由上往下填
                grad = QLinearGradient(0, track.top(), 0, track.bottom())
                grad.setColorAt(0.0, QColor(theme.DANGER_TEXT))
                grad.setColorAt(1.0, QColor("#F5C24D"))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(grad)
                painter.drawRoundedRect(fill, 3, 3)


class _LA2AModeSelector(QWidget):
    """「工作模式」：壓縮 Compress（預設，柔和 ~3:1）／限制 Limit（比例更陡）二選一，
    各附一句短說明。跟 `_DeEssModeSelector` 同一套 radio 樣式。"""

    mode_changed = Signal(str)  # "compress" | "limit"

    _OPTIONS = (
        ("compress", "壓縮 Compress", "柔和黏合，約 3:1 軟膝點"),
        ("limit", "限制 Limit", "比例更陡，壓制突出的峰值"),
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(8)

        title = QLabel("工作模式")
        title.setStyleSheet(
            f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(14)}px; font-weight: bold; background: transparent;"
        )
        col.addWidget(title)

        options_row = QHBoxLayout()
        options_row.setSpacing(24)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[str, QRadioButton] = {}
        for key, label, hint in self._OPTIONS:
            opt_col = QVBoxLayout()
            opt_col.setSpacing(2)
            radio = QRadioButton(label)
            radio.setCursor(Qt.CursorShape.PointingHandCursor)
            radio.setStyleSheet(self._radio_style())
            self._buttons[key] = radio
            self._group.addButton(radio)
            # 字放大時可以換行，不會把面板撐出 1060 寬的混音頁；放得下時照樣一行
            hint_label = widgets.WrapLabel(hint)
            hint_label.setStyleSheet(
                f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px; background: transparent;"
            )
            hint_label.setContentsMargins(22, 0, 0, 0)
            opt_col.addWidget(radio)
            opt_col.addWidget(hint_label)
            options_row.addLayout(opt_col)
        options_row.addStretch()
        col.addLayout(options_row)

        for key, radio in self._buttons.items():
            radio.toggled.connect(lambda checked, k=key: self._on_toggled(k, checked))
        self._buttons[DEFAULT_LA2A_MODE].setChecked(True)

    def _on_toggled(self, key: str, checked: bool) -> None:
        if checked:
            self.mode_changed.emit(key)

    def current_mode(self) -> str:
        for key, radio in self._buttons.items():
            if radio.isChecked():
                return key
        return DEFAULT_LA2A_MODE

    def set_mode_silent(self, mode: str) -> None:
        if mode not in self._buttons:
            return
        for k, radio in self._buttons.items():
            radio.blockSignals(True)
            radio.setChecked(k == mode)
            radio.blockSignals(False)

    def reset(self) -> None:
        self.set_mode_silent(DEFAULT_LA2A_MODE)

    @staticmethod
    def _radio_style() -> str:
        return (
            f"QRadioButton {{ color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(14)}px; spacing: 8px; "
            f"background: transparent; }}"
            f"QRadioButton::indicator {{ width: 14px; height: 14px; border-radius: 8px; "
            f"border: 1px solid {theme.BORDER}; background: {theme.PANEL}; }}"
            f"QRadioButton::indicator:hover {{ border-color: {theme.BORDER_ACCENT}; }}"
            f"QRadioButton::indicator:checked {{ width: 8px; height: 8px; border: 4px solid {theme.ACCENT}; "
            f"background: {theme.TEXT_PRIMARY}; }}"
        )


class _LA2APanel(_PluginPanel):
    """人聲軌卡片下方的 LA-2A 風格光學壓縮器控制面板（流程6，只套用在人聲軌，
    訊號鏈最後一段效果器）。**純 theme.py 扁平風格**（不做硬體仿真），橫向
    「插件面板」版面：左側控制區（兩顆大旋鈕 Peak Reduction／Gain ＋ Compress/
    Limit 切換），右側即時回饋區（「增益衰減」「輸出電平」兩支縱向 meter）。

    展開/收合由 `MixPage` 右上角 `_StageTabs` 的「LA-2A」分頁控制（跟 `_EQPanel`／
    `_CompressorPanel`／`_DeEsserPanel` 同一套模式），收合面板不影響電源開關
    狀態或處理器是否生效——跟 1176 壓縮器「收合≠移除效果」是同一種行為，另外
    有一個明確的電源開關（`LA2AParams.enabled`，**預設 ON**）。

    參數模型見 `ui/effects.py` 的 `LA2A`：道地 2 旋鈕（Gain＝純 makeup、Peak
    Reduction＝把訊號推過偵測門檻的壓縮量、**不是** threshold 也不是固定 dB）＋
    Compress/Limit 切換，沒有獨立 threshold/ratio/attack/release（attack ~10ms、
    release 雙段 program-dependent 都由 opto 模型自己決定）。跟前面那顆 1176
    （流程2）串接使用是經典人聲手法。"""

    params_changed = Signal(object)  # LA2AParams
    GUIDE_WIDGETS = {"peak_reduction": "_pr_knob", "gain_db": "_gain_knob", "mode": "_mode"}

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("la2aPanel", "🅰 LA-2A 光學壓縮器", parent=parent)
        self._add_bypass("LA-2A")  # 統一開關
        body = self.body

        # ── 左：控制區（Peak Reduction / Gain 大旋鈕 + Compress/Limit 切換） ──
        controls = _plugin_zone("controls")
        controls_col = QVBoxLayout(controls)
        controls_col.setContentsMargins(*PLUGIN_ZONE_MARGINS)
        controls_col.setSpacing(8)

        knobs_row = QHBoxLayout()
        knobs_row.setSpacing(18)
        knobs_row.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self._pr_knob = _Knob1176(
            "PEAK REDUCTION", (0.0, 100.0), DEFAULT_LA2A_PEAK_REDUCTION * 100.0, "", large=True
        )
        self._pr_knob.value_changed.connect(lambda _v: self._emit_params())
        self._gain_knob = _Knob1176("GAIN", LA2A_GAIN_RANGE_DB, DEFAULT_LA2A_GAIN_DB, "dB", large=True)
        self._gain_knob.value_changed.connect(lambda _v: self._emit_params())
        knobs_row.addWidget(self._pr_knob)
        knobs_row.addWidget(self._gain_knob)
        controls_col.addLayout(knobs_row)

        controls_col.addWidget(widgets.divider())

        self._mode = _LA2AModeSelector()
        self._mode.mode_changed.connect(lambda _m: self._emit_params())
        controls_col.addWidget(self._mode)
        controls_col.addStretch()

        body.addWidget(controls, 3)

        # ── 右：即時回饋（增益衰減 / 輸出電平 兩支等高等寬縱向 meter） ──
        meter_zone = _plugin_zone("feedback")
        meter_col = QVBoxLayout(meter_zone)
        meter_col.setContentsMargins(*PLUGIN_ZONE_MARGINS)
        meter_col.setSpacing(8)

        meters_row = QHBoxLayout()
        meters_row.setSpacing(24)
        meters_row.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self._reduction_meter = _LA2AMeter("reduction")
        self._level_meter = _LA2AMeter("level")
        self._reduction_value = QLabel("0.0 dB")
        self._level_value = QLabel("-∞ dB")
        # 讀數標籤固定寬度（＝最寬可能的讀數），欄寬才不會隨數字變、讓兩支 meter 左右抖
        # （跟 `_DeEsserPanel` 同一招，見 CLAUDE.md「重要的坑」第 23 點）。
        readout_font = QFont(self.font())
        readout_font.setPixelSize(theme.fs(14))
        readout_w = max(
            QFontMetrics(readout_font).horizontalAdvance(text)
            for text in ("-60.0 dB", "-24.0 dB", "-∞ dB", "0.0 dB")
        ) + 8
        for cap_text, meter, value_label in (
            ("增益衰減", self._reduction_meter, self._reduction_value),
            ("輸出電平", self._level_meter, self._level_value),
        ):
            mcol = QVBoxLayout()
            mcol.setSpacing(6)
            cap = QLabel(cap_text)
            cap.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            cap.setStyleSheet(
                f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(14)}px; font-weight: bold; background: transparent;"
            )
            value_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            value_label.setFixedWidth(readout_w)
            value_label.setStyleSheet(
                f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px; background: transparent;"
            )
            mcol.addWidget(cap)
            # stretch=1 讓 meter 縱向填滿；只指定水平置中（欄比 meter 寬時 meter 在正中間）
            mcol.addWidget(meter, 1, Qt.AlignmentFlag.AlignHCenter)
            mcol.addWidget(value_label)
            meters_row.addLayout(mcol)
        meter_col.addLayout(meters_row, 1)

        body.addWidget(meter_zone, 2)
        self._keep_controls_width(controls, meter_zone)

    def _current_params(self) -> LA2AParams:
        return LA2AParams(
            enabled=self.is_enabled(),
            peak_reduction=self._pr_knob.value() / 100.0,
            gain_db=self._gain_knob.value(),
            mode=self._mode.current_mode(),
        )

    def current_params(self) -> LA2AParams:
        """`_current_params()` 的公開版本，給存檔與 `Step2Workspace._refresh_active_effects()` 用。"""
        return self._current_params()

    def apply_saved_params(self, params: LA2AParams) -> None:
        """套用一組存檔讀回來的參數（靜默設值→統一 emit 一次，跟 `reset()` 同模式）。
        `peak_reduction` 內部是 0~1、旋鈕是 0~100，這裡負責換算。不動面板展開/收合。"""
        self._set_enabled_silent(bool(params.enabled))
        self._pr_knob.set_value_silent(params.peak_reduction * 100.0)
        self._gain_knob.set_value_silent(params.gain_db)
        self._mode.set_mode_silent(params.mode)
        self.reset_meters()
        self._emit_params()

    def _emit_params(self) -> None:
        self.params_changed.emit(self._current_params())

    def update_meters(self, reduction_db: float, output_level_db: float) -> None:
        """由 `Step2Workspace._on_meter_tick()` 輪詢餵入（~16ms 一次）—— 兩個值都是 `LA2A`
        真實 DSP 算出來的，取「聲音已經出來」的那些 block 的峰值
        （`PlaybackEngine.drain_audible_meters()`），跟耳朵聽到的同步，不是 mock。"""
        self._reduction_meter.set_db(reduction_db)
        self._level_meter.set_db(output_level_db)
        self._reduction_value.setText(f"-{reduction_db:.1f} dB" if reduction_db >= 0.1 else "0.0 dB")
        self._level_value.setText(
            f"{output_level_db:.1f} dB" if output_level_db > _LA2A_LEVEL_MIN_DB else "-∞ dB"
        )

    def reset_meters(self) -> None:
        """播放停止時呼叫，兩支 meter 立刻歸零、讀數清空。"""
        self._reduction_meter.reset()
        self._level_meter.reset()
        self._reduction_value.setText("0.0 dB")
        self._level_value.setText("-∞ dB")

    def reset(self) -> None:
        """全部歸回預設值（電源開啟、Peak Reduction／Gain 回預設、模式＝Compress）
        並發一次訊號。"""
        self._set_enabled_silent(True)
        self._pr_knob.set_value_silent(DEFAULT_LA2A_PEAK_REDUCTION * 100.0)
        self._gain_knob.set_value_silent(DEFAULT_LA2A_GAIN_DB)
        self._mode.set_mode_silent(DEFAULT_LA2A_MODE)
        self.reset_meters()
        self._emit_params()


# ═══════════════════════════════════════════════════════════════════════
# Reverb 混響（流程4）UI —— 純 theme.py 扁平「插件面板」風格
# ═══════════════════════════════════════════════════════════════════════


class _ReverbTypeSelector(QWidget):
    """「空間類型」：PLATE／ROOM／HALL 三選一，各附一句短說明。跟 `_LA2AModeSelector`
    同一套 radio 樣式（選項由上往下排，說明文字比較長，橫排會擠）。"""

    type_changed = Signal(str)  # "plate" | "room" | "hall"

    _HINTS = {
        "plate": "明亮細緻、沒有房間感，人聲最經典的混響",
        "room": "短而自然，像在小房間裡唱",
        "hall": "長而寬廣，音樂廳般的空間感",
    }

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(10)

        title = QLabel("空間類型")
        title.setStyleSheet(
            f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(14)}px; font-weight: bold; background: transparent;"
        )
        col.addWidget(title)

        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[str, QRadioButton] = {}
        for key in REVERB_TYPES:
            opt_col = QVBoxLayout()
            opt_col.setSpacing(2)
            radio = QRadioButton(REVERB_TYPE_LABELS[key])
            radio.setCursor(Qt.CursorShape.PointingHandCursor)
            radio.setStyleSheet(_LA2AModeSelector._radio_style())
            self._buttons[key] = radio
            self._group.addButton(radio)
            hint_label = QLabel(self._HINTS[key])
            hint_label.setStyleSheet(
                f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px; background: transparent;"
            )
            hint_label.setContentsMargins(22, 0, 0, 0)
            opt_col.addWidget(radio)
            opt_col.addWidget(hint_label)
            col.addLayout(opt_col)
        col.addStretch()

        for key, radio in self._buttons.items():
            radio.toggled.connect(lambda checked, k=key: self._on_toggled(k, checked))
        self._buttons[DEFAULT_REVERB_TYPE].setChecked(True)

    def _on_toggled(self, key: str, checked: bool) -> None:
        if checked:
            self.type_changed.emit(key)

    def current_type(self) -> str:
        for key, radio in self._buttons.items():
            if radio.isChecked():
                return key
        return DEFAULT_REVERB_TYPE

    def set_type_silent(self, reverb_type: str) -> None:
        if reverb_type not in self._buttons:
            return
        for k, radio in self._buttons.items():
            radio.blockSignals(True)
            radio.setChecked(k == reverb_type)
            radio.blockSignals(False)

    def reset(self) -> None:
        self.set_type_silent(DEFAULT_REVERB_TYPE)


class _ReverbPanel(_PluginPanel):
    """人聲軌卡片下方的 Reverb 控制面板（流程4，只套用在人聲軌）。**純 theme.py 扁平風格**，
    給學員的介面刻意只有三個控制（使用者指定）：空間類型（PLATE／ROOM／HALL）、混響量
    旋鈕、Pre-delay 旋鈕——沒有重置鈕／meter（旋鈕雙擊可歸回預設，混響量 0 就是沒有效果）。
    2026-10-20 使用者要求「所有插件統一新增開關(bypass)」，標題列多了統一開關（旁通時混響
    回送在一個 block 內淡出、清掉殘響尾巴）。

    實際的運作模式不是「串在人聲訊號鏈裡」，而是**旁通軌道（send/return）**：人聲分出
    一條 send，經 Pre-delay 與混響處理後再混回人聲，乾訊號不經過混響器；見
    `ui/effects.py` 的 `Reverb`。混響量＝混回人聲的多寡，Pre-delay＝送進混響之前先延遲幾 ms。

    展開/收合由 `MixPage` 右上角 `_StageTabs` 的「Reverb」分頁控制（跟其他效果器面板同一
    套模式），收合面板不影響混響是否生效。**預設混響量 0**（aux send 預設不送，學員自己
    轉旋鈕才「加上」混響）。"""

    params_changed = Signal(object)  # ReverbParams
    GUIDE_WIDGETS = {"reverb_type": "_type", "amount": "_amount_knob", "pre_delay_ms": "_pre_delay_knob"}

    def __init__(self, parent: QWidget | None = None) -> None:
        # 使用者指定 Reverb 沒有重置鈕；開關是 2026-10-20 統一加上的。
        super().__init__("reverbPanel", "🌊 Reverb 混響", with_reset=False, parent=parent)
        self._add_bypass("Reverb")
        body = self.body

        # ── 左：空間類型 ──
        type_zone = _plugin_zone("controls")
        type_col = QVBoxLayout(type_zone)
        type_col.setContentsMargins(*PLUGIN_ZONE_MARGINS)
        self._type = _ReverbTypeSelector()
        self._type.type_changed.connect(lambda _t: self._emit_params())
        type_col.addWidget(self._type)
        body.addWidget(type_zone, 3)

        # ── 右：混響量／Pre-delay 兩顆大旋鈕 ──
        knob_zone = _plugin_zone("controls")
        knob_col = QVBoxLayout(knob_zone)
        knob_col.setContentsMargins(*PLUGIN_ZONE_MARGINS)
        knobs_row = QHBoxLayout()
        knobs_row.setSpacing(18)
        knobs_row.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self._amount_knob = _Knob1176(
            "AMOUNT", (0.0, 100.0), DEFAULT_REVERB_AMOUNT * 100.0, "", large=True
        )
        self._amount_knob.setToolTip("混響量：混回人聲的殘響多寡（拖曳調整，雙擊歸零）")
        self._amount_knob.value_changed.connect(lambda _v: self._emit_params())
        self._pre_delay_knob = _Knob1176(
            "PRE-DELAY", REVERB_PRE_DELAY_RANGE_MS, DEFAULT_REVERB_PRE_DELAY_MS, "ms_int", large=True
        )
        self._pre_delay_knob.setToolTip(
            "Pre-delay：人聲出來之後，殘響晚幾毫秒才跟上（拖曳調整，雙擊歸回預設值）"
        )
        self._pre_delay_knob.value_changed.connect(lambda _v: self._emit_params())
        knobs_row.addWidget(self._amount_knob)
        knobs_row.addWidget(self._pre_delay_knob)
        knob_col.addStretch()
        knob_col.addLayout(knobs_row)
        knob_col.addStretch()
        body.addWidget(knob_zone, 2)

    def _current_params(self) -> ReverbParams:
        return ReverbParams(
            enabled=self.is_enabled(),
            reverb_type=self._type.current_type(),
            amount=self._amount_knob.value() / 100.0,
            pre_delay_ms=self._pre_delay_knob.value(),
        )

    def current_params(self) -> ReverbParams:
        """`_current_params()` 的公開版本，給存檔與 `Step2Workspace._refresh_active_effects()` 用。"""
        return self._current_params()

    def apply_saved_params(self, params: ReverbParams) -> None:
        """套用一組存檔讀回來的參數（靜默設值→統一 emit 一次，跟 `reset()` 同模式）。
        `amount` 內部是 0~1、旋鈕是 0~100，這裡負責換算。不動面板展開/收合。"""
        self._set_enabled_silent(bool(params.enabled))
        self._type.set_type_silent(params.reverb_type)
        self._amount_knob.set_value_silent(params.amount * 100.0)
        self._pre_delay_knob.set_value_silent(params.pre_delay_ms)
        self._emit_params()

    def _emit_params(self) -> None:
        self.params_changed.emit(self._current_params())

    def reset(self) -> None:
        """全部歸回預設值（PLATE、混響量 0、Pre-delay 20ms、開關打開）並發一次訊號。"""
        self._set_enabled_silent(True)
        self._type.set_type_silent(DEFAULT_REVERB_TYPE)
        self._amount_knob.set_value_silent(DEFAULT_REVERB_AMOUNT * 100.0)
        self._pre_delay_knob.set_value_silent(DEFAULT_REVERB_PRE_DELAY_MS)
        self._emit_params()


# ── Saturation 飽和面板（2026-10-24，預設在 Reverb 之後） ────────────────────
_SAT_CURVE_GAIN_RANGE_DB = (-2.0, 8.0)
_SAT_CURVE_GRID_GAINS_DB = (0, 3, 6)
# 字放大時跟 EQ 曲線一樣多留。2026-11-03 使用者要求拿掉圖上的 TUBE／TAPE 範圍（淡色塊＋標籤），上方不用再留標籤的位置
_SAT_CURVE_MARGIN = (30 + 2 * theme.FONT_OFFSET, 12 + theme.FONT_OFFSET, 8, 18 + 2 * theme.FONT_OFFSET)
_SAT_CURVE_POINTS = 480


def _band_text(band: tuple[float, float]) -> str:
    return f"{_format_hz_label(band[0])}–{_format_hz_label(band[1])}Hz"


class _SaturationCurveView(QFrame):
    """飽和面板右邊的頻率響應圖（不能拖，只顯示）：兩顆旋鈕合起來的「小訊號提升量」曲線
    （`saturation_response_db()`）。大聲的地方會被飽和壓圓、實際提升得比曲線少——曲線是讓學員看「哪一段被加強」。
    以前還畫兩個頻段的範圍（TUBE 紫／TAPE 綠淡色塊＋標籤），2026-11-03 使用者要求拿掉；頻段寫在旋鈕下面。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("saturationCurve")
        self.setStyleSheet(
            f"#saturationCurve {{ background-color: {theme.BG_MAIN}; border: 1px solid {theme.BORDER}; "
            f"border-radius: 10px; }}"
        )
        self.setMinimumHeight(160)
        self._params = SaturationParams()
        self._sample_rate = DEFAULT_SAMPLE_RATE

    def set_params(self, params: SaturationParams, sample_rate: int | None = None) -> None:
        self._params = params
        if sample_rate is not None:
            self._sample_rate = sample_rate
        self.update()

    def _plot_rect(self) -> QRectF:
        left, top, right, bottom = _SAT_CURVE_MARGIN
        return QRectF(left, top, max(self.width() - left - right, 1), max(self.height() - top - bottom, 1))

    def _freq_to_x(self, freq_hz: float, rect: QRectF) -> float:
        freq_hz = max(_CURVE_FREQ_MIN_HZ, min(_CURVE_FREQ_MAX_HZ, freq_hz))
        t = math.log10(freq_hz / _CURVE_FREQ_MIN_HZ) / math.log10(_CURVE_FREQ_MAX_HZ / _CURVE_FREQ_MIN_HZ)
        return rect.left() + t * rect.width()

    def _gain_to_y(self, gain_db: float, rect: QRectF) -> float:
        lo, hi = _SAT_CURVE_GAIN_RANGE_DB
        t = (gain_db - lo) / (hi - lo)
        return rect.bottom() - max(0.0, min(1.0, t)) * rect.height()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self._plot_rect()
        font = painter.font()
        font.setPixelSize(theme.fs(14))
        painter.setFont(font)
        metrics = QFontMetrics(font)

        painter.setPen(QPen(QColor(theme.BORDER), 1))
        for db in _SAT_CURVE_GRID_GAINS_DB:
            y = self._gain_to_y(db, rect)
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            painter.setPen(QPen(QColor(theme.TEXT_MUTED)))
            painter.drawText(QPointF(2, y + 5), f"{db:+d}" if db else "0")
            painter.setPen(QPen(QColor(theme.BORDER), 1))
        last_right = -1e9
        for f in _CURVE_GRID_FREQS_HZ:
            x = self._freq_to_x(f, rect)
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            label = _format_hz_label(f)
            label_w = metrics.horizontalAdvance(label)
            tx = min(x - 8, self.width() - 2 - label_w)
            if tx >= last_right + 4:
                painter.setPen(QPen(QColor(theme.TEXT_MUTED)))
                painter.drawText(QPointF(tx, rect.bottom() + 15 + theme.FONT_OFFSET), label)
                last_right = tx + label_w
            painter.setPen(QPen(QColor(theme.BORDER), 1))
        zero_y = self._gain_to_y(0.0, rect)
        painter.setPen(QPen(QColor(theme.BORDER_ACCENT), 1))
        painter.drawLine(QPointF(rect.left(), zero_y), QPointF(rect.right(), zero_y))

        if not self._params.enabled:
            painter.setOpacity(_BYPASSED_CURVE_OPACITY)
        # 2026-11-04 美化（使用者：「提升後高頻的曲線不平滑」）：抗混疊濾波器的起伏從 0.1 降到 0.01dB（`effects`），
        # 點數加倍，線用圓角接頭、底下墊一層淡淡的光暈，填色由上往下變淡
        freqs = np.geomspace(_CURVE_FREQ_MIN_HZ, _CURVE_FREQ_MAX_HZ, _SAT_CURVE_POINTS)
        shown = replace(self._params, enabled=True)  # 旁通時照樣畫（畫淡）
        gains = saturation_response_db(shown, self._sample_rate, freqs)
        points = [QPointF(self._freq_to_x(f, rect), self._gain_to_y(g, rect)) for f, g in zip(freqs, gains)]
        top_y = min(p.y() for p in points)
        grad = QLinearGradient(0, top_y, 0, zero_y)
        top_color, bottom_color = QColor(theme.ACCENT), QColor(theme.ACCENT)
        top_color.setAlpha(80)
        bottom_color.setAlpha(8)
        grad.setColorAt(0.0, top_color)
        grad.setColorAt(1.0, bottom_color)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(grad)
        painter.drawPolygon(QPolygonF(points + [QPointF(rect.right(), zero_y), QPointF(rect.left(), zero_y)]))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        glow = QColor(theme.ACCENT)
        glow.setAlpha(60)
        for width, color in ((6.0, glow), (2.2, QColor(theme.ACCENT))):
            pen = QPen(color, width)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.drawPolyline(QPolygonF(points))


class _SaturationPanel(_PluginPanel):
    """人聲軌卡片下方的 Saturation 飽和面板（2026-10-24，只套用在人聲軌、預設在 Reverb 之後）。
    使用者指定**兩顆旋鈕**：TUBE＝中頻 1~10kHz 的管式飽和提升、TAPE＝高頻 10~20kHz 的磁帶飽和提升
    （DSP 見 `ui/effects.py` 的 `Saturator`）。左邊是大旋鈕（0~100，雙擊歸零）＋頻段說明，右邊是
    頻率響應圖（`_SaturationCurveView`）。預設都是 0＝沒有效果（跟 Reverb 混響量一樣，學員自己
    轉才「加上」）。照插件面板統一規格：標題列有「重置」＋統一開關。

    2026-11-04 加第三顆 **LOW**（人聲低中頻飽和，使用者給的 SPEC.md）。2026-11-10 使用者：「飽和插件不要給使用者
    低頻細部調整的選項，先將該旋鈕移到中頻的左邊」→ 只有一顆旋鈕（＝文件的 Amount），排在 TUBE 左邊；頻段、飽和曲線、
    Drive、高通、電平無關驅動這些都用 `SaturationParams` 的預設值（100–300Hz 固定、Tape、6dB、80Hz、電平無關），
    不存檔、也不從存檔讀（以前試做時存進去的 low_* 欄位一律忽略）。"""

    params_changed = Signal(object)  # SaturationParams
    GUIDE_WIDGETS = {"tube": "_tube_knob", "tape": "_tape_knob", "low": "_low_knob"}
    SAVED_FIELDS = ("tube", "tape", "enabled", "low")  # 存檔只存學員看得到、調得到的

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("saturationPanel", "🔥 Saturation 飽和", with_reset=True, parent=parent)
        self._add_bypass("飽和")

        # ── 左：LOW／TUBE／TAPE 三顆大旋鈕（低頻 → 高頻） ──
        knob_zone = _plugin_zone("controls")
        knob_col = QVBoxLayout(knob_zone)
        knob_col.setContentsMargins(*PLUGIN_ZONE_MARGINS)
        knobs_row = QHBoxLayout()
        knobs_row.setSpacing(14)
        knobs_row.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        defaults = SaturationParams()
        self._low_knob = self._knob_column(
            knobs_row, "LOW", DEFAULT_SATURATION_LOW, f"低頻 {_band_text(low_band(defaults))}", "厚度・飽滿",
            "LOW：人聲低中頻（厚度區）的飽和，讓人聲更飽滿溫暖；80Hz 以下和高頻保持乾淨，"
            "大聲小聲飽和程度一樣（貼唱的段落接得起來）。拖曳調整，雙擊歸零",
        )
        self._tube_knob = self._knob_column(
            knobs_row, "TUBE", DEFAULT_SATURATION_TUBE, f"中頻 {_band_text(SATURATION_TUBE_BAND_HZ)}", "管式・溫暖",
            "TUBE：中頻 1~10kHz 的管式飽和提升（偶次諧波，溫暖、比較甜）。拖曳調整，雙擊歸零",
        )
        self._tape_knob = self._knob_column(
            knobs_row, "TAPE", DEFAULT_SATURATION_TAPE, f"高頻 {_band_text(SATURATION_TAPE_BAND_HZ)}", "磁帶・空氣感",
            "TAPE：高頻 10~20kHz 的磁帶飽和提升（柔和的壓縮感＋空氣感）。拖曳調整，雙擊歸零",
        )
        knob_col.addStretch()
        knob_col.addLayout(knobs_row)
        knob_col.addStretch()
        self.body.addWidget(knob_zone, 2)

        # ── 右：頻率響應圖 ──
        curve_zone = _plugin_zone("feedback")
        curve_col = QVBoxLayout(curve_zone)
        curve_col.setContentsMargins(*PLUGIN_ZONE_MARGINS)
        self._curve = _SaturationCurveView()
        curve_col.addWidget(self._curve)
        self.body.addWidget(curve_zone, 3)

    def _knob_column(self, row: QHBoxLayout, label: str, default: float, band_text: str, character: str,
                     tooltip: str) -> "_Knob1176":
        col = QVBoxLayout()
        col.setSpacing(2)
        knob = _Knob1176(label, (0.0, 100.0), default * 100.0, "", large=True)
        knob.setToolTip(tooltip)
        knob.value_changed.connect(lambda _v: self._emit_params())
        col.addWidget(knob, alignment=Qt.AlignmentFlag.AlignHCenter)
        for text, color in ((band_text, theme.TEXT_SECONDARY), (character, theme.TEXT_MUTED)):
            caption = QLabel(text)
            caption.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            caption.setStyleSheet(f"color: {color}; font-size: {theme.fs(14)}px; background: transparent;")
            col.addWidget(caption)
        row.addLayout(col)
        return knob

    def set_sample_rate(self, sample_rate: int) -> None:
        self._curve.set_params(self._current_params(), sample_rate)

    def _current_params(self) -> SaturationParams:
        return SaturationParams(
            tube=self._tube_knob.value() / 100.0,
            tape=self._tape_knob.value() / 100.0,
            enabled=self.is_enabled(),
            low=self._low_knob.value() / 100.0,
        )

    def current_params(self) -> SaturationParams:
        """`_current_params()` 的公開版本，給存檔與「使用中」判斷（`_active_effects()`）用。"""
        return self._current_params()

    def saved_state(self) -> dict:
        """存進專案檔的欄位（`SAVED_FIELDS`）。"""
        params = self._current_params()
        return {name: getattr(params, name) for name in self.SAVED_FIELDS}

    def apply_saved_params(self, params: SaturationParams) -> None:
        """套用存檔讀回來的參數（0~1 → 旋鈕 0~100；靜默設值後統一 emit 一次）。不動展開/收合。
        只看旋鈕和開關，其他 low_* 欄位不管存檔寫了什麼都用預設值（學員改不到）。"""
        self._set_enabled_silent(bool(params.enabled))
        self._tube_knob.set_value_silent(params.tube * 100.0)
        self._tape_knob.set_value_silent(params.tape * 100.0)
        self._low_knob.set_value_silent(params.low * 100.0)
        self._emit_params()

    def _emit_params(self) -> None:
        params = self._current_params()
        self._curve.set_params(params)
        self.params_changed.emit(params)

    def reset(self) -> None:
        """三顆旋鈕歸零、開關打開。"""
        self._set_enabled_silent(True)
        self._low_knob.set_value_silent(DEFAULT_SATURATION_LOW * 100.0)
        self._tube_knob.set_value_silent(DEFAULT_SATURATION_TUBE * 100.0)
        self._tape_knob.set_value_silent(DEFAULT_SATURATION_TAPE * 100.0)
        self._emit_params()


# ── VST 插件面板（2026-10-20）──────────────────────────────────────────
VST_INFO_ZONE_WIDTH = 220      # 右邊資訊區（插件資訊＋開啟原廠介面）
VST_PARAM_NAME_WIDTH = 120     # 參數列：名稱
VST_PARAM_VALUE_WIDTH = 92     # 參數列：目前值（固定寬，數字變化不讓滑桿左右動）
VST_PARAM_BATCH = 60           # 參數很多的插件先建這麼多列，其他的按「顯示全部」才建
_VST_SLIDER_STEPS = 1000


class _NoWheelComboBox(QComboBox):
    """不吃滾輪的下拉選單（跟 `widgets.NoWheelSlider` 同理：捲動頁面時不要誤改參數）。"""

    def wheelEvent(self, event) -> None:  # noqa: N802 (Qt override)
        event.ignore()


class _VstParamRow(QWidget):
    """VST 的一個參數：名稱｜控制項｜目前值。控制項依參數型別：開關→核取方塊、少數幾個選項的
    文字選項→下拉選單、其他→滑桿（0~1 的 raw 值）。使用者改了直接寫進插件（pedalboard 的參數
    寫入可以跟 audio callback 的 `process()` 同時發生）；`refresh()` 把插件目前的值讀回來
    （原廠介面裡改的、還原存檔、重置之後）。"""

    def __init__(self, par, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._par = par
        self._updating = False
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)

        full_name = str(getattr(par, "name", "") or getattr(par, "python_name", ""))
        title = QLabel()
        title.setFixedWidth(VST_PARAM_NAME_WIDTH)
        title.setText(QFontMetrics(title.font()).elidedText(full_name, Qt.TextElideMode.ElideRight,
                                                            VST_PARAM_NAME_WIDTH))
        title.setToolTip(full_name)
        title.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(14)}px; background: transparent;")
        row.addWidget(title)

        self._choices: list[str] = []
        self._slider: QSlider | None = None
        self._check = None
        self._combo: QComboBox | None = None
        if bool(getattr(par, "is_boolean", False)):
            self._check = widgets.checkbox("")
            self._check.toggled.connect(self._on_check)
            row.addWidget(self._check, 1)
        else:
            steps = int(getattr(par, "num_steps", 0) or 0)
            if getattr(par, "type", float) is str and 2 <= steps <= 64:
                try:
                    self._choices = [str(v) for v in par.valid_values]
                except Exception:  # noqa: BLE001
                    self._choices = []
            if 2 <= len(self._choices) <= 64:
                self._combo = _NoWheelComboBox()
                self._combo.setStyleSheet(  # 參數列比較矮：內距縮小
                    widgets.combo_box([]).styleSheet()
                    .replace("padding: 8px 12px", "padding: 2px 8px").replace(f"font-size: {theme.fs(15)}px", f"font-size: {theme.fs(14)}px")
                )
                self._combo.addItems(self._choices)
                self._combo.currentIndexChanged.connect(self._on_combo)
                row.addWidget(self._combo, 1)
            else:
                self._slider = widgets.slider(0, _VST_SLIDER_STEPS, 0, wheel=False)
                self._slider.valueChanged.connect(self._on_slider)
                row.addWidget(self._slider, 1)

        self._value = QLabel()
        self._value.setFixedWidth(VST_PARAM_VALUE_WIDTH)
        self._value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._value.setStyleSheet(f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(14)}px; background: transparent;")
        row.addWidget(self._value)
        self.refresh()

    def _raw(self) -> float:
        try:
            return float(self._par.raw_value)
        except Exception:  # noqa: BLE001
            return 0.0

    def _write(self, raw: float) -> None:
        if self._updating:
            return
        try:
            self._par.raw_value = min(1.0, max(0.0, raw))
        except Exception:  # noqa: BLE001 - 插件拒絕就算了，下一次 refresh 會顯示真正的值
            pass
        self._refresh_text()

    def _on_slider(self, value: int) -> None:
        self._write(value / _VST_SLIDER_STEPS)

    def _on_check(self, checked: bool) -> None:
        self._write(1.0 if checked else 0.0)

    def _on_combo(self, index: int) -> None:
        n = len(self._choices)
        self._write(index / (n - 1) if n > 1 else 0.0)

    def _refresh_text(self) -> None:
        if self._combo is not None:
            return  # 下拉選單本身就顯示目前的選項，右邊不再重複（欄位寬度照留，各列才對齊）
        try:
            text = format_param_value(self._par)
        except Exception:  # noqa: BLE001
            text = "—"
        self._value.setText(QFontMetrics(self._value.font()).elidedText(
            text, Qt.TextElideMode.ElideRight, VST_PARAM_VALUE_WIDTH))
        self._value.setToolTip(text)

    def refresh(self) -> None:
        raw = self._raw()
        self._updating = True
        try:
            if self._slider is not None:
                v = int(round(raw * _VST_SLIDER_STEPS))
                if self._slider.value() != v:
                    self._slider.setValue(v)
            elif self._check is not None:
                if self._check.isChecked() != (raw >= 0.5):
                    self._check.setChecked(raw >= 0.5)
            elif self._combo is not None:
                i = int(round(raw * (len(self._choices) - 1)))
                if self._combo.currentIndex() != i:
                    self._combo.setCurrentIndex(i)
        finally:
            self._updating = False
        self._refresh_text()


class _VstPanel(_PluginPanel):
    """人聲軌卡片下方的 VST 插件面板（2026-10-20，使用者在「偵測VST插件」頁勾選加入）。照插件面板
    統一規格：標題列有「重置」（參數回到插件自己的預設值）＋統一開關；本體左邊是參數列表（插件
    回報的可自動化參數，框內捲動），右邊是插件資訊＋「開啟原廠介面」（插件自己的視窗，
    `Step2Workspace._open_vst_editor()`）＋「從混音移除」。

    參數直接寫進插件實體（不經過 dataclass）；開關由 `enabled_changed` 通知 `Step2Workspace`
    設定引擎裡的 `VstProcessor.enabled`。"""

    enabled_changed = Signal(str, bool)   # key, 開著嗎
    editor_requested = Signal(str)
    remove_requested = Signal(str)

    def __init__(self, key: str, info: VstInfo, plugin, parent: QWidget | None = None) -> None:
        name = info.name or info.plugin_name or "VST"
        short = name if len(name) <= 28 else name[:27] + "…"
        super().__init__(f"vstPanel_{key.replace(':', '_')}", f"🔌 {short}",
                         with_reset=True, parent=parent)
        self.key = key
        self.info = info
        self.plugin = plugin
        self._add_bypass(name)

        # ── 左：參數列表（框內捲動） ──
        params_zone = _plugin_zone("controls")
        zone_layout = QVBoxLayout(params_zone)
        zone_layout.setContentsMargins(4, 4, 2, 4)
        zone_layout.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet(f"QScrollArea {{ background: transparent; border: none; }}{_THIN_SCROLLBAR_QSS}")
        inner = widgets.styled_frame(f"background-color: {theme.BG_MAIN}; border: none;")
        self._params_layout = QVBoxLayout(inner)
        self._params_layout.setContentsMargins(8, 6, 8, 6)
        self._params_layout.setSpacing(6)
        scroll.setWidget(inner)
        zone_layout.addWidget(scroll)
        self.body.addWidget(params_zone, 1)

        self._rows: list[_VstParamRow] = []
        try:
            self._params = plugin_parameters(plugin)
        except Exception:  # noqa: BLE001
            self._params = []
        self._more_btn: QPushButton | None = None
        if not self._params:
            empty = QLabel("這個插件沒有可以在這裡調整的參數，\n請用右邊的「開啟原廠介面」調整。")
            empty.setWordWrap(True)
            empty.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px; background: transparent;")
            self._params_layout.addWidget(empty)
        self._build_rows(VST_PARAM_BATCH)
        self._params_layout.addStretch()

        # ── 右：插件資訊＋原廠介面 ──
        info_zone = _plugin_zone("feedback")
        info_zone.setFixedWidth(VST_INFO_ZONE_WIDTH)
        info_col = QVBoxLayout(info_zone)
        info_col.setContentsMargins(*PLUGIN_ZONE_MARGINS)
        info_col.setSpacing(4)
        title = QLabel(name)
        title.setWordWrap(True)
        title.setStyleSheet(f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(14)}px; font-weight: bold; background: transparent;")
        info_col.addWidget(title)
        meta_lines = [info.vendor or "未知廠商", f"VST3{(' · v' + info.version) if info.version else ''}"]
        meta = QLabel("\n".join(meta_lines))
        meta.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(14)}px; background: transparent;")
        info_col.addWidget(meta)
        self._latency_label = QLabel()
        self._latency_label.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px; background: transparent;")
        info_col.addWidget(self._latency_label)
        self._error_label = QLabel()
        self._error_label.setWordWrap(True)
        self._error_label.setStyleSheet(f"color: {theme.DANGER_TEXT}; font-size: {theme.fs(14)}px; background: transparent;")
        self._error_label.setVisible(False)
        info_col.addWidget(self._error_label)
        info_col.addStretch()
        self._editor_btn = widgets.outline_button(theme.button_text("🪟", "開啟原廠介面"))
        self._editor_btn.setToolTip("用插件自己的視窗調整（關掉視窗後這裡的參數會跟著更新）")
        self._editor_btn.clicked.connect(lambda: self.editor_requested.emit(self.key))
        info_col.addWidget(self._editor_btn)
        remove_btn = widgets.link_label("從混音移除")
        remove_btn.clicked.connect(lambda: self.remove_requested.emit(self.key))
        info_col.addWidget(remove_btn, alignment=Qt.AlignmentFlag.AlignHCenter)
        self.body.addWidget(info_zone)
        self.set_latency(info.latency_samples, DEFAULT_SAMPLE_RATE)

    def _build_rows(self, limit: int) -> None:
        start = len(self._rows)
        end = min(len(self._params), max(limit, start))
        if self._more_btn is not None:
            self._params_layout.removeWidget(self._more_btn)
            self._more_btn.deleteLater()
            self._more_btn = None
        insert_at = self._params_layout.count() - (1 if start else 0)  # 第二次之後要插在 stretch 前面
        for i in range(start, end):
            row = _VstParamRow(self._params[i][1])
            self._rows.append(row)
            self._params_layout.insertWidget(insert_at, row)
            insert_at += 1
        if end < len(self._params):
            self._more_btn = widgets.link_label(f"顯示全部 {len(self._params)} 個參數")
            self._more_btn.clicked.connect(lambda: self._build_rows(len(self._params)))
            self._params_layout.insertWidget(insert_at, self._more_btn, alignment=Qt.AlignmentFlag.AlignLeft)

    def set_latency(self, samples: int, sample_rate: int) -> None:
        if samples > 0:
            # 引擎有延遲補償（伴奏跟著延後同樣的時間），這裡只是告訴學員這個插件有延遲
            self._latency_label.setText(f"延遲 {samples / max(1, sample_rate) * 1000:.1f} ms\n（伴奏已自動對齊）")
            self._latency_label.setToolTip(
                "這個插件處理需要一點時間（插件回報的延遲）。MixMentor 會把其他音軌延後同樣的時間，"
                "所以人聲跟伴奏還是對齊的。"
            )
            self._latency_label.setVisible(True)
        else:
            self._latency_label.setVisible(False)

    def set_error(self, message: str) -> None:
        self._error_label.setText(f"⚠ {message}" if message else "")
        self._error_label.setVisible(bool(message))

    def set_editor_available(self, available: bool, open_here: bool = False) -> None:
        """同一時間只能開一個原廠介面：開著的時候別的面板的按鈕停用，開著的那個面板的按鈕變成「關閉」。"""
        if open_here:
            self._editor_btn.setEnabled(True)
            self._editor_btn.setText(theme.button_text("🪟", "關閉原廠介面"))
            self._editor_btn.setToolTip("關掉插件自己的視窗（也可以按那個視窗右上角的 ✕）")
            return
        self._editor_btn.setEnabled(available)
        self._editor_btn.setText(theme.button_text("🪟", "開啟原廠介面"))
        self._editor_btn.setToolTip("用插件自己的視窗調整（關掉視窗後這裡的參數會跟著更新）")

    def refresh_from_plugin(self) -> None:
        for row in self._rows:
            row.refresh()

    def _emit_params(self) -> None:
        self.enabled_changed.emit(self.key, self.is_enabled())

    def set_enabled_silent(self, on: bool) -> None:
        self._set_enabled_silent(on)

    def reset(self) -> None:
        """參數回到插件自己的預設值、開關打開。"""
        reset_parameters(self.plugin)
        self.refresh_from_plugin()
        self._set_enabled_silent(True)
        self._emit_params()


class _TrackLane(QWidget):
    """音軌右側區塊：畫真實波形，可左右拖曳調整時間偏移。可拖曳範圍跟顯示範圍是
    同一件事：`set_timeline()` 設定的 `[timeline_start, timeline_start+span]`，
    兩軌永遠共用同一組數字（見 `Step2Workspace.load_tracks`），offset可以是負值。"""

    offset_changed = Signal(float)

    def __init__(self, color: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = color
        self._audio: LoadedAudio | None = None
        self._offset_sec = 0.0
        self._timeline_start = 0.0
        self._display_seconds = 60.0
        self._playhead_sec: float | None = None
        self._drag_start_x: float | None = None
        self._drag_start_offset = 0.0
        # 靜態圖層快取（背景＋波形＋時間0參考線）：播放頭每 16ms 動一次，重畫時只貼這張圖再畫
        # 一條線。抗鋸齒填滿幾百點的波形多邊形一次要 ~2.6ms，而且是在持有 GIL 的 Python
        # paintEvent 裡——60fps 重畫兩軌會一直跟 audio callback 搶 GIL。只有音訊／偏移／時間軸／
        # 尺寸變了才重畫這張圖。
        self._layer_cache: tuple | None = None

        self.setMinimumHeight(72)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        # 2026-11-30（混音實戰教學 §3.1，使用者選的）：滑鼠拖 1 像素差 0.2～0.3 秒對不準 → 點一下選取這一軌
        # （拿到鍵盤焦點、畫外框），← → 每次 10 毫秒、按住 Shift 每次 0.1 秒；Esc 取消選取
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip("拖曳可調整這一軌的時間偏移，用來對齊另一軌；\n"
                        "點一下選取後按 ← → 微調（每次 10 毫秒，按住 Shift 每次 0.1 秒）")

    def set_audio(self, audio: LoadedAudio | None) -> None:
        self._audio = audio
        self._layer_cache = None  # 快取 key 用 id()，舊物件被回收後位址可能被新物件重用，換音訊一律重畫
        self.update()

    def set_offset(self, offset_sec: float) -> None:
        self._offset_sec = offset_sec
        self.update()

    def get_offset(self) -> float:
        return self._offset_sec

    def set_timeline(self, start_sec: float, span_sec: float) -> None:
        self._timeline_start = start_sec
        self._display_seconds = max(span_sec, 0.001)
        self.update()

    def set_playhead(self, sec: float | None) -> None:
        """播放中每 ~16ms 呼叫一次：只重畫舊、新播放頭附近的窄條（波形本身有快取）。"""
        old = self._playhead_sec
        if sec == old:
            return
        self._playhead_sec = sec
        if old is None or sec is None or self._pixels_per_second() <= 0:
            self.update()
            return
        h = self.height()
        for s in (old, sec):
            x = int(self._time_to_x(s))
            self.update(QRect(x - 3, 0, 7, h))

    def _pixels_per_second(self) -> float:
        return self.width() / self._display_seconds if self._display_seconds else 0.0

    def _static_layer(self) -> QPixmap:
        """背景＋波形＋時間0參考線（不含播放頭），依「會影響畫面的參數」快取成一張圖。"""
        extra = (id(self._audio), self._offset_sec, self._timeline_start, self._display_seconds)
        return _cached_layer(self, "_layer_cache", self._draw_static, extra)

    def _draw_static(self, painter: QPainter) -> None:
        w, h = self.width(), self.height()
        painter.fillRect(self.rect(), QColor(theme.PANEL_ELEVATED))
        pps = self._pixels_per_second()
        if self._audio is not None and len(self._audio.envelope) > 1 and pps > 0:
            env = self._audio.envelope
            n = len(env)
            x0 = self._time_to_x(self._offset_sec)
            lane_w = self._audio.duration_sec * pps
            mid = h / 2
            amp = max(mid - 6, 1)
            top_points = [
                QPointF(x0 + i / (n - 1) * lane_w, mid - amp * float(v)) for i, v in enumerate(env)
            ]
            bottom_points = [
                QPointF(x0 + i / (n - 1) * lane_w, mid + amp * float(v))
                for i, v in reversed(list(enumerate(env)))
            ]
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(self._color))
            painter.drawPolygon(QPolygonF(top_points + bottom_points))

        # 全域時間0的參考線，讓使用者看得出目前offset是提早還是延後
        zero_x = self._time_to_x(0.0)
        if pps > 0 and 0 <= zero_x <= w:
            painter.setPen(QPen(QColor(theme.BORDER_ACCENT), 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(zero_x, 0), QPointF(zero_x, h))

    def _time_to_x(self, seconds: float) -> float:
        return (seconds - self._timeline_start) * self._pixels_per_second()

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_x = event.position().x()
            self._drag_start_offset = self._offset_sec
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if self._drag_start_x is None:
            return
        pps = self._pixels_per_second()
        if pps <= 0:
            return
        dx = event.position().x() - self._drag_start_x
        dt = dx / pps
        timeline_end = self._timeline_start + self._display_seconds
        new_offset = max(self._timeline_start, min(timeline_end, self._drag_start_offset + dt))
        if new_offset != self._offset_sec:
            self._offset_sec = new_offset
            self.update()
            self.offset_changed.emit(new_offset)
        QToolTip.showText(event.globalPosition().toPoint(), f"偏移 {new_offset:+.2f}s", self)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._drag_start_x = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    # ── 鍵盤微調（2026-11-30） ──

    def is_selected(self) -> bool:
        return self.hasFocus()

    def nudge(self, step_sec: float) -> bool:
        """偏移移動 `step_sec` 秒（範圍跟拖曳一樣），有動就發 `offset_changed`。回傳有沒有動。"""
        timeline_end = self._timeline_start + self._display_seconds
        new_offset = round(max(self._timeline_start, min(timeline_end, self._offset_sec + step_sec)), 6)
        if new_offset == self._offset_sec:
            return False
        self._offset_sec = new_offset
        self.update()
        self.offset_changed.emit(new_offset)
        return True

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        key = event.key()
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            step = NUDGE_COARSE_SEC if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else NUDGE_FINE_SEC
            self.nudge(step if key == Qt.Key.Key_Right else -step)
            QToolTip.showText(self.mapToGlobal(QPoint(12, 6)), f"偏移 {self._offset_sec:+.2f}s", self)
            event.accept()
            return
        if key == Qt.Key.Key_Escape and self.hasFocus():
            self.clearFocus()
            event.accept()
            return
        super().keyPressEvent(event)  # 其他鍵（↑ ↓ 等）交給外層（捲動區照常捲）

    def focusInEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().focusOutEvent(event)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self._static_layer())  # 只會貼到這次要重畫的區域（播放頭附近的窄條）
        if self._playhead_sec is not None and self._pixels_per_second() > 0:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            x = self._time_to_x(self._playhead_sec)
            painter.setPen(QPen(QColor(theme.TEXT_PRIMARY), 2))
            painter.drawLine(QPointF(x, 0), QPointF(x, self.height()))
        if self.hasFocus():  # 選取中：薄荷綠外框（← → 可以微調）
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            pen = QPen(QColor(theme.ACCENT2), 2)
            pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(1, 1, self.width() - 2, self.height() - 2))


class _TimeRuler(QWidget):
    """track lane上方共用的時間刻度尺，跟lane共用同一個timeline座標系讓兩者對齊。
    點擊（或按住拖曳）可以把播放位置移到點到的時間點，比照真實DAW點時間軸來調整
    播放起始位置的習慣操作。"""

    seek_requested = Signal(float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._timeline_start = 0.0
        self._display_seconds = 60.0
        self.setFixedHeight(22)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("點擊（或按住拖曳）可以把播放位置移到這裡")

    def set_timeline(self, start_sec: float, span_sec: float) -> None:
        self._timeline_start = start_sec
        self._display_seconds = max(span_sec, 0.001)
        self.update()

    def _x_to_time(self, x: float) -> float:
        pps = self.width() / self._display_seconds if self._display_seconds else 0.0
        if pps <= 0:
            return self._timeline_start
        return self._timeline_start + x / pps

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if event.button() == Qt.MouseButton.LeftButton:
            self.seek_requested.emit(self._x_to_time(event.position().x()))

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.seek_requested.emit(self._x_to_time(event.position().x()))

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        pps = w / self._display_seconds if self._display_seconds else 0.0
        if pps <= 0:
            return

        timeline_end = self._timeline_start + self._display_seconds
        step = _pick_tick_step(self._display_seconds)
        painter.setPen(QColor(theme.TEXT_MUTED))
        t = math.floor(self._timeline_start / step) * step
        while t <= timeline_end:
            x = (t - self._timeline_start) * pps
            painter.drawLine(QPointF(x, h - 6), QPointF(x, h))
            painter.drawText(QPointF(x + 3, h - 8), _format_duration(t))
            t += step


class _TransportBar(QWidget):
    """播放/暫停切換鈕 ＋ 目前時間／總長度文字。"""

    play_toggled = Signal(bool)  # True=要求播放, False=要求暫停

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        self._play_btn = widgets.gradient_button(theme.button_text("▶", "播放", "   "))
        self._play_btn.setFixedWidth(120)
        self._play_btn.clicked.connect(self._on_clicked)
        layout.addWidget(self._play_btn)

        self._time_label = QLabel("00:00 / 00:00")
        self._time_label.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(14)}px;")
        layout.addWidget(self._time_label)

        self._error_label = QLabel("")
        self._error_label.setStyleSheet(f"color: {theme.DANGER_TEXT}; font-size: {theme.fs(14)}px;")
        self._error_label.setWordWrap(True)
        layout.addWidget(self._error_label, 1)

        self._playing = False

    def _on_clicked(self) -> None:
        self.play_toggled.emit(not self._playing)

    def set_playing(self, playing: bool) -> None:
        self._playing = playing
        self._play_btn.setText(theme.button_text("⏸", "暫停", "   ") if playing else theme.button_text("▶", "播放", "   "))

    def set_time(self, position_sec: float, total_sec: float) -> None:
        self._time_label.setText(f"{_format_duration(position_sec)} / {_format_duration(total_sec)}")

    def set_error(self, message: str) -> None:
        self._error_label.setText(message)

    def set_enabled_state(self, enabled: bool) -> None:
        self._play_btn.setEnabled(enabled)


_METER_TICKS_DB = list(range(0, -61, -6))  # 仿OBS的dB刻度：0, -6, -12, -18, ..., -60


class _LevelMeter(QWidget):
    """直式即時電平表，仿OBS風格：由下往上填色，綠(安全)→黃(偏高)→紅(接近爆音)漸層，
    旁邊有dB刻度尺（仿OBS）。數值瞬間衝高、依實際經過時間緩降（`_LEVEL_FALL_DB_PER_S`），
    看起來比較像真的電平表，不會忽跳忽停。另外有一條峰值橫槓：顯示最近2秒內出現過的最高音量，
    維持2秒後才會被新的瞬時值取代（若中途出現更高的峰值則立刻取代，不用等滿2秒）。"""

    _PEAK_HOLD_SECONDS = 2.0
    _BAR_WIDTH = 14
    _BAR_LEFT = 6

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._display_db = MIN_LEVEL_DB
        self._peak_db = MIN_LEVEL_DB
        self._peak_set_at = 0.0
        self._clock = _MeterClock()
        self.setFixedWidth(_meter_width(self._BAR_LEFT, self._BAR_WIDTH))
        self.setMinimumHeight(160)  # 6dB一格、11格刻度，比之前10dB一格(7格)密，拉高一點才不擠

    def set_level_db(self, db: float) -> None:
        target = max(MIN_LEVEL_DB, min(0.0, db))
        self._display_db = _meter_step(self._display_db, target, _LEVEL_FALL_DB_PER_S, self._clock.tick())

        now = time.monotonic()
        if target >= self._peak_db or now - self._peak_set_at >= self._PEAK_HOLD_SECONDS:
            # 出現新的更高峰值，或是舊峰值已經保持滿2秒 -> 換成目前這個瞬時值，重新開始計時
            self._peak_db = target
            self._peak_set_at = now
        _update_bar_meter(self, (self._display_db, self._peak_db), self._track_rect())

    def reset(self) -> None:
        """直接歸零（不走緩降動畫、峰值橫槓也一併清掉），給停止播放時用，不然電平表會卡在半空中。"""
        self._display_db = MIN_LEVEL_DB
        self._peak_db = MIN_LEVEL_DB
        self._peak_set_at = 0.0
        self._clock.reset()
        self._bar_drawn = None
        self.update()

    def _db_to_y(self, db: float, track_rect: QRectF) -> float:
        ratio = max(0.0, min(1.0, (db - MIN_LEVEL_DB) / (0.0 - MIN_LEVEL_DB)))
        return track_rect.bottom() - track_rect.height() * ratio

    def _track_rect(self) -> QRectF:
        return QRectF(self._BAR_LEFT, _METER_TRACK_INSET, self._BAR_WIDTH, self.height() - 2 * _METER_TRACK_INSET)

    def _draw_static(self, painter: QPainter) -> None:
        """底槽＋dB刻度尺（仿OBS：bar右邊小橫槓+數字）。刻度在底槽右邊、跟色條不重疊，
        所以可以先畫好快取起來，色條／峰值橫槓再疊上去。"""
        track_rect = self._track_rect()
        painter.setPen(QPen(QColor(theme.BORDER), 1))
        painter.setBrush(QColor(theme.BG_MAIN))
        painter.drawRoundedRect(track_rect, 4, 4)
        _draw_meter_ticks(painter, track_rect, _METER_TICKS_DB, lambda db: self._db_to_y(db, track_rect))

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        painter.drawPixmap(0, 0, _cached_layer(self, "_layer_cache", self._draw_static))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track_rect = self._track_rect()

        ratio = (self._display_db - MIN_LEVEL_DB) / (0.0 - MIN_LEVEL_DB)
        ratio = max(0.0, min(1.0, ratio))
        fill_h = track_rect.height() * ratio
        if fill_h > 1:
            fill_rect = QRectF(track_rect.x(), track_rect.bottom() - fill_h, track_rect.width(), fill_h)
            gradient = QLinearGradient(0, track_rect.bottom(), 0, track_rect.top())
            gradient.setColorAt(0.0, QColor(theme.ACCENT2))
            gradient.setColorAt(0.72, QColor("#F5C24D"))
            gradient.setColorAt(0.9, QColor(theme.DANGER_TEXT))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(gradient)
            painter.drawRoundedRect(fill_rect, 3, 3)

        if self._peak_db > MIN_LEVEL_DB:
            peak_y = self._db_to_y(self._peak_db, track_rect)
            painter.setPen(QPen(QColor(theme.TEXT_PRIMARY), 2))
            painter.drawLine(QPointF(track_rect.left(), peak_y), QPointF(track_rect.right(), peak_y))


class _MixerSummaryPanel(QFrame):
    """右側欄：仿真實混音台的直式電平表（OBS風格），即時顯示每軌輸出音量，
    取代原本規劃的AI對話框位置。原本下面還有「使用中效果器」文字，2026-10-29 使用者要求拿掉（V1.6.2）——
    哪些插件正在作用，看右上角分頁的薄荷綠外框。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("mixerSummary")
        self.setStyleSheet(
            f"#mixerSummary {{ background-color: {theme.PANEL}; border: 1px solid {theme.BORDER}; "
            f"border-radius: 16px; }}"
        )
        self.setMinimumWidth(260)

        self._meters: dict[str, _LevelMeter] = {}
        self._volume_labels: dict[str, QLabel] = {}
        self._mute_labels: dict[str, QLabel] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(14)

        title = QLabel("混音摘要")
        title.setStyleSheet(f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(17)}px; font-weight: bold;")
        layout.addWidget(title)

        strips_row = QHBoxLayout()
        strips_row.setSpacing(20)
        for slot in ("instrumental", "vocal"):
            strips_row.addWidget(self._build_channel_strip(slot))
        strips_row.addStretch()
        layout.addLayout(strips_row)

        layout.addStretch()

    def _build_channel_strip(self, slot: str) -> QWidget:
        wrap = QWidget()
        col = QVBoxLayout(wrap)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(6)
        col.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        meter = _LevelMeter()
        self._meters[slot] = meter
        col.addWidget(meter, alignment=Qt.AlignmentFlag.AlignHCenter)

        col.addWidget(widgets.icon_badge(SLOT_GLYPHS[slot], size=22, bg=theme.BG_MAIN, font_size=10))

        name = QLabel(SLOT_LABELS[slot])
        name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        name.setStyleSheet(f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(14)}px; font-weight: bold;")
        col.addWidget(name)

        volume_label = QLabel("+0 dB")
        volume_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        volume_label.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px;")
        self._volume_labels[slot] = volume_label
        col.addWidget(volume_label)

        mute_label = QLabel("")
        mute_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mute_label.setStyleSheet(f"color: {theme.DANGER_TEXT}; font-size: {theme.fs(14)}px; font-weight: bold;")
        self._mute_labels[slot] = mute_label
        col.addWidget(mute_label)

        return wrap

    def update_volume(self, slot: str, db: float) -> None:
        self._volume_labels[slot].setText(f"{db:+.0f} dB")

    def update_muted(self, slot: str, muted: bool) -> None:
        self._mute_labels[slot].setText("🔇 靜音" if muted else "")

    def update_level(self, slot: str, db: float) -> None:
        meter = self._meters.get(slot)
        if meter is not None:
            meter.set_level_db(db)

    def reset_level(self, slot: str) -> None:
        meter = self._meters.get(slot)
        if meter is not None:
            meter.reset()


def _params_from_saved(cls, raw, choices: dict | None = None):
    """把存檔讀回來的 dict 轉成效果器的 `*Params` dataclass，並做防禦性清洗：
    型別依 dataclass 預設值決定（bool／float／str）；轉型失敗、非有限數值（NaN／inf）、
    不在 `choices` 白名單的字串，都只丟掉該欄位（回到 dataclass 預設值），不會 raise。
    數值範圍不在這裡夾——各旋鈕的 `set_value_silent()` 本身會夾進合法範圍。"""
    if not isinstance(raw, dict):
        return cls()
    choices = choices or {}
    kw: dict = {}
    for f in fields(cls):
        if f.name not in raw:
            continue
        value, default = raw[f.name], f.default
        try:
            if isinstance(default, bool):
                kw[f.name] = bool(value)
            elif isinstance(default, float):
                number = float(value)
                if math.isfinite(number):
                    kw[f.name] = number
            elif isinstance(default, str):
                text = str(value)
                if text in choices.get(f.name, (text,)):
                    kw[f.name] = text
        except (TypeError, ValueError):
            continue
    return cls(**kw)


VST_SYNC_MS = 250  # VST 面板多久從插件讀回一次參數（原廠介面裡改的要跟著顯示）、檢查處理錯誤
# 存檔裡的 VST id：uuid hex 前 8 碼（"vst:" 後面那段）
_VST_ID_CHARS = set("0123456789abcdef")


@dataclass
class _VstSlot:
    """混音裡的一個 VST：插件實體（UI 持有，換引擎也不重載）、面板、目前引擎裡的處理器。"""

    key: str
    info: VstInfo
    plugin: object
    panel: "_VstPanel"
    processor: VstProcessor | None = None


class Step2Workspace(QWidget):
    """Step2「調整參數」的完整工作區域，取代原本的暫時佔位頁。

    2026-10-20 起人聲軌的處理順序可以改（`MixPage` 右上角拖曳分頁 → `set_chain_order()`），也可以
    加 VST（「偵測VST插件」頁勾選 → `add_vst()`）。順序／VST 有變就發 `chain_changed`，`MixPage`
    依 `chain_entries()` 同步分頁、VST 頁依 `vst_plugin_keys()` 同步勾選。"""

    chain_changed = Signal()
    active_effects_changed = Signal(list)  # 使用中的插件 key 變了（右上角分頁外框，2026-10-28）

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._engine: PlaybackEngine | None = None
        # EQ 曲線圖的即時頻譜：處理器 key（"eq"／"modify_eq"）→ 引擎在人聲軌那個處理器之後的分接頭
        self._spectrum_taps: dict[str, SpectrumTap] = {}
        self._last_active_keys: list[str] = []
        self._all_off_memory: list[str] = []  # 「一鍵全部旁通」之前開著哪些（`toggle_all_plugins()`）
        self._audio: dict[str, LoadedAudio] = {}
        self._headers: dict[str, _TrackHeader] = {}
        self._lanes: dict[str, _TrackLane] = {}
        self._track_rows: dict[str, QWidget] = {}  # 整條音軌（標頭＋波形），新手引導框的目標
        self._eq_panel: _EQPanel | None = None
        self._compressor_panel: _CompressorPanel | None = None
        self._deesser_panel: _DeEsserPanel | None = None
        self._modify_eq_panel: _ModifyEQPanel | None = None
        self._la2a_panel: _LA2APanel | None = None
        self._reverb_panel: _ReverbPanel | None = None
        self._saturation_panel: _SaturationPanel | None = None
        # 人聲軌的處理順序（UI 這邊的事實來源，引擎有的話同步過去）＋VST
        self._chain_order: list[str] = list(BUILTIN_CHAIN)
        self._vsts: dict[str, _VstSlot] = {}
        self._vocal_card_layout: QVBoxLayout | None = None
        # 原廠介面（pedalboard `show_editor()` 會卡在那裡直到視窗關掉，期間 Qt 照常跑）
        self._editor_key: str | None = None
        self._editor_close: threading.Event | None = None
        self._editor_hwnd: int | None = None  # 擺好的原廠介面視窗（Windows 視窗代碼，測試用）
        self._after_editor: list = []
        self._graveyard: list = []  # 剛移除的 VST：延後釋放（audio callback 手上可能還有參照）
        self._vst_sync_timer = QTimer(self)
        self._vst_sync_timer.setInterval(VST_SYNC_MS)
        self._vst_sync_timer.timeout.connect(self._sync_vst_panels)

        self._timer = QTimer(self)
        self._timer.setInterval(POSITION_POLL_MS)
        self._timer.timeout.connect(self._on_poll)

        # 所有錶共用的快速計時器：PreciseTimer（Windows 上預設的 CoarseTimer 精度只有
        # ~15ms／5%，16ms 的間隔會抖成 16 或 31ms）。見 `_on_meter_tick`。
        self._meter_timer = QTimer(self)
        self._meter_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._meter_timer.setInterval(METER_POLL_MS)
        self._meter_timer.timeout.connect(self._on_meter_tick)

        # 播放中 Windows 預設輸出換了（插耳機、切藍牙…）要跟著換：`QMediaDevices` 在裝置清單／
        # 預設裝置改變時發 `audioOutputsChanged`，詳見 `_on_audio_outputs_changed()`。
        # 實體在第一次 `load_tracks()` 才建立（只有跟隨系統預設時才需要）。
        self._media_devices = None
        self._default_output_id: bytes | None = None
        self._follow_pending = False

        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(20)

        main_col = QVBoxLayout()
        main_col.setSpacing(10)

        ruler_row = QHBoxLayout()
        ruler_row.setSpacing(0)
        ruler_row.addSpacing(TRACK_HEADER_WIDTH)
        self._ruler = _TimeRuler()
        self._ruler.seek_requested.connect(self._on_seek_requested)
        ruler_row.addWidget(self._ruler, 1)
        main_col.addLayout(ruler_row)

        for slot in ("instrumental", "vocal"):
            main_col.addWidget(self._build_track_row(slot))

        main_col.addSpacing(6)
        self._transport = _TransportBar()
        self._transport.play_toggled.connect(self._on_play_toggle)
        self._transport.set_enabled_state(False)
        main_col.addWidget(self._transport)
        main_col.addStretch()

        self._summary = _MixerSummaryPanel()

        outer.addLayout(main_col, 3)
        outer.addWidget(self._summary, 1)

    def _build_track_row(self, slot: str) -> QWidget:
        row_wrap = QWidget()
        self._track_rows[slot] = row_wrap
        row = QHBoxLayout(row_wrap)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)

        card = widgets.styled_frame(
            f"background-color: {theme.PANEL}; border: 1px solid {theme.BORDER}; border-radius: 12px;"
        )
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(0)

        header = _TrackHeader()
        header.volume_changed.connect(lambda db, s=slot: self._on_volume_changed(s, db))
        header.mute_toggled.connect(lambda muted, s=slot: self._on_mute_toggled(s, muted))
        self._headers[slot] = header
        top_row.addWidget(header)

        lane = _TrackLane(SLOT_ACCENTS[slot])
        lane.offset_changed.connect(lambda off, s=slot: self._on_offset_changed(s, off))
        self._lanes[slot] = lane
        top_row.addWidget(lane, 1)

        card_layout.addLayout(top_row)

        if slot == "vocal":
            # EQ只套用在人聲軌，所以這個內嵌展開面板只有人聲那一列會有。展開/收合
            # 現在由外部（`MixPage`右上角的`_StageTabs`「刪減EQ」分頁）透過
            # `set_eq_panel_expanded()`控制，不再是track header自己的按鈕；收合面板
            # 只是隱藏控制項，不會讓EQ停止生效。
            eq_panel = _EQPanel()
            eq_panel.setVisible(False)
            eq_panel.params_changed.connect(self._on_eq_changed)
            self._eq_panel = eq_panel
            card_layout.addWidget(eq_panel)

            # 1176風格壓縮器（流程2）同樣只套用在人聲軌，展開/收合由`MixPage`右上角
            # `_StageTabs`的「壓縮」分頁控制，跟刪減EQ是同一套模式。
            compressor_panel = _CompressorPanel()
            compressor_panel.setVisible(False)
            compressor_panel.params_changed.connect(self._on_compressor_changed)
            self._compressor_panel = compressor_panel
            card_layout.addWidget(compressor_panel)

            # De-Esser（去齒音，流程3）同樣只套用在人聲軌，展開/收合由`MixPage`右上角
            # `_StageTabs`的「去齒音」分頁控制，跟刪減EQ／壓縮器是同一套模式。
            deesser_panel = _DeEsserPanel()
            deesser_panel.setVisible(False)
            deesser_panel.params_changed.connect(self._on_deesser_changed)
            self._deesser_panel = deesser_panel
            card_layout.addWidget(deesser_panel)

            # 修飾EQ（流程5）：展開/收合由 `_StageTabs` 的「修飾EQ」分頁控制，跟
            # 前面三個效果器面板是同一套模式（同一時間只顯示一個）。
            modify_eq_panel = _ModifyEQPanel()
            modify_eq_panel.setVisible(False)
            modify_eq_panel.params_changed.connect(self._on_modify_eq_changed)
            self._modify_eq_panel = modify_eq_panel
            card_layout.addWidget(modify_eq_panel)

            # LA-2A 光學壓縮器（流程6）：訊號鏈最後一段效果器（修飾EQ 之後），
            # 展開/收合由 `_StageTabs` 的「LA-2A」分頁控制，跟前面幾個是同一套模式。
            la2a_panel = _LA2APanel()
            la2a_panel.setVisible(False)
            la2a_panel.params_changed.connect(self._on_la2a_changed)
            self._la2a_panel = la2a_panel
            card_layout.addWidget(la2a_panel)

            # Reverb 混響（流程4）：不是訊號鏈上的一段，而是旁通軌道（send/return），
            # 但展開/收合一樣由 `_StageTabs` 的「Reverb」分頁控制，跟前面幾個是同一套模式。
            reverb_panel = _ReverbPanel()
            reverb_panel.setVisible(False)
            reverb_panel.params_changed.connect(self._on_reverb_changed)
            self._reverb_panel = reverb_panel
            card_layout.addWidget(reverb_panel)

            # Saturation 飽和（2026-10-24）：預設在 Reverb 之後，展開/收合由 `_StageTabs` 的「飽和」分頁控制
            saturation_panel = _SaturationPanel()
            saturation_panel.setVisible(False)
            saturation_panel.params_changed.connect(self._on_saturation_changed)
            self._saturation_panel = saturation_panel
            card_layout.addWidget(saturation_panel)

            # VST 面板之後動態加在這裡（`add_vst()`）
            self._vocal_card_layout = card_layout

        row.addWidget(card)
        return row_wrap

    # ── 載入音軌（從 Step1 進來時呼叫） ──────────────────

    def load_tracks(self, instrumental: LoadedAudio, vocal: LoadedAudio) -> None:
        self.shutdown()
        self._audio = {"instrumental": instrumental, "vocal": vocal}
        self._all_off_memory = []

        settings = QSettings("MixMentor", "MixMentor")
        sample_rate = _parse_sample_rate(settings.value("sample_rate", "44100 Hz"))
        blocksize = _parse_int(settings.value("buffer_size", "512"), 512)
        device = _resolve_output_device(settings.value("output_device", None))
        master_volume = _parse_int(settings.value("master_volume", 80), 80) / 100

        self._engine = PlaybackEngine(
            sample_rate=sample_rate, device=device, blocksize=blocksize, master_volume=master_volume
        )
        # 2026-11-03 使用者要求：播完自動從頭循環播放、不自動暫停（按暫停才停）
        self._engine.loop = True
        self._spectrum_taps = {key: self._engine.spectrum_tap("vocal", key) for key in _SPECTRUM_EQ_KEYS}
        if self._engine.follows_system_default():
            self._watch_default_output()

        # 兩軌共用同一個時間軸：[-DISPLAY_PADDING_SEC, 最長那軌時長+DISPLAY_PADDING_SEC]，
        # 不管哪一軌自己多長，可拖曳的範圍都一樣大，比較短的那軌才能自由拖到比較長那軌
        # 的任何位置對齊。
        max_duration = max(instrumental.duration_sec, vocal.duration_sec)
        timeline_start = -DISPLAY_PADDING_SEC
        timeline_span = max_duration + 2 * DISPLAY_PADDING_SEC
        self._ruler.set_timeline(timeline_start, timeline_span)

        for slot in ("instrumental", "vocal"):
            audio = self._audio[slot]
            self._engine.load_track(slot, audio.samples, audio.sample_rate)

            header = self._headers[slot]
            header.set_track_name(audio.filename)
            header.reset()

            lane = self._lanes[slot]
            lane.set_audio(audio)
            lane.set_offset(0.0)
            lane.set_timeline(timeline_start, timeline_span)
            lane.set_playhead(None)

            self._summary.update_volume(slot, 0.0)
            self._summary.update_muted(slot, False)
            self._summary.reset_level(slot)

        if self._eq_panel is not None:
            # 面板收合、滑桿歸位到刪減EQ的建議起始值（High-pass 80Hz、Boxy/Presence
            # 衰減0dB），`reset()`內部會發`params_changed`把這組預設值立刻推進engine，
            # 讓「使用中」的分頁外框跟實際播放音效從一開始就一致，不用等使用者點開面板。
            # 曲線圖的頻率響應計算要用引擎實際的取樣率，載入時先同步一次。
            self._eq_panel.set_sample_rate(sample_rate)
            self._eq_panel.setVisible(False)
            self._eq_panel.reset()

        if self._compressor_panel is not None:
            # 面板收合、歸回預設值（電源**開啟**，2026-08-25改成這樣），`reset()`
            # 內部會發`params_changed`把這組預設值推進engine——現在跟刪減EQ一樣
            # 「載入就套用預設效果」，人聲軌一開始就會聽到預設的1176壓縮，不用
            # 使用者自己先打開電源。
            self._compressor_panel.setVisible(False)
            self._compressor_panel.reset()

        if self._deesser_panel is not None:
            # 面板收合、歸回預設值（旁通＝啟用、去齒強度＝預設、模式＝分離頻段），
            # `reset()`內部會發`params_changed`把預設值推進engine——跟刪減EQ／壓縮器
            # 一樣「載入就套用預設效果」。
            self._deesser_panel.setVisible(False)
            self._deesser_panel.reset()

        if self._modify_eq_panel is not None:
            # 面板收合、7 段滑桿歸回預設（頻率中點、增益 0dB、Q=1.0），`reset()` 內部
            # 會發 `params_changed` 把預設值推進 engine。跟刪減EQ 一樣「載入就掛在
            # 訊號鏈上」，但增益全 0＝聽起來等於直通。曲線圖的頻率響應計算要用引擎
            # 實際取樣率，載入時先同步一次。
            self._modify_eq_panel.set_sample_rate(sample_rate)
            self._modify_eq_panel.setVisible(False)
            self._modify_eq_panel.reset()

        if self._la2a_panel is not None:
            # 面板收合、歸回預設值（電源**開啟**，跟 1176 一樣），`reset()` 內部會發
            # `params_changed` 把預設值推進 engine——載入音軌就套用預設的 opto
            # leveling（Peak Reduction 預設 60、Gain 0、Compress 模式）。
            self._la2a_panel.setVisible(False)
            self._la2a_panel.reset()

        if self._reverb_panel is not None:
            # 面板收合、歸回預設值（PLATE、混響量 0、Pre-delay 20ms），`reset()` 內部會發
            # `params_changed` 把預設值推進 engine——engine 一開始就有 Reverb 在跑（混響量
            # 0 時輸出等於原訊號），使用者第一次轉旋鈕就立刻聽得到（包括已經在響的尾巴）。
            self._reverb_panel.setVisible(False)
            self._reverb_panel.reset()

        if self._saturation_panel is not None:
            # 面板收合、兩顆旋鈕歸零（＝沒有效果，引擎裡飽和器完全不處理），曲線圖用引擎取樣率
            self._saturation_panel.set_sample_rate(sample_rate)
            self._saturation_panel.setVisible(False)
            self._saturation_panel.reset()

        # VST：插件實體跟設定留著（使用者在 VST 頁選的），面板收合；新引擎裡重建處理器，照目前的
        # 處理順序排（使用者拖過的順序也保留）。
        for vst in self._vsts.values():
            vst.panel.setVisible(False)
            vst.panel.set_latency(vst.info.latency_samples, sample_rate)
        self._attach_vsts_to_engine()

        self._transport.set_playing(False)
        self._transport.set_error("")
        self._transport.set_enabled_state(True)
        self._transport.set_time(0.0, self._engine.total_seconds())

    # ── 訊號處理 ────────────────────────────────────────

    def _on_volume_changed(self, slot: str, db: float) -> None:
        if self._engine is not None:
            self._engine.set_volume_db(slot, db)
        self._summary.update_volume(slot, db)

    def _on_mute_toggled(self, slot: str, muted: bool) -> None:
        if self._engine is not None:
            self._engine.set_muted(slot, muted)
        self._summary.update_muted(slot, muted)

    def _on_offset_changed(self, slot: str, offset: float) -> None:
        if self._engine is not None:
            self._engine.set_offset_sec(slot, offset)
            self._transport.set_time(self._engine.audible_position_seconds(), self._engine.total_seconds())

    def _on_seek_requested(self, seconds: float) -> None:
        """點擊（或拖曳）時間尺：把播放位置移過去，不管目前是播放中還是暫停都立刻反映在
        playhead跟時間文字上——暫停時可以先點好要從哪裡開始，之後按播放就從那裡接著播。
        播放中的話，輸出緩衝裡那一小段舊位置的聲音播完之前，`audible_position_seconds()`
        會停在目標位置，之後的輪詢不會把播放頭拉回舊位置。"""
        if self._engine is None:
            return
        self._engine.seek(seconds)
        pos = self._engine.audible_position_seconds()
        self._transport.set_time(pos, self._engine.total_seconds())
        for lane in self._lanes.values():
            lane.set_playhead(pos)

    def set_eq_panel_expanded(self, expanded: bool) -> None:
        """外部（`MixPage`右上角的`_StageTabs`「刪減EQ」分頁）控制人聲軌EQ面板的
        展開/收合，取代原本畫在track header左邊的「🎚 EQ」按鈕。"""
        if self._eq_panel is not None:
            self._eq_panel.setVisible(expanded)

    def set_compressor_panel_expanded(self, expanded: bool) -> None:
        """外部（`MixPage`右上角的`_StageTabs`「壓縮」分頁）控制人聲軌1176壓縮器
        面板的展開/收合，跟`set_eq_panel_expanded()`同一套模式。"""
        if self._compressor_panel is not None:
            self._compressor_panel.setVisible(expanded)

    def set_deesser_panel_expanded(self, expanded: bool) -> None:
        """外部（`MixPage`右上角的`_StageTabs`「去齒音」分頁）控制人聲軌 De-Esser
        面板的展開/收合，跟`set_eq_panel_expanded()`同一套模式。"""
        if self._deesser_panel is not None:
            self._deesser_panel.setVisible(expanded)

    def set_modify_eq_panel_expanded(self, expanded: bool) -> None:
        """外部（`MixPage`右上角的`_StageTabs`「修飾EQ」分頁）控制人聲軌修飾EQ
        面板的展開/收合，跟`set_eq_panel_expanded()`同一套模式。"""
        if self._modify_eq_panel is not None:
            self._modify_eq_panel.setVisible(expanded)

    def set_la2a_panel_expanded(self, expanded: bool) -> None:
        """外部（`MixPage`右上角的`_StageTabs`「LA-2A」分頁）控制人聲軌 LA-2A
        光學壓縮器面板的展開/收合，跟`set_eq_panel_expanded()`同一套模式。"""
        if self._la2a_panel is not None:
            self._la2a_panel.setVisible(expanded)

    def set_reverb_panel_expanded(self, expanded: bool) -> None:
        """外部（`MixPage`右上角的`_StageTabs`「Reverb」分頁）控制人聲軌 Reverb
        面板的展開/收合，跟`set_eq_panel_expanded()`同一套模式。"""
        if self._reverb_panel is not None:
            self._reverb_panel.setVisible(expanded)

    def set_saturation_panel_expanded(self, expanded: bool) -> None:
        """外部（`MixPage`右上角的`_StageTabs`「飽和」分頁）控制 Saturation 面板的展開/收合。"""
        if self._saturation_panel is not None:
            self._saturation_panel.setVisible(expanded)

    def set_panel_expanded(self, key: str, expanded: bool) -> None:
        """通用版：內建六個（"eq"…"reverb"）或 VST（"vst:<id>"）的面板展開/收合。"""
        panel = self._panel_for(key)
        if panel is not None:
            panel.setVisible(expanded)
            if expanded and is_vst_key(key):
                panel.refresh_from_plugin()

    def _panel_for(self, key: str):
        if is_vst_key(key):
            vst = self._vsts.get(key)
            return vst.panel if vst is not None else None
        return {
            "eq": self._eq_panel, "compressor": self._compressor_panel, "deesser": self._deesser_panel,
            "modify_eq": self._modify_eq_panel, "la2a": self._la2a_panel, "reverb": self._reverb_panel,
            "saturation": self._saturation_panel,
        }.get(key)

    def guide_target(self, effect: str, param: str):
        """AI 建議「帶我去調」要標的控制（`ui.ai_advisor` 的代號 effect.param）：(元件, 元件裡的範圍或 None)。
        `mixer` 是兩軌的音量推桿；效果器的面板要先展開（`MixPage` 點開分頁）才標得到。找不到回傳 None。"""
        if effect == "mixer":
            slot = "vocal" if param.startswith("vocal") else "instrumental" if param.startswith("instrumental") else ""
            header = self._headers.get(slot)
            return (header._slider, None) if header is not None else None
        panel = None if is_vst_key(effect) else self._panel_for(effect)
        return panel.guide_target(param) if panel is not None else None

    def tutorial_target(self, name: str) -> QWidget | None:
        """新手引導要框的元件（2026-11-17）：整條伴奏／人聲音軌、播放列、時間尺、混音摘要、兩軌的音量推桿、
        效果器面板（"panel_<key>"）。不認得回傳 None。"""
        if name.startswith("panel_"):
            return self._panel_for(name[len("panel_"):])
        if name in ("instrumental_fader", "vocal_fader"):
            header = self._headers.get(name.partition("_")[0])
            return header._slider if header is not None else None
        return {
            "instrumental_track": self._track_rows.get("instrumental"),
            "vocal_track": self._track_rows.get("vocal"),
            "vocal_lane": self._lanes.get("vocal"),          # 人聲的波形（實戰教學第 1 步）
            "play_button": self._transport._play_btn,
            "transport": self._transport,
            "ruler": self._ruler,
            "summary": self._summary,
        }.get(name)

    # ── 處理順序／VST ───────────────────────────────────

    def chain_order(self) -> list[str]:
        return list(self._chain_order)

    def chain_entries(self) -> list[tuple[str, str, str]]:
        """依處理順序列出 (key, 分頁文字, tooltip)，給 `MixPage` 同步右上角分頁。內建的分頁文字
        由 `MixPage` 自己決定（這裡回空字串）；VST 是插件名稱。"""
        entries = []
        for key in self._chain_order:
            vst = self._vsts.get(key)
            if vst is None:
                entries.append((key, "", ""))
            else:
                name = vst.info.name or vst.info.plugin_name or "VST"
                entries.append((key, name, f"{name}（VST3{' · ' + vst.info.vendor if vst.info.vendor else ''}）"))
        return entries

    def set_chain_order(self, keys) -> None:
        """右上角拖曳分頁改了順序（或開啟存檔）。清洗規則跟引擎同一套（`normalize_chain()`：舊存檔
        沒有的內建效果器會出現在預設位置，例如 Saturation 在 Reverb 後面）。"""
        order = normalize_chain(keys, list(self._vsts))
        if order == self._chain_order:
            return
        self._chain_order = order
        if self._engine is not None:
            self._engine.set_chain_order("vocal", order)
        self._refresh_active_effects()
        self.chain_changed.emit()

    def vst_plugin_keys(self) -> set[str]:
        """目前混音裡有哪些插件（`VstInfo.key`），VST 頁拿來同步勾選。"""
        return {vst.info.key for vst in self._vsts.values()}

    def vst_key_for(self, plugin_key: str) -> str | None:
        for key, vst in self._vsts.items():
            if vst.info.key == plugin_key:
                return key
        return None

    def add_vst(self, info: VstInfo, key: str | None = None, state: dict | None = None,
                enabled: bool = True, emit: bool = True) -> str:
        """載入一個 VST、加在處理順序最後（`MixPage` 會多一個分頁）。失敗丟 `VstLoadError`。
        `state`：存檔還原時的插件狀態（`vst_host.capture_state()` 的格式）。"""
        if self._vocal_card_layout is None:
            raise VstLoadError("人聲軌還沒建好")
        plugin = load_plugin(info.path, info.plugin_name, info.load_path)
        if state:
            restore_state(plugin, state)
        if not info.name:
            info.name = str(getattr(plugin, "name", "") or info.plugin_name or "VST")
        if not info.vendor:
            info.vendor = str(getattr(plugin, "manufacturer_name", "") or "")
        if not info.version:
            info.version = str(getattr(plugin, "version", "") or "")
        try:
            info.latency_samples = int(plugin.reported_latency_samples or 0)
        except Exception:  # noqa: BLE001
            pass
        if key is None or key in self._vsts or key in BUILTIN_CHAIN:
            key = VST_KEY_PREFIX + uuid.uuid4().hex[:8]
        panel = _VstPanel(key, info, plugin)
        panel.setVisible(False)
        panel.set_enabled_silent(enabled)
        panel.set_latency(info.latency_samples, self._engine.sample_rate if self._engine else DEFAULT_SAMPLE_RATE)
        panel.enabled_changed.connect(self._on_vst_enabled)
        panel.editor_requested.connect(self._open_vst_editor)
        panel.remove_requested.connect(self.remove_vst)
        if self._editor_key is not None:
            panel.set_editor_available(False)
        self._vocal_card_layout.addWidget(panel)
        vst = _VstSlot(key, info, plugin, panel)
        self._vsts[key] = vst
        self._chain_order.append(key)
        if self._engine is not None:
            vst.processor = VstProcessor(plugin, self._engine.sample_rate, enabled=enabled)
            self._engine.add_vst("vocal", key, vst.processor)
            self._engine.set_chain_order("vocal", self._chain_order)
        if not self._vst_sync_timer.isActive():
            self._vst_sync_timer.start()
        if emit:
            self._refresh_active_effects()
            self.chain_changed.emit()
        return key

    def remove_vst(self, key: str) -> None:
        """從混音移除一個 VST（面板上的「從混音移除」、VST 頁取消勾選）。原廠介面開著的話先關掉，
        等 `show_editor()` 回來之後才真的移除。"""
        if key not in self._vsts:
            return
        if self._editor_key is not None:
            self._run_after_editor(lambda: self.remove_vst(key))
            return
        self._drop_vst(key)
        self._refresh_active_effects()
        self.chain_changed.emit()

    def _drop_vst(self, key: str) -> None:
        vst = self._vsts.pop(key)
        if self._engine is not None:
            self._engine.remove_vst("vocal", key)
        self._chain_order = [k for k in self._chain_order if k != key]
        vst.panel.setVisible(False)
        if self._vocal_card_layout is not None:
            self._vocal_card_layout.removeWidget(vst.panel)
        vst.panel.deleteLater()
        # audio callback 手上可能還有這個插件的參照（正在處理的那個 block）：UI 這邊再多留一秒才放掉，
        # 讓插件最後一定是在 UI 執行緒被釋放（有些插件不能在音訊執行緒裡被刪掉）。
        self._graveyard.append(vst)
        QTimer.singleShot(1000, lambda v=vst: self._graveyard.remove(v) if v in self._graveyard else None)
        if not self._vsts:
            self._vst_sync_timer.stop()

    def _attach_vsts_to_engine(self) -> None:
        """新引擎（`load_tracks()`）：每個 VST 建新的處理器（插件清掉舊狀態），照目前順序排。"""
        if self._engine is None:
            return
        for vst in self._vsts.values():
            vst.processor = VstProcessor(vst.plugin, self._engine.sample_rate, enabled=vst.panel.is_enabled())
            vst.processor.reset()
            vst.panel.set_error("")
            self._engine.add_vst("vocal", vst.key, vst.processor)
        self._engine.set_chain_order("vocal", self._chain_order)

    def _on_vst_enabled(self, key: str, on: bool) -> None:
        vst = self._vsts.get(key)
        if vst is None:
            return
        if vst.processor is not None:
            if on and vst.processor.error:
                vst.processor.error = ""  # 重新打開＝再給插件一次機會
                vst.panel.set_error("")
            vst.processor.enabled = on
        self._refresh_active_effects()

    def _sync_vst_panels(self) -> None:
        """每 `VST_SYNC_MS`：展開中的 VST 面板從插件讀回參數（原廠介面裡改的）、顯示處理錯誤。"""
        for vst in list(self._vsts.values()):
            if vst.panel.isVisible():
                vst.panel.refresh_from_plugin()
            proc = vst.processor
            if proc is not None and proc.error and vst.panel._error_label.isHidden():
                vst.panel.set_error(f"插件處理時出錯，已自動旁通（{proc.error}）")
                self._refresh_active_effects()

    # ── 原廠介面 ──────────────────────────────────────

    def _open_vst_editor(self, key: str) -> None:
        """開插件自己的視窗；那個插件的視窗已經開著時（面板按鈕變成「關閉原廠介面」）就關掉它。

        pedalboard 的 `show_editor()` 只能在主執行緒呼叫，會一直卡在這裡直到視窗被關掉（或 `_editor_close`
        被設定）；期間它會繼續分派 Windows 訊息，所以 App 的畫面、計時器、播放都照常（2026-10-20 實測）。
        同一時間只開一個。視窗開出來的時候標題列在螢幕外面，由 `_arrange_editor_window()` 擺好（見
        `vst_host.arrange_editor_window()`）。"""
        vst = self._vsts.get(key)
        if vst is None:
            return
        if self._editor_key is not None:
            if self._editor_key == key:
                self.close_vst_editor()
            return
        self._editor_key = key
        self._editor_close = threading.Event()
        self._editor_hwnd = None
        for other in self._vsts.values():
            other.panel.set_editor_available(False, open_here=other.key == key)
        before = editor_windows()
        name = vst.panel.info.name or vst.panel.info.plugin_name or "VST"
        QTimer.singleShot(0, lambda: self._arrange_editor_window(key, before, f"{name} — MixMentor", 0))
        try:
            vst.plugin.show_editor(self._editor_close)
        except Exception as exc:  # noqa: BLE001 - 沒有介面的插件之類
            vst.panel.set_error(f"無法開啟原廠介面（{exc}）")
        finally:
            self._editor_key = None
            self._editor_close = None
            self._editor_hwnd = None
            for other in self._vsts.values():
                other.panel.set_editor_available(True)
            if key in self._vsts:
                vst.panel.refresh_from_plugin()
            pending, self._after_editor = self._after_editor, []
            for fn in pending:
                QTimer.singleShot(0, fn)

    def _arrange_editor_window(self, key: str, before: set, title: str, attempt: int) -> None:
        """找 `show_editor()` 新開的視窗（開介面之前沒有的那個），找到就擺好；還沒出現就 20ms 後再找，
        最多 1 秒。介面已經關了（或換成別的插件）就不做。"""
        if self._editor_key != key:
            return
        new = editor_windows() - before
        if not new:
            if attempt < 50:
                QTimer.singleShot(20, lambda: self._arrange_editor_window(key, before, title, attempt + 1))
            return
        hwnd = min(new)
        arrange_editor_window(hwnd, int(self.window().winId()), title)
        self._editor_hwnd = hwnd

    def close_vst_editor(self) -> None:
        if self._editor_close is not None:
            self._editor_close.set()

    def _run_after_editor(self, fn) -> None:
        """原廠介面開著：先請它關掉，`show_editor()` 回來之後再做 `fn`（不能在介面還開著的時候
        刪掉插件）。"""
        self._after_editor.append(fn)
        self.close_vst_editor()

    def _on_eq_changed(self, params: SurgicalEQParams) -> None:
        if self._engine is not None:
            self._engine.set_eq_params("vocal", params)
        self._refresh_active_effects()

    def _on_compressor_changed(self, params: Compressor1176Params) -> None:
        if self._engine is not None:
            self._engine.set_compressor_params("vocal", params)
        self._refresh_active_effects()

    def _on_deesser_changed(self, params: DeEsserParams) -> None:
        if self._engine is not None:
            self._engine.set_deesser_params("vocal", params)
        self._refresh_active_effects()

    def _on_modify_eq_changed(self, params: ModifyEQParams) -> None:
        if self._engine is not None:
            self._engine.set_modify_eq_params("vocal", params)
        self._refresh_active_effects()

    def _on_la2a_changed(self, params: LA2AParams) -> None:
        if self._engine is not None:
            self._engine.set_la2a_params("vocal", params)
        self._refresh_active_effects()

    def _on_reverb_changed(self, params: ReverbParams) -> None:
        if self._engine is not None:
            self._engine.set_reverb_params("vocal", params)
        self._refresh_active_effects()

    def _on_saturation_changed(self, params: SaturationParams) -> None:
        if self._engine is not None:
            self._engine.set_saturation_params("vocal", params)
        self._refresh_active_effects()

    def _refresh_active_effects(self) -> None:
        """重新判斷哪些插件正在作用（`_active_effects()`），變了就通知 `MixPage` 右上角哪些分頁要亮外框
        （`active_effects_changed`，2026-10-28）。右側原本的「使用中效果器」文字 2026-10-29 拿掉了（V1.6.2）。"""
        active = self._active_effects()
        keys = [k for k in self._chain_order if k in active]  # 照處理順序（拖曳分頁改了順序也跟著變）
        if keys != self._last_active_keys:
            self._last_active_keys = keys
            self.active_effects_changed.emit(list(keys))

    def active_effect_keys(self) -> list[str]:
        """目前「使用中」（開關開著、沒有旁通）的插件 key，照處理順序。右上角分頁外框用。"""
        return list(self._last_active_keys)

    def _active_effects(self) -> set[str]:
        """哪些插件「使用中」（key）＝開關開著（沒有旁通）就算，不管參數是不是預設／中性的。
        2026-11-02 使用者要求：新開始混音時七個插件的電源都開著，以前只有 1176／去齒音／LA-2A 亮外框，兩個 EQ、
        Reverb、飽和的參數還是預設值就不亮，看起來像沒在運作（刪減EQ 的高通其實一直在濾）。
        VST 出錯被自動旁通也不算（等於被旁通了）。「參數中性＝聽起來沒作用」的判斷給 AI 用：`effective_effect_keys()`。"""
        active: set[str] = set()
        for key in self._chain_order:
            panel = None if is_vst_key(key) else self._panel_for(key)
            if panel is not None and panel.is_enabled():
                active.add(key)
        for key, vst in self._vsts.items():
            if vst.panel.is_enabled() and not (vst.processor is not None and vst.processor.error):
                active.add(key)
        return active

    def effective_effect_keys(self) -> list[str]:
        """實際有改變聲音的插件 key，照處理順序（給 AI 的設定說明：開著但參數中性的會標「等於沒作用」）。"""
        effective = self._effective_effects()
        return [k for k in self._chain_order if k in effective]

    def _effective_effects(self) -> set[str]:
        """哪些插件目前有實際套用效果（key）。各自判斷「有沒有生效」的邏輯不一樣：所有插件都有
        統一開關，關掉（旁通）就不算；開著的時候，兩個 EQ 還要看 `is_bypassed()`／`is_modify_eq_bypassed()`
        （頻段增益是不是全是中性值），Reverb 看混響量是不是 0、飽和看兩顆旋鈕是不是 0；壓縮器／De-Esser／
        LA-2A／VST 只看開關（它們沒有「參數中性=沒有效果」），VST 出錯被自動旁通也不算。
        （2026-10-28～11-01 右上角外框用的就是這個；之後外框改成只看開關，這個留給 AI。）"""
        active: set[str] = set()
        if self._eq_panel is not None and not is_bypassed(self._eq_panel.current_params()):
            active.add("eq")
        if self._compressor_panel is not None and self._compressor_panel.current_params().enabled:
            active.add("compressor")
        if self._deesser_panel is not None and not is_deesser_bypassed(self._deesser_panel.current_params()):
            active.add("deesser")
        if self._modify_eq_panel is not None and not is_modify_eq_bypassed(self._modify_eq_panel.current_params()):
            active.add("modify_eq")
        if self._la2a_panel is not None and not is_la2a_bypassed(self._la2a_panel.current_params()):
            active.add("la2a")
        if self._reverb_panel is not None and not is_reverb_bypassed(self._reverb_panel.current_params()):
            active.add("reverb")
        if self._saturation_panel is not None and not is_saturation_bypassed(self._saturation_panel.current_params()):
            active.add("saturation")
        for key, vst in self._vsts.items():
            # VST 沒有「參數中性＝沒效果」的判斷，開著（而且沒有出錯）就算
            if vst.panel.is_enabled() and not (vst.processor is not None and vst.processor.error):
                active.add(key)
        return active

    # ── 一鍵開關所有插件（開發者視窗，2026-10-28） ─────────

    def plugin_switch_counts(self) -> tuple[int, int]:
        """(開著的插件數, 插件總數)，開發者視窗顯示用。"""
        panels = [self._panel_for(k) for k in self._chain_order]
        panels = [p for p in panels if p is not None]
        return sum(1 for p in panels if p.is_enabled()), len(panels)

    def toggle_all_plugins(self) -> bool:
        """有任何一個插件開著 → 全部旁通（記住原本開著哪些）；全部都旁通 → 把剛才記住的那些開回來（沒有記錄
        就全部打開）。跟使用者一個一個按電源鈕一樣（推進引擎、更新摘要／外框；播放中切換有交叉淡化）。
        回傳之後是不是有插件開著。給開發者視窗做「全部旁通 vs 原本的設定」A/B 比較用。"""
        panels = {k: self._panel_for(k) for k in self._chain_order}
        panels = {k: p for k, p in panels.items() if p is not None}
        on = [k for k, p in panels.items() if p.is_enabled()]
        if on:
            self._all_off_memory = on
            for panel in panels.values():
                panel.set_enabled(False)
            return False
        restore = [k for k in self._all_off_memory if k in panels] or list(panels)
        self._all_off_memory = []
        for key in restore:
            panels[key].set_enabled(True)
        return True

    def _on_play_toggle(self, want_playing: bool) -> None:
        if self._engine is None:
            return
        if want_playing:
            try:
                self._engine.play()
            except PlaybackEngineError as exc:
                self._transport.set_playing(False)
                self._transport.set_error(str(exc))
                return
            self._transport.set_error("")
            self._start_polling()
        else:
            self._engine.pause()
            self._stop_polling()
            self._reset_meters()
            # 暫停後「聽到的位置」＝引擎位置（輸出緩衝已經播完），播放頭停在聲音停下來的地方
            pos = self._engine.audible_position_seconds()
            self._transport.set_time(pos, self._engine.total_seconds())
            for lane in self._lanes.values():
                lane.set_playhead(pos)
        self._transport.set_playing(want_playing)

    # ── 跟隨 Windows 預設輸出 ───────────────────────────

    def _watch_default_output(self) -> None:
        if self._media_devices is not None or QMediaDevices is None:
            return
        self._media_devices = QMediaDevices(self)
        self._default_output_id = _default_output_id()
        self._media_devices.audioOutputsChanged.connect(self._on_audio_outputs_changed)

    def _on_audio_outputs_changed(self) -> None:
        """輸出裝置清單或預設裝置變了。只有「預設輸出真的換了」且正在播放、且設定是跟隨
        系統預設時才需要重開 stream；其他裝置插拔（例如多了一顆麥克風）不理它。"""
        new_id = _default_output_id()
        if new_id == self._default_output_id:
            return
        self._default_output_id = new_id
        if self._follow_pending or not self._should_follow_default():
            return
        self._follow_pending = True
        QTimer.singleShot(DEFAULT_OUTPUT_SWITCH_DELAY_MS, self._follow_default_output)

    def _should_follow_default(self) -> bool:
        return (
            self._engine is not None
            and self._engine.is_playing()
            and self._engine.follows_system_default()
        )

    def _follow_default_output(self) -> None:
        self._follow_pending = False
        if not self._should_follow_default():
            return
        try:
            self._engine.restart_on_default_change()
        except PlaybackEngineError as exc:
            self._stop_polling()
            self._transport.set_playing(False)
            self._transport.set_error(str(exc))
            return
        self._transport.set_error("")

    def _start_polling(self) -> None:
        self._timer.start()
        self._meter_timer.start()
        _freeze_gc_during_playback(True)

    def _stop_polling(self) -> None:
        self._timer.stop()
        self._meter_timer.stop()
        _freeze_gc_during_playback(False)

    def _reset_meters(self) -> None:
        """播放停止時所有錶立刻歸零（不走緩降），不要卡在半空中。EQ 的頻譜例外：0.5 秒內落下
        （`release_spectrum()`，2026-11-30 使用者要求）。"""
        for slot in self._lanes:
            self._summary.reset_level(slot)
        if self._compressor_panel is not None:
            self._compressor_panel.reset_meter()
        if self._deesser_panel is not None:
            self._deesser_panel.reset_meters()
        if self._la2a_panel is not None:
            self._la2a_panel.reset_meters()
        for panel in self._spectrum_panels().values():
            panel.release_spectrum()

    def _spectrum_panels(self) -> dict:
        """有即時頻譜的面板（兩種 EQ）：處理器 key → 面板。"""
        panels = {"eq": self._eq_panel, "modify_eq": self._modify_eq_panel}
        return {key: panel for key, panel in panels.items() if panel is not None}

    def _update_spectra(self, values: dict) -> None:
        """打開著的 EQ 面板畫「現在聽到的」處理後頻譜（一次只會開一個；收合的不算，省 CPU）。"""
        for key, panel in self._spectrum_panels().items():
            if panel.isVisible():
                panel.update_spectrum(self._spectrum_taps.get(key), values.get((METER_SPECTRUM, "vocal", key)))

    def _on_meter_tick(self) -> None:
        """~16ms 一次，餵所有的錶（混音摘要兩軌電平、1176 GR、De-Esser、LA-2A）、EQ 的即時頻譜跟播放頭。

        數值來自引擎的「已出聲」時間軸（`drain_audible_meters()`）：只拿**聲音已經出來**的
        block，所以錶跟耳朵聽到的同步，不會比聲音早一個輸出延遲（舊做法直接讀 DSP 當下
        狀態，實測錶比聲音早 ~200ms）；而且是兩次更新之間所有 block 的最大值，短促的峰值
        不會漏掉。某個欄位沒有值＝那段期間該處理器沒在處理（靜音／不在音軌範圍），當成
        沒訊號，錶依自己的彈道落下。播放頭是「現在聽到的位置」（`audible_position_seconds()`），
        放在這裡跟錶一起 60fps 更新（舊版 60ms 才動一次，平均落後聲音 ~36ms）。"""
        if self._engine is None:
            return
        now = time.perf_counter() + _METER_LOOKAHEAD_SEC
        pos = self._engine.audible_position_seconds(now)
        for lane in self._lanes.values():
            lane.set_playhead(pos)
        values = self._engine.drain_audible_meters(now) or {}
        for slot in self._lanes:
            self._summary.update_level(slot, values.get((METER_LEVEL, slot), MIN_LEVEL_DB))
        if self._compressor_panel is not None:
            self._compressor_panel.update_gain_reduction(values.get((METER_COMP_GR, "vocal"), 0.0))
        if self._deesser_panel is not None:
            self._deesser_panel.update_meters(
                values.get((METER_DEESS_GR, "vocal"), 0.0),
                values.get((METER_DEESS_LEVEL, "vocal"), MIN_LEVEL_DB),
            )
        if self._la2a_panel is not None:
            self._la2a_panel.update_meters(
                values.get((METER_LA2A_GR, "vocal"), 0.0),
                values.get((METER_LA2A_LEVEL, "vocal"), MIN_LEVEL_DB),
            )
        self._update_spectra(values)

    def _on_poll(self) -> None:
        """60ms 一次：時間文字（分:秒，不必更快），以及自然播完的收尾。位置是「現在聽到的位置」
        （`audible_position_seconds()`），不是引擎已經算到的位置（那個比聲音超前一個輸出延遲）。
        自然播完時，等最後幾個 block 的聲音真的出完（`is_output_active()`）才把播放鈕切回
        「播放」、錶歸零，播放頭回到開頭（2026-10-29，V1.6.3：下次按播放從頭開始；使用者按暫停走
        `_on_play_toggle()`，停在原地，不會到這裡）。播放中的播放頭在 `_on_meter_tick` 更新。
        2026-11-03 起引擎開著循環播放（`PlaybackEngine.loop`），播到結尾直接接回開頭、不會停，所以平常
        不會走到這個收尾；stream 被別的原因停掉時照舊收尾。

        也順便跑引擎的斷音安全網（`raise_latency_if_underrun()`）：這台電腦如果在目前的輸出
        延遲下還是會斷音，自動加大延遲並重開 stream。"""
        if self._engine is None:
            return
        now = time.perf_counter()
        pos = self._engine.audible_position_seconds(now)
        self._transport.set_time(pos, self._engine.total_seconds())
        if not self._engine.is_output_active(now):
            self._stop_polling()
            self._transport.set_playing(False)
            self._reset_meters()
            self._on_seek_requested(0.0)  # 播放頭、時間文字一起回到 0
            return
        try:
            self._engine.raise_latency_if_underrun()
        except PlaybackEngineError as exc:
            self._stop_polling()
            self._transport.set_playing(False)
            self._transport.set_error(str(exc))
            self._reset_meters()

    # ── 匯出音訊（`MixPage` 的「匯出音訊」按鈕，2026-10-27） ──────────

    def has_engine(self) -> bool:
        return self._engine is not None

    def is_vst_editor_open(self) -> bool:
        return self._editor_key is not None

    def run_after_vst_editor(self, fn) -> None:
        """原廠介面開著：請它關掉，`show_editor()` 回來之後再做 `fn`。"""
        self._run_after_editor(fn)

    def prepare_for_export(self) -> None:
        """匯出前先暫停播放：匯出跟播放共用同一個 VST 插件實體，不能兩邊同時處理。"""
        if self._engine is not None and self._engine.is_playing():
            self._on_play_toggle(False)

    def build_export_engine(self) -> PlaybackEngine | None:
        """匯出音訊用的一份獨立引擎（見 `ui.audio_export`）：音軌資料／音量推桿／靜音／偏移／處理順序照現在的
        混音，各效果器掛上面板目前的參數——內建效果器是全新的實體（從頭開始，跟從 0 秒開始播一樣），VST 包同一個
        插件實體（所以 `prepare_for_export()` 要先暫停播放；匯出期間 `MixPage` 的進度視窗擋住其他操作）。
        出錯被自動旁通的 VST 匯出時也是旁通。block 大小跟播放一樣（見 `ui.audio_export` 模組說明）。"""
        live = self._engine
        if live is None:
            return None
        engine = live.offline_copy()
        setters = {
            "eq": engine.set_eq_params, "compressor": engine.set_compressor_params,
            "deesser": engine.set_deesser_params, "modify_eq": engine.set_modify_eq_params,
            "la2a": engine.set_la2a_params, "reverb": engine.set_reverb_params,
            "saturation": engine.set_saturation_params,
        }
        for key, setter in setters.items():
            panel = self._panel_for(key)
            if panel is not None:
                setter("vocal", panel.current_params())
        for key, vst in self._vsts.items():
            failed = vst.processor is not None and bool(vst.processor.error)
            processor = VstProcessor(vst.plugin, engine.sample_rate, enabled=vst.panel.is_enabled() and not failed)
            processor.reset()
            engine.add_vst("vocal", key, processor)
        engine.set_chain_order("vocal", self._chain_order)
        return engine

    def finish_export(self) -> None:
        """匯出結束（完成／取消／失敗）：插件裡留著的是歌曲結尾的狀態，下一次播放當作位置不連續、先清掉。"""
        if self._engine is not None:
            self._engine.invalidate_continuity()

    # ── 存檔／讀取已存專案：讀取或套用目前的音量/靜音/offset/EQ狀態 ──────

    def get_state(self) -> dict:
        """回傳目前音軌狀態（音量/靜音/offset，人聲軌另外含刪減EQ與五個效果器的
        參數），給`MixPage`存專案用。`load_tracks()`呼叫過後才有意義；沒呼叫過的話
        回傳的是元件建構時的預設值，存起來雖然沒意義但不會出錯。

        人聲軌的效果器欄位：`vocal.eq`（刪減EQ）／`vocal.compressor`（1176）／
        `vocal.deesser`／`vocal.modify_eq`（修飾EQ）／`vocal.la2a`／`vocal.reverb`，
        值都是對應`*Params` dataclass 的`asdict()`。**2026-10-04 規則（CLAUDE.md
        「開發慣例」）：之後新增任何可調參數，要在同一次實作內一併接進這裡與
        `apply_state()`。**
        """
        state: dict = {}
        for slot in ("instrumental", "vocal"):
            state[slot] = {
                "volume_db": self._headers[slot].get_volume_db(),
                "muted": self._headers[slot].get_muted(),
                "offset_sec": self._lanes[slot].get_offset(),
            }
        if self._eq_panel is not None:
            state["vocal"]["eq"] = asdict(self._eq_panel.current_params())
        if self._compressor_panel is not None:
            state["vocal"]["compressor"] = asdict(self._compressor_panel.current_params())
        if self._deesser_panel is not None:
            state["vocal"]["deesser"] = asdict(self._deesser_panel.current_params())
        if self._modify_eq_panel is not None:
            state["vocal"]["modify_eq"] = asdict(self._modify_eq_panel.current_params())
        if self._la2a_panel is not None:
            state["vocal"]["la2a"] = asdict(self._la2a_panel.current_params())
        if self._reverb_panel is not None:
            state["vocal"]["reverb"] = asdict(self._reverb_panel.current_params())
        if self._saturation_panel is not None:  # 2026-10-24；2026-11-10 起只存旋鈕＋開關（LOW 的細部參數不給學員調）
            state["vocal"]["saturation"] = self._saturation_panel.saved_state()
        # 2026-10-20：處理順序＋VST（插件路徑、開關、插件自己的 state＋參數 raw 值）
        state["vocal"]["chain"] = list(self._chain_order)
        vsts = []
        for key, vst in self._vsts.items():
            entry = {
                "id": key[len(VST_KEY_PREFIX):],
                "path": vst.info.path,
                "plugin_name": vst.info.plugin_name,
                "load_path": vst.info.load_path,
                "name": vst.info.name,
                "vendor": vst.info.vendor,
                "enabled": vst.panel.is_enabled(),
            }
            try:
                entry.update(capture_state(vst.plugin))
            except Exception:  # noqa: BLE001 - 讀不到狀態也要能存其他東西
                pass
            vsts.append(entry)
        state["vocal"]["vsts"] = vsts
        return state

    def apply_state(self, state: dict) -> None:
        """`load_tracks()`之後呼叫，把已存專案的音量/靜音/offset/各效果器參數套用回
        UI＋引擎（開啟已存專案時使用）。缺少的欄位維持`load_tracks()`剛設好的預設值，
        不強制要求存檔內容完整（例如舊版存檔沒有壓縮器/去齒音等欄位一樣要能開）。"""
        for slot in ("instrumental", "vocal"):
            track_state = state.get(slot) or {}
            header = self._headers[slot]
            if "volume_db" in track_state:
                header.set_volume_db(track_state["volume_db"])
            if "muted" in track_state:
                header.set_muted(bool(track_state["muted"]))
            if "offset_sec" in track_state:
                offset = float(track_state["offset_sec"])
                self._lanes[slot].set_offset(offset)
                self._on_offset_changed(slot, offset)

        eq_state = (state.get("vocal") or {}).get("eq")
        if eq_state and self._eq_panel is not None:
            # 2026-08-21改版：刪減EQ從3段(highpass/boxy/presence)換成4段
            # (highpass/mud/nasal/attack)，欄位名稱也跟著換了。舊格式存檔（用舊
            # 欄位名）打開時，這裡的valid_keys篩選會讓所有欄位都對不上、filtered
            # 變空字典，`SurgicalEQParams(**{})`退回全部預設值——優雅降級成
            # 「這個舊專案的EQ沒有還原」，不會crash，也不用特別寫欄位名稱轉換邏輯。
            valid_keys = {
                "highpass_hz",
                "mud_hz", "mud_gain_db", "mud_q",
                "nasal_hz", "nasal_gain_db", "nasal_q",
                "attack_hz", "attack_gain_db", "attack_q",
            }
            filtered: dict = {k: float(v) for k, v in eq_state.items() if k in valid_keys}
            if "enabled" in eq_state:  # 2026-10-20 統一開關；舊存檔沒有這欄＝開著
                filtered["enabled"] = bool(eq_state["enabled"])
            self._eq_panel.apply_saved_params(SurgicalEQParams(**filtered))

        # 其餘五個效果器：缺欄位（舊存檔）→ 整段跳過，維持`load_tracks()`剛設好的
        # 預設值；欄位內容壞掉（型別錯誤／NaN／不認得的模式）→ 只丟掉那個欄位，
        # 其餘照常還原，不會 crash。
        vocal_state = state.get("vocal") or {}
        if self._compressor_panel is not None and "compressor" in vocal_state:
            params = _params_from_saved(
                Compressor1176Params, vocal_state["compressor"], {"ratio": tuple(RATIO_LABELS)}
            )
            self._compressor_panel.apply_saved_params(params)
        if self._deesser_panel is not None and "deesser" in vocal_state:
            params = _params_from_saved(
                DeEsserParams, vocal_state["deesser"], {"mode": DEESS_MODES}
            )
            self._deesser_panel.apply_saved_params(params)
        if self._modify_eq_panel is not None and "modify_eq" in vocal_state:
            params = _params_from_saved(ModifyEQParams, vocal_state["modify_eq"])
            self._modify_eq_panel.apply_saved_params(params)
        if self._la2a_panel is not None and "la2a" in vocal_state:
            params = _params_from_saved(
                LA2AParams, vocal_state["la2a"], {"mode": LA2A_MODES}
            )
            self._la2a_panel.apply_saved_params(params)
        if self._reverb_panel is not None and "reverb" in vocal_state:
            params = _params_from_saved(
                ReverbParams, vocal_state["reverb"], {"reverb_type": REVERB_TYPES}
            )
            self._reverb_panel.apply_saved_params(params)
        if self._saturation_panel is not None and "saturation" in vocal_state:
            # 2026-11-04 加了 LOW 旋鈕；舊存檔沒有 → 預設 0。其他 low_* 欄位（試做時存過）只取旋鈕跟開關，見 `apply_saved_params()`
            saved = vocal_state["saturation"]
            saved = {k: v for k, v in saved.items() if k in _SaturationPanel.SAVED_FIELDS} if isinstance(saved, dict) else {}
            self._saturation_panel.apply_saved_params(_params_from_saved(SaturationParams, saved))

        # 處理順序＋VST：專案決定整條鏈——舊存檔（沒有這兩欄）＝預設順序、沒有 VST
        self._apply_chain_state(vocal_state.get("vsts"), vocal_state.get("chain"))

    def _apply_chain_state(self, vsts_state, chain_state) -> None:
        if self._editor_key is not None:  # 原廠介面開著：等它關掉再換插件
            self._run_after_editor(lambda: self._apply_chain_state(vsts_state, chain_state))
            return
        for key in list(self._vsts):
            self._drop_vst(key)
        missing: list[str] = []
        for entry in vsts_state if isinstance(vsts_state, list) else []:
            if not isinstance(entry, dict) or not entry.get("path"):
                continue
            info = VstInfo(
                path=str(entry.get("path", "")), plugin_name=str(entry.get("plugin_name", "") or ""),
                load_path=str(entry.get("load_path", "") or ""), name=str(entry.get("name", "") or ""),
                vendor=str(entry.get("vendor", "") or ""),
            )
            raw_id = str(entry.get("id", ""))
            key = VST_KEY_PREFIX + raw_id if raw_id and set(raw_id) <= _VST_ID_CHARS else None
            try:
                self.add_vst(info, key=key, state=entry, enabled=bool(entry.get("enabled", True)), emit=False)
            except VstLoadError:
                missing.append(info.name or info.path)
        order = chain_state if isinstance(chain_state, list) else list(BUILTIN_CHAIN)
        self._chain_order = []  # 讓 set_chain_order() 一定重設（含新加的 VST）
        self.set_chain_order([str(k) for k in order])
        self._refresh_active_effects()
        self.chain_changed.emit()
        if missing:
            self._transport.set_error(f"找不到或無法載入 VST：{'、'.join(missing)}（已從處理順序略過）")

    # ── 清理 ────────────────────────────────────────────

    def shutdown(self) -> None:
        self.close_vst_editor()
        self._stop_polling()
        if self._engine is not None:
            self._engine.pause()
