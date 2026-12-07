"""
混音分析（AI 混音建議第 2 步，2026-10-29；規劃見 AI_MIX_ADVISOR_PLAN.md 第 4 節方案 D）。不碰 Qt。

仿 magic.METER 的七個面向，MixMentor 自己量：人聲比伴奏（＋頻段遮蔽）、音色、動態、齒音、寬度、空間感、
錄音檢查（原始人聲），另外附整首混音的響度／峰值。結果給第 3 步的 AI 對話視窗（`MixAnalysis.prompt_text()`），
也會存進專案（`to_dict()`／`from_dict()`）。

**量法是我們自己定義的**（magic.METER 沒有公開演算法），每一項的公式寫在各自的函式說明裡，`tools/mix_analysis_test.py`
用合成訊號驗證「量得準」。`TARGETS` 的參考範圍是用範例人聲＋MixMentor 自己的效果器校準的起始值（見 `TARGETS` 上面的
註解），之後拿真實歌曲回來調。**magic.METER 公開的熱門人聲中位數只有「人聲比伴奏」放進來（`reference`）**：其他項的
量法跟它差太多（例如它的空間感中位數 -13dB，在 MixMentor 要混響量開到 100 以上才到，熱門歌曲還有 delay、疊聲），
拿來當目標會叫學員把殘響加到很重。

資料流：
1. `render_stems(engine)`：用匯出那套離線引擎（`Step2Workspace.build_export_engine()`）算兩次——只有人聲（處理後、
   推桿後，多算 1 秒尾巴）、只有伴奏（推桿後）。延遲補償、偏移都跟播放一樣。分析時不管靜音（照樣算，`notes` 會寫）。
2. `analyze(stems)`：
   - 「在唱」用**原始人聲**（乾聲、放到時間軸上）判斷：處理後的人聲有殘響尾巴，會被當成在唱。
   - 處理後的人聲：音色、動態、齒音、寬度、空間感；人聲＋伴奏：人聲比伴奏、遮蔽、整首響度；
     原始人聲（整個檔案）：錄音檢查。
"""

from __future__ import annotations

import math
import threading
from dataclasses import asdict, dataclass, field

import numpy as np
from scipy.signal import butter, sosfilt

from .effects import la2a_peak_reduction_for
from .playback_engine import METER_COMP_GR, METER_DEESS_GR, METER_LA2A_GR, METER_LA2A_INPUT, PlaybackEngine

ANALYSIS_VERSION = 1

# ── 狀態 ──────────────────────────────────────────────
STATUS_OK = "ok"        # 在參考範圍內
STATUS_LOW = "low"      # 低於參考範圍
STATUS_HIGH = "high"    # 高於參考範圍
STATUS_WARN = "warn"    # 有問題要注意（錄音檢查、遮蔽、共鳴）
STATUS_NA = "na"        # 量不到
STATUS_LABELS = {STATUS_OK: "剛好", STATUS_LOW: "偏低", STATUS_HIGH: "偏高", STATUS_WARN: "要注意", STATUS_NA: "量不到"}

# ── 參考範圍：(下限, 上限, magic.METER 熱門人聲中位數或 None) ──
# 2026-10-29 用範例人聲（夜空中最亮的星）校準（scratchpad/analysis_calibrate.py 的結果）：
#   動態（大小聲差）：原始 14.0、預設 1176＋LA-2A 8.7、1176 Input +10／+20 → 5.1／4.9、只有 LA-2A 10.2
#   齒音：原始 -2.6、只有 1176 -0.6、去齒強度 50／100 → -8.8／-11.0、預設全部 -7.5
#   寬度：沒有殘響 0.3%、PLATE 混響量 10／30／50／70／100 → 3／7／13／23／45%、HALL／ROOM 30 → 10／12%
#   空間感：沒有殘響 -81~-97、PLATE 10／30／50／70／100 → -36／-30／-24／-22／-15、HALL 30 -21、ROOM 30 -28
#   人聲比伴奏：推桿都 0dB 時，原始 +4.5、預設效果器 -1.0
TARGETS = {
    "level": (-3.0, 2.0, -0.4),       # 人聲比伴奏（dB，K 加權響度）；-0.4 是 magic.METER 熱門中位數
    "tone": (-5.5, -1.5, None),       # 音色斜率（dB／八度，1/3 八度頻帶能量，250Hz~8kHz；預設效果器 -4.4）
    "dynamics": (5.0, 11.0, None),    # 句子之間的大小聲差（dB）
    "esses": (-9.0, 1.0, None),       # 齒音聽起來比母音大多少（dB）
    "width": (3.0, 30.0, None),       # 寬度（%：側聲道 ÷ 中聲道的振幅比）
    "space": (-35.0, -18.0, None),    # 句尾後 100~150ms 的殘響比句子結尾（dB）
}
MASKING_WARN_DB = -8.0      # 中高頻某段伴奏比人聲大這麼多以上 → 人聲被蓋住
RESONANCE_WARN_DB = 6.0     # 長期平均頻譜上某個頻率比周圍高這麼多以上 → 突出
REC_CLIP_LEVEL = 0.999      # 錄音：連續 3 個樣本以上到這裡算一處破音
REC_CLIP_RUN = 3
REC_HOT_PEAK_DB = -0.5      # 錄音峰值高於這個 → 太滿
REC_LOW_BODY_DB = -40.0     # 錄音主體低於這個 → 太小聲
REC_MIN_SNR_DB = 35.0       # 歌聲跟底噪差不到這麼多 → 底噪明顯
REC_HUM_WARN_DB = 10.0      # 50／60Hz 諧波比周圍高這麼多以上 → 哼聲
REC_MIN_BANDWIDTH_HZ = 11000.0
REC_ROOM_WARN_DB = -35.0    # 原始人聲句尾後 200~250ms 還有這麼大（比句尾）→ 錄音帶房間回音
REC_ROOM_WINDOW_SEC = (0.20, 0.25)  # 比空間感晚：100ms 時歌手常常還在收尾（範例人聲 -15~-30dB），那不是房間
REC_ROOM_MIN_PHRASES = 3

# ── 量測參數 ──────────────────────────────────────────
FRAME_SEC = 0.05            # 一般音框（RMS）
FINE_FRAME_SEC = 0.01       # 句尾、齒音、噴麥用的細音框
SIB_FRAME_SEC = 0.02        # 齒音音框
ABS_GATE_DB = -55.0         # 低於這個一定不算在唱
REL_GATE_DB = 25.0          # 比大聲的音框（第 95 百分位）小這麼多以上也不算在唱
MIN_GAP_SEC = 0.3           # 停這麼久以上才算一句結束
TAIL_WINDOW_SEC = (0.10, 0.15)
GAP_MARGIN_SEC = 0.3        # 量底噪的空白要離歌聲這麼遠
MIN_GAP_TOTAL_SEC = 1.0     # 空白加起來至少這麼長才量底噪／哼聲
DIGITAL_SILENCE_DB = -100.0
SPACE_FLOOR_DB = -60.0      # 空間感最低報到這裡（再低都是「沒有殘響」）
PHRASE_END_SEC = 0.3        # 空間感的比較基準：句尾前這麼長的音量
SIB_BAND_HZ = (5000.0, 12000.0)
SIB_RATIO = 0.4             # 5~12kHz 占整個音框能量這麼多以上 → 這個音框是齒音
SIB_MIN_FRAMES = 5          # 齒音音框少於這麼多 → 量不到
PLOSIVE_LOWPASS_HZ = 70.0
PLOSIVE_JUMP_DB = 15.0      # 低頻比平常高這麼多
PLOSIVE_LEVEL_DB = -10.0    # 而且低頻至少到主體 -10dB
STEM_TAIL_SEC = 1.0
MIN_SINGING_SEC = 3.0       # 唱不到這麼久：結果標「資料太少」

