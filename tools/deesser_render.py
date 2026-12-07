"""離線把一段人聲跑過 De-Esser，輸出多個「去齒強度」版本的 WAV 讓人盲聽 A/B。

這是給 De-Esser 聽感調參用的工具（見專案根目錄的 DEESSER_TUNING.md）。

用法（在專案根目錄執行）：
    python tools/deesser_render.py "路徑\到\人聲.wav"
    python tools/deesser_render.py                # 不給路徑就找 assets/examples/ 裡第一個音檔

輸出到 <輸入檔同資料夾>/deesser_out/：
    00_原始(旁通).wav
    01_分離頻段_強度30.wav
    02_分離頻段_強度50.wav        <- 面板預設值
    03_分離頻段_強度70.wav
    04_寬頻_強度50.wav
    比較_頻譜.png                 （有裝 matplotlib 才會產）
每個版本會印平均/最大衰減 dB、觸發時間佔比。
"""
import sys
from pathlib import Path

try:  # 專案路徑含中文，Windows 主控台 cp1252 直接 print 會 UnicodeEncodeError
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

import numpy as np
import soundfile as sf
from ui.audio_io import load_audio
from ui.effects import DeEsser, DeEsserParams

BLK = 512
EXAMPLES = _ROOT / "assets" / "examples"


def find_input() -> Path:
    if len(sys.argv) > 1:
        return Path(sys.argv[1])
    for ext in ("*.wav", "*.mp3", "*.flac", "*.WAV", "*.MP3"):
        hits = sorted(EXAMPLES.glob(ext))
        if hits:
            return hits[0]
    raise SystemExit(f"沒給路徑，也在 {EXAMPLES} 找不到音檔。把人聲丟進那個資料夾，或直接給路徑。")


def render(samples: np.ndarray, sr: int, params: DeEsserParams):
    de = DeEsser(sr, params)
    out = np.zeros_like(samples)
    red = []
    for i in range(0, samples.shape[0], BLK):
        blk = samples[i:i + BLK]
        y = de.process(blk)
        out[i:i + blk.shape[0]] = y[:blk.shape[0]]
        red.append(de.gain_reduction_db())
    return out, np.array(red)


def spectrogram_png(orig, deessed, sr, path):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        print("(沒有 matplotlib，跳過頻譜圖)")
        return
    from scipy.signal import spectrogram
    fig, axes = plt.subplots(2, 1, figsize=(12, 7), sharex=True)
    for ax, sig, title in ((axes[0], orig, "orig"), (axes[1], deessed, "split amount 50")):
        f, t, Sxx = spectrogram(sig[:, 0], fs=sr, nperseg=1024, noverlap=768)
        ax.pcolormesh(t, f / 1000, 10 * np.log10(Sxx + 1e-12), shading="gouraud", vmin=-110, vmax=-30)
        ax.set_ylabel("kHz"); ax.set_ylim(0, 16); ax.set_title(title)
        ax.axhspan(5, 12, color="red", alpha=0.12)
    axes[1].set_xlabel("s")
    fig.tight_layout(); fig.savefig(path, dpi=90); plt.close(fig)


def main():
    src = find_input()
    print(f"read: {src}")
    audio = load_audio(str(src))
    sr = audio.sample_rate
    x = audio.samples.astype(np.float64)
    if x.ndim == 1:
        x = x[:, None]
    print(f"  {audio.duration_sec:.1f}s, {sr} Hz, {x.shape[1]} ch, peak {20*np.log10(np.abs(x).max()+1e-12):.1f} dBFS")

    out_dir = src.parent / "deesser_out"
    out_dir.mkdir(exist_ok=True)

    jobs = [
        ("00_原始(旁通)", DeEsserParams(enabled=False, amount=0.5, mode="split")),
        ("01_分離頻段_強度30", DeEsserParams(True, 0.30, "split")),
        ("02_分離頻段_強度50", DeEsserParams(True, 0.50, "split")),
        ("03_分離頻段_強度70", DeEsserParams(True, 0.70, "split")),
        ("04_寬頻_強度50", DeEsserParams(True, 0.50, "wide")),
    ]
    deessed_50 = None
    print()
    for name, p in jobs:
        y, red = render(x, sr, p)
        sf.write(out_dir / f"{name}.wav", y.astype(np.float32), sr)
        active = red[red > 0.3]
        pct = 100 * len(active) / max(len(red), 1)
        if not p.enabled:
            summary = "bypass (no processing)"
        elif len(active):
            summary = f"mean GR {active.mean():.1f} dB / max {red.max():.1f} dB / active {pct:.0f}% of time"
        else:
            summary = "barely triggered"
        print(f"  {name}.wav  ->  {summary}")
        if name == "02_分離頻段_強度50":
            deessed_50 = y

    if deessed_50 is not None:
        spectrogram_png(x, deessed_50, sr, out_dir / "比較_頻譜.png")

    print(f"\ndone -> {out_dir}")


if __name__ == "__main__":
    main()
