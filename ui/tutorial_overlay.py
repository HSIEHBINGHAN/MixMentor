"""
新手引導的畫面（2026-11-17，第 1 階段）：教學卡片＋目標外面的框。

- `TutorialOverlay(host)`：在 `host`（主視窗）上面放兩個獨立的子元件——
  - `_TourHighlight`：蓋滿 host、**不擋滑鼠**（被框住的按鈕照樣按得到），只畫目標外面的薄荷綠框（靜態，
    跟 AI「帶我去調」那個會閃、有提示泡泡的 `GuideHighlight` 分得出來；兩個是不同的元件，互不影響）；
  - `_TourCard`：教學卡片（標題、內文、2 / 8、上一步／下一步／跳過這一步／✕ 結束導覽），可以按，但只佔一小塊，
    擺在不會蓋住目標的位置。
- 位置：目標在 host 裡「看得到」的範圍（`visible_rect()`：被捲動區、父元件切掉的部分扣掉），卡片照
  `find_box()` 放在目標下面／上面／右邊／左邊第一個放得下的地方（框很大時卡片變窄再找，但不窄過按鈕列），夾在視窗裡；
  也讓開 `obstacles`（AI「帶我去調」的框和提示、開著的 AI 對話視窗）。哪裡都放不下（例如視窗 1060 寬＋字體特大）
  才壓到框，挑壓到最少的位置（`least_overlap_box()`，`overlapping` 記著）。視窗大小改變（事件過濾）、捲動或
  版面變動（顯示中每 100ms 檢查一次）會重新定位；目標不見了（被刪掉、藏起來、捲出去）就不畫框、卡片改成純文字的位置。
- 第 3 階段的「常駐提示氣泡」用 `visible_rect()` 算目標的範圍（擺放規則在 `tutorial_hints.place_hint()`）。
- 可以縮小（`minimizable=True`，混音實戰教學用；2026-11-30 使用者：「卡片會擋到上方混音區域，點叉叉又會直接結束教學」）：
  卡片上多「結束教學」和「—」，✕ 跟「—」一樣只是縮成一顆小膠囊（`_TourPill`：「實戰教學 2/9・標題　展開 ▴」，
  點一下展開），框照樣畫；要結束按「結束教學」（`end_requested`）。膠囊放在右下角附近、讓開框、`obstacles` 和
  `pill_obstacles`（看得到的按鈕）。`show_step(expand=True)`（換步、畫面狀態變了＝有新的說明）會自動展開。
  新手導覽沒有這些，✕ 照舊＝`close_requested`。

這個模組只負責畫面：按鈕發訊號（`back_requested` 等），要做什麼由外面決定（`TutorialController`）。
"""

from __future__ import annotations

import functools

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen, QRegion
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget
from shiboken6 import isValid

from . import theme, widgets

CARD_WIDTH = 400 + 20 * theme.FONT_OFFSET  # 教學卡片的寬度（窄視窗時縮到放得下）
MIN_CARD_WIDTH = 220 + 10 * theme.FONT_OFFSET
# 放不下時依序試（變窄、變高）；實際上不會窄過卡片版面的最小寬度（按鈕列放得下），見 `TutorialOverlay.reposition()`
NARROW_CARD_WIDTHS = (340 + 15 * theme.FONT_OFFSET, 300 + 12 * theme.FONT_OFFSET, 260 + 10 * theme.FONT_OFFSET,
                      MIN_CARD_WIDTH)
EDGE_MARGIN = 16                           # 卡片離視窗邊緣至少這麼多
TARGET_GAP = 14                            # 卡片離目標的距離
RING_PAD = 6                               # 框比目標大一圈
REPOSITION_MS = 100                        # 顯示中多久檢查一次目標的位置（捲動、版面變動）
SIDES = ("below", "above", "right", "left")


# ── 位置計算（常駐提示氣泡也用） ──────────────────────────

def visible_rect(widget: QWidget | None, host: QWidget) -> QRect | None:
    """`widget` 在 `host` 座標裡實際看得到的範圍：被父元件（捲動區的 viewport 等）切掉的部分扣掉。
    元件不存在、沒顯示、不在 host 裡、或整個被切掉 → None。"""
    if widget is None or not isValid(widget) or not isValid(host) or not widget.isVisible():
        return None
    if widget is not host and not host.isAncestorOf(widget):
        return None
    rect = QRect(widget.mapTo(host, QPoint(0, 0)), widget.size())
    parent = widget.parentWidget()
    while parent is not None and parent is not host:
        rect = rect.intersected(QRect(parent.mapTo(host, QPoint(0, 0)), parent.size()))
        parent = parent.parentWidget()
    rect = rect.intersected(host.rect())
    return rect if rect.width() > 2 and rect.height() > 2 else None


