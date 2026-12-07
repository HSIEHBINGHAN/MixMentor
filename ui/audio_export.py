"""
匯出音訊（2026-10-27，V1.4.3）：把目前的混音離線算成一個音檔。不碰任何 Qt 元件，方便單元測試。

**匯出的聲音＝播放時聽到的聲音**：`Step2Workspace.build_export_engine()` 用 `PlaybackEngine.offline_copy()` 複製一份
沒有音效裝置的引擎（同樣的音軌、音量推桿／靜音／偏移、人聲處理順序，各效果器掛上目前的參數），這裡用
`PlaybackEngine.offline_blocks()` 從 0 秒照順序算到結尾——跟 audio callback 走同一個 `_mix_block()`、同樣的 block
大小（設定頁的 Buffer Size），所以跟「從頭播一次」的輸出逐樣本一模一樣（`tools/export_audio_test.py` 驗證）。差別
只有：不即時（算多快就多快，512 時範例歌曲約 4.5 倍速）、不經過設定頁的「主音量」（那是監聽音量，不是混音的一部分）。
（block 大小不能另外加大來加速：飽和器第一次處理時在一個 block 內淡入，block 不一樣開頭就差一點。）

- 延遲補償：有延遲的 VST 時引擎把開頭的延遲丟掉、結尾多算，檔案的 0 秒＝內容的 0 秒（`offline_blocks()`）。
- 尾巴：全曲結尾之後 Reverb／VST 的尾巴還在就繼續算（最多 `END_BUFFER_SEC`），尾巴後面低於 `_TAIL_FLOOR` 的
  安靜部分剪掉，檔案不會多出好幾秒靜音；全曲長度本身（包含伴奏結尾本來就有的安靜）不剪。
- 削波：整數格式（WAV 16/24-bit、FLAC、MP3）超過 ±1 一定會被削掉（這裡自己 clip，並數有幾個 frame 被削，結果
  裡告訴使用者）；32-bit 浮點 WAV 原樣保留超過的部分。
- 寫檔：先寫到同資料夾的暫存檔（`<檔名>.part`），整個完成才換成正式檔名；取消／失敗就刪掉暫存檔，原本同名的
  檔案不會被寫到一半的內容蓋掉。
"""

from __future__ import annotations

import errno
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf

from .playback_engine import END_BUFFER_SEC, ENGINE_CHANNELS, PlaybackEngine

_TAIL_FLOOR = 10.0 ** (-96.0 / 20.0)  # 尾巴剪到哪：-96 dBFS（16-bit 最小的一階）以下當作已經安靜
_MP3_MAX_SAMPLE_RATE = 48000  # MP3（LAME）最高只支援 48 kHz


class ExportError(Exception):
    """匯出失敗，訊息面向使用者。"""


@dataclass(frozen=True)
class ExportFormat:
    key: str
    label: str        # 檔案對話框的篩選器文字（不能有半形括號，Qt 用最後的 (*.ext) 解析副檔名）
    ext: str
    container: str    # soundfile 的 format
    subtype: str
    float_output: bool = False
    options: tuple = ()  # 額外的 soundfile 參數 ((名稱, 值), ...)

    @property
    def file_filter(self) -> str:
        return f"{self.label} (*{self.ext})"


EXPORT_FORMATS = (
    ExportFormat("wav24", "WAV 24-bit", ".wav", "WAV", "PCM_24"),
    ExportFormat("wav16", "WAV 16-bit（CD 規格）", ".wav", "WAV", "PCM_16"),
    ExportFormat("wav32f", "WAV 32-bit 浮點", ".wav", "WAV", "FLOAT", float_output=True),
    ExportFormat("flac", "FLAC 24-bit（無損壓縮）", ".flac", "FLAC", "PCM_24"),
    # compression_level 0＝最高品質；CONSTANT 時就是 320 kbps（實測 322 kbps）
    ExportFormat("mp3", "MP3 320 kbps", ".mp3", "MP3", "MPEG_LAYER_III",
                 options=(("compression_level", 0.0), ("bitrate_mode", "CONSTANT"))),
)
DEFAULT_FORMAT_KEY = "wav24"


