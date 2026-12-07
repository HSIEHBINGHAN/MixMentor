"""De-Esser「衰減」錶的顯示延遲量測：真實視窗 + 真實 Qt 計時器。在專案根目錄執行：
    python tools/deesser_meter_latency_test.py            (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

不開音效裝置：另開一條執行緒照真實時間（每 `blocksize/sr` 秒一次）呼叫 `engine._callback()`，
扮演 audio callback；每個 block 處理完立刻記下 De-Esser 實際算出的衰減量＝**真值時間序列**。
同時主執行緒用 1ms 的 `QTimer` 取樣 UI 上「衰減」錶的顯示值＝**顯示時間序列**。兩條序列對
同一段齒音比較：

  * 起音延遲 = 顯示值首次達到真值峰值 50% 的時間 − 真值首次達到 50% 的時間
  * 收尾拖尾 = 顯示值最後一次還高於真值峰值 10% 的時間 − 真值最後一次高於 10% 的時間
  * 峰值保真 = 顯示值的峰值 / 真值的峰值（短齒音在輪詢之間被漏掉就會 < 1）

「真值」是 callback 算好的當下，所以量到的是 **callback → 螢幕** 這一段（輪詢間隔、計時器
精度、顯示緩降）。這裡沒有開音效裝置，引擎的輸出延遲是 0（block 一算好就算「已出聲」）；
音訊裝置那段延遲的補償（錶延後到聲音真的出來才顯示）用 `tools/meter_av_sync_test.py` 量
（真實音訊串流＋WASAPI loopback，涵蓋所有插件的錶）。
"""
import sys
import threading
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
from PySide6.QtCore import QEventLoop, QPoint, Qt, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
from scipy.signal import butter, sosfilt  # noqa: E402

from ui.audio_io import LoadedAudio, _build_envelope  # noqa: E402
from ui.pages.mix_page import MixPage  # noqa: E402
from ui.playback_engine import METER_DEESS_GR, METER_DEESS_LEVEL, _AudibleBlock  # noqa: E402

SR = 44100
BLK = 512
BURSTS = [  # (起點秒, 長度秒)：長短混雜、起點對輪詢相位互質，避免剛好都落在同一個相位
    (0.50, 0.080), (1.23, 0.150), (1.97, 0.100), (2.71, 0.200), (3.44, 0.060),
    (4.18, 0.120), (4.92, 0.090), (5.65, 0.170), (6.39, 0.070), (7.13, 0.140),
    # 短促的塞擦音／爆破音（「ㄘ」「ㄑ」「t」）：比兩次輪詢的間隔還短，只讀最後一個 block
    # 的舊做法會整個漏掉或只看到一小截
    (7.90, 0.025), (8.37, 0.020), (8.83, 0.030), (9.29, 0.015),
]
TOTAL_SEC = 10.0

# 門檻（Windows 11 / 512 buffer 實測：舊版 起音 34ms／收尾拖尾 176ms；修好後 6ms／20ms）
MAX_ONSET_MS = 20.0       # 起音延遲平均上限
MAX_TAIL_MS = 40.0        # 收尾拖尾平均上限
MIN_PEAK_FIDELITY = 0.97  # 每一段齒音的峰值保真下限（顯示峰值 / 真值峰值；舊做法最差 ~0.91）

