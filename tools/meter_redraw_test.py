"""長條錶「數字已經歸零、色條還殘留」的回歸測試（2026-10-27）。在專案根目錄執行：
    python tools/meter_redraw_test.py     (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

使用者回報：LA-2A 的增益衰減錶，數字顯示已經沒在壓縮了，紅色量條還殘留。原因是 `_update_bar_meter()`
以前跟「上一次呼叫」比較——數值慢慢飄的時候（LA-2A release 慢段的尾巴，每 16ms 只降 ~0.003dB）每一次
都小於重畫門檻 0.01dB，永遠不重畫，螢幕上的色條就卡在開始慢下來的那個高度。

這裡抓的是**螢幕上實際顯示的像素**（只抓這個測試視窗本身：`screen.grabWindow(win.winId(), …)`），
不能用 `widget.grab()`——那會重新畫一次，看不出「該重畫卻沒重畫」。三種用同一個 helper 的長條錶都測：
LA-2A 衰減錶、De-Esser 衰減錶、混音摘要的電平錶。另外確認數值不變時不會一直重畫（60fps 省 CPU 的目的）。
"""
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QHBoxLayout, QWidget  # noqa: E402

from ui import theme  # noqa: E402

_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def lit_pixels(win: QWidget, meter, is_lit) -> int:
    """這支錶在螢幕上實際顯示的色條像素數（底槽範圍內，符合 `is_lit(color)` 的）。"""
    QTest.qWait(120)
    track = meter._track_rect().toAlignedRect()
    origin = meter.mapTo(win, track.topLeft())
    shot = win.screen().grabWindow(win.winId(), origin.x(), origin.y(), track.width(), track.height()).toImage()
    return sum(
        1
        for y in range(shot.height())
        for x in range(2, shot.width() - 2)
        if is_lit(shot.pixelColor(x, y))
    )


def is_red(c) -> bool:
    return c.red() > 150 and c.green() < 200 and c.red() - c.blue() > 60


def is_lit_level(c) -> bool:  # 電平錶：綠→黃→紅漸層，任何明顯不是底槽深色的都算
    return max(c.red(), c.green(), c.blue()) > 120


def run() -> None:
    from ui.pages import mix_workspace as mw

    win = QWidget()
    win.setStyleSheet(f"background: {theme.PANEL_ELEVATED};")
    row = QHBoxLayout(win)
    la2a = mw._LA2AMeter("reduction")
    deess = mw._DeEssMeter("reduction")
    level = mw._LevelMeter()
    for m in (la2a, deess, level):
        row.addWidget(m)
    win.resize(260, 260)
    win.show()
    win.raise_()
    QTest.qWaitForWindowExposed(win)
    QTest.qWait(200)

    def slow_decay(set_value, start: float, knee: float, floor: float, fast: float, slow: float) -> None:
        v = start
        set_value(v)
        QTest.qWait(16)
        while v > knee:  # 快段（每格變化大，會重畫）
            v = max(knee, v - fast)
            set_value(v)
            QTest.qWait(16)
        while v > floor:  # 慢段（每格 < 0.01dB 重畫門檻）
            v = max(floor, v - slow)
            set_value(v)
            QTest.qWait(16)
        for _ in range(8):
            set_value(floor)
            QTest.qWait(16)

    print("\n[1] LA-2A 衰減錶：6dB → 快速回到 0.9dB → 每格 0.004dB 慢慢回 0")
    la2a.set_db(6.0)
    check(lit_pixels(win, la2a, is_red) > 100, "6dB 時螢幕上有紅色色條（取樣方式正確）")
    slow_decay(la2a.set_db, 6.0, 0.9, 0.0, 0.1, 0.004)
    n = lit_pixels(win, la2a, is_red)
    check(la2a._display == 0.0 and n == 0, f"數值回到 0 → 螢幕上沒有殘留的紅色色條（{n} 個紅色像素）")

    print("\n[2] De-Esser 衰減錶：同樣的慢慢回 0")
    slow_decay(deess.set_db, 6.0, 0.9, 0.0, 0.1, 0.004)
    n = lit_pixels(win, deess, is_red)
    check(deess._display == 0.0 and n == 0, f"數值回到 0 → 沒有殘留色條（{n} 個紅色像素）")

    print("\n[3] 混音摘要電平錶：-20dB 慢慢淡出到 -60dB（每格 0.008dB，像殘響尾巴）")
    level.set_level_db(-20.0)
    check(lit_pixels(win, level, is_lit_level) > 50, "-20dB 時螢幕上有色條（取樣方式正確）")
    QTest.qWait(2200)  # 等峰值橫槓的保持時間過去
    slow_decay(level.set_level_db, -20.0, -20.0, -60.0, 1.0, 0.008)
    QTest.qWait(2200)
    for _ in range(4):
        level.set_level_db(-60.0)
        QTest.qWait(16)
    n = lit_pixels(win, level, is_lit_level)
    check(abs(level._display_db - (-60.0)) < 1e-9 and n == 0, f"數值到底 → 沒有殘留色條（{n} 個亮像素）")

    print("\n[4] 數值不變時不重畫（60fps 省 CPU）")
    calls = []
    orig = la2a.update
    la2a.update = lambda *a: (calls.append(a), orig(*a))
    for _ in range(30):
        la2a.set_db(0.0)
    check(not calls, f"衰減錶一直是 0：30 次更新沒有要求重畫（{len(calls)} 次）")
    la2a.set_db(0.005)
    la2a.set_db(0.009)
    check(not calls, "每次只動一點點、累積還沒到 0.01dB：不重畫")
    la2a.set_db(0.012)
    check(len(calls) == 1, "累積超過 0.01dB：重畫一次")
    la2a.update = orig
    la2a.reset()
    check(la2a._bar_drawn is None, "reset()：清掉「上次畫的」，下一次一定重畫")
    win.close()


if __name__ == "__main__":
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    font = QFont(theme.FONT_FAMILY)
    font.setPixelSize(14)
    app.setFont(font)
    run()
    print()
    if _fails:
        print(f"❌ {len(_fails)} 項失敗")
        for f in _fails:
            print("   -", f)
        sys.exit(1)
    print("✅ 全部通過")
