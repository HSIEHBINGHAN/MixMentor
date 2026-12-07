"""所有插件的「顯示 vs 實際聲音」同步量測（真實視窗＋真實音訊串流＋WASAPI loopback）。
在專案根目錄執行：
    python tools/meter_av_sync_test.py          (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

做法：
- 用真實的 `MixPage` → Step2 工作區，載入合成的人聲／伴奏（長母音、齒音、很短的爆音／齒音），
  走真正的 `PlaybackEngine.play()` 開預設輸出裝置播放。主音量壓到 -60dB（錶是推桿前量的，
  照常會動），喇叭幾乎沒聲音。
- 包住 `engine._callback`：每個 block 記下 PortAudio 回報的「這個 block 何時出聲」
  （outputBufferDacTime）、block 位置、當下 DSP 算出的真實數值（各軌電平、1176 GR、
  De-Esser 衰減／音量、LA-2A 衰減／輸出）＝**真值**。
- `tools/wasapi_loopback.py` 錄下 Windows 實際送到預設輸出裝置的聲音，用互相關找出每段事件
  真正出聲的時間，校正（驗證）PortAudio 的預測。
- UI 執行緒用 1ms 計時器取樣每支錶「目前顯示的值」＝**顯示**。
- 每支錶、每段事件比：起音（顯示首次達到門檻的時間 − 聲音首次達到門檻的時間）、收尾
  （GR 錶：顯示最後一次高於峰值 10% − 聲音最後一次高於 10%）、峰值保真（顯示峰值/真值峰值）。
  播放頭：顯示位置 − 當下實際聽到的位置。
  **正值＝顯示比聲音晚，負值＝顯示比聲音早。**

量到的是「數值寫進元件」的時間；之後 Qt 重畫＋螢幕合成還要再 ~1 個畫面（~16ms），這段量不到。
"""
import sys
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import numpy as np  # noqa: E402
from PySide6.QtCore import QEventLoop, Qt, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
from scipy.signal import butter, sosfilt  # noqa: E402

from ui.audio_io import LoadedAudio, _build_envelope  # noqa: E402
from ui.pages.mix_page import MixPage  # noqa: E402
from wasapi_loopback import LoopbackRecorder  # noqa: E402

SR = 44100
MASTER = 0.001  # -60 dB
# (種類, 起點秒, 長度秒)：長母音／齒音／很短的爆音（比 UI 輪詢間隔短）／很短的齒音
VOCAL_EVENTS = [
    ("vowel", 1.0, 0.25), ("sib", 3.5, 0.15), ("vowel", 6.0, 0.035), ("sib", 8.5, 0.025),
    ("vowel", 11.0, 0.25), ("sib", 13.5, 0.15), ("vowel", 16.0, 0.035), ("sib", 18.5, 0.025),
]
INST_EVENTS = [("tone", s + 1.25, 0.2) for _, s, _ in VOCAL_EVENTS]
TOTAL_SEC = 21.0

# 通過門檻（修正後的目標；修正前的基準會大幅超標）
MAX_ONSET_MS = 30.0         # 每支錶起音誤差平均的絕對值上限
MAX_ONSET_WORST_MS = 45.0   # 單一事件起音誤差絕對值上限
MAX_GR_TAIL_MS = 60.0       # GR 錶收尾拖尾平均上限（顯示比真實衰減晚放開多久）
MIN_GR_FIDELITY = 0.9       # GR 錶峰值保真下限
MAX_PLAYHEAD_MS = 30.0      # 播放頭平均誤差絕對值上限

_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def _fade(n: int, f: int) -> np.ndarray:
    env = np.ones(n)
    f = min(f, n // 2)
    if f > 0:
        ramp = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, f))
        env[:f] = ramp
        env[-f:] = ramp[::-1]
    return env


def _loaded(samples: np.ndarray, name: str) -> LoadedAudio:
    return LoadedAudio(
        path=f"C:/fake/{name}", filename=name, sample_rate=SR, channels=2,
        duration_sec=len(samples) / SR, envelope=_build_envelope(samples, 400), samples=samples,
    )


