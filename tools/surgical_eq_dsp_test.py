"""刪減EQ（SurgicalEQ，流程1）DSP 合成訊號驗證。在專案根目錄執行：
    python tools/surgical_eq_dsp_test.py     (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

對應 STP 的 TC-14。驗證的是**正確性**，不是聽感（預設頻率／Q 要拿真人聲回來調，見
CLAUDE.md 流程1 小節）：
  - 增益全 0：三段 peaking 完全直通，只剩 High-pass；`is_bypassed()` 為真
  - 即時處理器（逐 block、zi 延續）的實際頻率響應 = `frequency_response_db()`（曲線圖用的那條）
  - Mud／Nasal／Attack：各頻段範圍的頭中尾、±12／±6dB、Q 0.3~5 → 中心頻率增益誤差 ≤ 0.05dB
  - +g 跟 -g 的響應剛好互為倒數（bell 對稱）；Q 決定頻寬（跟 RBJ 公式比）
  - High-pass 80~120Hz：截止點 -3dB、24dB/oct，不受增益參數影響
  - 三段一起調：方向正確、互不干擾
  - 旁通 bit-transparent、reset()、blocksize 無關、換參數不炸、不同取樣率、效能、常數
"""
import math
import sys
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
from scipy.signal import butter, sosfreqz  # noqa: E402

from ui.effects import (  # noqa: E402
    ATTACK_FREQ_RANGE_HZ,
    DEFAULT_ATTACK_HZ,
    DEFAULT_HIGHPASS_HZ,
    DEFAULT_MUD_HZ,
    DEFAULT_NASAL_HZ,
    DEFAULT_Q,
    EQ_GAIN_RANGE_DB,
    EQ_Q_RANGE,
    HIGHPASS_RANGE_HZ,
    MUD_FREQ_RANGE_HZ,
    NASAL_FREQ_RANGE_HZ,
    SURGICAL_EQ_NODE_NAMES,
    SurgicalEQ,
    SurgicalEQParams,
    frequency_response_db,
    is_bypassed,
)

SR = 44100
BUDGET_MS = 512 / SR * 1000
BANDS = {  # 頻段 → (參數名前綴, 頻率範圍)
    "Mud": ("mud", MUD_FREQ_RANGE_HZ),
    "Nasal": ("nasal", NASAL_FREQ_RANGE_HZ),
    "Attack": ("attack", ATTACK_FREQ_RANGE_HZ),
}
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def resp(p: SurgicalEQParams, freqs, sr: int = SR) -> np.ndarray:
    return frequency_response_db(p, sr, np.atleast_1d(np.asarray(freqs, dtype=np.float64)))


def band_effect(p: SurgicalEQParams, freqs, sr: int = SR) -> np.ndarray:
    """扣掉 High-pass 之後，peaking 段本身的響應(dB)。"""
    neutral = SurgicalEQParams(highpass_hz=p.highpass_hz)
    return resp(p, freqs, sr) - resp(neutral, freqs, sr)


def butter_hp_db(fc: float, freqs, sr: int = SR) -> np.ndarray:
    sos = butter(4, fc, btype="highpass", fs=sr, output="sos")
    _, h = sosfreqz(sos, worN=2 * np.pi * np.atleast_1d(freqs) / sr)
    return 20 * np.log10(np.abs(h))


def run_blocks(eq: SurgicalEQ, sig: np.ndarray, block: int = 512) -> np.ndarray:
    outs = [eq.process(sig[i:i + block]) for i in range(0, len(sig), block)]
    return np.concatenate(outs) if outs else np.zeros((0, sig.shape[1]), np.float32)


def rbj_bandwidth_oct(q: float, f0: float, sr: int = SR) -> float:
    """RBJ cookbook：peaking 的 Q 對應「半增益(dB)點之間」的頻寬（八度）。"""
    w0 = 2 * math.pi * f0 / sr
    return 2 / math.log(2) * math.asinh(1 / (2 * q)) * math.sin(w0) / w0


def measured_bandwidth_oct(p: SurgicalEQParams, f0: float, gain_db: float) -> float:
    freqs = np.geomspace(f0 / 16, min(f0 * 16, SR / 2 * 0.99), 20000)
    eff = band_effect(p, freqs)
    above = np.where(eff >= gain_db / 2)[0] if gain_db > 0 else np.where(eff <= gain_db / 2)[0]
    return float(np.log2(freqs[above[-1]] / freqs[above[0]]))


