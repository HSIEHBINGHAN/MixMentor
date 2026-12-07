"""
引導教學模式的常駐提示氣泡（2026-11-17，新手引導第 3 階段）。

使用者選的樣式：「半透明氣泡標示在該按鈕旁」——不放進效果器面板裡（面板高度固定），氣泡畫在主視窗最上面一層：
- `_HintLayer`：蓋滿主視窗，氣泡直接畫在這一層上（半透明底＋紫色細框＋指向目標的小三角形）。氣泡以外**不擋滑鼠**
  （遮罩只包住氣泡；氣泡本來就不會蓋到按鈕）。2026-11-19 起**點一下氣泡＝暫時關掉那個提示**，直到下次重新開啟
  引導教學模式（取消再勾選、或重開 App）；只記在記憶體（`TutorialHints._dismissed`），不存設定。
  每個氣泡先畫成 QPixmap 快取起來：播放中下面的錶／播放頭 60fps 重畫時，這一層也會跟著重畫那一小塊，只貼圖就好，不要每次排版文字。
- `TutorialHints`：決定畫哪些氣泡、放哪裡。
  - 開關：跟側邊欄「引導教學模式」走（`ui/tutorial.py` 的 `bind_visible()`＋`changed`），這裡不另外做開關、不存任何設定。
  - 內容：`tutorial_content.HINTS`（文字都在那裡）。目標用名稱找（`MainWindow.tutorial_target()`，跟新手導覽同一套）。
  - 看得到目標才畫：不在這一頁、Step1／Step2 的另一邊、面板收著、捲出去、條件不成立（`Hint.when`）→ 不畫。
  - 位置：`place_hint()`——照 `Hint.sides` 依序試目標的下／上／右／左（沿著那一邊滑動）或疊在目標裡面的下緣，
    不能壓到：這一頁看得到的任何控制（按鈕、推桿、輸入框、下拉選單——氣泡不擋滑鼠，但蓋住了學員就看不到）、
    其他提示的目標（例如打開著的效果器面板）、已經放好的氣泡、AI 助理對話視窗、「帶我去調」的框和提示。
    放不下就不畫（不硬擠）。照清單順序放，前面的優先。
  - 新手導覽進行中不畫（導覽有自己的卡片和框）。AI 對話視窗開著時，被它蓋住的目標不畫（AI 的提示除外）。
  - 顯示中每 150ms 檢查一次（捲動、版面變動、面板開關、載入音訊）；條件都沒變就不重新排（只比對一組數字）。
- `TourBubbles`（2026-11-19）：新手導覽某一步額外畫的同款氣泡（最後一步指著側邊欄「引導教學模式」：「可以在此開關提示」），
  不跟引導教學模式走，由 `ui/tutorial_tour.py` 控制；點一下也會關掉（導覽回到那一步時再出現）。
"""

from __future__ import annotations

import html
import math
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap, QPolygonF, QRegion, QTextDocument
from PySide6.QtWidgets import QAbstractButton, QAbstractSlider, QComboBox, QLineEdit, QWidget
from shiboken6 import isValid

from . import theme
from .tutorial import bind_visible, tutorial_mode
from .tutorial_content import HINT_INSIDE, HINT_LABELS, HINTS, Hint
from .tutorial_overlay import visible_rect

BUBBLE_WIDTH = 240 + 10 * theme.FONT_OFFSET       # 氣泡寬度（疊在目標裡面時縮到放得下）
MIN_BUBBLE_WIDTH = 170 + 8 * theme.FONT_OFFSET
BUBBLE_PAD_X = 11
BUBBLE_PAD_Y = 8
BUBBLE_RADIUS = 10
BUBBLE_GAP = 12        # 氣泡離目標
BUBBLE_SPACING = 6     # 氣泡跟氣泡之間至少空這麼多
TARGET_MARGIN = 4      # 其他提示的目標外面再留這麼多（氣泡不要貼著別的按鈕）
INSIDE_PAD = 8         # 疊在目標裡面時離目標邊緣
EDGE_MARGIN = 8        # 離頁面邊緣
SLIDE_STEP = 24        # 沿著目標的一邊滑動找空位，每次移動多少
MIN_OVERLAP = 36       # 滑動時至少還有這麼多跟目標對齊（看得出是在講哪個）
TAIL = 7               # 指向目標的小三角形
REFRESH_MS = 150
CONTROL_TYPES = (QAbstractButton, QAbstractSlider, QLineEdit, QComboBox)  # 氣泡不能蓋到的控制
BUBBLE_ALPHA = 0.9     # 半透明的底
BORDER_ALPHA = 0.8
DISMISS_TOOLTIP = "點一下先關掉這個提示（取消再勾選「引導教學模式」就會再出現）"
TOUR_DISMISS_TOOLTIP = "點一下關掉這個提示"


