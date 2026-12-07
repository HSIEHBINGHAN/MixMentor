"""人聲音高偵測（YIN＋pYIN 有聲機率）與低頻飽和「學習」的測試（`ui/pitch.py`，2026-11-04）。在專案根目錄執行：
    python tools/pitch_test.py        (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

用已知音高的合成「人聲」（基頻＋遞減的泛音，可以加顫音、雜訊、靜音段）驗證（使用者 SPEC.md §10「學習模式」）：
1. 準度：82～700 Hz 的 f0 中位數誤差 < 0.1％；基頻比較弱（比 2 次泛音小 12dB）也不會抓成高八度。
2. 有聲判斷：白雜訊、靜音不算有聲；10dB 訊雜比的人聲照樣算。
3. 學習：音符 140／160／180 Hz＋換氣雜訊＋靜音 → f0 中位數 160 Hz、頻段 160～400 Hz；頻段的夾法（80～600、×2.5）；
   沒有人聲 → f0 0、預設頻段；範例人聲（有的話）跑得完、結果合理、耗時。
4. 近講效應比例：低頻多 6dB 的同一段人聲，比例大約多 6dB；`ProximityMeter`（即時）跟整段算的一致。
"""
import math
import sys
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
from scipy.signal import sosfilt  # noqa: E402

from ui import pitch  # noqa: E402
from ui.effects import _lowshelf_section  # noqa: E402

SR = 44100
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def voice(f0, seconds: float, db: float = -14.0, vibrato_st: float = 0.0, fundamental_db: float = 0.0,
          sr: int = SR) -> np.ndarray:
    """合成人聲：基頻＋2～10 次泛音（1/k 遞減），可加顫音（5.5Hz）。f0 可以是常數或每個樣本的陣列。"""
    n = int(seconds * sr)
    t = np.arange(n) / sr
    f = np.full(n, float(f0)) if np.isscalar(f0) else np.asarray(f0, dtype=np.float64)
    if vibrato_st:
        f = f * 2 ** (vibrato_st / 12 * np.sin(2 * np.pi * 5.5 * t))
    phase = 2 * np.pi * np.cumsum(f) / sr
    x = 10 ** (fundamental_db / 20) * np.sin(phase)
    for k in range(2, 11):
        x = x + np.sin(k * phase + k) / k
    x = x / np.sqrt(np.mean(x * x))
    return x * 10 ** (db / 20)


