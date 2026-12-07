"""Step2 播放控制 UI 整合測試：真實視窗 + 模擬滑鼠／鍵盤。在專案根目錄執行：
    python tools/transport_ui_test.py        (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

對應 STP 的 TC-06～08：
  - TC-06 時間尺點擊／拖曳定位（夾在 0~全長、右鍵不動）；播放鈕播放／暫停、播放中與暫停中定位；
    暫停停在原地、播到結尾自動從頭循環播放（2026-11-03；以前 V1.6.3 是停下來回到開頭）
  - TC-07 音量推桿用鍵盤操作 -15／-6／0／+6／+15dB → 引擎輸出剛好乘上 10^(dB/20)；靜音鈕
  - TC-08 拖曳音軌偏移（正、負、超出時間軸）→ 聲音真的從偏移的位置開始／被略過、總長度跟著變
混音輸出直接呼叫 `_mix_block()` 檢查；播放那段會真的開音訊串流，但把這次引擎的主音量設成 0
（不出聲）；沒有輸出裝置時印 [SKIP] 略過那段。不改使用者的 QSettings。
"""
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
from PySide6.QtCore import QEvent, QEventLoop, QPoint, QPointF, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ui.audio_io import LoadedAudio, _build_envelope  # noqa: E402
from ui.pages.mix_page import MixPage  # noqa: E402
from ui.pages.mix_workspace import DISPLAY_PADDING_SEC, _format_duration  # noqa: E402

