"""Saturation 飽和（TUBE 中頻 1~10kHz／TAPE 高頻 10~20kHz）的 DSP＋引擎整合測試。在專案根目錄執行：
    python tools/saturation_dsp_test.py     (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

測關係性與正確性（沒有做真人聽感驗證）：
1. 兩顆都 0／旁通 → bit-exact（旁通在一個 block 內淡出之後）
2. 小訊號頻率響應＝`saturation_response_db()`（面板曲線圖畫的就是實際的），頻段中心 +6dB、
   **頻段外不會變小**（以前 4 階帶通讓 14kHz -1.4dB）
3. TUBE：偶次諧波為主（H2 > H3）、沒有直流；旋鈕越大諧波越多
4. TAPE：大聲時提升變少（飽和壓圓）；4x oversampling 擋住混疊（12kHz 推滿，8.1kHz 的混疊 < -60dB）
5. 轉旋鈕／開關不爆音；block 大小不影響結果；單聲道；異常參數（NaN）；效能
6. 引擎：預設順序最後是 saturation（Reverb 之後）、Reverb 尾巴也會經過飽和、舊存檔的順序
   （沒有 saturation）會把它插在 Reverb 後面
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
    Reverb,
    ReverbParams,
    SaturationParams,
    Saturator,
    is_saturation_bypassed,
    saturation_response_db,
)
from ui.playback_engine import BUILTIN_CHAIN, PlaybackEngine, normalize_chain  # noqa: E402

SR = 44100
B = 512
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def run(sat: Saturator, x: np.ndarray, block: int = B) -> np.ndarray:
    return np.concatenate([sat.process(x[i:i + block]) for i in range(0, len(x), block)])


def tone(f: float, amp: float, secs: float = 1.0) -> np.ndarray:
    t = np.arange(int(secs * SR)) / SR
    s = (amp * np.sin(2 * np.pi * f * t)).astype(np.float32)
    return np.stack([s, s], axis=1)


def level_db(y: np.ndarray, f: float) -> float:
    seg = y[SR // 2:, 0].astype(np.float64)
    w = np.hanning(len(seg))
    spec = np.abs(np.fft.rfft(seg * w)) / (w.sum() / 2)
    freqs = np.fft.rfftfreq(len(seg), 1 / SR)
    i = int(np.argmin(np.abs(freqs - f)))
    return float(20 * np.log10(spec[max(0, i - 2):i + 3].max() + 1e-20))


def gain_db(p: SaturationParams, f: float, amp: float = 0.001) -> float:
    return level_db(run(Saturator(SR, p), tone(f, amp)), f) - 20 * np.log10(amp)


def main() -> None:
    rng = np.random.default_rng(0)
    noise = (rng.standard_normal((SR, 2)) * 0.1).astype(np.float32)

    print("\n── 1. 中性／旁通 ──")
    check(np.array_equal(run(Saturator(SR, SaturationParams(0.0, 0.0)), noise), noise), "兩顆旋鈕都 0：bit-exact")
    check(is_saturation_bypassed(SaturationParams(0.0, 0.0)) and is_saturation_bypassed(SaturationParams(0.5, 0.5, False))
          and not is_saturation_bypassed(SaturationParams(0.0, 0.3)), "is_saturation_bypassed()：0／0 或開關關掉＝沒有效果")
    sat = Saturator(SR, SaturationParams(0.8, 0.8))
    run(sat, noise[:B * 4])
    sat.set_params(SaturationParams(0.8, 0.8, enabled=False))
    sat.process(noise[:B])  # 淡出的那個 block
    check(np.array_equal(run(sat, noise[B:B * 5]), noise[B:B * 5]), "旁通：淡出一個 block 之後 bit-exact")

    print("\n── 2. 小訊號頻率響應 ──")
    worst = 0.0
    min_gain = 1e9
    for p in (SaturationParams(1.0, 0.0), SaturationParams(0.0, 1.0), SaturationParams(1.0, 1.0), SaturationParams(0.4, 0.7)):
        for f in (100, 300, 1000, 2000, 3162, 5000, 8000, 10000, 12000, 14142, 16000, 18000, 20000):
            g = gain_db(p, f)
            pred = float(saturation_response_db(p, SR, np.array([float(f)]))[0])
            worst = max(worst, abs(g - pred))
            if f <= 18000:
                min_gain = min(min_gain, g)
    check(worst < 0.1, f"實測＝面板曲線（saturation_response_db，含抗混疊濾波器），到 20kHz 最大誤差 {worst:.3f} dB")
    check(min_gain > -0.02, f"頻段外不會變小（18kHz 以下所有量測點最小 {min_gain:+.2f} dB）")
    tape20 = gain_db(SaturationParams(0.0, 1.0), 20000)
    check(tape20 > 3.0, f"TAPE 推滿在 20kHz 還有 {tape20:+.2f} dB（以前：在原取樣率設計帶通 +0.4、Butterworth 抗混疊 +2.3）")
    c_tube = gain_db(SaturationParams(1.0, 0.0), 3162)
    c_tape = gain_db(SaturationParams(0.0, 1.0), 14142)
    check(abs(c_tube - 6.02) < 0.25 and abs(c_tape - 6.02) < 0.25,
          f"旋鈕 100％：TUBE 在 3.16kHz {c_tube:+.2f} dB、TAPE 在 14.1kHz {c_tape:+.2f} dB（目標 +6，抗混疊起伏 ±0.2）")
    half = gain_db(SaturationParams(0.5, 0.0), 3162)
    check(2.5 < half < 4.0, f"旋鈕 50％：TUBE 中心 {half:+.2f} dB")
    check(abs(gain_db(SaturationParams(1.0, 0.0), 200)) < 0.6 and abs(gain_db(SaturationParams(0.0, 1.0), 2000)) < 0.3,
          "頻段外幾乎不動（TUBE 在 200Hz、TAPE 在 2kHz < ±0.6dB）")

    print("\n── 3. TUBE：偶次諧波 ──")
    y = run(Saturator(SR, SaturationParams(1.0, 0.0)), tone(2000, 0.3))
    f1 = level_db(y, 2000)
    h2, h3 = level_db(y, 4000) - f1, level_db(y, 6000) - f1
    check(h2 > h3 + 6 and h2 > -30, f"2kHz -10dBFS 推滿：H2 {h2:+.1f} dB > H3 {h3:+.1f} dB（偶次為主）")
    check(abs(float(y[SR // 2:, 0].mean())) < 1e-4, f"沒有直流（平均 {float(y[SR // 2:, 0].mean()):.1e}）")
    thd = []
    for a in (0.25, 0.5, 1.0):
        y = run(Saturator(SR, SaturationParams(a, 0.0)), tone(2000, 0.3))
        thd.append(level_db(y, 4000) - level_db(y, 2000))
    check(thd[0] < thd[1] < thd[2], f"旋鈕越大諧波越多（H2：{thd[0]:+.1f} → {thd[1]:+.1f} → {thd[2]:+.1f} dB）")

    print("\n── 4. TAPE：飽和壓圓＋抗混疊 ──")
    gains = [gain_db(SaturationParams(0.0, 1.0), 14000, a) for a in (0.001, 0.05, 0.2, 0.5)]
    check(all(a > b for a, b in zip(gains, gains[1:])),
          "越大聲提升越少：" + " → ".join(f"{g:+.1f}" for g in gains) + " dB")
    y = run(Saturator(SR, SaturationParams(0.0, 1.0)), tone(12000, 0.3))
    alias = level_db(y, SR - 36000) - level_db(y, 12000)
    check(alias < -60, f"12kHz 推滿：3 次諧波（36kHz）折回 8.1kHz 的混疊 {alias:+.1f} dB（4x oversampling）")

    print("\n── 5. 不爆音／block 大小／單聲道／異常參數／效能 ──")
    sig = tone(1000, 0.3, 2.0)
    const = run(Saturator(SR, SaturationParams(1.0, 1.0)), sig)
    steady = float(np.abs(np.diff(const[SR // 2:, 0])).max())
    sat = Saturator(SR, SaturationParams(0.0, 0.0))
    out = []
    for i in range(0, len(sig), B):
        k = i // B
        if k == 10:
            sat.set_params(SaturationParams(1.0, 1.0))
        elif k == 30:
            sat.set_params(SaturationParams(0.2, 0.9))
        elif k == 50:
            sat.set_params(SaturationParams(0.2, 0.9, enabled=False))
        elif k == 70:
            sat.set_params(SaturationParams(1.0, 1.0, enabled=True))
        out.append(sat.process(sig[i:i + B]))
    out = np.concatenate(out)
    jump = float(np.abs(np.diff(out[:, 0])).max())
    check(jump < steady * 1.25, f"轉旋鈕／開關（0→100→20/90→旁通→開）不爆音：最大 sample 差 {jump:.4f}（穩態 {steady:.4f}）")
    a = run(Saturator(SR, SaturationParams(0.7, 0.6)), noise, 512)
    b = run(Saturator(SR, SaturationParams(0.7, 0.6)), noise, 1024)
    c = run(Saturator(SR, SaturationParams(0.7, 0.6)), noise, 333)
    settle = SR // 4  # 一開始從 0 淡入的那一個 block 長度跟 block 大小有關（設計如此），之後要一樣
    check(np.allclose(a[settle:], b[settle:], atol=1e-6) and np.allclose(a[settle:], c[settle:], atol=1e-6),
          "block 大小（512／1024／333）：淡入之後結果一樣")
    mono = run(Saturator(SR, SaturationParams(0.7, 0.6)), noise[:, :1])
    check(mono.shape == (SR, 1) and np.allclose(mono[:, 0], a[:, 0], atol=1e-6), "單聲道輸入：形狀不變、跟立體聲的同一聲道一樣")
    weird = Saturator(SR, SaturationParams(float("nan"), 5.0))
    y = run(weird, noise)
    check(np.isfinite(y).all() and np.abs(y).max() < 2.0, "NaN／超出範圍的參數：當成 0／夾到 1，沒有 NaN")
    big = (rng.standard_normal((SR * 2, 2)) * 0.8).astype(np.float32)
    y = run(Saturator(SR, SaturationParams(1.0, 1.0)), big)
    check(np.isfinite(y).all() and np.abs(y).max() < 6.0, f"大聲雜訊推滿：沒有 NaN、有界（峰值 {np.abs(y).max():.2f}）")
    sat = Saturator(SR, SaturationParams(0.6, 0.6))
    ts = []
    for _ in range(300):
        t0 = time.perf_counter()
        sat.process(noise[:B])
        ts.append(time.perf_counter() - t0)
    ts = np.array(ts) * 1000
    check(ts.mean() < 2.0, f"效能：512 sample 平均 {ts.mean():.2f}ms、p99 {np.percentile(ts, 99):.2f}ms（預算 11.6ms）")

    print("\n── 6. 引擎 ──")
    check(BUILTIN_CHAIN[-2:] == ("reverb", "saturation"), f"預設順序：Reverb 之後是飽和（{BUILTIN_CHAIN}）")
    old = ["eq", "compressor", "deesser", "modify_eq", "la2a", "reverb", "vst:aa"]
    check(normalize_chain(old, ["vst:aa"]) == ["eq", "compressor", "deesser", "modify_eq", "la2a", "reverb", "saturation", "vst:aa"],
          "舊存檔的順序（沒有 saturation）：插在 Reverb 後面，不是丟到 VST 後面")
    partial = normalize_chain(["compressor", "eq"], [])
    check(sorted(partial) == sorted(BUILTIN_CHAIN) and partial.index("compressor") < partial.index("eq")
          and partial[partial.index("compressor") + 1] == "deesser"
          and partial[partial.index("reverb") + 1] == "saturation"
          and normalize_chain(["vst:a", "vst:b"], ["vst:a", "vst:b"])[:2] == ["vst:a", "vst:b"],
          f"其他情況：指定的相對順序保留、漏掉的插在預設的前一個後面（{partial}）")
    check(normalize_chain(["saturation", "eq"], [])[:2] == ["saturation", "eq"], "使用者把飽和拖到最前面：保留")

    eng = PlaybackEngine(sample_rate=SR, blocksize=B)
    vocal = (rng.standard_normal((SR // 2, 2)) * 0.05).astype(np.float32)
    eng.load_track("vocal", vocal, SR)
    check(eng.chain_order("vocal") == BUILTIN_CHAIN, "引擎預設順序含飽和")
    rp = ReverbParams("hall", 0.8, 20.0)
    sp = SaturationParams(0.7, 0.9)
    eng.set_reverb_params("vocal", rp)
    eng.set_saturation_params("vocal", sp)
    ref_rv, ref_sat = Reverb(SR, rp, block_size=B), Saturator(SR, sp)
    max_err = 0.0
    tail_level = 0.0
    for i in range(int(1.5 * SR / B)):
        got = eng._mix_block(B)
        seg = np.zeros((B, 2), np.float32)
        lo = i * B
        if lo < len(vocal):
            part = vocal[lo:lo + B]
            seg[:len(part)] = part
        want = np.clip(ref_sat.process(ref_rv.process(seg)), -1, 1)
        max_err = max(max_err, float(np.abs(got - want).max()))
        if lo > len(vocal) + SR // 4:
            tail_level = max(tail_level, float(np.abs(got).max()))
        eng._position += B
    check(max_err < 1e-5, f"引擎輸出＝Reverb→飽和 依序單獨處理（含人聲結束後的殘響尾巴，最大誤差 {max_err:.1e}）")
    check(tail_level > 1e-4, f"人聲結束後殘響尾巴照樣經過飽和、繼續響（峰值 {tail_level:.4f}）")

    print()
    if _fails:
        print(f"❌ {len(_fails)} 項失敗")
        for f in _fails:
            print("   -", f)
        sys.exit(1)
    print("✅ 全部通過")


if __name__ == "__main__":
    main()