# ── 位置 ─────────────────────────────────────────────

def _offsets(preferred: int, lo: int, hi: int) -> list[int]:
    """lo～hi 之間的位置（每 SLIDE_STEP 一個＋兩端＋preferred），離 preferred 近的在前。"""
    if hi < lo:
        return [preferred]
    values = set(range(lo, hi + 1, SLIDE_STEP))
    values.update((lo, hi, max(lo, min(preferred, hi))))
    return sorted(values, key=lambda v: (abs(v - preferred), v))


def place_hint(width: int, height_for, ring: QRect, bounds: QRect, sides, obstacles=(),
               gap: int = BUBBLE_GAP) -> tuple[QRect, str] | None:
    """氣泡要放哪：依序試 `sides`——"below"／"above"／"right"／"left"＝目標那一邊（沿著那一邊滑動，離中間近的先；
    目標比氣泡寬／高時不超出目標的範圍，比較小時至少有 MIN_OVERLAP 跟目標對齊）、
    `HINT_INSIDE`＝疊在目標裡面的下半部（從下緣往上，右、左、中間；寬度縮到目標放得下）。
    第一個整個在 `bounds` 裡、不壓到 `obstacles` 的就用，回傳 (方塊, 哪一邊)；都放不下回傳 None。
    `height_for(w)`：寬度 w 時氣泡多高。"""
    obstacles = [r for r in obstacles if r is not None and not r.isEmpty()]

    def free(box: QRect) -> bool:
        return bounds.contains(box) and not any(box.intersects(r) for r in obstacles)

    for side in sides:
        if side == HINT_INSIDE:
            # 下半部，從下緣往上找（卡片的標題、錶都在上面；下面通常是空白）
            w = min(width, ring.width() - 2 * INSIDE_PAD)
            if w < MIN_BUBBLE_WIDTH:
                continue
            h = height_for(w)
            bottom = ring.bottom() - INSIDE_PAD - h + 1
            if bottom < ring.top() + INSIDE_PAD:
                continue
            top = max(ring.top() + INSIDE_PAD, ring.center().y())
            for y in sorted({*range(bottom, top - 1, -SLIDE_STEP), bottom}, reverse=True):
                for x in (ring.right() - INSIDE_PAD - w + 1, ring.left() + INSIDE_PAD, ring.center().x() - w // 2):
                    box = QRect(x, y, w, h)
                    if free(box):
                        return box, side
            continue
        w = min(width, bounds.width())
        h = height_for(w)
        if side in ("below", "above"):
            y = ring.bottom() + 1 + gap if side == "below" else ring.top() - gap - h
            if ring.width() >= w:  # 目標比氣泡寬（時間尺、播放列）：氣泡不超出目標的左右範圍
                lo, hi = ring.left(), ring.right() - w + 1
            else:
                lo, hi = ring.left() - w + MIN_OVERLAP, ring.right() + 1 - MIN_OVERLAP
            lo, hi = max(lo, bounds.left()), min(hi, bounds.right() - w + 1)
            candidates = ((x, y) for x in _offsets(ring.center().x() - w // 2, lo, hi))
        else:
            x = ring.right() + 1 + gap if side == "right" else ring.left() - gap - w
            if ring.height() >= h:  # 目標比氣泡高（效果器面板）：氣泡不超出目標的上下範圍
                lo, hi = ring.top(), ring.bottom() - h + 1
            else:
                lo, hi = ring.top() - h + MIN_OVERLAP, ring.bottom() + 1 - MIN_OVERLAP
            lo, hi = max(lo, bounds.top()), min(hi, bounds.bottom() - h + 1)
            candidates = ((x, y) for y in _offsets(ring.center().y() - h // 2, lo, hi))
        for x, y in candidates:
            box = QRect(x, y, w, h)
            if not box.intersects(ring) and free(box):
                return box, side
    return None


def tail_polygon(box: QRect, side: str, ring: QRect) -> QPolygonF | None:
    """指向目標的小三角形（三個點：底邊兩點在氣泡邊上、尖端朝目標）；疊在目標裡面的沒有。"""
    if side in ("below", "above"):
        lo, hi = max(box.left(), ring.left()) + 10, min(box.right(), ring.right()) - 10
        x = (lo + hi) / 2 if hi < lo else max(lo, min(ring.center().x(), hi))
        x = max(box.left() + BUBBLE_RADIUS + TAIL, min(x, box.right() - BUBBLE_RADIUS - TAIL))
        edge = box.top() + 0.5 if side == "below" else box.bottom() + 0.5
        tip = edge - TAIL if side == "below" else edge + TAIL
        return QPolygonF([QPointF(x - TAIL, edge), QPointF(x, tip), QPointF(x + TAIL, edge)])
    if side in ("right", "left"):
        lo, hi = max(box.top(), ring.top()) + 10, min(box.bottom(), ring.bottom()) - 10
        y = (lo + hi) / 2 if hi < lo else max(lo, min(ring.center().y(), hi))
        y = max(box.top() + BUBBLE_RADIUS + TAIL, min(y, box.bottom() - BUBBLE_RADIUS - TAIL))
        edge = box.left() + 0.5 if side == "right" else box.right() + 0.5
        tip = edge - TAIL if side == "right" else edge + TAIL
        return QPolygonF([QPointF(edge, y - TAIL), QPointF(tip, y), QPointF(edge, y + TAIL)])
    return None


# ── 畫氣泡 ───────────────────────────────────────────

def bubble_html(hint: Hint) -> str:
    """沒有標題（新手導覽的一句話氣泡）就只有內文。"""
    title = (f'<div style="color:{theme.TEXT_PRIMARY}; font-size:{theme.fs(15)}px; font-weight:bold;">'
             f'{html.escape(hint.title)}</div>') if hint.title else ""
    lines = []
    for line in hint.text.split("\n"):
        label = next((lab for lab in HINT_LABELS if line.startswith(lab)), "")
        body = html.escape(line[len(label):])
        if label:
            body = f'<span style="color:{theme.ACCENT2}; font-weight:bold;">{html.escape(label)}</span>{body}'
        lines.append(body)
    margin = "margin-top:3px; " if title else ""
    return title + f'<div style="color:{theme.TEXT_SECONDARY}; {margin}">' + "<br>".join(lines) + "</div>"


def _bubble_document(hint: Hint, width: int) -> QTextDocument:
    doc = QTextDocument()
    font = QFont(theme.FONT_FAMILY)
    font.setPixelSize(theme.fs(14))
    doc.setDefaultFont(font)
    doc.setDocumentMargin(0)
    doc.setHtml(bubble_html(hint))
    doc.setTextWidth(width - 2 * BUBBLE_PAD_X)
    return doc


def _bubble_colors() -> tuple[QColor, QColor]:
    fill = QColor(theme.PANEL_ELEVATED)
    fill.setAlphaF(BUBBLE_ALPHA)
    border = QColor(theme.ACCENT)
    border.setAlphaF(BORDER_ALPHA)
    return fill, border


def visible_controls(root: QWidget | None, host: QWidget) -> list[QRect]:
    """`root` 裡看得到的控制（按鈕、推桿、輸入框、下拉選單）在 `host` 座標的範圍：氣泡不能蓋到。"""
    if root is None or not isValid(root):
        return []
    rects = []
    for kind in CONTROL_TYPES:
        for widget in root.findChildren(kind):
            if widget.isVisible():
                rect = visible_rect(widget, host)
                if rect is not None:
                    rects.append(rect)
    return rects


def render_bubble(hint: Hint, width: int, dpr: float) -> tuple[QPixmap, int]:
    """氣泡本體（半透明底＋紫色細框＋文字）畫成 QPixmap；回傳 (圖, 高)。小三角形由圖層另外畫。"""
    doc = _bubble_document(hint, width)
    height = int(math.ceil(doc.size().height())) + 2 * BUBBLE_PAD_Y
    pixmap = QPixmap(QSize(max(1, round(width * dpr)), max(1, round(height * dpr))))
    pixmap.setDevicePixelRatio(dpr)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    fill, border = _bubble_colors()
    painter.setPen(QPen(border, 1.5))
    painter.setBrush(fill)
    painter.drawRoundedRect(QRectF(0.75, 0.75, width - 1.5, height - 1.5), BUBBLE_RADIUS, BUBBLE_RADIUS)
    painter.translate(BUBBLE_PAD_X, BUBBLE_PAD_Y)
    doc.drawContents(painter)
    painter.end()
    return pixmap, height


def fitted_width(hint: Hint, max_width: int = BUBBLE_WIDTH) -> int:
    """短的一句話不用撐到固定寬度：剛好放得下文字（最多 `max_width`，再長就換行）。"""
    doc = _bubble_document(hint, max_width)
    width = int(math.ceil(doc.idealWidth())) + 2 * BUBBLE_PAD_X + 2
    return max(2 * (BUBBLE_RADIUS + TAIL) + 8, min(max_width, width))


@dataclass
class PlacedHint:
    hint_id: str
    box: QRect
    side: str
    ring: QRect
    pixmap: QPixmap


def bubble_region(b: PlacedHint) -> QRegion:
    """一個氣泡（含小三角形）佔的範圍：圖層只在這裡收滑鼠（點一下關掉），其他地方滑鼠照樣穿過去。"""
    region = QRegion(b.box)
    tail = tail_polygon(b.box, b.side, b.ring)
    if tail is not None:
        region = region.united(QRegion(tail.boundingRect().toAlignedRect().adjusted(-1, -1, 1, 1)))
    return region


class _HintLayer(QWidget):
    """蓋滿主視窗，只畫氣泡。2026-11-19 起氣泡可以點（`bubble_clicked`：點一下暫時關掉那個提示）：
    用 `setMask()` 讓圖層只在氣泡上收滑鼠，氣泡以外照樣不擋（氣泡本來就不會蓋到按鈕／推桿）；沒有氣泡時整層不收滑鼠
    （`setMask(QRegion())` 等於拿掉遮罩＝整個視窗都被擋住，所以改用 `WA_TransparentForMouseEvents`）。"""

    bubble_clicked = Signal(str)

    def __init__(self, host: QWidget, tooltip: str = "") -> None:
        super().__init__(host)
        self.setObjectName("tutorialHintLayer")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setCursor(Qt.CursorShape.PointingHandCursor)  # 只在氣泡上（遮罩）看得到
        self.setToolTip(tooltip)
        self._bubbles: list[PlacedHint] = []
        self._pressed: str | None = None

    def bubbles(self) -> list[PlacedHint]:
        return list(self._bubbles)

    def bubble_at(self, pos: QPoint) -> str | None:
        """`pos`（圖層座標）在哪個氣泡上；不在任何氣泡上回傳 None。"""
        for b in reversed(self._bubbles):
            if bubble_region(b).contains(pos):
                return b.hint_id
        return None

    def set_bubbles(self, bubbles: list[PlacedHint]) -> None:
        old = [(b.hint_id, b.box, b.side, b.pixmap.cacheKey()) for b in self._bubbles]
        new = [(b.hint_id, b.box, b.side, b.pixmap.cacheKey()) for b in bubbles]
        if old == new:
            return
        dirty = QRect()
        for b in (*self._bubbles, *bubbles):
            dirty = dirty.united(b.box.adjusted(-TAIL - 2, -TAIL - 2, TAIL + 2, TAIL + 2))
        self._bubbles = list(bubbles)
        self._update_mask()
        if not dirty.isEmpty():
            self.update(dirty)
            parent = self.parentWidget()
            if parent is not None:  # 舊氣泡的位置可能已經在新遮罩外面：請下面重畫，才不會留下殘影
                parent.update(dirty.translated(self.pos()))

    def _update_mask(self) -> None:
        if not self._bubbles:
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.clearMask()
            self._pressed = None
            return
        region = QRegion()
        for b in self._bubbles:
            region = region.united(bubble_region(b))
        self.setMask(region)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self._pressed = self.bubble_at(event.position().toPoint())
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt override)
        pressed, self._pressed = self._pressed, None
        if pressed is not None and event.button() == Qt.MouseButton.LeftButton \
                and self.bubble_at(event.position().toPoint()) == pressed:
            self.bubble_clicked.emit(pressed)
        event.accept()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        if not self._bubbles:
            return
        clip = event.rect()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        fill, border = _bubble_colors()
        pen = QPen(border, 1.5)
        for b in self._bubbles:
            if not b.box.adjusted(-TAIL - 2, -TAIL - 2, TAIL + 2, TAIL + 2).intersects(clip):
                continue
            tail = tail_polygon(b.box, b.side, b.ring)
            if tail is not None:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(fill)
                painter.drawPolygon(tail)
                painter.setPen(pen)
                painter.drawPolyline(tail)
            painter.drawPixmap(b.box.topLeft(), b.pixmap)


# ── 對外 ──────────────────────────────────────────────

class TutorialHints(QObject):
    """`window` 要有：`tutorial_target(name)`、`tutorial_condition(name)`、`current_page()`、`page(key)`；
    可以有 `tutorial_occluders()`（回傳主視窗座標的方塊：氣泡不能蓋到、被蓋住的目標不畫）。
    `tour_running()`：新手導覽進行中（不畫）。"""

    def __init__(self, window: QWidget, hints=None, tour_running=None) -> None:
        super().__init__(window)
        self._window = window
        self._hints: tuple[Hint, ...] = tuple(HINTS if hints is None else hints)
        self._tour_running = tour_running or (lambda: False)
        self._layer = _HintLayer(window, tooltip=DISMISS_TOOLTIP)
        self._layer.setGeometry(window.rect())
        # 點一下氣泡＝暫時關掉那個提示，直到下次重新開啟引導教學模式（2026-11-19 使用者要求）。只記在記憶體，不存設定
        self._dismissed: set[str] = set()
        self._layer.bubble_clicked.connect(self.dismiss)
        self._cache: dict[tuple, tuple[QPixmap, int]] = {}  # (提示 ID, 寬, DPR) → (圖, 高)
        self._key = None
        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self.refresh)
        mode = tutorial_mode()
        bind_visible(self._layer)  # 側邊欄「引導教學模式」統一控制顯示／隱藏
        mode.changed.connect(self._on_mode_changed)
        window.installEventFilter(self)
        self._on_mode_changed(mode.is_enabled())

    # 給測試／外面看狀態
    def layer(self) -> _HintLayer:
        return self._layer

    def bubbles(self) -> list[PlacedHint]:
        """現在畫著的氣泡（引導教學模式關著時是空的）。"""
        return self._layer.bubbles() if self._layer.isVisible() else []

    def shown_ids(self) -> list[str]:
        return [b.hint_id for b in self.bubbles()]

    def dismissed(self) -> set[str]:
        """被點掉的提示（重新開啟引導教學模式前不畫）。"""
        return set(self._dismissed)

    def dismiss(self, hint_id: str) -> None:
        """點了氣泡：這個提示先不畫，直到下次重新開啟引導教學模式（取消勾選再勾回來，或重開 App）。"""
        if hint_id in self._dismissed:
            return
        self._dismissed.add(hint_id)
        self._key = None
        self.refresh()

    def shutdown(self) -> None:
        """關 App：停計時器、拿掉事件過濾、不再接引導教學模式的切換。"""
        self._timer.stop()
        try:
            tutorial_mode().changed.disconnect(self._on_mode_changed)
        except (RuntimeError, TypeError):
            pass
        if isValid(self._window):
            self._window.removeEventFilter(self)

    def _on_mode_changed(self, on: bool) -> None:
        if on:
            self._dismissed.clear()  # 重新開啟引導教學模式：點掉的提示都回來
            self._layer.setGeometry(self._window.rect())
            self._layer.raise_()
            self._key = None
            self._timer.start()
            self.refresh()
        else:
            self._timer.stop()
            self._key = None
            self._layer.set_bubbles([])

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 (Qt override)
        if obj is self._window and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            if isValid(self._layer):
                self._layer.setGeometry(self._window.rect())
            self.refresh()
        return False

    # ── 決定畫哪些、放哪裡 ────────────────────────────────

    def refresh(self) -> None:
        layer = self._layer
        if not isValid(layer) or not layer.isVisible():
            return
        if layer.geometry() != self._window.rect():
            layer.setGeometry(self._window.rect())
        if self._tour_running():
            self._key = ("tour",)
            layer.set_bubbles([])
            return
        occluders = self._occluders()
        items = self._visible_items(occluders)
        if not items:
            self._key = ()
            layer.set_bubbles([])
            return
        controls = self._controls()
        bounds = self._bounds()
        dpr = layer.devicePixelRatioF()
        key = (bounds.getRect(), tuple(o.getRect() for o in occluders), dpr, tuple(c.getRect() for c in controls),
               tuple((h.id, r.getRect(), tuple(p.getRect() for p in prot)) for h, r, prot in items))
        if key == self._key:
            return
        self._key = key
        layer.set_bubbles(self._place(items, occluders + controls, bounds, dpr))

    def _target(self, name: str):
        try:
            return self._window.tutorial_target(name)
        except RuntimeError:  # 元件剛好被刪掉
            return None

    def _condition(self, when: str) -> bool:
        negate = when.startswith("!")
        name = when[1:] if negate else when
        try:
            value = bool(self._window.tutorial_condition(name))
        except (RuntimeError, AttributeError, KeyError):
            value = False
        return value != negate

    def _occluders(self) -> list[QRect]:
        finder = getattr(self._window, "tutorial_occluders", None)
        try:
            return [r for r in (finder() if finder is not None else []) if r is not None and not r.isEmpty()]
        except RuntimeError:
            return []

    def _controls(self) -> list[QRect]:
        """這一頁看得到的控制（氣泡不能蓋到）。"""
        window = self._window
        page = window.page(window.current_page()) if window.current_page() else None
        return visible_controls(page, window)

    def _bounds(self) -> QRect:
        window = self._window
        page = window.page(window.current_page()) if window.current_page() else None
        rect = visible_rect(page, window) if page is not None else None
        rect = rect if rect is not None else window.rect()
        return rect.adjusted(EDGE_MARGIN, EDGE_MARGIN, -EDGE_MARGIN, -EDGE_MARGIN)

    def _visible_items(self, occluders: list[QRect]) -> list[tuple[Hint, QRect, list[QRect]]]:
        window = self._window
        page = window.current_page()
        items = []
        for hint in self._hints:
            if hint.target.partition(".")[0] != page or hint.id in self._dismissed:
                continue
            if hint.when and not self._condition(hint.when):
                continue
            rect = visible_rect(self._target(hint.target), window)
            if rect is None:
                continue
            if not hint.ai and any(rect.intersects(o) for o in occluders):
                continue  # 被 AI 對話視窗、「帶我去調」的框蓋住
            protect = [r for r in (visible_rect(self._target(n), window) for n in hint.protect) if r is not None]
            items.append((hint, rect, protect))
        return items

    def _place(self, items, occluders: list[QRect], bounds: QRect, dpr: float) -> list[PlacedHint]:
        # 其他提示指著的東西（按鈕、打開的面板…）不要被氣泡蓋住；疊在裡面的大區塊（混音摘要、匯入卡片）可以
        solid = [r.adjusted(-TARGET_MARGIN, -TARGET_MARGIN, TARGET_MARGIN, TARGET_MARGIN)
                 for h, r, _p in items if HINT_INSIDE not in h.sides]
        placed: list[PlacedHint] = []
        for hint, rect, protect in items:
            obstacles = list(occluders) + list(protect) + solid
            obstacles += [b.box.adjusted(-BUBBLE_SPACING, -BUBBLE_SPACING, BUBBLE_SPACING, BUBBLE_SPACING)
                          for b in placed]
            spot = place_hint(BUBBLE_WIDTH, lambda w, h=hint: self._bubble(h, w, dpr)[1], rect, bounds,
                              hint.sides, obstacles)
            if spot is None:
                continue
            box, side = spot
            pixmap, _height = self._bubble(hint, box.width(), dpr)
            placed.append(PlacedHint(hint.id, box, side, rect, pixmap))
        return placed

    def _bubble(self, hint: Hint, width: int, dpr: float) -> tuple[QPixmap, int]:
        key = (hint.id, width, dpr)
        cached = self._cache.get(key)
        if cached is None:
            cached = self._cache[key] = render_bubble(hint, width, dpr)
        return cached


# ── 新手導覽某一步的提示氣泡 ─────────────────────────────

TOUR_BUBBLE_SIDES = ("right", "above", "below", "left")


class TourBubbles(QObject):
    """新手導覽某一步額外畫的提示氣泡（`TourStep.bubbles`，例如最後一步指著側邊欄的「引導教學模式」：
    「可以在此開關提示」）。跟常駐提示同款（同一個 `_HintLayer`、同樣的畫法），差別：
    - 不跟引導教學模式走（導覽就是要告訴學員開關在哪，關著也要畫）；由 `TourCoordinator` 在那一步 `show()`、離開／結束 `hide()`。
    - 寬度剛好放得下那句話（`fitted_width()`）；只讓開其他導覽氣泡（導覽卡片反過來讓開氣泡：`boxes()`）。
    - 目標看不到（例如側邊欄收合時核取方塊藏起來）就不畫。顯示中每 100ms 檢查一次位置。"""

    REFRESH_MS = 100

    def __init__(self, window: QWidget, avoid=None, on_top=None) -> None:
        """`avoid`：每次定位時呼叫，回傳氣泡也要讓開的範圍（主視窗座標）。混音實戰教學（2026-11-30）傳框住的面板：
        刪減EQ 那一步的氣泡指著側邊欄的核取方塊，放右邊會蓋到曲線。有 `avoid` 時放不下會換行變窄再找
        （新手導覽沒傳，放法跟以前一樣）。氣泡自己的目標碰到的範圍不算。
        `on_top`：每次定位時呼叫，回傳要蓋在氣泡上面的視窗（開著的 AI 助理，2026-12-01 使用者要助理視窗在最上層）：
        氣泡一定不放在那裡（放不下就不畫）；目標被它蓋住（目標中心在裡面，而且目標不是那個視窗裡的東西）也先不畫。"""
        super().__init__(window)
        self._window = window
        self._avoid = avoid
        self._on_top = on_top
        self._hints: tuple[Hint, ...] = ()
        self._layer = _HintLayer(window, tooltip=TOUR_DISMISS_TOOLTIP)
        self._layer.setObjectName("tourBubbleLayer")
        self._layer.hide()
        self._layer.bubble_clicked.connect(self.dismiss)  # 點一下關掉（這一步再顯示一次時會回來）
        self._cache: dict[tuple, tuple[QPixmap, int]] = {}
        self._key = None
        self._timer = QTimer(self)
        self._timer.setInterval(self.REFRESH_MS)
        self._timer.timeout.connect(self.refresh)
        window.installEventFilter(self)

    def layer(self) -> _HintLayer:
        return self._layer

    def bubbles(self) -> list[PlacedHint]:
        return self._layer.bubbles() if self._layer.isVisible() else []

    def boxes(self) -> list[QRect]:
        """畫著的氣泡（含小三角形）佔的範圍：導覽卡片要讓開。"""
        return [b.box.adjusted(-TAIL - BUBBLE_SPACING, -TAIL - BUBBLE_SPACING, TAIL + BUBBLE_SPACING,
                               TAIL + BUBBLE_SPACING) for b in self.bubbles()]

    def show(self, hints) -> None:
        self._hints = tuple(hints)
        self._key = None
        if not self._hints:
            self.hide()
            return
        self._layer.setGeometry(self._window.rect())
        self._layer.show()
        self._layer.raise_()
        self.refresh()
        self._timer.start()

    def hide(self) -> None:
        self._timer.stop()
        self._hints = ()
        self._key = None
        if isValid(self._layer):
            self._layer.set_bubbles([])
            self._layer.hide()

    def dismiss(self, hint_id: str) -> None:
        """點了氣泡：這次先不畫（導覽回到這一步時再出現）。"""
        hints = tuple(h for h in self._hints if h.id != hint_id)
        if hints == self._hints:
            return
        if hints:
            self._hints = hints
            self._key = None
            self.refresh()
        else:
            self.hide()

    def shutdown(self) -> None:
        self.hide()
        if isValid(self._window):
            self._window.removeEventFilter(self)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 (Qt override)
        if obj is self._window and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self.refresh()
        return False

    def refresh(self) -> None:
        layer, window = self._layer, self._window
        if not isValid(layer) or not layer.isVisible() or not self._hints:
            return
        if layer.geometry() != window.rect():
            layer.setGeometry(window.rect())
        bounds = window.rect().adjusted(EDGE_MARGIN, EDGE_MARGIN, -EDGE_MARGIN, -EDGE_MARGIN)
        dpr = layer.devicePixelRatioF()
        items = []
        for hint in self._hints:
            try:
                target = window.tutorial_target(hint.target)
            except RuntimeError:  # 元件剛好被刪掉
                target = None
            rect = visible_rect(target, window)
            if rect is not None:
                items.append((hint, rect))
        # 跟常駐提示一樣不蓋到按鈕（這一頁的、側邊欄的）；真的放不下才不管按鈕（這一步就是要指給學員看，一定要畫）
        page = window.page(window.current_page()) if window.current_page() else None
        controls = visible_controls(page, window) + visible_controls(getattr(window, "sidebar", None), window)
        def call(func) -> list[QRect]:
            try:
                return [r for r in (func() if func is not None else []) if r is not None and not r.isEmpty()]
            except RuntimeError:  # 元件剛好被刪掉
                return []

        avoid = call(self._avoid)
        on_top = call(self._on_top)
        key = (bounds.getRect(), dpr, tuple((h.id, r.getRect()) for h, r in items), tuple(c.getRect() for c in controls),
               tuple(r.getRect() for r in avoid), tuple(r.getRect() for r in on_top))
        if key == self._key:
            return
        self._key = key
        placed: list[PlacedHint] = []
        for hint, rect in items:
            covers = [top for top in on_top if not top.contains(rect)]  # 目標是那個視窗裡的東西就不算被蓋住
            if any(top.contains(rect.center()) for top in covers):
                continue  # 目標被 AI 助理蓋住：先不畫（關掉助理就會回來）
            others = [b.box.adjusted(-BUBBLE_SPACING, -BUBBLE_SPACING, BUBBLE_SPACING, BUBBLE_SPACING) for b in placed]
            others += covers  # 每一種擺法都不能放在 AI 助理上面
            width = fitted_width(hint)
            height_for = lambda w, h=hint: self._render(h, w, dpr)[1]  # noqa: E731
            if self._avoid is None:
                spot = (place_hint(width, height_for, rect, bounds, hint.sides, others + controls)
                        or place_hint(width, height_for, rect, bounds, hint.sides, others))
            else:
                keep_clear = [r for r in avoid if not r.intersects(rect)]  # 氣泡自己的目標被框住不算
                widths = [width, *(w for w in (width * 3 // 4, MIN_BUBBLE_WIDTH) if MIN_BUBBLE_WIDTH <= w < width)]
                spot = None
                for obstacles in (others + controls + keep_clear, others + keep_clear):
                    spot = next((s for s in (place_hint(w, height_for, rect, bounds, hint.sides, obstacles)
                                             for w in widths) if s is not None), None)
                    if spot is not None:
                        break
                spot = spot or place_hint(width, height_for, rect, bounds, hint.sides, others)
            if spot is None:
                continue
            box, side = spot
            placed.append(PlacedHint(hint.id, box, side, rect, self._render(hint, box.width(), dpr)[0]))
        layer.set_bubbles(placed)

    def _render(self, hint: Hint, width: int, dpr: float) -> tuple[QPixmap, int]:
        key = (hint.id, hint.text, width, dpr)
        cached = self._cache.get(key)
        if cached is None:
            cached = self._cache[key] = render_bubble(hint, width, dpr)
        return cached