# 效果器實際壓了多少（2026-10-30）：AI 只看到旋鈕數值的話，會建議出「幾乎不壓」的值（使用者回報 LA-2A）。
# 分軌渲染人聲時，每個 block 讀一次引擎的衰減錶（1176＝block 內平均、LA-2A／去齒音＝block 內最大），只算人聲在唱的 block。
GR_METERS = (("compressor", METER_COMP_GR, "1176 壓縮"), ("la2a", METER_LA2A_GR, "LA-2A"),
             ("deesser", METER_DEESS_GR, "去齒音"))
GR_ACTIVE_DB = 1.0          # 壓超過這麼多才算「在壓」
GR_IDLE_DB = 0.3            # 平均低於這個、而且大聲時也不到 GR_ACTIVE_DB → 幾乎沒在壓
# LA-2A 的 Peak Reduction 轉到多少才會開始壓：用送進 LA-2A 的人聲「大聲的地方」（每個 block 偵測電平最大值的第 90
# 百分位；偵測電平是 3ms 平滑過的，比樣本峰值低好幾 dB，用樣本峰值算會差 30 幾）算，見 `effects.la2a_peak_reduction_for()`。
# 範例人聲（2026-10-30 量的）：Peak Reduction 0／30 → 完全不壓、45 → 大聲的地方 0.4 dB、60 → 平均 1.6 dB、100 → 7.9 dB；
# 算出來的「大聲的地方壓 1 dB」是 53、「壓 3 dB」是 65，跟實測對得上。
LA2A_INPUT_PERCENTILE = 90.0
LA2A_INPUT_KEY = "la2a_input"  # `Stems.gain_reduction` 裡放 LA-2A 輸入電平的 key

# 遮蔽的五個頻段：(下限, 上限, 名稱, 這段管什麼, 參與判斷嗎)
MASKING_BANDS = (
    (200.0, 500.0, "200–500 Hz", "厚度", False),   # 伴奏的低頻樂器本來就多，只列出來、不判斷
    (500.0, 1000.0, "500 Hz–1 kHz", "母音", False),
    (1000.0, 2500.0, "1–2.5 kHz", "清晰度", True),
    (2500.0, 5000.0, "2.5–5 kHz", "咬字", True),
    # 鈸、hi-hat 在這段本來就比人聲大（範例歌曲 -10dB），判斷的話幾乎每首都會被標
    (5000.0, 10000.0, "5–10 kHz", "空氣感", False),
)


class AnalysisError(Exception):
    """分析失敗，訊息面向使用者。"""


# ── 結果 ──────────────────────────────────────────────

@dataclass
class Finding:
    key: str
    label: str
    status: str
    value: float | None = None
    unit: str = ""
    target: tuple | None = None        # 參考範圍 (下限, 上限)
    reference: float | None = None     # magic.METER 熱門人聲中位數（有公開的才有）
    message: str = ""
    details: dict = field(default_factory=dict)


@dataclass
class MixAnalysis:
    version: int = ANALYSIS_VERSION
    sample_rate: int = 0
    duration_sec: float = 0.0
    singing_sec: float = 0.0
    findings: list = field(default_factory=list)    # 處理後人聲／人聲比伴奏的各面向
    recording: list = field(default_factory=list)   # 錄音檢查（原始人聲）
    mix: dict = field(default_factory=dict)         # 整首：響度、峰值
    notes: list = field(default_factory=list)       # 分析條件（靜音、資料太少…）
    # 效果器實際壓了多少：key（compressor／la2a／deesser）→ {label, avg_db, p95_db, active_pct}；
    # 處理順序裡沒有那個效果器就沒有那個 key（2026-10-30 加的，舊存檔沒有＝空的）
    processing: dict = field(default_factory=dict)

    def finding(self, key: str) -> Finding | None:
        return next((f for f in self.findings + self.recording if f.key == key), None)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data) -> "MixAnalysis | None":
        """存檔讀回來；格式不對回傳 None（舊版／壞掉的就當作沒分析過）。"""
        if not isinstance(data, dict) or data.get("version") != ANALYSIS_VERSION:
            return None
        try:
            def findings(items):
                result = []
                for item in items or []:
                    item = dict(item)
                    if item.get("target") is not None:
                        item["target"] = tuple(item["target"])
                    result.append(Finding(**item))
                return result

            return cls(
                version=ANALYSIS_VERSION,
                sample_rate=int(data.get("sample_rate", 0)),
                duration_sec=float(data.get("duration_sec", 0.0)),
                singing_sec=float(data.get("singing_sec", 0.0)),
                findings=findings(data.get("findings")),
                recording=findings(data.get("recording")),
                mix=dict(data.get("mix") or {}),
                notes=[str(n) for n in data.get("notes") or []],
                processing={str(k): dict(v) for k, v in (data.get("processing") or {}).items() if isinstance(v, dict)},
            )
        except (TypeError, ValueError, AttributeError):
            return None

    def prompt_text(self) -> str:
        """給 AI 的文字（第 3 步用）：每一項一行，數值＋參考範圍＋狀態＋一句說明。"""
        lines = [
            "混音分析結果（MixMentor 自己量的；參考範圍是用 MixMentor 的效果器在範例人聲上校準的經驗值，"
            "不是硬性標準；「熱門中位數」來自 magic.METER 公開的資料，量法不完全一樣，只當方向參考）",
            f"歌曲長度 {self.duration_sec:.1f} 秒，人聲在唱 {self.singing_sec:.1f} 秒。",
        ]
        if self.mix:
            lines.append(
                f"整首混音響度 {_fmt(self.mix.get('lufs'), ' LUFS')}，峰值 {_fmt(self.mix.get('peak_db'), ' dBFS')}"
                f"（人聲 {_fmt(self.mix.get('vocal_lufs'), ' LUFS')}、伴奏 {_fmt(self.mix.get('backing_lufs'), ' LUFS')}）。"
            )
        lines += [f"注意：{note}" for note in self.notes]
        lines.append("【處理後的人聲】")
        lines += [_finding_line(f) for f in self.findings]
        if self.processing:
            lines.append("【效果器實際壓了多少（人聲在唱的時候）】")
            lines += [processing_line(p) for p in self.processing.values()]
        lines.append("【錄音檢查（原始人聲，還沒經過效果器）】")
        lines += [_finding_line(f) for f in self.recording]
        return "\n".join(lines)


def _fmt(value, unit: str = "", digits: int = 1) -> str:
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return "—"
    return f"{value:.{digits}f}{unit}"


def _finding_line(f: Finding) -> str:
    parts = [f"- {f.label}：{STATUS_LABELS.get(f.status, f.status)}"]
    if f.value is not None:
        parts.append(f"，數值 {_fmt(f.value, ' ' + f.unit if f.unit else '')}")
    if f.target is not None:
        parts.append(f"（參考範圍 {f.target[0]:g} ~ {f.target[1]:g}")
        parts.append(f"，熱門中位數約 {f.reference:g}）" if f.reference is not None else "）")
    if f.message:
        parts.append(f"。{f.message}")
    return "".join(parts)


def is_idle(p: dict) -> bool:
    """這個效果器幾乎沒在壓（平均 < `GR_IDLE_DB`、大聲的時候也不到 `GR_ACTIVE_DB`）。"""
    return float(p.get("avg_db", 0.0)) < GR_IDLE_DB and float(p.get("p95_db", 0.0)) < GR_ACTIVE_DB


