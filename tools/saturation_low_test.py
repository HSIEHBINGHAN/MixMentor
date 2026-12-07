"""飽和插件的 LOW 旋鈕（人聲低中頻飽和，2026-11-04，使用者給的 SPEC.md）DSP 測試。在專案根目錄執行：
    python tools/saturation_low_test.py           全部階段
    python tools/saturation_low_test.py 1 2       只跑第 1、2 階段
(Windows 中文輸出：set PYTHONIOENCODING=utf-8)

照文件「開發階段」分段，每一段對應文件 §10 的測試：
1. 核心處理：LOW＝0 時 bit-exact、小訊號響應＝面板曲線、三種飽和曲線的泛音位置、4x 時混疊 < -80dB、去直流、
   高頻保持乾淨、參數／頻段改變不爆音、去悶 bell、靜音／極端音量／取樣率／block 大小、效能。
2. 電平無關驅動＋學習：-20 與 -10 dBFS 的 THD 差 < 1dB（關掉時明顯不同）、貼唱一致性（音量不同的兩段串接）。
   音高偵測／學習本身在 `tools/pitch_test.py`。
3. 近講效應補償：比例量得到、修正方向對、夾在 ±6dB、沒學習就不作用、平滑。
4. 即時追蹤：跟著音高滑、遲滯（小顫音不動）、無聲保持、平滑時間、移動中不爆音、效能。
"""
import math
import sys
import time
from dataclasses import replace
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

from ui import effects as fx  # noqa: E402
from ui.effects import SaturationParams, Saturator, saturation_response_db  # noqa: E402

SR = 44100
BLK = 512
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def stereo(x: np.ndarray) -> np.ndarray:
    return np.stack([x, x], axis=1).astype(np.float32)


def run(sat: Saturator, x: np.ndarray, blk: int = BLK) -> np.ndarray:
    out = np.empty_like(x)
    for s in range(0, x.shape[0], blk):
        out[s:s + blk] = sat.process(x[s:s + blk])
    return out


def sine(freq: float, seconds: float, db: float = -12.0, sr: int = SR) -> np.ndarray:
    t = np.arange(int(seconds * sr)) / sr
    return (10 ** (db / 20) * math.sqrt(2) * np.sin(2 * np.pi * freq * t)).astype(np.float64)


def spectrum_db(x: np.ndarray, sr: int = SR) -> tuple[np.ndarray, np.ndarray]:
    """單聲道、Blackman-Harris 窗的幅度頻譜（dB，相對最大值）。"""
    n = x.size
    w = np.blackman(n)
    mag = np.abs(np.fft.rfft(x * w))
    freqs = np.fft.rfftfreq(n, 1 / sr)
    return freqs, 20 * np.log10(mag / mag.max() + 1e-15)


def level_at(freqs: np.ndarray, spec: np.ndarray, f: float, width: float = 3.0) -> float:
    sel = (freqs > f - width) & (freqs < f + width)
    return float(spec[sel].max()) if sel.any() else -300.0


def tone_gain_db(sat_params: SaturationParams, f: float, db: float = -50.0, sr: int = SR) -> float:
    """穩態下一個正弦的增益（dB）：後半段的 RMS 比。"""
    x = stereo(sine(f, 1.0, db, sr))
    y = run(Saturator(sr, sat_params), x)
    half = x.shape[0] // 2
    return 20 * math.log10(np.sqrt(np.mean(y[half:, 0] ** 2)) / np.sqrt(np.mean(x[half:, 0] ** 2)))


def thd_db(y: np.ndarray, f0: float, sr: int = SR, harmonics: int = 10) -> float:
    """諧波（2～10 次）功率 / 基頻功率（dB）。"""
    n = y.size
    w = np.hanning(n)
    mag = np.abs(np.fft.rfft(y * w)) ** 2
    freqs = np.fft.rfftfreq(n, 1 / sr)

    def power(f):
        sel = np.abs(freqs - f) < 4.0
        return float(mag[sel].sum())

    fund = power(f0)
    harm = sum(power(k * f0) for k in range(2, harmonics + 1) if k * f0 < sr / 2)
    return 10 * math.log10(harm / fund + 1e-30)