print("── 1. 增益全 0 → 三段 peaking 直通，只剩 High-pass ──")
freqs = np.geomspace(20, 20000, 400)
neutral = SurgicalEQParams()
dev = float(np.abs(resp(neutral, freqs) - butter_hp_db(DEFAULT_HIGHPASS_HZ, freqs)).max())
check(dev < 1e-9, f"中性響應 = 純 4 階高通（最大差 {dev:.1e} dB）")
check(float(np.abs(resp(neutral, freqs[freqs >= 1000])).max()) < 0.001, "1kHz 以上完全平坦（< 0.001 dB）")
check(is_bypassed(neutral), "增益全 0 → is_bypassed() 為真（High-pass 不算主動效果）")

print("\n── 2. 即時處理器的實際響應 = frequency_response_db()（曲線圖那條）──")
p2 = SurgicalEQParams(highpass_hz=90, mud_hz=230, mud_gain_db=-5, mud_q=2.0,
                      nasal_hz=700, nasal_gain_db=4, nasal_q=0.7,
                      attack_hz=3500, attack_gain_db=-6, attack_q=3.0)
n = 1 << 16
impulse = np.zeros((n, 2), np.float32)
impulse[0] = 1.0
ir = run_blocks(SurgicalEQ(SR, p2), impulse, 512)[:, 0].astype(np.float64)
spec_freqs = np.fft.rfftfreq(n, 1 / SR)
measured = 20 * np.log10(np.abs(np.fft.rfft(ir)) + 1e-12)
probe = [60, 100, 230, 400, 700, 1500, 3500, 8000, 16000]
idx = [int(np.argmin(np.abs(spec_freqs - f))) for f in probe]
diff = float(np.abs(measured[idx] - resp(p2, spec_freqs[idx])).max())
check(diff < 0.05, f"逐 512 block 處理的脈衝響應 vs 曲線公式：{len(probe)} 個頻率最大差 {diff:.3f} dB")

print("\n── 3. 各頻段中心頻率增益準度（範圍頭中尾 × ±12／±6dB × Q 0.3／1／5）──")
worst = 0.0
for name, (prefix, (lo, hi)) in BANDS.items():
    for f0 in (lo, (lo + hi) / 2, hi):
        for gain in (-12.0, 12.0, -6.0, 6.0, -3.0):
            for q in (EQ_Q_RANGE[0], 1.0, EQ_Q_RANGE[1]):
                p = SurgicalEQParams(**{f"{prefix}_hz": f0, f"{prefix}_gain_db": gain, f"{prefix}_q": q})
                worst = max(worst, abs(float(band_effect(p, f0)[0]) - gain))
check(worst < 0.05, f"3 段 × 3 頻率 × 5 增益 × 3 Q：中心頻率最大誤差 {worst:.4f} dB")
for name, (prefix, (lo, hi)) in BANDS.items():
    f0 = (lo + hi) / 2
    p = SurgicalEQParams(**{f"{prefix}_hz": f0, f"{prefix}_gain_db": 6.0})
    far = float(np.abs(band_effect(p, [f0 / 16, min(f0 * 16, 20000)])).max())
    check(far < 0.3, f"{name} +6dB @ {f0:.0f}Hz：±4 個八度外只剩 {far:.2f} dB（只動自己的頻段）")

print("\n── 4. bell 對稱、Q 決定頻寬 ──")
plus = SurgicalEQParams(nasal_gain_db=6.0, nasal_q=1.5)
minus = SurgicalEQParams(nasal_gain_db=-6.0, nasal_q=1.5)
sym = float(np.abs(band_effect(plus, freqs) + band_effect(minus, freqs)).max())
check(sym < 1e-9, f"+6dB 跟 -6dB 的響應互為倒數（相加最大 {sym:.1e} dB）")
for q in (0.5, 1.0, 2.0, 4.0):
    p = SurgicalEQParams(nasal_hz=650.0, nasal_gain_db=6.0, nasal_q=q)
    got, want = measured_bandwidth_oct(p, 650.0, 6.0), rbj_bandwidth_oct(q, 650.0)
    check(abs(got - want) / want < 0.03, f"Q {q}：半增益頻寬 {got:.3f} 八度（RBJ 公式 {want:.3f}）")
wide = float(band_effect(SurgicalEQParams(nasal_hz=650.0, nasal_gain_db=6.0, nasal_q=0.5), 975.0)[0])
narrow = float(band_effect(SurgicalEQParams(nasal_hz=650.0, nasal_gain_db=6.0, nasal_q=4.0), 975.0)[0])
check(wide > narrow + 2.0, f"650Hz 提升時 975Hz 處：Q 0.5 → {wide:.2f}dB > Q 4 → {narrow:.2f}dB")

