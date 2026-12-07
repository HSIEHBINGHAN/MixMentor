"""音訊匯入模組（ui/audio_io.py，規格書 FR-1）驗證。在專案根目錄執行：
    python tools/audio_io_test.py            (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

對應 STP 的 TC-01～03（後端部分；「錯誤顯示紅字、開始混音維持停用」屬 UI，不在這支）
與 TC-09 的重取樣部分。測試音檔都在暫存資料夾現場產生（soundfile 寫 WAV／MP3），
跑完就刪，不會留下檔案：
  - WAV：各種取樣率／聲道／位元深度 → metadata 正確、內容逐 sample 對得上、聲道沒對調
  - MP3：取樣率／聲道保持原始值（不被 miniaudio 預設重取樣成 44.1kHz 雙聲道，見 CLAUDE.md
    坑第 10 點）、1kHz 正弦解碼後還是 1kHz
  - 路徑含中文／空白／重音字母 → WAV、MP3 都要讀得到（使用者的檔名、專案資料夾都是中文）
  - 錯誤輸入（不存在、資料夾、空檔、亂碼、0 frame、不支援格式）→ 一律 AudioLoadError，
    訊息是給使用者看的中文，不讓其他例外原樣爆出去
  - 波形包絡線：點數、0~1 正規化、靜音不除以零、形狀跟著音量走
  - resample_linear：同取樣率原樣傳回、長度／聲道／頻率／音量保持
  - assets/examples 的範例音檔（有的話）能完整解碼
"""
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402

from ui.audio_io import AudioLoadError, load_audio, resample_linear  # noqa: E402

_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def sine(sr: int, seconds: float, channels: int = 1, amp: float = 0.5) -> np.ndarray:
    """左聲道 1kHz、右聲道 1.5kHz（振幅減半），讀回來可以分辨聲道有沒有對調。"""
    t = np.arange(int(round(seconds * sr))) / sr
    cols = [amp * np.sin(2 * np.pi * 1000.0 * t), 0.5 * amp * np.sin(2 * np.pi * 1500.0 * t)]
    return np.stack(cols[:channels], axis=1).astype(np.float32)


def dominant_hz(x: np.ndarray, sr: int) -> float:
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    return float(np.argmax(spec) * sr / len(x))


def rms_db(x: np.ndarray) -> float:
    return float(20 * np.log10(np.sqrt(np.mean(np.square(x, dtype=np.float64))) + 1e-12))


def write_mp3(path: Path, data: np.ndarray, sr: int) -> None:
    sf.write(str(path), data, sr, format="MP3", subtype="MPEG_LAYER_III")


def try_load(path: Path, **kwargs):
    """回傳 (LoadedAudio 或 None, 錯誤說明)；任何例外都轉成說明文字，不讓測試中斷。"""
    try:
        return load_audio(str(path), **kwargs), ""
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"


def expect_load_error(path: Path, label: str, message: str | None = None) -> None:
    try:
        load_audio(str(path))
    except AudioLoadError as exc:
        text = str(exc)
        if message is None:
            check(bool(text), f"{label} → AudioLoadError（{text}）")
        else:
            check(text == message, f"{label} → AudioLoadError「{text}」（預期「{message}」）")
        return
    except Exception as exc:  # noqa: BLE001
        check(False, f"{label} → 丟出非預期例外 {type(exc).__name__}: {exc}")
        return
    check(False, f"{label} → 沒有丟出錯誤")


MP3_OK = "MP3" in sf.available_formats()
_tmp = tempfile.TemporaryDirectory(prefix="mixmentor_audio_io_")
base = Path(_tmp.name)

