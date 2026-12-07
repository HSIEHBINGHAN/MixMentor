"""輸出延遲壓低後的斷音壓力測試（真實視窗＋真實音訊串流）。在專案根目錄執行：
    python tools/output_latency_stress_test.py [秒數]     (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

輸出延遲從 sounddevice 預設的 'high'（MME ~216ms）壓到 `output_latency_for()`（512 buffer
~53ms）之後，緩衝的餘裕變小：audio callback 一旦因為 DSP 尖峰或 UI 執行緒佔住 GIL 而晚太多，
輸出緩衝就會被播空＝斷音（PortAudio 回報 output underflow）。這裡用真實範例人聲＋全部效果器
開啟（Reverb 也開 HALL，它的尾段大分塊 FFT 是最大的 DSP 尖峰），播放時 UI 一直做重的操作：
切換六個效果器分頁（面板顯示／隱藏＝重新排版）、轉各種旋鈕、拖 EQ 曲線、切換 Reverb 空間類型
（在 UI 執行緒建新的卷積器）、點時間尺 seek、改視窗大小。主音量壓到 -60dB，喇叭幾乎沒聲音。

通過條件：整段沒有任何 underflow。另外列出 callback 間隔／執行時間的最差值當參考。
"""
import sys
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
from PySide6.QtCore import QEvent, QEventLoop, QPointF, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ui.pages.mix_page import MixPage  # noqa: E402

DURATION_SEC = float(sys.argv[1]) if len(sys.argv) > 1 else 25.0
LATENCY_OVERRIDE = float(sys.argv[2]) if len(sys.argv) > 2 else None   # 秒；不給＝引擎預設
MONKEY_MS = int(sys.argv[3]) if len(sys.argv) > 3 else 70               # 每隔幾 ms 做一個 UI 操作
_fails: list[str] = []
ACTION_NAMES = ["切換分頁", "1176旋鈕", "刪減EQ拖曳", "修飾EQ拖曳", "De-Esser旋鈕", "LA-2A旋鈕",
                "Reverb換空間", "時間尺seek", "改視窗大小", "最大化/還原"]


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def post_click(widget, x: float | None = None) -> None:
    """模擬真的滑鼠點擊：把按下／放開事件「投遞」進 Qt 事件迴圈，跟作業系統送來的點擊一樣由
    事件迴圈分派（C++ 的排版／重畫不持有 GIL，只有 Python 的 slot／paintEvent 持有）。
    不用 `QTest.mouseClick()`：它從 Python 同步跑完整個點擊＋排版＋重畫，期間一直持有 GIL，
    會把 audio callback 卡得比真實使用時久很多（實測切換分頁要 76~121ms）。"""
    pos = QPointF(widget.width() / 2 if x is None else x, widget.height() / 2)
    gpos = QPointF(widget.mapToGlobal(pos.toPoint()))
    left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
    mods = Qt.KeyboardModifier.NoModifier
    QApplication.postEvent(widget, QMouseEvent(QEvent.Type.MouseButtonPress, pos, gpos, left, left, mods))
    QApplication.postEvent(widget, QMouseEvent(QEvent.Type.MouseButtonRelease, pos, gpos, left, none, mods))


def wait_until(pred, timeout_ms: int = 30000) -> bool:
    waited = 0
    while waited < timeout_ms:
        if pred():
            return True
        QTest.qWait(100)
        waited += 100
    return pred()


