"""離線把一段人聲跑過 Reverb，輸出多個版本的 WAV 讓人盲聽 A/B。

Reverb 的 IR（RT60／頻譜形狀）、混響量對照曲線（`_REVERB_RETURN_FLOOR_DB`／
`_REVERB_AMOUNT_CURVE`）、各空間的早期反射都是起始值，**還沒用真人聲聽過**——用這支把
真實人聲渲染出來聽，再回頭調 `ui/effects.py` 的 `_REVERB_SPECS`／混響量常數。

用法（在專案根目錄執行）：
    python tools/reverb_render.py "路徑\到\人聲.wav"
    python tools/reverb_render.py                # 不給路徑就找 assets/examples/ 裡第一個音檔

輸出到系統暫存資料夾的 mixmentor_reverb_out/（不污染專案；路徑會印出來）：
    00_原始(混響量0).wav
    01_PLATE_混響量30.wav / 02_ROOM_混響量30.wav / 03_HALL_混響量30.wav   <- 三種空間同一混響量比較
    04_PLATE_混響量15.wav / 05_PLATE_混響量60.wav                         <- 混響量對照
    06_PLATE_混響量30_predelay0.wav / 07_PLATE_混響量30_predelay60.wav     <- Pre-delay 對照
輸出是「人聲＋混響」，沒有伴奏；結尾多補 4 秒讓殘響尾巴完整播完。
每個版本會印濕/乾 RMS 比（dB）與峰值。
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

import numpy as np
import soundfile as sf
from ui.audio_io import load_audio, resample_linear
from ui.effects import Reverb, ReverbParams

SR = 44100
BLK = 512
TAIL_SEC = 4.0
EXAMPLES = _ROOT / "assets" / "examples"


def find_input() -> Path:
    if len(sys.argv) > 1:
        return Path(sys.argv[1])
    for ext in ("*.wav", "*.mp3", "*.flac", "*.WAV", "*.MP3"):
        hits = sorted(EXAMPLES.glob(ext))
        if hits:
            return hits[0]
    raise SystemExit(f"沒給路徑，也在 {EXAMPLES} 找不到音檔。把人聲丟進那個資料夾，或直接給路徑。")


def render(x: np.ndarray, params: ReverbParams) -> np.ndarray:
    rv = Reverb(SR, params, block_size=BLK)
    pad = (-x.shape[0]) % BLK
    x = np.concatenate([x, np.zeros((pad, 2), np.float32)])
    return np.concatenate([rv.process(x[i : i + BLK]) for i in range(0, x.shape[0], BLK)])


def rms_db(a: np.ndarray) -> float:
    return 20 * np.log10(np.sqrt((a.astype(np.float64) ** 2).mean()) + 1e-12)


def main() -> None:
    src = find_input()
    print(f"read: {src}")
    audio = load_audio(str(src))
    x = resample_linear(audio.samples, audio.sample_rate, SR)
    x = x[:, :1].repeat(2, axis=1) if x.shape[1] == 1 else x[:, :2]
    x = np.concatenate([x, np.zeros((int(TAIL_SEC * SR), 2), np.float32)]).astype(np.float32)
    print(f"  {audio.duration_sec:.1f}s, {audio.sample_rate} Hz, peak {20 * np.log10(np.abs(x).max() + 1e-12):.1f} dBFS")

    out_dir = Path(tempfile.gettempdir()) / "mixmentor_reverb_out"
    out_dir.mkdir(exist_ok=True)

    jobs = [
        ("00_原始(混響量0)", ReverbParams("plate", 0.0, 20.0)),
        ("01_PLATE_混響量30", ReverbParams("plate", 0.30, 20.0)),
        ("02_ROOM_混響量30", ReverbParams("room", 0.30, 20.0)),
        ("03_HALL_混響量30", ReverbParams("hall", 0.30, 20.0)),
        ("04_PLATE_混響量15", ReverbParams("plate", 0.15, 20.0)),
        ("05_PLATE_混響量60", ReverbParams("plate", 0.60, 20.0)),
        ("06_PLATE_混響量30_predelay0", ReverbParams("plate", 0.30, 0.0)),
        ("07_PLATE_混響量30_predelay60", ReverbParams("plate", 0.30, 60.0)),
    ]
    print()
    for name, p in jobs:
        y = render(x, p)[: x.shape[0]]
        sf.write(out_dir / f"{name}.wav", y, SR, subtype="PCM_16")  # 16-bit：float32 每檔 30MB 太大
        wet = y - x
        wet_db = "n/a (dry)" if p.amount == 0 else f"{rms_db(wet) - rms_db(x):+.1f} dB"
        print(f"  {name}.wav  ->  wet/dry RMS {wet_db}, peak {20 * np.log10(np.abs(y).max() + 1e-12):.1f} dBFS")

    print(f"\ndone -> {out_dir}")


if __name__ == "__main__":
    main()
