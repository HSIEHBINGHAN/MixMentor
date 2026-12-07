"""修飾EQ（ModifyEQ，流程5）DSP 合成訊號驗證。在專案根目錄執行：
    python tools/modify_eq_dsp_test.py            (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

用 `sosfreqz` 直接比對頻率響應，驗證的是**正確性**：中性參數完全平坦、頭尾 shelf
＋中間 5 段 bell 各自的 ±12／±6dB 準度、Q 影響頻寬、多段疊加方向、即時處理器連續多
block 無 NaN/有界、不同 blocksize 結果一致。**不是**聽感校準——預設頻率/Q、shelf
的 Q vs S 參數化都要用真人聲回來調（見 CLAUDE.md 流程5 小節）。
"""
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
from scipy.signal import sosfreqz  # noqa: E402

from ui.effects import (  # noqa: E402
    MODIFY_EQ_BANDS,
    MODIFY_EQ_GAIN_RANGE_DB,
    ModifyEQ,
    ModifyEQParams,
    _build_modify_sos,
    is_modify_eq_bypassed,
    modify_frequency_response_db,
)

SR = 44100
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def resp_at(params: ModifyEQParams, freqs) -> np.ndarray:
    return modify_frequency_response_db(params, SR, np.asarray(freqs, dtype=float))


print("── 1. 中性參數（全增益 0）→ 完全平坦、is_modify_eq_bypassed=True ──")
neutral = ModifyEQParams()
f = np.geomspace(20, 20000, 400)
dev = np.abs(resp_at(neutral, f))
check(dev.max() < 0.01, f"20Hz~20kHz 偏離 0dB < 0.01dB（實際 max {dev.max():.2e}）")
check(is_modify_eq_bypassed(neutral), "is_modify_eq_bypassed(預設) == True")

print("\n── 2. sosfreqz 直接比對 modify_frequency_response_db（同一套 SOS）──")
p = ModifyEQParams(chest_gain_db=4.0, presence_gain_db=-3.0, air_gain_db=5.0)
sos = _build_modify_sos(p, SR)
_, h = sosfreqz(sos, worN=2 * np.pi * f / SR)
ref = 20 * np.log10(np.maximum(np.abs(h), 1e-9))
check(np.abs(ref - resp_at(p, f)).max() < 1e-9, "helper 與 sosfreqz 完全一致")

print("\n── 3. 每個 band 單獨 ±12 / ±6 dB：在中心頻率/帶邊達到目標增益（2026-10-27 可調範圍放寬到 ±12）──")
for slug, name, kind, (flo, fhi), fdef in MODIFY_EQ_BANDS:
    for gain in (12.0, -12.0, 6.0, -6.0):
        pr = ModifyEQParams(**{f"{slug}_gain_db": gain, f"{slug}_hz": fdef})
        if kind == "peaking":
            at = float(resp_at(pr, [fdef])[0])
            check(abs(at - gain) < 0.15, f"{name}({kind}) {gain:+.0f}dB @ {fdef:.0f}Hz → {at:+.2f}dB")
        else:
            edge = 30.0 if kind == "lowshelf" else 19000.0
            far = 19000.0 if kind == "lowshelf" else 30.0
            at_edge = float(resp_at(pr, [edge])[0])
            at_far = float(resp_at(pr, [far])[0])
            check(abs(at_edge - gain) < 0.6, f"{name}({kind}) {gain:+.0f}dB → 帶邊 {edge:.0f}Hz = {at_edge:+.2f}dB")
            check(abs(at_far) < 0.5, f"{name} 遠端 {far:.0f}Hz 幾乎不動 = {at_far:+.2f}dB")

print("\n── 4. Q 影響 peaking 頻寬（Q 大 → 頻寬窄）──")
wide = float(resp_at(ModifyEQParams(boxy_gain_db=6.0, boxy_hz=500.0, boxy_q=0.5), [1000.0])[0])
narrow = float(resp_at(ModifyEQParams(boxy_gain_db=6.0, boxy_hz=500.0, boxy_q=4.0), [1000.0])[0])
check(wide > narrow + 1.0, f"Q0.5 在 1kHz 殘留 {wide:.2f}dB > Q4 的 {narrow:.2f}dB")