def main() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    page = MixPage()
    page.resize(1460, 960)
    page.show()
    QTest.qWaitForWindowExposed(page)
    page._on_pick_example()
    ok = wait_until(lambda: all(page._audio[s] is not None for s in ("instrumental", "vocal")))
    check(ok, "範例音訊載入完成")
    page._on_start_mixing()
    QTest.qWait(200)

    ws = page._workspace
    eng = ws._engine
    eng.master_volume = 0.001
    if LATENCY_OVERRIDE is not None:
        eng.output_latency = LATENCY_OVERRIDE
    ws._reverb_panel._type.set_type_silent("hall")
    ws._reverb_panel._amount_knob.set_value(60.0)
    print(f"  blocksize={eng.blocksize}  要求的輸出延遲={eng.output_latency * 1000:.0f}ms")

    rows: list[tuple[float, float, bool]] = []  # (callback 開始, callback 花費, underflow)
    orig_cb = eng._callback

    def wrapped(outdata, frames, time_info, status):  # noqa: ANN001
        t0 = time.perf_counter()
        try:
            orig_cb(outdata, frames, time_info, status)
        finally:
            rows.append((t0, time.perf_counter() - t0, bool(status.output_underflow)))

    eng._callback = wrapped

    tabs = list(page._stage_tabs._panel_btns.values())
    modify_slugs = list(ws._modify_eq_panel._keys)
    rng = np.random.default_rng(0)
    step = [0]
    action_cost: dict[int, list[float]] = {}

    n_actions = len(ACTION_NAMES)

    def monkey() -> None:
        t0 = time.perf_counter()
        action = step[0] % n_actions
        try:
            _monkey()
        finally:
            action_cost.setdefault(action, []).append((time.perf_counter() - t0) * 1000)

    seen_tabs: set[str] = set()

    def _monkey() -> None:
        seen_tabs.update(n for n, b in page._stage_tabs._panel_btns.items() if b.isChecked())
        k = step[0]
        step[0] += 1
        r = rng.random()
        action = k % n_actions
        if action == 0:
            post_click(tabs[k // n_actions % len(tabs)])
        elif action == 1:
            ws._compressor_panel._input_knob.set_value(float(rng.uniform(-5, 25)))
        elif action == 2:
            ws._eq_panel._on_curve_dragged("mud", float(rng.uniform(200, 300)), float(rng.uniform(-6, 6)))
        elif action == 3:
            slug = modify_slugs[k % len(modify_slugs)]
            freq = getattr(ws._modify_eq_panel.current_params(), f"{slug}_hz")
            ws._modify_eq_panel._on_curve_dragged(slug, freq, float(rng.uniform(-6, 6)))
        elif action == 4:
            ws._deesser_panel._knob.set_value(float(rng.uniform(0.2, 0.9)))
        elif action == 5:
            ws._la2a_panel._gain_knob.set_value(float(rng.uniform(-6, 6)))
        elif action == 6:
            ws._reverb_panel._type.set_type_silent(["plate", "room", "hall"][k % 3])
            ws._reverb_panel._emit_params()  # UI 執行緒建新的卷積器
        elif action == 7:
            post_click(ws._ruler, ws._ruler.width() * (0.1 + 0.6 * r))
        elif action == 8:
            page.resize(1460 - int(200 * r), 960 - int(100 * r))
        else:  # 整頁重新排版＋所有自繪元件重畫（波形快取也要依新尺寸重建）
            if page.isMaximized():
                page.showNormal()
            else:
                page.showMaximized()

    monkey_timer = QTimer()
    monkey_timer.setInterval(MONKEY_MS)
    monkey_timer.timeout.connect(monkey)

    # Python 的循環 GC 執行時持有 GIL，第 2 代回收會讓 audio callback 整段卡住，記下來當參考
    import gc

    gc_log: list[tuple[int, float]] = []
    gc_start = [0.0]

    def gc_cb(phase: str, info: dict) -> None:
        if phase == "start":
            gc_start[0] = time.perf_counter()
        else:
            gc_log.append((info["generation"], (time.perf_counter() - gc_start[0]) * 1000))

    gc.callbacks.append(gc_cb)
    eng.seek(5.0)
    ws._on_play_toggle(True)
    check(eng.is_playing(), "開始播放")
    monkey_timer.start()
    loop = QEventLoop()
    QTimer.singleShot(int(DURATION_SEC * 1000), loop.quit)
    loop.exec()  # 不用 QTest.qWait：它等待時不放 GIL，會把 audio callback 餓死（測試台假象）
    monkey_timer.stop()
    ws._on_play_toggle(False)
    gc.callbacks.remove(gc_cb)
    eng._callback = orig_cb

    starts = np.array([r[0] for r in rows])
    costs = np.array([r[1] for r in rows]) * 1000
    unders = sum(r[2] for r in rows)
    gaps = np.diff(starts) * 1000
    period = eng.blocksize / eng.sample_rate * 1000
    print(f"  UI 操作 {step[0]} 次、callback {len(rows)} 次（每個 block {period:.1f}ms）")
    print(f"  callback 執行時間：平均 {costs.mean():.2f}ms、p99 {np.percentile(costs, 99):.1f}ms、最差 {costs.max():.1f}ms")
    print(f"  callback 間隔：p99 {np.percentile(gaps, 99):.1f}ms、最差 {gaps.max():.1f}ms"
          f"（超過輸出延遲 {eng.output_latency_seconds() * 1000:.0f}ms 就會斷音）")
    gen2 = [ms for g, ms in gc_log if g == 2]
    print(f"  Python GC：共 {len(gc_log)} 次，第 2 代 {len(gen2)} 次"
          + (f"（每次 {min(gen2):.1f}~{max(gen2):.1f}ms，期間 callback 會被卡住）" if gen2 else ""))
    print("  UI 操作在呼叫當下同步花的時間（點擊類是投遞事件，實際處理在事件迴圈裡）：")
    for a, costs_a in sorted(action_cost.items()):
        print(f"    {ACTION_NAMES[a]:<10} 平均 {np.mean(costs_a):6.1f}ms  最差 {np.max(costs_a):6.1f}ms  (n={len(costs_a)})")
    check(len(seen_tabs) >= 4, f"投遞的點擊真的有切換分頁（看到 {len(seen_tabs)} 個分頁被打開過）")
    check(unders == 0, f"重度 UI 操作下整段沒有斷音（underflow {unders} 次）")
    check(eng.underflow_count() == unders, "引擎自己的 underflow 計數跟量到的一致")
    ws.shutdown()
    page.close()

    print()
    if _fails:
        print(f"❌ {len(_fails)} 項失敗")
        for m in _fails:
            print("   -", m)
        sys.exit(1)
    print("✅ 全部通過")


if __name__ == "__main__":
    main()
