"""De-Esser DSP 合成訊號驗證。在專案根目錄執行：
    python tools/deesser_dsp_test.py            (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

1～9 驗證的是**關係性**（自適應、level-independent、母音不誤觸、split/wide、無 click、
4x OS 通帶平坦、效能）。10 是 2026-11-03 用範例人聲定的絕對校準（使用者要求 50 ≈ -4 dB、最高 -10 dB），
聽感還是要用真實人聲 A/B，見 tools/deesser_render.py 與 DEESSER_TUNING.md。
"""
import sys
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np
from scipy.signal import butter, sosfilt
from ui.effects import (
    DeEsser, DeEsserParams, is_deesser_bypassed,
    _deess_target_reduction_db, _DEESS_MAX_REDUCTION_DB,
)

SR = 44100
BLK = 512

# fricative-like noise: broadband above ~2 kHz with a lift around 7 kHz (real /s/
# energy extends well below the sibilant peak, so sidechain-vs-fullband "emphasis"
# lands in a realistic -6..-14 dB range rather than ~0).
_FRIC_HP = butter(2, 2000, btype="high", fs=SR, output="sos")
_FRIC_PEAK = butter(2, [5500, 9000], btype="band", fs=SR, output="sos")


def make_signal(seconds, sib_windows, level=1.0, seed=1):
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    t = np.arange(n) / SR
    voiced = (0.22 * np.sin(2 * np.pi * 300 * t)
              + 0.15 * np.sin(2 * np.pi * 700 * t)
              + 0.08 * np.sin(2 * np.pi * 1500 * t)
              + 0.03 * np.sin(2 * np.pi * 2800 * t))
    duck = np.ones(n)
    sib = np.zeros(n)
    for (s, e) in sib_windows:
        a, b = int(s * SR), int(e * SR)
        raw = rng.standard_normal(b - a)
        fr = sosfilt(_FRIC_HP, raw) + 1.4 * sosfilt(_FRIC_PEAK, raw)
        fr *= 0.42 / (np.abs(fr).max() + 1e-9)
        f = min(400, (b - a) // 4)
        env = np.ones(b - a)
        env[:f] = np.linspace(0, 1, f); env[-f:] = np.linspace(1, 0, f)
        sib[a:b] = fr * env
        duck[a:b] = 0.6
    hiss = 0.0016 * rng.standard_normal(n)
    mono = (voiced * duck + sib + hiss) * level
    return np.stack([mono, mono], axis=1).astype(np.float32)


def run_blocks(de, sig, bs=BLK):
    out = np.zeros_like(sig)
    nblk = (sig.shape[0] - bs) // bs
    red = np.zeros(nblk); lvl = np.zeros(nblk)
    for k in range(nblk):
        i = k * bs
        out[i:i+bs] = de.process(sig[i:i+bs])
        red[k] = de.gain_reduction_db(); lvl[k] = de.output_level_db()
    return out[:nblk*bs], red, lvl


def rms(x):
    return float(np.sqrt(np.mean(x**2)))


def band_rms(x, lo, hi, sl=None):
    seg = (x[sl, 0] if sl is not None else x[:, 0])
    seg = seg * np.hanning(len(seg))
    X = np.fft.rfft(seg)
    f = np.fft.rfftfreq(len(seg), 1 / SR)
    m = (f >= lo) & (f <= hi)
    return float(np.sqrt(np.sum(np.abs(X[m])**2)))


fails = []
def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + ("  " + extra if extra else ""))
    if not cond:
        fails.append(name)


# 1. adaptive mapping (signature: emphasis_db, sc_level_db, amount)
check("map: higher amount -> more reduction",
      _deess_target_reduction_db(-8.0, -20, 1.0) > _deess_target_reduction_db(-8.0, -20, 0.0) + 2)
check("map: harsher sibilance (higher emphasis) -> more reduction",
      _deess_target_reduction_db(-4.0, -20, 0.5) > _deess_target_reduction_db(-14.0, -20, 0.5) + 2)
