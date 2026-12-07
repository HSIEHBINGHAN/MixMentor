"""
AI 混音建議第 3 步（2026-10-30；規劃見 AI_MIX_ADVISOR_PLAN.md）：混音頁右下角的浮動按鈕、對話視窗、「帶我去調」的
提示框，以及整首分析的背景執行緒／進度視窗。送什麼給 AI、怎麼解析回覆在 `ui.ai_advisor`（不碰 Qt），連線在 `ui.ai_client`。

流程（`MixPage` 接線）：
1. Step2 才出現右下角的「AI」按鈕（`AiFloatingButton`），點了開／關 `AiChatPanel`（疊在混音頁上，不是另一個視窗）。
2. 第一次用先說明會送出什麼（不送音訊），按「了解」才能用（QSettings `ai_privacy_ack`）。
3. 「分析我的混音」→ `analysis_requested` → `MixPage` 跟匯出一樣：暫停播放、離線引擎、`AnalysisThread` 在背景跑
   `mix_analysis.analyze_engine()`、`AnalysisProgressDialog` 擋住其他操作（VST 跟播放共用同一個實體）→ `analysis_ready()`。
4. 分析卡片（在本機算，不用網路）→ 有金鑰就請免費模型給建議（支援結構化輸出的模型加 `response_format`，被拒絕（400）
   就不加再試一次）→ 建議卡片。沒有金鑰就說明＋「前往設定頁」。
5. 建議卡片的「帶我去調」→ `guide_requested(effect, param, 提示)` → `MixPage` 收起對話視窗、打開對應的效果器分頁、
   捲到那個控制，`GuideHighlight` 在控制外面閃一圈薄荷綠框＋提示（不擋滑鼠）。**不做一鍵套用**：學員自己動手調。
6. 輸入框可以追問（帶最近幾輪對話＋現在的設定）。
7. `saved_state()`／`restore()`：最近一次的分析＋建議存進專案（不存整段對話）。
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime

from PySide6.QtCore import QPoint, QRect, QRectF, QSettings, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from .. import ai_client, theme, widgets
from ..ai_advisor import (
    ADVICE_MAX_TOKENS,
    ADVICE_RESPONSE_FORMAT,
    FOLLOWUP_MAX_TOKENS,
    REASONING_LOW,
    REASONING_OFF,
    AdviceRecord,
    Suggestion,
    advice_messages,
    context_messages,
    control_values,
    followup_message,
    looks_like_json,
    parse_advice,
    parse_advice_partial,
    trim_history,
)
from ..mix_analysis import (
    STATUS_HIGH,
    STATUS_LOW,
    STATUS_NA,
    STATUS_WARN,
    AnalysisError,
    Finding,
    MixAnalysis,
    analyze_engine,
)
from .analysis_page import status_chip, value_text

SETTINGS_PRIVACY_ACK = "ai_privacy_ack"  # 看過「會送出什麼」的說明了（第一次用才顯示）

BUTTON_SIZE = 56
OVERLAY_MARGIN_RIGHT = 28   # 離混音頁右邊（避開捲軸）
OVERLAY_MARGIN_BOTTOM = 24
# 對話視窗（2026-11-02 使用者：「AI 助理的介面有點小，分析結果被切掉；盡量改大、比例維持」）：寬:高固定 7:10（使用者
# 一直看到的 420×600），高度用滿混音頁（上下各留一點），寬度最多到頁面的 `PANEL_MAX_WIDTH_FRACTION`。打開時蓋住右下角，
# 「AI」按鈕先藏起來，關掉（✕／帶我去調／離開 Step2）再出現。
PANEL_ASPECT = 0.7
PANEL_MIN_WIDTH = 320
PANEL_MAX_WIDTH_FRACTION = 0.55
PANEL_EDGE = 8              # 對話視窗離混音頁上緣
GUIDE_DURATION_MS = 7000    # 「帶我去調」的框閃多久
_PROGRESS_EMIT_SEC = 0.05

INTRO_TEXT = ("按「分析我的混音」，MixMentor 會先在你的電腦上量混音（人聲比伴奏、音色、動態、齒音、寬度、空間感、"
              "錄音品質），再請 AI 根據這些數字給你調整建議。也可以直接在下面問問題。")
PRIVACY_TEXT = ("使用前說明：\n"
                "• 分析在你的電腦上進行，不會上傳音訊。\n"
                "• 送給 AI（OpenRouter 上的免費模型）的只有：分析數字、目前的效果器設定、你輸入的問題。\n"
                "• 免費模型的供應商可能會記錄送出的內容，請不要輸入個人資料。")
CLOSING_TEXT = "以上是 AI 根據分析數字給的建議，好不好聽還是以你的耳朵為準。調完可以按「重新分析」再看一次。"
WAIT_HINT = "免費模型有時要排隊，可能要等一兩分鐘。"
NO_KEY_TEXT = ("還沒設定 OpenRouter API 金鑰，AI 沒辦法回答。到「設定」頁的「AI 混音建議」貼上金鑰"
               "（可以免費申請），再回來按「重試」。")


# ── 背景分析 ──────────────────────────────────────────

class AnalysisThread(QThread):
    """背景執行緒跑 `mix_analysis.analyze_engine()`（整首歌的 DSP，範例歌曲約 18 秒）。結果用 signal 送回 UI 執行緒。"""

    progressed = Signal(float)   # 0~1
    succeeded = Signal(object)   # MixAnalysis
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, engine, parent=None) -> None:
        super().__init__(parent)
        self._engine = engine
        self._cancel = threading.Event()
        self._last_emit = 0.0

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:  # noqa: D102 - QThread
        try:
            result = analyze_engine(self._engine, progress=self._on_progress, cancel=self._cancel)
        except AnalysisError as exc:
            self.failed.emit(str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - 任何錯誤都要讓使用者知道，不能讓執行緒默默死掉
            self.failed.emit(f"分析時發生錯誤（{exc.__class__.__name__}: {exc}）")
            return
        if result is None:
            self.cancelled.emit()
        else:
            self.succeeded.emit(result)

    def _on_progress(self, fraction: float) -> None:
        now = time.perf_counter()
        if now - self._last_emit >= _PROGRESS_EMIT_SEC or fraction >= 1.0:
            self._last_emit = now
            self.progressed.emit(float(fraction))


def _text(text: str, color: str = theme.TEXT_SECONDARY, size: int = 15, bold: bool = False,
          markdown: bool = False, selectable: bool = False) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.MarkdownText if markdown else Qt.TextFormat.PlainText)
    if selectable:
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    label.setStyleSheet(
        f"color: {color}; font-size: {theme.fs(size)}px; background: transparent; border: none;"
        f"{' font-weight: bold;' if bold else ''}"
    )
    return label


def _header(icon: str, title: str, size: int = 18) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setSpacing(10)
    icon_label = QLabel(icon)
    icon_label.setStyleSheet(f"font-size: {theme.fs(20)}px; background: transparent; border: none;")
    row.addWidget(icon_label, alignment=Qt.AlignmentFlag.AlignVCenter)
    row.addWidget(_text(title, theme.TEXT_PRIMARY, size, bold=True), 1)
    return row


class AnalysisProgressDialog(widgets.CardDialog):
    """分析中的進度視窗（跟匯出的進度視窗同一個樣子）。按「取消」只發 `cancel_requested`，等背景執行緒真的停下來
    （`MixPage` 呼叫 `finish()`）才關。"""

    cancel_requested = Signal()

    def __init__(self, parent: QWidget | None, icon: str = "🔍", title: str = "分析混音",
                 description: str = "把整首歌照目前的設定算一次（跟匯出一樣），量人聲的七個面向和錄音品質。"
                                    "在你的電腦上算，不會上傳音訊。",
                 stage_texts: tuple[str, str] = ("正在計算混音…", "正在分析…")) -> None:
        """`stage_texts`：算混音時（後面接百分比）、算完之後的狀態文字。"""
        super().__init__(parent, 420, (28, 24, 28, 22))
        self._finished = False
        self._stage_texts = stage_texts
        layout = self.card_layout
        layout.addLayout(_header(icon, title))
        layout.addWidget(_text(description, theme.TEXT_MUTED, 14))
        layout.addSpacing(4)
        self._bar = QProgressBar()
        self._bar.setRange(0, 1000)
        self._bar.setValue(0)
        self._bar.setTextVisible(False)
        self._bar.setFixedHeight(8)
        self._bar.setStyleSheet(
            f"QProgressBar {{ background-color: {theme.PANEL_ELEVATED}; border: none; border-radius: 4px; }}"
            f"QProgressBar::chunk {{ background: {theme.GRADIENT_CSS}; border-radius: 4px; }}"
        )
        layout.addWidget(self._bar)
        self._status_label = _text("準備中…", theme.TEXT_SECONDARY, 14)
        layout.addWidget(self._status_label)
        layout.addSpacing(6)
        row = QHBoxLayout()
        row.addStretch()
        self._cancel_button = widgets.outline_button("取消")
        self._cancel_button.clicked.connect(self.reject)
        row.addWidget(self._cancel_button)
        layout.addLayout(row)

    def set_progress(self, fraction: float) -> None:
        if not self._cancel_button.isEnabled():
            return  # 取消中：維持「正在取消…」
        self._bar.setValue(int(1000 * max(0.0, min(1.0, fraction))))
        if fraction < 1.0:
            self._status_label.setText(f"{self._stage_texts[0]} {int(100 * fraction)}%")
        else:
            self._status_label.setText(self._stage_texts[1])

    def status_text(self) -> str:
        return self._status_label.text()

    def reject(self) -> None:  # noqa: D102 - Esc／「取消」
        if self._finished:
            super().reject()
            return
        if self._cancel_button.isEnabled():
            self._cancel_button.setEnabled(False)
            self._status_label.setText("正在取消…")
            self.cancel_requested.emit()

    def finish(self) -> None:
        self._finished = True
        self.done(QDialog.DialogCode.Rejected)


# ── 右下角的按鈕 ──────────────────────────────────────

BUTTON_TOOLTIP = "AI 助理：分析你的混音、報告結果、給調整建議，也可以問問題"
UNREAD_MAX_SHOWN = 99  # 超過顯示「99+」


def unread_badge_text(count: int) -> str:
    return "" if count <= 0 else (f"{UNREAD_MAX_SHOWN}+" if count > UNREAD_MAX_SHOWN else str(count))


class UnreadBadge(QWidget):
    """未讀幾則的紅點（`AiFloatingButton` 帶著它）。是按鈕旁邊的獨立元件（跟按鈕同一個父元件），才能凸出按鈕的圓、
    不蓋住「AI」字——跟 LINE 一樣掛在右上角。一則是圓形，兩位數以上變膠囊形。不擋滑鼠（點到等於點按鈕）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._font = QFont(theme.FONT_FAMILY)
        self._font.setPixelSize(theme.fs(14))
        self._font.setBold(True)
        self._text = ""
        self.hide()

    def text(self) -> str:
        return self._text

    def set_count(self, count: int) -> None:
        self._text = unread_badge_text(count)
        fm = QFontMetrics(self._font)
        h = fm.height() + 6
        self.setFixedSize(max(h, fm.horizontalAdvance(self._text) + 14), h)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if not self._text:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        radius = rect.height() / 2
        painter.setPen(QPen(QColor(theme.BG_MAIN), 2))  # 深色外圈：疊在漸層按鈕上也看得出邊
        painter.setBrush(QColor(theme.UNREAD_BADGE))
        painter.drawRoundedRect(rect, radius, radius)
        painter.setPen(QColor("white"))
        painter.setFont(self._font)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._text)