print("\n── 5. 多段疊加：chest+6 / boxy-4 / air+6 同時，方向正確 ──")
combo = ModifyEQParams(chest_gain_db=6.0, boxy_gain_db=-4.0, boxy_hz=500.0, air_gain_db=6.0)
check(resp_at(combo, [40.0])[0] > 4.0, f"40Hz 被 chest 抬高 = {resp_at(combo, [40.0])[0]:+.2f}dB")
check(resp_at(combo, [500.0])[0] < -2.5, f"500Hz 被 boxy 壓低 = {resp_at(combo, [500.0])[0]:+.2f}dB")
check(resp_at(combo, [18000.0])[0] > 4.0, f"18kHz 被 air 抬高 = {resp_at(combo, [18000.0])[0]:+.2f}dB")
check(not is_modify_eq_bypassed(combo), "有實際增益 → is_modify_eq_bypassed=False")

print("\n── 6. 即時處理器：連續 200 個 block 無 NaN/Inf、有界，換參數不炸 ──")
rng = np.random.default_rng(20260828)
eq = ModifyEQ(SR)
eq.set_params(ModifyEQParams(chest_gain_db=6.0, presence_gain_db=6.0, air_gain_db=6.0, air_q=4.0))
bad, peak = False, 0.0
for i in range(200):
    out = eq.process((rng.standard_normal((512, 2)) * 0.2).astype(np.float32))
    if not np.all(np.isfinite(out)):
        bad = True
        break
    peak = max(peak, float(np.abs(out).max()))
    if i == 100:
        eq.set_params(ModifyEQParams(boxy_gain_db=-6.0, boxy_q=4.0))
check(not bad, "200 個 block 全部 finite")
check(peak < 8.0, f"輸出峰值有界（實際 {peak:.2f}）")

print("\n── 7. blocksize 512 vs 1024 連續處理結果幾乎一致（狀態延續正確、無 click）──")
sig = (rng.standard_normal((4096, 2)) * 0.15).astype(np.float32)
params7 = ModifyEQParams(chest_gain_db=5.0, brightness_gain_db=-4.0, air_gain_db=4.0)
e512 = ModifyEQ(SR); e512.set_params(params7)
e1024 = ModifyEQ(SR); e1024.set_params(params7)
o512 = np.concatenate([e512.process(sig[i:i + 512]) for i in range(0, 4096, 512)])
o1024 = np.concatenate([e1024.process(sig[i:i + 1024]) for i in range(0, 4096, 1024)])
check(float(np.abs(o512 - o1024).max()) < 1e-4, f"512 vs 1024 逐 sample 最大差 {np.abs(o512 - o1024).max():.2e}")

print("\n── 8. 常數／band 表 ──")
check(MODIFY_EQ_GAIN_RANGE_DB == (-12.0, 12.0), f"MODIFY_EQ_GAIN_RANGE_DB == (-12, 12)")
check(len(MODIFY_EQ_BANDS) == 7, f"7 個 band（實際 {len(MODIFY_EQ_BANDS)}）")
kinds = [b[2] for b in MODIFY_EQ_BANDS]
check(kinds[0] == "lowshelf" and kinds[-1] == "highshelf" and kinds[1:-1] == ["peaking"] * 5,
      f"頭尾 shelf、中間 5 段 bell（實際 {kinds}）")

print("\n── 9. 名稱／建議範圍＝引導教學模式的七段色塊，預設位置在各段裡面（2026-12-07 使用者要求）──")
names = [b[1] for b in MODIFY_EQ_BANDS]
ranges = [b[3] for b in MODIFY_EQ_BANDS]
check(names == ["厚度", "飽滿度", "溫暖感", "中頻清晰度", "穿透力", "明亮度", "空氣感"], f"名稱＝色塊文字（{names}）")
check(ranges == [(100.0, 200.0), (200.0, 300.0), (300.0, 500.0), (1000.0, 3000.0), (3000.0, 5000.0),
                 (5000.0, 10000.0), (10000.0, 20000.0)], f"建議範圍＝使用者給的七段（{ranges}）")
defaults = ModifyEQParams()
for slug, name, _kind, (flo, fhi), fdef in MODIFY_EQ_BANDS:
    check(flo < fdef < fhi and getattr(defaults, f"{slug}_hz") == fdef,
          f"{name}：預設 {fdef:g} Hz 在 {flo:g}~{fhi:g} 裡面（不在交界）、ModifyEQParams 的預設一樣")
freqs = [b[4] for b in MODIFY_EQ_BANDS]
check(all(b / a > 2 ** (1 / 6) for a, b in zip(freqs, freqs[1:])), f"預設由低到高、相鄰至少差 1/6 八度（{freqs}）")

print()
if _fails:
    print(f"❌ {len(_fails)} 項失敗：")
    for m in _fails:
        print("   -", m)
    sys.exit(1)
print("✅ 全部通過")