check("map: loud vowel (emphasis -35) never triggers", _deess_target_reduction_db(-35.0, -8, 1.0) == 0.0)
check("map: sidechain-silence gate", _deess_target_reduction_db(0.0, -60, 1.0) == 0.0)
check("map: cap at max", _deess_target_reduction_db(5.0, -6, 1.0) <= _DEESS_MAX_REDUCTION_DB + 1e-9)
check("map: 50% on a moderate sibilant stays gentle (<7 dB)",
      _deess_target_reduction_db(-10.0, -18, 0.5) < 7.0)

# 2. engages on sibilants, ~0 on voiced, smooth release
sig = make_signal(3.0, [(1.0, 1.4), (2.0, 2.3)])
_, red, _ = run_blocks(DeEsser(SR, DeEsserParams(True, 0.6, "split")), sig)
fps = SR / BLK
def rin(s, e): return red[int(s*fps):int(e*fps)]
check("reduction ~0 during voiced-only",
      np.concatenate([rin(0.2, 0.9), rin(1.6, 1.9)]).max() < 1.0)
check("reduction engages on sibilants",
      np.concatenate([rin(1.05, 1.35), rin(2.05, 2.25)]).max() > 2.0)

# 3. LEVEL INDEPENDENCE + loud vowel rejection (the two user-reported issues)
loud = make_signal(2.0, [(0.6, 1.2)], level=1.0, seed=7)
quiet = make_signal(2.0, [(0.6, 1.2)], level=10 ** (-12 / 20), seed=7)
_, r_loud, _ = run_blocks(DeEsser(SR, DeEsserParams(True, 0.6, "split")), loud)
_, r_quiet, _ = run_blocks(DeEsser(SR, DeEsserParams(True, 0.6, "split")), quiet)
check("level-independent: 12 dB quieter -> ~same reduction",
      abs(r_loud.max() - r_quiet.max()) < 1.5, f"loud={r_loud.max():.2f} quiet={r_quiet.max():.2f}")
tv = np.arange(int(1.5 * SR)) / SR
vowel = 0.5 * (np.sin(2*np.pi*300*tv) + 0.5*np.sin(2*np.pi*600*tv) + 0.25*np.sin(2*np.pi*1200*tv))
_, r_vow, _ = run_blocks(DeEsser(SR, DeEsserParams(True, 0.8, "split")),
                         np.stack([vowel, vowel], 1).astype(np.float32))
check("loud non-sibilant vowel is NOT caught", r_vow.max() < 0.8, f"max={r_vow.max():.2f}")

# 4. split preserves low band; wide pulls broadband
sig2 = make_signal(2.0, [(0.5, 1.5)])
o_split, _, _ = run_blocks(DeEsser(SR, DeEsserParams(True, 0.85, "split")), sig2)
o_wide, _, _ = run_blocks(DeEsser(SR, DeEsserParams(True, 0.85, "wide")), sig2)
ref = sig2[:o_split.shape[0]]
bw = slice(int(0.7 * SR), int(1.3 * SR))
lo_ref, lo_split, lo_wide = (band_rms(z, 150, 900, bw) for z in (ref, o_split, o_wide))
hi_ref, hi_split = band_rms(ref, 6000, 10000, bw), band_rms(o_split, 6000, 10000, bw)
check("split: low band (voiced) essentially untouched", abs(lo_split - lo_ref) / lo_ref < 0.06)
check("split: sibilant high band reduced", hi_split < hi_ref * 0.85)
check("wide: low band pulled down too", lo_wide < lo_ref * 0.9)

# 5. bypass bit-transparent; level still measured
o_b, r_b, l_b = run_blocks(DeEsser(SR, DeEsserParams(False, 0.9, "split")), sig)
check("bypass: output == input", np.allclose(o_b, sig[:o_b.shape[0]], atol=1e-6))
check("bypass: reduction == 0", np.all(r_b == 0.0))
check("bypass: output level still measured", l_b.max() > -50.0)