class AiFloatingButton(QPushButton):
    """圓形漸層「AI」按鈕。對話視窗關著時 AI 有新訊息 → 右上角紅點寫未讀幾則（`set_unread()`，2026-11-10 使用者：
    「類似 LINE 未讀訊息的展示方法」；以前是畫在按鈕裡、不寫數字的薄荷綠小點）。打開對話視窗就清掉（`MixPage.show_ai_panel()`）。
    紅點（`UnreadBadge`）跟著按鈕移動、顯示／隱藏，疊在按鈕上面（`raise_()` 一起拉上來）。"""

    BADGE_INSET = 6  # 紅點中心離按鈕右緣、上緣多遠（紅點有一部分凸出按鈕外面，不蓋「AI」字）

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("AI", parent)
        self.setFixedSize(BUTTON_SIZE, BUTTON_SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(BUTTON_TOOLTIP)
        self.setStyleSheet(
            f"QPushButton {{ background: {theme.GRADIENT_CSS}; color: white; border: none; "
            f"border-radius: {BUTTON_SIZE // 2}px; font-size: {theme.fs(18)}px; font-weight: bold; }}"
            f"QPushButton:hover {{ border: 2px solid {theme.TEXT_PRIMARY}; }}"
        )
        widgets.apply_glow(self, color=theme.ACCENT, blur=28, alpha=150)
        self._unread = 0
        self._badge = UnreadBadge(parent)

    def badge(self) -> UnreadBadge:
        return self._badge

    def set_unread(self, count: int) -> None:
        count = max(0, int(count))
        if count == self._unread:
            return
        self._unread = count
        self.setToolTip(f"AI 助理有 {count} 則新訊息，點一下查看\n{BUTTON_TOOLTIP}" if count else BUTTON_TOOLTIP)
        self.setAccessibleName(f"AI 助理，{count} 則未讀" if count else "AI 助理")
        self._badge.set_count(count)
        self._sync_badge()

    def unread(self) -> int:
        return self._unread

    def _sync_badge(self) -> None:
        badge = self._badge
        center = self.geometry().topRight() + QPoint(1 - self.BADGE_INSET, self.BADGE_INSET)
        badge.move(center.x() - badge.width() // 2, center.y() - badge.height() // 2)
        badge.setVisible(self._unread > 0 and not self.isHidden())
        if badge.isVisible():
            badge.raise_()

    def raise_(self) -> None:  # noqa: D401 - 紅點要在按鈕上面
        super().raise_()
        self._badge.raise_()

    def moveEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().moveEvent(event)
        self._sync_badge()

    def showEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().showEvent(event)
        self._sync_badge()

    def hideEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().hideEvent(event)
        self._sync_badge()


# ── 對話視窗裡的訊息 ──────────────────────────────────

def _card(bg: str = theme.PANEL_ELEVATED, border: str = theme.BORDER) -> tuple[QFrame, QVBoxLayout]:
    frame = widgets.styled_frame(f"background-color: {bg}; border: 1px solid {border}; border-radius: 12px;")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(14, 12, 14, 12)
    layout.setSpacing(6)
    return frame, layout


def short_model_name(name: str) -> str:
    """「NVIDIA: Nemotron 3.5 Super VL (free)」→「Nemotron 3.5 Super VL」（狀態列、等待文字用）。"""
    name = name.split(": ", 1)[-1]
    return name[:-len(" (free)")] if name.endswith(" (free)") else name


def _finding_row(f: Finding) -> QWidget:
    row = QWidget()
    row.setStyleSheet("background: transparent;")
    layout = QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)
    value = value_text(f)
    label = _text(f"{f.label}{('  ' + value) if value else ''}", theme.TEXT_PRIMARY, 14)
    label.setToolTip(f.message)
    layout.addWidget(label, 1)
    layout.addWidget(status_chip(f.status), 0, Qt.AlignmentFlag.AlignTop)
    return row


class _AnalysisCard(QFrame):
    """分析結果：七個面向各一行（狀態色塊），錄音檢查只列有問題的。滑鼠停在一行上看說明；
    「查看詳細分析」→ 側邊欄的「混音分析」頁（每一項的數字、參考範圍、圖）。"""

    details_clicked = Signal()

    def __init__(self, analysis: MixAnalysis, when: float, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        frame, layout = _card()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(frame)
        layout.addWidget(_text("📊  混音分析結果", theme.TEXT_PRIMARY, 15, bold=True))
        stamp = datetime.fromtimestamp(when).strftime("%m/%d %H:%M") if when else ""
        layout.addWidget(_text(f"歌曲 {analysis.duration_sec:.0f} 秒，人聲在唱 {analysis.singing_sec:.0f} 秒"
                               + (f" · {stamp}" if stamp else ""), theme.TEXT_MUTED, 14))
        for note in analysis.notes:
            layout.addWidget(_text(f"⚠ {note}", theme.DANGER_TEXT, 14))
        for f in analysis.findings:
            layout.addWidget(_finding_row(f))
        problems = [f for f in analysis.recording if f.status in (STATUS_WARN, STATUS_HIGH, STATUS_LOW)]
        unmeasured = sum(1 for f in analysis.recording if f.status == STATUS_NA)
        layout.addSpacing(2)
        if problems:
            layout.addWidget(_text("錄音檢查（原始人聲）：", theme.TEXT_SECONDARY, 14, bold=True))
            for f in problems:
                layout.addWidget(_finding_row(f))
        else:
            ok = len(analysis.recording) - unmeasured
            layout.addWidget(_text(f"錄音檢查（原始人聲）：{ok} 項沒有問題"
                                   + (f"，{unmeasured} 項量不到" if unmeasured else ""), theme.TEXT_SECONDARY, 14))
        self.problem_count = len(problems)
        row = QHBoxLayout()
        row.addStretch()
        self.details_button = widgets.outline_button(theme.button_text("📊", "查看詳細分析"))
        self.details_button.setToolTip("到「混音分析」頁看每一項的數字、參考範圍和圖")
        self.details_button.clicked.connect(self.details_clicked.emit)
        row.addWidget(self.details_button)
        layout.addLayout(row)


class _SuggestionCard(QFrame):
    """一個建議：編號＋控制名稱、建議值、為什麼、怎麼調、「帶我去調」。"""

    guide_clicked = Signal(object)  # Suggestion

    def __init__(self, index: int, suggestion: Suggestion, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.suggestion = suggestion
        frame, layout = _card(border=theme.BORDER_ACCENT)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(frame)
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        title_row.addWidget(widgets.icon_badge(str(index), size=24, bg=theme.ACCENT, fg="white", font_size=14),
                            0, Qt.AlignmentFlag.AlignTop)
        self.title_label = _text(suggestion.title, theme.TEXT_PRIMARY, 15, bold=True)
        title_row.addWidget(self.title_label, 1)
        layout.addLayout(title_row)
        if suggestion.value:
            pill = QLabel(f"建議：{suggestion.value}")
            pill.setWordWrap(True)
            pill.setStyleSheet(
                f"color: {theme.ACCENT2}; background-color: rgba(52, 228, 192, 0.12); border: none; "
                f"border-radius: 8px; padding: 3px 10px; font-size: {theme.fs(14)}px;"
            )
            layout.addWidget(pill, 0, Qt.AlignmentFlag.AlignLeft)
        if suggestion.why:
            layout.addWidget(_text(f"為什麼：{suggestion.why}", theme.TEXT_SECONDARY, 14, selectable=True))
        if suggestion.how:
            layout.addWidget(_text(f"怎麼調：{suggestion.how}", theme.TEXT_PRIMARY, 14, selectable=True))
        self.guide_button: QPushButton | None = None
        if suggestion.has_target:
            row = QHBoxLayout()
            row.addStretch()
            self.guide_button = widgets.outline_button(theme.button_text("🎯", "帶我去調"))
            self.guide_button.setToolTip("打開對應的效果器、標出要調的控制（你自己動手調）")
            self.guide_button.clicked.connect(lambda: self.guide_clicked.emit(self.suggestion))
            row.addWidget(self.guide_button)
            layout.addLayout(row)


class _Bubble(QFrame):
    """一則文字：你問的（紫）、AI 回答（深色，Markdown）、錯誤（紅框，可以帶按鈕）、說明（沒有底色）。"""

    def __init__(self, kind: str, text: str, actions=(), caption: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.kind = kind
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        if kind == "note":
            self.label = _text(text, theme.TEXT_MUTED, 14)
            outer.addWidget(self.label)
            self.buttons = []
            self._add_actions(outer, actions)
            return
        bg, border, default_caption = {
            "user": ("rgba(155, 107, 255, 0.16)", theme.BORDER_ACCENT, "你"),
            "ai": (theme.PANEL_ELEVATED, theme.BORDER, "AI 助理"),
            "error": ("rgba(240, 101, 90, 0.10)", theme.DANGER_TEXT, "⚠ 沒有成功"),
        }[kind]
        caption = caption or default_caption
        frame, layout = _card(bg, border)
        outer.addWidget(frame)
        layout.addWidget(_text(caption, theme.TEXT_MUTED if kind != "error" else theme.DANGER_TEXT, 14, bold=True))
        self.label = _text(text, theme.TEXT_PRIMARY, 15, markdown=(kind == "ai"), selectable=(kind != "error"))
        layout.addWidget(self.label)
        self.buttons: list[QPushButton] = []
        self._add_actions(layout, actions)

    def _add_actions(self, layout: QVBoxLayout, actions) -> None:
        if not actions:
            return
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch()
        for text, callback in actions:
            btn = widgets.outline_button(text)
            btn.clicked.connect(callback)
            row.addWidget(btn)
            self.buttons.append(btn)
        layout.addLayout(row)


class _ThinkingRow(QFrame):
    """等 AI 回覆：「AI 正在想…（12 秒）」＋取消；`hint` 是下面一行小字（例如免費模型要排隊）。"""

    cancel_clicked = Signal()

    def __init__(self, text: str, hint: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._text = text
        self._started = time.perf_counter()
        frame, layout = _card()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(frame)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.label = _text(f"⏳ {text}", theme.TEXT_SECONDARY, 14)
        row.addWidget(self.label, 1)
        self.cancel_button = widgets.link_label("取消")
        self.cancel_button.clicked.connect(self.cancel_clicked.emit)
        row.addWidget(self.cancel_button, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(row)
        if hint:
            layout.addWidget(_text(hint, theme.TEXT_MUTED, 14))
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _tick(self) -> None:
        self.label.setText(f"⏳ {self._text}（{time.perf_counter() - self._started:.0f} 秒）")


@dataclass
class AiContext:
    """對話視窗跟 `MixPage` 要的資料：目前的設定（`ai_advisor.state_text()`）、引導教學模式開了沒、
    `Step2Workspace.get_state()` 本身（算哪些 EQ 節點拖得到問題頻率）。"""

    state_text: str = ""
    tutorial: bool = False
    state: dict = field(default_factory=dict)


# ── 對話視窗 ──────────────────────────────────────────

class AiChatPanel(QFrame):
    """疊在混音頁右下角的對話視窗（不是另一個視窗：學員邊看建議邊調）。分析本身由 `MixPage` 做（要用工作區的引擎），
    這裡管：說明、分析結果、跟 AI 對話、建議卡片、存檔內容。"""

    analysis_requested = Signal()
    guide_requested = Signal(str, str, str)   # effect, param, 提示文字
    settings_requested = Signal()
    details_requested = Signal()              # 分析卡片的「查看詳細分析」→「混音分析」頁
    close_requested = Signal()
    # 未讀幾則（2026-11-10）：對話視窗關著（學員按了 ✕）的時候 AI 那邊有新訊息——分析結果、分析報告、追問的回答、
    # 錯誤訊息——每一則 +1；打開（`mark_read()`）、清空對話歸零。還原專案的舊對話不算新訊息。
    unread_changed = Signal(int)
    record_changed = Signal(object)           # 最近一次的分析／建議變了（AdviceRecord 或 None）
    analysis_updated = Signal(object)         # 有「新的」分析或 AI 建議（AdviceRecord；開專案還原／清空不算）→ 自動存進專案

    def __init__(self, settings: QSettings, client: ai_client.OpenRouterClient,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._settings = settings
        self._client = client
        self._context_provider = AiContext
        self._record: AdviceRecord | None = None
        # 重新分析時的上一次（分析＋建議＋當時的控制值）：請 AI 給建議時一起送，接著上一次講（2026-11-17）
        self._previous: AdviceRecord | None = None
        self._history: list[dict] = []
        self._history_head = 0
        self._model: ai_client.FreeModel | None = None
        self._pending: ai_client.AiRequest | None = None
        self._cancelled = False
        self._busy = False
        self._thinking: _ThinkingRow | None = None
        self._privacy_card: QFrame | None = None
        self.privacy_button: QPushButton | None = None
        self._analyze_after_ack = False  # 按了頂端「混音分析」但還沒看過說明：按「了解」之後馬上開始
        self._autoscroll_to: QWidget | None = None
        self._autoscroll_pending = False
        self._unread = 0

        self.setObjectName("aiChatPanel")
        self.setStyleSheet(
            f"#aiChatPanel {{ background-color: {theme.PANEL}; border: 1px solid {theme.BORDER_ACCENT}; "
            f"border-radius: 16px; }}"
        )
        widgets.apply_glow(self, color=theme.ACCENT, blur=36, alpha=90)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(_text("🤖  AI 助理", theme.TEXT_PRIMARY, 17, bold=True), 1)
        self.close_button = QPushButton("✕")
        self.close_button.setFixedSize(30, 30)
        self.close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_button.setToolTip("收起（對話會留著）")
        self.close_button.setStyleSheet(
            f"QPushButton {{ background: transparent; color: {theme.TEXT_SECONDARY}; border: none; font-size: {theme.fs(16)}px; }}"
            f"QPushButton:hover {{ color: {theme.TEXT_PRIMARY}; }}"
        )
        self.close_button.clicked.connect(self.close_requested.emit)
        header.addWidget(self.close_button, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(header)
        self.status_label = _text("", theme.TEXT_MUTED, 14)
        layout.addWidget(self.status_label)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet(f"QScrollArea {{ background: transparent; border: none; }}"
                                  f"{widgets.THIN_SCROLLBAR_QSS}")
        content = QWidget()
        content.setStyleSheet("background: transparent;")
        self._list = QVBoxLayout(content)
        self._list.setContentsMargins(0, 0, 6, 0)
        self._list.setSpacing(10)
        self._list.addStretch()
        self.scroll.setWidget(content)
        self.scroll.verticalScrollBar().rangeChanged.connect(self._on_scroll_range)
        layout.addWidget(self.scroll, 1)

        self.analyze_button = widgets.gradient_button(theme.button_text("🔍", "分析我的混音"))
        self.analyze_button.clicked.connect(self._on_analyze)
        layout.addWidget(self.analyze_button)
        input_row = QHBoxLayout()
        input_row.setSpacing(8)
        self.input = widgets.line_edit("問 AI 一個問題…")
        self.input.returnPressed.connect(self._on_send)
        input_row.addWidget(self.input, 1)
        self.send_button = widgets.outline_button("送出")
        self.send_button.clicked.connect(self._on_send)
        input_row.addWidget(self.send_button)
        layout.addLayout(input_row)

        self._show_start()
        self._set_busy(False)  # 還沒看過說明：按鈕先停用
        self._update_status()

    # ── 對外 ────────────────────────────────────────────

    def set_context_provider(self, provider) -> None:
        """`provider()` → `AiContext`（每次送出時呼叫，拿到的是當下的設定）。"""
        self._context_provider = provider

    def record(self) -> AdviceRecord | None:
        return self._record

    def is_busy(self) -> bool:
        return self._busy

    def messages(self) -> list[QWidget]:
        """對話裡的元件（照順序，測試用）。"""
        return [self._list.itemAt(i).widget() for i in range(self._list.count() - 1)]

    def unread_count(self) -> int:
        return self._unread

    def mark_read(self) -> None:
        """學員打開對話視窗（看到了）。"""
        if self._unread:
            self._unread = 0
            self.unread_changed.emit(0)

    def _notify_unread(self) -> None:
        """AI 那邊加了一則訊息：對話視窗關著就算未讀。看「有沒有被收起來」（`isHidden()`），不是 `isVisible()`——
        開著的時候切到別的頁面，回來對話視窗還開著、直接看得到，不算未讀。"""
        if self.isHidden():
            self._unread += 1
            self.unread_changed.emit(self._unread)

    def saved_state(self) -> dict | None:
        """存進專案的 `ai_advice`：最近一次的分析＋建議（沒分析過是 None）。"""
        return self._record.to_dict() if self._record is not None else None

    def restore(self, data) -> None:
        """開專案：還原上次的分析＋建議（沒有或格式不對就是全新的對話）。"""
        self.reset()
        record = AdviceRecord.from_dict(data) if data else None
        if record is None:
            return
        self._record = record
        self._add(_Bubble("note", f"── 這個專案上次的分析（{_stamp(record.created_at)}）──"))
        self._add(self._analysis_card(record))
        self._show_reply(record)
        self._set_busy(False)
        self._update_status()
        self.record_changed.emit(record)

    def reset(self) -> None:
        """換了音軌（重新開始混音、開別的專案）：清空對話。"""
        self.shutdown()
        self.mark_read()  # 對話清掉了，沒有東西可讀
        had_record = self._record is not None
        self._record = None
        self._previous = None
        self._history = []
        self._history_head = 0
        self._privacy_card = None
        self._analyze_after_ack = False
        for widget in self.messages():
            self._list.removeWidget(widget)
            widget.deleteLater()
        self._show_start()
        self._set_busy(False)
        self._update_status()
        if had_record:
            self.record_changed.emit(None)

    def request_analysis(self) -> None:
        """頂端「混音分析」按鈕：開始分析（發 `analysis_requested`）。還沒看過說明就等學員按「了解」再開始。"""
        if self._busy:
            return
        if not self._privacy_ok():
            self._analyze_after_ack = True
            return
        self.analysis_requested.emit()

    def shutdown(self) -> None:
        """關 App／清空對話：還在等的請求取消（回覆不會再進來）。"""
        pending, self._pending = self._pending, None
        if pending is not None:
            pending.abort()
            self._set_busy(False)
        self._remove_thinking()

    # 分析（`MixPage` 呼叫）

    def analysis_started(self) -> None:
        self._set_busy(True)

    def analysis_ready(self, analysis: MixAnalysis) -> None:
        if self._record is not None:
            self._add(_Bubble("note", f"── 重新分析（{_stamp(time.time())}）──"))
            self._previous = self._record  # 請 AI 給建議時一起送（上次的建議、數字怎麼變、學員改了什麼）
        self._record = AdviceRecord(analysis, settings=control_values(self._context_provider().state))
        self._history = []
        self._history_head = 0
        card = self._analysis_card(self._record)
        self._add(card, scroll_to=card)
        self._notify_unread()
        self._set_busy(False)
        self.record_changed.emit(self._record)
        self.analysis_updated.emit(self._record)
        self._request_advice()

    def _analysis_card(self, record: AdviceRecord) -> "_AnalysisCard":
        card = _AnalysisCard(record.analysis, record.created_at)
        card.details_button.clicked.connect(self.details_requested.emit)
        return card

    def analysis_failed(self, message: str) -> None:
        self._set_busy(False)
        self._add_error(f"分析失敗：{message}", [("重試", self._on_analyze)])

    def analysis_cancelled(self) -> None:
        self._set_busy(False)
        self._add(_Bubble("note", "已取消分析。"))

    # ── 開頭：說明 ──────────────────────────────────────

    def _privacy_ok(self) -> bool:
        return bool(self._settings.value(SETTINGS_PRIVACY_ACK, False, type=bool))

    def _show_start(self) -> None:
        if self._privacy_ok():
            self._add(_Bubble("note", INTRO_TEXT))
            return
        frame, layout = _card(border=theme.BORDER_ACCENT)
        layout.addWidget(_text("🔒  " + PRIVACY_TEXT, theme.TEXT_PRIMARY, 14))
        row = QHBoxLayout()
        row.addStretch()
        button = widgets.outline_button("了解，開始使用")
        button.clicked.connect(self._on_privacy_ack)
        row.addWidget(button)
        layout.addLayout(row)
        self.privacy_button = button
        self._privacy_card = frame
        self._add(frame)

    def _on_privacy_ack(self) -> None:
        self._settings.setValue(SETTINGS_PRIVACY_ACK, True)
        self._settings.sync()
        if self._privacy_card is not None:
            self._list.removeWidget(self._privacy_card)
            self._privacy_card.deleteLater()
            self._privacy_card = None
        self._add(_Bubble("note", INTRO_TEXT))
        self._set_busy(self._busy)
        if self._analyze_after_ack:
            self._analyze_after_ack = False
            self._on_analyze()

    # ── 按鈕 ────────────────────────────────────────────

    def _on_analyze(self) -> None:
        if self._busy or not self._privacy_ok():
            return
        self.analysis_requested.emit()

    def _on_send(self) -> None:
        question = self.input.text().strip()
        if not question or self._busy or not self._privacy_ok():
            return
        if not self._api_key(self._on_send):
            return  # 問題留在輸入框，設好金鑰回來按「重試」（或直接再按送出）
        self.input.clear()
        self._add(_Bubble("user", question))
        self._ask(question)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        ready = not busy and self._privacy_ok()
        self.analyze_button.setEnabled(ready)
        self.analyze_button.setText(theme.button_text("🔄", "重新分析") if self._record is not None
                                    else theme.button_text("🔍", "分析我的混音"))
        self.input.setEnabled(ready)
        self.send_button.setEnabled(ready)

    def _update_status(self) -> None:
        name = self._model.name if self._model is not None else (self._record.model_name if self._record else "")
        self.status_label.setText(f"AI 模型：{short_model_name(name)}（免費）" if name
                                  else "MixMentor 量混音，免費的 AI 模型根據數字給建議")
        self.status_label.setToolTip(f"{name}（OpenRouter）" if name else "")

    # ── 訊息 ────────────────────────────────────────────

    def _add(self, widget: QWidget, scroll_to: QWidget | None = None) -> QWidget:
        """加在對話最後，捲到最底；有 `scroll_to` 就捲到那個元件的頂端（長的建議從總評開始讀）。版面要等一下才排好，
        所以捲動等 `rangeChanged`（＋保險的 singleShot）。"""
        self._list.insertWidget(self._list.count() - 1, widget)
        self._autoscroll_to = scroll_to
        self._autoscroll_pending = True
        QTimer.singleShot(0, self._apply_autoscroll)
        return widget

    def _on_scroll_range(self, _lo: int, _hi: int) -> None:
        if self._autoscroll_pending:
            self._apply_autoscroll()

    def _apply_autoscroll(self) -> None:
        bar = self.scroll.verticalScrollBar()
        target = self._autoscroll_to
        if target is not None and isValid(target):
            bar.setValue(min(bar.maximum(), max(0, target.y() - 4)))
        else:
            bar.setValue(bar.maximum())
        QTimer.singleShot(300, self._end_autoscroll)

    def _end_autoscroll(self) -> None:
        self._autoscroll_pending = False

    def _add_error(self, text: str, actions=(), detail: str = "") -> _Bubble:
        bubble = _Bubble("error", text, actions)
        if detail:
            bubble.setToolTip(detail)
        self._add(bubble)
        self._notify_unread()  # 學員要處理（重試、設金鑰）
        return bubble

    def _remove_thinking(self) -> None:
        if self._thinking is not None:
            self._list.removeWidget(self._thinking)
            self._thinking.deleteLater()
            self._thinking = None

    def _show_reply(self, record: AdviceRecord) -> QWidget | None:
        """分析之後 AI 的回覆：總評＋建議卡片；看不懂（不是 JSON）就直接顯示文字；還沒有回覆就給一顆「請 AI 給建議」。"""
        if record.advice is None and not record.text:
            return self._add(_Bubble("note", "這次的分析還沒有 AI 建議。", [("請 AI 給建議", self._request_advice)]))
        if record.advice is None:
            return self._add(_Bubble("ai", record.text))
        first = self._add(_Bubble("ai", record.advice.summary or "（AI 沒有寫總評）", caption="AI 助理的分析報告"))
        for i, suggestion in enumerate(record.advice.suggestions, 1):
            card = _SuggestionCard(i, suggestion)
            card.guide_clicked.connect(self._on_guide)
            self._add(card)
        if not record.advice.suggestions:
            self._add(_Bubble("note", "AI 覺得目前不用特別調整。"))
        self._add(_Bubble("note", CLOSING_TEXT), scroll_to=first)
        return first

    def suggestion_cards(self) -> list[_SuggestionCard]:
        return [w for w in self.messages() if isinstance(w, _SuggestionCard)]

    def _on_guide(self, suggestion: Suggestion) -> None:
        hint = suggestion.title + (f"：建議 {suggestion.value}" if suggestion.value else "")
        self.guide_requested.emit(suggestion.effect, suggestion.param, hint)

    # ── 跟 AI 要東西 ────────────────────────────────────

    def _api_key(self, retry) -> str:
        """金鑰（不顯示、不記錄）。沒有就說明＋「前往設定頁」「重試」，回傳空字串。"""
        key = ai_client.api_key(self._settings)
        if not key:
            self._add_error(NO_KEY_TEXT, [("前往設定頁", self.settings_requested.emit), ("重試", retry)])
        return key

    def _start_wait(self, request: ai_client.AiRequest, text: str, handler, hint: str = "") -> None:
        self._pending = request
        self._cancelled = False
        self._remove_thinking()
        self._thinking = _ThinkingRow(text, hint)
        self._thinking.cancel_clicked.connect(self._cancel_pending)
        self._add(self._thinking)
        self._set_busy(True)
        request.finished.connect(lambda result, r=request: self._on_wait_done(r, result, handler))

    def _cancel_pending(self) -> None:
        if self._pending is not None:
            self._cancelled = True
            self._pending.abort()

    def _on_wait_done(self, request, result: ai_client.AiResult, handler) -> None:
        if request is not self._pending:
            return  # 已經清空對話／取消過的
        self._pending = None
        self._remove_thinking()
        self._set_busy(False)
        if self._cancelled:
            self._add(_Bubble("note", "已取消。"))
            return
        handler(result)

    def _with_model(self, then, retry) -> None:
        """挑一個免費模型（模型列表同一次開 App 共用，抓一次就好）再做 `then(model)`。"""
        models = self._client.free_models
        if models is not None:
            model = ai_client.pick_free_model(models)
            if model is not None:
                then(model)
                return

        def on_models(result: ai_client.AiResult) -> None:
            if not result.ok:
                self._add_error(result.error, [("重試", retry)], result.detail)
                return
            model = ai_client.pick_free_model(result.data)
            if model is None:
                self._add_error("目前找不到可以用的免費模型，請稍後再試。", [("重試", retry)])
                return
            then(model)

        self._start_wait(self._client.models(), "找可以用的免費模型…", on_models)

    def _request_advice(self) -> None:
        if self._record is None or self._busy:
            return
        key = self._api_key(self._request_advice)
        if key:
            self._with_model(lambda model: self._send_advice(key, model, structured=True), self._request_advice)

    def _send_advice(self, key: str, model: ai_client.FreeModel, structured: bool, think: bool = True) -> None:
        context = self._context_provider()
        messages = advice_messages(self._record.analysis, context.state_text, context.tutorial, context.state,
                                   previous=self._previous)
        extra = _request_extra(model, structured, think)
        request = self._client.chat(key, model.id, messages, max_tokens=ADVICE_MAX_TOKENS, extra=extra)
        structured = "response_format" in extra
        self._start_wait(request, f"AI 正在看分析結果…（{short_model_name(model.name)}）",
                         lambda result: self._on_advice(result, key, model, messages, structured, think), WAIT_HINT)

    def _on_advice(self, result: ai_client.AiResult, key: str, model: ai_client.FreeModel, messages: list,
                   structured: bool, think: bool = True) -> None:
        if not result.ok:
            if structured and result.status == 400:
                self._send_advice(key, model, structured=False, think=think)  # 不吃 response_format：不加再問一次
                return
            if result.status == 404:
                self._client.free_models = None  # 模型可能下架了：重試時重新抓列表、換一個
            self._add_error(result.error, [("重試", self._request_advice)], result.detail)
            return
        text = _reply_text(result)
        truncated = ai_client.finish_reason(result.data) == "length"
        advice = parse_advice(text) if text else None
        # 想太久、寫不完：沒有內容，或內容寫到一半、JSON 看不懂（2026-12-01 使用者回報聊天室只顯示一段沒寫完的 JSON）
        # → 不思考再問一次
        if think and model.reasoning and truncated and advice is None:
            self._send_advice(key, model, structured, think=False)
            return
        if not text:
            self._add_error("AI 沒有給出內容（可能想太久被截斷了），請再試一次。", [("重試", self._request_advice)])
            return
        partial = False
        if advice is None and looks_like_json(text):
            advice = parse_advice_partial(text)  # 還是沒寫完：救回寫完的總評、建議
            partial = advice is not None
            if advice is None:  # 救不回來：不要把一段沒寫完的 JSON 丟給學員看
                self._add_error("AI 的回覆沒寫完（被截斷了），請再試一次。", [("重試", self._request_advice)])
                return
        record = self._record
        record.advice = advice
        record.text = "" if advice is not None else text
        record.model_id, record.model_name = model.id, model.name
        self._model = model
        # 救回來的：對話紀錄放整理過的（沒寫完的 JSON 換成救回來的部分），追問時 AI 才看得懂前面說了什麼
        self._history = messages + [{"role": "assistant", "content": record.reply_text() if partial else text}]
        self._history_head = len(self._history)
        self._update_status()
        self._show_reply(record)
        if partial:
            self._add(_Bubble("note", "AI 的回覆被截斷了，上面只顯示寫完的部分。",
                              [("請 AI 重新給建議", self._request_advice)]))
        self._set_busy(False)
        self._notify_unread()  # 分析報告＋建議卡片算一則（一次回覆）
        self.record_changed.emit(record)
        self.analysis_updated.emit(record)

    def _conversation_base(self, context: AiContext) -> list[dict]:
        """追問前面要帶的對話：已經有對話就用（留最近幾輪）；從存檔還原的（沒有對話）用分析＋上次的建議重建。"""
        if self._history:
            return trim_history(self._history, self._history_head)
        record = self._record
        if record is not None and (record.advice is not None or record.text):
            base = advice_messages(record.analysis, context.state_text, context.tutorial, context.state)
            base.append({"role": "assistant", "content": record.reply_text()})
        else:
            base = context_messages(record.analysis if record is not None else None, context.state_text,
                                    context.tutorial, context.state)
        self._history = list(base)
        self._history_head = len(base)
        return base

    def _ask(self, question: str) -> None:
        if self._busy:
            return
        key = self._api_key(lambda q=question: self._ask(q))
        if key:
            self._with_model(lambda model: self._send_question(key, model, question),
                             lambda q=question: self._ask(q))

    def _send_question(self, key: str, model: ai_client.FreeModel, question: str, think: bool = True) -> None:
        context = self._context_provider()
        messages = self._conversation_base(context) + [followup_message(question, context.state_text)]
        request = self._client.chat(key, model.id, messages, max_tokens=FOLLOWUP_MAX_TOKENS,
                                    extra=_request_extra(model, False, think))
        self._start_wait(request, f"AI 正在想…（{short_model_name(model.name)}）",
                         lambda result: self._on_answer(result, key, model, messages, question, think), WAIT_HINT)

    def _on_answer(self, result: ai_client.AiResult, key: str, model: ai_client.FreeModel, messages: list,
                   question: str, think: bool = True) -> None:
        if not result.ok:
            if result.status == 404:
                self._client.free_models = None
            self._add_error(result.error, [("重試", lambda q=question: self._ask(q))], result.detail)
            return
        text = _reply_text(result)
        if not text and think and model.reasoning and ai_client.finish_reason(result.data) == "length":
            self._history = messages[:-1]  # 同一個問題不思考再問一次
            self._send_question(key, model, question, think=False)
            return
        if not text:
            self._add_error("AI 沒有給出內容（可能想太久被截斷了），請再試一次。",
                            [("重試", lambda q=question: self._ask(q))])
            return
        self._model = model
        self._update_status()
        self._history = messages + [{"role": "assistant", "content": text}]
        bubble = _Bubble("ai", text)
        self._add(bubble, scroll_to=bubble)
        self._notify_unread()


def _request_extra(model: ai_client.FreeModel, structured: bool, think: bool) -> dict:
    """送給 OpenRouter 的額外參數：支援結構化輸出就加 `response_format`；推理型模型加思考量（`ui.ai_advisor` 的
    `REASONING_LOW`，被截斷重問時 `REASONING_OFF`）。"""
    extra: dict = {}
    if structured and model.structured_outputs:
        extra["response_format"] = ADVICE_RESPONSE_FORMAT
    if model.reasoning:
        extra["reasoning"] = REASONING_LOW if think else REASONING_OFF
    return extra


def _reply_text(result: ai_client.AiResult) -> str:
    try:
        return ai_client.chat_text(result.data).strip()
    except (KeyError, IndexError, TypeError, AttributeError):
        return ""


def _stamp(when: float) -> str:
    return datetime.fromtimestamp(when).strftime("%m/%d %H:%M") if when else "時間不明"


# ── 「帶我去調」的提示框 ──────────────────────────────

class GuideHighlight(QWidget):
    """「帶我去調」：在目標控制外面畫一圈會閃的薄荷綠框＋提示，`GUIDE_DURATION_MS` 後自己消失。疊在混音頁最上層、
    不擋滑鼠（學員可以直接動那顆旋鈕）；每 40ms 跟著目標重新定位（捲動、縮放都對得上），畫的範圍限制在
    `clip` 元件（混音頁的捲動區）裡面，捲出去的部分不會畫到頂端那排上。"""

    finished = Signal()

    def __init__(self, host: QWidget, target: QWidget, target_rect: QRect | None, text: str,
                 clip: QWidget | None = None, duration_ms: int = GUIDE_DURATION_MS) -> None:
        super().__init__(host)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._target = target
        self._target_rect = target_rect
        self._text = text
        self._clip = clip
        self._duration = duration_ms / 1000.0
        self._started = time.perf_counter()
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._tick)
        self.setGeometry(host.rect())
        self.show()
        self.raise_()
        self._timer.start()

    def ring_rect(self) -> QRect | None:
        """目標在這個疊層上的位置（外擴 6px）；目標不見了（被刪掉、收起來）回傳 None。"""
        target = self._target
        if not isValid(target) or not target.isVisible():
            return None
        rect = self._target_rect if self._target_rect is not None else target.rect()
        top_left = target.mapTo(self.parentWidget(), rect.topLeft())
        return QRect(top_left, rect.size()).adjusted(-6, -6, 6, 6)

    def text(self) -> str:
        return self._text

    def stop(self) -> None:
        if not self._timer.isActive():
            return
        self._timer.stop()
        self.hide()
        self.deleteLater()
        self.finished.emit()

    def _tick(self) -> None:
        if time.perf_counter() - self._started > self._duration or self.ring_rect() is None:
            self.stop()
            return
        parent = self.parentWidget()
        if self.geometry() != parent.rect():
            self.setGeometry(parent.rect())
        self.raise_()
        self.update()

    def _clip_rect(self) -> QRect:
        if self._clip is not None and isValid(self._clip):
            return QRect(self._clip.mapTo(self.parentWidget(), self._clip.rect().topLeft()), self._clip.size())
        return self.rect()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        ring = self.ring_rect()
        if ring is None:
            return
        elapsed = time.perf_counter() - self._started
        fade = max(0.0, min(1.0, (self._duration - elapsed) / 0.6, elapsed / 0.15))
        pulse = 0.5 + 0.5 * math.sin(elapsed * 2.0 * math.pi / 1.1)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setClipRect(self._clip_rect())
        glow = QColor(theme.ACCENT2)
        glow.setAlphaF(0.25 * fade * (0.5 + 0.5 * pulse))
        painter.setPen(QPen(glow, 8))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(ring).adjusted(-3, -3, 3, 3), 12, 12)
        ring_color = QColor(theme.ACCENT2)
        ring_color.setAlphaF(fade * (0.6 + 0.4 * pulse))
        painter.setPen(QPen(ring_color, 3))
        painter.drawRoundedRect(QRectF(ring), 10, 10)
        self._paint_callout(painter, ring, fade)

    def callout_rect(self, ring: QRect | None = None) -> QRect | None:
        ring = ring if ring is not None else self.ring_rect()
        if ring is None or not self._text:
            return None
        font = self._callout_font()
        fm = QFontMetrics(font)
        max_w = min(360, self.width() - 16)
        text_rect = fm.boundingRect(QRect(0, 0, max_w - 24, 1000), Qt.TextFlag.TextWordWrap, self._text)
        w, h = text_rect.width() + 24, text_rect.height() + 16
        x = max(8, min(ring.center().x() - w // 2, self.width() - w - 8))
        clip = self._clip_rect()
        below = ring.bottom() + 8
        y = below if below + h <= clip.bottom() - 4 else ring.top() - 8 - h
        return QRect(x, max(clip.top() + 4, y), w, h)

    def _callout_font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(theme.fs(15))
        font.setBold(True)
        return font

    def _paint_callout(self, painter: QPainter, ring: QRect, fade: float) -> None:
        box = self.callout_rect(ring)
        if box is None:
            return
        bg = QColor(theme.PANEL_ELEVATED)
        bg.setAlphaF(0.96 * fade)
        border = QColor(theme.ACCENT2)
        border.setAlphaF(fade)
        painter.setPen(QPen(border, 1.5))
        painter.setBrush(bg)
        painter.drawRoundedRect(QRectF(box), 10, 10)
        color = QColor(theme.TEXT_PRIMARY)
        color.setAlphaF(fade)
        painter.setPen(color)
        painter.setFont(self._callout_font())
        painter.drawText(box.adjusted(12, 8, -12, -8), int(Qt.TextFlag.TextWordWrap), self._text)


def panel_geometry(width: int, height: int) -> QRect:
    """對話視窗在混音頁（`width`×`height`）裡的位置：寬:高＝`PANEL_ASPECT`，在放得下的範圍裡盡量大，靠右下。"""
    avail_h = max(160, height - PANEL_EDGE - OVERLAY_MARGIN_BOTTOM)
    avail_w = max(PANEL_MIN_WIDTH, min(width - 2 * OVERLAY_MARGIN_RIGHT, int(width * PANEL_MAX_WIDTH_FRACTION)))
    pw = min(avail_w, int(avail_h * PANEL_ASPECT))
    ph = int(round(pw / PANEL_ASPECT))
    return QRect(width - OVERLAY_MARGIN_RIGHT - pw, height - OVERLAY_MARGIN_BOTTOM - ph, pw, ph)


def place_overlay(page: QWidget, button: QWidget, panel: QWidget) -> None:
    """按鈕放在混音頁右下角；對話視窗靠右下、照 `panel_geometry()` 盡量大（打開時蓋住按鈕，按鈕由 `MixPage` 藏起來）。"""
    w, h = page.width(), page.height()
    button.move(w - BUTTON_SIZE - OVERLAY_MARGIN_RIGHT, h - BUTTON_SIZE - OVERLAY_MARGIN_BOTTOM)
    panel.setGeometry(panel_geometry(w, h))