INST_SEC, VOX_SEC = 8.0, 4.0
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def make_audio(name: str, seconds: float, freq: float, sr: int = 44100) -> LoadedAudio:
    t = np.arange(int(seconds * sr)) / sr
    sig = (0.3 * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    samples = np.stack([sig, sig], axis=1)
    return LoadedAudio(
        path=f"C:/fake/{name}.wav", filename=f"{name}.wav", sample_rate=sr, channels=2,
        duration_sec=seconds, envelope=_build_envelope(samples, 400), samples=samples,
    )


def wait_ms(ms: int) -> None:
    """等真實時間：QEventLoop 會放 GIL（QTest.qWait 迴圈會餓死音訊 callback，見 CLAUDE.md 坑第 22 點）。"""
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def mouse(widget, etype: QEvent.Type, x: float, y: float, held: bool) -> None:
    """送一個帶浮點座標的滑鼠事件（拖曳時按鍵要標成按住，跟真實拖曳一樣）。"""
    button = Qt.MouseButton.NoButton if etype == QEvent.Type.MouseMove else Qt.MouseButton.LeftButton
    buttons = Qt.MouseButton.LeftButton if held else Qt.MouseButton.NoButton
    local = QPointF(x, y)
    event = QMouseEvent(etype, local, widget.mapToGlobal(local), button, buttons, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(widget, event)


def run() -> None:
    page = MixPage()
    page.resize(1460, 960)
    page._audio = {"instrumental": make_audio("inst", INST_SEC, 440.0), "vocal": make_audio("vox", VOX_SEC, 880.0)}
    page._on_start_mixing()
    page.show()
    QTest.qWaitForWindowExposed(page)
    wait_ms(80)

    ws = page._workspace
    eng = ws._engine
    ruler, lanes, headers, transport = ws._ruler, ws._lanes, ws._headers, ws._transport
    sr = eng.sample_rate
    eng.master_volume = 1.0  # 只改這次的引擎；使用者 QSettings 的主音量不動

    def label() -> str:
        return transport._time_label.text()

    def total_text() -> str:
        return _format_duration(eng.total_seconds())

    print("── 1. 載入後的初始狀態 ──")
    check(label() == f"00:00 / {_format_duration(INST_SEC)}", f"時間文字 {label()!r}")
    check(transport._play_btn.isEnabled() and "播放" in transport._play_btn.text(), "播放鈕可按、顯示「播放」")
    span = max(INST_SEC, VOX_SEC) + 2 * DISPLAY_PADDING_SEC
    same = all(
        w._timeline_start == -DISPLAY_PADDING_SEC and w._display_seconds == span
        for w in (ruler, lanes["instrumental"], lanes["vocal"])
    )
    check(same, f"時間尺與兩軌共用時間軸 [-{DISPLAY_PADDING_SEC:.0f}s, +{span:.0f}s]")
    tracks = eng._tracks
    check(all(t.volume_db == 0 and not t.muted and t.offset_sec == 0 for t in tracks.values()),
          "兩軌引擎狀態：0dB、未靜音、偏移 0")
    check(abs(eng.total_seconds() - INST_SEC) < 1e-3, f"總長度 {eng.total_seconds():.3f}s（最長那軌）")

    print("\n── 2. 時間尺點擊／拖曳定位（TC-06）──")

    def ruler_x(t: float) -> float:  # 每次現讀寬度：事件迴圈跑過之後版面可能改了寬度（坑第 16 點）
        return (t - ruler._timeline_start) * ruler.width() / ruler._display_seconds

    def click_ruler(t: float, button=Qt.MouseButton.LeftButton) -> None:
        QTest.mouseClick(ruler, button, Qt.KeyboardModifier.NoModifier, QPoint(round(ruler_x(t)), ruler.height() // 2))
        QTest.qWait(10)

    px_sec = ruler._display_seconds / ruler.width()  # 一個像素代表幾秒（量化誤差）
    click_ruler(3.0)
    pos = eng.position_seconds()
    check(abs(pos - 3.0) <= px_sec, f"點 3.0s → 播放位置 {pos:.3f}s（1px = {px_sec:.3f}s）")
    check(label() == f"00:03 / {total_text()}", f"時間文字立刻更新 {label()!r}")
    check(all(abs(ln._playhead_sec - pos) < 1e-9 for ln in lanes.values()), "兩軌播放頭立刻移到同一位置")
    click_ruler(20.0)
    check(eng.position_seconds() == INST_SEC, f"點在全長之後 → 夾在結尾 {eng.position_seconds():.3f}s")
    click_ruler(-10.0)
    check(eng.position_seconds() == 0.0, f"點在 0 之前 → 夾在 0（{eng.position_seconds():.3f}s）")
    y = ruler.height() / 2
    mouse(ruler, QEvent.Type.MouseButtonPress, ruler_x(1.0), y, True)
    seen = []
    for t in (2.0, 4.0, 5.5):
        mouse(ruler, QEvent.Type.MouseMove, ruler_x(t), y, True)
        seen.append(eng.position_seconds())
    mouse(ruler, QEvent.Type.MouseButtonRelease, ruler_x(5.5), y, False)
    check(all(abs(a - b) <= px_sec for a, b in zip(seen, (2.0, 4.0, 5.5))),
          f"按住拖曳 → 位置跟著走 {[round(s, 2) for s in seen]}")
    mouse(ruler, QEvent.Type.MouseMove, ruler_x(1.0), y, False)
    check(abs(eng.position_seconds() - 5.5) <= px_sec, "放開後再移動滑鼠 → 位置不動")
    click_ruler(2.0, Qt.MouseButton.RightButton)
    check(abs(eng.position_seconds() - 5.5) <= px_sec, "右鍵點時間尺 → 位置不動")

    print("\n── 3. 播放鈕播放／暫停、播放中與暫停中定位（TC-06）──")
    eng.master_volume = 0.0  # 真的開串流，但不出聲
    click_ruler(1.0)
    QTest.mouseClick(transport._play_btn, Qt.MouseButton.LeftButton)
    wait_ms(50)
    if transport._error_label.text():
        print(f"  [SKIP] 無法開啟輸出裝置，略過播放段（{transport._error_label.text()}）")
    else:
        wait_ms(500)
        p1 = eng.position_seconds()
        check(eng.is_playing() and "暫停" in transport._play_btn.text(), "按播放 → 播放中、按鈕變「暫停」")
        check(p1 > 1.3, f"播放 0.55 秒後位置從 1.0s 走到 {p1:.2f}s")
        click_ruler(6.0)
        wait_ms(300)
        p2 = eng.position_seconds()
        check(6.05 < p2 < 6.7, f"播放中點 6.0s → 從新位置接著播（0.3 秒後 {p2:.2f}s）")
        QTest.mouseClick(transport._play_btn, Qt.MouseButton.LeftButton)
        wait_ms(50)
        pa = eng.position_seconds()
        wait_ms(300)
        pb = eng.position_seconds()
        check(not eng.is_playing() and "播放" in transport._play_btn.text(), "按暫停 → 停止、按鈕變回「播放」")
        check(pa == pb, f"暫停後位置不再前進（{pa:.3f}s → {pb:.3f}s）")
        check(label() == f"{_format_duration(pa)} / {total_text()}"
              and all(abs(ln._playhead_sec - pa) < 1e-9 for ln in lanes.values()),
              f"暫停後播放頭、時間文字停在聲音停下的位置 {label()!r}")
        click_ruler(2.0)
        QTest.mouseClick(transport._play_btn, Qt.MouseButton.LeftButton)
        wait_ms(350)
        p3 = eng.position_seconds()
        check(2.05 < p3 < 2.8, f"暫停中點 2.0s 再按播放 → 從 2.0s 開始播（0.35 秒後 {p3:.2f}s）")
        QTest.mouseClick(transport._play_btn, Qt.MouseButton.LeftButton)
        wait_ms(50)
        check(not eng.is_playing(), "再按一次暫停")
        pp = eng.position_seconds()
        check(pp > 2.0 and label() == f"{_format_duration(pp)} / {total_text()}",
              f"使用者暫停 → 停在原地 {pp:.2f}s，不會回到開頭（{label()!r}）")

        # 播到結尾自動循環（2026-11-03）：不停、從頭接著播，按鈕維持「暫停」；播放頭／時間文字也回到開頭
        check(eng.loop, "混音頁的引擎開著循環播放")
        click_ruler(INST_SEC - 0.5)
        QTest.mouseClick(transport._play_btn, Qt.MouseButton.LeftButton)
        wait_ms(1100)
        p4 = eng.position_seconds()
        check(eng.is_playing() and transport._playing and "暫停" in transport._play_btn.text(),
              f"從 {INST_SEC - 0.5:.1f}s 播到結尾 → 沒有停，按鈕維持「暫停」")
        check(0.3 < p4 < 1.0, f"接回開頭繼續播（1.1 秒後引擎在 {p4:.2f}s）")
        wait_ms(300)
        shown = lanes["vocal"]._playhead_sec
        check(shown < 1.5 and label().startswith("00:0") and int(label()[3:5]) <= 1,
              f"播放頭、時間文字也回到開頭（播放頭 {shown:.2f}s、{label()!r}）")
        QTest.mouseClick(transport._play_btn, Qt.MouseButton.LeftButton)
        wait_ms(50)
        pq = eng.position_seconds()
        wait_ms(200)
        check(not eng.is_playing() and eng.position_seconds() == pq, f"循環中按暫停 → 停在原地 {pq:.2f}s")
    eng.master_volume = 1.0

    print("\n── 4. 音量推桿（鍵盤操作）與靜音鈕（TC-07）──")
    QTest.mouseClick(headers["vocal"]._mute_btn, Qt.MouseButton.LeftButton)
    check(tracks["vocal"].muted and "已靜音" in headers["vocal"]._mute_btn.text(), "點人聲靜音 → 引擎靜音、按鈕顯示「已靜音」")
    slider = headers["instrumental"]._slider
    slider.setFocus()

    def set_by_keys(db: int) -> None:
        QTest.keyClick(slider, Qt.Key.Key_Home)
        for _ in range(db - slider.minimum()):
            QTest.keyClick(slider, Qt.Key.Key_Right)

    def inst_mix_error(db: float, at: float = 2.0, frames: int = 1024) -> float:
        eng.seek(at)
        start = eng._position
        mix = eng._mix_block(frames)
        want = np.clip(tracks["instrumental"].samples[start:start + frames] * 10 ** (db / 20) * eng.master_volume, -1, 1)
        return float(np.abs(mix - want).max())

    for db in (-15, -6, 0, 6, 15):
        set_by_keys(db)
        err = inst_mix_error(db)
        check(tracks["instrumental"].volume_db == db and slider.toolTip() == f"{db:+d} dB" and err < 1e-6,
              f"伴奏推到 {db:+d}dB → 引擎 {tracks['instrumental'].volume_db:+.0f}dB、提示「{slider.toolTip()}」、輸出誤差 {err:.1e}")
    QTest.keyClick(slider, Qt.Key.Key_Right)
    check(tracks["instrumental"].volume_db == 15, "已經 +15dB 再按右鍵 → 停在 +15dB")
    eng.set_volume_db("instrumental", 40.0)
    check(tracks["instrumental"].volume_db == 15.0, "引擎收到範圍外的值（+40dB）→ 夾在 +15dB")
    set_by_keys(0)
    QTest.mouseClick(headers["instrumental"]._mute_btn, Qt.MouseButton.LeftButton)
    eng.seek(2.0)
    check(not np.any(eng._mix_block(1024)), "兩軌都靜音 → 輸出全 0")
    QTest.mouseClick(headers["instrumental"]._mute_btn, Qt.MouseButton.LeftButton)
    check(not tracks["instrumental"].muted and inst_mix_error(0) < 1e-6, "取消伴奏靜音 → 輸出回到原本的伴奏")
    QTest.mouseClick(headers["vocal"]._mute_btn, Qt.MouseButton.LeftButton)
    check(not tracks["vocal"].muted and inst_mix_error(0) > 0.01, "取消人聲靜音 → 輸出多了人聲")

    print("\n── 5. 拖曳音軌偏移（TC-08）──")
    QTest.mouseClick(headers["instrumental"]._mute_btn, Qt.MouseButton.LeftButton)  # 只聽人聲，好判斷起點
    lane = lanes["vocal"]

    def drag_lane(dt: float) -> None:
        pps = lane.width() / lane._display_seconds
        x0, y0 = lane.width() / 2, lane.height() / 2
        mouse(lane, QEvent.Type.MouseButtonPress, x0, y0, True)
        for k in (1, 2, 3, 4):
            mouse(lane, QEvent.Type.MouseMove, x0 + dt * pps * k / 4, y0, True)
        mouse(lane, QEvent.Type.MouseButtonRelease, x0 + dt * pps, y0, False)
        QTest.qWait(10)

    def render(seconds: float, block: int = 1024) -> np.ndarray:
        out = []
        for p in range(0, int(seconds * sr), block):
            eng._position = p  # 直接設位置（seek 會夾在全長內），逐 block 連續算
            out.append(eng._mix_block(block)[:, 0])
        return np.concatenate(out)

    def audible_span(x: np.ndarray) -> tuple[float, float]:
        idx = np.flatnonzero(np.abs(x) > 1e-4)
        return (idx[0] / sr, idx[-1] / sr) if idx.size else (float("nan"), float("nan"))

    drag_lane(2.5)
    off = lane.get_offset()
    check(abs(off - 2.5) < 1e-6 and tracks["vocal"].offset_sec == off, f"往右拖 2.5s → 偏移 {off:+.3f}s，引擎同步")
    first, last = audible_span(render(INST_SEC))
    check(abs(first - off) < 0.002 and abs(last - (off + VOX_SEC)) < 0.03,
          f"人聲從 {first:.3f}s 響到 {last:.3f}s（預期 {off:.1f}～{off + VOX_SEC:.1f}s）")
    drag_lane(2.5)
    off = lane.get_offset()
    check(abs(off - 5.0) < 1e-6 and abs(eng.total_seconds() - 9.0) < 1e-3 and label().endswith("/ 00:09"),
          f"再拖 2.5s → 偏移 {off:+.1f}s，人聲超出伴奏、總長度變 {eng.total_seconds():.2f}s（{label()!r}）")
    drag_lane(-6.5)
    off = lane.get_offset()
    first, last = audible_span(render(4.0))
    check(abs(off + 1.5) < 1e-6 and first < 0.001 and abs(last - (off + VOX_SEC)) < 0.03,
          f"往左拖到 {off:+.1f}s → 前 1.5s 被略過：從 {first:.3f}s 響到 {last:.3f}s")
    check(abs(eng.total_seconds() - INST_SEC) < 1e-3 and label().endswith(f"/ {_format_duration(INST_SEC)}"),
          f"人聲提早結束 → 總長度回到伴奏的 {eng.total_seconds():.2f}s")
    end = -DISPLAY_PADDING_SEC + span
    drag_lane(500.0)
    check(lane.get_offset() == end, f"拖過時間軸右端 → 夾在 {lane.get_offset():+.1f}s（時間軸終點 {end:+.0f}s）")
    drag_lane(-1000.0)
    check(lane.get_offset() == -DISPLAY_PADDING_SEC, f"拖過左端 → 夾在 {lane.get_offset():+.1f}s")
    check(lanes["instrumental"].get_offset() == 0.0 and tracks["instrumental"].offset_sec == 0.0, "拖人聲不影響伴奏的偏移")

    ws.shutdown()
    page.close()


def main() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    QTimer.singleShot(0, lambda: (run(), app.quit()))
    app.exec()
    print()
    if _fails:
        print(f"❌ {len(_fails)} 項失敗：")
        for m in _fails:
            print("   -", m)
        sys.exit(1)
    print("✅ 全部通過")


if __name__ == "__main__":
    main()
