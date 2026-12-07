"""插件面板統一規格的版面測試（真實視窗，字型／樣式跟 main.py 一樣）。在專案根目錄執行：
    python tools/plugin_panel_layout_test.py      (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

規格見 PLUGIN_PANEL_SPEC.md。在幾種混音頁尺寸（最小支援 1280×720＋側邊欄展開＝1060×720，
以及更大的）依序切換六個效果器分頁，檢查：
- 六個面板同高（`PLUGIN_PANEL_HEIGHT`）同寬；
- 切換分頁時人聲卡片高度、播放列位置、混音摘要位置／大小、整頁高度、捲軸範圍完全不變；
- 整頁沒有橫向捲軸（以前 1176 比卡片寬 194px，會把整頁撐出視窗）；
- 面板裡每個看得到的元件都在面板範圍內、文字標籤沒有被擠到比內容窄（＝文字被切）；
- 面板本體內容的最小寬度 ≤ `PLUGIN_BODY_DESIGN_WIDTH`；
- 捲到最下面再切換分頁，捲動位置不變（以前切到矮的面板會被強制拉回）；
- EQ 頻段全部展開：面板高度不變，改成頻段列表框內捲動。
最小尺寸的每個分頁另外存截圖到系統暫存資料夾，給人眼確認。
"""
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
from PySide6.QtCore import QEvent, QPoint, QRect, Qt  # noqa: E402
from PySide6.QtGui import QFont, QMouseEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QScrollArea, QWidget  # noqa: E402

from ui import theme  # noqa: E402
from ui.audio_io import LoadedAudio, _build_envelope  # noqa: E402
from ui.pages import mix_workspace as mw  # noqa: E402
from ui.pages.mix_page import MixPage  # noqa: E402

SIZES = [(1060, 720), (1060, 642), (1300, 800), (1700, 1000)]  # 1060×642 = 視窗最大化（有標題列、工作列）
TABS = ["eq", "compressor", "deesser", "modify_eq", "la2a", "reverb", "saturation"]
OUT = Path(tempfile.gettempdir()) / "mixmentor_plugin_panels"
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def make_audio(name: str, seconds: float = 90.0) -> LoadedAudio:
    sr = 44100
    rng = np.random.default_rng(len(name))
    x = (0.2 * rng.standard_normal(int(sr * seconds))).astype(np.float32)
    samples = np.stack([x, x], axis=1)
    return LoadedAudio(path=f"C:/fake/{name}", filename=name, sample_rate=sr, channels=2,
                       duration_sec=seconds, envelope=_build_envelope(samples, 400), samples=samples)


def panels_of(ws) -> dict:
    return {"eq": ws._eq_panel, "compressor": ws._compressor_panel, "deesser": ws._deesser_panel,
            "modify_eq": ws._modify_eq_panel, "la2a": ws._la2a_panel, "reverb": ws._reverb_panel,
            "saturation": ws._saturation_panel}


def overflowing_children(panel: QWidget) -> list[str]:
    """面板裡看得到、但跑出面板範圍，或內容比自己寬（文字被切）的元件。"""
    bad = []
    prect = QRect(QPoint(0, 0), panel.size())
    for w in panel.findChildren(QWidget):
        if not w.isVisibleTo(panel) or w.width() <= 0:
            continue
        inside_scroll = any(isinstance(p, QScrollArea) for p in _ancestors(w, panel))
        r = QRect(w.mapTo(panel, QPoint(0, 0)), w.size())
        if not inside_scroll and not prect.contains(r):
            bad.append(f"{type(w).__name__}「{getattr(w, 'text', lambda: '')()}」超出面板 {r.getRect()}")
        if isinstance(w, QLabel) and not w.wordWrap() and w.text() and w.sizeHint().width() > w.width() + 1:
            bad.append(f"QLabel「{w.text()}」被擠窄（需要 {w.sizeHint().width()}，只有 {w.width()}）")
    return bad


def _ancestors(w: QWidget, stop: QWidget):
    p = w.parentWidget()
    while p is not None and p is not stop:
        yield p
        p = p.parentWidget()