def format_by_key(key) -> ExportFormat:
    for fmt in EXPORT_FORMATS:
        if fmt.key == key:
            return fmt
    return format_by_key(DEFAULT_FORMAT_KEY)


def format_by_filter(file_filter: str) -> ExportFormat:
    for fmt in EXPORT_FORMATS:
        if fmt.file_filter == file_filter:
            return fmt
    return format_by_key(DEFAULT_FORMAT_KEY)


def resolve_export_target(path: str, file_filter: str) -> tuple[str, ExportFormat]:
    """檔案對話框回來的路徑＋選的篩選器 → (最終路徑, 格式)。
    - 沒打副檔名 → 補上篩選器的副檔名；
    - 打的副檔名跟篩選器不同、但是認得的（例如選了 WAV 卻打 song.mp3）→ 照打的副檔名（同副檔名有好幾種時用第一種）；
    - 不認得的副檔名（song.v2）→ 當成檔名的一部分，後面補上篩選器的副檔名。"""
    fmt = format_by_filter(file_filter)
    suffix = Path(path).suffix.lower()
    if suffix == fmt.ext:
        return path, fmt
    for other in EXPORT_FORMATS:
        if other.ext == suffix:
            return path, other
    return path + fmt.ext, fmt


def check_supported(fmt: ExportFormat, sample_rate: int) -> str:
    """這個格式能不能用目前的取樣率匯出；不行回傳給使用者看的原因，可以回傳空字串。"""
    if fmt.container == "MP3" and sample_rate > _MP3_MAX_SAMPLE_RATE:
        return (f"MP3 最高只支援 48 kHz，目前混音的取樣率是 {sample_rate / 1000:g} kHz。"
                f"請改用 WAV／FLAC，或到「設定」把取樣率改成 44.1／48 kHz。")
    return ""


def safe_file_stem(name: str, fallback: str = "未命名專案") -> str:
    """專案名稱 → 可以當檔名的字串（Windows 不允許的字元換成「_」，結尾的點／空白拿掉）。"""
    cleaned = "".join("_" if ch in '<>:"/\\|?*' or ord(ch) < 32 else ch for ch in name).strip().rstrip(". ")
    return cleaned or fallback


@dataclass
class ExportResult:
    path: str
    fmt: ExportFormat
    sample_rate: int
    frames: int          # 檔案長度（樣本數）
    peak: float          # 削波之前的峰值（線性，1.0＝0 dBFS）
    clipped_frames: int  # 有幾個 frame 超過 ±1（整數格式會被削掉；浮點格式原樣保留）
    elapsed_sec: float

    @property
    def duration_sec(self) -> float:
        return self.frames / self.sample_rate

    @property
    def peak_db(self) -> float:
        return float(20.0 * np.log10(self.peak)) if self.peak > 1e-9 else -np.inf