def make_tracks() -> tuple[LoadedAudio, LoadedAudio]:
    rng = np.random.default_rng(5)
    n = int(TOTAL_SEC * SR)
    vocal = 0.0002 * rng.standard_normal(n)
    hp = butter(2, 2000, btype="high", fs=SR, output="sos")
    pk = butter(2, [5500, 9000], btype="band", fs=SR, output="sos")
    for kind, start, dur in VOCAL_EVENTS:
        a, b = int(start * SR), int((start + dur) * SR)
        t = np.arange(b - a) / SR
        if kind == "vowel":
            sig = sum(np.sin(2 * np.pi * 220 * k * t) / k for k in range(1, 7))
            sig *= 0.7 / np.abs(sig).max()  # ≈ -3 dBFS：1176／LA-2A 都會明顯壓
        else:
            raw = rng.standard_normal(b - a)
            sig = sosfilt(hp, raw) + 1.4 * sosfilt(pk, raw)
            sig *= 0.42 / np.abs(sig).max()
        vocal[a:b] += sig * _fade(b - a, int(0.003 * SR))
    inst = np.zeros(n)
    for _, start, dur in INST_EVENTS:
        a, b = int(start * SR), int((start + dur) * SR)
        t = np.arange(b - a) / SR
        inst[a:b] = 0.5 * np.sin(2 * np.pi * 1000 * t) * _fade(b - a, int(0.003 * SR))
    v = np.stack([vocal, vocal], axis=1).astype(np.float32)
    i = np.stack([inst, inst], axis=1).astype(np.float32)
    return _loaded(i, "inst.wav"), _loaded(v, "vox.wav")


# 每支錶：(名稱, 取樣函式, 真值欄位, 種類, 套用的事件)
METERS = [
    ("混音摘要｜人聲電平", lambda ws: ws._summary._meters["vocal"]._display_db, "lv_v", "level", "vocal"),
    ("混音摘要｜伴奏電平", lambda ws: ws._summary._meters["instrumental"]._display_db, "lv_i", "level", "inst"),
    ("1176｜GR 指針", lambda ws: ws._compressor_panel._meter._display_db, "comp", "gr", "vocal"),
    ("De-Esser｜衰減", lambda ws: ws._deesser_panel._reduction_meter._display, "ds_r", "gr", "vocal"),
    ("De-Esser｜音量", lambda ws: ws._deesser_panel._level_meter._display, "ds_l", "level", "vocal"),
    ("LA-2A｜增益衰減", lambda ws: ws._la2a_panel._reduction_meter._display, "la_r", "gr", "vocal"),
    ("LA-2A｜輸出電平", lambda ws: ws._la2a_panel._level_meter._display, "la_l", "level", "vocal"),
]


