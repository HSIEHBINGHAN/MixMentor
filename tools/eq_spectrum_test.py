"""EQ 曲線圖的即時頻譜（2026-10-28，V1.6.0）測試。在專案根目錄執行：
    python tools/eq_spectrum_test.py     (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

A. 分析／分接頭／引擎（不需要 Qt、不需要音效裝置；直接呼叫 `_callback()`）
  1. FFT 長度跟取樣率、顯示點範圍
  2. 校準：剛好落在一格上的滿刻度正弦＝0dB、振幅減半＝-6.02dB、峰值在正弦的頻率、白雜訊斜率＝補償的 +4.5dB/八度、
     奈奎斯特以上不畫
  3. 分接頭（環狀緩衝）：繞圈後讀回來逐樣本正確、左右平均成 mono、還沒寫到／已經被蓋掉 → None、clear()
  4. 彈道：第一格直接到位、上升（50ms）、下降每秒 20dB、沒資料一直降到底 → None；
     暫停的落下：0.5 秒內平滑降到底部（中途一直往下、起步／落地慢、本來在底部以下的不動、時間到 → None）、
     落下中又有資料 → 接著現在的高度走一般彈道；±1/3 八度平滑讓人聲頻譜不再一根一根尖刺（範例人聲量）
  5. 引擎：分接頭內容＝EQ 處理後（逐樣本跟獨立處理一樣）、在音量推桿之前、跟著處理順序（EQ 排在修飾EQ 後面）、
     錶數值＝寫完時的累計樣本數、EQ 沒跑（靜音／移除）→ 沒有這一欄、開始／停止清掉舊聲音、離線引擎沒有分接頭
  6. **跟聲音同步**：輸出延遲 0.25 秒時，頻譜是「現在聽到的」那段（300Hz），不是已經算好、還沒出聲的那段（3kHz）
  7. 效能：callback 裡寫分接頭、UI 分析一次
B. 真實視窗（範例音檔、1060×720）
  1. 載入就有兩個分接頭；播放時打開的 EQ 面板有頻譜（螢幕上看得到）、收合的不分析
  2. EQ 提升在頻譜上看得到：Band 4 拖到 1kHz +12dB → 1kHz 附近高 ~12dB、10kHz 不變
  3. 旁通時照常畫（曲線變淡、頻譜不變淡）；切到修飾EQ 分頁 → 刪減EQ 的清掉、修飾EQ 的出現
  4. 人聲停了（靜音）→ 慢慢降下來然後消失；暫停 → 0.5 秒內慢慢落下再消失（中途又播 → 接著畫）；收合 → 立刻消失
  5. 重畫成本（60fps）：曲線圖重畫、每格分析
截圖存到 %TEMP%\\mixmentor_eq_spectrum。
"""
import math
import sys
import tempfile
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from ui.effects import ModifyEQ, ModifyEQParams, SurgicalEQ, SurgicalEQParams  # noqa: E402
from ui.playback_engine import METER_SPECTRUM, PlaybackEngine  # noqa: E402
from ui.spectrum import (  # noqa: E402
    SPECTRUM_ATTACK_SEC,
    SPECTRUM_BOTTOM_DB,
    SPECTRUM_FALL_DB_PER_S,
    SPECTRUM_RELEASE_SEC,
    SPECTRUM_TILT_DB_PER_OCT,
    SPECTRUM_TOP_DB,
    SpectrumAnalyzer,
    SpectrumBallistics,
    SpectrumTap,
    spectrum_fft_size,
    spectrum_freqs,
)

SHOTS = Path(tempfile.gettempdir()) / "mixmentor_eq_spectrum"
SR = 44100
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def run_blocks(eng: PlaybackEngine, count: int) -> None:
    out = np.zeros((eng.blocksize, 2), np.float32)
    for _ in range(count):
        eng._callback(out, eng.blocksize, None, None)


def band_db(an: SpectrumAnalyzer, db: np.ndarray, lo: float, hi: float) -> float:
    m = (an.freqs >= lo) & (an.freqs <= hi)
    return float(np.max(db[m]))