def _friendly_os_error(exc: OSError, path: str) -> str:
    if isinstance(exc, PermissionError) or exc.errno == errno.EACCES:
        return f"沒有權限寫入這個位置（{Path(path).parent}），請換一個資料夾。"
    if exc.errno == errno.ENOSPC:
        return "磁碟空間不足，請清出一些空間或換一個磁碟。"
    if isinstance(exc, FileNotFoundError):
        return f"找不到這個資料夾（{Path(path).parent}）。"
    return f"無法寫入檔案（{exc}）"


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def render_to_file(
    engine: PlaybackEngine,
    path: str,
    fmt: ExportFormat,
    progress=None,
    cancel: threading.Event | None = None,
    max_tail_sec: float = END_BUFFER_SEC,
) -> ExportResult | None:
    """用離線引擎把整首混音算出來寫成 `path`。`progress(done_frames, total_frames)` 每個 block 呼叫一次
    （尾巴階段 done 會超過 total）；`cancel` 被設定就停下來、刪掉暫存檔、回傳 None。失敗丟 `ExportError`。
    這個函式會跑很久（整首歌的 DSP），要在背景執行緒呼叫。"""
    sample_rate = engine.sample_rate
    total = engine.total_frames()
    if total <= 0:
        raise ExportError("沒有可以匯出的音訊。")
    reason = check_supported(fmt, sample_rate)
    if reason:
        raise ExportError(reason)

    t0 = time.perf_counter()
    tmp = path + ".part"
    stats = _Stats()
    done = 0
    tail: list[np.ndarray] = []  # 全曲長度之後的部分：先留著，最後剪掉安靜的結尾才寫
    try:
        f = sf.SoundFile(tmp, "w", samplerate=sample_rate, channels=ENGINE_CHANNELS,
                         format=fmt.container, subtype=fmt.subtype, **dict(fmt.options))
    except (OSError, RuntimeError) as exc:  # LibsndfileError 是 RuntimeError
        raise ExportError(_open_error(exc, path)) from exc
    try:
        with f:
            for block in engine.offline_blocks(max_tail_sec):
                if cancel is not None and cancel.is_set():
                    raise _Cancelled
                n = block.shape[0]
                head = max(0, min(n, total - done))  # 還在全曲長度以內的部分
                if head:
                    stats.write(f, block[:head], fmt)
                if head < n:
                    tail.append(block[head:])
                done += n
                if progress is not None:
                    progress(done, total)
            frames = total
            if tail:
                rest = np.concatenate(tail)
                loud = np.flatnonzero(np.abs(rest).max(axis=1) > _TAIL_FLOOR)
                if loud.size:
                    stats.write(f, rest[: loud[-1] + 1], fmt)
                    frames += int(loud[-1]) + 1
        try:
            os.replace(tmp, path)
        except OSError as exc:
            if not os.path.exists(path):
                raise
            # 同名檔案取代不了：Windows 上檔案被別的程式開著（播放器）是 WinError 5／32，都歸到這裡
            _remove_quietly(tmp)
            raise ExportError(f"「{Path(path).name}」沒辦法取代：可能正在被其他程式使用（例如播放器開著它），"
                              f"或是唯讀檔案。關掉它再匯出一次，或換一個檔名。") from exc
    except _Cancelled:
        _remove_quietly(tmp)
        return None
    except OSError as exc:
        _remove_quietly(tmp)
        raise ExportError(_friendly_os_error(exc, path)) from exc
    except RuntimeError as exc:
        _remove_quietly(tmp)
        raise ExportError(f"無法寫入檔案（{exc}）") from exc
    except BaseException:
        _remove_quietly(tmp)
        raise
    return ExportResult(path, fmt, sample_rate, frames, stats.peak, stats.clipped, time.perf_counter() - t0)


class _Cancelled(Exception):
    pass


class _Stats:
    """寫檔時順便記峰值、有幾個 frame 超過 ±1。"""

    def __init__(self) -> None:
        self.peak = 0.0
        self.clipped = 0

    def write(self, f: sf.SoundFile, block: np.ndarray, fmt: ExportFormat) -> None:
        """整數格式先自己削到 ±1 再寫（浮點格式原樣寫）。"""
        frame_peak = np.abs(block).max(axis=1)
        self.peak = max(self.peak, float(frame_peak.max()))
        over = int(np.count_nonzero(frame_peak > 1.0))
        self.clipped += over
        if over and not fmt.float_output:
            block = np.clip(block, -1.0, 1.0)
        f.write(block)


def _open_error(exc: Exception, path: str) -> str:
    if isinstance(exc, OSError):
        return _friendly_os_error(exc, path)
    folder = Path(path).parent
    if not folder.is_dir():
        return f"找不到這個資料夾（{folder}）。"
    if not os.access(folder, os.W_OK):
        return f"沒有權限寫入這個位置（{folder}），請換一個資料夾。"
    return f"無法建立檔案（{exc}）"