def run(page: MixPage) -> dict:
    ws = page._workspace
    eng = ws._engine
    eng.master_volume = MASTER
    # 播到結尾自動停止才結束量測：混音頁的引擎 2026-11-03 起開著循環播放，不關掉會一直播、測試卡住
    eng.loop = False
    tr = eng._tracks["vocal"]
    rows: list[dict] = []
    orig_cb = eng._callback

    def wrapped(outdata, frames, time_info, status):  # noqa: ANN001
        t_cb = time.perf_counter()
        start = eng._position
        try:
            orig_cb(outdata, frames, time_info, status)
        finally:
            rows.append(dict(
                t_cb=t_cb, cur=time_info.currentTime, dac=time_info.outputBufferDacTime,
                start=start, frames=frames, out=outdata[:, 0].copy(),
                under=bool(status.output_underflow),
                lv_v=eng._levels.get("vocal", -60.0), lv_i=eng._levels.get("instrumental", -60.0),
                comp=tr.compressor.gain_reduction_db() if tr.compressor else 0.0,
                ds_r=tr.deesser.gain_reduction_db() if tr.deesser else 0.0,
                ds_l=tr.deesser.output_level_db() if tr.deesser else -60.0,
                la_r=tr.la2a.gain_reduction_db() if tr.la2a else 0.0,
                la_l=tr.la2a.output_level_db() if tr.la2a else -60.0,
            ))

    eng._callback = wrapped  # play() 用 self._callback 開 stream，拿到的是包裝過的

    shown: list[tuple[float, list[float], float | None]] = []
    getters = [m[1] for m in METERS]

    def sample() -> None:
        shown.append((time.perf_counter(), [float(g(ws)) for g in getters], ws._lanes["vocal"]._playhead_sec))

    sampler = QTimer()
    sampler.setTimerType(Qt.TimerType.PreciseTimer)
    sampler.setInterval(1)
    sampler.timeout.connect(sample)

    rec = LoopbackRecorder()
    rec.start()
    eng.seek(0.0)
    sampler.start()
    ws._on_play_toggle(True)

    # 不能用 QTest.qWait() 迴圈等（等待時不放 GIL，會餓死 audio callback）；QEventLoop 跟實機一樣
    loop = QEventLoop()
    done_at = [None]

    def watchdog() -> None:
        stream = eng._stream
        active = stream is not None and stream.active
        if not eng.is_playing() and not active:
            if done_at[0] is None:
                done_at[0] = time.perf_counter()
            elif time.perf_counter() - done_at[0] > 0.8:
                loop.quit()

    wd = QTimer()
    wd.setInterval(50)
    wd.timeout.connect(watchdog)
    wd.start()
    loop.exec()
    wd.stop()
    sampler.stop()
    rec.stop()
    ws._on_play_toggle(False)
    eng._callback = orig_cb
    return dict(rows=rows, shown=shown, rec=rec, latency=getattr(eng, "_stream_latency", None))