_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def make_vocal() -> LoadedAudio:
    """母音底 + 長短不一的齒音噪音（4.5~12k 偏多，會讓偵測器給出明顯的衰減）。"""
    rng = np.random.default_rng(3)
    n = int(TOTAL_SEC * SR)
    t = np.arange(n) / SR
    voiced = (0.22 * np.sin(2 * np.pi * 300 * t) + 0.15 * np.sin(2 * np.pi * 700 * t)
              + 0.08 * np.sin(2 * np.pi * 1500 * t) + 0.03 * np.sin(2 * np.pi * 2800 * t))
    hp = butter(2, 2000, btype="high", fs=SR, output="sos")
    pk = butter(2, [5500, 9000], btype="band", fs=SR, output="sos")
    sib = np.zeros(n)
    duck = np.ones(n)
    for start, dur in BURSTS:
        a, b = int(start * SR), int((start + dur) * SR)
        raw = rng.standard_normal(b - a)
        fr = sosfilt(hp, raw) + 1.4 * sosfilt(pk, raw)
        fr *= 0.42 / (np.abs(fr).max() + 1e-9)
        f = min(400, (b - a) // 4)
        env = np.ones(b - a)
        env[:f] = np.linspace(0, 1, f)
        env[-f:] = np.linspace(1, 0, f)
        sib[a:b] = fr * env
        duck[a:b] = 0.6
    mono = (voiced * duck + sib + 0.0016 * rng.standard_normal(n)).astype(np.float32)
    samples = np.stack([mono, mono], axis=1)
    return LoadedAudio(
        path="C:/fake/vox.wav", filename="vox.wav", sample_rate=SR, channels=2,
        duration_sec=TOTAL_SEC, envelope=_build_envelope(samples, 400), samples=samples,
    )


def make_backing() -> LoadedAudio:
    n = int(TOTAL_SEC * SR)
    samples = np.zeros((n, 2), np.float32)
    return LoadedAudio(
        path="C:/fake/inst.wav", filename="inst.wav", sample_rate=SR, channels=2,
        duration_sec=TOTAL_SEC, envelope=_build_envelope(samples, 400), samples=samples,
    )


def first_at_or_above(series, t_from, t_to, thr):
    for t, v in series:
        if t_from <= t <= t_to and v >= thr:
            return t
    return None


def last_at_or_above(series, t_from, t_to, thr):
    hit = None
    for t, v in series:
        if t_from <= t <= t_to and v >= thr:
            hit = t
    return hit


def run() -> None:
    page = MixPage()
    page.resize(1460, 960)
    page._audio = {"instrumental": make_backing(), "vocal": make_vocal()}
    page._on_start_mixing()
    page.show()
    QTest.qWait(80)
    QTest.mouseClick(page._stage_tabs._panel_btns["deesser"], Qt.MouseButton.LeftButton)
    QTest.qWait(60)

    ws = page._workspace
    eng = ws._engine
    panel = ws._deesser_panel
    check(panel.isVisible(), "De-Esser 面板已展開")
    eng.blocksize = BLK
    meter = panel._reduction_meter

    # (callback 處理完的牆上時間, 這個 block 的音訊起點秒, 當下 block 的真實衰減 dB)
    truth: list[tuple[float, float, float]] = []
    shown: list[tuple[float, float]] = []    # (取樣時間, UI 衰減錶顯示值 dB)
    stop_flag = threading.Event()
    max_behind = [0.0]  # callback 執行緒落後真實時間的最大值（太大代表這台機器跑不動測試）

    def audio_thread() -> None:
        outdata = np.zeros((BLK, 2), np.float32)
        deesser = eng._tracks["vocal"].deesser
        period = BLK / SR
        t0 = time.perf_counter()
        k = 0
        while not stop_flag.is_set():
            target = t0 + k * period
            while time.perf_counter() < target:
                time.sleep(0.0005)
            pos_sec = eng._position / SR
            try:
                eng._callback(outdata, BLK, None, None)
            except Exception as exc:  # noqa: BLE001 - CallbackStop＝播完
                if type(exc).__name__ != "CallbackStop":
                    raise
                break
            now = time.perf_counter()
            max_behind[0] = max(max_behind[0], now - target)
            truth.append((now, pos_sec, deesser.gain_reduction_db()))
            k += 1
        stop_flag.set()

    sampler = QTimer()
    sampler.setTimerType(Qt.TimerType.PreciseTimer)
    sampler.setInterval(1)
    sampler.timeout.connect(lambda: shown.append((time.perf_counter(), meter._display)))

    # 這個測試照真實時間跑 callback、跑到全曲結尾（CallbackStop）才停：混音頁的引擎 2026-11-03 起開著循環播放，
    # 不關掉的話永遠播不完、測試卡住
    eng.loop = False
    eng.seek(0.0)
    eng._playing = True
    ws._transport.set_playing(True)
    ws._start_polling()
    sampler.start()
    th = threading.Thread(target=audio_thread, daemon=True)
    th.start()
    # 不能用 `QTest.qWait()` 迴圈等：它在等待期間不放掉 GIL，會把模擬 callback 的執行緒
    # 餓死（真實 App 跑在 `app.exec()` 裡，等事件時會放掉 GIL）。用 QEventLoop 才跟實機一致。
    loop = QEventLoop()
    watchdog = QTimer()
    watchdog.setInterval(20)
    watchdog.timeout.connect(lambda: loop.quit() if stop_flag.is_set() else None)
    watchdog.start()
    loop.exec()
    watchdog.stop()
    th.join(timeout=2.0)
    QTest.qWait(150)
    sampler.stop()
    eng._playing = False
    ws.shutdown()

    peak_all = max(v for _, _, v in truth)
    check(peak_all > 2.0, f"測試訊號讓 De-Esser 真的在壓（真值峰值 {peak_all:.1f} dB）")
    check(max_behind[0] < 0.030, f"callback 執行緒沒有落後真實時間（最大 {max_behind[0] * 1000:.0f}ms）")

    onsets, tails, fidelity, missed = [], [], [], []
    print(f"\n  {'齒音':>10} {'真值峰':>7} {'顯示峰':>7} {'起音延遲':>9} {'收尾拖尾':>9}")
    for start, dur in BURSTS:
        # 窗口用「音訊位置」找出對應的 callback，再換成牆上時間：callback 偶爾落後真實時間
        # 時，窗口跟著齒音走，不會對錯段。
        # 收尾窗口 0.30s：真實衰減放開後 ~130ms 就低於峰值 10%；再長會吃到下一段齒音的起音
        tw = [(t, v) for t, pos, v in truth if start - 0.02 <= pos <= start + dur + 0.30]
        if not tw:
            continue
        w0, w1 = tw[0][0], tw[-1][0] + 0.06  # 顯示可以比最後一個 block 晚一點收尾
        dw = [(t, v) for t, v in shown if w0 <= t <= w1]
        p = max(v for _, v in tw)
        if p < 0.5 or not dw:
            print(f"  {start:>6.2f}s/{dur * 1000:>3.0f}ms {p:>6.1f}dB  （真值本身就沒有衰減，略過）")
            continue
        dp = max(v for _, v in dw)
        fidelity.append(dp / p)
        t_on = first_at_or_above(tw, w0, w1, 0.5 * p)
        d_on = first_at_or_above(dw, w0, w1, 0.5 * p)
        t_off = last_at_or_above(tw, w0, w1, 0.1 * p)
        d_off = last_at_or_above(dw, w0, w1, 0.1 * p)
        if d_on is None or d_off is None:
            missed.append(f"{start:.2f}s/{dur * 1000:.0f}ms")
            print(f"  {start:>6.2f}s/{dur * 1000:>3.0f}ms {p:>6.1f}dB {dp:>6.1f}dB  （顯示沒有跟上，漏掉）")
            continue
        onset_ms = (d_on - t_on) * 1000.0
        tail_ms = (d_off - t_off) * 1000.0
        onsets.append(onset_ms)
        tails.append(tail_ms)
        print(f"  {start:>6.2f}s/{dur * 1000:>3.0f}ms {p:>6.1f}dB {dp:>6.1f}dB {onset_ms:>7.0f}ms {tail_ms:>7.0f}ms")

    check(len(onsets) + len(missed) >= 12, f"至少 12 段齒音量到有效數字（{len(onsets) + len(missed)}）")
    check(not missed, f"沒有任何一段齒音被顯示漏掉{'' if not missed else '：' + '、'.join(missed)}")
    if onsets:
        m_on, m_tail = float(np.mean(onsets)), float(np.mean(tails))
        print(f"\n  平均：起音延遲 {m_on:.0f}ms（最差 {max(onsets):.0f}ms）／收尾拖尾 {m_tail:.0f}ms"
              f"（最差 {max(tails):.0f}ms）／峰值保真 最差 {min(fidelity):.2f}")
        check(m_on <= MAX_ONSET_MS, f"起音延遲平均 {m_on:.0f}ms ≤ {MAX_ONSET_MS:.0f}ms")
        check(m_tail <= MAX_TAIL_MS, f"收尾拖尾平均 {m_tail:.0f}ms ≤ {MAX_TAIL_MS:.0f}ms")
    if fidelity:
        check(min(fidelity) >= MIN_PEAK_FIDELITY,
              f"每段齒音的峰值保真 ≥ {MIN_PEAK_FIDELITY:.2f}（最差 {min(fidelity):.2f}）")

    # ── 沒有新 block 的輪詢：(1) 還在容許時間內＝什麼都不做；(2) 太久沒資料（人聲靜音／播過
    #    人聲範圍，block 沒進 De-Esser）＝錶要自己落下，不能永遠掛著最後一個衰減值 ──
    # ── 版面穩定：下方讀數文字寬度會變（"0.0 dB"→"-23.4 dB"），meter 不可以跟著左右位移 ──
    print("\n  -- 讀數文字變化時 meter 的位置 --")
    xs = set()
    heights = set()
    for red, lvl in [(0.0, -60.0), (0.0, -6.6), (1.2, -23.4), (5.7, -6.6), (10.4, -0.3), (12.0, -59.9)]:
        panel.reset_meters()
        panel.update_meters(red, lvl)
        QTest.qWait(20)
        xs.add((panel._level_meter.mapTo(panel, QPoint(0, 0)).x(),
                panel._reduction_meter.mapTo(panel, QPoint(0, 0)).x()))
        heights.add((panel._level_meter.height(), panel._reduction_meter.height()))
        for label in (panel._level_value, panel._reduction_value):
            if label.fontMetrics().horizontalAdvance(label.text()) > label.width():
                xs.add(("文字被裁", label.text()))
    check(len(xs) == 1, f"讀數文字從 '0.0 dB' 變到 '-59.9 dB'，兩支 meter 的 x 座標都不動（{sorted(map(str, xs))}）")
    check(len(heights) == 1, f"meter 高度也不隨讀數變（{sorted(heights)}）")

    print("\n  -- 沒有新 block 的輪詢 --")
    # 造一個「現在正在出聲」、衰減 6dB 的 block（引擎的「已出聲」時間軸，見 playback_engine.py）
    eng._reset_audible()
    eng._block_seq += 1
    eng._audible.append(_AudibleBlock(
        eng._block_seq, time.perf_counter(), 0, BLK, eng._seek_gen,
        {(METER_DEESS_GR, "vocal"): 6.0, (METER_DEESS_LEVEL, "vocal"): -10.0},
    ))
    panel.reset_meters()
    ws._on_meter_tick()                    # 拿到這個 block
    shown_before = meter._display
    ws._on_meter_tick()                    # 下一個 block 還沒來、這個 block 還在出聲
    check(shown_before > 5.0 and meter._display == shown_before,
          f"還在出聲的 block 沒有新的接上 → 錶維持住、不閃（{meter._display:.1f} dB）")
    QTest.qWait(120)                       # 這個 block 早就播完了，後面也沒有 block（人聲靜音／播完）
    ws._on_meter_tick()
    check(meter._display < shown_before - 2.0,
          f"沒有任何 block 在出聲 → 錶自己落下（{shown_before:.1f} → {meter._display:.1f} dB）")
    eng._reset_audible()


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
    print("✅ 全部通過")


if __name__ == "__main__":
    main()