# 6. robustness + no clicks
big = make_signal(6.0, [(i*0.5, i*0.5+0.2) for i in range(1, 11)])
o6, r6, _ = run_blocks(DeEsser(SR, DeEsserParams(True, 0.7, "split")), big)
check("no NaN/Inf", np.all(np.isfinite(o6)))
check("output bounded (<1.5)", np.abs(o6).max() < 1.5)
check("reduction bounded", r6.max() <= _DEESS_MAX_REDUCTION_DB + 0.5)
s = make_signal(2.0, [(0.6, 1.2)])
o512 = run_blocks(DeEsser(SR, DeEsserParams(True, 0.6, "split")), s, 512)[0]
o1024 = run_blocks(DeEsser(SR, DeEsserParams(True, 0.6, "split")), s, 1024)[0]
n = min(len(o512), len(o1024))
check("blocksize 512 vs 1024 near-identical (no boundary clicks)",
      np.abs(o512[:n] - o1024[:n]).max() < 0.02)

# 7. OS chain flat when inactive
tone = 0.2 * np.sin(2 * np.pi * 1000 * np.arange(SR) / SR)
tone2 = np.stack([tone, tone], 1).astype(np.float32)
o_flat = run_blocks(DeEsser(SR, DeEsserParams(True, 0.0, "wide")), tone2, 512)[0]
sl = slice(int(0.05 * SR), None)
g = rms(o_flat[sl]) / rms(tone2[:o_flat.shape[0]][sl])
check("OS chain: 1 kHz passband gain ~unity", 0.95 < g < 1.05, f"gain={g:.4f}")

# 8. performance
de_p = DeEsser(SR, DeEsserParams(True, 0.7, "split"))
blk = make_signal(0.5, [(0.1, 0.4)])[:512]
for _ in range(5): de_p.process(blk)
t0 = time.perf_counter()
for _ in range(400): de_p.process(blk)
dt = (time.perf_counter() - t0) / 400 * 1000
check("performance: well within realtime budget",
      dt < BLK / SR * 1000 * 0.6, f"{dt:.3f}ms vs {BLK/SR*1000:.1f}ms budget")

# 9. meter queue（UI meter 取「兩次輪詢之間所有 block 的峰值」，不是只看最後一個 block）
sig9 = make_signal(2.0, [(0.5, 0.7)])
de9 = DeEsser(SR, DeEsserParams(True, 0.8, "split"))
check("meter queue: nothing processed -> None", de9.drain_meter_peaks() is None)
red_blocks, lvl_blocks = [], []
for k in range(0, 100 * BLK, BLK):  # 0.5~0.7s 的齒音落在中段，處理到 ~1.16s（最後幾個 block 已經回復），才 drain 一次
    de9.process(sig9[k:k + BLK])
    red_blocks.append(de9.gain_reduction_db())
    lvl_blocks.append(de9.output_level_db())
got = de9.drain_meter_peaks()
# 佇列上限 64 筆（`_DEESS_METER_HISTORY`）：UI 太久沒來取只留最近這段，所以對照最近 64 個 block
check("meter queue: drain returns max over the blocks since last call (newest 64)",
      got is not None and abs(got[0] - max(red_blocks[-64:])) < 1e-9
      and abs(got[1] - max(lvl_blocks[-64:])) < 1e-9,
      f"drained={got} expect=({max(red_blocks[-64:]):.3f},{max(lvl_blocks[-64:]):.3f})")
check("meter queue: the sibilant peak is not hidden by the (quiet) last block",
      max(red_blocks) > 2.0 and red_blocks[-1] < 0.5 * max(red_blocks) and got[0] > red_blocks[-1] + 1.0,
      f"peak={max(red_blocks):.2f} last_block={red_blocks[-1]:.2f}")