print("\n── 5. High-pass（建議 60~100Hz）：截止 -3dB、24dB/oct、不受增益影響 ──")
for fc in (HIGHPASS_RANGE_HZ[0], DEFAULT_HIGHPASS_HZ, HIGHPASS_RANGE_HZ[1]):
    p = SurgicalEQParams(highpass_hz=fc)
    at_fc, half, quarter, double = (float(v) for v in resp(p, [fc, fc / 2, fc / 4, fc * 2]))
    check(abs(at_fc + 3.01) < 0.05, f"{fc:.0f}Hz：截止點 {at_fc:.2f} dB（-3.01）")
    check(abs((quarter - half) + 24.0) < 1.0, f"{fc:.0f}Hz：fc/4 比 fc/2 低 {half - quarter:.1f} dB（4 階 ≈ 24dB/oct）")
    check(double > -0.05, f"{fc:.0f}Hz：2×fc 處 {double:.3f} dB（通帶幾乎不動）")
shaped = dict(mud_gain_db=-6.0, nasal_gain_db=6.0, attack_gain_db=6.0)
hp_shift = float(np.abs(band_effect(SurgicalEQParams(highpass_hz=80, **shaped), freqs)
                        - band_effect(SurgicalEQParams(highpass_hz=120, **shaped), freqs)).max())
check(hp_shift < 1e-9, f"High-pass 跟三段 peaking 互相獨立：改截止頻率，peaking 響應最大變化 {hp_shift:.1e} dB")

print("\n── 6. 三段一起調：串接後的 dB 響應 = 各段相加，方向正確 ──")
# 頻率寫死、彼此隔遠一點（250／650／4000，2026-12-01 前的預設）：這裡驗的是濾波器數學，不是預設位置
spread = dict(mud_hz=250.0, nasal_hz=650.0, attack_hz=4000.0)
p6 = SurgicalEQParams(mud_gain_db=-6.0, nasal_gain_db=4.0, attack_gain_db=-5.0, **spread)
alone = sum(band_effect(SurgicalEQParams(**{f"{prefix}_gain_db": g}, **spread), freqs)
            for prefix, g in (("mud", -6.0), ("nasal", 4.0), ("attack", -5.0)))
add_err = float(np.abs(band_effect(p6, freqs) - alone).max())
check(add_err < 1e-9, f"三段一起調的響應 = 各段單獨響應相加（最大差 {add_err:.1e} dB）")
m, na, at = (float(v) for v in band_effect(p6, [250.0, 650.0, 4000.0]))
check(m < -4 and na > 2 and at < -4, f"各中心頻率方向正確：Mud {m:+.2f}／Nasal {na:+.2f}／Attack {at:+.2f} dB")
leak = float(band_effect(SurgicalEQParams(mud_gain_db=-6.0), DEFAULT_NASAL_HZ)[0])
print(f"   （預設位置 Q 1.0 時頻段會互相疊到：Band 2 -6dB 在 Band 3 的 {DEFAULT_NASAL_HZ:g}Hz 還有 {leak:.2f} dB，"
      "屬 bell 正常行為）")
check(not is_bypassed(p6), "有任一段增益 ≠ 0 → is_bypassed() 為假")

print("\n── 7. 即時處理器：旁通、reset、blocksize、換參數、聲道數 ──")
rng = np.random.default_rng(20261025)
noise = (rng.standard_normal((16384, 2)) * 0.3).astype(np.float32)
off = SurgicalEQ(SR, SurgicalEQParams(enabled=False, mud_gain_db=-6, attack_gain_db=6))
check(np.array_equal(run_blocks(off, noise), noise), "enabled=False → 輸出跟輸入逐 sample 相同")
check(is_bypassed(SurgicalEQParams(enabled=False, mud_gain_db=-6)), "enabled=False → is_bypassed() 為真")
outs = [run_blocks(SurgicalEQ(SR, p2), noise, b) for b in (64, 512, 1024)]
bdiff = max(float(np.abs(outs[0] - o).max()) for o in outs[1:])
check(bdiff < 1e-6, f"64／512／1024 blocksize 最大差 {bdiff:.1e}（zi 延續正確）")
eq = SurgicalEQ(SR, p2)
run_blocks(eq, noise)
eq.reset()
after_reset = run_blocks(eq, noise[:4096])
fresh = run_blocks(SurgicalEQ(SR, p2), noise[:4096])
check(np.array_equal(after_reset, fresh), "reset() 後的輸出跟全新處理器完全相同（沒有殘留濾波器記憶）")
eq = SurgicalEQ(SR)
bad, peak = 0, 0.0
for i in range(200):
    if i % 10 == 0:
        kw = {"highpass_hz": float(rng.uniform(*HIGHPASS_RANGE_HZ))}
        for prefix, (lo, hi) in BANDS.values():
            kw[f"{prefix}_hz"] = float(rng.uniform(lo, hi))
            kw[f"{prefix}_gain_db"] = float(rng.uniform(*EQ_GAIN_RANGE_DB))
            kw[f"{prefix}_q"] = float(rng.uniform(*EQ_Q_RANGE))
        eq.set_params(SurgicalEQParams(**kw))
    out = eq.process((rng.standard_normal((512, 2)) * 0.3).astype(np.float32))
    bad += int(not np.all(np.isfinite(out)))
    peak = max(peak, float(np.abs(out).max()))
