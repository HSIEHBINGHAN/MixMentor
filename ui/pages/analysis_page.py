"""
「混音分析」頁（側邊欄，2026-10-30）：最近一次混音分析的詳細結果。2026-11-02 起可以切換專案（每個專案存最近一次）、
一個部分一頁翻頁，見 `AnalysisPage`。

分析本身在「開始混音」頁做（頂端的「🔍 混音分析」或 AI 助理的「分析我的混音」），做完由 AI 助理報告、給建議；
這一頁只負責把**數字攤開來看**：
- 頂端：專案、分析時間、歌曲長度；「AI 建議」（回到混音頁打開 AI 助理）、「重新分析」。
- 整首混音：響度／峰值四個數字、各狀態幾項。
- AI 助理的分析報告（有的話）：總評＋建議清單。
- 處理後的人聲七個面向，一項一張卡：這是什麼、數值、參考範圍量尺（`_RangeGauge`）、結果說明；遮蔽有頻段長條
  （`_MaskingChart`），音色有 1/3 八度頻譜（`_ToneChart`）。
- 錄音檢查（原始人聲）：每一項的狀態、數值、說明、位置（破音／噴麥的時間）。

資料來源是 `MixPage`（`analysis_record()`／`project_name()`／`can_analyze()`）：`MixPage.analysis_changed` 時
`set_record()`，每次導覽進來（`on_activated()`）也重新讀一次。這頁沒有自己的狀態要存（分析結果跟著專案存，見
`ui.ai_advisor.AdviceRecord`）。

圖照 dataviz 的規則：細的線和長條、圓角資料端、格線和座標淡化、文字用文字色（不用資料色）、狀態一定附文字標籤、
滑鼠停在圖上有提示。遮蔽圖兩個方向用 App 的軌道色（人聲紫、伴奏藍）＋方向＋圖例文字，不只靠顏色。
"""

from __future__ import annotations

import math
from datetime import datetime

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QKeySequence, QPainter, QPainterPath, QPen, QShortcut
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QScrollArea,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from .. import project_store, theme, widgets
from ..ai_advisor import AdviceRecord
from ..mix_analysis import (
    GR_ACTIVE_DB,
    MASKING_WARN_DB,
    RESONANCE_WARN_DB,
    STATUS_HIGH,
    STATUS_LABELS,
    STATUS_LOW,
    STATUS_NA,
    STATUS_OK,
    STATUS_WARN,
    Finding,
    is_idle,
    la2a_start_text,
)

# ── 狀態（文字＋符號＋顏色，不只靠顏色） ─────────────

STATUS_COLORS = {
    STATUS_OK: theme.ACCENT2,
    STATUS_LOW: theme.STATUS_PROGRESS_TEXT,
    STATUS_HIGH: theme.STATUS_PROGRESS_TEXT,
    STATUS_WARN: theme.DANGER_TEXT,
    STATUS_NA: theme.TEXT_MUTED,
}
STATUS_ICONS = {STATUS_OK: "✓", STATUS_LOW: "↓", STATUS_HIGH: "↑", STATUS_WARN: "⚠", STATUS_NA: "—"}
_SIGNED_FINDINGS = {"level", "masking", "esses"}  # 「比…大／小多少」的差值才帶正負號


def status_chip(status: str) -> QLabel:
    color = STATUS_COLORS.get(status, theme.TEXT_MUTED)
    chip = QLabel(f"{STATUS_ICONS.get(status, '')} {STATUS_LABELS.get(status, status)}".strip())
    chip.setStyleSheet(
        f"color: {color}; border: 1px solid {color}; border-radius: 8px; padding: 1px 8px; "
        f"font-size: {theme.fs(14)}px; background: transparent;"
    )
    return chip


def value_text(f: Finding) -> str:
    """數值＋單位（面板上的寫法）；量不到是空字串。"""
    if f.value is None or (isinstance(f.value, float) and not math.isfinite(f.value)):
        return ""
    unit = "" if not f.unit else f.unit if f.unit == "%" else f" {f.unit}"
    if f.unit == "處":
        return f"{int(round(f.value))}{unit}"
    signed = f.unit == "dB" and f.key in _SIGNED_FINDINGS
    return f"{f.value:+.1f}{unit}" if signed else f"{f.value:.1f}{unit}"