check("meter queue: drain empties it", de9.drain_meter_peaks() is None)
de9.set_params(DeEsserParams(False, 0.8, "split"))
de9.process(sig9[:BLK])
got_b = de9.drain_meter_peaks()
check("meter queue: bypass block -> (0 dB reduction, input level)",
      got_b is not None and got_b[0] == 0.0 and got_b[1] > -90.0, f"{got_b}")
de9.process(sig9[:BLK])
de9.reset()
check("meter queue: reset() clears pending blocks", de9.drain_meter_peaks() is None)
for _ in range(500):  # UI 長時間不來取：只留最近一段，不能無限長大
    de9.process(sig9[:BLK])
check("meter queue: bounded when nobody drains", len(de9._meter_blocks) <= 64, f"len={len(de9._meter_blocks)}")

# 10. 範例人聲校準（2026-11-03 使用者要求「50 的時候大概壓 -4 即可，最高到 -10」）：範例人聲走預設的效果器鏈
#     （De-Esser 前面有刪減EQ＋1176），每個 block 的衰減（＝面板衰減錶顯示的）→ 齒音事件（連續 > 0.5 dB）的峰值
check("map: 50% harsh sibilant (emphasis -2.4, example vocal's median) ~4 dB",
      3.5 < _deess_target_reduction_db(-2.4, -20, 0.5) < 4.5, f"{_deess_target_reduction_db(-2.4, -20, 0.5):.2f}")
check("map: 100% strongest sibilant (emphasis 0) reaches the 10 dB cap",
      _deess_target_reduction_db(0.0, -20, 1.0) == _DEESS_MAX_REDUCTION_DB == 10.0)
check("map: 100% vowel body (emphasis -18) untouched", _deess_target_reduction_db(-18.0, -20, 1.0) == 0.0)
example = Path(__file__).resolve().parent.parent / "assets" / "examples" / "夜空中最亮的星副歌人聲.wav"
if example.is_file():
    from ui import effects as fx
    from ui.audio_io import load_audio
    from ui.playback_engine import PlaybackEngine

    voc = load_audio(str(example))
    live = PlaybackEngine(sample_rate=voc.sample_rate, blocksize=BLK)
    live.load_track("vocal", voc.samples, voc.sample_rate)

    def example_events(amount):
        eng = live.offline_copy()
        eng.set_eq_params("vocal", fx.SurgicalEQParams())
        eng.set_compressor_params("vocal", fx.Compressor1176Params())
        eng.set_deesser_params("vocal", DeEsserParams(True, amount, "wide"))
        deess = eng._tracks["vocal"].deesser
        gr = [deess.gain_reduction_db() for _block in eng.offline_blocks(0.0)]
        peaks, cur = [], 0.0
        for v in gr + [0.0]:
            if v > 0.5:
                cur = max(cur, v)
            elif cur > 0:
                peaks.append(cur)
                cur = 0.0
        return np.array(peaks)

    ev50, ev100 = example_events(0.5), example_events(1.0)
    check("example vocal 50%: sibilant peaks ~4 dB (median 3.5~4.5, strongest <= 5.5)",
          3.5 < np.median(ev50) < 4.5 and ev50.max() <= 5.5,
          f"median={np.median(ev50):.1f} max={ev50.max():.1f} events={ev50.size}")
    check("example vocal 100%: strongest sibilants hit 10 dB, median 8~10",
          ev100.max() >= 9.9 and 8.0 < np.median(ev100) <= 10.0,
          f"median={np.median(ev100):.1f} max={ev100.max():.1f} events={ev100.size}")
    check("example vocal 100%: still only the sibilants (event count close to 50%)",
          ev100.size <= 1.3 * ev50.size, f"{ev50.size} -> {ev100.size}")
else:
    print("SKIP example-vocal calibration (assets/examples missing)")

print()
print("ALL PASS" if not fails else f"{len(fails)} FAILURES: {fails}")
sys.exit(1 if fails else 0)
