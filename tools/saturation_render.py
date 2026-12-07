"""離線把一段人聲跑過 Saturation 飽和，輸出多個版本的 WAV 讓人盲聽 A/B。

頻段（TUBE 1~10kHz／TAPE 10~20kHz）、最大提升量（`_SAT_MAX_BOOST`）、drive 上限
（`_SAT_TUBE_DRIVE_DB`／`_SAT_TAPE_DRIVE_DB`）、管式偏壓（`_SAT_TUBE_BIAS`）都是起始值，**還沒用真人聲
聽過**——用這支把真實人聲渲染出來聽，再回頭調 `ui/effects.py` 的 `_SAT_*` 常數。

用法（在專案根目錄執行）：
    python tools/saturation_render.py "路徑\\到\\人聲.wav"
    python tools/saturation_render.py                # 不給路徑就用 assets/examples/ 裡的範例人聲

輸出到系統暫存資料夾的 mixmentor_saturation_out/（不污染專案；路徑會印出來）：
    00_原始.wav
    01_TUBE30.wav / 02_TUBE60.wav / 03_TUBE100.wav      <- 中頻管式
    04_TAPE30.wav / 05_TAPE60.wav / 06_TAPE100.wav      <- 高頻磁帶
    07_TUBE60_TAPE60.wav
只有人聲、沒有 Reverb／其他效果器（單獨聽飽和）。每個版本會印整體響度變化跟峰值；峰值超過 0dBFS 的
版本寫檔時會被 16-bit 削掉，聽的時候注意。
"""
import sys
import tempfile
from pathlib import Path

try:  # 專案路徑含中文，Windows 主控台 cp1252 直接 print 會 UnicodeEncodeError
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402

from ui.audio_io import load_audio, resample_linear  # noqa: E402
from ui.effects import SaturationParams, Saturator  # noqa: E402

SR = 44100
BLK = 512
EXAMPLES = _ROOT / "assets" / "examples"


def find_input() -> Path:
    if len(sys.argv) > 1:
        return Path(sys.argv[1])
    for pattern in ("*人聲*.wav", "*人聲*.mp3", "*.wav", "*.mp3"):
        hits = sorted(EXAMPLES.glob(pattern))
        if hits:
            return hits[0]
    raise SystemExit(f"沒給路徑，也在 {EXAMPLES} 找不到音檔。")


def render(x: np.ndarray, params: SaturationParams) -> np.ndarray:
    sat = Saturator(SR, params)
    sat.process(np.zeros((BLK, 2), np.float32))  # 先淡入完（第一個 block 是從 0 淡入）
    return np.concatenate([sat.process(x[i:i + BLK]) for i in range(0, x.shape[0], BLK)])


def rms_db(a: np.ndarray) -> float:
    return float(20 * np.log10(np.sqrt((a.astype(np.float64) ** 2).mean()) + 1e-12))


def main() -> None:
    src = find_input()
    print(f"read: {src}")
    audio = load_audio(str(src))
    x = resample_linear(audio.samples, audio.sample_rate, SR)
    x = (x[:, :1].repeat(2, axis=1) if x.shape[1] == 1 else x[:, :2]).astype(np.float32)
    print(f"  {audio.duration_sec:.1f}s, {audio.sample_rate} Hz, peak {20 * np.log10(np.abs(x).max() + 1e-12):.1f} dBFS")

    out_dir = Path(tempfile.gettempdir()) / "mixmentor_saturation_out"
    out_dir.mkdir(exist_ok=True)
    jobs = [
        ("00_原始", SaturationParams(0.0, 0.0)),
        ("01_TUBE30", SaturationParams(0.3, 0.0)),
        ("02_TUBE60", SaturationParams(0.6, 0.0)),
        ("03_TUBE100", SaturationParams(1.0, 0.0)),
        ("04_TAPE30", SaturationParams(0.0, 0.3)),
        ("05_TAPE60", SaturationParams(0.0, 0.6)),
        ("06_TAPE100", SaturationParams(0.0, 1.0)),
        ("07_TUBE60_TAPE60", SaturationParams(0.6, 0.6)),
    ]
    base = rms_db(x)
    print()
    for name, p in jobs:
        y = render(x, p)
        sf.write(out_dir / f"{name}.wav", y, SR, subtype="PCM_16")
        peak = 20 * np.log10(np.abs(y).max() + 1e-12)
        warn = "  ⚠ 超過 0dBFS（寫檔被削）" if peak > 0 else ""
        print(f"  {name}.wav  ->  響度 {rms_db(y) - base:+.2f} dB, peak {peak:.1f} dBFS{warn}")
    print(f"\ndone -> {out_dir}")


if __name__ == "__main__":
    main()