def analyze(res: dict) -> None:
    rows = res["rows"]
    shown = res["shown"]
    rec: LoopbackRecorder = res["rec"]
    dump = __import__("os").environ.get("AVSYNC_DUMP")
    if dump:  # 除錯用：原始資料存起來離線分析
        x, xt = rec.signal()
        np.savez(dump, x=x, xt=xt, fs=rec.sample_rate,
                 rendered=np.concatenate([r["out"] for r in rows]),
                 t_cb=[r["t_cb"] for r in rows], cur=[r["cur"] for r in rows], dac=[r["dac"] for r in rows],
                 start=[r["start"] for r in rows], frames=[r["frames"] for r in rows])
    blk_t = np.array([r["t_cb"] + (r["dac"] - r["cur"]) for r in rows])  # PortAudio 預測：block 出聲時間
    starts = np.array([r["start"] for r in rows])
    frames = np.array([r["frames"] for r in rows])
    lead = np.array([(r["dac"] - r["cur"]) * 1000 for r in rows])
    unders = sum(r["under"] for r in rows)
    print(f"\n  blocks={len(rows)}  blocksize={frames[0]}  callback→出聲（PortAudio 預測）平均 {lead.mean():.1f}ms"
          f"（{lead.min():.0f}~{lead.max():.0f}）  underflow={unders}")

    def pred_time(pos_frame: float) -> float:
        i = int(np.searchsorted(starts, pos_frame, side="right") - 1)
        i = max(0, min(i, len(starts) - 1))
        return blk_t[i] + (pos_frame - starts[i]) / SR

    # ── loopback：每段事件實際出聲的時間 vs 預測 ──
    # 兩邊用同一種方法找「能量從無到有」的起點：callback 算出的聲音（每個 sample 標上預測的
    # 出聲時間）vs loopback 錄到的聲音（QPC 時間），偵測方法的偏差兩邊一樣、相減就抵消。
    # （不用互相關：母音／純音是週期訊號，互相關會有一排幾乎一樣高的峰，容易對錯週期。）
    corr = []
    x, xt = rec.signal()
    if len(x):
        rendered = np.concatenate([r["out"] for r in rows]).astype(np.float64)
        rt = np.concatenate([blk_t[i] + np.arange(frames[i]) / SR for i in range(len(rows))])

        def onset(sig, times, rate, t0, t1):
            lo, hi = np.searchsorted(times, t0), np.searchsorted(times, t1)
            seg = sig[lo:hi]
            if len(seg) < rate * 0.05:
                return None
            win = max(1, int(0.004 * rate))
            env = np.sqrt(np.convolve(seg ** 2, np.ones(win) / win, mode="same"))
            if env.max() <= 0:
                return None
            k = np.flatnonzero(env >= 0.25 * env.max())
            return times[lo + k[0]] if len(k) else None

        for _, s, d in VOCAL_EVENTS + INST_EVENTS:
            p = pred_time(int(s * SR))
            t_r = onset(rendered, rt, SR, p - 0.15, p + 0.15)
            t_x = onset(x, xt, rec.sample_rate, p - 0.15, p + 0.15)
            if t_r is not None and t_x is not None:
                corr.append((t_x - t_r) * 1000)
    if corr:
        c = np.array(corr)
        print(f"  loopback 實測 − PortAudio 預測：平均 {c.mean():+.1f}ms（{c.min():+.1f}~{c.max():+.1f}，n={len(c)}）"
              f"→ 錶的「聲音時間」用預測值＋{np.median(c):+.1f}ms 校正")
        aud_t = blk_t + np.median(c) / 1000.0
        check(len(c) >= 12 and np.abs(c - np.median(c)).max() < 10.0,
              f"loopback 實測跟 PortAudio 預測一致（{len(c)} 段事件，每段都在中位數 ±10ms 內）")
    else:
        print("  （loopback 沒錄到資料，改用 PortAudio 預測）")
        aud_t = blk_t
    actual_lat = (aud_t - np.array([r["t_cb"] for r in rows])) * 1000
    print(f"  ⇒ 實際輸出延遲（callback 算好 → 聲音送出）平均 {actual_lat.mean():.0f}ms")

    st = np.array([s[0] for s in shown])
    vals = np.array([s[1] for s in shown])

    def events_for(which: str):
        return VOCAL_EVENTS if which == "vocal" else INST_EVENTS

    summary = {}
    print(f"\n  {'錶':<16} {'起音誤差 平均(最小~最大)':<26} {'GR收尾拖尾':<12} {'峰值保真':<8} 事件數")
    for mi, (name, _, key, kind, which) in enumerate(METERS):
        truth = np.array([r[key] for r in rows])
        onsets, tails, fids = [], [], []
        carried = 0  # 真值在窗口一開始就已經超過門檻（接續上一個事件，窗口裡沒有起音）的事件數
        for _, s, d in events_for(which):
            w_tail = 1.4 if kind == "gr" else 0.3
            sel = np.flatnonzero((starts >= (s - 0.1) * SR) & (starts <= (s + d + w_tail) * SR))
            if len(sel) == 0:
                continue
            tv, tt = truth[sel], aud_t[sel]
            p = tv.max()
            if kind == "gr" and p < 0.5:
                continue
            if kind == "level" and p < -50:
                continue
            dsel = (st >= tt[0] - 0.45) & (st <= tt[-1] + 0.45)
            dv, dt = vals[dsel, mi], st[dsel]
            if len(dv) == 0:
                continue
            thr_on = 0.5 * p if kind == "gr" else p - 6.0
            i_t = np.flatnonzero(tv >= thr_on)
            i_d = np.flatnonzero(dv >= thr_on)
            if len(i_t) == 0:
                continue
            if len(i_d) == 0:
                onsets.append(np.nan)
                continue
            if i_t[0] == 0:
                # 2026-12-01：LA-2A 的放開很慢（拖尾最長幾秒），上一個事件的衰減還沒降到這個事件的門檻以下，真值在窗口
                # 一開始就超過門檻 → 窗口裡沒有起音，以前會量成「錶早了 450ms」（＝窗口往前多看的 0.45 秒）的假數字。
                # 這種事件不算起音誤差（峰值保真、收尾照算）。
                carried += 1
            else:
                onsets.append((dt[i_d[0]] - tt[i_t[0]]) * 1000)
            if kind == "gr":
                fids.append(dv.max() / p)
                thr_off = 0.1 * p
                j_t = np.flatnonzero(tv >= thr_off)
                j_d = np.flatnonzero(dv >= thr_off)
                last_t = tt[j_t[-1]] + frames[sel][j_t[-1]] / SR
                if j_t[-1] < len(tv) - 1 and len(j_d):  # 真值在窗口內有收尾才算
                    tails.append((dt[j_d[-1]] - last_t) * 1000)
        on = np.array(onsets, dtype=float)
        missed = int(np.isnan(on).sum())
        on_ok = on[~np.isnan(on)]
        summary[name] = (on_ok, tails, fids, missed)
        on_txt = f"{on_ok.mean():+6.0f}ms ({on_ok.min():+.0f}~{on_ok.max():+.0f})" if len(on_ok) else "—"
        tail_txt = f"{np.mean(tails):+6.0f}ms" if tails else "—"
        fid_txt = f"{min(fids):.2f}" if fids else "—"
        miss_txt = f"（漏掉 {missed}）" if missed else ""
        carry_txt = f"（另 {carried} 個接續上一個事件、沒有起音）" if carried else ""
        print(f"  {name:<16} {on_txt:<26} {tail_txt:<12} {fid_txt:<8} {len(on)}{miss_txt}{carry_txt}")

    # ── 播放頭 ──
    ph = np.array([np.nan if s[2] is None else s[2] for s in shown])
    keep = (~np.isnan(ph)) & (st > aud_t[0] + 0.5) & (st < aud_t[-1] - 0.5)
    errs = []
    for t, p in zip(st[keep], ph[keep]):
        i = int(np.searchsorted(aud_t, t, side="right") - 1)
        if 0 <= i < len(aud_t) - 1:
            heard = (starts[i] + (t - aud_t[i]) * SR) / SR
            errs.append((p - heard) * 1000)
    e = np.array(errs)
    if len(e):
        print(f"\n  播放頭（顯示位置 − 實際聽到的位置）：平均 {e.mean():+.0f}ms，"
              f"95% 落在 {np.percentile(e, 2.5):+.0f}~{np.percentile(e, 97.5):+.0f}ms（正值＝顯示超前聲音）")

    print()
    check(unders == 0, f"播放期間沒有 underflow（爆音／斷音）：{unders}")
    for name, (on_ok, tails, fids, missed) in summary.items():
        if len(on_ok):
            check(abs(on_ok.mean()) <= MAX_ONSET_MS and np.abs(on_ok).max() <= MAX_ONSET_WORST_MS and not missed,
                  f"{name}：起音跟聲音同步（平均 {on_ok.mean():+.0f}ms，最差 {np.abs(on_ok).max():.0f}ms"
                  f"{'，漏掉 ' + str(missed) + ' 段' if missed else ''}）")
        if tails:
            check(np.mean(tails) <= MAX_GR_TAIL_MS, f"{name}：衰減放開時錶跟著放開（拖尾平均 {np.mean(tails):+.0f}ms）")
        if fids:
            check(min(fids) >= MIN_GR_FIDELITY, f"{name}：短促事件的峰值沒被漏掉（保真 {min(fids):.2f}）")
    if len(e):
        check(abs(e.mean()) <= MAX_PLAYHEAD_MS, f"播放頭跟聲音同步（平均 {e.mean():+.0f}ms）")


def main() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    result: dict = {}

    def go() -> None:
        page = MixPage()
        page.resize(1460, 960)
        inst, vox = make_tracks()
        page._audio = {"instrumental": inst, "vocal": vox}
        page._on_start_mixing()
        page.show()
        QTest.qWaitForWindowExposed(page)
        QTest.mouseClick(page._stage_tabs._panel_btns["deesser"], Qt.MouseButton.LeftButton)
        result.update(run(page))
        page._workspace.shutdown()
        page.close()
        app.quit()

    QTimer.singleShot(0, go)
    app.exec()
    analyze(result)
    print()
    if _fails:
        print(f"❌ {len(_fails)} 項未通過")
        for m in _fails:
            print("   -", m)
        sys.exit(1)
    print("✅ 全部通過")


if __name__ == "__main__":
    main()