def processing_line(p: dict) -> str:
    """給 AI 的一行：效果器實際壓了多少（LA-2A 另外附 Peak Reduction 轉到多少才會開始壓）。"""
    label = p.get("label", "")
    if is_idle(p):
        line = f"- {label}：幾乎沒有在壓（平均 {float(p.get('avg_db', 0.0)):.1f} dB）。"
    else:
        line = (f"- {label}：平均壓 {float(p.get('avg_db', 0.0)):.1f} dB，大聲的時候約 {float(p.get('p95_db', 0.0)):.1f} dB"
                f"（第 95 百分位），{float(p.get('active_pct', 0.0)):.0f}% 的時間壓超過 {GR_ACTIVE_DB:g} dB。")
    start = la2a_start_text(p)
    return f"{line}{start}。" if start else line


def _range_finding(key: str, label: str, value: float | None, unit: str, messages: dict, details=None) -> Finding:
    """依 `TARGETS[key]` 判斷 偏低／剛好／偏高。`messages` 的值可以用 {v}、{a}（絕對值）。"""
    low, high, reference = TARGETS[key]
    if value is None or not math.isfinite(value):
        return Finding(key, label, STATUS_NA, None, unit, (low, high), reference, messages.get(STATUS_NA, "量不到。"),
                       details or {})
    status = STATUS_LOW if value < low else STATUS_HIGH if value > high else STATUS_OK
    message = messages[status].format(v=value, a=abs(value))
    return Finding(key, label, status, round(float(value), 2), unit, (low, high), reference, message, details or {})


# ── 基本工具 ──────────────────────────────────────────

def _db(power) -> float:
    return float(10.0 * np.log10(max(float(power), 1e-20)))


def _mono(x: np.ndarray) -> np.ndarray:
    return x.mean(axis=1) if x.ndim == 2 else x


def _frame_levels(x: np.ndarray, frame: int) -> np.ndarray:
    """不重疊音框的 RMS（dB）。最後不滿一格的丟掉。"""
    n = x.shape[0] // frame
    if n == 0:
        return np.zeros(0)
    power = np.square(x[: n * frame].astype(np.float64)).reshape(n, frame).mean(axis=1)
    return 10.0 * np.log10(np.maximum(power, 1e-20))


def _frames_to_samples(mask: np.ndarray, frame: int, length: int) -> np.ndarray:
    out = np.zeros(length, dtype=bool)
    expanded = np.repeat(mask, frame)
    out[: expanded.shape[0]] = expanded[:length]
    return out


def singing_gate(dry_mono: np.ndarray, sample_rate: int) -> float | None:
    """「在唱」的門檻（dB）：max(-55, 大聲的音框（第 95 百分位）-25)。完全沒有夠大的聲音回傳 None。"""
    levels = _frame_levels(dry_mono, max(1, int(round(FRAME_SEC * sample_rate))))
    loud = levels[levels > ABS_GATE_DB]
    if loud.size == 0:
        return None
    return max(ABS_GATE_DB, float(np.percentile(loud, 95)) - REL_GATE_DB)


def _activity(dry_mono: np.ndarray, sample_rate: int, frame_sec: float, gate: float) -> tuple[np.ndarray, int]:
    frame = max(1, int(round(frame_sec * sample_rate)))
    return _frame_levels(dry_mono, frame) >= gate, frame


def k_weighting_sos(sample_rate: int) -> np.ndarray:
    """ITU-R BS.1770 的 K 加權（高架＋高通），任何取樣率都用類比原型重新算（48k 時就是標準表上的係數）。"""
    fs = float(sample_rate)
    f0, gain_db, q = 1681.974450955533, 3.999843853973347, 0.7071752369554196
    k = math.tan(math.pi * f0 / fs)
    vh = 10.0 ** (gain_db / 20.0)
    vb = vh ** 0.4996667741545416
    a0 = 1.0 + k / q + k * k
    shelf = [(vh + vb * k / q + k * k) / a0, 2.0 * (k * k - vh) / a0, (vh - vb * k / q + k * k) / a0,
             1.0, 2.0 * (k * k - 1.0) / a0, (1.0 - k / q + k * k) / a0]
    f0, q = 38.13547087602444, 0.5003270373238773
    k = math.tan(math.pi * f0 / fs)
    a0 = 1.0 + k / q + k * k
    highpass = [1.0, -2.0, 1.0, 1.0, 2.0 * (k * k - 1.0) / a0, (1.0 - k / q + k * k) / a0]
    return np.array([shelf, highpass])


def _k_power(x: np.ndarray, sample_rate: int) -> np.ndarray:
    """K 加權後各聲道功率相加（每個樣本一個值）。"""
    y = sosfilt(k_weighting_sos(sample_rate), x.astype(np.float64), axis=0)
    return np.square(y).sum(axis=1) if y.ndim == 2 else np.square(y)


def integrated_loudness(x: np.ndarray, sample_rate: int) -> float:
    """BS.1770-4 整合響度（LUFS）：400ms 區塊、75% 重疊、-70 LUFS 絕對門檻＋-10 LU 相對門檻。太短或完全安靜回傳 -inf。"""
    p = _k_power(x, sample_rate)
    block, hop = int(round(0.4 * sample_rate)), int(round(0.1 * sample_rate))
    if p.shape[0] < block:
        return -math.inf
    cs = np.concatenate([[0.0], np.cumsum(p)])
    starts = np.arange(0, p.shape[0] - block + 1, hop)
    z = (cs[starts + block] - cs[starts]) / block
    with np.errstate(divide="ignore"):
        levels = -0.691 + 10.0 * np.log10(z)
    z = z[levels > -70.0]
    if z.size == 0:
        return -math.inf
    threshold = -0.691 + 10.0 * math.log10(z.mean()) - 10.0
    z = z[-0.691 + 10.0 * np.log10(z) > threshold]
    return -0.691 + 10.0 * math.log10(z.mean())


def _fft_size(sample_rate: int, seconds: float) -> int:
    return 1 << max(10, round(math.log2(sample_rate * seconds)))


