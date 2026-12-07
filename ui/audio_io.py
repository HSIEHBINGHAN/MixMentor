"""
音訊解碼共用模組。

只負責「檔案路徑 → 解碼結果（PCM資料＋metadata＋波形包絡線）」，不碰任何Qt元件，
之後 Step 2 真正的即時播放引擎需要的 PCM 資料源頭也是這裡，方便重用。

WAV（及其他 libsndfile 原生支援的格式）用 `soundfile`；MP3 用 `miniaudio`
（純wheel、內建解碼器，不依賴系統安裝 ffmpeg，這台開發機測過沒有 ffmpeg）。
"""

from __future__ import annotations

import os
from dataclasses import dataclass

import numpy as np
import soundfile as sf

try:
    import miniaudio
except Exception:  # pragma: no cover - 防禦性處理
    miniaudio = None


class AudioLoadError(Exception):
    """讀取／解碼音訊檔案失敗時丟出，訊息面向使用者（會直接顯示在UI上）。"""


@dataclass
class LoadedAudio:
    path: str
    filename: str
    sample_rate: int
    channels: int
    duration_sec: float
    envelope: np.ndarray  # shape (N,)，0~1 正規化振幅包絡線，給迷你波形畫
    samples: np.ndarray  # shape (frames, channels)，完整解碼PCM，float32，給播放引擎用


def load_audio(path: str, envelope_points: int = 400) -> LoadedAudio:
    """讀取並完整解碼音訊檔案。失敗時一律丟出 AudioLoadError，不讓例外原樣往外爆。"""
    if not os.path.isfile(path):
        raise AudioLoadError("找不到這個檔案")

    ext = os.path.splitext(path)[1].lower()
    try:
        if ext == ".mp3":
            samples, sample_rate, channels = _decode_mp3(path)
        else:
            # .wav 以及其他 libsndfile 原生支援的格式
            samples, sample_rate, channels = _decode_with_soundfile(path)
    except AudioLoadError:
        raise
    except Exception as exc:  # noqa: BLE001 - 統一包裝成使用者看得懂的錯誤
        raise AudioLoadError(f"無法讀取此音訊檔案（{exc}）") from exc

    if samples.shape[0] == 0:
        raise AudioLoadError("這個音訊檔案沒有內容")

    duration_sec = samples.shape[0] / sample_rate
    envelope = _build_envelope(samples, envelope_points)

    return LoadedAudio(
        path=path,
        filename=os.path.basename(path),
        sample_rate=sample_rate,
        channels=channels,
        duration_sec=duration_sec,
        envelope=envelope,
        samples=samples,
    )


def resample_linear(samples: np.ndarray, orig_sr: int, target_sr: int) -> np.ndarray:
    """逐聲道線性重取樣（不需要 scipy）。取樣率相同時直接原樣傳回，不做無意義的重算。

    給播放引擎用：兩軌取樣率不一致時，統一轉成引擎的取樣率再混音。線性內插畫質
    比不上 sinc/多相濾波重取樣，但對這個階段的即時混音來說夠用、實作也單純。
    """
    if orig_sr == target_sr or samples.shape[0] == 0:
        return samples

    n_frames = samples.shape[0]
    duration = n_frames / orig_sr
    new_n_frames = max(1, int(round(duration * target_sr)))

    orig_positions = np.arange(n_frames) / orig_sr
    new_positions = np.arange(new_n_frames) / target_sr

    out = np.empty((new_n_frames, samples.shape[1]), dtype=np.float32)
    for ch in range(samples.shape[1]):
        out[:, ch] = np.interp(new_positions, orig_positions, samples[:, ch])
    return out


def _decode_with_soundfile(path: str) -> tuple[np.ndarray, int, int]:
    data, sample_rate = sf.read(path, dtype="float32", always_2d=True)
    return data, sample_rate, data.shape[1]


def _decode_mp3(path: str) -> tuple[np.ndarray, int, int]:
    if miniaudio is None:
        raise AudioLoadError("缺少 miniaudio 套件，無法解碼 MP3")

    # 檔案由 Python 自己讀進記憶體再解碼：miniaudio.decode_file() 在 Windows
    # 開不了含中文等非 ASCII 字元的路徑（中文檔名、中文資料夾都會失敗）。
    with open(path, "rb") as f:
        encoded = f.read()
    # 先讀原始檔案的實際取樣率／聲道數，decode 時指定同樣的值，
    # 避免 miniaudio 預設把所有檔案都重新取樣成 44100Hz/雙聲道。
    info = miniaudio.mp3_get_info(encoded)
    decoded = miniaudio.decode(
        encoded,
        output_format=miniaudio.SampleFormat.FLOAT32,
        nchannels=info.nchannels,
        sample_rate=info.sample_rate,
    )
    raw = np.frombuffer(bytes(decoded.samples), dtype=np.float32)
    channels = decoded.nchannels
    data = raw.reshape(-1, channels)
    return data, decoded.sample_rate, channels


def _build_envelope(samples: np.ndarray, points: int) -> np.ndarray:
    """把多聲道PCM壓成單聲道振幅，再downsample成固定點數的包絡線（0~1正規化），給迷你波形畫。"""
    mono = np.abs(samples).mean(axis=1)
    n = mono.shape[0]
    if n == 0:
        return np.zeros(points, dtype=np.float32)

    points = max(1, min(points, n))
    # 頭尾補齊到能整除，再 reshape 成 (points, chunk) 取每段最大值
    chunk = n // points
    trimmed = mono[: chunk * points]
    if chunk == 0:
        envelope = np.pad(mono, (0, points - n))
    else:
        envelope = trimmed.reshape(points, chunk).max(axis=1)

    peak = float(envelope.max()) if envelope.size else 0.0
    if peak > 1e-6:
        envelope = envelope / peak
    return envelope.astype(np.float32)
