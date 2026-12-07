"""Reverb（流程4）UI 整合測試：真實視窗 + QTest 模擬點擊。在專案根目錄執行：
    python tools/reverb_ui_test.py            (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

- MixPage 走完整流程進 Step2
- 分頁順序 刪減EQ／壓縮／去齒音／修飾EQ／LA-2A／Reverb，六個都可點（沒有 disabled 佔位）
- 「Reverb」分頁能展開面板、跟其他效果器分頁互斥
- **面板只有使用者指定的三個控制**：PLATE／ROOM／HALL 三個選項、混響量旋鈕、Pre-delay 旋鈕
  ＋六個插件統一的開關（電源鈕，2026-10-20 加上）；沒有重置鈕／其他按鈕
- 載入即有 Reverb 在跑，預設混響量 0（輸出＝沒有 Reverb）：開關開著算「使用中」（2026-11-02 起分頁外框只看開關），
  但不算「實際有作用」（`effective_effect_keys()`，給 AI）
- 點選項／拖曳旋鈕（真實滑鼠事件）→ engine 收到 ReverbParams；旋鈕雙擊歸回預設
- 混響量 > 0 → 也算「實際有作用」、真實音訊經 `_mix_block` 有濕訊號且有界無 NaN
- reset → 回預設
- 截圖存到系統暫存資料夾（reverb_panel.png / reverb_fullpage.png），不進專案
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
from PySide6.QtCore import QPoint, Qt, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton, QRadioButton  # noqa: E402

from ui.audio_io import LoadedAudio, _build_envelope  # noqa: E402
from ui.effects import (  # noqa: E402
    DEFAULT_REVERB_PRE_DELAY_MS,
    DEFAULT_REVERB_TYPE,
    ReverbParams,
    is_reverb_bypassed,
)
from ui.pages.mix_page import MixPage  # noqa: E402

OUT = Path(tempfile.gettempdir())
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def make_audio(name: str, seconds: float = 2.0, sr: int = 44100) -> LoadedAudio:
    n = int(seconds * sr)
    t = np.arange(n) / sr
    # 短促的音符（0.3s 響、0.7s 靜音，重複）：靜音的地方才聽得出混響尾巴
    gate = ((t % 1.0) < 0.3).astype(np.float64)
    sig = (gate * (0.2 * np.sin(2 * np.pi * 220 * t) + 0.05 * np.sin(2 * np.pi * 3300 * t))).astype(np.float32)
    samples = np.stack([sig, sig], axis=1)
    return LoadedAudio(
        path=f"C:/fake/{name}.wav", filename=f"{name}.wav", sample_rate=sr, channels=2,
        duration_sec=seconds, envelope=_build_envelope(samples, 400), samples=samples,
    )


def drag_knob_up(knob, pixels: int) -> None:
    """用真實滑鼠事件垂直往上拖曳旋鈕（往上=增加）。"""
    start = QPoint(knob.width() // 2, knob.height() // 2)
    QTest.mousePress(knob, Qt.MouseButton.LeftButton, pos=start)
    for step in range(1, 6):
        QTest.mouseMove(knob, QPoint(start.x(), start.y() - pixels * step // 5))
    QTest.mouseRelease(knob, Qt.MouseButton.LeftButton, pos=QPoint(start.x(), start.y() - pixels))


def run() -> None:
    page = MixPage()
    page.resize(1460, 960)
    page._audio = {"instrumental": make_audio("inst"), "vocal": make_audio("vox")}
    page._on_start_mixing()
    page.show()
    QTest.qWaitForWindowExposed(page)
    QTest.qWait(60)

    ws = page._workspace
    tabs = page._stage_tabs
    panel = ws._reverb_panel
    eng = ws._engine

    check(panel is not None, "Step2Workspace._reverb_panel 已建立")
    order = ["eq", "compressor", "deesser", "modify_eq", "la2a", "reverb"]
    labels = [tabs._panel_btns[k].text() for k in order]
    check(labels == ["刪減EQ", "壓縮", "去齒音", "修飾EQ", "LA-2A", "Reverb"], f"分頁順序 {labels}")
    check(all(b.isEnabled() for b in tabs.findChildren(QPushButton)), "六個分頁都可點（沒有 disabled 佔位）")
    check(not panel.isVisible(), "Reverb 面板預設收合")

    # 載入即有 Reverb 在跑，預設混響量 0
    track = eng._tracks["vocal"]
    check(track.reverb is not None, "load_tracks 後 engine.vocal.reverb 已建立")
    d = panel.current_params()
    check(d == ReverbParams() and d.reverb_type == DEFAULT_REVERB_TYPE and d.amount == 0.0
          and d.pre_delay_ms == DEFAULT_REVERB_PRE_DELAY_MS and is_reverb_bypassed(d),
          f"預設參數 {d}（PLATE／混響量 0／Pre-delay 20ms）")
    check(track.reverb._params == d, "engine 內的參數 = 面板預設值")
    ws._refresh_active_effects()
    check("reverb" in ws.active_effect_keys() and "reverb" not in ws.effective_effect_keys(),
          "混響量 0：開關開著就算使用中（2026-11-02 起分頁外框只看開關），但給 AI 的「實際有作用」不算")

    # 分頁展開／互斥
    QTest.mouseClick(tabs._reverb_btn, Qt.MouseButton.LeftButton)
    QTest.qWait(30)
    check(panel.isVisible(), "點 Reverb 分頁 → 面板展開")
    QTest.mouseClick(tabs._la2a_btn, Qt.MouseButton.LeftButton)
    QTest.qWait(30)
    check(ws._la2a_panel.isVisible() and not panel.isVisible(), "切到 LA-2A → Reverb 自動收合（互斥）")
    QTest.mouseClick(tabs._reverb_btn, Qt.MouseButton.LeftButton)
    QTest.qWait(30)
    check(panel.isVisible() and not ws._la2a_panel.isVisible(), "切回 Reverb → LA-2A 自動收合")

    # 介面只有使用者指定的三個控制
    radios = panel.findChildren(QRadioButton)
    check([r.text() for r in radios] == ["PLATE", "ROOM", "HALL"], f"空間類型選項只有 {[r.text() for r in radios]}")
    # 2026-10-20：六個插件統一加了開關，Reverb 唯一的按鈕就是標題列的電源鈕（仍然沒有重置鈕）
    check(panel.findChildren(QPushButton) == [panel._power_btn],
          "面板唯一的按鈕是統一開關（電源鈕），沒有重置鈕")
    knobs = [w for w in panel.findChildren(type(panel._amount_knob))]
    check(len(knobs) == 2 and {k._label_text for k in knobs} == {"AMOUNT", "PRE-DELAY"},
          f"旋鈕只有 {sorted(k._label_text for k in knobs)}")
    check(radios[0].isChecked() and not radios[1].isChecked() and not radios[2].isChecked(), "預設選 PLATE")

    # 點選項（真實滑鼠點擊）→ engine
    hall = next(r for r in radios if r.text() == "HALL")
    QTest.mouseClick(hall, Qt.MouseButton.LeftButton)
    QTest.qWait(20)
    check(hall.isChecked() and track.reverb._params.reverb_type == "hall" and track.reverb._desired[0] == "hall",
          "點 HALL → engine 收到 reverb_type=hall、卷積器已換成 hall")
    room = next(r for r in radios if r.text() == "ROOM")
    QTest.mouseClick(room, Qt.MouseButton.LeftButton)
    QTest.qWait(20)
    check(room.isChecked() and not hall.isChecked() and track.reverb._params.reverb_type == "room",
          "點 ROOM → 單選互斥、engine 收到 room")

    # 拖曳混響量旋鈕（真實滑鼠事件）
    amount = panel._amount_knob
    drag_knob_up(amount, 100)
    QTest.qWait(20)
    expect = 100 * amount._DRAG_SENSITIVITY * 100.0
    check(abs(amount.value() - expect) < 1.0, f"往上拖 100px → 混響量 {amount.value():.1f}（預期 ~{expect:.0f}）")
    check(abs(track.reverb._params.amount - amount.value() / 100.0) < 1e-9
          and track.reverb._params.reverb_type == "room",
          f"engine 收到 amount={track.reverb._params.amount:.2f}（且空間類型維持 room）")
    check(amount._format_value() == f"{amount.value():.0f}", f"混響量顯示整數 {amount._format_value()!r}")
    ws._refresh_active_effects()
    check("reverb" in ws.active_effect_keys() and "reverb" in ws.effective_effect_keys(),
          f"混響量 > 0 → 使用中、也實際有作用：{ws.effective_effect_keys()}")

    # Pre-delay 旋鈕
    pre = panel._pre_delay_knob
    check(pre._format_value() == "20 ms", f"Pre-delay 預設顯示 {pre._format_value()!r}")
    drag_knob_up(pre, 60)
    QTest.qWait(20)
    check(pre.value() > 40 and abs(track.reverb._params.pre_delay_ms - pre.value()) < 1e-9,
          f"Pre-delay 往上拖 → {pre.value():.0f} ms，engine 同步")
    QTest.mouseDClick(pre, Qt.MouseButton.LeftButton)
    QTest.qWait(20)
    check(pre.value() == DEFAULT_REVERB_PRE_DELAY_MS and track.reverb._params.pre_delay_ms == DEFAULT_REVERB_PRE_DELAY_MS,
          "Pre-delay 旋鈕雙擊 → 歸回預設 20ms（engine 同步）")
    pre.set_value(0.0)
    check(pre._format_value() == "0 ms", f"Pre-delay=0 顯示 {pre._format_value()!r}（不是「0µs」）")
    pre.set_value(DEFAULT_REVERB_PRE_DELAY_MS)
    QTest.mouseDClick(amount, Qt.MouseButton.LeftButton)
    QTest.qWait(20)
    check(amount.value() == 0.0 and track.reverb._params.amount == 0.0, "混響量旋鈕雙擊 → 歸零（engine 同步）")

    # 真實音訊經 _mix_block：有濕訊號、有界無 NaN（混響量 0＝沒有 Reverb 的逐 sample 比對在
    # reverb_dsp_test.py：這裡的人聲軌還掛著有狀態的 1176／LA-2A，同位置重複呼叫本來就不會相同）
    amount.set_value(70.0)
    panel._type.set_type_silent("hall")
    panel._emit_params()
    QTest.qWait(20)
    eng.seek(0.0)
    outs = []
    for _ in range(80):  # ~1.9 秒：涵蓋第一個音符與之後的靜音（尾巴）
        outs.append(eng._mix_block(1024))
        eng._position += 1024
    out = np.concatenate(outs)
    silent = out[int(0.5 * 44100) : int(0.95 * 44100)]  # 音符 (0~0.3s) 之後的靜音段
    check(np.all(np.isfinite(out)) and np.abs(out).max() <= 1.0, "含 Reverb 的 _mix_block 有界無 NaN")
    check(np.abs(silent).max() > 1e-4, f"音符結束後的靜音段仍有混響尾巴（峰值 {np.abs(silent).max():.4f}）")
    # reset → 預設
    panel._amount_knob.set_value(55.0)
    panel._pre_delay_knob.set_value(80.0)
    panel._type.set_type_silent("hall")
    panel._emit_params()
    panel.reset()
    QTest.qWait(20)
    check(panel.current_params() == ReverbParams() and track.reverb._params == ReverbParams(),
          "reset() → 面板與 engine 都回預設")
    check(radios[0].isChecked(), "reset() → 選回 PLATE")

    # 播到結尾的殘響緩衝：UI 端（時間顯示／播放鈕）在緩衝期間與結束後的表現。
    # 不呼叫 play()（會真的開音效裝置），改直接驅動引擎的 callback，再手動 `_on_poll()`。
    # 2026-11-03 起混音頁開著循環播放（播到結尾接回開頭，沒有這個緩衝），這裡測的是關掉循環時的路徑
    check(eng.loop, "混音頁的引擎開著循環播放")
    eng.loop = False
    panel._type.set_type_silent("hall")
    panel._amount_knob.set_value(60.0)
    QTest.qWait(20)
    eng.seek(0.0)
    blk = eng.blocksize
    outdata = np.zeros((blk, 2), np.float32)
    ws._transport.set_playing(True)
    eng._playing = True
    stopped, in_grace_checked, callbacks = False, False, 0
    while not stopped and callbacks < 5000:
        try:
            eng._callback(outdata, blk, None, None)
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ != "CallbackStop":
                raise
            stopped = True
        callbacks += 1
        if eng._tail_end_frame is not None and not in_grace_checked:
            in_grace_checked = True
            for _ in range(int(0.3 * 44100 / blk)):  # 緩衝中再播 0.3 秒：尾巴還很大聲
                eng._callback(outdata, blk, None, None)
                callbacks += 1
            check(eng.get_level_db("vocal") > -60.0,
                  f"緩衝期間人聲電平表有讀數（尾巴，{eng.get_level_db('vocal'):.1f} dB）")
            for _ in range(int(1.7 * 44100 / blk)):  # 再播到緩衝的第 2 秒
                eng._callback(outdata, blk, None, None)
                callbacks += 1
            ws._on_poll()
            check(eng.is_playing() and ws._transport._playing and "暫停" in ws._transport._play_btn.text(),
                  "殘響緩衝期間：引擎還在播放、播放鈕仍是「暫停」狀態")
            check(ws._transport._time_label.text() == "00:02 / 00:02",
                  f"緩衝期間時間顯示夾在全長：{ws._transport._time_label.text()!r}")
    check(in_grace_checked and stopped, "播到結尾進入緩衝、緩衝用完後自動停止")
    ws._on_poll()
    check(not eng.is_playing() and not ws._transport._playing and "播放" in ws._transport._play_btn.text(),
          "緩衝結束自動停止後：播放鈕回到「播放」狀態")
    check(ws._transport._time_label.text() == "00:00 / 00:02" and eng.position_seconds() == 0.0
          and all(lane._playhead_sec == 0.0 for lane in ws._lanes.values()),
          f"結束後回到開頭：時間顯示 {ws._transport._time_label.text()!r}、引擎位置 {eng.position_seconds():.2f}s")
    panel.reset()
    QTest.qWait(20)

    # 截圖：面板有內容的狀態
    panel._type.set_type_silent("hall")
    panel._amount_knob.set_value_silent(35.0)
    panel._pre_delay_knob.set_value_silent(35.0)
    panel._amount_knob.update()
    panel._pre_delay_knob.update()
    check(panel.isVisible(), "截圖前面板仍展開")
    QTest.qWait(60)
    panel.grab().save(str(OUT / "reverb_panel.png"))
    page.grab().save(str(OUT / "reverb_fullpage.png"))
    print(f"  截圖： {OUT / 'reverb_panel.png'} / reverb_fullpage.png")

    ws.shutdown()


def main() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    QTimer.singleShot(0, lambda: (run(), app.quit()))
    app.exec()
    print()
    if _fails:
        print(f"❌ {len(_fails)} 項失敗")
        for m in _fails:
            print("   -", m)
        sys.exit(1)
    print("✅ UI 測試全部通過")


if __name__ == "__main__":
    main()