def _average_spectrum(x: np.ndarray, sample_rate: int, sample_mask: np.ndarray | None,
                      seconds: float = 0.093) -> tuple[np.ndarray, np.ndarray, int]:
    """Hann 窗、50% 重疊的平均功率頻譜，只取中心點在 `sample_mask` 裡的音框。回傳 (頻率, 功率, 用了幾個音框)。"""
    n_fft = _fft_size(sample_rate, seconds)
    hop = n_fft // 2
    freqs = np.fft.rfftfreq(n_fft, 1.0 / sample_rate)
    if x.shape[0] < n_fft:
        return freqs, np.zeros(freqs.shape[0]), 0
    starts = np.arange(0, x.shape[0] - n_fft + 1, hop)
    if sample_mask is not None:
        starts = starts[sample_mask[starts + n_fft // 2]]
    if starts.size == 0:
        return freqs, np.zeros(freqs.shape[0]), 0
    window = np.hanning(n_fft)
    total = np.zeros(freqs.shape[0])
    for chunk in np.array_split(starts, max(1, starts.size // 256)):
        frames = np.stack([x[s:s + n_fft] for s in chunk]) * window
        total += np.square(np.abs(np.fft.rfft(frames, axis=1))).sum(axis=0)
    return freqs, total / starts.size / np.square(window).sum(), int(starts.size)


def _band_power(freqs: np.ndarray, power: np.ndarray, lo: float, hi: float) -> float:
    sel = (freqs >= lo) & (freqs < hi)
    return float(power[sel].sum())


def _log_smooth(freqs: np.ndarray, power: np.ndarray, centers: np.ndarray, half_oct: float) -> np.ndarray:
    """對數頻率上對稱的三角形加權平均（權重再乘 1/f，跟 `ui.spectrum` 同一個理由：峰值位置不會偏）。"""
    lf = np.log2(np.maximum(freqs, 1e-9))
    out = np.empty(centers.shape[0])
    for i, c in enumerate(centers):
        w = np.clip(1.0 - np.abs(lf - math.log2(c)) / half_oct, 0.0, None) / np.maximum(freqs, 1e-9)
        s = w.sum()
        out[i] = (w * power).sum() / s if s > 0 else np.nan
    return out


# ── 混音分析：各面向 ──────────────────────────────────

def measure_level(vocal: np.ndarray, backing: np.ndarray, sample_rate: int, singing: np.ndarray) -> float | None:
    """人聲比伴奏（dB）：唱歌的時候兩邊 K 加權功率（聲道相加）的比。伴奏完全沒聲音回傳 None。"""
    if not singing.any():
        return None
    pv = _k_power(vocal, sample_rate)[singing].mean()
    pb = _k_power(backing, sample_rate)[singing].mean()
    if pb <= 1e-12 or pv <= 1e-12:
        return None
    return _db(pv / pb)


def measure_masking(vocal_mono: np.ndarray, backing_mono: np.ndarray, sample_rate: int,
                    singing: np.ndarray) -> list[dict]:
    """遮蔽：唱歌時五個頻段各自「人聲 − 伴奏」（dB，負的＝伴奏比較大）。"""
    freqs, pv, n = _average_spectrum(vocal_mono, sample_rate, singing)
    _f, pb, _n = _average_spectrum(backing_mono, sample_rate, singing)
    bands = []
    if n == 0:
        return bands
    nyquist = sample_rate / 2
    for lo, hi, name, role, judged in MASKING_BANDS:
        if lo >= nyquist:
            continue
        v, b = _band_power(freqs, pv, lo, min(hi, nyquist)), _band_power(freqs, pb, lo, min(hi, nyquist))
        if v <= 1e-20 or b <= 1e-20:
            continue
        bands.append({"band": name, "role": role, "judged": judged, "vocal_minus_backing_db": round(_db(v / b), 2)})
    return bands


THIRD_OCTAVE_CENTERS = 1000.0 * 2.0 ** (np.arange(-9, 11) / 3.0)   # 125 Hz ~ 10 kHz


def measure_tone(vocal_mono: np.ndarray, sample_rate: int, singing: np.ndarray) -> dict | None:
    """音色：
    - `slope_db_per_oct`：1/3 八度頻帶能量（dB）對 log2(頻率) 的最小平方斜率，250Hz~8kHz。粉紅雜訊＝0、白雜訊＝+3。
    - `bands`：各 1/3 八度頻帶相對 500Hz~2kHz 平均的 dB。
    - `resonance_hz`／`resonance_db`：長期平均頻譜（1/6 八度平滑）比前後 ±1 八度的**中位數**高最多的頻率（300Hz~8kHz）。
      用中位數當「周圍」：用寬的平滑當周圍的話，共鳴本身會把周圍拉高（+10dB、Q=4 只量到 2.8dB）。
      平均的是所有在唱的音框，唱的音高會變，所以留下來的峰大多是共鳴（但一直唱同一個音時會抓到那個音）。"""
    freqs, power, n = _average_spectrum(vocal_mono, sample_rate, singing)
    if n == 0 or power.sum() <= 0:
        return None
    nyquist = sample_rate / 2
    centers = THIRD_OCTAVE_CENTERS[THIRD_OCTAVE_CENTERS * 2 ** (1 / 6) < nyquist]
    band_db = np.array([_db(_band_power(freqs, power, c * 2 ** (-1 / 6), c * 2 ** (1 / 6))) for c in centers])
    ref = 10.0 * np.log10(np.mean(10.0 ** (band_db[(centers >= 500) & (centers <= 2000)] / 10.0)))
    fit = (centers >= 250) & (centers <= 8000)
    slope = float(np.polyfit(np.log2(centers[fit]), band_db[fit], 1)[0]) if fit.sum() >= 3 else None
    per_oct = 20
    top = min(16000.0, nyquist * 0.9)
    grid = 150.0 * 2.0 ** (np.arange(int(math.log2(top / 150.0) * per_oct) + 1) / per_oct)
    fine_db = 10.0 * np.log10(np.maximum(_log_smooth(freqs, power, grid, 1.0 / 12.0), 1e-30))
    prominence = np.full(grid.shape[0], -np.inf)
    for i in np.flatnonzero((grid >= 300.0) & (grid <= min(8000.0, top))):
        lo, hi = max(0, i - per_oct), min(grid.shape[0], i + per_oct + 1)
        prominence[i] = fine_db[i] - float(np.median(fine_db[lo:hi]))
    peak = int(np.argmax(prominence))
    return {
        "slope_db_per_oct": None if slope is None else round(slope, 2),
        "bands": {f"{c:.0f}": round(float(d - ref), 1) for c, d in zip(centers, band_db)},
        "resonance_hz": round(float(grid[peak]), 0),
        "resonance_db": round(float(prominence[peak]), 1),
    }


def measure_dynamics(vocal_mono: np.ndarray, sample_rate: int, singing_frames: np.ndarray, frame: int) -> dict | None:
    """動態：
    - `range_db`（主要的數值）：句子之間的大小聲差＝在唱的 400ms 區塊（3/4 以上在唱）RMS 的第 95 − 第 10 百分位。
      跟壓縮量的關係很直接（範例人聲：原始 14、預設壓縮 8.7、壓很重 4.9），區塊不到 4 個是 None；
    - `peak_over_body_db`：峰值（在唱的樣本 |x| 第 99.9 百分位，一個尖峰不會決定結果）比主體（在唱的 50ms 音框 RMS
      中位數）高多少。對壓縮量不太敏感（13.4 → 9.7），只放在細節裡；
    - `body_db`：主體（dBFS）。"""
    levels = _frame_levels(vocal_mono, frame)
    sing = singing_frames[: levels.shape[0]]
    if not sing.any():
        return None
    body = float(np.median(levels[sing]))
    samples = _frames_to_samples(sing, frame, vocal_mono.shape[0])
    peak = 20.0 * math.log10(max(float(np.percentile(np.abs(vocal_mono[samples]), 99.9)), 1e-10))
    per_block = max(1, int(round(0.4 / (frame / sample_rate))))
    n_blocks = levels.shape[0] // per_block
    range_db = None
    if n_blocks >= 4:
        lv = levels[: n_blocks * per_block].reshape(n_blocks, per_block)
        sb = sing[: n_blocks * per_block].reshape(n_blocks, per_block).mean(axis=1) >= 0.75
        if sb.sum() >= 4:
            block_db = 10.0 * np.log10(np.mean(10.0 ** (lv[sb] / 10.0), axis=1))
            range_db = round(float(np.percentile(block_db, 95) - np.percentile(block_db, 10)), 1)
    return {"peak_over_body_db": round(peak - body, 2), "body_db": round(body, 1), "peak_db": round(peak, 1),
            "range_db": range_db}


def measure_esses(vocal_mono: np.ndarray, sample_rate: int, gate: float, dry_mono: np.ndarray) -> dict | None:
    """齒音「聽起來」比母音大多少（dB）：
    - 齒音音框：在唱的 20ms 音框裡，5~12kHz 占整個音框能量 ≥ `SIB_RATIO` 的（ㄙ、ㄘ、ㄕ 的能量幾乎都在高頻，
      母音不到 5%）；
    - 齒音響度＝齒音音框 K 加權響度的第 90 百分位（比較大聲的那些齒音）；主體＝所有在唱音框 K 加權響度的中位數。
    用 K 加權（跟 LUFS 同一個）比的是聽起來的大小，不是頻段能量。齒音音框少於 `SIB_MIN_FRAMES` 回傳 None。
    `loudest`：最刺耳的三個位置（秒，彼此至少隔 0.5 秒）跟它們比主體大多少。"""
    hi = min(SIB_BAND_HZ[1], 0.45 * sample_rate)
    if hi <= SIB_BAND_HZ[0]:
        return None
    sos = butter(4, [SIB_BAND_HZ[0], hi], btype="bandpass", fs=sample_rate, output="sos")
    x = vocal_mono.astype(np.float64)
    singing, frame = _activity(dry_mono, sample_rate, SIB_FRAME_SEC, gate)
    band = _frame_levels(sosfilt(sos, x), frame)
    full = _frame_levels(x, frame)
    loud = _frame_levels(sosfilt(k_weighting_sos(sample_rate), x), frame)
    singing = singing[: loud.shape[0]]
    if not singing.any():
        return None
    body = float(np.median(loud[singing]))
    sibilant = singing & (band - full >= 10.0 * math.log10(SIB_RATIO))
    if int(sibilant.sum()) < SIB_MIN_FRAMES:
        return None
    ess = float(np.percentile(loud[sibilant], 90)) - body
    order = np.argsort(np.where(sibilant, loud, -np.inf))[::-1]
    loudest: list[dict] = []
    for i in order:
        if not sibilant[i] or len(loudest) >= 3:
            break
        t = float((i + 0.5) * frame / sample_rate)
        if all(abs(t - item["time_sec"]) >= 0.5 for item in loudest):
            loudest.append({"time_sec": round(t, 2), "db_over_body": round(float(loud[i] - body), 1)})
    return {"esses_db": ess, "sibilant_frames": int(sibilant.sum()), "loudest": loudest}


WIDTH_MAX = 200.0


def measure_width(vocal: np.ndarray, singing: np.ndarray) -> float | None:
    """寬度（%）＝側聲道（L−R）÷ 中聲道（L+R）的 RMS 比，唱歌的時候。單聲道 0、左右完全不相關 100，
    最多報 `WIDTH_MAX`（反相）。用振幅比不用能量占比：一般的殘響量能量占比都不到 2%，看不出差別。"""
    if vocal.ndim != 2 or vocal.shape[1] < 2 or not singing.any():
        return None
    left, right = vocal[singing, 0].astype(np.float64), vocal[singing, 1].astype(np.float64)
    mid, side = np.square(left + right).sum(), np.square(left - right).sum()
    if mid + side <= 1e-20:
        return None
    return min(WIDTH_MAX, 100.0 * math.sqrt(side / max(mid, 1e-30)))


def phrase_ends(dry_mono: np.ndarray, sample_rate: int, gate: float) -> list[int]:
    """句尾（樣本位置）：乾聲 10ms 音框從「在唱」變成至少停 `MIN_GAP_SEC` 的地方，後面還要留得下量殘響的窗。"""
    active, frame = _activity(dry_mono, sample_rate, FINE_FRAME_SEC, gate)
    gap = int(round(MIN_GAP_SEC / FINE_FRAME_SEC))
    need = int(math.ceil(max(TAIL_WINDOW_SEC[1], REC_ROOM_WINDOW_SEC[1]) * sample_rate))
    ends = []
    idx = np.flatnonzero(active[:-1] & ~active[1:])
    for i in idx:
        after = active[i + 1: i + 1 + gap]
        if after.shape[0] == gap and not after.any():
            end = (int(i) + 1) * frame
            if end + need <= dry_mono.shape[0]:
                ends.append(end)
    return ends


def measure_space(x_mono: np.ndarray, sample_rate: int, ends: list[int], skip_digital_silence: bool = False,
                  window_sec: tuple = TAIL_WINDOW_SEC, min_phrases: int = 2) -> dict | None:
    """空間感：每個句尾後 `window_sec`（預設 100~150ms）的 RMS，比句尾前 `PHRASE_END_SEC` 的 RMS 小多少（dB），
    取中位數（至少要 `min_phrases` 個句尾）。最低報 `SPACE_FLOOR_DB`。句尾前那段太安靜（-90dB 以下）的句子不算。
    `skip_digital_silence`（錄音的房間回音用）：句尾後是數位靜音（剪輯過）的句子不算——那不是錄音很乾，是量不到。"""
    a, b = (int(round(t * sample_rate)) for t in window_sec)
    before = int(round(PHRASE_END_SEC * sample_rate))
    tails = []
    for end in ends:
        if end < before:
            continue
        phrase = _db(np.square(x_mono[end - before:end].astype(np.float64)).mean())
        if phrase < -90.0:
            continue
        tail = _db(np.square(x_mono[end + a:end + b].astype(np.float64)).mean())
        if skip_digital_silence and tail < DIGITAL_SILENCE_DB:
            continue
        tails.append(max(tail - phrase, SPACE_FLOOR_DB))
    if len(tails) < min_phrases:
        return None
    return {"space_db": round(float(np.median(tails)), 2), "phrases": len(tails)}


# ── 錄音檢查（原始人聲整個檔案） ──────────────────────

def count_clipping(raw: np.ndarray) -> list[float]:
    """破音：任一聲道連續 `REC_CLIP_RUN` 個以上樣本 |x| ≥ `REC_CLIP_LEVEL`，回傳每一處的起點（樣本）。"""
    hot = np.abs(raw).max(axis=1) >= REC_CLIP_LEVEL if raw.ndim == 2 else np.abs(raw) >= REC_CLIP_LEVEL
    if not hot.any():
        return []
    padded = np.concatenate([[False], hot, [False]])
    edges = np.flatnonzero(padded[1:] != padded[:-1])
    starts, stops = edges[::2], edges[1::2]
    return [int(s) for s, e in zip(starts, stops) if e - s >= REC_CLIP_RUN]


def measure_gaps(raw_mono: np.ndarray, sample_rate: int, gate: float) -> tuple[np.ndarray, int]:
    """量底噪用的空白：不在唱、離歌聲至少 `GAP_MARGIN_SEC`、也不是數位靜音的 50ms 音框。回傳 (音框遮罩, 音框長)。"""
    frame = max(1, int(round(FRAME_SEC * sample_rate)))
    levels = _frame_levels(raw_mono, frame)
    active = levels >= gate
    margin = int(round(GAP_MARGIN_SEC / FRAME_SEC))
    near = np.convolve(active.astype(int), np.ones(2 * margin + 1, dtype=int), mode="same") > 0
    return ~near & (levels > DIGITAL_SILENCE_DB), frame


def measure_hum(raw_mono: np.ndarray, sample_rate: int, gap_samples: np.ndarray) -> dict | None:
    """哼聲：空白處的平均頻譜（解析度 ~2.7Hz），50／60Hz 前四個諧波（±2Hz）的功率比旁邊（±4~15Hz）的中位數高多少。"""
    freqs, power, n = _average_spectrum(raw_mono, sample_rate, gap_samples, seconds=0.37)
    if n == 0:
        return None
    best = None
    for base in (50.0, 60.0):
        peak, floor = 0.0, 0.0
        for k in range(1, 5):
            f0 = base * k
            near = np.abs(freqs - f0)
            peak += power[near <= 2.0].max(initial=0.0)
            floor += float(np.median(power[(near >= 4.0) & (near <= 15.0)]))
        prominence = _db(peak) - _db(floor)
        if best is None or prominence > best["prominence_db"]:
            best = {"base_hz": base, "prominence_db": round(prominence, 1)}
    return best


def count_plosives(raw_mono: np.ndarray, sample_rate: int, gate: float, body_db: float) -> list[float]:
    """噴麥：70Hz 以下的 10ms 音框，比它自己在唱時的中位數高 `PLOSIVE_JUMP_DB` 以上、而且至少到主體 -10dB。
    相隔 100ms 以內的算同一處。回傳每一處的時間（秒）。"""
    sos = butter(4, PLOSIVE_LOWPASS_HZ, btype="lowpass", fs=sample_rate, output="sos")
    low = sosfilt(sos, raw_mono.astype(np.float64))
    singing, frame = _activity(raw_mono, sample_rate, FINE_FRAME_SEC, gate)
    levels = _frame_levels(low, frame)
    singing = singing[: levels.shape[0]]
    if not singing.any():
        return []
    typical = float(np.median(levels[singing]))
    hits = np.flatnonzero((levels >= typical + PLOSIVE_JUMP_DB) & (levels >= body_db + PLOSIVE_LEVEL_DB))
    events: list[float] = []
    last = -10
    for i in hits:
        if i - last > int(round(0.1 / FINE_FRAME_SEC)):
            events.append(round(float(i * frame / sample_rate), 2))
        last = int(i)
    return events


def measure_bandwidth(raw_mono: np.ndarray, sample_rate: int, singing: np.ndarray) -> float | None:
    """錄音頻寬（Hz）：在唱時的平均頻譜（1/6 八度平滑、每格的功率密度），最後一個還在 300Hz~3kHz 平均 −60dB 以上的頻率。"""
    freqs, power, n = _average_spectrum(raw_mono, sample_rate, singing)
    if n == 0:
        return None
    ref_sel = (freqs >= 300) & (freqs < 3000)
    ref = power[ref_sel].mean()
    if ref <= 0:
        return None
    grid = np.geomspace(1000.0, min(20000.0, sample_rate * 0.475), 121)
    smooth = _log_smooth(freqs, power, grid, 1.0 / 12.0)
    above = np.flatnonzero(smooth >= ref * 1e-6)
    return float(grid[above[-1]]) if above.size else float(grid[0])


# ── 渲染 ──────────────────────────────────────────────

@dataclass
class Stems:
    sample_rate: int
    vocal: np.ndarray       # (N, 2) 處理後、推桿後（只有人聲）
    backing: np.ndarray     # (N, 2) 推桿後（只有伴奏）
    dry: np.ndarray         # (N, 2) 原始人聲放到時間軸上（處理前、推桿前）
    raw: np.ndarray         # (M, 2) 原始人聲整個檔案
    vocal_muted: bool = False
    backing_muted: bool = False
    content_frames: int = 0  # 全曲長度（之後的是人聲的尾巴）
    # 效果器實際壓了多少：渲染人聲時每個 block 的衰減錶（`GR_METERS` 的 key → 每個 block 一個值，那個 block
    # 沒跑到這個處理器是 nan）＋每個 block 在內容時間上的起點（樣本）
    gain_reduction: dict = field(default_factory=dict)
    gr_starts: np.ndarray | None = None
    gr_block: int = 0


def _place(samples: np.ndarray, offset: int, length: int) -> np.ndarray:
    out = np.zeros((length, samples.shape[1]), dtype=np.float32)
    src0, dst0 = max(0, -offset), max(0, offset)
    n = min(samples.shape[0] - src0, length - dst0)
    if n > 0:
        out[dst0:dst0 + n] = samples[src0:src0 + n]
    return out


def _collect(blocks, length: int, progress, cancel, base: float, span: float, on_block=None) -> np.ndarray | None:
    """把離線引擎的輸出接起來。`on_block(起點)`：每一段剛算完時呼叫（起點＝這段在內容時間上的樣本位置），
    這時候引擎的 `block_meters()` 就是這一段的錶。"""
    out = np.zeros((length, 2), dtype=np.float32)
    done = 0
    for block in blocks:
        if cancel is not None and cancel.is_set():
            return None
        if on_block is not None:
            on_block(done)
        n = min(block.shape[0], length - done)
        out[done:done + n] = block[:n]
        done += n
        if progress is not None:
            progress(base + span * min(1.0, done / length))
        if done >= length:
            break
    if progress is not None:
        progress(base + span)  # 沒有尾巴要算時引擎會提早停，進度補滿
    return out


def render_stems(engine: PlaybackEngine, progress=None, cancel: threading.Event | None = None,
                 tail_sec: float = STEM_TAIL_SEC) -> Stems | None:
    """用離線引擎（`build_export_engine()` 那種，掛好處理器）算出分析要的音軌。會改這個引擎的靜音狀態，
    所以只能給離線複本用。`progress(0~1)`；`cancel` 被設定就回傳 None。跑整首歌的 DSP，要在背景執行緒呼叫。"""
    vocal_src = engine.track_source("vocal")
    if vocal_src is None:
        raise AnalysisError("還沒有人聲軌，沒辦法分析。")
    backing_src = engine.track_source("instrumental")
    sr = engine.sample_rate
    total = engine.total_frames()
    length = total + int(round(tail_sec * sr))
    engine.set_muted("vocal", False)
    if backing_src is not None:
        engine.set_muted("instrumental", True)
    starts: list[int] = []
    gr: dict[str, list[float]] = {key: [] for key, _meter, _label in GR_METERS}

    gr[LA2A_INPUT_KEY] = []

    def read_meters(start: int) -> None:
        meters = engine.block_meters()
        starts.append(start)
        for key, meter, _label in GR_METERS:
            gr[key].append(float(meters.get((meter, "vocal"), np.nan)))
        gr[LA2A_INPUT_KEY].append(float(meters.get((METER_LA2A_INPUT, "vocal"), np.nan)))

    vocal = _collect(engine.offline_blocks(tail_sec), length, progress, cancel, 0.0, 0.8, read_meters)
    if vocal is None:
        return None
    backing = np.zeros_like(vocal)
    if backing_src is not None:
        engine.set_muted("vocal", True)
        engine.set_muted("instrumental", False)
        backing = _collect(engine.offline_blocks(0.0), length, progress, cancel, 0.8, 0.2)
        if backing is None:
            return None
    raw, offset, _vol, vocal_muted = vocal_src
    return Stems(sr, vocal, backing, _place(raw, offset, length), raw, vocal_muted,
                 bool(backing_src[3]) if backing_src is not None else False, total,
                 gain_reduction={key: np.array(values) for key, values in gr.items()},
                 gr_starts=np.array(starts, dtype=np.int64), gr_block=engine.blocksize)


# ── 整合 ──────────────────────────────────────────────

_LEVEL_MESSAGES = {
    STATUS_LOW: "人聲比伴奏小 {a:.1f} dB，容易被伴奏蓋住。",
    STATUS_OK: "人聲跟伴奏的大小差 {v:+.1f} dB，在參考範圍內。",
    STATUS_HIGH: "人聲比伴奏大 {v:.1f} dB，跟伴奏有點分離、像浮在上面。",
    STATUS_NA: "伴奏幾乎沒有聲音，量不到人聲比伴奏。",
}
_TONE_MESSAGES = {
    STATUS_LOW: "高頻比較少（斜率 {v:.1f} dB／八度），聲音偏悶、偏暗。",
    STATUS_OK: "高低頻的比例在參考範圍內（斜率 {v:.1f} dB／八度）。",
    STATUS_HIGH: "高頻比較多（斜率 {v:.1f} dB／八度），聲音偏亮、可能刺耳。",
}
_DYNAMICS_MESSAGES = {
    STATUS_LOW: "句子之間的大小聲差只有 {v:.1f} dB，壓縮得很扁、少了起伏。",
    STATUS_OK: "句子之間的大小聲差 {v:.1f} dB，在參考範圍內。",
    STATUS_HIGH: "句子之間的大小聲差有 {v:.1f} dB，有的句子太大聲、有的太小聲，可以多壓一點。",
    STATUS_NA: "人聲太短，量不到句子之間的大小聲差。",
}
_ESSES_MESSAGES = {
    STATUS_LOW: "齒音聽起來比母音小 {a:.1f} dB，可能去齒音去太多、咬字變不清楚。",
    STATUS_OK: "齒音跟母音的響度差 {v:+.1f} dB，在參考範圍內。",
    STATUS_HIGH: "齒音聽起來比母音大 {v:.1f} dB，ㄙ、ㄘ、ㄕ 的聲音偏刺耳。",
    STATUS_NA: "這段人聲幾乎沒有齒音，量不到。",
}
_WIDTH_MESSAGES = {
    STATUS_LOW: "人聲寬度 {v:.0f}%，幾乎完全集中在正中間（單聲道、沒有立體的殘響）。",
    STATUS_OK: "人聲寬度 {v:.0f}%，在參考範圍內。",
    STATUS_HIGH: "人聲寬度 {v:.0f}%，左右散得很開，人聲可能不夠集中。",
}
_SPACE_MESSAGES = {
    STATUS_LOW: "句子唱完 100ms 後，殘響比句尾小 {a:.0f} dB 以上，聲音很乾。",
    STATUS_OK: "句子唱完 100ms 後，殘響比句尾小 {a:.0f} dB，在參考範圍內。",
    STATUS_HIGH: "句子唱完 100ms 後，殘響只比句尾小 {a:.0f} dB，殘響偏多、可能有點糊。",
    STATUS_NA: "句子之間幾乎沒有停頓，量不到殘響。",
}


def analyze(stems: Stems) -> MixAnalysis:
    sr = stems.sample_rate
    result = MixAnalysis(sample_rate=sr, duration_sec=round(stems.content_frames / sr, 2))
    if stems.vocal_muted:
        result.notes.append("人聲目前是靜音，分析時照樣算進來。")
    if stems.backing_muted:
        result.notes.append("伴奏目前是靜音，分析時照樣算進來。")
    vocal_mono, backing_mono, dry_mono = _mono(stems.vocal), _mono(stems.backing), _mono(stems.dry)

    gate = singing_gate(dry_mono, sr)
    if gate is None:
        result.notes.append("人聲幾乎沒有聲音，沒辦法分析。")
        return result
    singing_frames, frame = _activity(dry_mono, sr, FRAME_SEC, gate)
    singing = _frames_to_samples(singing_frames, frame, dry_mono.shape[0])
    result.singing_sec = round(float(singing_frames.sum()) * frame / sr, 1)
    if result.singing_sec < MIN_SINGING_SEC:
        result.notes.append(f"人聲只唱了 {result.singing_sec:.1f} 秒，資料太少，結果僅供參考。")

    # 整首
    content = slice(0, stems.content_frames)
    mix = stems.vocal[content] + stems.backing[content]
    result.mix = {
        "lufs": _round_or_none(integrated_loudness(mix, sr)),
        "peak_db": _round_or_none(20.0 * math.log10(max(float(np.abs(mix).max(initial=0.0)), 1e-10))),
        "clipped_samples": int(np.count_nonzero(np.abs(mix) > 1.0)),
        "vocal_lufs": _round_or_none(integrated_loudness(stems.vocal[content], sr)),
        "backing_lufs": _round_or_none(integrated_loudness(stems.backing[content], sr)),
    }

    # 人聲比伴奏＋遮蔽
    level = measure_level(stems.vocal, stems.backing, sr, singing)
    result.findings.append(_range_finding("level", "人聲比伴奏", level, "dB", _LEVEL_MESSAGES))
    bands = measure_masking(vocal_mono, backing_mono, sr, singing) if level is not None else []
    judged = [b for b in bands if b["judged"]]
    worst = min(judged, key=lambda b: b["vocal_minus_backing_db"]) if judged else None
    if worst is None:
        masking = Finding("masking", "遮蔽（被伴奏蓋住的頻段）", STATUS_NA, message="伴奏幾乎沒有聲音，量不到遮蔽。")
    elif worst["vocal_minus_backing_db"] <= MASKING_WARN_DB:
        masking = Finding("masking", "遮蔽（被伴奏蓋住的頻段）", STATUS_WARN, worst["vocal_minus_backing_db"], "dB",
                          message=f"{worst['band']} 這段伴奏比人聲大 {-worst['vocal_minus_backing_db']:.1f} dB，"
                                  f"人聲的{worst['role']}容易被蓋住。")
    else:
        masking = Finding("masking", "遮蔽（被伴奏蓋住的頻段）", STATUS_OK, worst["vocal_minus_backing_db"], "dB",
                          message="中高頻沒有明顯被伴奏蓋住的頻段。")
    masking.details = {"bands": bands, "warn_below_db": MASKING_WARN_DB}
    result.findings.append(masking)

    # 音色
    tone = measure_tone(vocal_mono, sr, singing)
    tone_finding = _range_finding("tone", "音色（高低頻比例）", tone and tone["slope_db_per_oct"], "dB/oct",
                                  _TONE_MESSAGES, tone or {})
    if tone and tone["resonance_db"] >= RESONANCE_WARN_DB:
        tone_finding.message += f" 另外 {tone['resonance_hz']:.0f} Hz 附近特別突出（比周圍高 {tone['resonance_db']:.1f} dB）。"
        if tone_finding.status == STATUS_OK:
            tone_finding.status = STATUS_WARN
    result.findings.append(tone_finding)

    # 動態
    dynamics = measure_dynamics(vocal_mono, sr, singing_frames, frame)
    result.findings.append(_range_finding("dynamics", "動態（句子之間的大小聲差）", dynamics and dynamics["range_db"],
                                          "dB", _DYNAMICS_MESSAGES,
                                          dynamics and {k: v for k, v in dynamics.items() if k != "range_db"}))

    # 齒音
    esses = measure_esses(vocal_mono, sr, gate, dry_mono)
    result.findings.append(_range_finding("esses", "齒音（聽起來比母音大多少）", esses and esses["esses_db"], "dB",
                                          _ESSES_MESSAGES,
                                          esses and {k: v for k, v in esses.items() if k != "esses_db"}))

    # 寬度
    result.findings.append(_range_finding("width", "寬度", measure_width(stems.vocal, singing), "%", _WIDTH_MESSAGES))

    # 空間感
    space = measure_space(vocal_mono, sr, phrase_ends(dry_mono, sr, gate))
    result.findings.append(_range_finding("space", "空間感（句尾的殘響）", space and space["space_db"], "dB",
                                          _SPACE_MESSAGES, space and {"phrases": space["phrases"]}))

    result.processing = measure_processing(stems, singing)
    result.recording = _recording_checks(stems.raw, sr)
    return result


def measure_processing(stems: Stems, singing: np.ndarray) -> dict:
    """效果器實際壓了多少：每個 block 的衰減錶（中心點在唱的 block 才算）→ 平均、第 95 百分位、壓超過
    `GR_ACTIVE_DB` 的時間比例。處理順序裡沒有（全部 nan）的效果器不列。"""
    starts = stems.gr_starts
    if starts is None or starts.size == 0 or singing.size == 0:
        return {}
    centers = starts + max(stems.gr_block, 1) // 2
    in_range = centers < singing.shape[0]
    sing = np.zeros(starts.shape[0], dtype=bool)
    sing[in_range] = singing[centers[in_range]]
    out = {}
    for key, _meter, label in GR_METERS:
        values = stems.gain_reduction.get(key)
        if values is None or values.shape[0] != starts.shape[0]:
            continue
        v = values[sing]
        v = v[np.isfinite(v)]
        if v.size == 0:
            continue
        out[key] = {
            "label": label,
            "avg_db": round(float(v.mean()), 1),
            "p95_db": round(float(np.percentile(v, 95)), 1),
            "active_pct": round(100.0 * float((v > GR_ACTIVE_DB).mean()), 0),
        }
    levels = stems.gain_reduction.get(LA2A_INPUT_KEY)
    if "la2a" in out and levels is not None and levels.shape[0] == starts.shape[0]:
        v = levels[sing]
        v = v[np.isfinite(v) & (v > DIGITAL_SILENCE_DB)]
        if v.size:
            level = float(np.percentile(v, LA2A_INPUT_PERCENTILE))
            out["la2a"]["input_peak_db"] = round(level, 1)
            # 大聲的地方壓到約 1 dB 的 Peak Reduction（可能 < 0 或 > 100），再加 3 dB 大概要多少（給 AI 估算用）
            out["la2a"]["start_at"] = int(round(100.0 * la2a_peak_reduction_for(level, GR_ACTIVE_DB)))
            out["la2a"]["at_3db"] = int(round(100.0 * la2a_peak_reduction_for(level, 3.0)))
    return out


def la2a_start_text(p: dict) -> str:
    """LA-2A：送進來的人聲多大聲、Peak Reduction 要轉到多少才會開始壓（沒有量到就是空字串）。"""
    if "start_at" not in p:
        return ""
    start, level = int(p["start_at"]), float(p.get("input_peak_db", 0.0))
    where = f"送進 LA-2A 的人聲大聲的地方偵測電平約 {level:.1f} dBFS"
    if start <= 0:
        return f"{where}，Peak Reduction 轉到 0 也會壓到（Compress 模式）"
    if start >= 100:
        return f"{where}，Peak Reduction 轉到 100 也幾乎壓不到（Compress 模式，人聲送進來太小聲）"
    text = f"{where}：Peak Reduction 低於約 {start} 時大聲的地方也幾乎不壓（Compress 模式）"
    at_3 = p.get("at_3db")
    if isinstance(at_3, int) and at_3 <= 100:
        text += f"；大聲的地方要壓到約 3 dB，大約要 {at_3}"
    return text


def _round_or_none(value: float, digits: int = 1) -> float | None:
    return round(value, digits) if value is not None and math.isfinite(value) else None


def _recording_checks(raw: np.ndarray, sr: int) -> list[Finding]:
    raw_mono = _mono(raw)
    gate = singing_gate(raw_mono, sr)
    checks: list[Finding] = []
    clips = count_clipping(raw)
    checks.append(Finding(
        "clipping", "破音（削波）", STATUS_WARN if clips else STATUS_OK, float(len(clips)), "處",
        message=(f"原始錄音有 {len(clips)} 處破音，後製救不回來，最好重錄那幾句。" if clips else "沒有破音。"),
        details={"times_sec": [round(s / sr, 2) for s in clips[:10]]},
    ))
    if gate is None:
        checks.append(Finding("rec_level", "錄音音量", STATUS_NA, message="原始人聲幾乎沒有聲音。"))
        return checks
    singing_frames, frame = _activity(raw_mono, sr, FRAME_SEC, gate)
    levels = _frame_levels(raw_mono, frame)
    body = float(np.median(levels[singing_frames[: levels.shape[0]]]))
    peak = 20.0 * math.log10(max(float(np.abs(raw).max()), 1e-10))
    if peak > REC_HOT_PEAK_DB:
        status, message = STATUS_HIGH, f"錄音峰值 {peak:.1f} dBFS，太接近 0，差一點就破音。"
    elif body < REC_LOW_BODY_DB:
        status, message = STATUS_LOW, f"錄音偏小聲（平均 {body:.1f} dBFS），放大的時候底噪也會跟著變大。"
    else:
        status, message = STATUS_OK, f"錄音音量正常（平均 {body:.1f} dBFS、峰值 {peak:.1f} dBFS）。"
    checks.append(Finding("rec_level", "錄音音量", status, round(body, 1), "dBFS",
                          message=message, details={"peak_db": round(peak, 1)}))

    gaps, gap_frame = measure_gaps(raw_mono, sr, gate)
    gap_sec = float(gaps.sum()) * gap_frame / sr
    if gap_sec < MIN_GAP_TOTAL_SEC:
        na = "句子之間沒有夠長的空白（或空白已經剪成完全無聲），量不到。"
        checks.append(Finding("noise", "底噪", STATUS_NA, message=na))
        checks.append(Finding("hum", "哼聲（電源干擾）", STATUS_NA, message=na))
    else:
        gap_levels = _frame_levels(raw_mono, gap_frame)[: gaps.shape[0]]
        noise = float(np.median(gap_levels[gaps[: gap_levels.shape[0]]]))
        snr = body - noise
        checks.append(Finding(
            "noise", "底噪", STATUS_WARN if snr < REC_MIN_SNR_DB else STATUS_OK, round(noise, 1), "dBFS",
            message=(f"底噪 {noise:.1f} dBFS，跟歌聲只差 {snr:.0f} dB，安靜的地方聽得到雜音。" if snr < REC_MIN_SNR_DB
                     else f"底噪 {noise:.1f} dBFS，跟歌聲差 {snr:.0f} dB，夠安靜。"),
            details={"snr_db": round(snr, 1), "gap_sec": round(gap_sec, 1)},
        ))
        hum = measure_hum(raw_mono, sr, _frames_to_samples(gaps, gap_frame, raw_mono.shape[0]))
        if hum is None:
            checks.append(Finding("hum", "哼聲（電源干擾）", STATUS_NA, message="空白太短，量不到。"))
        else:
            bad = hum["prominence_db"] >= REC_HUM_WARN_DB
            checks.append(Finding(
                "hum", "哼聲（電源干擾）", STATUS_WARN if bad else STATUS_OK, hum["prominence_db"], "dB",
                message=(f"空白處有 {hum['base_hz']:.0f} Hz 的哼聲（電源干擾），比周圍高 {hum['prominence_db']:.0f} dB。"
                         if bad else "沒有明顯的電源哼聲。"),
                details=hum,
            ))

    pops = count_plosives(raw_mono, sr, gate, body)
    checks.append(Finding(
        "plosives", "噴麥（低頻爆音）", STATUS_WARN if pops else STATUS_OK, float(len(pops)), "處",
        message=(f"有 {len(pops)} 處噴麥，可以用刪減EQ 的低頻清除切掉。" if pops else "沒有明顯的噴麥。"),
        details={"times_sec": pops[:10]},
    ))
    singing = _frames_to_samples(singing_frames, frame, raw_mono.shape[0])
    bandwidth = measure_bandwidth(raw_mono, sr, singing)
    if bandwidth is None:
        checks.append(Finding("bandwidth", "錄音頻寬", STATUS_NA, message="量不到。"))
    else:
        narrow = bandwidth < REC_MIN_BANDWIDTH_HZ
        checks.append(Finding(
            "bandwidth", "錄音頻寬", STATUS_WARN if narrow else STATUS_OK, round(bandwidth / 1000.0, 1), "kHz",
            message=(f"錄音只到約 {bandwidth / 1000:.1f} kHz，高頻不足（像手機錄音或低品質壓縮檔）。" if narrow
                     else f"錄音頻寬到約 {bandwidth / 1000:.1f} kHz，正常。"),
        ))
    room = measure_space(raw_mono, sr, phrase_ends(raw_mono, sr, gate), skip_digital_silence=True,
                         window_sec=REC_ROOM_WINDOW_SEC, min_phrases=REC_ROOM_MIN_PHRASES)
    if room is None:
        checks.append(Finding("room", "錄音的房間回音", STATUS_NA,
                              message="停頓的句子太少，或空白已經剪成完全無聲，量不到。"))
    else:
        roomy = room["space_db"] > REC_ROOM_WARN_DB
        checks.append(Finding(
            "room", "錄音的房間回音", STATUS_WARN if roomy else STATUS_OK, round(room["space_db"], 1), "dB",
            message=(f"錄音本身帶有房間的回音（句子唱完 200ms 後只比句尾小 {-room['space_db']:.0f} dB），"
                     "加 Reverb 時要少一點。" if roomy else "錄音本身很乾，沒有明顯的房間回音。"),
            details={"phrases": room["phrases"]},
        ))
    return checks


def analyze_engine(engine: PlaybackEngine, progress=None, cancel: threading.Event | None = None) -> MixAnalysis | None:
    """`render_stems()`＋`analyze()`。取消回傳 None。"""
    stems = render_stems(engine, progress, cancel)
    if stems is None:
        return None
    result = analyze(stems)
    if progress is not None:
        progress(1.0)
    return result