try:
    print("── 1. WAV：取樣率／聲道／位元深度 → metadata 與內容 ──")
    tolerance = {"PCM_16": 4e-5, "PCM_24": 2e-7, "FLOAT": 1e-9}  # 量化誤差上限
    for sr, ch, subtype in ((44100, 1, "PCM_16"), (48000, 2, "PCM_24"), (22050, 2, "FLOAT"), (96000, 1, "PCM_16")):
        label = f"{sr}Hz/{ch}ch/{subtype}"
        x = sine(sr, 1.0, ch)
        path = base / f"wav_{sr}_{ch}_{subtype}.wav"
        sf.write(str(path), x, sr, subtype=subtype)
        a, err = try_load(path)
        if a is None:
            check(False, f"{label} 讀取失敗（{err}）")
            continue
        check(a.sample_rate == sr and a.channels == ch, f"{label}：取樣率 {a.sample_rate}、聲道 {a.channels}")
        check(a.samples.shape == (sr, ch) and a.samples.dtype == np.float32,
              f"{label}：samples shape {a.samples.shape}、dtype {a.samples.dtype}")
        check(abs(a.duration_sec - 1.0) < 1e-9, f"{label}：時長 {a.duration_sec:.6f}s")
        check(a.filename == path.name and a.path == str(path), f"{label}：filename／path 正確")
        diff = float(np.abs(a.samples - x).max())
        check(diff <= tolerance[subtype], f"{label}：內容最大誤差 {diff:.1e}（上限 {tolerance[subtype]:.0e}）")
        if ch == 2:
            hz = (dominant_hz(a.samples[:, 0], sr), dominant_hz(a.samples[:, 1], sr))
            check(abs(hz[0] - 1000) < 2 and abs(hz[1] - 1500) < 2, f"{label}：左 {hz[0]:.0f}Hz／右 {hz[1]:.0f}Hz，聲道沒對調")

    print("\n── 2. MP3：取樣率／聲道保持原始值，音高不變 ──")
    if not MP3_OK:
        print("  [SKIP] 這台的 libsndfile 不能寫 MP3，無法產生測試檔")
    for sr, ch in ((48000, 1), (44100, 2), (22050, 2)):
        if not MP3_OK:
            break
        label = f"MP3 {sr}Hz/{ch}ch"
        x = sine(sr, 2.0, ch)
        path = base / f"mp3_{sr}_{ch}.mp3"
        write_mp3(path, x, sr)
        a, err = try_load(path)
        if a is None:
            check(False, f"{label} 讀取失敗（{err}）")
            continue
        check(a.sample_rate == sr and a.channels == ch,
              f"{label}：讀回 {a.sample_rate}Hz/{a.channels}ch（保持原始規格）")
        check(a.samples.dtype == np.float32 and bool(np.all(np.isfinite(a.samples))), f"{label}：float32、全部 finite")
        check(abs(a.duration_sec - 2.0) < 0.1, f"{label}：時長 {a.duration_sec:.3f}s（編碼器補零容許 ±0.1s）")
        mid = a.samples[sr // 2: sr // 2 + sr]  # 避開編碼器頭尾的補零
        hz = dominant_hz(mid[:, 0], a.sample_rate)
        check(abs(hz - 1000) < 3, f"{label}：左聲道 {hz:.0f}Hz（1kHz 沒變調）")
        if ch == 2:
            hz_r = dominant_hz(mid[:, 1], a.sample_rate)
            check(abs(hz_r - 1500) < 3, f"{label}：右聲道 {hz_r:.0f}Hz，聲道沒對調")
        peak = float(np.abs(mid[:, 0]).max())
        check(abs(peak - 0.5) < 0.05, f"{label}：峰值 {peak:.3f}（原始 0.5）")

    print("\n── 3. 路徑含中文／空白／重音字母（檔名、資料夾分開測）──")
    odd_dir = base / "中文資料夾 檔案"
    odd_dir.mkdir()
    exts = (".wav", ".mp3") if MP3_OK else (".wav",)
    cases = []
    for ext in exts:
        cases += [
            (base / f"with space{ext}", "檔名有空白"),
            (base / f"測試 人聲 (中文){ext}", "中文檔名"),
            (base / f"café vocal{ext}", "重音字母檔名"),
            (odd_dir / f"vocal{ext}", "英文檔名放在中文資料夾"),
        ]
    for path, label in cases:
        x = sine(48000, 0.5, 2)
        if path.suffix == ".mp3":
            write_mp3(path, x, 48000)
        else:
            sf.write(str(path), x, 48000)
        a, err = try_load(path)
        ok = a is not None and a.sample_rate == 48000 and a.channels == 2
        check(ok, f"{path.suffix.upper()[1:]} {label}「{path.relative_to(base)}」可以讀取" + (f"（{err}）" if err else ""))

    print("\n── 4. 錯誤輸入 → 一律 AudioLoadError，訊息給使用者看 ──")
    expect_load_error(base / "不存在.wav", "不存在的檔案", "找不到這個檔案")
    expect_load_error(base, "傳入資料夾", "找不到這個檔案")
    empty = base / "empty.wav"
    empty.write_bytes(b"")
    expect_load_error(empty, "0 byte 的 .wav")
    rng = np.random.default_rng(20261024)
    for name in ("garbage.wav", "garbage.mp3"):
        path = base / name
        path.write_bytes(rng.integers(0, 256, 4096, dtype=np.uint8).tobytes())
        expect_load_error(path, f"亂碼內容的 {path.suffix}")
    no_frames = base / "no_frames.wav"
    sf.write(str(no_frames), np.zeros((0, 1), np.float32), 44100)
    expect_load_error(no_frames, "0 frame 的 WAV", "這個音訊檔案沒有內容")
    text_file = base / "notes.txt"
    text_file.write_text("這不是音訊", encoding="utf-8")
    expect_load_error(text_file, "文字檔")

    print("\n── 5. 波形包絡線 ──")
    sr = 44100
    t = np.arange(sr) / sr
    quiet_loud = np.where(t < 0.5, 0.1, 0.8) * np.sin(2 * np.pi * 440 * t)
    path = base / "quiet_loud.wav"
    sf.write(str(path), quiet_loud.astype(np.float32), sr, subtype="FLOAT")
    a, err = try_load(path)
    if a is None:
        check(False, f"包絡線測試檔讀取失敗（{err}）")
    else:
        env = a.envelope
        check(env.shape == (400,) and env.dtype == np.float32, f"預設 400 點 float32（{env.shape}, {env.dtype}）")
        check(abs(float(env.max()) - 1.0) < 1e-6 and float(env.min()) >= 0.0, "正規化到 0~1、最大值 1")
        first, second = float(env[:190].mean()), float(env[210:].mean())
        check(abs(first - 0.125) < 0.02 and second > 0.95, f"前半 {first:.3f}（預期 0.125）、後半 {second:.3f}")
        a50, _ = try_load(path, envelope_points=50)
        check(a50 is not None and a50.envelope.shape == (50,), "envelope_points=50 → 50 點")
    silent = base / "silent.wav"
    sf.write(str(silent), np.zeros((22050, 2), np.float32), 44100)
    a, err = try_load(silent)
    check(a is not None and a.envelope.shape == (400,) and not np.any(a.envelope),
          "全靜音 → 包絡線全 0（不除以零）" + (f"（{err}）" if err else ""))
    short = base / "short.wav"
    sf.write(str(short), sine(44100, 100 / 44100, 1), 44100, subtype="FLOAT")
    a, err = try_load(short)
    check(a is not None and a.envelope.shape == (100,), "只有 100 frame → 包絡線 100 點（不超過 frame 數）")

    print("\n── 6. resample_linear ──")
    x = sine(44100, 1.0, 2)
    check(resample_linear(x, 44100, 44100) is x, "同取樣率 → 原樣傳回同一個陣列")
    empty_in = np.zeros((0, 2), np.float32)
    check(resample_linear(empty_in, 44100, 48000).shape == (0, 2), "空輸入 → 原樣傳回")
    for src, dst, seconds in ((44100, 48000, 1.0), (48000, 44100, 1.0), (22050, 48000, 2.0)):
        label = f"{src}→{dst}"
        xs = sine(src, seconds, 2)
        y = resample_linear(xs, src, dst)
        expected_len = int(round(len(xs) / src * dst))
        check(y.shape == (expected_len, 2) and y.dtype == np.float32, f"{label}：shape {y.shape}（預期 ({expected_len}, 2)）、{y.dtype}")
        hz = (dominant_hz(y[:, 0], dst), dominant_hz(y[:, 1], dst))
        check(abs(hz[0] - 1000) < 2 and abs(hz[1] - 1500) < 2, f"{label}：頻率 {hz[0]:.0f}／{hz[1]:.0f}Hz 不變")
        loss = rms_db(y[:, 0]) - rms_db(xs[:, 0])
        check(abs(loss) < 0.5, f"{label}：音量變化 {loss:+.2f}dB（線性內插容許 ±0.5dB）")
    odd = resample_linear(sine(44100, 1001 / 44100, 1), 44100, 48000)
    check(len(odd) == 1090, f"1001 frame 44.1k→48k → {len(odd)} frame（預期 round(1089.5)=1090）")

    print("\n── 7. assets/examples 的範例音檔 ──")
    examples = sorted((ROOT / "assets" / "examples").glob("*.wav")) + sorted((ROOT / "assets" / "examples").glob("*.mp3"))
    if not examples:
        print("  [SKIP] assets/examples 沒有音檔")
    for path in examples:
        a, err = try_load(path)
        ok = a is not None and a.sample_rate >= 8000 and a.channels in (1, 2) and a.duration_sec > 1.0
        detail = err or f"{a.sample_rate}Hz/{a.channels}ch/{a.duration_sec:.1f}s"
        check(ok and bool(np.all(np.isfinite(a.samples))), f"{path.name}：{detail}")
finally:
    _tmp.cleanup()

print()
if _fails:
    print(f"❌ {len(_fails)} 項失敗：")
    for m in _fails:
        print("   -", m)
    sys.exit(1)
print("✅ 全部通過")
