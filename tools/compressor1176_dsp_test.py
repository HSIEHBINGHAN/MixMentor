"""1176 風格壓縮器（Compressor1176，流程2）DSP 合成訊號驗證。在專案根目錄執行：
    python tools/compressor1176_dsp_test.py  (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

對應 STP 的 TC-19。驗證的是**正確性/關係性**，不是聽感校準（固定門檻 -18dBFS、
預設 Attack/Release、ALL 模式的破音程度都要拿真人聲回來調，見 CLAUDE.md 流程2 小節）：
  - 旁通 = 原樣通過；低於門檻時輸出跟輸入逐 sample 相同
  - 靜態曲線：穩態增益衰減 = (電平 + Input - 門檻) × (1 - 1/ratio)，knee 內是漸進的
  - GR 隨 Input、隨 Ratio 4→8→12→20 遞增；ALL 至少跟 20:1 一樣多，而且多了飽和諧波
  - Output 是純 makeup：輸出剛好乘上 10^(dB/20)，不影響壓縮量
  - attack／release 時間常數：用 DC 階梯量 90% 反應時間，跟理論值比；ALL 時間打對折
  - 狀態延續：64／512／1024 blocksize 結果相同；reset() 清掉殘留包絡
  - 隨機換參數 300 個 block：無 NaN/Inf，非 ALL 模式永遠不會比 Input+Output 增益更大聲
  - 效能（一個 block 遠低於播放預算）、常數／預設值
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

from ui.effects import (  # noqa: E402
    ATTACK_RANGE_MS,
    DEFAULT_ATTACK_MS,
    DEFAULT_INPUT_GAIN_DB,
    DEFAULT_OUTPUT_GAIN_DB,
    DEFAULT_RATIO,
    DEFAULT_RELEASE_MS,
    INPUT_GAIN_RANGE_DB,
    OUTPUT_GAIN_RANGE_DB,
    RATIO_CHOICES,
    RATIO_VALUES,
    RELEASE_RANGE_MS,
    Compressor1176,
    Compressor1176Params,
    is_compressor_bypassed,
)

SR = 44100
THRESHOLD_DBFS = -18.0       # 跟 effects._THRESHOLD_DBFS 一致（內部固定門檻）
KNEE_DB = 4.0                # 一般 ratio 的 soft knee 寬度
ALL_DRIVE = 1.6              # ALL 模式 tanh 驅動量
ALL_PEAK = 1.0 / math.tanh(ALL_DRIVE)  # ALL 輸出的理論上限
BUDGET_MS = 512 / SR * 1000  # 512-sample block 的播放時長（~11.6ms）
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def tone(seconds: float, amp: float, freq: float = 220.0) -> np.ndarray:
    t = np.arange(int(seconds * SR)) / SR
    sig = (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    return np.stack([sig, sig], axis=1)


def dc(seconds: float, level: float) -> np.ndarray:
    return np.full((int(seconds * SR), 2), level, dtype=np.float32)


def run_blocks(comp: Compressor1176, sig: np.ndarray, block: int = 512) -> np.ndarray:
    outs = [comp.process(sig[i:i + block]) for i in range(0, len(sig), block)]
    return np.concatenate(outs) if outs else np.zeros((0, sig.shape[1]), np.float32)


def params(**kw) -> Compressor1176Params:
    return Compressor1176Params(**kw)


def theory_gr(level_dbfs: float, ratio: float, knee_db: float = KNEE_DB) -> float:
    """標準 quadratic soft-knee 的增益衰減（dB，正值），獨立於 effects.py 重寫一次當對照。"""
    delta = level_dbfs - THRESHOLD_DBFS
    slope = 1.0 - 1.0 / ratio
    half = knee_db / 2.0
    if delta <= -half:
        return 0.0
    if delta >= half:
        return delta * slope
    return slope * (delta + half) ** 2 / (2.0 * knee_db)


def steady_gr(p: Compressor1176Params, amp: float = 0.1) -> float:
    """0.5 秒穩態正弦跑完後，最後一個 block 的平均增益衰減。"""
    comp = Compressor1176(SR, p)
    run_blocks(comp, tone(0.5, amp))
    return comp.gain_reduction_db()


def gr_curve(out: np.ndarray, x: np.ndarray, p: Compressor1176Params) -> np.ndarray:
    """DC 輸入時逐 sample 反推增益衰減(dB)：out = x·In·g·Out（ALL 模式外面再包 tanh）。"""
    y = out[:, 0].astype(np.float64)
    if p.ratio == "all":
        y = np.arctanh(np.clip(y * math.tanh(ALL_DRIVE), -0.999999, 0.999999)) / ALL_DRIVE
    gain = y / (x[:, 0].astype(np.float64) * 10 ** (p.input_gain_db / 20) * 10 ** (p.output_gain_db / 20))
    return -20 * np.log10(np.maximum(gain, 1e-9))


def harmonic_ratio_db(y: np.ndarray, f0: float = 220.0, seconds: float = 0.25) -> float:
    """穩態最後 0.25 秒（剛好 55 個週期）的 3 次諧波相對基頻(dB)。"""
    n = int(seconds * SR)
    spec = np.abs(np.fft.rfft(y[-n:, 0]))
    k = int(round(f0 * seconds))
    return float(20 * np.log10(spec[3 * k] / spec[k]))


print("── 1. 旁通與低於門檻 → 原樣通過 ──")
x = tone(0.2, 0.4)
comp = Compressor1176(SR, params(enabled=False, input_gain_db=30.0, output_gain_db=10.0))
y = run_blocks(comp, x)
check(np.array_equal(y, x) and comp.gain_reduction_db() == 0.0, "enabled=False → 輸出跟輸入逐 sample 相同、GR 0")
quiet = tone(0.2, 0.01)  # -40dBFS，遠低於 -18dBFS 門檻
y = run_blocks(Compressor1176(SR, params()), quiet)
check(np.array_equal(y, quiet), "-40dBFS 正弦（低於門檻）→ 輸出跟輸入逐 sample 相同")
check(Compressor1176(SR).process(np.zeros((0, 2), np.float32)).shape == (0, 2), "空 block 原樣傳回")

print("\n── 2. 靜態曲線：穩態 GR = (電平 + Input − 門檻) × (1 − 1/ratio) ──")
for in_db, ratio in ((10.0, "4"), (20.0, "4"), (30.0, "4"), (20.0, "8"), (20.0, "12"), (20.0, "20")):
    level = 20 * math.log10(0.1) + in_db
    want = theory_gr(level, RATIO_VALUES[ratio])
    got = steady_gr(params(input_gain_db=in_db, ratio=ratio))
    check(abs(got - want) < 0.5, f"-20dBFS 正弦、Input {in_db:+.0f}dB、{ratio}:1 → GR {got:.2f}dB（理論 {want:.2f}）")
got_knee = steady_gr(params(input_gain_db=2.0))  # 電平剛好落在門檻上，knee 正中央
check(0.15 < got_knee < 0.6, f"電平剛好在門檻上 → GR {got_knee:.2f}dB（soft knee，理論 0.375）")
check(steady_gr(params(input_gain_db=-2.0)) < 0.05, "電平低於門檻超過半個 knee → GR ≈ 0")

print("\n── 3. GR 隨 Input／Ratio 遞增；ALL 最兇而且有飽和諧波 ──")
by_input = [steady_gr(params(input_gain_db=d)) for d in (0.0, 10.0, 20.0, 30.0, 40.0)]
print("   Input 0→40dB 的 GR：", [f"{g:.1f}" for g in by_input])
check(all(b > a for a, b in zip(by_input, by_input[1:])), "GR 隨 Input 嚴格遞增")
by_ratio = {r: steady_gr(params(input_gain_db=20.0, ratio=r)) for r in (*RATIO_CHOICES, "all")}
print("   Input +20dB 各 ratio 的 GR：", {k: round(v, 1) for k, v in by_ratio.items()})
check(all(by_ratio[b] > by_ratio[a] for a, b in zip(RATIO_CHOICES, RATIO_CHOICES[1:])), "GR 隨 4→8→12→20 嚴格遞增")
check(by_ratio["all"] >= by_ratio["20"] - 0.5, f"ALL 的 GR {by_ratio['all']:.1f} ≥ 20:1 的 {by_ratio['20']:.1f}")
hot = tone(0.5, 0.1)
y20 = run_blocks(Compressor1176(SR, params(input_gain_db=20.0, output_gain_db=15.0, ratio="20")), hot)
yall = run_blocks(Compressor1176(SR, params(input_gain_db=20.0, output_gain_db=15.0, ratio="all")), hot)
h20, hall = harmonic_ratio_db(y20), harmonic_ratio_db(yall)
check(hall > h20 + 10.0, f"ALL 的 3 次諧波 {hall:.1f}dB > 20:1 的 {h20:.1f}dB + 10（有飽和色彩）")
check(float(np.abs(yall).max()) <= ALL_PEAK + 1e-6, f"ALL 輸出峰值 {np.abs(yall).max():.3f} ≤ tanh 上限 {ALL_PEAK:.3f}")

print("\n── 4. Output 是純 makeup：輸出剛好乘上 10^(dB/20) ──")
sig = tone(0.3, 0.1)
for out_db in (-20.0, 6.0, 20.0):
    o0 = run_blocks(Compressor1176(SR, params(input_gain_db=20.0)), sig)
    c = Compressor1176(SR, params(input_gain_db=20.0, output_gain_db=out_db))
    o = run_blocks(c, sig)
    err = float(np.abs(o - o0 * 10 ** (out_db / 20)).max())
    check(err < 1e-5 * 10 ** (max(out_db, 0) / 20), f"Output {out_db:+.0f}dB → 誤差 {err:.1e}，GR 不變（{c.gain_reduction_db():.2f}dB）")

print("\n── 5. attack／release 時間常數（DC 階梯，量 GR 的反應時間）──")


def t90_attack(p: Compressor1176Params) -> float:
    """-40dBFS → -6dBFS 階梯後，GR 到達最終值 90% 的時間(ms)。理論 ≈ 2.04 × 時間常數。"""
    x = np.concatenate([dc(0.05, 0.01), dc(0.05, 0.5)])
    gr = gr_curve(run_blocks(Compressor1176(SR, p), x), x, p)
    step = int(0.05 * SR)
    final = gr[-1]
    idx = int(np.argmax(gr[step:] >= 0.9 * final))
    return idx / SR * 1000


def t_release(p: Compressor1176Params) -> float:
    """-6dBFS → -40dBFS 階梯後，GR 降到 1dB 以下的時間(ms)。理論 ≈ 1.285 × 時間常數（4:1）。"""
    x = np.concatenate([dc(0.1, 0.5), dc(2.5, 0.01)])
    gr = gr_curve(run_blocks(Compressor1176(SR, p), x), x, p)
    step = int(0.1 * SR)
    idx = int(np.argmax(gr[step:] < 1.0))
    return idx / SR * 1000


t_slow = t90_attack(params(attack_ms=0.8))
t_fast = t90_attack(params(attack_ms=0.02))
t_all = t90_attack(params(attack_ms=0.8, ratio="all"))
check(1.2 < t_slow < 2.2, f"Attack 0.8ms → 90% 反應 {t_slow:.2f}ms（理論 1.63）")
check(t_fast < 0.15, f"Attack 0.02ms → 90% 反應 {t_fast:.3f}ms（理論 0.04）")
check(0.35 < t_all / t_slow < 0.65, f"ALL 模式時間打對折：{t_all:.2f}ms ÷ {t_slow:.2f}ms = {t_all / t_slow:.2f}")
r_fast = t_release(params(release_ms=50.0))
r_slow = t_release(params(release_ms=1100.0))
check(50 < r_fast < 80, f"Release 50ms → GR 回到 1dB 以下 {r_fast:.0f}ms（理論 64）")
check(18 < r_slow / r_fast < 26, f"Release 1100ms ÷ 50ms 的回復時間比 {r_slow / r_fast:.1f}（理論 22）")

print("\n── 6. 狀態延續：blocksize 無關、reset() 清掉殘留 ──")
rng = np.random.default_rng(20261024)
noise = (rng.standard_normal((16384, 2)) * 0.3).astype(np.float32)
for ratio in ("8", "all"):
    p6 = params(input_gain_db=15.0, attack_ms=0.1, release_ms=200.0, ratio=ratio)
    outs = [run_blocks(Compressor1176(SR, p6), noise, b) for b in (64, 512, 1024)]
    diff = max(float(np.abs(outs[0] - o).max()) for o in outs[1:])
    check(diff < 1e-7, f"{ratio}：64／512／1024 blocksize 最大差 {diff:.1e}")
comp = Compressor1176(SR, params(input_gain_db=30.0))
run_blocks(comp, tone(0.3, 0.5))
loud_gr = comp.gain_reduction_db()
comp.process(tone(0.02, 0.001))
tail_gr = comp.gain_reduction_db()
comp.reset()
comp.process(tone(0.02, 0.001))
check(loud_gr > 5 and tail_gr > 1.0, f"大聲後立刻變小聲 → 還在 release（{loud_gr:.1f} → {tail_gr:.1f}dB）")
check(comp.gain_reduction_db() == 0.0, "reset() 後同樣的小聲訊號 → GR 0（沒有殘留包絡）")
mono = Compressor1176(SR, params(input_gain_db=20.0))
ok_shapes = mono.process(tone(0.01, 0.3)[:, :1]).shape[1] == 1 and mono.process(tone(0.01, 0.3)).shape[1] == 2
check(ok_shapes, "單聲道 block 之後換成雙聲道 block → 正常處理，聲道數跟著輸入")

print("\n── 7. 隨機換參數 300 個 block：無 NaN/Inf、不會比增益上限更大聲 ──")
comp = Compressor1176(SR)
bad = louder = 0
for i in range(300):
    if i % 25 == 0:
        p7 = params(
            input_gain_db=float(rng.uniform(*INPUT_GAIN_RANGE_DB)),
            output_gain_db=float(rng.uniform(*OUTPUT_GAIN_RANGE_DB)),
            attack_ms=float(rng.uniform(*ATTACK_RANGE_MS)),
            release_ms=float(rng.uniform(*RELEASE_RANGE_MS)),
            ratio=str(rng.choice([*RATIO_CHOICES, "all"])),
        )
        comp.set_params(p7)
    blk = (rng.standard_normal((512, 2)) * rng.uniform(0.01, 0.8)).astype(np.float32)
    out = comp.process(blk)
    if not np.all(np.isfinite(out)):
        bad += 1
        continue
    if p7.ratio == "all":
        limit = np.full(out.shape, ALL_PEAK)
    else:
        limit = np.abs(blk) * 10 ** ((p7.input_gain_db + p7.output_gain_db) / 20)
    louder += int(np.any(np.abs(out) > limit * (1 + 1e-5) + 1e-7))
check(bad == 0, f"300 個 block 全部 finite（壞 {bad} 個）")
check(louder == 0, f"輸出不超過 |輸入|×Input×Output（ALL 不超過 tanh 上限），違反 {louder} 個 block")

print("\n── 8. 效能：一個 512-sample block 遠低於播放預算 ──")
comp = Compressor1176(SR, params(input_gain_db=20.0))
blk = (rng.standard_normal((512, 2)) * 0.3).astype(np.float32)
for _ in range(20):
    comp.process(blk)
t0 = time.perf_counter()
for _ in range(200):
    comp.process(blk)
ms = (time.perf_counter() - t0) / 200 * 1000
check(ms < BUDGET_MS * 0.25, f"每 block ≈ {ms:.2f}ms（上限預算 {BUDGET_MS:.1f}ms 的 25%）")

print("\n── 9. 常數／預設值 ──")
check(RATIO_CHOICES == ("4", "8", "12", "20"), f"RATIO_CHOICES == 4/8/12/20（{RATIO_CHOICES}）")
check(INPUT_GAIN_RANGE_DB == (-20.0, 40.0) and OUTPUT_GAIN_RANGE_DB == (-20.0, 20.0), "Input -20~+40dB、Output -20~+20dB")
check(ATTACK_RANGE_MS == (0.02, 0.8) and RELEASE_RANGE_MS == (50.0, 1100.0), "Attack 20µs~800µs、Release 50ms~1.1s")
d = Compressor1176Params()
check(
    d.enabled and d.ratio == DEFAULT_RATIO == "4" and d.attack_ms == DEFAULT_ATTACK_MS == 0.3
    and d.release_ms == DEFAULT_RELEASE_MS == 400.0 and d.input_gain_db == DEFAULT_INPUT_GAIN_DB == 0.0
    and d.output_gain_db == DEFAULT_OUTPUT_GAIN_DB == 0.0,
    "預設：開啟、4:1、Attack 0.3ms、Release 400ms、Input/Output 0dB",
)
check(not is_compressor_bypassed(d) and is_compressor_bypassed(params(enabled=False)), "is_compressor_bypassed 只看電源開關")

print()
if _fails:
    print(f"❌ {len(_fails)} 項失敗：")
    for m in _fails:
        print("   -", m)
    sys.exit(1)
print("✅ 全部通過")