def format_time(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    return f"{total // 60:02d}:{total % 60:02d}"


# 每一項「這是什麼」（教學用，量法見 `ui.mix_analysis` 各函式）
FINDING_EXPLAIN = {
    "level": "人聲跟伴奏聽起來的音量差（K 加權響度，跟 LUFS 同一種量法），只算人聲在唱的時候。正的＝人聲比較大。",
    "masking": "人聲和伴奏在各頻段的音量差。負的＝那一段伴奏比較大，人聲容易被蓋住。"
               "只判斷 1～5 kHz（清晰度、咬字），其他頻段列出來參考。",
    "tone": "人聲 250 Hz～8 kHz 的高低頻比例：每升高一個八度，音量變化幾 dB。越負聲音越悶，越接近 0 越亮。"
            "另外找比周圍特別突出的共鳴頻率。",
    "dynamics": "句子之間的大小聲差：每 0.4 秒一段，大聲的段落和小聲的段落差多少。壓縮越多，差距越小。",
    "esses": "ㄙ、ㄘ、ㄕ 這類齒音聽起來比母音大多少。太大會刺耳，太小咬字會不清楚。",
    "width": "人聲左右分開的程度（側聲道 ÷ 中聲道）。人聲本身是單聲道，寬度主要來自殘響。",
    "space": "句子唱完 100～150 毫秒後，殘響比句尾小多少。越接近 0，殘響越多。",
}
RECORDING_EXPLAIN = {
    "clipping": "錄音時聲音太大、波形被削平的地方",
    "rec_level": "原始錄音的音量",
    "noise": "句子之間空白處的雜音",
    "hum": "50／60 Hz 的電源干擾聲",
    "plosives": "ㄅ、ㄆ 這類氣音打到麥克風的低頻爆音",
    "bandwidth": "錄音的高頻到哪裡（手機錄音、壓縮檔會比較窄）",
    "room": "錄音本身帶的房間回音",
}
RANGE_NOTE = ("參考範圍是用 MixMentor 的效果器在範例人聲上校準的經驗值，不是硬性標準；在範圍外不一定不好聽，"
              "以你的耳朵為準。")


def _font(size: int = 14, bold: bool = False) -> QFont:
    font = QFont(theme.FONT_FAMILY)
    font.setPixelSize(theme.fs(size))
    font.setBold(bold)
    return font


def _color(hex_color: str, alpha: float = 1.0) -> QColor:
    c = QColor(hex_color)
    c.setAlphaF(alpha)
    return c


def _label(text: str, color: str = theme.TEXT_SECONDARY, size: int = 15, bold: bool = False,
           wrap: bool = True) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(wrap)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setStyleSheet(
        f"color: {color}; font-size: {theme.fs(size)}px; background: transparent; border: none;"
        f"{' font-weight: bold;' if bold else ''}"
    )
    return label


def _card(radius: int = 16) -> tuple[QFrame, QVBoxLayout]:
    card = widgets.styled_frame(
        f"background-color: {theme.PANEL}; border: 1px solid {theme.BORDER}; border-radius: {radius}px;"
    )
    layout = QVBoxLayout(card)
    layout.setContentsMargins(20, 16, 20, 16)
    layout.setSpacing(8)
    return card, layout


def _clear_layout(layout: QLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())


# ── 圖 ────────────────────────────────────────────────

class _RangeGauge(QWidget):
    """一條橫的量尺：參考範圍（淡薄荷綠的一段）＋數值（狀態色的圓點，上面寫數字）；有熱門中位數的話畫一條虛線。"""

    HEIGHT = 72
    _SIDE = 16
    _TRACK_Y = 36

    def __init__(self, value: float, target: tuple, unit: str, status: str, reference: float | None = None,
                 text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.value = float(value)
        self.target = (float(target[0]), float(target[1]))
        self.reference = reference
        self.unit = unit
        self.status = status
        self._text = text or f"{self.value:g}"
        self.setFixedHeight(self.HEIGHT)
        self.setMinimumWidth(240)
        self.setMouseTracking(True)
        lo, hi = self.target
        span = max(hi - lo, 1e-6)
        points = [lo, hi, self.value] + ([float(reference)] if reference is not None else [])
        self.domain = (min(lo - 0.6 * span, min(points) - 0.15 * span),
                       max(hi + 0.6 * span, max(points) + 0.15 * span))

    def x_for(self, v: float) -> float:
        d0, d1 = self.domain
        return self._SIDE + (v - d0) / (d1 - d0) * (self.width() - 2 * self._SIDE)

    def marker_center(self) -> QPointF:
        return QPointF(self.x_for(self.value), self._TRACK_Y)

    def band_rect(self) -> QRectF:
        x0, x1 = self.x_for(self.target[0]), self.x_for(self.target[1])
        return QRectF(x0, self._TRACK_Y - 6, x1 - x0, 12)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        y = self._TRACK_Y
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_color(theme.BORDER))
        p.drawRoundedRect(QRectF(self._SIDE, y - 3, self.width() - 2 * self._SIDE, 6), 3, 3)
        band = self.band_rect()
        p.setBrush(_color(theme.ACCENT2, 0.30))
        p.drawRoundedRect(band, 4, 4)
        p.setFont(_font(14))
        fm = p.fontMetrics()
        unit = f" {self.unit}" if self.unit and self.unit != "%" else self.unit
        range_text = f"參考範圍 {self.target[0]:g} ~ {self.target[1]:g}{unit}"
        tw = fm.horizontalAdvance(range_text)
        tx = max(0.0, min(band.center().x() - tw / 2, self.width() - tw))
        p.setPen(_color(theme.TEXT_MUTED))
        p.drawText(QPointF(tx, y + 12 + fm.ascent()), range_text)
        if self.reference is not None:
            pen = QPen(_color(theme.TEXT_SECONDARY), 2, Qt.PenStyle.DashLine)
            p.setPen(pen)
            rx = self.x_for(float(self.reference))
            p.drawLine(QPointF(rx, y - 10), QPointF(rx, y + 10))
        c = self.marker_center()
        p.setPen(QPen(_color(theme.PANEL), 2))  # 2px 底色外圈：疊在範圍色塊上也分得開
        p.setBrush(_color(STATUS_COLORS.get(self.status, theme.TEXT_SECONDARY)))
        p.drawEllipse(c, 7, 7)
        p.setFont(_font(14, bold=True))
        fm = p.fontMetrics()
        vw = fm.horizontalAdvance(self._text)
        vx = max(0.0, min(c.x() - vw / 2, self.width() - vw))
        p.setPen(_color(theme.TEXT_PRIMARY))
        p.drawText(QPointF(vx, y - 13), self._text)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        unit = f" {self.unit}" if self.unit and self.unit != "%" else self.unit
        tip = f"數值 {self._text}；參考範圍 {self.target[0]:g} ~ {self.target[1]:g}{unit}"
        if self.reference is not None:
            tip += f"；熱門中位數 {self.reference:g}{unit}（虛線）"
        QToolTip.showText(event.globalPosition().toPoint(), tip, self)


class _MaskingChart(QWidget):
    """遮蔽：每個頻段一條從 0 往左右長的長條（人聲比伴奏多少 dB）。往右＝人聲比較大（紫）、往左＝伴奏比較大（藍）；
    不判斷的頻段淡一點；-8 dB 那裡一條虛線（再往左就「要注意」）。"""

    ROW = 30
    _LABEL_W = 170
    _VALUE_W = 70
    _LEGEND_H = 30

    def __init__(self, bands: list, warn_below: float = MASKING_WARN_DB, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.bands = [b for b in bands if isinstance(b, dict) and "vocal_minus_backing_db" in b]
        self.warn_below = warn_below
        values = [abs(float(b["vocal_minus_backing_db"])) for b in self.bands] + [abs(warn_below)]
        self.scale = max(12.0, math.ceil((max(values) + 2.0) / 6.0) * 6.0)
        self.setFixedHeight(self.ROW * max(1, len(self.bands)) + self._LEGEND_H + 6)
        self.setMinimumWidth(420)
        self.setMouseTracking(True)

    def _plot(self) -> tuple[float, float]:
        left = self._LABEL_W + self._VALUE_W
        right = self.width() - self._VALUE_W
        return left, right

    def x_for(self, v: float) -> float:
        left, right = self._plot()
        return left + (v + self.scale) / (2 * self.scale) * (right - left)

    def bar_rect(self, i: int) -> QRectF:
        v = float(self.bands[i]["vocal_minus_backing_db"])
        x0, x1 = self.x_for(0.0), self.x_for(v)
        y = i * self.ROW + (self.ROW - 12) / 2
        return QRectF(min(x0, x1), y, max(abs(x1 - x0), 2.0), 12)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        n = len(self.bands)
        rows_h = self.ROW * n
        p.setFont(_font(14))
        fm = p.fontMetrics()
        zero = self.x_for(0.0)
        warn = self.x_for(self.warn_below)
        p.setPen(QPen(_color(theme.DANGER_TEXT, 0.7), 1.5, Qt.PenStyle.DashLine))
        p.drawLine(QPointF(warn, 0), QPointF(warn, rows_h))
        for i, band in enumerate(self.bands):
            v = float(band["vocal_minus_backing_db"])
            judged = bool(band.get("judged"))
            cy = i * self.ROW + self.ROW / 2
            name = f"{band.get('band', '')} {band.get('role', '')}"
            p.setPen(_color(theme.TEXT_PRIMARY if judged else theme.TEXT_MUTED))
            p.drawText(QRectF(0, i * self.ROW, self._LABEL_W - 8, self.ROW),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                       fm.elidedText(name, Qt.TextElideMode.ElideRight, self._LABEL_W - 8))
            rect = self.bar_rect(i)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_color(theme.ACCENT if v >= 0 else theme.ACCENT_BLUE, 1.0 if judged else 0.45))
            p.drawRoundedRect(rect, 4, 4)
            text = f"{v:+.1f} dB"
            p.setPen(_color(theme.TEXT_SECONDARY))
            if v >= 0:
                p.drawText(QPointF(rect.right() + 6, cy + fm.ascent() / 2 - 2), text)
            else:
                p.drawText(QPointF(rect.left() - 6 - fm.horizontalAdvance(text), cy + fm.ascent() / 2 - 2), text)
        p.setPen(QPen(_color(theme.TEXT_MUTED), 1))
        p.drawLine(QPointF(zero, 0), QPointF(zero, rows_h))
        # 圖例（兩個方向＝兩個系列）：色塊＋文字
        ly = rows_h + 8
        left, right = self._plot()
        for x, color, text, align_right in ((left, theme.ACCENT_BLUE, "← 伴奏比較大", False),
                                            (right, theme.ACCENT, "人聲比較大 →", True)):
            tw = fm.horizontalAdvance(text)
            sx = x - tw - 18 if align_right else x
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_color(color))
            p.drawRoundedRect(QRectF(sx, ly + 4, 12, 12), 3, 3)
            p.setPen(_color(theme.TEXT_SECONDARY))
            p.drawText(QPointF(sx + 18, ly + 4 + fm.ascent() - 2), text)
        warn_text = f"虛線：{self.warn_below:g} dB（再往左要注意）"
        p.setPen(_color(theme.TEXT_MUTED))
        tw = fm.horizontalAdvance(warn_text)
        p.drawText(QPointF((left + right) / 2 - tw / 2, ly + 4 + fm.ascent() - 2), warn_text)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        i = int(event.position().y() // self.ROW)
        if 0 <= i < len(self.bands):
            b = self.bands[i]
            v = float(b["vocal_minus_backing_db"])
            side = "人聲比伴奏大" if v >= 0 else "伴奏比人聲大"
            tip = f"{b.get('band', '')}（{b.get('role', '')}）：{side} {abs(v):.1f} dB"
            if not b.get("judged"):
                tip += "（這段只列出來，不判斷）"
            QToolTip.showText(event.globalPosition().toPoint(), tip, self)
        else:
            QToolTip.hideText()


class _ToneChart(QWidget):
    """音色：1/3 八度頻帶的音量（相對 500 Hz～2 kHz 平均）一條線；虛線是 250 Hz～8 kHz 的斜率；共鳴突出到「要注意」時
    在那個頻率畫一條直線。滑鼠停著：十字線＋那個頻帶的數字。"""

    HEIGHT = 230
    _MARGIN = (52, 16, 16, 30)   # 左（dB 刻度）、上、右、下（頻率刻度）
    _F_RANGE = (100.0, 12500.0)
    _TICKS = ((125, "125"), (250, "250"), (500, "500"), (1000, "1k"), (2000, "2k"), (4000, "4k"), (8000, "8k"))

    def __init__(self, details: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        bands = details.get("bands") or {}
        self.points = sorted((float(k), float(v)) for k, v in bands.items()
                             if _finite(k) and _finite(v) and self._F_RANGE[0] <= float(k) <= self._F_RANGE[1])
        self.slope = details.get("slope_db_per_oct")
        self.resonance = (details.get("resonance_hz"), details.get("resonance_db"))
        values = [v for _f, v in self.points] or [0.0]
        self.y_range = (min(-24.0, math.floor((min(values) - 3) / 6) * 6), max(6.0, math.ceil((max(values) + 3) / 6) * 6))
        self.fit = self._fit_line()
        self.hover: int | None = None
        self.setFixedHeight(self.HEIGHT)
        self.setMinimumWidth(420)
        self.setMouseTracking(True)

    def _fit_line(self):
        """250 Hz～8 kHz 的最小平方直線（dB 對 log2 頻率），畫虛線用；點太少回傳 None。"""
        pts = [(math.log2(f), v) for f, v in self.points if 250 <= f <= 8000]
        if len(pts) < 3:
            return None
        n = len(pts)
        mx, my = sum(x for x, _ in pts) / n, sum(y for _, y in pts) / n
        sxx = sum((x - mx) ** 2 for x, _ in pts)
        if sxx <= 0:
            return None
        slope = sum((x - mx) * (y - my) for x, y in pts) / sxx
        return slope, my - slope * mx

    def plot_rect(self) -> QRectF:
        left, top, right, bottom = self._MARGIN
        return QRectF(left, top, max(1, self.width() - left - right), max(1, self.height() - top - bottom))

    def x_for(self, f: float) -> float:
        r = self.plot_rect()
        lo, hi = (math.log2(v) for v in self._F_RANGE)
        return r.left() + (math.log2(max(f, 1.0)) - lo) / (hi - lo) * r.width()

    def y_for(self, db: float) -> float:
        r = self.plot_rect()
        lo, hi = self.y_range
        return r.bottom() - (db - lo) / (hi - lo) * r.height()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.plot_rect()
        p.setFont(_font(14))
        fm = p.fontMetrics()
        lo, hi = self.y_range
        db = lo
        while db <= hi + 1e-6:
            y = self.y_for(db)
            p.setPen(QPen(_color(theme.BORDER if db != 0 else theme.TEXT_MUTED, 0.9), 1))
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            label = f"{db:+g}" if db else "0"
            p.setPen(_color(theme.TEXT_MUTED))
            p.drawText(QRectF(0, y - 10, r.left() - 8, 20),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, label)
            db += 6
        for f, text in self._TICKS:
            x = self.x_for(f)
            tw = fm.horizontalAdvance(text)
            p.drawText(QPointF(x - tw / 2, r.bottom() + 6 + fm.ascent()), text)
        hz = "Hz"
        p.drawText(QPointF(r.right() - fm.horizontalAdvance(hz), r.bottom() + 6 + fm.ascent()), hz)
        if self.fit is not None:
            slope, icpt = self.fit
            x0, x1 = math.log2(250), math.log2(8000)
            p.setPen(QPen(_color(theme.TEXT_SECONDARY), 1.5, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(self.x_for(250), self.y_for(icpt + slope * x0)),
                       QPointF(self.x_for(8000), self.y_for(icpt + slope * x1)))
        res_hz, res_db = self.resonance
        if _finite(res_hz) and _finite(res_db) and float(res_db) >= RESONANCE_WARN_DB:
            x = self.x_for(float(res_hz))
            p.setPen(QPen(_color(theme.DANGER_TEXT, 0.8), 1.5, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
            text = f"共鳴 {float(res_hz):.0f} Hz（+{float(res_db):.1f} dB）"
            tw = fm.horizontalAdvance(text)
            tx = x + 6 if x + 6 + tw <= r.right() else x - 6 - tw
            p.setPen(_color(theme.TEXT_PRIMARY))
            p.drawText(QPointF(tx, r.top() + fm.ascent()), text)
        if len(self.points) >= 2:
            path = QPainterPath(QPointF(self.x_for(self.points[0][0]), self.y_for(self.points[0][1])))
            for f, v in self.points[1:]:
                path.lineTo(self.x_for(f), self.y_for(v))
            p.setPen(QPen(_color(theme.ACCENT), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
        if self.hover is not None and 0 <= self.hover < len(self.points):
            f, v = self.points[self.hover]
            x, y = self.x_for(f), self.y_for(v)
            p.setPen(QPen(_color(theme.TEXT_MUTED), 1))
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
            p.setPen(QPen(_color(theme.PANEL), 2))
            p.setBrush(_color(theme.ACCENT))
            p.drawEllipse(QPointF(x, y), 5, 5)

    def nearest(self, x: float) -> int | None:
        if not self.points:
            return None
        return min(range(len(self.points)), key=lambda i: abs(self.x_for(self.points[i][0]) - x))

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        i = self.nearest(event.position().x())
        if i != self.hover:
            self.hover = i
            self.update()
        if i is not None:
            f, v = self.points[i]
            name = f"{f / 1000:g} kHz" if f >= 1000 else f"{f:.0f} Hz"
            QToolTip.showText(event.globalPosition().toPoint(), f"{name}：{v:+.1f} dB（相對 500 Hz～2 kHz 平均）", self)

    def leaveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self.hover = None
        self.update()


class _GainReductionBar(QWidget):
    """一個效果器實際壓了多少：實心＝平均，淡色延伸到大聲的時候（第 95 百分位），刻度 0～`scale` dB。"""

    HEIGHT = 34
    _SIDE = 4

    def __init__(self, avg_db: float, p95_db: float, scale: float, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.avg_db, self.p95_db, self.scale = max(0.0, avg_db), max(0.0, p95_db), scale
        # 長條下面那排刻度字的高度照字型算（設定頁「字體大小」放大時，寫死的 34 會把數字切掉一半）
        self.setFixedHeight(max(self.HEIGHT, 20 + QFontMetrics(_font(14)).height() + 1))
        self.setMinimumWidth(200)
        self.setMouseTracking(True)

    def x_for(self, db: float) -> float:
        return self._SIDE + min(db, self.scale) / self.scale * (self.width() - 2 * self._SIDE)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        y = 6.0
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_color(theme.BORDER))
        p.drawRoundedRect(QRectF(self._SIDE, y + 2, self.width() - 2 * self._SIDE, 8), 4, 4)
        x0 = self.x_for(0.0)
        p.setBrush(_color(theme.ACCENT, 0.35))
        p.drawRoundedRect(QRectF(x0, y, max(self.x_for(self.p95_db) - x0, 0.0), 12), 4, 4)
        p.setBrush(_color(theme.ACCENT))
        p.drawRoundedRect(QRectF(x0, y, max(self.x_for(self.avg_db) - x0, 0.0), 12), 4, 4)
        p.setFont(_font(14))
        fm = p.fontMetrics()
        p.setPen(_color(theme.TEXT_MUTED))
        step = 3 if self.scale <= 15 else 6
        db = 0
        while db <= self.scale + 1e-6:
            text = f"{db:g}"
            x = self.x_for(db)
            tw = fm.horizontalAdvance(text)
            p.drawText(QPointF(max(0.0, min(x - tw / 2, self.width() - tw)), y + 14 + fm.ascent()), text)
            db += step

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        QToolTip.showText(event.globalPosition().toPoint(),
                          f"平均壓 {self.avg_db:.1f} dB；大聲的時候約 {self.p95_db:.1f} dB（第 95 百分位）", self)


def processing_summary(p: dict) -> str:
    """「效果器實際壓了多少」一列的文字（LA-2A 第二行是 Peak Reduction 轉到多少才會開始壓）。"""
    if is_idle(p):
        text = f"幾乎沒有在壓（平均 {float(p.get('avg_db', 0)):.1f} dB）"
    else:
        text = (f"平均壓 {float(p.get('avg_db', 0)):.1f} dB · 大聲的時候約 {float(p.get('p95_db', 0)):.1f} dB · "
                f"{float(p.get('active_pct', 0)):.0f}% 的時間壓超過 {GR_ACTIVE_DB:g} dB")
    start = la2a_start_text(p)
    return f"{text}\n{start}" if start else text


def _finite(value) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


# ── 卡片 ──────────────────────────────────────────────

class _FindingCard(QFrame):
    """處理後人聲的一個面向：標題＋狀態＋數值、這是什麼、量尺、圖、結果說明、細節。"""

    def __init__(self, f: Finding, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.finding = f
        self.gauge: _RangeGauge | None = None
        self.chart: QWidget | None = None
        card, layout = _card(14)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(card)
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(_label(f.label, theme.TEXT_PRIMARY, 17, bold=True, wrap=False))
        head.addWidget(status_chip(f.status), 0, Qt.AlignmentFlag.AlignVCenter)
        head.addStretch()
        value = value_text(f)
        self.value_label = _label(value or "量不到", theme.TEXT_PRIMARY if value else theme.TEXT_MUTED, 20, bold=True,
                                  wrap=False)
        head.addWidget(self.value_label)
        layout.addLayout(head)
        if f.key in FINDING_EXPLAIN:
            layout.addWidget(_label(FINDING_EXPLAIN[f.key], theme.TEXT_MUTED, 14))
        if f.target is not None and f.value is not None and _finite(f.value):
            self.gauge = _RangeGauge(f.value, f.target, f.unit, f.status, f.reference, value)
            layout.addWidget(self.gauge)
        details = f.details or {}
        if f.key == "masking" and details.get("bands"):
            self.chart = _MaskingChart(details["bands"], float(details.get("warn_below_db", MASKING_WARN_DB)))
        elif f.key == "tone" and details.get("bands"):
            layout.addWidget(_label("1/3 八度頻帶的音量（相對 500 Hz～2 kHz 平均）；虛線是 250 Hz～8 kHz 的斜率",
                                    theme.TEXT_SECONDARY, 14))
            self.chart = _ToneChart(details)
        if self.chart is not None:
            layout.addWidget(self.chart)
        if f.message:
            layout.addWidget(_label(f.message, theme.TEXT_PRIMARY, 15))
        extra = finding_detail_text(f)
        if extra:
            layout.addWidget(_label(extra, theme.TEXT_SECONDARY, 14))


def finding_detail_text(f: Finding) -> str:
    """卡片最下面一行的細節（各面向不一樣）。"""
    d = f.details or {}
    if f.key == "level" and f.reference is not None:
        return f"虛線：magic.METER 公開的熱門人聲中位數約 {f.reference:+g} dB（量法不完全一樣，只當方向參考）。"
    if f.key == "dynamics" and d:
        parts = []
        if _finite(d.get("peak_over_body_db")):
            parts.append(f"峰值比主體高 {float(d['peak_over_body_db']):.1f} dB")
        if _finite(d.get("body_db")):
            parts.append(f"主體 {float(d['body_db']):.1f} dBFS")
        if _finite(d.get("peak_db")):
            parts.append(f"峰值 {float(d['peak_db']):.1f} dBFS")
        return "、".join(parts)
    if f.key == "esses" and d:
        loudest = [item for item in d.get("loudest") or [] if isinstance(item, dict)]
        text = f"齒音音框 {d.get('sibilant_frames', 0)} 個。" if d.get("sibilant_frames") else ""
        if loudest:
            spots = "、".join(f"{format_time(float(item.get('time_sec', 0)))}（比主體大 {float(item.get('db_over_body', 0)):.1f} dB）"
                              for item in loudest)
            text += f"最刺耳的位置：{spots}"
        return text
    if f.key == "tone" and _finite(d.get("resonance_hz")) and _finite(d.get("resonance_db")):
        return f"最突出的頻率：{float(d['resonance_hz']):.0f} Hz（比周圍高 {float(d['resonance_db']):.1f} dB）"
    if f.key == "space" and d.get("phrases"):
        return f"量了 {d['phrases']} 句的句尾。"
    return ""


def recording_detail_text(f: Finding) -> str:
    d = f.details or {}
    times = d.get("times_sec")
    if isinstance(times, list) and times:
        shown = "、".join(format_time(float(t)) for t in times[:10])
        return f"位置：{shown}" + ("…" if len(times) > 10 else "")
    if f.key == "noise" and _finite(d.get("snr_db")):
        return f"跟歌聲差 {float(d['snr_db']):.0f} dB（空白共 {float(d.get('gap_sec', 0)):.1f} 秒）"
    if f.key == "hum" and d.get("base_hz"):
        return f"{float(d['base_hz']):.0f} Hz 系列"
    if f.key == "rec_level" and _finite(d.get("peak_db")):
        return f"峰值 {float(d['peak_db']):.1f} dBFS"
    if f.key == "room" and d.get("phrases"):
        return f"量了 {d['phrases']} 句"
    return ""


class _RecordingRow(QFrame):
    """錄音檢查的一項：名稱＋這是什麼、狀態、數值；下面是結果說明和位置。"""

    def __init__(self, f: Finding, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.finding = f
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 6)
        layout.setSpacing(4)
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(_label(f.label, theme.TEXT_PRIMARY, 15, bold=True, wrap=False))
        head.addWidget(status_chip(f.status), 0, Qt.AlignmentFlag.AlignVCenter)
        if f.key in RECORDING_EXPLAIN:
            head.addWidget(_label(RECORDING_EXPLAIN[f.key], theme.TEXT_MUTED, 14), 1)
        else:
            head.addStretch()
        value = value_text(f)
        if value:
            head.addWidget(_label(value, theme.TEXT_PRIMARY, 15, bold=True, wrap=False))
        layout.addLayout(head)
        if f.message:
            layout.addWidget(_label(f.message, theme.TEXT_SECONDARY, 14))
        extra = recording_detail_text(f)
        if extra:
            layout.addWidget(_label(extra, theme.TEXT_MUTED, 14))


def _stat_tile(label: str, value: str, note: str = "") -> QFrame:
    tile = widgets.styled_frame(
        f"background-color: {theme.PANEL_ELEVATED}; border: 1px solid {theme.BORDER}; border-radius: 12px;"
    )
    layout = QVBoxLayout(tile)
    layout.setContentsMargins(14, 10, 14, 10)
    layout.setSpacing(2)
    layout.addWidget(_label(label, theme.TEXT_MUTED, 14))
    layout.addWidget(_label(value, theme.TEXT_PRIMARY, 22, bold=True, wrap=False))
    if note:
        layout.addWidget(_label(note, theme.TEXT_MUTED, 14))
    return tile


def _db_text(value, unit: str) -> str:
    return f"{float(value):.1f} {unit}" if _finite(value) else "—"


def status_counts(findings: list) -> list[tuple[str, int]]:
    """各狀態幾項（照 剛好／偏低／偏高／要注意／量不到 的順序，0 項的不列）。"""
    order = (STATUS_OK, STATUS_LOW, STATUS_HIGH, STATUS_WARN, STATUS_NA)
    return [(s, n) for s in order if (n := sum(1 for f in findings if f.status == s))]


# ── 頁面 ──────────────────────────────────────────────

CURRENT_KEY = "__current__"  # 下拉選單：混音頁上這一首（還沒存成專案）


class _PageStack(QWidget):
    """一次只顯示一頁（其他頁藏起來，不佔版面）。不用 `QStackedWidget`：它的高度會算進其他頁，短的頁面下面多一大塊空白。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._pages: list[QWidget] = []
        self._current = -1

    def addWidget(self, page: QWidget) -> None:  # noqa: N802 (跟 QStackedWidget 同名)
        page.setVisible(False)
        self._pages.append(page)
        self._layout.addWidget(page)

    def removeWidget(self, page: QWidget) -> None:  # noqa: N802
        if page in self._pages:
            self._pages.remove(page)
            self._layout.removeWidget(page)
            page.setParent(None)
        self._current = min(self._current, len(self._pages) - 1)

    def count(self) -> int:
        return len(self._pages)

    def widget(self, index: int) -> QWidget:
        return self._pages[index]

    def currentIndex(self) -> int:  # noqa: N802
        return self._current

    def currentWidget(self) -> QWidget | None:  # noqa: N802
        return self._pages[self._current] if 0 <= self._current < len(self._pages) else None

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802
        self._current = index
        for i, page in enumerate(self._pages):
            page.setVisible(i == index)

    def setCurrentWidget(self, page: QWidget) -> None:  # noqa: N802
        self.setCurrentIndex(self._pages.index(page))


class _JumpRow(QFrame):
    """總覽頁的一列（名稱＋數值＋狀態＋›），點了跳到那一頁。"""

    clicked = Signal()

    def __init__(self, title: str, value: str = "", status: str | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("jumpRow")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(
            f"#jumpRow {{ background-color: {theme.PANEL_ELEVATED}; border: 1px solid {theme.BORDER}; border-radius: 10px; }}"
            f"#jumpRow:hover {{ border-color: {theme.BORDER_ACCENT}; }}"
        )
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 8, 12, 8)
        row.setSpacing(10)
        self.title_label = _label(title, theme.TEXT_PRIMARY, 15, wrap=False)
        row.addWidget(self.title_label)
        if status is not None:
            row.addWidget(status_chip(status), 0, Qt.AlignmentFlag.AlignVCenter)
        row.addStretch()
        if value:
            row.addWidget(_label(value, theme.TEXT_SECONDARY, 15, wrap=False))
        row.addWidget(_label("›", theme.TEXT_MUTED, 18, wrap=False))

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class AnalysisPage(QWidget):
    """`source` 是 `MixPage`（或測試用的假物件）：`analysis_record()`、`project_name()`、`can_analyze()`、
    `current_project_id()`（沒有這個方法＝目前的混音沒存成專案）。

    2026-11-02（使用者：「混音分析結果希望能增加不同專案分開儲存及切換的選項；每一個 part 單獨顯示，做成一頁一頁可供翻頁」）：
    - 上方下拉選單切換專案：目前混音頁上的這一首（記憶體裡最新的那份）＋每個存過分析的專案（`project_store` 的
      `ai_advice`；分析完會自動存進專案，見 `MixPage._autosave_analysis()`）。看別的專案時多一顆「開啟這個專案」，
      「重新分析」「AI 建議」只對混音頁上這一首有用。
    - 一個部分一頁：總覽（整首數字＋每一項的清單，點了跳過去）→ AI 報告 → 效果器實際壓了多少 → 七個面向各一頁 →
      錄音檢查。上一頁／下一頁、小圓點、←／→ 鍵翻頁。"""

    navigate_requested = Signal(str)
    reanalyze_requested = Signal()      # 「重新分析」：回到混音頁、開始分析（MainWindow 接）
    advice_requested = Signal()         # 「AI 建議」：回到混音頁、打開 AI 助理
    open_project_requested = Signal(str)  # 「開啟這個專案」（看的是別的專案時）

    def __init__(self, source=None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._source = source
        self._record = None
        self._project = ""
        self._entries: list[tuple[str, str, object, str]] = []  # (key, 選單文字, AdviceRecord, 專案名稱)
        self._selected_key: str | None = None
        self._current_key: str | None = None
        self._pages: list[tuple[str, QWidget]] = []
        self._page_index = 0
        self.finding_cards: list[_FindingCard] = []
        self.recording_rows: list[_RecordingRow] = []
        self.processing_rows: list[_GainReductionBar] = []
        self.jump_rows: list[_JumpRow] = []
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._build_scroll_area())
        for key, step in ((Qt.Key.Key_Left, -1), (Qt.Key.Key_Right, 1)):
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(lambda s=step: self.go_to_page(self._page_index + s))
        self.on_activated()

    def _build_scroll_area(self) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setObjectName("analysisScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet(f"QScrollArea#analysisScroll {{ background-color: {theme.BG_MAIN}; }}")
        self.scroll = scroll
        content = widgets.styled_frame(f"background-color: {theme.BG_MAIN};")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(36, 28, 36, 28)
        layout.setSpacing(16)

        head = QHBoxLayout()
        head.setSpacing(12)
        text_col = QVBoxLayout()
        text_col.setSpacing(4)
        text_col.addWidget(widgets.GradientLabel("混音分析", size=28))
        self.subtitle = _label("", theme.TEXT_SECONDARY, 15)
        text_col.addWidget(self.subtitle)
        head.addLayout(text_col, 1)
        self.advice_button = widgets.outline_button(theme.button_text("🤖", "AI 建議"))
        self.advice_button.clicked.connect(self.advice_requested.emit)
        head.addWidget(self.advice_button, 0, Qt.AlignmentFlag.AlignTop)
        self.reanalyze_button = widgets.outline_button(theme.button_text("🔄", "重新分析"))
        self.reanalyze_button.clicked.connect(self.reanalyze_requested.emit)
        head.addWidget(self.reanalyze_button, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(head)

        picker = QHBoxLayout()
        picker.setSpacing(10)
        picker.addWidget(_label("專案", theme.TEXT_SECONDARY, 15, wrap=False))
        self.project_combo = widgets.combo_box([])
        self.project_combo.setMinimumWidth(320)
        self.project_combo.currentIndexChanged.connect(self._on_combo_changed)
        picker.addWidget(self.project_combo, 1)
        self.open_project_button = widgets.outline_button(theme.button_text("📂", "開啟這個專案"))
        self.open_project_button.setToolTip("到「開始混音」開啟這個專案（可以照分析結果繼續調）")
        self.open_project_button.clicked.connect(self._on_open_project)
        picker.addWidget(self.open_project_button)
        self.picker_host = QWidget()
        self.picker_host.setLayout(picker)
        layout.addWidget(self.picker_host)

        nav = QHBoxLayout()
        nav.setSpacing(12)
        self.prev_button = widgets.outline_button("‹  上一頁")
        self.prev_button.clicked.connect(lambda: self.go_to_page(self._page_index - 1))
        nav.addWidget(self.prev_button)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.page_title = _label("", theme.TEXT_PRIMARY, 19, bold=True, wrap=False)
        self.page_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page_counter = _label("", theme.TEXT_MUTED, 14, wrap=False)
        self.page_counter.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title_col.addWidget(self.page_title)
        title_col.addWidget(self.page_counter)
        nav.addLayout(title_col, 1)
        self.next_button = widgets.outline_button("下一頁  ›")
        self.next_button.clicked.connect(lambda: self.go_to_page(self._page_index + 1))
        nav.addWidget(self.next_button)
        self.nav_host = QWidget()
        self.nav_host.setLayout(nav)
        layout.addWidget(self.nav_host)
        self._dots_row = QHBoxLayout()
        self._dots_row.setSpacing(8)
        self.dots_host = QWidget()
        self.dots_host.setLayout(self._dots_row)
        layout.addWidget(self.dots_host)
        self.dots: list[QPushButton] = []

        self.stack = _PageStack()
        layout.addWidget(self.stack)
        layout.addStretch()
        scroll.setWidget(content)
        return scroll

    # ── 對外 ────────────────────────────────────────────

    def on_activated(self) -> None:
        """MainWindow 每次導覽進來呼叫：重新讀一次（各專案存的分析、混音頁上這一首、能不能重新分析）。選著的專案維持。"""
        src = self._source
        self._reload(src.analysis_record() if src is not None else None,
                     src.project_name() if src is not None else "", prefer_current=False)

    def set_record(self, record, project_name: str = "") -> None:
        """`MixPage.analysis_changed` 接到這裡（record＝混音頁上這一首最新的 `AdviceRecord` 或 None）：切到這一首。"""
        self._reload(record, project_name, prefer_current=True)

    def record(self):
        """現在顯示的那一份分析（`AdviceRecord`）。"""
        return self._record

    def selected_key(self) -> str | None:
        return self._selected_key

    def page_titles(self) -> list[str]:
        return [title for title, _w in self._pages]

    def page_index(self) -> int:
        return self._page_index

    def go_to_page(self, index: int) -> None:
        if not self._pages:
            return
        index = max(0, min(len(self._pages) - 1, index))
        self._page_index = index
        self.stack.setCurrentIndex(index)
        title = self._pages[index][0]
        self.page_title.setText(title)
        self.page_counter.setText(f"第 {index + 1} 頁，共 {len(self._pages)} 頁　·　← → 鍵也可以翻頁")
        self.prev_button.setEnabled(index > 0)
        self.next_button.setEnabled(index < len(self._pages) - 1)
        for i, dot in enumerate(self.dots):
            dot.setChecked(i == index)
        self.scroll.verticalScrollBar().setValue(0)

    # ── 選專案 ──────────────────────────────────────────

    def _reload(self, current_record, current_name: str, prefer_current: bool) -> None:
        src = self._source
        current_pid = src.current_project_id() if src is not None and hasattr(src, "current_project_id") else None
        entries: list[tuple[str, str, object, str]] = []
        self._current_key = None
        if current_record is not None:
            key = current_pid or CURRENT_KEY
            note = "目前開著" if current_pid else "目前的混音，還沒存成專案"
            entries.append((key, f"{current_name or '未命名專案'}（{note}・{_short_time(current_record.created_at)}）",
                            current_record, current_name))
            self._current_key = key
        for record in project_store.list_projects():
            pid = str(record.get("id") or "")
            if not pid or pid == self._current_key:
                continue
            advice = AdviceRecord.from_dict(record.get("ai_advice"))
            if advice is None:
                continue
            name = str(record.get("name") or "未命名專案")
            entries.append((pid, f"{name}（{_short_time(advice.created_at)}）", advice, name))
        self._entries = entries
        keys = [e[0] for e in entries]
        if prefer_current and self._current_key is not None:
            selected = self._current_key
        elif self._selected_key in keys:
            selected = self._selected_key
        else:
            selected = self._current_key or (keys[0] if keys else None)
        self.project_combo.blockSignals(True)
        self.project_combo.clear()
        for key, text, _record, _name in entries:
            self.project_combo.addItem(text, key)
        if selected is not None:
            self.project_combo.setCurrentIndex(keys.index(selected))
        self.project_combo.blockSignals(False)
        self._show(selected)

    def _on_combo_changed(self, index: int) -> None:
        if 0 <= index < len(self._entries):
            self._show(self._entries[index][0])

    def _show(self, key: str | None) -> None:
        same = key is not None and key == self._selected_key
        entry = next((e for e in self._entries if e[0] == key), None)
        self._selected_key = key if entry is not None else None
        self._record = entry[2] if entry is not None else None
        self._project = entry[3] if entry is not None else ""
        self.picker_host.setVisible(bool(self._entries))
        self.open_project_button.setVisible(entry is not None and key not in (self._current_key, CURRENT_KEY))
        self._rebuild(keep_page=same)

    def _on_open_project(self) -> None:
        if self._selected_key and self._selected_key not in (self._current_key, CURRENT_KEY):
            self.open_project_requested.emit(self._selected_key)

    def _refresh_buttons(self) -> None:
        ready = bool(self._source is not None and self._source.can_analyze())
        viewing_current = self._selected_key is not None and self._selected_key == self._current_key
        self.reanalyze_button.setEnabled(ready)
        self.advice_button.setEnabled(ready and viewing_current)
        hint = "" if ready else "（要先到「開始混音」載入兩軌、進到調整參數）"
        self.reanalyze_button.setToolTip("回到混音頁，照現在的設定再分析一次" + hint)
        self.advice_button.setToolTip("回到混音頁，打開 AI 助理看建議、帶你去調" + hint
                                      + ("" if viewing_current or not ready else "（看的是別的專案：先開啟這個專案）"))

    # ── 內容（一個部分一頁） ────────────────────────────

    def _rebuild(self, keep_page: bool = False) -> None:
        old_index = self._page_index
        while self.stack.count():
            widget = self.stack.widget(0)
            self.stack.removeWidget(widget)
            widget.deleteLater()
        _clear_layout(self._dots_row)
        self.dots = []
        self._pages = []
        self.finding_cards = []
        self.recording_rows = []
        self.processing_rows = []
        self.jump_rows = []
        self._refresh_buttons()
        record = self._record
        if record is None:
            self.subtitle.setText("每一項分析的詳細數字、參考範圍和圖")
            self.nav_host.hide()
            self.dots_host.hide()
            empty = self._empty_state()
            self.stack.addWidget(empty)
            self._pages = []
            self.stack.setCurrentWidget(empty)
            return
        a = record.analysis
        when = datetime.fromtimestamp(record.created_at).strftime("%Y/%m/%d %H:%M") if record.created_at else ""
        parts = [f"專案：{self._project}" if self._project else "", f"分析時間 {when}" if when else "",
                 f"歌曲 {a.duration_sec:.0f} 秒、人聲在唱 {a.singing_sec:.0f} 秒"]
        self.subtitle.setText(" · ".join(p for p in parts if p))

        overview_page = QWidget()
        overview_col = QVBoxLayout(overview_page)
        overview_col.setContentsMargins(0, 0, 0, 0)
        overview_col.setSpacing(16)
        overview_col.addWidget(self._overview(a))
        self._pages.append(("總覽", overview_page))
        jumps: list[tuple[str, str, str | None]] = []
        if record.advice is not None or record.text:
            self._pages.append(("AI 助理的分析報告", self._page_of(self._advice_card(record))))
            jumps.append(("AI 助理的分析報告", "", None))
        if a.processing:
            self._pages.append(("效果器實際壓了多少", self._page_of(self._processing_card(a.processing))))
            jumps.append(("效果器實際壓了多少", "", None))
        for f in a.findings:
            card = _FindingCard(f)
            self.finding_cards.append(card)
            self._pages.append((f.label, self._page_of(card, RANGE_NOTE)))
            jumps.append((f.label, value_text(f), f.status))
        problems = sum(1 for f in a.recording if f.status in (STATUS_WARN, STATUS_HIGH, STATUS_LOW))
        self._pages.append(("錄音檢查", self._page_of(self._recording_card(a.recording))))
        jumps.append(("錄音檢查", f"{problems} 項要注意" if problems else "沒有問題",
                      STATUS_WARN if problems else STATUS_OK))
        overview_col.addWidget(self._jump_card(jumps))
        for i, (title, page) in enumerate(self._pages):
            self.stack.addWidget(page)
            dot = QPushButton()
            dot.setCheckable(True)
            dot.setFixedSize(16, 16)
            dot.setCursor(Qt.CursorShape.PointingHandCursor)
            dot.setToolTip(f"{i + 1}. {title}")
            dot.setStyleSheet(
                f"QPushButton {{ background-color: {theme.BORDER}; border: none; border-radius: 8px; }}"
                f"QPushButton:hover {{ background-color: {theme.BORDER_ACCENT}; }}"
                f"QPushButton:checked {{ background-color: {theme.ACCENT}; }}"
            )
            dot.clicked.connect(lambda _c=False, n=i: self.go_to_page(n))
            self.dots.append(dot)
        self._dots_row.addStretch()
        for dot in self.dots:
            self._dots_row.addWidget(dot)
        self._dots_row.addStretch()
        self.nav_host.show()
        self.dots_host.show()
        self.go_to_page(old_index if keep_page and old_index < len(self._pages) else 0)

    @staticmethod
    def _page_of(card: QWidget, note: str = "") -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(12)
        if note:
            col.addWidget(_label(note, theme.TEXT_MUTED, 14))
        col.addWidget(card)
        return page

    def _jump_card(self, jumps: list) -> QFrame:
        card, layout = _card()
        layout.addWidget(_label("各項結果（點一下看那一頁）", theme.TEXT_PRIMARY, 17, bold=True))
        for title, value, status in jumps:
            row = _JumpRow(title, value, status)
            target = self.page_titles().index(title)
            row.clicked.connect(lambda n=target: self.go_to_page(n))
            self.jump_rows.append(row)
            layout.addWidget(row)
        return card

    def _empty_state(self) -> QFrame:
        card, layout = _card()
        layout.setContentsMargins(28, 32, 28, 32)
        layout.setSpacing(10)
        icon = QLabel("📊")
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setStyleSheet(f"font-size: {theme.fs(32)}px; background: transparent; border: none;")
        layout.addWidget(icon)
        title = _label("還沒有分析結果", theme.TEXT_PRIMARY, 17, bold=True)
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)
        text = _label(f"到「開始混音」載入伴奏和人聲、進到調整參數之後，按頂端的「{theme.button_text('🔍', '混音分析', ' ')}」。"
                      "分析完 AI 助理會報告結果、"
                      "給改善建議，詳細的數字會顯示在這一頁；存過的專案會自動保存分析結果，可以在上面切換。",
                      theme.TEXT_SECONDARY, 15)
        text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(text)
        self.go_mix_button = widgets.gradient_button(theme.button_text("▶", "前往開始混音", "   "))
        self.go_mix_button.clicked.connect(lambda: self.navigate_requested.emit("mix"))
        layout.addWidget(self.go_mix_button, alignment=Qt.AlignmentFlag.AlignHCenter)
        return card

    def _overview(self, a) -> QFrame:
        card, layout = _card()
        layout.addWidget(_label("整首混音", theme.TEXT_PRIMARY, 17, bold=True))
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(12)
        mix = a.mix or {}
        clipped = int(mix.get("clipped_samples") or 0)
        tiles = [
            _stat_tile("整首響度", _db_text(mix.get("lufs"), "LUFS")),
            _stat_tile("峰值", _db_text(mix.get("peak_db"), "dBFS"),
                       f"⚠ {clipped:,} 個取樣點超過 0 dBFS" if clipped else ""),
            _stat_tile("人聲響度", _db_text(mix.get("vocal_lufs"), "LUFS")),
            _stat_tile("伴奏響度", _db_text(mix.get("backing_lufs"), "LUFS")),
        ]
        self.stat_tiles = tiles
        for i, tile in enumerate(tiles):
            grid.addWidget(tile, 0, i)
            grid.setColumnStretch(i, 1)
        layout.addLayout(grid)
        counts = QHBoxLayout()
        counts.setSpacing(8)
        counts.addWidget(_label("處理後的人聲：", theme.TEXT_SECONDARY, 14, wrap=False))
        self.count_chips = []
        for status, n in status_counts(a.findings):
            chip = status_chip(status)
            chip.setText(f"{chip.text()} {n} 項")
            self.count_chips.append(chip)
            counts.addWidget(chip)
        counts.addStretch()
        layout.addLayout(counts)
        for note in a.notes:
            layout.addWidget(_label(f"⚠ {note}", theme.DANGER_TEXT, 14))
        return card

    def _advice_card(self, record) -> QFrame:
        card, layout = _card()
        title = "🤖  AI 助理的分析報告" + (f"（{record.model_name}）" if record.model_name else "")
        layout.addWidget(_label(title, theme.TEXT_PRIMARY, 17, bold=True))
        if record.advice is None:
            text = _label(record.text, theme.TEXT_PRIMARY, 15)
            text.setTextFormat(Qt.TextFormat.MarkdownText)
            layout.addWidget(text)
        else:
            if record.advice.summary:
                layout.addWidget(_label(record.advice.summary, theme.TEXT_PRIMARY, 15))
            for i, s in enumerate(record.advice.suggestions, 1):
                line = f"{i}. {s.title}" + (f"：建議 {s.value}" if s.value else "")
                layout.addWidget(_label(line, theme.TEXT_SECONDARY, 15))
                if s.why:
                    layout.addWidget(_label(f"為什麼：{s.why}", theme.TEXT_MUTED, 14))
                if s.how:
                    layout.addWidget(_label(f"怎麼調：{s.how}", theme.TEXT_MUTED, 14))
        row = QHBoxLayout()
        row.addWidget(_label("「帶我去調」在混音頁右下角的 AI 助理。", theme.TEXT_MUTED, 14), 1)
        self.card_advice_button = widgets.outline_button(theme.button_text("🤖", "打開 AI 助理"))
        self.card_advice_button.clicked.connect(self.advice_requested.emit)
        self.card_advice_button.setEnabled(self.advice_button.isEnabled())
        row.addWidget(self.card_advice_button)
        layout.addLayout(row)
        return card

    def _processing_card(self, processing: dict) -> QFrame:
        """效果器實際壓了多少（人聲在唱的時候）：旋鈕數字看不出來壓了多少，這裡直接看結果。"""
        card, layout = _card()
        layout.addWidget(_label("效果器實際壓了多少", theme.TEXT_PRIMARY, 17, bold=True))
        layout.addWidget(_label("人聲在唱的時候，各個壓縮類效果器實際的增益衰減。實心是平均，淡色延伸到大聲的時候"
                                "（第 95 百分位）。LA-2A 的 Peak Reduction 太小時，人聲碰不到門檻就完全不壓。",
                                theme.TEXT_MUTED, 14))
        scale = max(12.0, math.ceil((max(float(p.get("p95_db", 0)) for p in processing.values()) + 2) / 3) * 3)
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(6)
        for row, p in enumerate(processing.values()):
            name = _label(p.get("label", ""), theme.TEXT_PRIMARY, 15, bold=True, wrap=False)
            idle = is_idle(p)
            summary = _label(processing_summary(p), theme.TEXT_MUTED if idle else theme.TEXT_SECONDARY, 14)
            bar = _GainReductionBar(float(p.get("avg_db", 0)), float(p.get("p95_db", 0)), scale)
            grid.addWidget(name, row * 2, 0, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(bar, row * 2, 1)
            grid.addWidget(summary, row * 2 + 1, 1)
            self.processing_rows.append(bar)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        return card

    def _recording_card(self, recording: list) -> QFrame:
        card, layout = _card()
        layout.addWidget(_label("錄音檢查（原始人聲，還沒經過效果器）", theme.TEXT_PRIMARY, 17, bold=True))
        layout.addWidget(_label("錄音本身的問題大多要重錄才救得回來；混音時可以避開、減輕。", theme.TEXT_MUTED, 14))
        for i, f in enumerate(recording):
            if i:
                layout.addWidget(widgets.divider())
            row = _RecordingRow(f)
            self.recording_rows.append(row)
            layout.addWidget(row)
        return card


def _short_time(when: float) -> str:
    return datetime.fromtimestamp(when).strftime("%m/%d %H:%M") if when else "時間不明"