def main() -> None:
    print("\n── 1. 準度 ──")
    errs = []
    for f in (82.0, 110.0, 147.0, 196.0, 262.0, 392.0, 523.0, 700.0):
        f0, prob, rms = pitch.track_f0(voice(f, 1.0), SR)
        v = pitch.voiced_mask(f0, prob, rms)
        errs.append(abs(np.median(f0[v]) / f - 1) * 100)
    check(max(errs) < 0.1, f"82～700 Hz 的 f0 中位數誤差 < 0.1％（最大 {max(errs):.3f}％）")
    f0, prob, rms = pitch.track_f0(voice(150.0, 1.0, fundamental_db=-12.0), SR)
    med = float(np.median(f0[pitch.voiced_mask(f0, prob, rms)]))
    check(abs(med - 150.0) < 1.5, f"基頻比泛音弱 12dB 也不會抓成高八度（{med:.1f} Hz）")
    f0, prob, rms = pitch.track_f0(voice(200.0, 2.0, vibrato_st=0.5), SR)
    med = float(np.median(f0[pitch.voiced_mask(f0, prob, rms)]))
    check(abs(med - 200.0) < 2.0, f"有顫音（±半音）的中位數 ≈ 中心音高（{med:.1f} Hz）")

    print("\n── 2. 有聲判斷 ──")
    rng = np.random.default_rng(2)
    noise = 0.1 * rng.standard_normal(SR)
    f0, prob, rms = pitch.track_f0(noise, SR)
    check(pitch.voiced_mask(f0, prob, rms).mean() < 0.02, f"白雜訊不算有聲（{pitch.voiced_mask(f0, prob, rms).mean():.1%}）")
    f0, prob, rms = pitch.track_f0(np.zeros(SR), SR)
    check(not pitch.voiced_mask(f0, prob, rms).any(), "靜音不算有聲")
    noisy = voice(180.0, 1.0, -14.0) + 10 ** (-24 / 20) * rng.standard_normal(SR)
    f0, prob, rms = pitch.track_f0(noisy, SR)
    v = pitch.voiced_mask(f0, prob, rms)
    check(v.mean() > 0.9 and abs(np.median(f0[v]) - 180) < 2, f"10dB 訊雜比的人聲照樣算有聲（{v.mean():.0%}，{np.median(f0[v]):.1f} Hz）")

    print("\n── 3. 學習 ──")
    gap = np.zeros(int(0.3 * SR))
    breath = 10 ** (-40 / 20) * rng.standard_normal(int(0.2 * SR))
    song = np.concatenate([voice(140.0, 1.0), gap, voice(160.0, 1.5, vibrato_st=0.3), breath,
                           voice(180.0, 1.0), gap, voice(160.0, 1.0, db=-24.0)])
    r = pitch.learn_band(song, SR)
    check(abs(r.f0_median - 160.0) < 1.6, f"f0 中位數 {r.f0_median:.1f} Hz（音符 140／160／180，160 最長）")
    check(abs(r.band_lo - r.f0_median) < 1e-9 and abs(r.band_hi - 2.5 * r.band_lo) < 1e-9,
          f"頻段 {r.band_lo:.0f}～{r.band_hi:.0f} Hz（Band Low＝f0、Band High＝×2.5）")
    check(0.6 < r.voiced_frames / r.total_frames < 0.95, f"靜音／換氣不算（有聲 {r.voiced_frames}／{r.total_frames} 個音框）")
    check(pitch.band_for_f0(50.0) == (80.0, 200.0) and pitch.band_for_f0(900.0) == (600.0, 1500.0),
          "頻段夾在 Band Low 80～600 Hz（50 Hz → 80～200、900 Hz → 600～1500）")
    empty = pitch.learn_band(0.01 * rng.standard_normal(SR * 2), SR)
    check(empty.f0_median == 0.0 and (empty.band_lo, empty.band_hi) == (100.0, 300.0), "沒有人聲 → f0 0、預設頻段 100～300")
    example = ROOT / "assets" / "examples" / "夜空中最亮的星副歌人聲.wav"
    if example.is_file():
        from ui.audio_io import load_audio

        audio = load_audio(str(example))
        t0 = time.perf_counter()
        r = pitch.learn_band(audio.samples.mean(axis=1), audio.sample_rate)
        dt = time.perf_counter() - t0
        check(80 <= r.f0_median <= 400 and r.voiced_frames > 1000 and dt < 10,
              f"範例人聲：f0 中位數 {r.f0_median:.0f} Hz、頻段 {r.band_lo:.0f}～{r.band_hi:.0f} Hz、"
              f"有聲 {r.voiced_frames}／{r.total_frames}、{audio.duration_sec:.0f} 秒的人聲算 {dt:.1f} 秒")

    print("\n── 4. 近講效應比例 ──")
    base = voice(160.0, 2.0)
    close = sosfilt(_lowshelf_section(300.0, 6.0, math.sqrt(0.5), SR), base)
    r0 = float(np.median(pitch.band_energy_ratio_db(base, SR)))
    r1 = float(np.median(pitch.band_energy_ratio_db(close, SR)))
    check(4.5 < r1 - r0 < 7.0, f"低頻多 6dB（low shelf 300Hz）→ 比例多 {r1 - r0:.2f}dB")
    meter = pitch.ProximityMeter(SR)
    for s in range(0, base.size, 512):
        meter.update(base[s:s + 512])
    check(abs(meter.ratio_db() - r0) < 0.5, f"即時量（ProximityMeter）{meter.ratio_db():.2f}dB ≈ 整段算的 {r0:.2f}dB")
    before = meter.ratio_db()
    meter.update(np.zeros(SR))
    check(meter.ratio_db() == before, "靜音的 block 不更新（保持）")

    print()
    if _fails:
        print(f"❌ {len(_fails)} 項失敗")
        for m in _fails:
            print("   -", m)
        sys.exit(1)
    print("✅ 全部通過")


if __name__ == "__main__":
    main()
