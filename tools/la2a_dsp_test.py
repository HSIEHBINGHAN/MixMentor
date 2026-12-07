"""LA-2A 風格光學壓縮器（LA2A，流程6）DSP 合成訊號驗證。在專案根目錄執行：
    python tools/la2a_dsp_test.py            (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

驗證的是**關係性/正確性**，不是聽感校準（門檻/膝點/release 時間常數都要拿真人聲
回來調，見 CLAUDE.md 流程6 小節）：
  - 旁通 = bit-transparent passthrough（＋輸出電平仍量測）
  - 增益衰減隨 Peak Reduction 單調增加
  - Limit 模式比 Compress 壓得更兇（同 Peak Reduction／同輸入）
  - attack ~10ms：突然變大聲 → 數十 ms 內逼近目標衰減
  - 雙段 release：突發過後前段回復快、尾巴回復慢
  - program-dependent：壓得久 → release 尾巴更長
  - makeup gain 有套用
  - 連續多 block 無 NaN/有界、換參數不炸、512↔1024 blocksize 一致
  - 效能（一個 block 遠低於播放預算）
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

from ui.effects import (  # noqa: E402
    DEFAULT_LA2A_GAIN_DB,
    DEFAULT_LA2A_MODE,
    DEFAULT_LA2A_PEAK_REDUCTION,
    LA2A_GAIN_RANGE_DB,
    LA2A_MODES,
    LA2A,
    LA2AParams,
    is_la2a_bypassed,
)

SR = 44100
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def tone(seconds: float, amp: float, freq: float = 220.0, sr: int = SR) -> np.ndarray:
    n = int(seconds * sr)
    t = np.arange(n) / sr
    sig = (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    return np.stack([sig, sig], axis=1)


def run_blocks(la: LA2A, sig: np.ndarray, block: int = 512) -> np.ndarray:
    """把 sig 分 block 跑過 la，回傳串接後的輸出。"""
    outs = [la.process(sig[i:i + block]) for i in range(0, len(sig), block)]
    return np.concatenate(outs) if outs else np.zeros((0, sig.shape[1]), np.float32)


def gr_envelope(la: LA2A, sig: np.ndarray, hop: int = 64) -> np.ndarray:
    """逐小塊跑過 la，回傳每小塊結束後的即時增益衰減(dB) —— 用來看 release 曲線。"""
    env = []
    for i in range(0, len(sig), hop):
        la.process(sig[i:i + hop])
        env.append(la._gr_db)  # 私有狀態：測試直接讀即時衰減量
    return np.asarray(env)


print("── 1. 旁通（enabled=False）→ bit-transparent，輸出電平仍量測 ──")
la = LA2A(SR, LA2AParams(enabled=False, peak_reduction=1.0, gain_db=6.0))
x = tone(0.2, 0.4)
y = run_blocks(la, x)
check(np.array_equal(y, x), "旁通輸出跟輸入逐 sample 完全相同")
check(la.gain_reduction_db() == 0.0, "旁通時 gain_reduction_db() == 0")
check(-12.0 < la.output_level_db() < 0.0, f"旁通仍量測輸出電平（{la.output_level_db():.2f} dBFS）")

print("\n── 2. 增益衰減隨 Peak Reduction 單調增加（同一段熱訊號）──")
grs = []
for pr in (0.0, 0.2, 0.4, 0.6, 0.8, 1.0):
    la = LA2A(SR, LA2AParams(peak_reduction=pr, gain_db=0.0))
    run_blocks(la, tone(0.4, 0.5))
    grs.append(la._gr_db)
print("   pr 0→1 的 GR：", [f"{g:.1f}" for g in grs])
check(all(b >= a - 0.05 for a, b in zip(grs, grs[1:])), "GR 隨 pr 單調不減")
check(grs[-1] > grs[0] + 3.0, f"pr=1 的 GR（{grs[-1]:.1f}）比 pr=0（{grs[0]:.1f}）明顯多")

print("\n── 3. Limit 模式比 Compress 壓得更兇（同 pr／同輸入）──")
lc = LA2A(SR, LA2AParams(peak_reduction=0.5, mode="compress"))
ll = LA2A(SR, LA2AParams(peak_reduction=0.5, mode="limit"))
run_blocks(lc, tone(0.4, 0.6))
run_blocks(ll, tone(0.4, 0.6))
check(ll._gr_db > lc._gr_db + 1.0, f"Limit GR {ll._gr_db:.1f} > Compress GR {lc._gr_db:.1f}")

print("\n── 4. attack ~10ms：安靜→突然變大聲，數十 ms 內逼近目標衰減 ──")
la = LA2A(SR, LA2AParams(peak_reduction=0.7))
quiet = tone(0.1, 0.02)
loud = tone(0.5, 0.6)
run_blocks(la, quiet)
env = gr_envelope(la, loud, hop=64)
target = env[-1]
# ~10ms 後（≈ 7 個 64-sample hop）應該已經到目標的一半以上
idx_10ms = int(0.010 * SR / 64)
reached = env[idx_10ms] / max(target, 1e-6)
check(target > 2.0, f"大聲段最終 GR = {target:.1f} dB")
check(reached > 0.45, f"10ms 時已達目標 GR 的 {reached * 100:.0f}%（attack 夠快）")
check(env[int(0.05 * SR / 64)] > 0.85 * target, "50ms 時已幾乎到目標")

print("\n── 5. 雙段 release：突發過後，前段回復快、尾巴回復慢 ──")
la = LA2A(SR, LA2AParams(peak_reduction=0.7))
run_blocks(la, tone(0.15, 0.6))          # 短突發，避免 memory 充太飽
peak_gr = la._gr_db
env = gr_envelope(la, tone(3.0, 0.0), hop=64)   # 3 秒靜音看 release
per_hop_s = 64 / SR
# 前 100ms 的平均下降速率（dB/s）
n100 = int(0.1 / per_hop_s)
rate_early = (peak_gr - env[n100]) / 0.1
# 進入尾巴（GR < 2dB）之後某 200ms 窗的下降速率
tail_idx = next((i for i, g in enumerate(env) if g < 2.0), len(env) - 1)
n200 = int(0.2 / per_hop_s)
if tail_idx + n200 < len(env):
    rate_tail = (env[tail_idx] - env[tail_idx + n200]) / 0.2
else:
    rate_tail = 0.0
print(f"   peak GR {peak_gr:.1f} / 前段 {rate_early:.1f} dB/s / 尾巴 {rate_tail:.2f} dB/s")
check(rate_early > rate_tail * 3.0, "前段回復速率 > 尾巴速率的 3 倍（明顯兩段）")
check(env[n100] < peak_gr - 1.0, "前 100ms 至少回復 1dB（快段確實在動）")
check(env[-1] < 1.5, "3 秒後尾巴大致回復完")

print("\n── 6. program-dependent：壓得久 → release 尾巴更長 ──")
la_short = LA2A(SR, LA2AParams(peak_reduction=0.7))
run_blocks(la_short, tone(0.08, 0.6))
env_short = gr_envelope(la_short, tone(1.5, 0.0), hop=64)

la_long = LA2A(SR, LA2AParams(peak_reduction=0.7))
run_blocks(la_long, tone(3.0, 0.6))
env_long = gr_envelope(la_long, tone(1.5, 0.0), hop=64)

at = int(0.3 / (64 / SR))  # 300ms 進 release
check(
    env_long[at] > env_short[at] + 0.8,
    f"300ms 進 release：長突發殘留 {env_long[at]:.2f}dB > 短突發 {env_short[at]:.2f}dB",
)

print("\n── 7. makeup gain：+6dB 讓輸出更大（訊號未觸壓時接近 +6dB）──")
la0 = LA2A(SR, LA2AParams(peak_reduction=0.0, gain_db=0.0))
la6 = LA2A(SR, LA2AParams(peak_reduction=0.0, gain_db=6.0))
q = tone(0.2, 0.05)  # 很小聲、pr=0 → 幾乎不壓
o0 = run_blocks(la0, q)
o6 = run_blocks(la6, q)
ratio_db = 20 * np.log10(np.abs(o6).max() / np.abs(o0).max())
check(abs(ratio_db - 6.0) < 1.0, f"gain=+6dB → 輸出大了 {ratio_db:.2f}dB")

print("\n── 8. 連續 300 個 block 無 NaN/Inf、有界，中途換參數不炸 ──")
rng = np.random.default_rng(20260831)
la = LA2A(SR, LA2AParams(peak_reduction=0.6, gain_db=4.0))
bad, peak = False, 0.0
for i in range(300):
    out = la.process((rng.standard_normal((512, 2)) * 0.25).astype(np.float32))
    if not np.all(np.isfinite(out)):
        bad = True
        break
    peak = max(peak, float(np.abs(out).max()))
    if i == 150:
        la.set_params(LA2AParams(peak_reduction=1.0, gain_db=-6.0, mode="limit"))
check(not bad, "300 個 block 全部 finite")
check(peak < 4.0, f"輸出峰值有界（實際 {peak:.2f}）")

print("\n── 9. blocksize 512 vs 1024 連續處理結果幾乎一致（狀態延續正確）──")
sig = (rng.standard_normal((8192, 2)) * 0.2).astype(np.float32)
p9 = LA2AParams(peak_reduction=0.55, gain_db=2.0)
e512 = LA2A(SR, p9)
e1024 = LA2A(SR, p9)
o512 = np.concatenate([e512.process(sig[i:i + 512]) for i in range(0, 8192, 512)])
o1024 = np.concatenate([e1024.process(sig[i:i + 1024]) for i in range(0, 8192, 1024)])
diff = float(np.abs(o512 - o1024).max())
check(diff < 5e-4, f"512 vs 1024 逐 sample 最大差 {diff:.2e}")

print("\n── 10. 效能：一個 512-sample block 遠低於播放預算（~11.6ms）──")
la = LA2A(SR, LA2AParams(peak_reduction=0.7, gain_db=3.0))
blk = (rng.standard_normal((512, 2)) * 0.3).astype(np.float32)
for _ in range(20):
    la.process(blk)
t0 = time.perf_counter()
for _ in range(200):
    la.process(blk)
ms = (time.perf_counter() - t0) / 200 * 1000
check(ms < 5.0, f"每 block ≈ {ms:.2f} ms（預算 11.6ms）")

print("\n── 11. 常數／參數表 ──")
check(LA2A_MODES == ("compress", "limit"), f"LA2A_MODES == (compress, limit)（{LA2A_MODES}）")
check(LA2A_GAIN_RANGE_DB == (-12.0, 12.0), f"LA2A_GAIN_RANGE_DB == (-12, 12)")
check(0.0 <= DEFAULT_LA2A_PEAK_REDUCTION <= 1.0, f"預設 Peak Reduction {DEFAULT_LA2A_PEAK_REDUCTION} 在 0~1")
check(DEFAULT_LA2A_MODE == "compress" and DEFAULT_LA2A_GAIN_DB == 0.0, "預設 Compress 模式、Gain 0dB")
check(not is_la2a_bypassed(LA2AParams()), "預設 enabled=True → 不是 bypassed")
check(is_la2a_bypassed(LA2AParams(enabled=False)), "enabled=False → bypassed")

print()
if _fails:
    print(f"❌ {len(_fails)} 項失敗：")
    for m in _fails:
        print("   -", m)
    sys.exit(1)
print("✅ 全部通過")