check(bad == 0 and peak < 8.0, f"200 個 block 每 10 個換一次隨機參數（增益到 ±12dB）：壞 {bad} 個、峰值 {peak:.2f}")
eq = SurgicalEQ(SR, p2)
ok = eq.process(noise[:512, :1]).shape == (512, 1) and eq.process(noise[:512]).shape == (512, 2)
check(ok, "單聲道 block 之後換雙聲道 → 正常處理（濾波器狀態跟著聲道數重配）")
check(SurgicalEQ(SR).process(np.zeros((0, 2), np.float32)).shape == (0, 2), "空 block 原樣傳回")

print("\n── 8. 不同取樣率：中心頻率增益、高通截止點一樣準 ──")
for sr in (22050, 48000, 96000):
    p = SurgicalEQParams(attack_hz=5000.0, attack_gain_db=6.0, attack_q=1.0, highpass_hz=120.0)
    gain = float(band_effect(p, 5000.0, sr)[0])
    hp = float(resp(SurgicalEQParams(highpass_hz=120.0), 120.0, sr)[0])
    check(abs(gain - 6.0) < 0.05 and abs(hp + 3.01) < 0.05, f"{sr}Hz：Attack 5kHz {gain:.3f} dB、高通 120Hz {hp:.2f} dB")

print("\n── 9. 效能 ──")
eq = SurgicalEQ(SR, p2)
blk = noise[:512]
for _ in range(20):
    eq.process(blk)
t0 = time.perf_counter()
for _ in range(500):
    eq.process(blk)
ms = (time.perf_counter() - t0) / 500 * 1000
check(ms < BUDGET_MS * 0.05, f"每 block ≈ {ms:.3f}ms（上限預算 {BUDGET_MS:.1f}ms 的 5%）")

print("\n── 10. 常數／預設值 ──")
# 2026-12-01 使用者：曲線上的建議範圍改成 80 以下／80~200／200~500／500~1000，四個 Band 一段一個
check(HIGHPASS_RANGE_HZ == (60.0, 100.0) and MUD_FREQ_RANGE_HZ == (80.0, 200.0)
      and NASAL_FREQ_RANGE_HZ == (200.0, 500.0) and ATTACK_FREQ_RANGE_HZ == (500.0, 1000.0),
      "建議範圍：Band 1（高通）60~100、Band 2 80~200、Band 3 200~500、Band 4 500~1000 Hz")
check(EQ_GAIN_RANGE_DB == (-12.0, 12.0) and EQ_Q_RANGE == (0.3, 5.0), "增益 ±12dB（2026-10-27 從 ±6 放寬）、Q 0.3~5.0")
d = SurgicalEQParams()
check((d.highpass_hz, d.mud_hz, d.nasal_hz, d.attack_hz) == (80.0, 125.0, 315.0, 700.0)
      and d.mud_q == d.nasal_q == d.attack_q == DEFAULT_Q == 1.0 and d.enabled,
      "預設：80／125／315／700 Hz（一段一個）、Q 1.0、增益 0、開啟")
check(SURGICAL_EQ_NODE_NAMES == {"highpass": "Band 1", "mud": "Band 2", "nasal": "Band 3", "attack": "Band 4"},
      "節點名稱：Band 1～4")

print()
if _fails:
    print(f"❌ {len(_fails)} 項失敗：")
    for m in _fails:
        print("   -", m)
    sys.exit(1)
print("✅ 全部通過")