GRID_STEP = 16  # 四邊都放不下時，在範圍裡每隔幾 px 找一個不壓到任何目標的位置


def find_box(size: QSize, avoid: QRect | None, bounds: QRect, obstacles=None, gap: int = TARGET_GAP,
             sides=SIDES) -> QRect | None:
    """不壓到任何 `obstacles`（預設＝`avoid`）的位置：先試 `avoid` 的下／上／右／左，都不行就在 `bounds` 裡找離
    `avoid` 最近的空位。找不到回傳 None。"""
    w, h = min(size.width(), bounds.width()), min(size.height(), bounds.height())
    obstacles = [r for r in (obstacles if obstacles is not None else [avoid]) if r is not None and not r.isEmpty()]

    def clamp_x(x: int) -> int:
        return max(bounds.left(), min(x, bounds.right() - w + 1))

    def clamp_y(y: int) -> int:
        return max(bounds.top(), min(y, bounds.bottom() - h + 1))

    def free(box: QRect) -> bool:
        return bounds.contains(box) and not any(box.intersects(r) for r in obstacles)

    if avoid is None or avoid.isEmpty():
        box = QRect(clamp_x(bounds.center().x() - w // 2), bounds.bottom() - h + 1, w, h)
        return box if free(box) else None
    for side in sides:
        if side == "below":
            box = QRect(clamp_x(avoid.center().x() - w // 2), avoid.bottom() + 1 + gap, w, h)
        elif side == "above":
            box = QRect(clamp_x(avoid.center().x() - w // 2), avoid.top() - gap - h, w, h)
        elif side == "right":
            box = QRect(avoid.right() + 1 + gap, clamp_y(avoid.center().y() - h // 2), w, h)
        else:  # left
            box = QRect(avoid.left() - gap - w, clamp_y(avoid.center().y() - h // 2), w, h)
        if free(box):
            return box
    best, best_dist = None, None
    center = avoid.center()
    for y in range(bounds.top(), bounds.bottom() - h + 2, GRID_STEP):
        for x in range(bounds.left(), bounds.right() - w + 2, GRID_STEP):
            box = QRect(x, y, w, h)
            if free(box):
                c = box.center()
                dist = (c.x() - center.x()) ** 2 + (c.y() - center.y()) ** 2
                if best_dist is None or dist < best_dist:
                    best, best_dist = box, dist
    return best


def nearest_free_box(size: QSize, anchor: QPoint, bounds: QRect, obstacles, step: int = GRID_STEP) -> QRect | None:
    """`bounds` 裡離 `anchor` 最近、不壓到 `obstacles` 的位置（每隔 `step` px 一格，貼齊右／下邊也算）。候選位置先照
    距離排好、找到第一個空的就停——膠囊通常在角落附近就放得下，不用掃完整個視窗。找不到回傳 None。"""
    w, h = min(size.width(), bounds.width()), min(size.height(), bounds.height())
    xs = sorted({*range(bounds.left(), bounds.right() - w + 2, step), bounds.right() - w + 1})
    ys = sorted({*range(bounds.top(), bounds.bottom() - h + 2, step), bounds.bottom() - h + 1})
    cx, cy = anchor.x() - w // 2, anchor.y() - h // 2
    for _dist, x, y in sorted(((x - cx) ** 2 + (y - cy) ** 2, x, y) for y in ys for x in xs):
        box = QRect(x, y, w, h)
        if not any(box.intersects(r) for r in obstacles):
            return box
    return None


def overlap_area(box: QRect, obstacles) -> int:
    total = 0
    for r in obstacles:
        inter = box.intersected(r)
        total += inter.width() * inter.height() if not inter.isEmpty() else 0
    return total


FALLBACK_STEP = 32  # 哪裡都會壓到時，每隔幾 px 找一個壓到最少的位置


def least_overlap_box(size: QSize, avoid: QRect | None, bounds: QRect, obstacles) -> tuple[QRect, int]:
    """哪裡都會壓到時：在 `bounds` 裡找壓到 `obstacles` 面積最小的位置（一樣小的話離 `avoid` 最近）。
    回傳 (位置, 壓到的面積)。2026-11-17 第 4 階段：以前只比四個角，1280×720＋字體特大時卡片蓋掉半條音軌。"""
    w, h = min(size.width(), bounds.width()), min(size.height(), bounds.height())
    obstacles = [r for r in obstacles if r is not None and not r.isEmpty()]
    center = avoid.center() if avoid is not None and not avoid.isEmpty() else bounds.center()
    xs = sorted({*range(bounds.left(), bounds.right() - w + 2, FALLBACK_STEP), bounds.right() - w + 1})
    ys = sorted({*range(bounds.top(), bounds.bottom() - h + 2, FALLBACK_STEP), bounds.bottom() - h + 1})
    best, best_key = None, None
    for y in ys:
        for x in xs:
            box = QRect(x, y, w, h)
            c = box.center()
            key = (overlap_area(box, obstacles), (c.x() - center.x()) ** 2 + (c.y() - center.y()) ** 2)
            if best_key is None or key < best_key:
                best, best_key = box, key
    return best, best_key[0]


def place_box(size: QSize, avoid: QRect | None, bounds: QRect, gap: int = TARGET_GAP, sides=SIDES,
              obstacles=None) -> QRect:
    """`size` 大小的方塊要放哪：`find_box()` 找得到不壓到目標的位置就用；沒有目標 → 下方中間；
    哪裡都會壓到 → 壓到最少的位置（`least_overlap_box()`）。一定夾在 `bounds` 裡。"""
    w, h = min(size.width(), bounds.width()), min(size.height(), bounds.height())
    box = find_box(QSize(w, h), avoid, bounds, obstacles, gap, sides)
    if box is not None:
        return box
    if avoid is None or avoid.isEmpty():
        return QRect(max(bounds.left(), min(bounds.center().x() - w // 2, bounds.right() - w + 1)),
                     bounds.bottom() - h + 1, w, h)
    obstacles = [r for r in (obstacles if obstacles is not None else [avoid]) if r is not None]
    return least_overlap_box(QSize(w, h), avoid, bounds, obstacles)[0]


# ── 目標外面的框 ─────────────────────────────────────

class _TourHighlight(QWidget):
    """蓋滿 host、不擋滑鼠，只畫框（靜態薄荷綠；AI 的 GuideHighlight 是會閃的那種）。"""

    def __init__(self, host: QWidget) -> None:
        super().__init__(host)
        self.setObjectName("tourHighlight")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._rects: list[QRect] = []
        self._on_top: list[QRect] = []

    def rects(self) -> list[QRect]:
        return list(self._rects)

    def set_rects(self, rects: list[QRect], on_top=()) -> None:
        """`on_top`：要蓋在框上面的視窗（開著的 AI 助理）：框在那裡面不畫，看起來就是被那個視窗蓋住。"""
        on_top = list(on_top)
        if rects != self._rects or on_top != self._on_top:
            self._rects = list(rects)
            self._on_top = on_top
            self.update()

    def covers_for(self, rect: QRect) -> list[QRect]:
        """蓋住這個框的視窗：目標本身就在那個視窗裡面（框的是視窗裡的東西）不算。"""
        return [top for top in self._on_top if not top.contains(rect)]

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if not self._rects:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for rect in self._rects:
            covers = self.covers_for(rect)
            if covers:
                visible = QRegion(self.rect())
                for top in covers:
                    visible -= QRegion(top)
                painter.setClipRegion(visible)
            else:
                painter.setClipping(False)
            ring = QRectF(rect.adjusted(-RING_PAD, -RING_PAD, RING_PAD, RING_PAD))
            glow = QColor(theme.ACCENT2)
            glow.setAlphaF(0.22)
            painter.setPen(QPen(glow, 8))
            painter.drawRoundedRect(ring.adjusted(-3, -3, 3, 3), 12, 12)
            painter.setPen(QPen(QColor(theme.ACCENT2), 2.5))
            painter.drawRoundedRect(ring, 10, 10)


# ── 教學卡片 ─────────────────────────────────────────

@functools.lru_cache(maxsize=None)
def _small_button_qss(primary: bool) -> str:
    """卡片按鈕的樣式：主要＝紫色漸層、次要＝外框。共用按鈕的內距是給大按鈕的；卡片上的按鈕小一點、文字置中。"""
    sample = widgets.gradient_button("") if primary else widgets.outline_button("")
    return (sample.styleSheet() + f"QPushButton {{ padding: 7px 14px; text-align: center; "
                                  f"font-size: {theme.fs(14)}px; }}"
                                  f"QPushButton:disabled {{ border: 1px solid {theme.BORDER}; }}")


def _small_button(text: str, primary: bool = False) -> QPushButton:
    btn = QPushButton(text)
    btn.setStyleSheet(_small_button_qss(primary))
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    return btn


def _icon_button_qss() -> str:
    """卡片右上角的 ✕／— 按鈕。"""
    return (f"QPushButton {{ background: transparent; border: none; color: {theme.TEXT_SECONDARY}; "
            f"font-size: {theme.fs(16)}px; padding: 0 4px; }}"
            f"QPushButton:hover {{ color: {theme.TEXT_PRIMARY}; }}")


class _TourCard(QFrame):
    back_clicked = Signal()
    next_clicked = Signal()
    skip_clicked = Signal()
    close_clicked = Signal()
    minimize_clicked = Signal()
    end_clicked = Signal()
    action_clicked = Signal(str)

    def __init__(self, host: QWidget, show_skip: bool = True, close_tooltip: str = "", minimizable: bool = False,
                 minimize_tooltip: str = "", end_text: str = "", end_tooltip: str = "") -> None:
        """`minimizable`：多「結束教學」（`end_text`）和「—」兩顆（混音實戰教學）；沒有的話這兩個是 None。"""
        super().__init__(host)
        self.setObjectName("tourCard")
        self._show_skip = show_skip  # 混音實戰教學沒有「跳過這一步」（「下一步」本來就隨時能按）
        # 2026-11-17 使用者：「教學與標示分清楚——框選的標示維持藍綠色，教學視窗的外框改為紫色霓虹風格」
        self.setStyleSheet(
            f"#tourCard {{ background-color: {theme.PANEL_ELEVATED}; border: 2px solid {theme.ACCENT}; "
            f"border-radius: 14px; }}"
        )
        widgets.apply_glow(self, color=theme.ACCENT, blur=42, alpha=210)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 16)
        layout.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.progress_label = QLabel()
        self.progress_label.setStyleSheet(f"color: {theme.ACCENT2}; font-size: {theme.fs(14)}px; "
                                          f"font-weight: bold; background: transparent;")
        head.addWidget(self.progress_label)
        head.addStretch()
        # 「跳過這一步」放在上面這排（2026-11-17 第 4 階段）：放在下面跟「上一步」「下一步」同一排時，
        # 按鈕列最少要 286px（字體特大 334），卡片沒辦法變窄去避開很大的框
        self.skip_button = widgets.link_label("跳過這一步")
        self.skip_button.clicked.connect(self.skip_clicked.emit)
        head.addWidget(self.skip_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.end_button: QPushButton | None = None
        self.minimize_button: QPushButton | None = None
        if minimizable:
            # 「結束教學」用不顯眼的灰字（不要比「下一步」搶眼）；「—」＝縮小
            self.end_button = QPushButton(end_text or "結束教學")
            self.end_button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.end_button.setToolTip(end_tooltip)
            self.end_button.setStyleSheet(
                f"QPushButton {{ background: transparent; border: none; color: {theme.TEXT_MUTED}; "
                f"font-size: {theme.fs(14)}px; padding: 0 4px; }}"
                f"QPushButton:hover {{ color: {theme.DANGER_TEXT}; }}"
            )
            self.end_button.clicked.connect(self.end_clicked.emit)
            head.addWidget(self.end_button, 0, Qt.AlignmentFlag.AlignVCenter)
            self.minimize_button = QPushButton("—")
            self.minimize_button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.minimize_button.setToolTip(minimize_tooltip)
            self.minimize_button.setStyleSheet(_icon_button_qss())
            self.minimize_button.clicked.connect(self.minimize_clicked.emit)
            head.addWidget(self.minimize_button)
        self.close_button = QPushButton("✕")
        self.close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_button.setToolTip(close_tooltip or "先關掉導覽（不算完成，下次開啟 App 還會問）")
        self.close_button.setStyleSheet(_icon_button_qss())
        self.close_button.clicked.connect(self.close_clicked.emit)
        head.addWidget(self.close_button)
        layout.addLayout(head)

        self.title_label = widgets.WrapLabel()
        self.title_label.setStyleSheet(f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(17)}px; "
                                       f"font-weight: bold; background: transparent;")
        layout.addWidget(self.title_label)
        self.body_label = widgets.WrapLabel()
        self.body_label.setTextFormat(Qt.TextFormat.PlainText)
        self.body_label.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(14)}px; "
                                      f"background: transparent;")
        layout.addWidget(self.body_label)
        self.wait_label = widgets.WrapLabel()
        self.wait_label.setStyleSheet(f"color: {theme.ACCENT2}; font-size: {theme.fs(14)}px; background: transparent;")
        layout.addWidget(self.wait_label)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.back_button = _small_button("‹ 上一步")
        self.back_button.clicked.connect(self.back_clicked.emit)
        buttons.addWidget(self.back_button)
        buttons.addStretch()
        self._action_row = QHBoxLayout()
        self._action_row.setSpacing(8)
        buttons.addLayout(self._action_row)
        self.next_button = _small_button("下一步 ›", primary=True)
        self.next_button.clicked.connect(self.next_clicked.emit)
        buttons.addWidget(self.next_button)
        layout.addLayout(buttons)
        self._buttons = buttons
        self.action_buttons: dict[str, QPushButton] = {}

    def set_content(self, title: str, body: str, index: int, count: int, can_next: bool, wait_hint: str,
                    is_last: bool, actions=(), finish_text: str = "完成", next_text: str = "") -> None:
        """`next_text`：不是最後一步時「下一步」那顆的字（"" ＝「下一步 ›」；實戰教學第 1 步是「對好了」）。"""
        self.progress_label.setText(f"{index + 1} / {count}")
        self.title_label.setText(title)
        self.body_label.setText(body)
        self.set_can_next(can_next, wait_hint)
        # 不能按的「上一步」「下一步」直接不顯示（2026-11-30 使用者要求；新手導覽、混音實戰教學共用這張卡片）
        self.back_button.setEnabled(index > 0)
        self.back_button.setVisible(index > 0)
        self.skip_button.setVisible(self._show_skip and not is_last)
        self.next_button.setText(finish_text if is_last else (next_text or "下一步 ›"))
        # 有額外按鈕（導覽最後一步的「開始混音實戰教學」、實戰教學準備時的「用範例」）時，它們是主要的、放最右邊；
        # 「下一步」那顆（「先不用」）變成外框樣式、排在它們左邊（跟歡迎提示的「稍後再說」「開始導覽」同一種排法）
        lead = bool(actions)
        self.next_button.setStyleSheet(_small_button_qss(not lead))
        self._buttons.removeWidget(self.next_button)  # 上一步、伸縮、額外按鈕列（＋這顆）
        self._buttons.insertWidget(2 if lead else self._buttons.count(), self.next_button)
        for btn in self.action_buttons.values():
            self._action_row.removeWidget(btn)
            btn.deleteLater()
        self.action_buttons = {}
        for action_id, text in actions:
            btn = _small_button(text, primary=True)
            btn.clicked.connect(lambda _c=False, a=action_id: self.action_clicked.emit(a))
            self._action_row.addWidget(btn)
            # 馬上標成顯示：加進版面的新元件 Qt 下一輪事件才顯示，卡片高度會先照「沒有這顆」算，
            # 「上一步」「下一步」都不顯示時（實戰教學準備時只有「用範例」）整排按鈕沒算到、說明文字被擠扁
            btn.show()
            self.action_buttons[action_id] = btn

    def set_can_next(self, can_next: bool, wait_hint: str = "") -> None:
        self.next_button.setEnabled(can_next)
        self.next_button.setVisible(can_next)  # 不能按就不顯示（提示文字說明要先做什麼）
        self.wait_label.setText(wait_hint if not can_next else "")
        self.wait_label.setVisible(bool(wait_hint) and not can_next)

    def height_for(self, width: int) -> int:
        layout = self.layout()
        if layout.hasHeightForWidth():
            return layout.totalHeightForWidth(width)
        return self.sizeHint().height()


PILL_TITLE_MAX = 150 + 8 * theme.FONT_OFFSET  # 膠囊上的步驟名稱最寬多少（太長從後面省略，完整的在 tooltip）


class _TourPill(QFrame):
    """卡片縮小後的小膠囊：「實戰教學 2/9・標題　展開 ▴」，點任何地方＝展開。外框跟卡片同一種紫色霓虹（小一點）。"""

    clicked = Signal()

    def __init__(self, host: QWidget, label: str = "", tooltip: str = "", expand_text: str = "展開 ▴") -> None:
        super().__init__(host)
        self.setObjectName("tourPill")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._label = label
        self._tooltip = tooltip
        widgets.apply_glow(self, color=theme.ACCENT, blur=26, alpha=190)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 6, 14, 6)
        layout.setSpacing(10)
        self.text_label = QLabel()
        self.text_label.setStyleSheet(f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(14)}px; "
                                      f"font-weight: bold; background: transparent;")
        layout.addWidget(self.text_label)
        self.expand_label = QLabel(expand_text)
        self.expand_label.setStyleSheet(f"color: {theme.ACCENT2}; font-size: {theme.fs(14)}px; background: transparent;")
        layout.addWidget(self.expand_label)
        height = QFontMetrics(self.text_label.font()).height() + 2 * 6 + 10
        self.setFixedHeight(height)
        self.setStyleSheet(f"#tourPill {{ background-color: {theme.PANEL_ELEVATED}; border: 2px solid {theme.ACCENT}; "
                           f"border-radius: {height // 2}px; }}")
        for child in (self.text_label, self.expand_label):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)  # 點字也算點膠囊

    def set_step(self, index: int, count: int, title: str) -> None:
        bold = self.text_label.font()
        bold.setPixelSize(theme.fs(14))
        bold.setBold(True)
        # 只寫冒號前面的短名稱（「刪減EQ：先修問題」→「刪減EQ」）：膠囊越窄越塞得進角落，完整標題在 tooltip
        short = title.split("：", 1)[0]
        shown = QFontMetrics(bold).elidedText(short, Qt.TextElideMode.ElideRight, PILL_TITLE_MAX)
        self.text_label.setText(f"{self._label} {index + 1}/{count}・{shown}".strip())
        self.setToolTip(f"{self._label} {index + 1}/{count}・{title}\n{self._tooltip}".strip())
        self.adjustSize()

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


# ── 對外 ──────────────────────────────────────────────

class TutorialOverlay(QObject):
    """教學卡片＋框。只負責畫面，按鈕發訊號；同一個 host 只有一份（重複 `show_step()` 會更新同一張卡片）。"""

    back_requested = Signal()
    next_requested = Signal()
    skip_step_requested = Signal()
    close_requested = Signal()
    end_requested = Signal()            # 「結束教學」（只有可以縮小的卡片有）
    minimized_changed = Signal(bool)
    action_requested = Signal(str)

    def __init__(self, host: QWidget, obstacles=None, show_skip: bool = True, close_tooltip: str = "",
                 minimizable: bool = False, minimize_tooltip: str = "", end_text: str = "", end_tooltip: str = "",
                 pill_label: str = "", pill_tooltip: str = "", pill_expand_text: str = "展開 ▴",
                 pill_obstacles=None, on_top=None) -> None:
        """`obstacles`：每次定位時呼叫，回傳卡片也要讓開的範圍（host 座標，例如 AI「帶我去調」的框和提示）。
        `show_skip`／`close_tooltip`：卡片要不要有「跳過這一步」、✕ 的說明（混音實戰教學跟新手導覽不一樣）。
        `minimizable`：卡片可以縮成小膠囊（✕ 也是縮小，結束要按「結束教學」）；`pill_obstacles` 跟 `obstacles` 一樣
        每次定位時呼叫，回傳膠囊還要讓開的範圍（看得到的按鈕）。
        `on_top`：每次定位時呼叫，回傳要蓋在框上面的視窗（開著的 AI 助理，2026-12-01）：框在那裡面不畫。"""
        super().__init__(host)
        self._host = host
        self._obstacles = obstacles
        self._pill_obstacles = pill_obstacles
        self._on_top = on_top
        self.overlapping = False  # 最近一次定位時哪裡都放不下、卡片只好壓到框（壓到最少的位置）
        self._targets = []  # 元件清單，或每次定位時呼叫的函式（回傳元件清單：目標會換的時候用）
        self._highlight = _TourHighlight(host)
        self._highlight.hide()
        self._card = _TourCard(host, show_skip=show_skip, close_tooltip=close_tooltip, minimizable=minimizable,
                               minimize_tooltip=minimize_tooltip, end_text=end_text, end_tooltip=end_tooltip)
        self._card.hide()
        self._card.back_clicked.connect(self.back_requested.emit)
        self._card.next_clicked.connect(self.next_requested.emit)
        self._card.skip_clicked.connect(self.skip_step_requested.emit)
        self._card.action_clicked.connect(self.action_requested.emit)
        self._minimized = False
        self._pill: _TourPill | None = None
        if minimizable:
            self._pill = _TourPill(host, label=pill_label, tooltip=pill_tooltip, expand_text=pill_expand_text)
            self._pill.hide()
            self._pill.clicked.connect(self.expand)
            self._card.close_clicked.connect(self.minimize)  # ✕＝縮小（不會不小心結束）
            self._card.minimize_clicked.connect(self.minimize)
            self._card.end_clicked.connect(self.end_requested.emit)
        else:
            self._card.close_clicked.connect(self.close_requested.emit)
        self._timer = QTimer(self)
        self._timer.setInterval(REPOSITION_MS)
        self._timer.timeout.connect(self.reposition)
        self._layout_key = None  # 上一次找卡片位置時的條件（沒變就不重找）
        host.installEventFilter(self)

    # 給測試／外面看狀態
    def card(self) -> _TourCard:
        return self._card

    def highlight_rects(self) -> list[QRect]:
        return self._highlight.rects() if self._highlight.isVisible() else []

    def pill(self) -> "_TourPill | None":
        return self._pill

    def is_showing(self) -> bool:
        """卡片（或縮小後的膠囊）在畫面上。"""
        return self._card.isVisible() or (self._pill is not None and self._pill.isVisible())

    def is_minimized(self) -> bool:
        return self._minimized

    def show_step(self, step, index: int, count: int, targets=(), can_next: bool = True, body: str | None = None,
                  actions=None, expand: bool = True) -> None:
        """顯示一步：`step` 是 `TourStep`；`targets` 是要框的元件（或回傳元件清單的函式；空的＝純文字卡片）；
        `body` 不是 None 時取代步驟的內文（例如多一句「要先進到混音工作區才看得到」）；
        `actions` 不是 None 時取代額外按鈕（預設：只有最後一步才放 `step.actions`）；
        `expand`：縮小中的話展開（有新的說明時）；False＝維持縮小，只更新膠囊上的字。"""
        is_last = index >= count - 1
        if actions is None:
            actions = step.actions if is_last else ()
        self._card.set_content(step.title, step.body if body is None else body, index, count, can_next,
                               step.wait_hint, is_last, actions, step.finish_text, step.next_text)
        if self._pill is not None:
            self._pill.set_step(index, count, step.title)
        if expand:
            self._set_minimized(False, show=False)
        self.set_targets(targets)
        self._highlight.show()
        if self._minimized:
            self._pill.show()
        else:
            self._card.show()
        self._layout_key = None  # 卡片顯示之後樣式才套上，高度要重量一次
        self.reposition()
        self._raise()
        self._timer.start()

    def minimize(self) -> None:
        """縮成小膠囊（只有 `minimizable` 的卡片可以；框照樣畫）。"""
        if self._pill is not None and self.is_showing() and not self._minimized:
            self._set_minimized(True)

    def expand(self) -> None:
        if self._minimized:
            self._set_minimized(False)

    def _set_minimized(self, minimized: bool, show: bool = True) -> None:
        if self._pill is None or minimized == self._minimized:
            return
        self._minimized = minimized
        if show:
            (self._pill if minimized else self._card).show()
        (self._card if minimized else self._pill).hide()
        self._layout_key = None
        self.reposition()
        self._raise()
        self.minimized_changed.emit(minimized)

    def _raise(self) -> None:
        self._highlight.raise_()  # 在主視窗所有內容上面（框不擋滑鼠）；卡片／膠囊再上面
        self._card.raise_()
        if self._pill is not None:
            self._pill.raise_()

    def set_targets(self, targets) -> None:
        self._targets = targets if callable(targets) else [t for t in targets if t is not None]
        self.reposition()

    def _current_targets(self) -> list:
        if callable(self._targets):
            try:
                return [t for t in self._targets() if t is not None]
            except RuntimeError:  # 元件剛好被刪掉
                return []
        return self._targets

    def set_can_next(self, can_next: bool, wait_hint: str = "") -> None:
        self._card.set_can_next(can_next, wait_hint)
        self.reposition()  # 提示文字出現／消失，卡片高度會變

    def set_body(self, body: str) -> None:
        if self._card.body_label.text() != body:
            self._card.body_label.setText(body)
            self.reposition()

    def hide(self) -> None:
        self._timer.stop()
        self._targets = []
        self._layout_key = None
        self._highlight.set_rects([])
        self._highlight.hide()
        self._card.hide()
        if self._pill is not None:
            self._pill.hide()
            if self._minimized:
                self._minimized = False  # 下次開始是展開的卡片
                self.minimized_changed.emit(False)

    def shutdown(self) -> None:
        """不用了（關 App）：停計時器、拿掉事件過濾。"""
        self.hide()
        if isValid(self._host):
            self._host.removeEventFilter(self)

    def reposition(self) -> None:
        if not self.is_showing() and not self._highlight.isVisible():
            return
        host = self._host
        if not isValid(host):
            self._timer.stop()
            return
        rects = [r for r in (visible_rect(t, host) for t in self._current_targets()) if r is not None]
        if self._highlight.geometry() != host.rect():
            self._highlight.setGeometry(host.rect())
        self._highlight.set_rects(rects, self._call_obstacles(self._on_top))
        bounds = host.rect().adjusted(EDGE_MARGIN, EDGE_MARGIN, -EDGE_MARGIN, -EDGE_MARGIN)
        rings = [rect.adjusted(-RING_PAD, -RING_PAD, RING_PAD, RING_PAD) for rect in rects]
        extra = self._extra_obstacles()
        if self._minimized:
            self._place_pill(bounds, rings, extra)
            return
        # 每 100ms 檢查一次，但只有框的位置、視窗大小、卡片內容變了才重新找位置（找空位要掃整個視窗，不要一直算）
        card = self._card
        key = (tuple(r.getRect() for r in rings), tuple(r.getRect() for r in extra), bounds.getRect(),
               card.title_label.text(), card.body_label.text(), card.wait_label.isVisibleTo(card),
               tuple((a, b.isVisibleTo(card)) for a, b in card.action_buttons.items()),
               card.back_button.isVisibleTo(card), card.next_button.isVisibleTo(card))
        if key == self._layout_key and card.isVisible():
            return
        self._layout_key = key
        avoid = None
        for ring in rings:
            avoid = ring if avoid is None else avoid.united(ring)
        obstacles = rings + extra
        # 不能窄過卡片版面的最小寬度（按鈕列放得下）：以前最窄 260，按鈕列要 286，按鈕被擠扁
        floor = max(MIN_CARD_WIDTH, card.minimumSizeHint().width())
        width = max(floor, min(CARD_WIDTH, bounds.width()))
        widths = sorted({width, *(x for x in NARROW_CARD_WIDTHS if floor <= x < width), floor}, reverse=True)
        box = None
        # 框很大（例如整條音軌）時，正常寬度的卡片可能哪裡都會壓到框：卡片變窄一點（變高）再找
        for w in widths:
            box = find_box(QSize(w, card.height_for(w)), avoid, bounds, obstacles=obstacles)
            if box is not None:
                break
        self.overlapping = box is None
        if box is None:
            if avoid is None:  # 沒有框、只有要讓開的東西（例如「帶我去調」）：下方中間開始找壓到最少的位置
                avoid = QRect(bounds.center().x(), bounds.bottom(), 1, 1)
            # 哪裡都會壓到：每種寬度都找壓到最少的位置，挑壓到最少的（一樣少的話寬一點的，比較好讀）
            box, least = None, None
            for w in sorted({widths[0], widths[-1]}, reverse=True):  # 最寬、最窄兩種就好（找一次 ~5ms）
                spot, area = least_overlap_box(QSize(w, card.height_for(w)), avoid, bounds, obstacles)
                if least is None or area < least:
                    box, least = spot, area
        if card.geometry() != box:
            card.setGeometry(box)

    def _place_pill(self, bounds: QRect, rings: list[QRect], extra: list[QRect]) -> None:
        """膠囊：右下角附近第一個不壓到框、`obstacles`、`pill_obstacles`（看得到的按鈕）的位置；哪裡都會壓到就挑
        壓到最少的。跟卡片一樣只有條件變了才重找。"""
        pill = self._pill
        controls = self._call_obstacles(self._pill_obstacles)
        key = ("pill", tuple(r.getRect() for r in rings), tuple(r.getRect() for r in extra),
               tuple(r.getRect() for r in controls), bounds.getRect(), pill.text_label.text())
        if key == self._layout_key and pill.isVisible():
            return
        self._layout_key = key
        w, h = min(pill.sizeHint().width(), bounds.width()), min(pill.height(), bounds.height())
        corner = QRect(bounds.right(), bounds.bottom(), 1, 1)  # 從右下角開始找
        obstacles = [r for r in rings + extra + controls if r.intersects(bounds)]
        box = nearest_free_box(QSize(w, h), corner.center(), bounds, obstacles)
        self.overlapping = box is None
        if box is None:
            box = least_overlap_box(QSize(w, h), corner, bounds, obstacles)[0]
        if pill.geometry() != box:
            pill.setGeometry(box)

    def _extra_obstacles(self) -> list[QRect]:
        return self._call_obstacles(self._obstacles)

    @staticmethod
    def _call_obstacles(func) -> list[QRect]:
        if func is None:
            return []
        try:
            return [r for r in func() if r is not None and not r.isEmpty()]
        except RuntimeError:  # 元件剛好被刪掉
            return []

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 (Qt override)
        if obj is self._host and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self.reposition()
        return False
