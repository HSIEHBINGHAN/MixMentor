"""Reverb（流程4）DSP＋引擎整合驗證。在專案根目錄執行：
    python tools/reverb_dsp_test.py            (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

驗證的是**正確性／關係性**，不是聽感校準（IR 的 RT60／頻譜形狀／混響量對照曲線都要拿
真人聲回來 A/B 調，見 CLAUDE.md 流程4 小節）：
  - 分塊卷積器跟 `scipy.signal.fftconvolve` 逐 sample 一致（所有 Buffer Size）、延遲公式
  - 三種空間的 IR：決定性、人聲頻段單位增益、RT60 與頻譜形狀符合設計、左右去相關
  - 混響量→增益對照、旁通（混響量 0）= bit-transparent
  - 旁通軌道結構：乾訊號原封不動、濕訊號 = mono send → pre-delay → 卷積 → ×混響量
  - pre-delay 精準（整數 sample 平移）、各 Buffer Size 結果一致、改 pre-delay／混響量不 click
  - 切換空間類型（交叉淡化後等同全新的該類型）、尾巴衰減與 `tail_active()`、`reset()`
  - 效能
  - 引擎整合：人聲播完後尾巴繼續響、seek／停止重播不串舊尾巴、靜音取消、推桿乾濕一起、
    混響量 0 與沒有 Reverb 完全相同、offset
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
from scipy.signal import butter, fftconvolve, sosfilt  # noqa: E402

from ui import effects as fx  # noqa: E402
from ui.effects import (  # noqa: E402
    DEFAULT_REVERB_AMOUNT,
    DEFAULT_REVERB_PRE_DELAY_MS,
    DEFAULT_REVERB_TYPE,
    REVERB_PRE_DELAY_RANGE_MS,
    REVERB_TYPES,
    Reverb,
    ReverbParams,
    is_reverb_bypassed,
    reverb_impulse_response,
    reverb_return_gain,
)
from ui.playback_engine import MIN_LEVEL_DB, PlaybackEngine  # noqa: E402

SR = 44100
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def noise(seconds: float, amp: float = 0.1, seed: int = 0, channels: int = 2) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return (rng.standard_normal((int(seconds * SR), channels)) * amp).astype(np.float32)


def run_blocks(rv: Reverb, sig: np.ndarray, block: int = 512) -> np.ndarray:
    """分 block 跑過 rv（最後不足的補零到整 block），回傳串接後的輸出（長度同 sig）。"""
    n = sig.shape[0]
    pad = (-n) % block
    if pad:
        sig = np.concatenate([sig, np.zeros((pad, sig.shape[1]), np.float32)])
    outs = [rv.process(sig[i : i + block]) for i in range(0, sig.shape[0], block)]
    return np.concatenate(outs)[:n]


def rt60(ir: np.ndarray, fc: float, sr: int = SR) -> float:
    """倍頻帶 RT60：Schroeder 反向積分，取 -5~-25dB 區段外推到 -60dB。"""
    lo, hi = fc / np.sqrt(2), min(fc * np.sqrt(2), sr / 2 * 0.98)
    sos = butter(4, [lo / (sr / 2), hi / (sr / 2)], btype="band", output="sos")
    h = sosfilt(sos, ir.astype(np.float64))
    edc = np.cumsum((h**2)[::-1])[::-1]
    edc_db = 10 * np.log10(edc / edc[0] + 1e-30)
    t = np.arange(len(h)) / sr
    i1, i2 = np.argmax(edc_db <= -5), np.argmax(edc_db <= -25)
    return -60.0 / np.polyfit(t[i1:i2], edc_db[i1:i2], 1)[0]


# ─────────────────────────────────────────────────────────────────────────
print("── 1. 分塊卷積器：對照 scipy.signal.fftconvolve、延遲公式 ──")
x = noise(1.5, 0.1, seed=1, channels=1)[:, 0]
worst = 0.0
for kind in REVERB_TYPES:
    ir = reverb_impulse_response(kind, SR)
    ref = np.stack([fftconvolve(x.astype(np.float64), ir[c].astype(np.float64))[: len(x)] for c in range(2)], 1)
    for n in (64, 128, 256, 512, 1000, 1024, 1500, 2048, 4096):
        conv = fx._PartitionedConvolver(ir, n)
        xp = np.pad(x, (0, 4 * n + conv.latency + 8192))
        y = np.concatenate([conv.process(xp[i : i + n]) for i in range(0, len(x) + conv.latency + n, n)])
        y = y[conv.latency : conv.latency + len(x)]
        worst = max(worst, float(np.abs(y - ref).max() / np.abs(ref).max()))
check(worst < 1e-5, f"3 種空間 × 9 種 Buffer Size，相對誤差最大 {worst:.2e}（float32 精度）")

ir = reverb_impulse_response("hall", SR)
conv = fx._PartitionedConvolver(ir, 512)
imp = np.zeros(512, np.float32)
imp[0] = 1.0
out = conv.process(imp)
check(conv.latency == 0 and np.allclose(out[:8, 0], ir[0, :8], atol=1e-6),
      "callback = 分塊大小（512）→ 零延遲：impulse 的第 0 個 sample 就是 IR 的第 0 個 sample")
conv = fx._PartitionedConvolver(ir, 64)
out = np.concatenate([conv.process(np.concatenate([imp[:64]]) if i == 0 else np.zeros(64, np.float32))
                      for i in range(8)])
first = int(np.argmax(np.abs(out[:, 0]) > 0))
check(conv.latency == 192 and first >= 192 and np.allclose(out[192:200, 0], ir[0, :8], atol=1e-6),
      f"callback 64 < 最小分塊 256 → 固定延遲 192：IR 從第 {first} 個 sample 開始，公式 hop-gcd(N,hop)")

# ─────────────────────────────────────────────────────────────────────────
print("\n── 2. 三種空間的脈衝響應 ──")
for kind in REVERB_TYPES:
    fx._REVERB_IR_CACHE.pop((kind, SR), None)
    a = fx._synth_reverb_ir(kind, SR)
    b = fx._synth_reverb_ir(kind, SR)
    check(np.array_equal(a, b) and a.dtype == np.float32 and a.shape[0] == 2,
          f"{kind}: 決定性（兩次合成逐 sample 相同）、float32、雙聲道、長度 {a.shape[1] / SR:.2f}s")
    power = np.abs(np.fft.rfft(a.astype(np.float64), axis=1)) ** 2
    f = np.fft.rfftfreq(a.shape[1], 1 / SR)
    band = (f >= 300) & (f <= 3000)
    check(abs(power[:, band].mean() - 1.0) < 0.02,
          f"{kind}: 人聲頻段(300~3kHz)平均功率增益 = {power[:, band].mean():.3f}（單位增益）")
    corr = float(np.corrcoef(a[0], a[1])[0, 1])
    check(abs(corr) < 0.1, f"{kind}: 左右聲道去相關（corr={corr:+.3f}），自然有寬度")
    check(bool(np.all(np.isfinite(a))) and float(np.abs(a).max()) < 0.2, f"{kind}: 無 NaN、峰值 {np.abs(a).max():.3f}")

ir_p, ir_r, ir_h = (reverb_impulse_response(k, SR) for k in ("plate", "room", "hall"))
rt = {k: {fc: rt60(ir_[0], fc) for fc in (250, 500, 1000, 2000, 4000, 8000)}
      for k, ir_ in (("plate", ir_p), ("room", ir_r), ("hall", ir_h))}
mid = {k: float(np.mean([v[500], v[1000], v[2000]])) for k, v in rt.items()}
print(f"      中頻 RT60：PLATE {mid['plate']:.2f}s  ROOM {mid['room']:.2f}s  HALL {mid['hall']:.2f}s")
check(mid["hall"] > mid["plate"] > mid["room"], "RT60 順序：HALL > PLATE > ROOM")
check(1.5 < mid["plate"] < 2.4 and 0.3 < mid["room"] < 0.6 and 1.9 < mid["hall"] < 3.0,
      "中頻 RT60 落在設計範圍（PLATE ~1.9／ROOM ~0.4／HALL ~2.4）")
check(rt["hall"][8000] < 0.6 * rt["hall"][1000] and rt["room"][8000] < 0.7 * rt["room"][1000],
      "高頻衰減比中頻快（HALL／ROOM 的 8kHz RT60 明顯較短＝空氣/牆面吸收）")
check(rt["plate"][4000] > 0.8 * rt["plate"][1000], "PLATE 高頻延伸（4kHz RT60 仍 > 中頻的 80%，明亮）")
early = {k: float((ir_[0].astype(np.float64) ** 2)[: int(0.05 * SR)].sum() / (ir_[0].astype(np.float64) ** 2).sum())
         for k, ir_ in (("plate", ir_p), ("room", ir_r), ("hall", ir_h))}
check(early["room"] > 0.5 and early["hall"] < 0.2,
      f"前 50ms 能量占比：ROOM {early['room']:.0%}（早期反射主導）／HALL {early['hall']:.0%}（慢慢長出來）")
room_peak = float(np.abs(ir_r[0, : int(0.040 * SR)]).max())
room_diffuse = float(ir_r[0, int(0.060 * SR) : int(0.200 * SR)].std())
check(room_peak > 4 * room_diffuse, f"ROOM 早期反射從擴散底噪凸出（{room_peak / room_diffuse:.1f}×）")
check(float(np.abs(ir_h[0, : int(0.008 * SR)]).max()) < 0.2 * float(np.abs(ir_h[0]).max()),
      "HALL 前 8ms 幾乎沒有能量（殘響延後才長出來）")
f = np.fft.rfftfreq(ir_p.shape[1], 1 / SR)
spec_p = np.abs(np.fft.rfft(ir_p[0].astype(np.float64))) ** 2
low = spec_p[(f > 40) & (f < 100)].mean() / spec_p[(f > 1000) & (f < 2000)].mean()
check(low < 0.02, f"內建 150Hz 高通：100Hz 以下比 1~2kHz 低 {10 * np.log10(1 / low):.0f}dB 以上")

# ─────────────────────────────────────────────────────────────────────────
print("\n── 3. 混響量 → 回送增益 ──")
check(reverb_return_gain(0.0) == 0.0 and reverb_return_gain(-1.0) == 0.0, "混響量 0（或負值）→ 恰好 0.0")
check(abs(reverb_return_gain(1.0) - 1.0) < 1e-9 and abs(reverb_return_gain(5.0) - 1.0) < 1e-9,
      "混響量 100（或超出）→ 0dB")
gains = [reverb_return_gain(a / 100) for a in range(1, 101)]
check(all(b > a for a, b in zip(gains, gains[1:])), "混響量越大，回送增益嚴格單調增加（1→100 逐格）")
db30 = 20 * np.log10(reverb_return_gain(0.3))
check(-20 < db30 < -16, f"混響量 30 → {db30:.1f}dB（人聲常見的「聽得到但不糊」）")
check(is_reverb_bypassed(ReverbParams(amount=0.0)) and not is_reverb_bypassed(ReverbParams(amount=0.01)),
      "is_reverb_bypassed：只看混響量是否為 0")
p = ReverbParams()
check(p.reverb_type == DEFAULT_REVERB_TYPE and p.amount == DEFAULT_REVERB_AMOUNT == 0.0
      and p.pre_delay_ms == DEFAULT_REVERB_PRE_DELAY_MS, f"預設值：{p}（aux send 預設不送）")

# ─────────────────────────────────────────────────────────────────────────
print("\n── 4. 混響量 0 → bit-transparent ──")
sig = noise(2.0, 0.3, seed=2)
for kind in REVERB_TYPES:
    rv = Reverb(SR, ReverbParams(kind, 0.0, 40.0), block_size=512)
    check(np.array_equal(run_blocks(rv, sig), sig), f"{kind}: 混響量 0 輸出跟輸入逐 sample 完全相同")

# ─────────────────────────────────────────────────────────────────────────
print("\n── 5. 旁通軌道結構：乾訊號原封不動，濕訊號 = send → pre-delay → 卷積 → ×混響量 ──")
imp = np.zeros((SR, 2), np.float32)
imp[100, :] = 0.5  # L=R → send(mono) = 0.5
for kind in REVERB_TYPES:
    rv = Reverb(SR, ReverbParams(kind, 1.0, 0.0), block_size=512)
    y = run_blocks(rv, imp)
    wet = y - imp
    ir = reverb_impulse_response(kind, SR)
    expect = np.zeros_like(imp)
    m = min(ir.shape[1], SR - 100)
    expect[100 : 100 + m] = 0.5 * ir[:, :m].T
    check(np.abs(wet - expect).max() < 1e-6,
          f"{kind}: 混響量 100、pre-delay 0 → 濕訊號 = 0.5 × IR（最大誤差 {np.abs(wet - expect).max():.1e}）")
sig = noise(1.0, 0.2, seed=3)
rv = Reverb(SR, ReverbParams("room", 0.6, 15.0), block_size=512)
y = run_blocks(rv, sig)
rv0 = Reverb(SR, ReverbParams("room", 1.0, 15.0), block_size=512)
w1 = run_blocks(rv0, sig) - sig
g = reverb_return_gain(0.6)
check(np.abs((y - sig) - g * w1).max() < 1e-6, f"濕訊號 ∝ 混響量回送增益（×{g:.3f}），乾訊號不受混響器影響")
# send 是左右合成的 mono：只有左聲道有訊號時，濕訊號左右一樣大（都是 mono send 的混響，只是 IR 左右不同）
left_only = np.zeros((SR // 2, 2), np.float32)
left_only[100, 0] = 1.0
rvl = Reverb(SR, ReverbParams("plate", 1.0, 0.0), block_size=512)
yl = run_blocks(rvl, left_only)
check(abs(yl[100, 1]) < 1e-9 and np.abs(yl[:, 1]).max() > 0.001,
      "只有左聲道有人聲時，右聲道的乾訊號仍是 0、但混響回送左右兩邊都有（send 是 mono 合成、IR 左右不同）")
mono = noise(0.5, 0.2, seed=4, channels=1)
rvm = Reverb(SR, ReverbParams("hall", 0.5, 20.0), block_size=512)
ym = run_blocks(rvm, mono)
check(ym.shape == mono.shape and np.all(np.isfinite(ym)) and not np.array_equal(ym, mono),
      "單聲道輸入也能處理（回送左右平均）")

# ─────────────────────────────────────────────────────────────────────────
print("\n── 6. Pre-delay ──")
imp = np.zeros((SR, 2), np.float32)
imp[50, :] = 0.5
for ms in (5.0, 20.0, 37.3, 100.0):
    r0 = Reverb(SR, ReverbParams("plate", 1.0, 0.0), block_size=512)
    r1 = Reverb(SR, ReverbParams("plate", 1.0, ms), block_size=512)
    w0 = run_blocks(r0, imp) - imp
    w1 = run_blocks(r1, imp) - imp
    d = int(round(ms * 0.001 * SR))
    check(np.abs(w1[d:] - w0[: len(w0) - d]).max() < 1e-6 and np.abs(w1[:d]).max() < 1e-7,
          f"pre-delay {ms:g}ms → 濕訊號精準平移 {d} samples，之前是零（FFT 捨入 < 1e-7）")
x = noise(1.0, 0.1, seed=5)
dry_same = np.array_equal(
    run_blocks(Reverb(SR, ReverbParams("hall", 0.0, 100.0), block_size=512), x), x
)
check(dry_same, "pre-delay 只延遲濕訊號：混響量 0 時乾訊號完全不動（即使 pre-delay=100ms）")

# 各 Buffer Size 結果一致（pre-delay ≥ 卷積器延遲時，延遲會被從 pre-delay 裡扣掉）
sig = noise(1.4, 0.15, seed=6)
sig = sig[:65536]
params = ReverbParams("hall", 0.7, 40.0)
ref = run_blocks(Reverb(SR, params, block_size=512), sig, 512)
worst = 0.0
for n in (64, 128, 256, 1000, 1024, 1500, 2048, 4096):
    sig_n = np.concatenate([sig, np.zeros((n * 3, 2), np.float32)])
    out = run_blocks(Reverb(SR, params, block_size=n), sig_n, n)[: len(sig)]
    worst = max(worst, float(np.abs(out - ref).max()))
check(worst < 1e-5, f"Buffer Size 64~4096（含非 2 的冪 1000/1500）輸出一致，最大差 {worst:.1e}（延遲已從 pre-delay 扣掉）")

# 改 pre-delay 不 click：直接看 send 延遲線的輸出（正弦波）
rv = Reverb(SR, ReverbParams("plate", 1.0, 10.0), block_size=512)
t = np.arange(512 * 6) / SR
sine = (0.5 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
outs = []
for i in range(6):
    d = int(round((10.0 if i < 3 else 73.0) * 0.001 * SR))
    outs.append(rv._delay(sine[i * 512 : (i + 1) * 512], d))
dly = np.concatenate(outs)
natural = 0.5 * 2 * np.pi * 440 / SR
jump = float(np.abs(np.diff(dly[400:])).max())
check(jump < 2.0 * natural, f"改 pre-delay（10→73ms）延遲線輸出最大跳變 {jump:.4f} < 2× 正弦波自然斜率 {natural:.4f}（交叉淡化，無 click）")

# 改混響量：濕訊號在該 block 內線性斜坡（沒有階梯）
sig = noise(0.6, 0.2, seed=7)
w_full = run_blocks(Reverb(SR, ReverbParams("room", 1.0, 0.0), block_size=512), sig) - sig
ra = Reverb(SR, ReverbParams("room", 0.2, 0.0), block_size=512)
outs = []
for i in range(0, 512 * 20, 512):
    if i == 512 * 10:
        ra.set_params(ReverbParams("room", 0.8, 0.0))
    outs.append(ra.process(sig[i : i + 512]))
ya = np.concatenate(outs)
wet_a = ya - sig[: 512 * 20]
g0, g1 = reverb_return_gain(0.2), reverb_return_gain(0.8)
expect = w_full[: 512 * 20].copy()
expect[: 512 * 10] *= g0
expect[512 * 10 : 512 * 11] *= np.linspace(g0, g1, 513, dtype=np.float32)[1:, None]
expect[512 * 11 :] *= g1
check(np.abs(wet_a - expect).max() < 1e-6, "改混響量（0.2→0.8）：切換那個 block 內線性斜坡，前後各自為常數增益")

# ─────────────────────────────────────────────────────────────────────────
print("\n── 7. 切換空間類型 ──")
sig = noise(1.2, 0.2, seed=8)
rv = Reverb(SR, ReverbParams("plate", 0.8, 0.0), block_size=512)
outs = []
switch_at = 512 * 20
for i in range(0, 512 * 40, 512):
    if i == switch_at:
        rv.set_params(ReverbParams("hall", 0.8, 0.0))
    outs.append(rv.process(sig[i : i + 512]))
y = np.concatenate(outs)
fresh = Reverb(SR, ReverbParams("hall", 0.8, 0.0), block_size=512)
outs2 = [fresh.process(sig[i : i + 512]) for i in range(switch_at, 512 * 40, 512)]
y2 = np.concatenate(outs2)
after = slice(512, None)  # 切換那個 block（交叉淡化）之後
check(np.abs(y[switch_at:][after] - y2[after]).max() < 1e-6,
      "切換 PLATE→HALL：交叉淡化那個 block 之後，輸出等同全新的 HALL（舊尾巴已清掉）")
check(np.all(np.isfinite(y)), "切換過程無 NaN")
rv_bad = Reverb(SR, ReverbParams("not-a-type", 0.5, 10.0), block_size=512)
check(np.all(np.isfinite(run_blocks(rv_bad, noise(0.3, 0.1, seed=9)))), "不認得的空間類型 → 退回預設，不 crash")

# ─────────────────────────────────────────────────────────────────────────
print("\n── 8. 尾巴、tail_active()、reset() ──")
burst = np.zeros((SR * 8, 2), np.float32)
burst[: SR // 4] = noise(0.25, 0.3, seed=10)
rv = Reverb(SR, ReverbParams("hall", 1.0, 20.0), block_size=512)
check(not rv.tail_active(), "還沒處理過任何訊號 → 沒有尾巴")
y = run_blocks(rv, burst)
wet = y - burst
sec = lambda a, b: float(np.sqrt((wet[int(a * SR) : int(b * SR)].astype(np.float64) ** 2).mean()))
e1, e2, e3 = sec(0.3, 0.8), sec(1.5, 2.0), sec(2.8, 3.3)
check(e1 > e2 > e3 > 0, f"輸入停止後尾巴持續衰減（RMS {e1:.4f} → {e2:.4f} → {e3:.4f}）")
db_per_s = 20 * np.log10(e3 / e1) / 2.5
check(-45 < db_per_s < -15, f"尾巴衰減速率 {db_per_s:.1f} dB/s（HALL RT60 ≈ 2.4s → 約 -25dB/s）")
check(not rv.tail_active() and np.array_equal(rv.process(np.zeros((512, 2), np.float32)), np.zeros((512, 2), np.float32)),
      "整條尾巴過去之後 tail_active()=False，且輸出恰好為零（省 CPU 路徑）")
check(np.abs(wet[int(0.25 * SR) + rv.tail_frames() :]).max() == 0.0,
      f"超過 tail_frames()（{rv.tail_frames() / SR:.2f}s）之後濕訊號恰好為零")
rv = Reverb(SR, ReverbParams("hall", 1.0, 20.0), block_size=512)
rv.process(noise(0.05, 0.3, seed=11)[:512])
check(rv.tail_active(), "有輸入之後 tail_active()=True")
rv.process(np.zeros((512, 2), np.float32))
check(rv.tail_active(), "輸入停止後尾巴還在響時 tail_active() 維持 True")
tail_before = rv.process(np.zeros((512, 2), np.float32))
rv.reset()
check(not rv.tail_active() and np.array_equal(rv.process(np.zeros((512, 2), np.float32)), np.zeros((512, 2), np.float32)),
      f"reset() 後尾巴立刻清空（reset 前仍有 {np.abs(tail_before).max():.4f}）")
rv = Reverb(SR, ReverbParams("plate", 0.5, 20.0), block_size=512)
a = run_blocks(rv, noise(0.3, 0.2, seed=12))
rv.reset()
b = run_blocks(rv, noise(0.3, 0.2, seed=12))
check(np.array_equal(a, b), "reset() 之後重跑同一段訊號，輸出跟第一次逐 sample 相同（狀態完全歸零）")

# ─────────────────────────────────────────────────────────────────────────
print("\n── 9. 壓力：隨機換參數、大訊號、無 NaN ──")
rng = np.random.default_rng(13)
rv = Reverb(SR, ReverbParams("plate", 0.5, 20.0), block_size=512)
ok, peak = True, 0.0
for i in range(300):
    if i % 7 == 0:
        rv.set_params(ReverbParams(str(rng.choice(REVERB_TYPES)), float(rng.uniform(0, 1)),
                                   float(rng.uniform(*REVERB_PRE_DELAY_RANGE_MS))))
    blk = (rng.standard_normal((512, 2)) * (0.9 if i % 11 == 0 else 0.05)).astype(np.float32)
    out = rv.process(blk)
    ok &= bool(np.all(np.isfinite(out))) and out.dtype == np.float32 and out.shape == blk.shape
    peak = max(peak, float(np.abs(out).max()))
check(ok, f"300 block 隨機換類型／混響量／pre-delay、含近滿幅訊號：無 NaN、dtype/shape 不變（峰值 {peak:.2f}）")

# ─────────────────────────────────────────────────────────────────────────
print("\n── 10. 效能（audio callback 預算：512/44.1k = 11.6ms）──")
for kind in REVERB_TYPES:
    for n in (128, 512, 1024):
        rv = Reverb(SR, ReverbParams(kind, 0.5, 30.0), block_size=n)
        blk = noise(n / SR, 0.1, seed=14)[:n]
        for _ in range(60):
            rv.process(blk)
        ts = []
        for _ in range(300):
            t0 = time.perf_counter()
            rv.process(blk)
            ts.append(time.perf_counter() - t0)
        ts = np.array(ts) * 1000
        budget = n / SR * 1000
        if n == 512 or kind == "hall":
            print(f"      {kind:5s} N={n:4d}: 平均 {ts.mean():.3f}ms  p99 {np.percentile(ts, 99):.3f}ms  最大 {ts.max():.3f}ms（預算 {budget:.1f}ms）")
        check(ts.mean() < 0.25 * budget and ts.max() < 0.6 * budget,
              f"{kind} N={n}: 平均 < 25% 預算、最大 < 60% 預算")

# ─────────────────────────────────────────────────────────────────────────
print("\n── 11. 引擎整合（PlaybackEngine._mix_block）──")
BLOCK = 512


def make_engine(vocal: np.ndarray, vocal_offset: float = 0.0, params: ReverbParams | None = None,
                inst_seconds: float = 8.0) -> PlaybackEngine:
    eng = PlaybackEngine(sample_rate=SR, blocksize=BLOCK)
    eng.load_track("instrumental", np.zeros((int(inst_seconds * SR), 2), np.float32), SR)
    eng.load_track("vocal", vocal, SR)
    eng.set_offset_sec("vocal", vocal_offset)
    if params is not None:
        eng.set_reverb_params("vocal", params)
    return eng


def render(eng: PlaybackEngine, start: float, seconds: float) -> np.ndarray:
    eng.seek(start)
    outs = []
    for _ in range(int(seconds * SR) // BLOCK):
        outs.append(eng._mix_block(BLOCK))
        eng._position += BLOCK
    return np.concatenate(outs)


vocal = np.zeros((2 * SR, 2), np.float32)
# 1.0~1.3s 的一段人聲，軌道 2.0s 結束。振幅要小：混響量 100% 時乾+濕的峰值會逼近 0dBFS，
# 引擎最後有 clip，對照用的獨立 Reverb 沒有，會被誤判成差異。
vocal[SR : SR + int(0.3 * SR)] = noise(0.3, 0.08, seed=15)
P = ReverbParams("hall", 1.0, 20.0)

eng = make_engine(vocal, params=P)
out = render(eng, 0.0, 7.0)
ref_in = np.concatenate([vocal, np.zeros((8 * SR - len(vocal), 2), np.float32)])
ref = run_blocks(Reverb(SR, P, block_size=BLOCK), ref_in, BLOCK)[: len(out)]
check(np.abs(out - ref).max() < 1e-6, f"引擎輸出 = 獨立跑 Reverb 的結果（人聲播完後尾巴持續到 ~5.4s），最大差 {np.abs(out - ref).max():.1e}")
t_end = 2 * SR
rms = lambda a, b: float(np.sqrt((out[int(a * SR) : int(b * SR)].astype(np.float64) ** 2).mean()))
tail, late = rms(2.0, 2.5), rms(3.5, 4.0)
check(tail > 5e-4 and late > 1e-5 and tail > late,
      f"人聲在 2.0s 結束後尾巴仍在響且持續衰減（2~2.5s RMS {tail:.1e}、3.5~4s RMS {late:.1e}）")
check(np.abs(out[int(5.6 * SR) :]).max() == 0.0, "整條尾巴（~3.5s）響完後引擎輸出恰好為零")

eng_dry = make_engine(vocal)
check(np.abs(render(eng_dry, 0.0, 7.0)[t_end + SR :]).max() == 0.0, "對照：沒有 Reverb 時人聲結束後就是靜音（尾巴確實是 Reverb 加的）")

eng0 = make_engine(vocal, params=ReverbParams("hall", 0.0, 20.0))
check(np.array_equal(render(eng0, 0.0, 7.0), render(make_engine(vocal), 0.0, 7.0)),
      "混響量 0 的引擎輸出 = 沒有 Reverb 的引擎輸出（逐 sample 相同）")

# seek：不串舊尾巴
eng = make_engine(vocal, params=P)
render(eng, 0.0, 1.5)  # 播到 1.5s（人聲段中間）→ 尾巴正響
eng.seek(4.0)  # 跳到人聲結束很久之後
z = eng._mix_block(BLOCK)
check(np.abs(z).max() == 0.0 and eng.get_level_db("vocal") == MIN_LEVEL_DB,
      "播到人聲中間 seek 到人聲結束之後 → 舊尾巴不會串過去（輸出靜音）")
eng = make_engine(vocal, params=P)
render(eng, 0.0, 1.8)
a = render(eng, 1.0, 1.2)  # seek 回人聲開頭附近
b = render(make_engine(vocal, params=P), 1.0, 1.2)
check(np.array_equal(a, b), "seek 回 1.0s 重播：輸出跟全新引擎從 1.0s 播完全相同（舊尾巴被清掉）")

# 停止重播
eng = make_engine(vocal, params=P)
first = render(eng, 0.0, 4.0)
eng.stop()
second = render(eng, 0.0, 4.0)
check(np.array_equal(first, second), "停止後從頭重播：兩次輸出逐 sample 相同（沒有舊尾巴殘留）")

# 靜音再取消
eng = make_engine(vocal, params=P)
render(eng, 0.0, 1.5)
eng.set_muted("vocal", True)
for _ in range(10):
    eng._mix_block(BLOCK)
    eng._position += BLOCK
eng.set_muted("vocal", False)
pos_now = eng._position / SR
a = render(eng, pos_now, 0.8)
b = render(make_engine(vocal, params=P), pos_now, 0.8)
check(np.array_equal(a, b), "靜音一段時間後取消：不會突然冒出靜音前的舊尾巴（等同從該位置重新開始）")

# 音量推桿乾濕一起
eng_a = make_engine(vocal, params=P)
eng_b = make_engine(vocal, params=P)
eng_b.set_volume_db("vocal", -6.0)
oa, ob = render(eng_a, 0.0, 6.0), render(eng_b, 0.0, 6.0)
check(np.abs(ob - oa * (10 ** (-6 / 20))).max() < 1e-6, "音量推桿 -6dB：乾訊號與混響尾巴一起縮小（Reverb 在推桿之前）")

# offset：人聲整體後移 → 輸出整體平移
eng_o = make_engine(vocal, vocal_offset=0.75, params=P)
oo = render(eng_o, 0.0, 6.5)
shift = int(round(0.75 * SR))
base = render(make_engine(vocal, params=P), 0.0, 6.5)
check(np.abs(oo[shift:] - base[: len(base) - shift]).max() < 1e-5, "人聲拖曳 offset +0.75s：乾訊號與尾巴一起平移")

# tail-only 期間電平表有讀數、`set_reverb_params(None)` 移除
eng = make_engine(vocal, params=P)
render(eng, 0.0, 2.3)
eng._mix_block(BLOCK)
check(eng.get_level_db("vocal") > MIN_LEVEL_DB, f"人聲結束後尾巴期間電平表仍有讀數（{eng.get_level_db('vocal'):.1f} dB）")
eng.set_reverb_params("vocal", None)
check(eng._tracks["vocal"].reverb is None and np.abs(render(eng, 3.0, 0.5)).max() == 0.0,
      "set_reverb_params(None) 移除 Reverb（連尾巴一起）")

# 引擎 blocksize 與 Reverb 分塊對得上：不同 Buffer Size 的引擎結果一致
res = []
for bs in (256, 512, 1024):
    BLOCK = bs
    e = make_engine(vocal, params=ReverbParams("plate", 0.6, 30.0))
    res.append(render(e, 0.0, 3.0))
BLOCK = 512
n = min(len(r) for r in res)
check(max(np.abs(res[0][:n] - r[:n]).max() for r in res[1:]) < 1e-5, "引擎 Buffer Size 256／512／1024 的輸出一致")

print("\n── 12. 多執行緒壓力：audio callback 全速跑，同時另一條執行緒狂改參數／seek／靜音 ──")
import threading  # noqa: E402

eng = make_engine(vocal, params=ReverbParams("plate", 0.5, 20.0))
errors: list[BaseException] = []
bad_blocks = [0]
callbacks = [0]
stop_flag = threading.Event()


def audio_thread() -> None:
    outdata = np.zeros((BLOCK, 2), np.float32)
    try:
        while not stop_flag.is_set():
            try:
                eng._callback(outdata, BLOCK, None, None)
            except Exception as exc:  # sd.CallbackStop（播到結尾）是預期的，其餘才算錯
                if type(exc).__name__ != "CallbackStop":
                    raise
                eng._playing = True
                eng._position = 0
            callbacks[0] += 1
            if not np.all(np.isfinite(outdata)) or np.abs(outdata).max() > 1.0:
                bad_blocks[0] += 1
    except BaseException as exc:  # noqa: BLE001
        errors.append(exc)


th = threading.Thread(target=audio_thread, daemon=True)
eng._playing = True
th.start()
rng = np.random.default_rng(16)
t_end = time.perf_counter() + 3.0
switches = 0
while time.perf_counter() < t_end:
    r = rng.integers(0, 6)
    if r == 0:
        eng.set_reverb_params("vocal", ReverbParams(str(rng.choice(REVERB_TYPES)), float(rng.uniform(0, 1)),
                                                    float(rng.uniform(0, 100))))
        switches += 1
    elif r == 1:
        eng.seek(float(rng.uniform(0, 7)))
    elif r == 2:
        eng.set_muted("vocal", bool(rng.integers(0, 2)))
    elif r == 3:
        eng.set_volume_db("vocal", float(rng.uniform(-15, 15)))
    elif r == 4:
        eng.set_offset_sec("vocal", float(rng.uniform(-1, 2)))
    else:
        eng.set_reverb_params("vocal", ReverbParams("hall", float(rng.uniform(0, 1)), float(rng.uniform(0, 100))))
    time.sleep(0.002)
stop_flag.set()
th.join(timeout=5)
check(not errors, f"callback 執行緒沒有例外（{errors[:1]}）")
check(bad_blocks[0] == 0, f"{callbacks[0]} 個 callback、{switches} 次參數／類型切換：輸出全部有限且 ≤ 1.0（壞 block {bad_blocks[0]}）")
check(callbacks[0] > 100, f"壓力測試確實有跑（{callbacks[0]} 個 callback）")

print("\n── 13. 播到結尾的殘響緩衝（直接呼叫 _callback 模擬播放，不需要音效裝置）──")
from ui.playback_engine import END_BUFFER_SEC  # noqa: E402

BLOCK = 512
TOTAL = 2 * SR
expected_blocks = int(np.ceil((TOTAL + END_BUFFER_SEC * SR) / BLOCK))
plain_blocks = int(np.ceil(TOTAL / BLOCK))
end_vocal = np.zeros((TOTAL, 2), np.float32)
end_vocal[int(1.5 * SR) :] = noise(0.5, 0.08, seed=17)  # 人聲一路唱到全曲結尾
P_END = ReverbParams("hall", 0.6, 20.0)


def play_through(eng: PlaybackEngine, max_blocks: int = 2000, on_block=None):
    """模擬播放：反覆呼叫 _callback 直到它丟出 CallbackStop。回傳 (輸出, callback 次數, 是否自動停止)。"""
    outs, stopped = [], False
    outdata = np.zeros((BLOCK, 2), np.float32)
    eng._playing = True
    for i in range(max_blocks):
        try:
            eng._callback(outdata, BLOCK, None, None)
        except Exception as exc:
            if type(exc).__name__ != "CallbackStop":
                raise
            stopped = True
        outs.append(outdata.copy())
        if on_block is not None:
            on_block(i)
        if stopped or not eng._playing:
            break
    return np.concatenate(outs), len(outs), stopped


eng = make_engine(end_vocal, params=P_END, inst_seconds=2.0)
check(abs(eng.total_seconds() - 2.0) < 1e-9, "測試設定：全曲 2.0s、人聲一路唱到結尾")
max_pos = [0.0]
out, n, stopped = play_through(eng, on_block=lambda i: max_pos.__setitem__(0, max(max_pos[0], eng.position_seconds())))
check(stopped and not eng.is_playing() and n == expected_blocks,
      f"開了 Reverb：播完全曲後多播 {END_BUFFER_SEC:g}s 才自動停止（{n} 個 callback ＝ {n * BLOCK / SR:.2f}s，預期 {expected_blocks}）")
ref_in = np.concatenate([end_vocal, np.zeros((n * BLOCK - TOTAL, 2), np.float32)])
ref = run_blocks(Reverb(SR, P_END, block_size=BLOCK), ref_in, BLOCK)
check(np.abs(out - ref).max() < 1e-6, f"緩衝期間的輸出 = 獨立跑 Reverb 的結果（尾巴完整，最大差 {np.abs(out - ref).max():.1e}）")
rms = lambda a, b: float(np.sqrt((out[int(a * SR) : int(b * SR)].astype(np.float64) ** 2).mean()))
check(rms(2.0, 2.5) > 1e-3 and rms(2.0, 2.5) > rms(3.0, 3.5) > 0,
      f"結尾之後尾巴仍在響且持續衰減（2~2.5s RMS {rms(2.0, 2.5):.1e}、3~3.5s RMS {rms(3.0, 3.5):.1e}）")
check(max_pos[0] <= 2.0 + 1e-9 and eng.position_seconds() == 2.0 and eng._position == TOTAL and eng._tail_end_frame is None,
      f"緩衝期間 position_seconds() 夾在全長（最大 {max_pos[0]:.3f}s）；自動停止後位置收回結尾、旗標清掉")

# 沒有 Reverb／混響量 0／靜音／尾巴早已結束 → 跟以前一樣在結尾當場停
for label, e in (
    ("沒有 Reverb", make_engine(end_vocal, inst_seconds=2.0)),
    ("混響量 0", make_engine(end_vocal, params=ReverbParams("hall", 0.0, 20.0), inst_seconds=2.0)),
):
    _, n2, st2 = play_through(e)
    check(st2 and n2 == plain_blocks, f"{label}：在結尾當場停（{n2} 個 callback，預期 {plain_blocks}）、沒有多餘的 5 秒")
e = make_engine(end_vocal, params=P_END, inst_seconds=2.0)
e.set_muted("vocal", True)
_, n2, st2 = play_through(e)
check(st2 and n2 == plain_blocks, "人聲靜音：沒有尾巴可響 → 在結尾當場停")
early = np.zeros((2 * SR, 2), np.float32)
early[int(0.2 * SR) : int(0.5 * SR)] = noise(0.3, 0.08, seed=18)  # 人聲早就唱完，尾巴在全曲結尾前已經響完
e = make_engine(early, params=P_END, inst_seconds=9.0)
_, n2, st2 = play_through(e)
check(st2 and n2 == int(np.ceil(9.0 * SR / BLOCK)),
      f"尾巴在全曲結尾前就已經響完（人聲 0.5s 唱完、全曲 9s）→ 在結尾當場停（{n2} 個 callback）")

# 使用者按暫停：照原樣當場停；緩衝中暫停再繼續，位置連續、尾巴接著響完，結果跟沒暫停過逐 sample 相同
eng_a = make_engine(end_vocal, params=P_END, inst_seconds=2.0)
base_out, _, _ = play_through(eng_a)
eng_b = make_engine(end_vocal, params=P_END, inst_seconds=2.0)
part1, n1, st1 = play_through(eng_b, max_blocks=int((TOTAL + 2 * SR) / BLOCK))  # 播到結尾後 2s（緩衝中）
check(not st1 and eng_b._tail_end_frame is not None and eng_b.is_playing(), "緩衝期間：還在播放、緩衝旗標已設定")
eng_b.pause()
check(not eng_b.is_playing() and eng_b.position_seconds() == 2.0 and eng_b._tail_end_frame is not None,
      "緩衝中使用者按暫停：當場停止（pause() 不走緩衝），位置顯示在結尾")
part2, n2, st2 = play_through(eng_b)
check(st2 and np.array_equal(np.concatenate([part1, part2]), base_out),
      "暫停後繼續：尾巴接著響完，整段輸出跟沒暫停過逐 sample 相同")
# 沒進緩衝時按暫停＝原樣（位置不動、不啟動任何緩衝）
eng_c = make_engine(end_vocal, params=P_END, inst_seconds=2.0)
play_through(eng_c, max_blocks=40)
eng_c.pause()
check(not eng_c.is_playing() and eng_c._tail_end_frame is None and eng_c._position == 40 * BLOCK,
      "播放中途按暫停：當場停、位置不動、沒有緩衝")

# 自動停止後重新按播放（位置在結尾）：跟以前一樣當場停，不會憑空多播 5 秒靜音
eng_d = make_engine(end_vocal, params=P_END, inst_seconds=2.0)
play_through(eng_d)
_, n3, st3 = play_through(eng_d)
check(st3 and n3 == 1 and eng_d._tail_end_frame is None, "自動停止後再按播放（位置在結尾）：當場停（1 個 callback），不進緩衝")

# 緩衝中 seek：緩衝作廢、從新位置正常播、再播到結尾會重新進緩衝
eng_e = make_engine(end_vocal, params=P_END, inst_seconds=2.0)
play_through(eng_e, max_blocks=int((TOTAL + SR) / BLOCK))
eng_e.seek(1.0)
check(eng_e._tail_end_frame is None and abs(eng_e.position_seconds() - 1.0) < 1e-9, "緩衝中 seek：緩衝旗標作廢、位置跳到新位置")
_, n4, st4 = play_through(eng_e)
want = int(np.ceil((TOTAL + END_BUFFER_SEC * SR - SR) / BLOCK))
check(st4 and abs(n4 - want) <= 1, f"seek 後繼續播到結尾：重新進緩衝再停（{n4} 個 callback，預期 ≈{want}）")
# stop() 清掉緩衝旗標
eng_f = make_engine(end_vocal, params=P_END, inst_seconds=2.0)
play_through(eng_f, max_blocks=int((TOTAL + SR) / BLOCK))
eng_f.stop()
check(eng_f._tail_end_frame is None and eng_f._position == 0, "stop()：緩衝旗標清掉、位置歸零")

print()
if _fails:
    print(f"❌ {len(_fails)} 項失敗")
    for m in _fails:
        print("   -", m)
    sys.exit(1)
print("✅ Reverb DSP／引擎整合驗證全部通過")