# ═══════════════════════════════════════════════════════════════════════
def part_a() -> None:
    print("\n══ A. 分析／分接頭／引擎 ══")

    print("\n[A1] FFT 長度、顯示點")
    sizes = {sr: spectrum_fft_size(sr) for sr in (44100, 48000, 88200, 96000, 192000)}
    check(sizes == {44100: 4096, 48000: 4096, 88200: 8192, 96000: 8192, 192000: 16384}, f"FFT 長度 {sizes}（~93ms）")
    f = spectrum_freqs()
    ratio = f[1:] / f[:-1]
    check(abs(f[0] - 20) < 1e-9 and abs(f[-1] - 20000) < 1e-6 and np.allclose(ratio, ratio[0]),
          f"{f.shape[0]} 點，20Hz～20kHz 對數等距（每點 {12 * math.log2(ratio[0]):.2f} 半音）")

    print("\n[A2] 校準")
    an = SpectrumAnalyzer(SR)
    n = an.fft_size
    t = np.arange(n) / SR
    bin2 = 2 * SR / n  # ±1/3 八度平滑時，這附近範圍裡不到 2 個 FFT 格子＝直接內插
    db = an.analyze(np.sin(2 * np.pi * bin2 * t)) - an._tilt
    near = (an.freqs > bin2 / 2 ** (1 / 12)) & (an.freqs < bin2 * 2 ** (1 / 12))
    check(bool(np.all(an._interp[near])) and -0.5 < float(np.max(db[near])) <= 0.01,
          f"滿刻度正弦剛好在一格上（{bin2:.2f}Hz，低頻內插區）→ 去掉斜率補償＝{float(np.max(db[near])):+.2f} dB")
    for fr in (150.0, 440.0, 1000.0, 3000.0, 9000.0, 15000.0):
        a = an.analyze(0.5 * np.sin(2 * np.pi * fr * t))
        b = an.analyze(0.25 * np.sin(2 * np.pi * fr * t))
        peak = an.freqs[int(np.argmax(a - an._tilt))]
        i = int(np.argmax(a))
        check(abs(math.log2(peak / fr)) <= 1 / 48 + 1e-9 and abs((a[i] - b[i]) - 20 * math.log10(2)) < 0.01,
              f"{fr:g}Hz 正弦：峰值畫在 {peak:.0f}Hz（差 {12 * math.log2(peak / fr):+.2f} 半音，≤ 半個顯示點）、"
              f"振幅減半低 {a[i] - b[i]:.2f} dB")
    rng = np.random.default_rng(1)
    noise = rng.standard_normal(SR * 20) * 0.1
    powers = [10 ** (an.analyze(noise[s:s + n]) / 10) for s in range(0, noise.shape[0] - n, n // 2)]
    mean_db = 10 * np.log10(np.mean(powers, axis=0))
    m = (an.freqs >= 200) & (an.freqs <= 10000)
    slope = np.polyfit(np.log2(an.freqs[m]), mean_db[m], 1)[0]
    check(abs(slope - SPECTRUM_TILT_DB_PER_OCT) < 0.15, f"白雜訊（每格功率一樣）→ 斜率 {slope:.2f} dB/八度＝補償的 +{SPECTRUM_TILT_DB_PER_OCT}")
    an32 = SpectrumAnalyzer(32000)
    db32 = an32.analyze(rng.standard_normal(an32.fft_size))
    check(np.all(db32[an32.freqs >= 16000] < SPECTRUM_BOTTOM_DB) and np.all(db32[an32.freqs < 15000] > SPECTRUM_BOTTOM_DB),
          "32kHz 取樣率：16kHz（奈奎斯特）以上不畫")
    check(np.all(np.isfinite(an.analyze(np.zeros(n)))) and np.all(np.isfinite(an.analyze(np.zeros(100)))),
          "全靜音／比 FFT 短的輸入：沒有 NaN／-inf")

    print("\n[A3] 分接頭（環狀緩衝）")
    tap = SpectrumTap(SR)
    ref = []
    sizes = [512, 333, 1024, 64, 4096, 7]
    k = 0
    while tap.count < tap.capacity * 2 + 1234:  # 繞兩圈多
        size = sizes[k % len(sizes)]
        k += 1
        block = rng.standard_normal((size, 2)).astype(np.float32)
        tap.write(block)
        ref.append(block.mean(axis=1))
    ref = np.concatenate(ref)
    got = tap.read(tap.count, 4096)
    check(got is not None and np.array_equal(got, ref[-4096:]), f"繞圈（容量 {tap.capacity}）後讀最後 4096 個：逐樣本＝左右平均")
    mid = tap.count - 20000
    got = tap.read(mid, 4096)
    check(got is not None and np.array_equal(got, ref[mid - 4096:mid]), "讀中間一段（已出聲、還沒被蓋掉）：正確")
    check(tap.read(tap.count + 1, 4096) is None, "還沒寫到的位置 → None")
    check(tap.read(tap.count - tap.capacity + 100, 4096) is None, "已經被蓋掉（或可能正在寫）的位置 → None")
    fresh = SpectrumTap(SR)
    fresh.write(np.ones((100, 2), np.float32))
    got = fresh.read(100, 4096)
    check(got is not None and np.all(got[:-100] == 0) and np.all(got[-100:] == 1), "剛開始只寫了 100 個：前面補 0")
    count = tap.count
    tap.clear()
    got = tap.read(count, 4096)
    check(tap.count == count and got is not None and not np.any(got), "clear()：內容清成 0、累計數不變")

    print("\n[A4] 彈道")
    b = SpectrumBallistics()
    target = np.full(10, -30.0)
    first = b.step(target, 0.0).copy()
    check(np.allclose(first, -30.0), "第一格直接到位")
    b.step(np.full(10, -60.0), 0.1)
    check(np.allclose(b.values, -30.0 - SPECTRUM_FALL_DB_PER_S * 0.1), f"下降：0.1 秒降 {SPECTRUM_FALL_DB_PER_S * 0.1:.1f} dB")
    before = b.values.copy()
    b.step(np.full(10, -10.0), 0.016)
    gained = float(b.values[0] - before[0]) / float(-10.0 - before[0])
    check(abs(gained - (1 - math.exp(-0.016 / SPECTRUM_ATTACK_SEC))) < 1e-9 and gained > 0.25,
          f"上升：16ms 追上 {gained:.0%}（時間常數 {SPECTRUM_ATTACK_SEC * 1000:.0f}ms）")
    for _ in range(5):
        b.step(np.full(10, -10.0), 0.016)
    gained = float(b.values[0] - before[0]) / float(-10.0 - before[0])
    check(gained > 0.8, f"上升：0.1 秒追上 {gained:.0%}（子音、齒音一閃也看得到）")
    steps = 0
    expected = (float(b.values.max()) - SPECTRUM_BOTTOM_DB) / SPECTRUM_FALL_DB_PER_S
    while b.step(None, 0.016) is not None and steps < 1000:
        steps += 1
    check(b.values is None and abs(steps * 0.016 - expected) < 0.05,
          f"沒資料 → 一直降，{steps * 0.016:.2f} 秒後全部低於底部 → None（照下降速度算 {expected:.2f} 秒）")

    print("\n[A4b] 暫停：0.5 秒內落下")
    b = SpectrumBallistics()
    check(not b.start_release() and b.step_release(0.016) is None, "沒在畫的時候按暫停：什麼都沒有")
    start = np.array([-20.0, -45.0, -80.0, SPECTRUM_BOTTOM_DB - 5.0])
    b.step(start, 0.0)
    check(b.start_release() and b.releasing(), "開始落下")
    trace, t_gone, t = [], None, 0.0
    while t < 1.0:
        v = b.step_release(0.016)
        t += 0.016
        if v is None:
            t_gone = t
            break
        trace.append((t, v.copy()))
    drops = [float(start[0] - v[0]) for _, v in trace]
    check(t_gone is not None and abs(t_gone - SPECTRUM_RELEASE_SEC) <= 0.017,
          f"{t_gone if t_gone is None else round(t_gone, 3)} 秒後消失（設定 {SPECTRUM_RELEASE_SEC} 秒）")
    check(all(b2 >= b1 for b1, b2 in zip(drops, drops[1:])) and drops[0] > 0, "中途一直往下（不會彈回去）")
    first, mid_i = drops[0], len(drops) // 2
    total = float(start[0] - (SPECTRUM_BOTTOM_DB - 1.0))
    check(first < 0.02 * total and 0.35 < drops[mid_i] / total < 0.65 and drops[-1] > 0.97 * total,
          f"起步慢（第一格降 {first:.2f} dB）、一半的時間降 {drops[mid_i] / total:.0%}、最後一格到底（{drops[-1] / total:.0%}）")
    check(all(abs(v[3] - start[3]) < 1e-12 for _, v in trace), "本來就在底部以下的點不動（不會往上跳）")
    check(all(v[0] >= v[1] >= v[2] for _, v in trace if v[2] > SPECTRUM_BOTTOM_DB - 1.0),
          "各點的高低順序不變（整條線一起往下）")
    b.step(start, 0.0)
    b.start_release()
    b.step_release(0.2)
    mid_values = b.values.copy()
    b.step(np.full(4, SPECTRUM_BOTTOM_DB - 10.0), 0.016)
    check(not b.releasing() and np.allclose(b.values[:3], np.maximum(SPECTRUM_BOTTOM_DB - 10.0, mid_values[:3] - SPECTRUM_FALL_DB_PER_S * 0.016)),
          "落下到一半又播了（有新資料）：接著現在的高度走一般彈道")
    b.start_release()
    b.reset()
    check(b.values is None and not b.releasing(), "reset()：立刻清掉")

    print("\n[A4c] 平滑：人聲頻譜不再一根一根尖刺（範例人聲）")
    from ui import spectrum as sp_mod
    from ui.audio_io import load_audio
    example = load_audio(str(ROOT / "assets" / "examples" / "夜空中最亮的星副歌人聲.wav"))
    x = example.samples.mean(axis=1) if example.samples.ndim == 2 else example.samples
    shown = (spectrum_freqs() >= 60) & (spectrum_freqs() <= 12000)

    def roughness(smooth_oct: float) -> float:
        saved = sp_mod.SPECTRUM_SMOOTH_OCTAVES
        sp_mod.SPECTRUM_SMOOTH_OCTAVES = smooth_oct
        try:
            an_x = SpectrumAnalyzer(example.sample_rate)
        finally:
            sp_mod.SPECTRUM_SMOOTH_OCTAVES = saved
        vals = []
        for end in range(an_x.fft_size, x.shape[0], example.sample_rate // 10):  # 每 0.1 秒一格
            if np.sqrt(np.mean(x[end - 2048:end] ** 2)) < 10 ** (-35 / 20):
                continue  # 只看在唱的時候
            v = np.clip(an_x.analyze(x[end - an_x.fft_size:end]), SPECTRUM_BOTTOM_DB, SPECTRUM_TOP_DB)
            vals.append(float(np.mean(np.abs(np.diff(v[shown], 2)))))
        return float(np.mean(vals))

    old, new = roughness(1 / 6), roughness(sp_mod.SPECTRUM_SMOOTH_OCTAVES)
    check(new < 0.5 * old, f"相鄰點的起伏（二次差分）平均：±1/6 八度 {old:.2f} dB → 現在 {new:.2f} dB")

    print("\n[A5] 引擎")
    bs = 512
    x = (rng.standard_normal((SR * 3, 2)) * 0.1).astype(np.float32)
    eq_params = SurgicalEQParams(nasal_hz=1000.0, nasal_gain_db=9.0)
    eng = PlaybackEngine(sample_rate=SR, blocksize=bs)
    eng.load_track("vocal", x, SR)
    eng.set_eq_params("vocal", eq_params)
    tap = eng.spectrum_tap("vocal", "eq")
    check(eng.spectrum_tap("vocal", "eq") is tap, "同一個 (slot, key) 只建一次")
    run_blocks(eng, 40)
    ref_eq = SurgicalEQ(SR, eq_params)
    expect = np.concatenate([ref_eq.process(x[i * bs:(i + 1) * bs]).mean(axis=1) for i in range(40)])
    got = tap.read(tap.count, 40 * bs)
    check(got is not None and np.array_equal(got, expect), "分接頭內容＝EQ 處理後（逐樣本跟獨立的 SurgicalEQ 一樣）")
    last = eng._audible[-1]
    check(last.meters.get((METER_SPECTRUM, "vocal", "eq")) == tap.count == 40 * bs,
          f"錶數值 (spectrum, vocal, eq)＝寫完這個 block 時的累計樣本數 {tap.count}")

    eng2 = PlaybackEngine(sample_rate=SR, blocksize=bs)
    eng2.load_track("vocal", x, SR)
    eng2.set_eq_params("vocal", eq_params)
    eng2.set_volume_db("vocal", -15.0)
    tap2 = eng2.spectrum_tap("vocal", "eq")
    run_blocks(eng2, 40)
    check(np.array_equal(tap2.read(tap2.count, 40 * bs), expect), "音量推桿 -15dB：頻譜不變（量的是推桿之前）")

    meq_params = ModifyEQParams(presence_gain_db=6.0)
    eng3 = PlaybackEngine(sample_rate=SR, blocksize=bs)
    eng3.load_track("vocal", x, SR)
    eng3.set_eq_params("vocal", eq_params)
    eng3.set_modify_eq_params("vocal", meq_params)
    eng3.set_chain_order("vocal", ["modify_eq", "eq"])
    tap_eq, tap_meq = eng3.spectrum_tap("vocal", "eq"), eng3.spectrum_tap("vocal", "modify_eq")
    run_blocks(eng3, 20)
    r_meq, r_eq = ModifyEQ(SR, meq_params), SurgicalEQ(SR, eq_params)
    mid_ref, out_ref = [], []
    for i in range(20):
        y = r_meq.process(x[i * bs:(i + 1) * bs])
        mid_ref.append(y.mean(axis=1))
        out_ref.append(r_eq.process(y).mean(axis=1))
    check(np.array_equal(tap_meq.read(tap_meq.count, 20 * bs), np.concatenate(mid_ref))
          and np.array_equal(tap_eq.read(tap_eq.count, 20 * bs), np.concatenate(out_ref)),
          "處理順序改成「修飾EQ → 刪減EQ」：兩個分接頭各在自己的位置（刪減EQ 的＝兩個都處理過）")

    eng.set_muted("vocal", True)
    before = tap.count
    run_blocks(eng, 3)
    check(tap.count == before and (METER_SPECTRUM, "vocal", "eq") not in eng._audible[-1].meters,
          "人聲靜音：EQ 沒跑 → 分接頭沒寫、錶數值沒有這一欄（頻譜會降下來）")
    eng.set_muted("vocal", False)
    eng.set_eq_params("vocal", None)
    run_blocks(eng, 3)
    check(tap.count == before and (METER_SPECTRUM, "vocal", "eq") not in eng._audible[-1].meters, "EQ 處理器拿掉：一樣沒有")
    eng.set_eq_params("vocal", eq_params)
    eng.set_offset_sec("vocal", 1.0)
    eng.seek(0.0)
    run_blocks(eng, 3)
    check((METER_SPECTRUM, "vocal", "eq") not in eng._audible[-1].meters, "人聲還沒開始（偏移 1 秒、播 0 秒）：沒有")
    eng._reset_audible()
    check(not np.any(tap.read(tap.count, 4096)), "開始／停止播放（`_reset_audible()`）：分接頭裡的舊聲音清掉")
    check(not eng.offline_copy()._spectrum_taps, "匯出用的離線引擎沒有分接頭")

    print("\n[A6] 跟聲音同步（輸出延遲 0.25 秒）")
    two = np.zeros((SR * 2, 2), np.float32)
    tt = np.arange(SR * 2) / SR
    tone = np.where(tt < 1.0, np.sin(2 * np.pi * 300 * tt), np.sin(2 * np.pi * 3000 * tt)) * 0.3
    two[:, 0] = two[:, 1] = tone
    eng = PlaybackEngine(sample_rate=SR, blocksize=bs)
    eng.load_track("vocal", two, SR)
    eng.set_eq_params("vocal", SurgicalEQParams())
    tap = eng.spectrum_tap("vocal", "eq")
    eng._stream_latency = 0.25  # 每個 block 算好之後 0.25 秒才出聲
    run_blocks(eng, int(1.2 * SR / bs))  # 已經算到 1.2 秒（3kHz）
    blocks = list(eng._audible)
    # 直接連續呼叫 callback 時 block 之間只隔 DSP 的時間，要排回真實節奏（「重要的坑」第25點④）
    base = blocks[0].t
    for blk in blocks:
        blk.t = base + blk.start / SR
    heard = next(b for b in blocks if b.start >= int(0.9 * SR))  # 0.9 秒那個 block（還是 300Hz）
    values = eng.drain_audible_meters(now=heard.t + 0.001)
    end = values.get((METER_SPECTRUM, "vocal", "eq"))
    an = SpectrumAnalyzer(SR)
    heard_db = an.analyze(tap.read(end, an.fft_size))
    latest_db = an.analyze(tap.read(tap.count, an.fft_size))
    check(end is not None and end < tap.count, f"錶數值是「現在聽到的」block（累計 {end}），不是最新算好的（{tap.count}）")
    check(band_db(an, heard_db, 250, 360) > band_db(an, heard_db, 2500, 3600) + 30,
          "畫出來的是現在聽到的 300Hz（不是還在輸出緩衝裡的 3kHz）")
    check(band_db(an, latest_db, 2500, 3600) > band_db(an, latest_db, 250, 360) + 30, "（對照：最新算好的那段是 3kHz）")

    print("\n[A7] 效能")
    eng = PlaybackEngine(sample_rate=SR, blocksize=bs)
    eng.load_track("vocal", x, SR)
    eng.set_eq_params("vocal", eq_params)
    t0 = time.perf_counter()
    run_blocks(eng, 200)
    base = (time.perf_counter() - t0) / 200
    eng.seek(0.0)
    eng.spectrum_tap("vocal", "eq")
    t0 = time.perf_counter()
    run_blocks(eng, 200)
    with_tap = (time.perf_counter() - t0) / 200
    check(with_tap - base < 0.05e-3, f"callback 每個 block：沒有分接頭 {base * 1000:.3f}ms、有 {with_tap * 1000:.3f}ms（多 {(with_tap - base) * 1e6:.0f}µs）")
    t0 = time.perf_counter()
    for _ in range(200):
        an.analyze(tap.read(tap.count, an.fft_size))
    per = (time.perf_counter() - t0) / 200
    check(per < 1e-3, f"UI 讀＋分析一次 {per * 1000:.3f}ms")


# ═══════════════════════════════════════════════════════════════════════
def part_b() -> None:
    print("\n══ B. 真實視窗 ══")
    from PySide6.QtCore import QSettings, Qt
    from PySide6.QtTest import QTest

    from ui import project_store
    from ui.pages.mix_page import MixPage
    from ui.tutorial import tutorial_mode

    SHOTS.mkdir(exist_ok=True)
    project_store.PROJECTS_DIR = Path(tempfile.mkdtemp(prefix="mixmentor_eq_spectrum_"))
    page = MixPage()
    page.resize(1060, 720)
    page.show()
    QTest.qWaitForWindowExposed(page)
    page._on_pick_example()
    waited = 0
    while not all(page._audio[s] is not None for s in ("instrumental", "vocal")) and waited < 30000:
        QTest.qWait(50)
        waited += 50
    page._on_start_mixing()
    QTest.qWait(150)
    ws, tabs = page._workspace, page._stage_tabs
    eng = ws._engine
    eq, meq = ws._eq_panel, ws._modify_eq_panel
    sr, bs = eng.sample_rate, eng.blocksize
    eng.master_volume = 0.0  # 不需要真的出聲（這裡也沒有開 stream）

    print("\n[B1] 播放時打開的 EQ 面板有頻譜")
    check(set(ws._spectrum_taps) == {"eq", "modify_eq"} and ws._spectrum_taps["eq"] is eng.spectrum_tap("vocal", "eq"),
          "載入就在人聲軌的刪減EQ／修飾EQ 後面各接一個分接頭")
    vocal = eng._tracks["vocal"].samples[:, 0]
    win = int(0.5 * sr)
    rms = [float(np.sqrt(np.mean(vocal[i:i + win] ** 2))) for i in range(0, vocal.shape[0] - win, win)]
    loud_sec = int(np.argmax(rms)) * 0.5
    QTest.mouseClick(tabs._panel_btns["eq"], Qt.MouseButton.LeftButton)
    QTest.qWait(80)
    curve = eq._curve
    empty = curve.grab().toImage()

    calls = {"eq": 0, "modify_eq": 0}
    for key, panel in (("eq", eq), ("modify_eq", meq)):
        orig = panel._analyzer.analyze
        panel._analyzer.analyze = (lambda o, k: (lambda s: (calls.__setitem__(k, calls[k] + 1), o(s))[1]))(orig, key)

    def play_for(seconds: float, start: float | None = None) -> None:
        """模擬播放：照順序呼叫 callback（沒有輸出延遲＝算好就出聲），每 ~16ms 跑一次 UI 的錶輪詢。"""
        if start is not None:
            eng.seek(start)
        out = np.zeros((bs, 2), np.float32)
        blocks = int(seconds * sr / bs)
        per_tick = max(1, round(0.016 * sr / bs))
        for i in range(blocks):
            eng._callback(out, bs, None, None)
            if i % per_tick == per_tick - 1:
                ws._on_meter_tick()
                QTest.qWait(1)

    play_for(1.0, loud_sec)
    spec = curve.spectrum()
    check(spec is not None and np.max(spec) > -60, f"刪減EQ 面板打開、播到人聲在唱的地方（{loud_sec:.1f}s）：有頻譜（最高 {np.max(spec):.1f} dB）")
    check(calls["eq"] > 10 and calls["modify_eq"] == 0, f"只分析打開的面板（刪減EQ {calls['eq']} 次、收合的修飾EQ {calls['modify_eq']} 次）")
    QTest.qWait(50)
    shot = curve.grab()
    shot.save(str(SHOTS / "surgical_spectrum.png"))
    img = shot.toImage()
    dpr = img.devicePixelRatio()
    rect = curve._plot_rect()
    changed = 0
    total = 0
    for x in range(int(rect.left()) + 4, int(rect.right()) - 4, 3):
        for y in range(int(rect.top()) + 4, int(rect.bottom()) - 4, 3):
            total += 1
            if img.pixelColor(int(x * dpr), int(y * dpr)) != empty.pixelColor(int(x * dpr), int(y * dpr)):
                changed += 1
    check(changed > total * 0.15, f"畫面上看得到：繪圖區 {changed / total:.0%} 的取樣點跟沒播放時不同")

    print("\n[B2] EQ 提升在頻譜上看得到")
    an = eq._analyzer
    tap = ws._spectrum_taps["eq"]
    eng.seek(loud_sec)
    play_for(0.6)
    before_db = an.analyze(tap.read(tap.count, an.fft_size))
    eq._on_curve_dragged("attack", 1000.0, 12.0)  # Band 4（最右邊，2026-12-01 起預設 700 Hz）
    eng.seek(loud_sec)
    play_for(0.6)
    after_db = an.analyze(tap.read(tap.count, an.fft_size))
    m1k = (an.freqs > 900) & (an.freqs < 1100)
    m10k = (an.freqs > 9000) & (an.freqs < 11000)
    d1k = float(np.mean(after_db[m1k] - before_db[m1k]))
    d10k = float(np.mean(after_db[m10k] - before_db[m10k]))
    check(10.0 < d1k < 13.0 and abs(d10k) < 1.0, f"Band 4 拖到 1kHz +12dB：同一段人聲 1kHz 附近 {d1k:+.1f} dB、10kHz {d10k:+.1f} dB")
    play_for(0.4)
    curve.grab().save(str(SHOTS / "surgical_spectrum_boost.png"))

    print("\n[B3] 旁通／切換分頁")
    eq.set_enabled(False)
    play_for(0.3)
    check(curve.spectrum() is not None, "刪減EQ 旁通：頻譜照樣畫（旁通時聽到的就是原音）")
    curve.grab().save(str(SHOTS / "surgical_spectrum_bypassed.png"))
    eq.set_enabled(True)
    mode = tutorial_mode()
    saved_settings = mode._settings
    mode._settings = QSettings(str(project_store.PROJECTS_DIR / "tutorial.ini"), QSettings.Format.IniFormat)  # 不碰使用者的設定
    was_on = mode.is_enabled()
    mode.set_enabled(True, persist=False)
    play_for(0.3)
    QTest.qWait(30)
    check(curve._plot_rect().top() == 44 and curve.spectrum() is not None, "引導教學模式開著（上方有建議範圍標註）：頻譜照樣畫在繪圖區裡")
    curve.grab().save(str(SHOTS / "surgical_spectrum_tutorial.png"))
    mode.set_enabled(was_on, persist=False)
    mode._settings = saved_settings
    QTest.mouseClick(tabs._panel_btns["modify_eq"], Qt.MouseButton.LeftButton)
    QTest.qWait(80)
    check(not eq.isVisible() and eq._curve.spectrum() is None, "切到修飾EQ 分頁：刪減EQ 收合、頻譜清掉")
    play_for(0.5)
    check(meq._curve.spectrum() is not None and calls["modify_eq"] > 5, "修飾EQ 的頻譜出現")
    meq._curve.grab().save(str(SHOTS / "modify_spectrum.png"))

    print("\n[B4] 人聲停了／暫停")
    mute_btn = ws._headers["vocal"]._mute_btn
    QTest.mouseClick(mute_btn, Qt.MouseButton.LeftButton)
    QTest.qWait(20)
    check(eng._tracks["vocal"].muted, "點人聲軌的「靜音」")
    t0 = time.monotonic()
    out = np.zeros((bs, 2), np.float32)
    top = float(np.max(meq._curve.spectrum()))
    limit = (top - SPECTRUM_BOTTOM_DB) / SPECTRUM_FALL_DB_PER_S  # 最高的點照下降速度降到底部要多久
    while meq._curve.spectrum() is not None and time.monotonic() - t0 < limit + 3.0:
        eng._callback(out, bs, None, None)
        ws._on_meter_tick()
        QTest.qWait(16)
    gone = time.monotonic() - t0
    check(meq._curve.spectrum() is None and 1.0 < gone < limit + 1.0,
          f"EQ 沒在處理 → 頻譜慢慢降下來，{gone:.1f} 秒後消失（照下降速度最多 {limit:.1f} 秒）")
    QTest.mouseClick(mute_btn, Qt.MouseButton.LeftButton)
    QTest.qWait(20)
    play_for(0.4, loud_sec)
    check(meq._curve.spectrum() is not None, "取消靜音 → 又出現")
    paused_at = meq._curve.spectrum().copy()
    ws._on_play_toggle(False)
    check(meq._curve.spectrum() is not None and meq.is_spectrum_releasing(), "暫停：頻譜沒有直接消失，開始落下")
    t0 = time.monotonic()
    tops = []
    while meq._curve.spectrum() is not None and time.monotonic() - t0 < 2.0:
        tops.append(float(np.max(meq._curve.spectrum())))
        QTest.qWait(16)
    gone = time.monotonic() - t0
    check(meq._curve.spectrum() is None and SPECTRUM_RELEASE_SEC - 0.05 < gone < SPECTRUM_RELEASE_SEC + 0.2,
          f"暫停 → {gone:.2f} 秒內慢慢落下再消失（設定 {SPECTRUM_RELEASE_SEC} 秒，中間畫了 {len(tops)} 格）")
    check(len(tops) >= 15 and all(b2 <= b1 + 1e-9 for b1, b2 in zip(tops, tops[1:])) and tops[0] <= float(np.max(paused_at)),
          f"落下過程一直往下（最高點 {tops[0]:.1f} → {tops[-1]:.1f} dB）")
    check(not meq.is_spectrum_releasing(), "落完計時器停掉")
    meq._curve.grab().save(str(SHOTS / "modify_spectrum_after_pause.png"))
    play_for(0.4, loud_sec)
    ws._on_play_toggle(False)
    QTest.qWait(200)
    mid_top = float(np.max(meq._curve.spectrum())) if meq._curve.spectrum() is not None else None
    play_for(0.1, loud_sec)
    check(mid_top is not None and meq._curve.spectrum() is not None and not meq.is_spectrum_releasing(),
          "落下到一半又按播放：計時器停掉、頻譜接著畫（不會先消失）")
    ws._on_play_toggle(False)
    QTest.qWait(100)
    switch_btn = page._stage_tabs._panel_btns["eq"]
    QTest.mouseClick(switch_btn, Qt.MouseButton.LeftButton)
    QTest.qWait(30)
    check(meq._curve.spectrum() is None and not meq.is_spectrum_releasing(), "落下中切到別的分頁（收合）：立刻清掉")
    QTest.mouseClick(page._stage_tabs._panel_btns["modify_eq"], Qt.MouseButton.LeftButton)
    QTest.qWait(30)

    print("\n[B5] 重畫成本（播放時每 16ms）")
    play_for(0.4, loud_sec)
    c = meq._curve
    for _ in range(5):
        c.repaint()
    n = 60
    t0 = time.perf_counter()
    for _ in range(n):
        c.repaint()
    paint = (time.perf_counter() - t0) / n
    check(paint < 1.6e-3, f"修飾EQ 曲線圖有頻譜時重畫一次 {paint * 1000:.2f}ms（折線用 1.2px 時 ~1.96ms）")
    saved = c._spectrum
    c._spectrum = None
    t0 = time.perf_counter()
    for _ in range(n):
        c.repaint()
    paint0 = (time.perf_counter() - t0) / n
    c._spectrum = saved
    print(f"         （對照：沒有頻譜 {paint0 * 1000:.2f}ms）")
    t0 = time.perf_counter()
    for _ in range(n):
        meq._spectrum_end = None
        ws._update_spectra({(METER_SPECTRUM, "vocal", "modify_eq"): ws._spectrum_taps["modify_eq"].count})
    tick = (time.perf_counter() - t0) / n
    check(tick < 1.0e-3, f"每格頻譜更新（讀分接頭＋分析＋彈道，不含重畫）{tick * 1000:.2f}ms")
    page.shutdown()
    page.close()


if __name__ == "__main__":
    part_a()
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication

    from ui import theme

    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    font = QFont(theme.FONT_FAMILY)
    font.setPixelSize(14)
    app.setFont(font)
    part_b()
    print()
    if _fails:
        print(f"❌ {len(_fails)} 項失敗")
        for f in _fails:
            print("   -", f)
        sys.exit(1)
    print("✅ 全部通過")