def max_jump(y: np.ndarray) -> float:
    """二階差分的最大值（爆音／不連續會有尖刺）。"""
    d2 = np.abs(np.diff(y, n=2))
    return float(d2.max())


def low_params(**kw) -> SaturationParams:
    base = dict(low=1.0, low_level_independent=False)
    base.update(kw)
    return SaturationParams(**base)


# ── 1. 核心處理 ───────────────────────────────────────

def phase1() -> None:
    print("\n── 第 1 階段：核心處理 ──")
    rng = np.random.default_rng(1)
    noise = stereo(0.2 * rng.standard_normal(SR))
    for kw, label in ((dict(), "全部預設"), (dict(low_drive_db=24.0, low_character="softclip", low_band_lo=300.0,
                                                    low_band_hi=900.0, low_proximity=True), "改了 LOW 的其他設定")):
        sat = Saturator(SR, SaturationParams(**kw))
        y = run(sat, noise)
        check(np.array_equal(y, noise), f"LOW＝0、去悶 0（{label}）→ 輸出＝輸入（bit-exact）")
    check(fx.is_saturation_bypassed(SaturationParams()) and not fx.is_saturation_bypassed(low_params())
          and not fx.is_saturation_bypassed(SaturationParams(low_demud_db=-3.0)), "is_saturation_bypassed：LOW／去悶也算")

    # 小訊號響應＝面板曲線（電平無關關掉、很小聲 → 飽和曲線是直線）
    p = low_params()
    errs = []
    for f in (40.0, 80.0, 100.0, 173.0, 300.0, 600.0, 2000.0, 5000.0, 12000.0):
        meas = tone_gain_db(p, f)
        curve = float(saturation_response_db(p, SR, np.array([f]))[0])
        errs.append(abs(meas - curve))
    check(max(errs) < 0.05, f"小訊號響應＝面板曲線（40Hz～12kHz 最大誤差 {max(errs):.3f}dB）")
    center = math.sqrt(100 * 300)
    g_center = tone_gain_db(p, center)
    check(abs(g_center - 6.02) < 0.3, f"LOW 100％：頻段中心 {center:.0f}Hz 提升 {g_center:+.2f}dB（≈ +6dB）")
    g_low, g_hi = tone_gain_db(p, 40.0), tone_gain_db(p, 8000.0)
    sweep = [tone_gain_db(p, f) for f in (25.0, 50.0, 70.0, 1500.0, 3000.0)]
    check(g_low < 1.0 and g_hi < 0.3 and min([g_low, g_hi] + sweep) > -0.01,
          f"頻段外只會微微提升、不會凹下去（疊回的只有 2 階帶通）：40Hz {g_low:+.2f}dB、8kHz {g_hi:+.2f}dB、"
          f"25～3kHz 最小 {min(sweep):+.2f}dB")
    p_hot = low_params(low_drive_db=24.0, low_character="softclip", low_level_independent=True)
    t40 = thd_db(run(Saturator(SR, p_hot), stereo(sine(40.0, 1.0, -6.0)))[SR // 2:, 0], 40.0)
    t150 = thd_db(run(Saturator(SR, p_hot), stereo(sine(150.0, 1.0, -6.0)))[SR // 2:, 0], 150.0)
    check(t40 < t150 - 25.0 and t40 < -55.0,
          f"80Hz 以下幾乎不送進飽和（4 階高通）：Soft Clip drive 24dB，40Hz THD {t40:.1f}dB vs 頻段內 150Hz {t150:.1f}dB")
    p_demud = SaturationParams(low_demud_db=-6.0)
    g400, g2k = tone_gain_db(p_demud, 400.0), tone_gain_db(p_demud, 2000.0)
    check(abs(g400 + 6.0) < 0.3 and g2k > -1.0, f"去悶 -6dB：400Hz {g400:+.2f}dB、2kHz {g2k:+.2f}dB")
    curve_dm = float(saturation_response_db(p_demud, SR, np.array([400.0]))[0])
    check(abs(curve_dm - g400) < 0.05, f"去悶的面板曲線＝實測（400Hz 曲線 {curve_dm:+.2f}dB）")

    # 三種曲線的泛音（150Hz、-12dBFS、drive 18dB；電平無關開著）
    x = stereo(sine(150.0, 1.0, -12.0))
    harm = {}
    for char in fx.SATURATION_LOW_CHARACTERS:
        y = run(Saturator(SR, low_params(low_character=char, low_drive_db=18.0, low_level_independent=True)), x)
        freqs, spec = spectrum_db(y[SR // 2:, 0])
        harm[char] = [level_at(freqs, spec, 150.0 * k) for k in range(1, 6)]
        print(f"     {char:8s} H2 {harm[char][1]:6.1f}  H3 {harm[char][2]:6.1f}  H4 {harm[char][3]:6.1f}  H5 {harm[char][4]:6.1f} dB")
    check(harm["tape"][1] < harm["tape"][2] - 20, "Tape（對稱）：奇次為主，H2 比 H3 小 20dB 以上")
    check(harm["tube"][1] > harm["tube"][2] and harm["tube"][1] > -50, "Tube（不對稱）：偶次 H2 比 H3 大")
    # Soft Clip「比較硬」：膝部以下比 Tape 乾淨（三次多項式在小振幅很直），推過膝部（|u|≥1.5 平掉）高次泛音比 Tape 多
    th = {}
    for char in ("tape", "softclip"):
        for drv in (0.0, 24.0):
            y = run(Saturator(SR, low_params(low_character=char, low_drive_db=drv, low_level_independent=True)), x)
            th[char, drv] = thd_db(y[SR // 2:, 0], 150.0)
    hi_order = {}
    for char in ("tape", "softclip"):
        y = run(Saturator(SR, low_params(low_character=char, low_drive_db=24.0, low_level_independent=True)), x)
        freqs, spec = spectrum_db(y[SR // 2:, 0])
        hi_order[char] = max(level_at(freqs, spec, 150.0 * k) for k in (5, 7)) - level_at(freqs, spec, 450.0)
    check(th["softclip", 0.0] < th["tape", 0.0] - 6.0 and hi_order["softclip"] > hi_order["tape"],
          f"Soft Clip 比 Tape 硬：drive 0dB 時比較乾淨（THD {th['softclip', 0.0]:.1f} vs {th['tape', 0.0]:.1f}dB）、"
          f"drive 24dB 時高次泛音（H5／H7 相對 H3）比較多（{hi_order['softclip']:+.1f} vs {hi_order['tape']:+.1f}dB）")
    freqs, spec = spectrum_db(run(Saturator(SR, low_params(low_character="softclip", low_drive_db=24.0,
                                                          low_level_independent=True)), x)[SR // 2:, 0])
    harmonic = np.zeros_like(freqs, dtype=bool)
    for k in range(1, 150):
        harmonic |= np.abs(freqs - 150.0 * k) < 6.0
    worst = float(spec[~harmonic & (freqs > 20)].max())
    check(worst < -80.0, f"非諧波成分（混疊／雜訊）< -80dB（最大 {worst:.1f}dB，Soft Clip drive 24dB）")

    # 混疊：高頻帶也推（Band 800～2000Hz、1.9kHz、Soft Clip drive 24dB）
    x2 = stereo(sine(1900.0, 1.0, -6.0))
    y2 = run(Saturator(SR, low_params(low_band_lo=800.0, low_band_hi=2000.0, low_character="softclip",
                                      low_drive_db=24.0, low_level_independent=True)), x2)
    freqs, spec = spectrum_db(y2[SR // 2:, 0])
    harmonic = np.zeros_like(freqs, dtype=bool)
    for k in range(1, 12):
        harmonic |= np.abs(freqs - 1900.0 * k) < 8.0
    worst2 = float(spec[~harmonic & (freqs > 20)].max())
    check(worst2 < -80.0, f"4x：1.9kHz 推到削波，混疊 < -80dB（最大 {worst2:.1f}dB）")

    y_tube = run(Saturator(SR, low_params(low_character="tube", low_drive_db=24.0, low_level_independent=True)), x)
    dc = abs(float(np.mean(y_tube[SR // 2:, 0] - x[SR // 2:, 0])))
    check(dc < 1e-4, f"Tube 不對稱 → 去直流之後沒有直流（{dc:.1e}）")
    wet = y_tube[SR // 2:, 0] - x[SR // 2:, 0]
    freqs, spec_w = spectrum_db(wet)
    hi_part = float(spec_w[freqs > 6000].max())
    check(hi_part < -50.0, f"高頻保持乾淨：濕訊號 6kHz 以上 < -50dB（{hi_part:.1f}dB，後置低通）")

    # 參數／頻段改變不爆音
    xs = stereo(sine(180.0, 2.0, -12.0))
    sat = Saturator(SR, low_params(low=0.0, low_level_independent=True))
    ref_jump = max_jump(run(Saturator(SR, low_params(low_level_independent=True)), xs)[SR:, 0])
    out = []
    for i, s in enumerate(range(0, xs.shape[0], BLK)):
        if i == 20:
            sat.set_params(low_params(low=1.0, low_level_independent=True))
        if i == 60:
            sat.set_params(low_params(low=1.0, low_drive_db=18.0, low_character="tube", low_level_independent=True))
        if i == 100:
            sat.set_params(low_params(low=1.0, low_band_lo=200.0, low_band_hi=500.0, low_level_independent=True))
        if i == 140:
            sat.set_params(low_params(low=0.3, low_demud_db=-6.0, low_level_independent=False,
                                      low_band_lo=200.0, low_band_hi=500.0))
        out.append(sat.process(xs[s:s + BLK]))
    y = np.concatenate(out)[:, 0]
    jump = max_jump(y)
    check(jump < 2.5 * ref_jump, f"LOW 0→100、改 Drive／曲線／頻段／去悶：沒有爆音（二階差分 {jump:.4f}，穩態 {ref_jump:.4f}）")
    band = sat.low_stage().current_band()
    check(band is not None and abs(band[0] - 200) < 1 and abs(band[1] - 500) < 2,
          f"頻段改了之後滑到新的頻段（{band[0]:.1f}～{band[1]:.1f}Hz）")

    # 穩定性：靜音、極端音量、取樣率、block 大小
    zeros = np.zeros((SR, 2), np.float32)
    yz = run(Saturator(SR, low_params(low_level_independent=True, low_drive_db=24.0, low_mode="track")), zeros)
    check(np.all(np.isfinite(yz)) and float(np.abs(yz).max()) < 1e-6, "靜音 → 沒有 NaN、輸出是靜音（雜訊不會被推上來）")
    loud = stereo(np.sign(sine(130.0, 1.0, 0.0)) * 4.0)
    yl = run(Saturator(SR, low_params(low_level_independent=True, low_drive_db=24.0, low_character="softclip",
                                      low_demud_db=-6.0)), loud)
    check(np.all(np.isfinite(yl)) and float(np.abs(yl).max()) < 12.0, f"超過滿刻度的方波 → 有限、有界（峰值 {np.abs(yl).max():.2f}）")
    for sr in (44100, 48000, 96000):
        g = tone_gain_db(low_params(), math.sqrt(100 * 300), sr=sr)
        curve = float(saturation_response_db(low_params(), sr, np.array([math.sqrt(100 * 300)]))[0])
        check(abs(g - curve) < 0.05, f"{sr}Hz：頻段中心提升 {g:+.2f}dB＝曲線 {curve:+.2f}dB")
    xb = stereo(sine(160.0, 1.5, -10.0))
    outs = {b: run(Saturator(SR, low_params(low_level_independent=True, low_drive_db=12.0)), xb, b) for b in (64, 512, 2048)}
    diff = max(float(np.abs(outs[b][SR:] - outs[512][SR:]).max()) for b in (64, 2048))
    check(diff < 1e-3, f"block 64／512／2048 穩態輸出一樣（最大差 {diff:.1e}）")

    # 效能
    for mode in ("fixed", "track"):
        sat = Saturator(SR, low_params(low_level_independent=True, low_mode=mode, low_proximity=True,
                                       low_learned_f0=150.0, tube=0.5, tape=0.5, low_demud_db=-3.0))
        blk = stereo(sine(150.0, 0.5, -12.0))[:BLK]
        for _ in range(20):
            sat.process(blk)
        times = []
        for _ in range(200):
            t0 = time.perf_counter()
            sat.process(blk)
            times.append(time.perf_counter() - t0)
        mean_ms, p99 = 1000 * np.mean(times), 1000 * np.percentile(times, 99)
        check(p99 < 0.4 * BLK / SR * 1000, f"效能（{mode}，TUBE＋TAPE＋LOW＋近講＋去悶全開）：平均 {mean_ms:.2f}ms、p99 {p99:.2f}ms"
              f"（預算 {BLK / SR * 1000:.1f}ms）；延遲 0（IIR）")


# ── 2. 電平無關驅動＋學習 ─────────────────────────────

def phase2() -> None:
    print("\n── 第 2 階段：電平無關驅動＋學習（音高偵測／學習本身見 tools/pitch_test.py）──")
    for li in (True, False):
        thd = {}
        for db in (-20.0, -10.0):
            y = run(Saturator(SR, low_params(low_drive_db=12.0, low_level_independent=li)), stereo(sine(160.0, 1.0, db)))
            thd[db] = thd_db(y[SR // 2:, 0], 160.0)
        diff = abs(thd[-20.0] - thd[-10.0])
        if li:
            check(diff < 1.0, f"電平無關開：-20 與 -10 dBFS 的 THD 差 {diff:.2f}dB（{thd[-20.0]:.1f} vs {thd[-10.0]:.1f}dB）< 1dB")
        else:
            check(diff > 5.0, f"電平無關關：傳統「越大聲越失真」，差 {diff:.1f}dB（{thd[-20.0]:.1f} vs {thd[-10.0]:.1f}dB）")

    # 貼唱一致性：原唱 -12dBFS、貼唱段小 10dB，串在一起，接點前後的 THD
    xs = stereo(np.concatenate([sine(160.0, 1.5, -12.0), sine(160.0, 1.5, -22.0)]))
    res = {}
    for li in (True, False):
        y = run(Saturator(SR, low_params(low_drive_db=12.0, low_level_independent=li)), xs)[:, 0]
        before = thd_db(y[int(0.5 * SR):int(1.5 * SR)], 160.0)
        after = thd_db(y[int(1.75 * SR):int(2.75 * SR)], 160.0)
        res[li] = (before, after)
    d_on, d_off = abs(res[True][0] - res[True][1]), abs(res[False][0] - res[False][1])
    check(d_on < 1.0 and d_off > 5.0, f"貼唱一致性（小 10dB 的貼唱段）：電平無關開時接點前後 THD 差 {d_on:.2f}dB、"
          f"關掉時 {d_off:.1f}dB")
    y = run(Saturator(SR, low_params(low_drive_db=12.0)), xs)[:, 0]
    wet = y - xs[:, 0]
    j = int(1.5 * SR)
    steady = float(np.abs(wet[j - SR // 2:j - 4096]).max())
    around = float(np.abs(wet[j - 4096:j + 8192]).max())
    check(np.all(np.isfinite(wet)) and around < 1.05 * steady,
          f"接點：疊回去的訊號沒有暴衝（接點附近峰值 {around:.3f}，接點前穩態 {steady:.3f}）")

    # 學習的結果存在參數裡：學習模式跟固定模式在 DSP 裡一樣（頻段＝設定的頻段）
    p_fixed = low_params(low_band_lo=160.0, low_band_hi=400.0)
    p_learn = replace(p_fixed, low_mode="learn", low_learned_f0=160.0)
    xs2 = stereo(sine(220.0, 1.0, -14.0))
    check(np.array_equal(run(Saturator(SR, p_fixed), xs2), run(Saturator(SR, p_learn), xs2)),
          "學習模式＝用學到的頻段（160～400Hz），處理跟固定模式完全一樣")


# ── 3. 近講效應補償 ───────────────────────────────────

def _voice(f0: float, seconds: float, db: float = -14.0) -> np.ndarray:
    t = np.arange(int(seconds * SR)) / SR
    x = sum(np.sin(2 * np.pi * f0 * k * t + k) / k for k in range(1, 11))
    return x / np.sqrt(np.mean(x * x)) * 10 ** (db / 20)


def phase3() -> None:
    print("\n── 第 3 階段：近講效應補償 ──")
    from scipy.signal import sosfilt

    from ui import pitch

    base = _voice(160.0, 3.0)
    ref = float(np.median(pitch.band_energy_ratio_db(base, SR)))
    close = sosfilt(fx._lowshelf_section(300.0, 6.0, math.sqrt(0.5), SR), _voice(160.0, 3.0))
    far = sosfilt(fx._lowshelf_section(300.0, -12.0, math.sqrt(0.5), SR), _voice(160.0, 3.0))
    p = low_params(low_level_independent=True, low_proximity=True, low_learned_f0=160.0, low_prox_ref_db=ref,
                   low_band_lo=160.0, low_band_hi=400.0)

    def settle(sig: np.ndarray, params: SaturationParams):
        sat = Saturator(SR, params)
        y = run(sat, stereo(sig))
        return sat, y

    sat, _ = settle(base, p)
    check(abs(sat.low_stage().prox_db) < 0.5, f"跟學習時一樣的人聲 → 幾乎不修正（{sat.low_stage().prox_db:+.2f}dB）")
    sat, y_close = settle(close, p)
    corr_close = sat.low_stage().prox_db
    check(-6.0 <= corr_close < -3.5, f"離麥克風近（低頻多 6dB）→ 修正 {corr_close:+.2f}dB（往下壓、≤6dB）")
    sat, _ = settle(far, p)
    check(abs(sat.low_stage().prox_db - 6.0) < 1e-9, f"低頻少很多（-12dB）→ 修正夾在 +6dB（{sat.low_stage().prox_db:+.2f}dB）")
    _, y_close_off = settle(close, replace(p, low_proximity=False))
    _, y_base = settle(base, p)
    half = SR * 3 // 2

    def added_db(y, x):
        return 10 * math.log10(np.mean((y[half:, 0] - x[half:]) ** 2))

    fat_on, fat_off, fat_base = added_db(y_close, close), added_db(y_close_off, close), added_db(y_base, base)
    check(fat_on < fat_off - 3.0 and abs(fat_on - fat_base) < abs(fat_off - fat_base),
          f"近的段落疊回去的低中頻變少、比較接近正常距離：補償開 {fat_on:.1f}dB、關 {fat_off:.1f}dB、正常距離 {fat_base:.1f}dB")
    sat, _ = settle(close, replace(p, low_learned_f0=0.0))
    check(sat.low_stage().prox_db == 0.0, "還沒學習（沒有參考比例）→ 不作用")

    # 平滑：從正常距離切到近的，修正量要花幾百毫秒慢慢到位
    sig = np.concatenate([base, close])
    sat = Saturator(SR, p)
    trace = []
    for s in range(0, sig.size, BLK):
        sat.process(stereo(sig[s:s + BLK]))
        trace.append(sat.low_stage().prox_db)
    k0 = base.size // BLK
    t_half = next((i - k0 for i in range(k0, len(trace)) if trace[i] <= corr_close / 2), None)
    t_ms = None if t_half is None else t_half * BLK / SR * 1000
    check(t_ms is not None and 80 < t_ms < 600, f"修正量平滑地到位（走到一半花 {t_ms:.0f}ms，規格「數百毫秒」）")
    y = run(Saturator(SR, p), stereo(sig))[:, 0]
    ref_jump = max_jump(y[SR:2 * SR])
    jump = max_jump(y[base.size - 8192:base.size + SR])
    check(jump < 2.5 * ref_jump, f"切換時沒有爆音（二階差分 {jump:.4f}，穩態 {ref_jump:.4f}）")


# ── 4. 即時追蹤 ──────────────────────────────────────

def _glide_voice(f_from: float, f_to: float, seconds: float, db: float = -14.0) -> np.ndarray:
    n = int(seconds * SR)
    f = np.geomspace(f_from, f_to, n)
    phase = 2 * np.pi * np.cumsum(f) / SR
    x = sum(np.sin(k * phase + k) / k for k in range(1, 11))
    return x / np.sqrt(np.mean(x * x)) * 10 ** (db / 20)


def _track(sig: np.ndarray, params: SaturationParams):
    sat = Saturator(SR, params)
    bands, out = [], []
    for s in range(0, sig.size, BLK):
        out.append(sat.process(stereo(sig[s:s + BLK])))
        bands.append(sat.low_stage().current_band())
    return np.array(bands), np.concatenate(out)[:, 0]


def phase4() -> None:
    print("\n── 第 4 階段：即時追蹤 ──")
    from ui import pitch

    p = low_params(low_mode="track", low_level_independent=True)
    # 一條連續相位的音高軌跡（120Hz 0.6 秒 → 2 秒滑到 240Hz → 240Hz 1 秒）：接點不會有相位跳動
    f_path = np.concatenate([np.full(int(0.6 * SR), 120.0), np.geomspace(120.0, 240.0, int(2.0 * SR)),
                             np.full(SR, 240.0)])
    phase = 2 * np.pi * np.cumsum(f_path) / SR
    sig = sum(np.sin(k * phase + k) / k for k in range(1, 11))
    sig = sig / np.sqrt(np.mean(sig * sig)) * 10 ** (-14 / 20)
    bands, y = _track(sig, p)
    lo_end = bands[-1][0]
    check(abs(lo_end / 240.0 - 1) < 0.03 and abs(bands[-1][1] / bands[-1][0] - 2.5) < 1e-6,
          f"音高從 120 滑到 240Hz → 頻段跟著到 {bands[-1][0]:.0f}～{bands[-1][1]:.0f}Hz（Band High＝×2.5）")
    k_mid = int((0.6 + 1.0) * SR / BLK)
    check(130 < bands[k_mid][0] < 230, f"滑到一半時頻段在中間（{bands[k_mid][0]:.0f}Hz）")

    vib = np.concatenate([_voice(200.0, 1.0), pitch_vibrato(200.0, 0.35, 3.0)])
    bands, _ = _track(vib, p)
    spread = float(np.ptp([b[0] for b in bands[int(1.5 * SR / BLK):]]))
    check(spread < 200.0 * (2 ** (0.5 / 12) - 1) * 0.5, f"小顫音（±0.35 半音）不更新頻段（遲滯），頻段只動 {spread:.2f}Hz")

    held = np.concatenate([_voice(200.0, 1.2), np.zeros(SR), 10 ** (-45 / 20) * np.random.default_rng(3).standard_normal(SR)])
    bands, _ = _track(held, p)
    check(abs(bands[-1][0] - 200.0) < 4.0, f"後面是靜音／小雜訊 → 保持上一個值（{bands[-1][0]:.1f}Hz）")

    step = np.concatenate([_voice(150.0, 1.0), _voice(300.0, 1.5)])
    tr = pitch.F0Tracker(SR, 150.0)
    f_hist = []
    for s in range(0, step.size, BLK):
        f_hist.append(tr.update(step[s:s + BLK]))
    k1 = SR // BLK
    k63 = next(i for i in range(k1, len(f_hist)) if math.log2(f_hist[i] / 150.0) >= 0.63)
    t63 = (k63 - k1) * BLK / SR
    check(0.2 < t63 < 0.5, f"頻率平滑：150→300Hz 走到 63％ 花 {t63 * 1000:.0f}ms（規格 200～500ms）")

    wet = y - sig[:y.size]
    ref_jump = max_jump(_track(_voice(240.0, 1.0), p)[1][SR // 2:] - _voice(240.0, 1.0)[SR // 2:])
    jump = max_jump(wet[SR // 2:])
    check(jump < 2.5 * ref_jump, f"頻段移動中疊回去的訊號沒有拉鍊雜訊／爆音（二階差分 {jump:.4f}，穩態 {ref_jump:.4f}）")
    check(np.all(np.isfinite(y)), "沒有 NaN")


def pitch_vibrato(f0: float, depth_st: float, seconds: float, db: float = -14.0) -> np.ndarray:
    n = int(seconds * SR)
    t = np.arange(n) / SR
    f = f0 * 2 ** (depth_st / 12 * np.sin(2 * np.pi * 5.5 * t))
    phase = 2 * np.pi * np.cumsum(f) / SR
    x = sum(np.sin(k * phase + k) / k for k in range(1, 11))
    return x / np.sqrt(np.mean(x * x)) * 10 ** (db / 20)


PHASES = {1: phase1, 2: phase2, 3: phase3, 4: phase4}


if __name__ == "__main__":
    wanted = [int(a) for a in sys.argv[1:] if a.isdigit()] or sorted(PHASES)
    for k in wanted:
        PHASES[k]()
    print()
    if _fails:
        print(f"❌ {len(_fails)} 項失敗")
        for m in _fails:
            print("   -", m)
        sys.exit(1)
    print("✅ 全部通過")