def run_size(app: QApplication, width: int, height: int) -> None:
    print(f"\n== 混音頁 {width}×{height} ==")
    page = MixPage()
    page.resize(width, height)
    page._audio = {"instrumental": make_audio("inst.wav"), "vocal": make_audio("vox.wav", 70.0)}
    page._on_start_mixing()
    page.show()
    QTest.qWaitForWindowExposed(page)
    QTest.qWait(200)
    ws = page._workspace
    scroll = page.findChildren(QScrollArea)[0]
    vbar, hbar = scroll.verticalScrollBar(), scroll.horizontalScrollBar()
    content = scroll.widget()
    card = ws._lanes["vocal"].parentWidget()
    panels = panels_of(ws)
    tabs = page._stage_tabs._panel_btns

    def state() -> tuple:
        y = lambda w: w.mapTo(content, QPoint(0, 0)).y()  # noqa: E731
        return (card.height(), y(ws._transport), y(ws._summary), ws._summary.height(),
                ws._summary.width(), content.height(), vbar.maximum())

    def tab_geoms() -> tuple:
        return tuple(b.geometry().getRect() for b in tabs.values())

    check(hbar.maximum() == 0, f"沒開面板：沒有橫向捲軸（溢出 {hbar.maximum()}px）")
    tab_states = {"none": tab_geoms()}
    sizes, states = {}, {}
    for name in TABS:
        QTest.mouseClick(tabs[name], Qt.MouseButton.LeftButton)
        QTest.qWait(120)
        p = panels[name]
        sizes[name] = (p.width(), p.height())
        states[name] = state()
        tab_states[name] = tab_geoms()
        body_min = p.body.minimumSize().width()
        check(hbar.maximum() == 0, f"{name}：沒有橫向捲軸（溢出 {hbar.maximum()}px）")
        check(body_min <= mw.PLUGIN_BODY_DESIGN_WIDTH,
              f"{name}：本體內容最小寬度 {body_min} ≤ {mw.PLUGIN_BODY_DESIGN_WIDTH}")
        bad = overflowing_children(p)
        check(not bad, f"{name}：面板裡沒有元件超出範圍或文字被切" + ("" if not bad else "：" + "；".join(bad[:4])))
        if width == SIZES[0][0] and height == SIZES[0][1]:
            OUT.mkdir(exist_ok=True)
            page.grab().save(str(OUT / f"panel_{name}.png"))
            p.grab().save(str(OUT / f"only_{name}.png"))
    check(len(set(tab_states.values())) == 1, "切換分頁時上方六個分頁按鈕的位置／大小都不動"
          + ("" if len(set(tab_states.values())) == 1 else f"：{tab_states}"))
    check(len(set(sizes.values())) == 1 and next(iter(sizes.values()))[1] == mw.PLUGIN_PANEL_HEIGHT,
          f"六個面板同尺寸、高度 {mw.PLUGIN_PANEL_HEIGHT}（{sorted(set(sizes.values()))}）")
    check(len(set(states.values())) == 1,
          "切換分頁時人聲卡片／播放列／混音摘要／整頁高度／捲軸範圍都不變"
          + ("" if len(set(states.values())) == 1 else f"：{states}"))

    # 捲到最下面再切換：捲動位置不變
    vbar.setValue(vbar.maximum())
    QTest.qWait(60)
    before = vbar.value()
    moved = []
    for name in ("eq", "reverb", "compressor", "modify_eq", "la2a", "deesser"):
        QTest.mouseClick(tabs[name], Qt.MouseButton.LeftButton)
        QTest.qWait(80)
        if vbar.value() != before:
            moved.append(f"{name}:{vbar.value()}")
    check(not moved, f"捲到最下面（{before}）再切分頁，捲動位置不動" + ("" if not moved else f"：{moved}"))

    # EQ（2026-10-26 起只有曲線編輯器＋資訊列）：每個節點都停一次，資訊列的文字放得下、版面不動
    for name in ("eq", "modify_eq"):
        QTest.mouseClick(tabs[name], Qt.MouseButton.LeftButton)
        QTest.qWait(80)
        p = panels[name]
        curve = p._curve
        squeezed = []
        for key in p._keys:
            node = curve._node_position(key, curve._plot_rect())
            QApplication.sendEvent(curve, QMouseEvent(
                QEvent.Type.MouseMove, node, curve.mapToGlobal(node.toPoint()).toPointF(),
                Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
            info = p._info
            if curve.active_band() != key or info.sizeHint().width() > info.width() + 1:
                squeezed.append(f"{key}（需要 {info.sizeHint().width()}，只有 {info.width()}）")
        check(not squeezed, f"{name}：滑鼠停在每個節點上，資訊列文字都放得下" + ("" if not squeezed else "：" + "；".join(squeezed)))
        check(p.height() == mw.PLUGIN_PANEL_HEIGHT and state() == states["eq"],
              f"{name}：顯示節點資訊時面板高度 {p.height()}、整頁版面都不變")
        if width == SIZES[0][0] and height == SIZES[0][1]:
            page.grab().save(str(OUT / f"panel_{name}_hover.png"))
    page.close()


def main() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")  # 跟 main.py 一樣
    font = QFont(theme.FONT_FAMILY)
    font.setPixelSize(14)
    app.setFont(font)
    for w, h in SIZES:
        run_size(app, w, h)
    print(f"\n截圖：{OUT}")
    print()
    if _fails:
        print(f"❌ {len(_fails)} 項失敗")
        for m in _fails:
            print("   -", m)
        sys.exit(1)
    print("✅ 全部通過")


if __name__ == "__main__":
    main()
