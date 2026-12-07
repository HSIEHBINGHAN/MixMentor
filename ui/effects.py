"""
效果器模組：刪減EQ（Surgical EQ，混音流程1）／1176風格壓縮器（Compressor1176，
混音流程2）／De-Esser（去齒音，混音流程3）／修飾EQ（Modify EQ，混音流程5）。
純DSP，不碰任何Qt元件，比照`playback_engine.py`／`audio_io.py` 的慣例，方便獨立
單元測試（直接餵合成資料驗證濾波器的頻率響應，不需要真的有音效裝置或UI）。

刪減EQ四段，依序串接，目的是先處理掉頻率上的「問題點」，不是調味/調音色。
2026-08-21改版：從3段（1個可調頻率的High-pass + 2個只能削減的peaking段）
改成4段，其中3段開放使用者自由調整頻率／增益／Q，增益範圍收窄成對稱的
±6dB（原本是0~-12dB只能削減）：

（2026-12-01 起畫面上叫 Band 1～4、預設 80／125／315／700Hz，見 `SURGICAL_EQ_NODE_NAMES` 和下面的範圍；
下面是 2026-08-21 當時的說明。）

  1. High-pass（`highpass_hz`，80~120Hz）：濾掉「多為無用噪音」的低頻（麥克風
     隆隆聲/低頻噪音）。**這段沒有「增益」概念**（純粹是滾降斜率，不是peaking
     bump），不受±6dB範圍限制，Q（濾波器階數/陡度）維持現有的4階固定值，不開放
     使用者調整。
  2. Mud（`mud_hz`/`mud_gain_db`/`mud_q`，200~300Hz）：處理「聲音貼耳度/混濁度」，
     peaking(bell)濾波器，頻率／增益／Q全部開放使用者調整。
  3. Nasal（`nasal_hz`/`nasal_gain_db`/`nasal_q`，500~800Hz）：處理「鼻音」，
     同上，頻率／增益／Q全部開放調整。
  4. Attack（`attack_hz`/`attack_gain_db`/`attack_q`，3000~5000Hz）：處理
     「咬字攻擊性」，同上，頻率／增益／Q全部開放調整。

scipy 沒有現成「可調dB增益」的peaking(bell)濾波器——`iirpeak`/`iirnotch` 的Q定義
是給窄帶陷波/共振用，不是給「在指定頻率做指定dB增減」的參數式EQ用——所以
Mud／Nasal／Attack三段用 RBJ Audio-EQ-Cookbook 的peaking filter公式手刻二階
(biquad)係數；High-pass段則直接用 `scipy.signal.butter`。全部轉成SOS
（second-order sections）格式用 `sosfilt` 處理，並且保留段與段之間、block與
block之間的濾波器狀態(`zi`)，讓即時逐block處理時銜接不會有爆音／click（跟
`PlaybackEngine._mix_block()` 每個audio callback呼叫一次的架構搭配）。

段數固定是 `_N_SECTIONS`（High-pass佔`_HIGHPASS_SECTIONS`段／Mud一段／Nasal
一段／Attack一段），即使某個peaking段被「關閉」（gain_db=0）也不會拿掉那一段，
而是讓係數自然收斂成identity（直通、不影響訊號）。這樣 `set_params()` 換係數時
`zi` 的shape永遠不變，不用重新配置，減少多餘的暫態。High-pass的UI可調範圍
（80~120Hz）不包含0，代表這段**一律在訊號鏈裡生效**，沒有「關閉」的操作——
`_highpass_section()`仍保留`highpass_hz<=0`時回傳identity的防禦性處理，
只是UI正常操作下不會走到這條路徑。
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

import numpy as np
from scipy.signal import butter, ellip, ellipord, lfilter, sosfilt, sosfreqz

# ── 參數範圍／預設值 ────────────────────────────────────────

# 各頻段節點的建議範圍（AI 建議的控制清單用）。2026-10-26 起頻段可以拖出去（UI 只限制「不撞到相鄰的頻段」＋
# 20Hz~20kHz，見 `eq_max_freq()`／mix_workspace 的 `_EQCurveBase`）。
# 2026-12-01 使用者：曲線上的建議範圍改成「80Hz 以下 多為無用噪音／80~200 轟鳴／200~500 混濁感／500~1000 鼻音、盒子音」
# （mix_workspace 的 `_SURGICAL_ZONES`），「把各個 band 放在合適的位置，應該有 4 個」→ 一段一個：Band 1（高通）切掉
# 80Hz 以下、Band 2～4 預設在各段的中間（對數頻率）。以前是 80~120／200~300／500~800／3k~5k（預設 100／250／650／4000）。
HIGHPASS_RANGE_HZ = (60.0, 100.0)  # Band 1：高通切掉它左邊；沒有「0=關閉」，這段一律生效（不受增益範圍限制）
MUD_FREQ_RANGE_HZ = (80.0, 200.0)       # Band 2：轟鳴（以前叫「聲音貼耳度/混濁度」，200~300）
NASAL_FREQ_RANGE_HZ = (200.0, 500.0)    # Band 3：混濁感（以前叫「鼻音」，500~800）
ATTACK_FREQ_RANGE_HZ = (500.0, 1000.0)  # Band 4：鼻音、盒子音（以前叫「咬字攻擊性」，3k~5k）

# 刪減EQ 四個節點在畫面上的名字（2026-12-01 使用者：「節點的名稱刪掉，改成 band＋編號」；以前是「低頻噪音清除（高通）／
# 聲音貼耳度/混濁度／鼻音／咬字攻擊性」）。曲線的資訊列、AI 建議（控制清單、可以拖到問題頻率的節點）都用這裡的名字。
SURGICAL_EQ_NODE_NAMES = {"highpass": "Band 1", "mud": "Band 2", "nasal": "Band 3", "attack": "Band 4"}

# 對稱增益範圍（可增可減），只套用在Mud/Nasal/Attack。2026-10-27 使用者要求從 ±6 放寬到 ±12dB
# （UI 的拖曳／存檔清洗都讀這個；修飾EQ 的 `MODIFY_EQ_GAIN_RANGE_DB` 一樣）。
EQ_GAIN_RANGE_DB = (-12.0, 12.0)
EQ_Q_RANGE = (0.3, 5.0)  # Mud/Nasal/Attack開放調整的Q值範圍；High-pass的Q不開放調整

DEFAULT_HIGHPASS_HZ = 80.0   # Band 1：切掉 80Hz 以下（「多為無用噪音」那一段；以前 100）
DEFAULT_MUD_HZ = 125.0       # Band 2：80~200（轟鳴）的中間（以前 250）
DEFAULT_NASAL_HZ = 315.0     # Band 3：200~500（混濁感）的中間（以前 650）
DEFAULT_ATTACK_HZ = 700.0    # Band 4：500~1000（鼻音、盒子音）的中間（以前 4000）
DEFAULT_Q = 1.0  # Mud/Nasal/Attack三段Q的預設值

_HIGHPASS_ORDER = 4  # 24dB/oct，固定值、不開放使用者調整（對應使用者說的「Q值固定」）
_HIGHPASS_SECTIONS = _HIGHPASS_ORDER // 2  # scipy.signal.butter(..., output="sos")固定每2階一段

_IDENTITY_SECTION = np.array([[1.0, 0.0, 0.0, 1.0, 0.0, 0.0]], dtype=np.float64)
_N_SECTIONS = _HIGHPASS_SECTIONS + 3  # High-pass段數 + Mud + Nasal + Attack


@dataclass
class SurgicalEQParams:
    """刪減EQ的參數。頻率單位Hz，增益單位dB（0=沒有效果）。High-pass只有頻率可調
    （沒有增益/Q），Mud/Nasal/Attack三段頻率/增益/Q都可調。`enabled=False`＝旁通
    （面板標題列的開關，六個插件統一，見 PLUGIN_PANEL_SPEC.md）。"""

    highpass_hz: float = DEFAULT_HIGHPASS_HZ
    mud_hz: float = DEFAULT_MUD_HZ
    mud_gain_db: float = 0.0
    mud_q: float = DEFAULT_Q
    nasal_hz: float = DEFAULT_NASAL_HZ
    nasal_gain_db: float = 0.0
    nasal_q: float = DEFAULT_Q
    attack_hz: float = DEFAULT_ATTACK_HZ
    attack_gain_db: float = 0.0
    attack_q: float = DEFAULT_Q
    enabled: bool = True  # 放最後，不打亂既有欄位的位置順序


def is_bypassed(params: SurgicalEQParams) -> bool:
    """給UI判斷插件是不是「使用中」（右上角分頁外框）用：開關關掉（旁通），或三個peaking頻段（Mud/Nasal/
    Attack）都處於「沒有實際效果」的中性狀態。High-pass不計入中性判斷——它的可調範圍
    （80~120Hz）沒有「關閉」這個選項，開著就一律生效，不算是使用者主動「套用」的效果。"""
    if not params.enabled:
        return True
    return params.mud_gain_db == 0 and params.nasal_gain_db == 0 and params.attack_gain_db == 0


def _bypass_crossfade(dry: np.ndarray, wet: np.ndarray, was_on: bool, now_on: bool) -> np.ndarray:
    """EQ 開關切換用：這個 block 從舊狀態線性交叉淡化到新狀態（~1 個 block，不會爆音）。
    `dry`＝原始輸入、`wet`＝EQ 處理後；兩個狀態一樣時直接回傳對應那一個（旁通＝原封不動）。"""
    if was_on and now_on:
        return wet.astype(np.float32, copy=False)
    if not was_on and not now_on:
        return dry
    ramp = np.linspace(0.0, 1.0, dry.shape[0] + 1)[1:, None]  # 0→1：新狀態的權重
    wet_w = ramp if now_on else 1.0 - ramp
    return (wet * wet_w + dry * (1.0 - wet_w)).astype(np.float32, copy=False)


# ── 濾波器係數計算 ──────────────────────────────────────────

# 2026-10-26 起兩種 EQ 的頻段都可以在 20Hz~20kHz 自由拖（只要不撞到相鄰的頻段），不再有各自的
# 頻率範圍：濾波器係數一律把頻率夾在 `EQ_MAX_FREQ_RATIO`×取樣率以內（44.1kHz → 20.7kHz），
# 太靠近奈奎斯特 RBJ 公式會壞掉。UI 的拖曳上限也用同一個值（`eq_max_freq()`）。
EQ_MIN_FREQ_HZ = 20.0
EQ_MAX_FREQ_HZ = 20000.0
EQ_MAX_FREQ_RATIO = 0.47


def eq_max_freq(sample_rate: int) -> float:
    """這個取樣率下 EQ 頻段可以拖到的最高頻率。"""
    return min(EQ_MAX_FREQ_HZ, EQ_MAX_FREQ_RATIO * sample_rate)


EQ_MIN_BAND_RATIO = 2.0 ** (1.0 / 6.0)  # 相鄰兩個頻段至少差 1/6 八度（拖到這裡就停＝不會撞在一起）


def eq_neighbor_limits(freqs: list[float], index: int, sample_rate: int) -> tuple[float, float]:
    """第 `index` 個頻段可以拖到的頻率範圍：左右鄰居各留 `EQ_MIN_BAND_RATIO`，最外面是 20Hz／上限。
    曲線編輯器拖曳用；AI 建議也用它算「哪個節點拖得到問題頻率」（`ui.ai_advisor.eq_reach_text()`）。"""
    lo = EQ_MIN_FREQ_HZ if index == 0 else freqs[index - 1] * EQ_MIN_BAND_RATIO
    hi = eq_max_freq(sample_rate) if index == len(freqs) - 1 else freqs[index + 1] / EQ_MIN_BAND_RATIO
    return lo, max(lo, hi)


def _safe_freq(freq_hz: float, sample_rate: int) -> float:
    return min(max(float(freq_hz), 10.0), EQ_MAX_FREQ_RATIO * sample_rate)


def _highpass_section(highpass_hz: float, sample_rate: int) -> np.ndarray:
    if highpass_hz <= 0:
        return np.tile(_IDENTITY_SECTION, (_HIGHPASS_SECTIONS, 1))
    nyquist = sample_rate / 2.0
    # 保護：cutoff太靠近奈奎斯特頻率時夾住，避免 butter() 對 Wn>=1 丟例外
    # （120Hz的UI上限在一般音訊取樣率下不會踩到，這裡純粹防禦性處理）
    cutoff = min(highpass_hz, nyquist * 0.99)
    sos = butter(_HIGHPASS_ORDER, cutoff, btype="highpass", fs=sample_rate, output="sos")
    return sos.astype(np.float64)  # shape (_HIGHPASS_SECTIONS, 6)


def _peaking_section(freq_hz: float, gain_db: float, q: float, sample_rate: int) -> np.ndarray:
    """RBJ Audio-EQ-Cookbook的peaking(bell) EQ公式：在freq_hz用給定Q做gain_db的增/減。
    gain_db=0時 A=1，公式會收斂成identity（b/a係數對應直通）。"""
    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * np.pi * _safe_freq(freq_hz, sample_rate) / sample_rate
    alpha = np.sin(w0) / (2.0 * q)
    cos_w0 = np.cos(w0)

    b0 = 1.0 + alpha * a
    b1 = -2.0 * cos_w0
    b2 = 1.0 - alpha * a
    a0 = 1.0 + alpha / a
    a1 = -2.0 * cos_w0
    a2 = 1.0 - alpha / a

    return np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]], dtype=np.float64)


def _build_sos(params: SurgicalEQParams, sample_rate: int) -> np.ndarray:
    sections = [
        _highpass_section(params.highpass_hz, sample_rate),
        _peaking_section(params.mud_hz, params.mud_gain_db, params.mud_q, sample_rate),
        _peaking_section(params.nasal_hz, params.nasal_gain_db, params.nasal_q, sample_rate),
        _peaking_section(params.attack_hz, params.attack_gain_db, params.attack_q, sample_rate),
    ]
    return np.concatenate(sections, axis=0)


def frequency_response_db(
    params: SurgicalEQParams, sample_rate: int, freqs_hz: np.ndarray
) -> np.ndarray:
    """算出四段合成後的頻率響應（單位dB），給EQ曲線圖（`_EQCurveView`）畫圖用，也可以
    拿來寫驗證腳本（跟`sosfreqz`直接比對）。`freqs_hz`可以是單一頻率或整個陣列。"""
    sos = _build_sos(params, sample_rate)
    freqs_hz = np.atleast_1d(np.asarray(freqs_hz, dtype=np.float64))
    w = 2.0 * np.pi * freqs_hz / sample_rate
    _, h = sosfreqz(sos, worN=w)
    # 加一個極小值下限，避免係數剛好完全消音（理論上刪減EQ不會發生）時log10(0)炸掉
    return 20.0 * np.log10(np.maximum(np.abs(h), 1e-9))


# ── 即時處理器 ──────────────────────────────────────────────


class SurgicalEQ:
    """單一音軌用的刪減EQ處理器，內部保存濾波器狀態(zi)，供逐block即時處理延續。

    執行緒安全：`set_params()`只是把 `self._sos` 換成一個新的numpy array（單一參照
    的原子寫入，CPython GIL保證安全），可以從UI執行緒呼叫；`self._zi` 只應該從
    audio callback執行緒呼叫`process()`時讀寫，不需要額外上鎖（比照
    `playback_engine.py` 文件開頭說明的執行緒安全模型）。
    """

    def __init__(self, sample_rate: int, params: SurgicalEQParams | None = None) -> None:
        self.sample_rate = sample_rate
        self._params = params or SurgicalEQParams()
        self._sos = _build_sos(self._params, sample_rate)
        self._zi: np.ndarray | None = None  # 延遲配置，第一次process()時才知道聲道數
        self._was_enabled = self._params.enabled  # 上一個 block 的開關狀態（切換時交叉淡化）

    def set_params(self, params: SurgicalEQParams) -> None:
        """重算四個頻段（High-pass／Mud／Nasal／Attack）的濾波器係數。保留既有的
        `zi`（濾波器記憶延續），只是換係數——這是即時EQ調參數的標準做法，小暫態
        可接受，不做crossfade平滑。"""
        self._params = params
        self._sos = _build_sos(params, self.sample_rate)

    def reset(self) -> None:
        """濾波器狀態歸零（音軌重新載入時呼叫，避免用到舊音訊殘留的濾波器記憶）。"""
        self._zi = None

    def process(self, block: np.ndarray) -> np.ndarray:
        """block: shape (frames, channels)。逐聲道跑sosfilt，狀態延續到下一次呼叫。
        旁通（`enabled=False`）時輸出原封不動的輸入，但濾波器照樣在背景跑（便宜），
        重新打開時濾波器記憶是熱的；切換那個 block 交叉淡化（`_bypass_crossfade()`）。"""
        if block.size == 0:
            return block
        if self._zi is None or self._zi.shape[-1] != block.shape[1]:
            self._zi = np.zeros((_N_SECTIONS, 2, block.shape[1]), dtype=np.float64)
        out, self._zi = sosfilt(self._sos, block, axis=0, zi=self._zi)
        now_on = self._params.enabled
        was_on, self._was_enabled = self._was_enabled, now_on
        return _bypass_crossfade(block, out, was_on, now_on)


# ═══════════════════════════════════════════════════════════════════════
# 1176風格壓縮器（Compressor1176，混音流程2，只套用在人聲軌）
# ═══════════════════════════════════════════════════════════════════════
#
# 參數模型是「道地1176邏輯」：真實的Urei/UA 1176沒有獨立的Threshold旋鈕——
# 內部偵測器接在一個固定的門檻上，操作者是靠轉大`input_gain_db`把訊號推過那個
# 門檻，推得越多、壓縮量自然越大；`output_gain_db`則是做makeup gain補回音量。
# 這跟規格書FR-4原本定義的「Threshold/Ratio/Attack/Release/Makeup Gain」不同，
# 是這次跟使用者確認過、刻意改成道地1176操作邏輯的設計決定。
#
# Ratio比照真實硬體的四顆按鈕：4:1／8:1／12:1／20:1，額外一個簡化版「ALL」
# （All Buttons In／英式暴力壓縮）——真實硬體要同時物理按下全部四顆按鈕才會
# 觸發這個模式，這裡簡化成獨立的第五個選項（跟其他四個互斥，見
# `ui/pages/mix_workspace.py`的`_RatioButtons1176`），不是精確還原機構設計，
# 但保留了「這是一個特殊/極端模式」的概念。ALL模式在DSP上用「更硬的knee＋更快
# 的attack/release＋疊加一點tanh()軟飽和」模擬那種著名的暴力/破音壓縮色彩，
# **不是電路級的精確模擬**，是簡化的行為模擬（真實電路裡各級FET互相干擾產生的
# 非線性複雜很多），這點之後有空可以再優化。
#
# 偵測器是feed-forward peak envelope follower：直接量測「被input_gain推過的
# 訊號本身」（不是另外接side-chain），逐sample用attack/release兩種不同時間
# 常數平滑——類比FET壓縮器的典型行為，這樣才抓得到0.02ms（20微秒）這種極快的
# attack反應。因為attack/release係數要依訊號方向（正在衝高還是正在回落）動態
# 切換，這是一個非線性遞迴關係，沒辦法用`scipy.signal.lfilter`這類向量化filter
# 一次做完，`process()`內部用純Python迴圈逐sample處理（不是numpy逐sample呼叫，
# 那樣呼叫開銷反而更大）；已用合成訊號測過在預設blocksize（512/1024）下處理
# 一個block遠低於1個block的播放時長，不會拖慢即時播放。

RATIO_CHOICES = ("4", "8", "12", "20")  # 對應真實硬體的四顆Ratio按鈕
RATIO_VALUES = {"4": 4.0, "8": 8.0, "12": 12.0, "20": 20.0}
RATIO_LABELS = {"4": "4:1", "8": "8:1", "12": "12:1", "20": "20:1", "all": "ALL"}
DEFAULT_RATIO = "4"

INPUT_GAIN_RANGE_DB = (-20.0, 40.0)   # 道地1176邏輯：這顆旋鈕決定壓縮量，不是Threshold
OUTPUT_GAIN_RANGE_DB = (-20.0, 20.0)  # Makeup gain，補回被壓縮吃掉的音量
ATTACK_RANGE_MS = (0.02, 0.8)     # 20微秒~800微秒，真實1176的規格數字
RELEASE_RANGE_MS = (50.0, 1100.0)  # 50毫秒~1.1秒，真實1176的規格數字

DEFAULT_INPUT_GAIN_DB = 0.0
DEFAULT_OUTPUT_GAIN_DB = 0.0
DEFAULT_ATTACK_MS = 0.3
DEFAULT_RELEASE_MS = 400.0

_THRESHOLD_DBFS = -18.0  # 內部固定偵測門檻（常見混音參考電平），不開放UI調整
_KNEE_DB = 4.0        # 一般4段ratio的soft knee寬度，讓過渡不要太生硬
_KNEE_DB_ALL = 1.0    # ALL模式knee收窄，「抓得更兇」
_ALL_BUTTONS_RATIO = 20.0    # ALL模式的等效ratio（趨近limiting）
_ALL_BUTTONS_TIME_SCALE = 0.5  # ALL模式時間常數再打對折，模擬更快/更抓狂的反應
_ALL_BUTTONS_DRIVE = 1.6     # ALL模式疊加的tanh()軟飽和驅動量
_MIN_LINEAR = 1e-6
_MIN_DB = -120.0


@dataclass
class Compressor1176Params:
    """1176風格壓縮器的參數。`enabled`是效果器的電源開關（比照真實效果器外掛的
    power按鈕）——收合面板不影響這個開關狀態，跟刪減EQ「收合面板≠移除效果」是
    同一種UI行為，只是壓縮器另外多了一個明確的on/off。**預設開啟**（2026-08-25
    改成這樣，使用者要求）：載入音軌就套用預設壓縮效果，跟刪減EQ「一開始就生效」
    的行為一致；使用者仍可以用面板上的電源鈕明確關掉再AB比較。"""

    enabled: bool = True
    input_gain_db: float = DEFAULT_INPUT_GAIN_DB
    output_gain_db: float = DEFAULT_OUTPUT_GAIN_DB
    attack_ms: float = DEFAULT_ATTACK_MS
    release_ms: float = DEFAULT_RELEASE_MS
    ratio: str = DEFAULT_RATIO  # "4" | "8" | "12" | "20" | "all"


def is_compressor_bypassed(params: Compressor1176Params) -> bool:
    """給UI判斷插件是不是「使用中」（右上角分頁外框）用：純粹看電源開關，不像EQ的`is_bypassed()`
    要看個別頻段增益是不是中性值（壓縮器沒有「參數中性=沒有效果」這種狀態，
    input_gain=0dB還是可能因為訊號本身夠大而觸發壓縮，所以用明確的開關判斷，
    不是看參數推算）。"""
    return not params.enabled


def _lin_from_db(db: float) -> float:
    return float(10.0 ** (db / 20.0))


def _time_coeff(time_ms: float, sample_rate: int) -> float:
    """把attack/release時間(ms)轉成一階遞迴平滑的係數：`env = coeff*env + (1-coeff)*x`。
    係數越接近1，這個時間常數內訊號變化63%所需的sample數越多（時間越長／反應越慢）。"""
    seconds = max(time_ms, 0.001) / 1000.0
    return float(math.exp(-1.0 / (seconds * sample_rate)))


def _level_db(linear: float, floor_db: float) -> float:
    return 20.0 * math.log10(linear) if linear > _MIN_LINEAR else floor_db


def _gain_reduction_db(level_db: float, threshold_db: float, ratio: float, knee_db: float) -> float:
    """算出在`level_db`這個偵測電平下，壓縮器該削減多少dB（回傳值是正數，代表
    削減量，不是壓縮後的電平）。用標準的quadratic soft-knee公式，`knee_db<=0`
    時退化成硬knee（hard knee）。"""
    delta = level_db - threshold_db
    slope = 1.0 - 1.0 / ratio
    if knee_db <= 0.0:
        return max(0.0, delta) * slope
    half = knee_db / 2.0
    if delta <= -half:
        return 0.0
    if delta >= half:
        return delta * slope
    return slope * (delta + half) ** 2 / (2.0 * knee_db)


class Compressor1176:
    """單一音軌用的1176風格壓縮器處理器，內部保存peak envelope follower的狀態
    （每聲道一個線性值），供逐block即時處理延續，不會每個block都從零狀態重算
    造成不連續的爆音/click（跟`SurgicalEQ`保存`zi`狀態延續是同樣的設計動機）。

    執行緒安全模型跟`SurgicalEQ`一致：`set_params()`只是把`self._params`換成
    一個新物件（單一參照的原子寫入，UI執行緒呼叫安全）；`self._env`／
    `self._last_gr_db`只應該從audio callback執行緒呼叫`process()`時讀寫，
    UI執行緒只會呼叫`gain_reduction_db()`讀最後一次算出來的值（單一float屬性，
    CPython GIL保證讀到的不會是torn read），不需要額外上鎖。
    """

    def __init__(self, sample_rate: int, params: Compressor1176Params | None = None) -> None:
        self.sample_rate = sample_rate
        self._params = params or Compressor1176Params()
        self._env: list[float] | None = None  # 每聲道的peak envelope（線性值），延遲配置
        self._last_gr_db = 0.0

    def set_params(self, params: Compressor1176Params) -> None:
        self._params = params

    def reset(self) -> None:
        """envelope狀態歸零（音軌重新載入時呼叫，避免用到舊音訊殘留的包絡記憶）。"""
        self._env = None
        self._last_gr_db = 0.0

    def gain_reduction_db(self) -> float:
        """最近一次`process()`這個block的平均增益削減量（dB，正值＝削減了多少），
        給UI的GR VU錶輪詢用；`enabled=False`或還沒處理過任何block時是0。"""
        return self._last_gr_db

    def process(self, block: np.ndarray) -> np.ndarray:
        """block: shape (frames, channels)。`enabled=False`時直接原樣通過（電源
        關掉，不佔用CPU，也不會累積envelope狀態）。"""
        params = self._params
        if block.size == 0 or not params.enabled:
            self._last_gr_db = 0.0
            return block

        frames, channels = block.shape
        if self._env is None or len(self._env) != channels:
            self._env = [0.0] * channels

        is_all = params.ratio == "all"
        ratio = _ALL_BUTTONS_RATIO if is_all else RATIO_VALUES[params.ratio]
        knee_db = _KNEE_DB_ALL if is_all else _KNEE_DB
        time_scale = _ALL_BUTTONS_TIME_SCALE if is_all else 1.0

        attack_coeff = _time_coeff(params.attack_ms * time_scale, self.sample_rate)
        release_coeff = _time_coeff(params.release_ms * time_scale, self.sample_rate)
        input_gain = _lin_from_db(params.input_gain_db)
        output_gain = _lin_from_db(params.output_gain_db)

        driven_list = (block.astype(np.float64) * input_gain).tolist()
        env = self._env
        out_rows: list[list[float]] = [None] * frames  # type: ignore[list-item]
        gr_sum = 0.0

        for i in range(frames):
            row = driven_list[i]
            out_row = [0.0] * channels
            for ch in range(channels):
                x = abs(row[ch])
                coeff = attack_coeff if x > env[ch] else release_coeff
                env[ch] = coeff * env[ch] + (1.0 - coeff) * x
                env_db = 20.0 * math.log10(env[ch]) if env[ch] > _MIN_LINEAR else _MIN_DB
                gr_db = _gain_reduction_db(env_db, _THRESHOLD_DBFS, ratio, knee_db)
                gr_sum += gr_db
                gain_lin = 10.0 ** (-gr_db / 20.0)
                out_row[ch] = row[ch] * gain_lin * output_gain
            out_rows[i] = out_row

        self._last_gr_db = gr_sum / (frames * channels) if frames else 0.0

        out = np.array(out_rows, dtype=np.float64)
        if is_all:
            # 簡化版「全部按下」的音色特徵：疊加一點tanh()軟飽和，做出比較兇/破的
            # 高次諧波色彩，不是精確電路模擬。
            out = np.tanh(out * _ALL_BUTTONS_DRIVE) / math.tanh(_ALL_BUTTONS_DRIVE)
        return out.astype(np.float32, copy=False)


# ═══════════════════════════════════════════════════════════════════════
# De-Esser（去齒音，混音流程3，只套用在人聲軌）
# ═══════════════════════════════════════════════════════════════════════
#
# 規格書FR-6：「針對齒音頻段（約5~9kHz）動態衰減」。這裡做的是「完整規格版」──
# 側鏈相對電平偵測 + 自適應 gain reduction + 4x oversampling，行為接近商業
# De-Esser（Waves DeEsser／dbx 902 那類），不是只用一個靜態高頻濾波器。
#
# ── 為什麼 amount 不是「壓幾 dB」 ────────────────────────────────────
# 面板上唯一的主控制是「去齒強度」旋鈕（`DeEsserParams.amount`，0.0~1.0）。它
# **不是** threshold、**不是** 直接的 gain reduction 量，而是「偵測靈敏度 ＋
# 目標衰減積極度」的合成控制：amount 越大 → 偵測門檻越低（更容易判定為齒音）
# ＋ 每 dB 超出量換算出的目標衰減越多（斜率越陡）。實際壓幾 dB 由偵測器看當下
# 訊號的齒音程度自動決定 —— 同一個 amount，齒音重的段落會自動壓比較多、
# 齒音輕的段落壓比較少，甚至不壓。所以 `amount=0.5` 不等於 `GR=-5dB`。
# 見 `_deess_target_reduction_db()`。
#
# ── 偵測（側鏈「相對電平」，關鍵是跟訊號大小無關） ──────────────────
# 把 mono 訊號分兩路量測平滑 RMS 包絡：①齒音側鏈 = `_DEESS_SC_BAND_HZ`
# (4.5~12kHz) 帶通後的能量；②全頻帶 = 原訊號能量。偵測用的是**兩者的 dB 差**
# （`emphasis_db = sc_db - full_db`）而不是絕對電平：
#   * 母音 / 一般有聲段：齒音頻段比全頻帶低 25~45dB → emphasis 很負 → 不動。
#   * 「ㄙ/ㄕ/ㄗ」摩擦音：能量幾乎全集中在齒音頻段、逼近全頻帶 → emphasis
#     只有 -3~-15dB → 觸發。
# 因為看的是「頻譜形狀」不是「多大聲」，**大聲的母音不會被誤觸**（這是早期用
# STFT 能量比值時的毛病——會咬到比較大聲的段落而不是真的齒音）。另加一個絕對
# 地板 `_DEESS_SC_ABS_FLOOR_DB`：齒音頻段本身太安靜（純氣音/底噪）時不動。
# 逐 sample 量測（一階遞迴 RMS，`scipy.signal.lfilter` 向量化、`zi` 跨 block
# 延續），沒有 look-ahead、不引入延遲。
#
# ── 衰減套用 ─────────────────────────────────────────────────────
# 偵測器逐 sample 算一個目標衰減(dB)，用快 attack／慢 release 的一階平滑成
# 連續包絡（逐 sample 迴圈，比照 `Compressor1176`），得到逐 sample 的線性增益（<=1）。
#   * 寬頻（wide）：整個訊號乘上這個增益 —— 偵測到齒音時整體人聲一起降。
#   * 分離頻段（split）：用 Linkwitz-Riley 4階 crossover 把訊號拆成
#     `low = LP4(x)`／`high = HP4(x)`（LR4 的 `LP4+HP4` 振幅完全平坦、兩段相位
#     對齊、各自是乾淨的 24dB/oct 帶通），只對高頻套用時變增益：
#     `y = low + gain * high`。`_DEESS_SPLIT_CROSSOVER_HZ`(5kHz) 以下完全不動，
#     只降刺耳高頻。gain=1（沒有要壓）時 `y = LP4(x)+HP4(x)` 退化成 allpass(x)
#     ——振幅平坦、只有極輕微相位位移，跟所有 crossover 型多頻段處理器一樣不是
#     bit-transparent，但聽感上等同直通（真正要 A/B「完全原始訊號」時用旁通）。
#     ※ 早期版本用過 `y = x - (1-gain)*highpass(x)` 的減法式 crossover，但
#       Butterworth 高通在通帶內的相位位移會讓減法在齒音頻段變成「加成」而不是
#       衰減（實測 +1~2dB），所以改用 LR4 明確拆頻段再重組。
# 整條套用鏈在 4x oversample 的取樣率上跑（zero-stuff + Butterworth SOS 抗鏡像／
# 抗混疊低通，濾波器 `zi` 狀態跨 block 延續不爆音），因為「訊號 × 快速變動的
# 增益包絡」這個時變乘法會產生可能超過奈奎斯特的邊帶，升取樣後才不會 alias 回
# 可聽範圍。`enabled=False`（旁通）時整個 `process()` 直接原樣回傳輸入
# （bit-transparent），只更新「音量」錶要用的輸出電平量測。
#
# 執行緒安全模型跟 `SurgicalEQ`／`Compressor1176` 一致：`set_params()` 只換
# `self._params` 參照（原子寫入，UI 執行緒安全）；濾波器 `zi`／RMS 包絡／衰減
# 包絡狀態只有 audio callback 執行緒經由 `process()` 讀寫；UI 執行緒只會呼叫
# `gain_reduction_db()`／`output_level_db()` 讀最後一次算好的單一 float 屬性
# （CPython GIL 保證不是 torn read），不用額外上鎖。

DEESS_AMOUNT_RANGE = (0.0, 1.0)
DEFAULT_DEESS_AMOUNT = 0.5           # 面板顯示 50（= amount * 100 取整）
DEESS_MODES = ("split", "wide")      # split=分離頻段、wide=寬頻（預設）
DEFAULT_DEESS_MODE = "wide"
DEESS_NA_DB = -120.0                 # 診斷用 getter 的哨兵值（旁通／尚未處理過）

_DEESS_SC_BAND_HZ = (4500.0, 12000.0)       # 偵測側鏈帶通（涵蓋男女聲齒音頻段）
_DEESS_SPLIT_CROSSOVER_HZ = 5000.0          # 分離頻段模式：只削減這個頻率以上
_DEESS_MAX_REDUCTION_DB = 10.0              # 自適應曲線的目標衰減天花板（不是固定值）
_DEESS_ATTACK_MS = 0.5                      # 內部固定（不開放UI）：齒音來得快，attack 要快
_DEESS_RELEASE_MS = 55.0                    # 內部固定：齒音結束後平滑回復
_DEESS_ENV_MS = 2.5                         # 側鏈 RMS 包絡的時間常數
_DEESS_OVERSAMPLE = 4
_DEESS_SC_ABS_FLOOR_DB = -52.0              # 齒音頻段本身低於此電平不觸發（純氣音/底噪）
_DEESS_LEVEL_FLOOR_DB = -90.0               # 「音量」錶量測用的地板值
_DEESS_METER_HISTORY = 64                   # UI 還沒來取的 block 量測最多留幾筆（~0.7s @512／44.1k）


@dataclass
class DeEsserParams:
    """De-Esser 參數。`enabled` 是旁通開關（`False`＝旁通，訊號原樣通過）。
    `amount` 是「去齒強度」（0.0~1.0，偵測靈敏度＋目標衰減積極度的合成控制，
    **不是** threshold、**不是** 直接的 dB 衰減量）。`mode` 是處理模式：
    `"split"`＝分離頻段（只降高頻）、`"wide"`＝寬頻（整體人聲一起降，預設）。"""

    enabled: bool = True
    amount: float = DEFAULT_DEESS_AMOUNT
    mode: str = DEFAULT_DEESS_MODE


def is_deesser_bypassed(params: DeEsserParams) -> bool:
    """給UI判斷插件是不是「使用中」（右上角分頁外框）用：純粹看旁通開關。跟 `Compressor1176` 一樣，
    De-Esser 沒有「參數中性＝沒有效果」這種狀態（amount 再小，只要偵測到夠強的
    齒音一樣會壓），所以用明確的 `enabled` 開關判斷。"""
    return not params.enabled


def _deess_target_reduction_db(emphasis_db: float, sc_level_db: float, amount: float) -> float:
    """自適應核心：把當下的「齒音頻段相對電平」`emphasis_db`（= 齒音側鏈 dB −
    全頻帶 dB）＋齒音側鏈的絕對電平 `sc_level_db` ＋去齒強度 `amount`，換算成
    「這個瞬間應該壓多少 dB」的目標值。

    `emphasis_db` 只反映**頻譜形狀**、跟訊號大小無關：母音約 -25~-45dB、
    「ㄙ/ㄕ」約 -3~-15dB。amount 在這裡體現成兩件事：①`threshold_db` —— 判定
    「開始算齒音」的相對電平門檻，amount 越大門檻越低（偵測越敏感）；②`slope`
    —— 門檻以上每 dB 超出量換算成幾 dB 衰減，amount 越大斜率越陡（壓得越積極）。
    回傳值夾在 `[0, _DEESS_MAX_REDUCTION_DB]`。齒音側鏈本身低於
    `_DEESS_SC_ABS_FLOOR_DB` 時直接回 0（純氣音/底噪不壓）。

    刻意設計成「同一個 amount、不同素材壓不同量」，也刻意讓**大聲的母音壓不到**
    （早期用 STFT 能量比值時的毛病：會咬到比較大聲的段落而不是真的齒音）。

    2026-11-03 使用者要求「50 的時候大概壓 -4 即可，最高到 -10」，用範例人聲（預設效果器鏈、De-Esser 前面有
    刪減EQ＋1176）重新校準：齒音（emphasis > -8 的事件）的峰值 emphasis 中位數 -2.4、最大 +0.1，母音主體
    約 -21。以前 50 時齒音中位數壓 6.4dB、最大 7.5dB；現在：
      * amount=0.5（threshold=-12.5dB、slope=0.40）：齒音中位數 ~4.0dB、最兇的 ~5dB
      * amount=1.0（threshold=-16dB、slope=0.66）：齒音中位數 ~9dB、最兇的到上限 10dB；母音主體（< -16）照樣不壓
      * amount=0.0（threshold=-9dB、slope=0.14）：最兇的齒音也只有 ~1dB（幾乎不動）
    參考（amount=0.5）：大聲母音 emphasis≈-35 → 0dB｜一般「s」≈-13 → 0dB｜偏刺耳≈-8 → 1.8dB｜很刺耳≈-3 → 3.8dB
    """
    if sc_level_db < _DEESS_SC_ABS_FLOOR_DB:
        return 0.0
    amount = min(1.0, max(0.0, amount))
    threshold_db = -9.0 - 7.0 * amount    # amount 0 → -9（只抓很兇的），1 → -16（母音主體約 -21，不會被抓）
    slope = 0.14 + 0.52 * amount           # amount 0 → 0.14，0.5 → 0.40，1 → 0.66
    over = emphasis_db - threshold_db
    if over <= 0.0:
        return 0.0
    return min(_DEESS_MAX_REDUCTION_DB, over * slope)


class DeEsser:
    """單一音軌用的 De-Esser 處理器，內部保存側鏈濾波器／RMS 包絡／衰減包絡／4x
    oversample 濾波器狀態，供逐 block 即時處理延續（跟 `SurgicalEQ` 保存 `zi`、
    `Compressor1176` 保存 envelope 是同樣的設計動機：每個 block 不從零狀態重算，
    銜接才不會有 click）。"""

    def __init__(self, sample_rate: int, params: DeEsserParams | None = None) -> None:
        self.sample_rate = sample_rate
        self._params = params or DeEsserParams()

        # 偵測用側鏈帶通（涵蓋男女聲齒音頻段）＋ RMS 一階遞迴平滑係數
        sc_hi = min(_DEESS_SC_BAND_HZ[1], sample_rate * 0.45)
        self._sc_sos = butter(
            4, [_DEESS_SC_BAND_HZ[0], sc_hi], btype="band", fs=sample_rate, output="sos"
        ).astype(np.float64)
        self._env_a = math.exp(-1.0 / (max(_DEESS_ENV_MS, 0.1) / 1000.0 * sample_rate))

        os_rate = sample_rate * _DEESS_OVERSAMPLE
        # 抗鏡像／抗混疊低通：截止在「原始奈奎斯特的 0.9 倍」，設計在 oversample
        # 後的取樣率上。升取樣（zero-stuff→這個LP）跟降取樣（這個LP→抽取）共用
        # 同一組係數；分別保留各自的 zi 狀態。
        cutoff = 0.5 * sample_rate * 0.90
        self._os_lp_sos = butter(8, cutoff, btype="low", fs=os_rate, output="sos").astype(np.float64)

        # 分離頻段模式的 Linkwitz-Riley 4階 crossover（= 2階 Butterworth 串兩次）：
        # `_lp_sos` + `_hp_sos` 的振幅和完全平坦（allpass），兩段相位對齊，各自是
        # 乾淨的 24dB/oct 濾波器。設計在 oversample 後的取樣率上。
        lp2 = butter(2, _DEESS_SPLIT_CROSSOVER_HZ, btype="low", fs=os_rate, output="sos")
        hp2 = butter(2, _DEESS_SPLIT_CROSSOVER_HZ, btype="high", fs=os_rate, output="sos")
        self._lp_sos = np.concatenate([lp2, lp2], axis=0).astype(np.float64)
        self._hp_sos = np.concatenate([hp2, hp2], axis=0).astype(np.float64)

        self._meter_blocks: deque[tuple[float, float]] = deque(maxlen=_DEESS_METER_HISTORY)
        self._reset_state()

    def _reset_state(self) -> None:
        self._env_db = 0.0             # 平滑後的目標衰減包絡(dB)，跨 block 延續
        self._zi_sc: np.ndarray | None = None     # 側鏈帶通 sosfilt 狀態
        self._zi_scenv: np.ndarray | None = None  # 齒音側鏈 RMS 一階遞迴狀態
        self._zi_fenv: np.ndarray | None = None   # 全頻帶 RMS 一階遞迴狀態
        self._zi_up: np.ndarray | None = None
        self._zi_lp: np.ndarray | None = None
        self._zi_hp: np.ndarray | None = None
        self._zi_down: np.ndarray | None = None
        self._last_reduction_db = 0.0
        self._last_output_level_db = _DEESS_LEVEL_FLOOR_DB
        # 每個 block 的 (衰減峰值, 輸出峰值) 排隊給 UI 的 meter 取走（見 `drain_meter_peaks()`）。
        # `deque.append`／`popleft` 在 CPython 是原子操作，callback 執行緒寫、UI 執行緒讀都
        # 不用上鎖；`maxlen` 讓 UI 長時間沒來取（例如面板沒在更新）時自動丟掉最舊的。
        self._meter_blocks.clear()
        # 純診斷用（開發者視窗 De-Esser 模式 / 調參手冊 §4）：最近一次 block 內偵測到的
        # 「齒音頻段相對電平」與齒音側鏈絕對電平的 peak，旁通／尚未處理過時是哨兵值。
        self._last_emphasis_db = DEESS_NA_DB
        self._last_sc_level_db = DEESS_NA_DB

    def set_params(self, params: DeEsserParams) -> None:
        self._params = params

    def reset(self) -> None:
        """全部狀態歸零（音軌重新載入時呼叫）。"""
        self._reset_state()

    def gain_reduction_db(self) -> float:
        """最近一次 `process()` 這個 block 內的最大瞬時衰減量(dB，正值＝壓了多少)，
        給UI的「衰減」錶輪詢用。這是偵測器實際算出來、也實際套用到（分離頻段模式下
        是套到高頻）的 gain reduction，不是假動畫。旁通或還沒處理過時是 0。"""
        return self._last_reduction_db

    def output_level_db(self) -> float:
        """最近一次 `process()` 輸出這個 block 的峰值電平(dBFS)，給UI的「音量」錶
        輪詢用（De-Esser 之後、音量推桿之前的人聲輸出電平）。旁通時量測的是原始
        輸入電平（旁通＝原樣通過，兩者相同）。"""
        return self._last_output_level_db

    def drain_meter_peaks(self) -> tuple[float, float] | None:
        """給UI的 meter 用：取走「自上次呼叫以來」所有 block 的 `(最大衰減量 dB, 最大輸出
        電平 dBFS)`；這段期間一個 block 都沒處理過（輪詢比 callback 還快、或軌道靜音／在
        範圍外沒進 `process()`）回傳 None。

        跟 `gain_reduction_db()`／`output_level_db()` 的差別：那兩個只給「最後一個 block」，
        UI 兩次輪詢之間跑了好幾個 block（60ms 輪詢 ≈ 2~3 個 512 block），中間的衰減峰值會
        被後面的 block 蓋掉，短促的齒音（「ㄘ」「ㄑ」）甚至整個漏掉；這裡把中間每個 block
        都留下來取最大值，meter 才不會晚一拍才反應、或根本沒反應。"""
        blocks = self._meter_blocks
        reduction = level = None
        while True:
            try:
                r, lv = blocks.popleft()
            except IndexError:
                break
            reduction = r if reduction is None else max(reduction, r)
            level = lv if level is None else max(level, lv)
        return None if reduction is None else (reduction, level)

    def emphasis_db(self) -> float:
        """純診斷用：最近一次 `process()` 這個 block 內偵測到的最大「齒音頻段相對
        電平」`emphasis_db`（＝齒音側鏈 dB − 全頻帶 dB，只反映頻譜形狀、跟音量無關）。
        調參時看這個數字判斷偵測器有沒有真的抓到齒音（見 `DEESSER_TUNING.md` §4）。
        旁通或還沒處理過時回傳哨兵值 `DEESS_NA_DB`。"""
        return self._last_emphasis_db

    def sc_level_db(self) -> float:
        """純診斷用：最近一次 `process()` 這個 block 內齒音側鏈的最大絕對電平(dB)。
        低於 `_DEESS_SC_ABS_FLOOR_DB` 時偵測不觸發（純氣音/底噪不壓）。旁通或還沒
        處理過時回傳哨兵值 `DEESS_NA_DB`。"""
        return self._last_sc_level_db

    def process(self, block: np.ndarray) -> np.ndarray:
        """block: shape (frames, channels)。`enabled=False`（旁通）時原樣通過
        （bit-transparent），只更新輸出電平量測。"""
        params = self._params
        if block.size == 0:
            return block

        x = block.astype(np.float64)

        if not params.enabled:
            peak = float(np.abs(x).max()) if x.size else 0.0
            self._last_output_level_db = (
                20.0 * math.log10(peak) if peak > 1e-9 else _DEESS_LEVEL_FLOOR_DB
            )
            self._last_reduction_db = 0.0
            self._last_emphasis_db = DEESS_NA_DB  # 旁通時偵測未運作
            self._last_sc_level_db = DEESS_NA_DB
            self._meter_blocks.append((0.0, self._last_output_level_db))
            return block

        frames = x.shape[0]
        channels = x.shape[1]
        mono = x.mean(axis=1)
        amount = min(1.0, max(0.0, float(params.amount)))

        # ── 1. 側鏈偵測：逐 sample 算「齒音頻段相對電平」emphasis_db ──
        # 齒音側鏈帶通 → 平滑 RMS（一階遞迴，lfilter 向量化、zi 跨 block 延續）
        if self._zi_sc is None:
            self._zi_sc = np.zeros((self._sc_sos.shape[0], 2))
        sc, self._zi_sc = sosfilt(self._sc_sos, mono, zi=self._zi_sc)

        a = self._env_a
        b_env, a_env = [1.0 - a], [1.0, -a]
        if self._zi_scenv is None:
            self._zi_scenv = np.zeros(1)
            self._zi_fenv = np.zeros(1)
        sc_sq, self._zi_scenv = lfilter(b_env, a_env, sc ** 2, zi=self._zi_scenv)
        full_sq, self._zi_fenv = lfilter(b_env, a_env, mono ** 2, zi=self._zi_fenv)
        sc_db = 10.0 * np.log10(np.maximum(sc_sq, 1e-20))
        full_db = 10.0 * np.log10(np.maximum(full_sq, 1e-14))
        emphasis_db = sc_db - full_db  # 只反映頻譜形狀，跟訊號大小無關
        if frames:
            self._last_emphasis_db = float(emphasis_db.max())  # 診斷用：block 內 peak
            self._last_sc_level_db = float(sc_db.max())

        # ── 2. 逐 sample 目標衰減 → 快 attack／慢 release 平滑成增益包絡 ──
        emph = emphasis_db.tolist()
        scl = sc_db.tolist()
        atk = _time_coeff(_DEESS_ATTACK_MS, self.sample_rate)
        rel = _time_coeff(_DEESS_RELEASE_MS, self.sample_rate)
        gain_db = np.empty(frames)
        env = self._env_db
        for i in range(frames):
            tgt = _deess_target_reduction_db(emph[i], scl[i], amount)
            c = atk if tgt > env else rel
            env = c * env + (1.0 - c) * tgt
            gain_db[i] = env
        self._env_db = env
        self._last_reduction_db = float(gain_db.max()) if frames else 0.0
        gain_lin = np.power(10.0, -gain_db / 20.0)                # 逐 sample 線性增益 (<=1)

        # ── 3. 4x oversample 後套用時變增益，再降回原取樣率 ──
        os_n = frames * _DEESS_OVERSAMPLE
        up = np.zeros((os_n, channels), dtype=np.float64)
        up[:: _DEESS_OVERSAMPLE] = x
        up *= _DEESS_OVERSAMPLE  # 補回 zero-stuffing 的能量損失
        if self._zi_up is None or self._zi_up.shape[-1] != channels:
            self._zi_up = np.zeros((self._os_lp_sos.shape[0], 2, channels))
        up, self._zi_up = sosfilt(self._os_lp_sos, up, axis=0, zi=self._zi_up)

        gain_os = np.repeat(gain_lin, _DEESS_OVERSAMPLE)[:, None]  # (os_n, 1)，broadcast 到各聲道

        if params.mode == "wide":
            y_os = up * gain_os
        else:  # split：LR4 crossover 拆頻段，只對高頻套用增益，低頻不動
            if self._zi_lp is None or self._zi_lp.shape[-1] != channels:
                self._zi_lp = np.zeros((self._lp_sos.shape[0], 2, channels))
            if self._zi_hp is None or self._zi_hp.shape[-1] != channels:
                self._zi_hp = np.zeros((self._hp_sos.shape[0], 2, channels))
            low, self._zi_lp = sosfilt(self._lp_sos, up, axis=0, zi=self._zi_lp)
            high, self._zi_hp = sosfilt(self._hp_sos, up, axis=0, zi=self._zi_hp)
            y_os = low + gain_os * high

        if self._zi_down is None or self._zi_down.shape[-1] != channels:
            self._zi_down = np.zeros((self._os_lp_sos.shape[0], 2, channels))
        y_os, self._zi_down = sosfilt(self._os_lp_sos, y_os, axis=0, zi=self._zi_down)
        y = y_os[:: _DEESS_OVERSAMPLE]

        peak = float(np.abs(y).max()) if y.size else 0.0
        self._last_output_level_db = (
            20.0 * math.log10(peak) if peak > 1e-9 else _DEESS_LEVEL_FLOOR_DB
        )
        self._meter_blocks.append((self._last_reduction_db, self._last_output_level_db))
        return y.astype(np.float32, copy=False)


# ═══════════════════════════════════════════════════════════════════════
# 修飾EQ（Modify EQ／調味 EQ，混音流程5，只套用在人聲軌）
# ═══════════════════════════════════════════════════════════════════════
#
# 跟「刪減EQ」（流程1）是兩種不同用途的等化器：刪減EQ 拿來「修掉頻率上的問題點」
# （低頻噪音、鼻音、箱音…），修飾EQ 拿來「調音色／調味」——加一點厚度、多一點
# 空氣感、提一點穿透力之類。所以它頻段更多（7 段）、涵蓋整個可聽範圍，每一段都
# 可增可減（對稱 ±12dB——2026-10-27 從 ±6 放寬，跟刪減EQ 的 Mud/Nasal/Attack 一致），不像刪減EQ 的
# High-pass 只能砍。
#
# 7 個頻段（頭尾用 shelf、中間 5 段用 peaking bell，跟使用者確認過）。2026-12-07 使用者：「把修飾EQ 節點挪進各段，
# 名稱也改成色塊文字」→ 名稱、建議範圍＝引導教學模式的七段色塊（mix_workspace 的 `_MODIFY_ZONES` 直接從這張表產生），
# 預設位置在各段裡面：
#   1. 厚度        100~200Hz      low-shelf   預設 140（以前叫「胸腔共鳴」80~120，預設 100）
#   2. 飽滿度      200~300Hz      peaking     預設 250（以前「貼耳感/濁度」，同一段，沒動）
#   3. 溫暖感      300~500Hz      peaking     預設 400（以前「鼻音/盒子感」400~600，預設 500）
#   4. 中頻清晰度  1k~3kHz        peaking     預設 1700（以前「用力感」750~1200，預設 975）
#   5. 穿透力      3k~5kHz        peaking     預設 4000（以前「咬字清晰度/穿透力」2k~4k，預設 3000）
#   6. 明亮度      5k~10kHz       peaking     預設 6500（以前「明亮感/齒音」5k~8k，沒動）
#   7. 空氣感      10kHz 以上     high-shelf  預設 13000（以前「空氣感/開放感」10k~16k，沒動）
# 500~1000Hz 使用者沒列，沒有節點預設在那裡（節點照樣可以拖過去）。slug、存檔欄位沒變：舊專案照開、存的頻率照舊。
#
# DSP 結構跟 `SurgicalEQ` 一樣：固定 7 段 biquad（每段 1 個 SOS section），用 RBJ
# Audio-EQ-Cookbook 公式手刻係數（peaking 沿用 `_peaking_section()`，shelf 用
# 新增的 `_lowshelf_section()`/`_highshelf_section()`），全部串成 SOS 用 `sosfilt`
# 處理並保留 `zi` 逐 block 延續，換參數只換係數不重配 zi。gain_db=0 時三種公式都
# 收斂成 identity（直通），沒在用的頻段不會有多餘暫態。
#
# 訊號鏈順序（使用者指定）：刪減EQ → 壓縮 → 去齒音 → **修飾EQ** → 音量推桿。
# 放在最後，是因為修飾是「問題都處理完之後、對整體音色的最後調味」。

MODIFY_EQ_GAIN_RANGE_DB = (-12.0, 12.0)  # 對稱增益範圍（可增可減），7 段都適用（2026-10-27 從 ±6 放寬）
MODIFY_EQ_Q_RANGE = (0.3, 5.0)          # peaking 的頻寬 / shelf 的轉角斜率
MODIFY_EQ_DEFAULT_Q = 1.0

# (slug, 中文頻段名, 濾波器類型, (建議範圍下限, 上限)Hz, 預設頻率Hz)
# slug 同時是 `ModifyEQParams` 的欄位前綴（`{slug}_hz`/`{slug}_gain_db`/`{slug}_q`）。名稱＋建議範圍＝引導教學模式
# 曲線上的色塊（上限 20000＝「10kHz 以上」，色塊畫到圖的最右邊）；AI 建議的控制清單也用這裡的名稱和範圍。
MODIFY_EQ_BANDS = (
    ("chest", "厚度", "lowshelf", (100.0, 200.0), 140.0),
    ("proximity", "飽滿度", "peaking", (200.0, 300.0), 250.0),
    ("boxy", "溫暖感", "peaking", (300.0, 500.0), 400.0),
    ("effort", "中頻清晰度", "peaking", (1000.0, 3000.0), 1700.0),
    ("presence", "穿透力", "peaking", (3000.0, 5000.0), 4000.0),
    ("brightness", "明亮度", "peaking", (5000.0, 10000.0), 6500.0),
    ("air", "空氣感", "highshelf", (10000.0, 20000.0), 13000.0),
)

_MODIFY_BAND_SLUGS = tuple(b[0] for b in MODIFY_EQ_BANDS)
_MODIFY_BAND_KINDS = {b[0]: b[2] for b in MODIFY_EQ_BANDS}
_N_MODIFY_SECTIONS = len(MODIFY_EQ_BANDS)


@dataclass
class ModifyEQParams:
    """修飾EQ 的參數：7 個頻段各有頻率(Hz)／增益(dB，0=無效果)／Q，欄位名前綴對應
    `MODIFY_EQ_BANDS` 的 slug。全部增益預設 0（＝直通）——跟刪減EQ 一樣「載入就掛
    在訊號鏈上、但參數中性時聽起來等於沒掛」。`enabled=False`＝旁通（統一開關）。"""

    chest_hz: float = 140.0      # 預設＝`MODIFY_EQ_BANDS` 的預設頻率（modify_eq_dsp_test 檢查兩邊一樣）
    chest_gain_db: float = 0.0
    chest_q: float = MODIFY_EQ_DEFAULT_Q
    proximity_hz: float = 250.0
    proximity_gain_db: float = 0.0
    proximity_q: float = MODIFY_EQ_DEFAULT_Q
    boxy_hz: float = 400.0
    boxy_gain_db: float = 0.0
    boxy_q: float = MODIFY_EQ_DEFAULT_Q
    effort_hz: float = 1700.0
    effort_gain_db: float = 0.0
    effort_q: float = MODIFY_EQ_DEFAULT_Q
    presence_hz: float = 4000.0
    presence_gain_db: float = 0.0
    presence_q: float = MODIFY_EQ_DEFAULT_Q
    brightness_hz: float = 6500.0
    brightness_gain_db: float = 0.0
    brightness_q: float = MODIFY_EQ_DEFAULT_Q
    air_hz: float = 13000.0
    air_gain_db: float = 0.0
    air_q: float = MODIFY_EQ_DEFAULT_Q
    enabled: bool = True  # 放最後，不打亂既有欄位的位置順序


def is_modify_eq_bypassed(params: ModifyEQParams) -> bool:
    """開關關掉（旁通），或 7 段增益全都是 0（＝參數中性、聽起來等於沒掛），給 UI 判斷
    「使用中」（右上角分頁外框）用。跟刪減EQ 的 `is_bypassed()` 同一種判斷方式。"""
    if not params.enabled:
        return True
    return all(getattr(params, f"{slug}_gain_db") == 0 for slug in _MODIFY_BAND_SLUGS)


def _lowshelf_section(freq_hz: float, gain_db: float, q: float, sample_rate: int) -> np.ndarray:
    """RBJ Audio-EQ-Cookbook 的 low-shelf。gain_db=0 → A=1 → 收斂成 identity（直通）。"""
    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * np.pi * _safe_freq(freq_hz, sample_rate) / sample_rate
    cos_w0 = np.cos(w0)
    alpha = np.sin(w0) / (2.0 * q)
    two_sqrt_a_alpha = 2.0 * np.sqrt(a) * alpha

    b0 = a * ((a + 1.0) - (a - 1.0) * cos_w0 + two_sqrt_a_alpha)
    b1 = 2.0 * a * ((a - 1.0) - (a + 1.0) * cos_w0)
    b2 = a * ((a + 1.0) - (a - 1.0) * cos_w0 - two_sqrt_a_alpha)
    a0 = (a + 1.0) + (a - 1.0) * cos_w0 + two_sqrt_a_alpha
    a1 = -2.0 * ((a - 1.0) + (a + 1.0) * cos_w0)
    a2 = (a + 1.0) + (a - 1.0) * cos_w0 - two_sqrt_a_alpha
    return np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]], dtype=np.float64)


def _highshelf_section(freq_hz: float, gain_db: float, q: float, sample_rate: int) -> np.ndarray:
    """RBJ Audio-EQ-Cookbook 的 high-shelf。gain_db=0 → A=1 → 收斂成 identity（直通）。"""
    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * np.pi * _safe_freq(freq_hz, sample_rate) / sample_rate
    cos_w0 = np.cos(w0)
    alpha = np.sin(w0) / (2.0 * q)
    two_sqrt_a_alpha = 2.0 * np.sqrt(a) * alpha

    b0 = a * ((a + 1.0) + (a - 1.0) * cos_w0 + two_sqrt_a_alpha)
    b1 = -2.0 * a * ((a - 1.0) + (a + 1.0) * cos_w0)
    b2 = a * ((a + 1.0) + (a - 1.0) * cos_w0 - two_sqrt_a_alpha)
    a0 = (a + 1.0) - (a - 1.0) * cos_w0 + two_sqrt_a_alpha
    a1 = 2.0 * ((a - 1.0) - (a + 1.0) * cos_w0)
    a2 = (a + 1.0) - (a - 1.0) * cos_w0 - two_sqrt_a_alpha
    return np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]], dtype=np.float64)


def _modify_section(
    slug: str, freq_hz: float, gain_db: float, q: float, sample_rate: int
) -> np.ndarray:
    # 防禦性夾住：air 頻段上限 16kHz 在一般取樣率下沒問題，但取樣率偏低時要避免
    # w0 逼近/超過 π 讓 biquad 公式失真。
    freq_hz = min(max(freq_hz, 10.0), sample_rate * 0.49)
    kind = _MODIFY_BAND_KINDS[slug]
    if kind == "lowshelf":
        return _lowshelf_section(freq_hz, gain_db, q, sample_rate)
    if kind == "highshelf":
        return _highshelf_section(freq_hz, gain_db, q, sample_rate)
    return _peaking_section(freq_hz, gain_db, q, sample_rate)


def _build_modify_sos(params: ModifyEQParams, sample_rate: int) -> np.ndarray:
    sections = [
        _modify_section(
            slug,
            getattr(params, f"{slug}_hz"),
            getattr(params, f"{slug}_gain_db"),
            getattr(params, f"{slug}_q"),
            sample_rate,
        )
        for slug in _MODIFY_BAND_SLUGS
    ]
    return np.concatenate(sections, axis=0)


def modify_frequency_response_db(
    params: ModifyEQParams, sample_rate: int, freqs_hz: np.ndarray
) -> np.ndarray:
    """7 段合成後的頻率響應（dB），給修飾EQ 曲線圖（`_ModifyEQCurveView`）畫圖用，
    也可以拿來寫驗證腳本（跟 `sosfreqz` 直接比對）。跟 `frequency_response_db()`
    同一套邏輯，只是換成修飾EQ 的 SOS。"""
    sos = _build_modify_sos(params, sample_rate)
    freqs_hz = np.atleast_1d(np.asarray(freqs_hz, dtype=np.float64))
    w = 2.0 * np.pi * freqs_hz / sample_rate
    _, h = sosfreqz(sos, worN=w)
    return 20.0 * np.log10(np.maximum(np.abs(h), 1e-9))


class ModifyEQ:
    """單一音軌用的修飾EQ 處理器，內部保存濾波器狀態(zi)供逐 block 即時處理延續。

    執行緒安全模型跟 `SurgicalEQ` 完全一致：`set_params()` 只是把 `self._sos` 換成
    新的 numpy array（單一參照的原子寫入，UI 執行緒呼叫安全）；`self._zi` 只由
    audio callback 執行緒經 `process()` 讀寫，不用額外上鎖。
    """

    def __init__(self, sample_rate: int, params: ModifyEQParams | None = None) -> None:
        self.sample_rate = sample_rate
        self._params = params or ModifyEQParams()
        self._sos = _build_modify_sos(self._params, sample_rate)
        self._zi: np.ndarray | None = None  # 延遲配置，第一次 process() 才知道聲道數
        self._was_enabled = self._params.enabled  # 上一個 block 的開關狀態（切換時交叉淡化）

    def set_params(self, params: ModifyEQParams) -> None:
        """重算 7 段濾波器係數，保留既有的 `zi`（濾波器記憶延續），只換係數。"""
        self._params = params
        self._sos = _build_modify_sos(params, self.sample_rate)

    def reset(self) -> None:
        """濾波器狀態歸零（音軌重新載入時呼叫）。"""
        self._zi = None

    def process(self, block: np.ndarray) -> np.ndarray:
        """block: shape (frames, channels)。逐聲道跑 sosfilt，狀態延續到下一次呼叫。
        旁通時輸出原封不動的輸入（濾波器照樣在背景跑），切換那個 block 交叉淡化，
        跟 `SurgicalEQ.process()` 一樣。"""
        if block.size == 0:
            return block
        if self._zi is None or self._zi.shape[-1] != block.shape[1]:
            self._zi = np.zeros((_N_MODIFY_SECTIONS, 2, block.shape[1]), dtype=np.float64)
        out, self._zi = sosfilt(self._sos, block, axis=0, zi=self._zi)
        now_on = self._params.enabled
        was_on, self._was_enabled = self._was_enabled, now_on
        return _bypass_crossfade(block, out, was_on, now_on)


# ═══════════════════════════════════════════════════════════════════════
# LA-2A 風格光學（opto）壓縮器（混音流程6，只套用在人聲軌，訊號鏈最後一段效果器）
# ═══════════════════════════════════════════════════════════════════════
#
# 使用者指定接在「修飾EQ（流程5）」之後：
#   刪減EQ → 1176壓縮 → 去齒音 → 修飾EQ → **LA-2A** → 音量推桿
# 定位是整條人聲鏈調味完之後、送進推桿之前的「整體 leveling / 黏合」，跟前面
# 那顆 1176（流程2）串接使用是經典人聲手法：1176 抓快速峰值、LA-2A 做慢速柔和
# 的整體壓平。
#
# ── 跟 1176 的個性差異 ────────────────────────────────────────────
# 真實 Teletronix/UA LA-2A 是光學壓縮器：偵測訊號驅動一個電致發光板(T4)，光量
# 變化讓旁邊的光敏電阻改變阻值 → 改變增益。這個光耦元件本身「慢而柔」，跟 1176
# 的 FET「快而狠」相反：
#   * 只有兩顆大旋鈕：**Gain**（純輸出 makeup）＋ **Peak Reduction**（把訊號推過
#     偵測門檻，推得越多壓越多），沒有獨立 threshold / ratio / attack / release。
#   * **Compress / Limit 切換**：Compress ≈ 3:1 柔和膝點；Limit 比例更陡、膝點更窄。
#   * Attack 固定 ~10ms（對 opto 來說算快，對 FET 來說很慢）。
#   * Release 是**雙段、program-dependent**：訊號一掉，前段回復快（~60ms 回掉大
#     部分增益），剩下的尾巴回復很慢（0.6~6 秒），而且「壓得越久 → 尾巴拖得越
#     長」（光敏電阻的記憶效應）。這是 LA-2A 標誌性的「呼吸感」。
#
# ── 這裡怎麼做（行為模擬，不是電路級） ────────────────────────────
# 偵測器：對「每 sample 跨聲道峰值」做一個 ~3ms 的一階平滑當偵測電平（避免 zipper
# noise），再用標準 quadratic soft-knee（沿用 `_gain_reduction_db()`，跟 1176 同
# 一個 helper）算出「這個瞬間的目標增益衰減(dB)」。Peak Reduction 旋鈕把偵測門檻
# 從 `_LA2A_THRESHOLD_AT_ZERO_DB` 線性拉低到 `_LA2A_THRESHOLD_AT_FULL_DB`。opto
# 元件只有一路控制訊號，所以是「跨聲道偵測、所有聲道套同一個增益」。
#
# 光耦 ballistics 掛在「增益衰減包絡」上（不是偵測電平上），逐 sample 迴圈（非線性
# 遞迴，跟 `Compressor1176`／`DeEsser` 一樣沒辦法用向量化 filter 一次做完）：
#   * 目標 > 目前：用固定 `_LA2A_ATTACK_MS`(~10ms) 往上追。
#   * 目標 < 目前（release）：release 時間常數**隨當下還剩多少衰減量而變**──還剩
#     很多(> `_LA2A_GR_KNEE_DB`) → 用快段(~60ms)；快回完了、只剩一點點 → 時間
#     常數拉長到「慢段」。慢段本身的長度又受一個 program memory 狀態（`mem` 0~1，
#     壓得久就往 1 充、沒在壓就慢慢放）調變：
#       `slow_ms = _LA2A_SLOW_RELEASE_MS_MIN + mem*(MAX-MIN)`
#     兩件事疊起來＝「快→慢兩段」＋「壓得越久尾巴越長」。
#
# 輸出：套上 makeup gain 之後過一個很輕的 `tanh` 軟飽和（`_LA2A_TUBE_DRIVE`），
# 模擬 LA-2A 輸出級真空管的溫暖感＋峰值圓滑化。用 `tanh(x*d)/d`（不做 `tanh(d)`
# 正規化）→ 小訊號是單位增益（不改低電平音量），只有逼近/超過 0dBFS 才明顯作用。
# **簡化的行為 flavor，不是真空管電路模擬。**
#
# 執行緒安全模型跟 `Compressor1176` 一致：`set_params()` 只換 `self._params` 參照
# （原子寫入，UI 執行緒安全）；detector / envelope / memory 狀態只有 audio
# callback 執行緒經 `process()` 讀寫；UI 執行緒只讀 `gain_reduction_db()`／
# `output_level_db()` 這兩個單一 float 屬性（CPython GIL 保證不是 torn read），
# 不用額外上鎖。

LA2A_PEAK_REDUCTION_RANGE = (0.0, 1.0)   # 內部 0~1，UI 顯示 0~100（跟 DeEsser amount 同慣例）
LA2A_GAIN_RANGE_DB = (-12.0, 12.0)       # 純 makeup；訊號鏈最後一段、緊接推桿，用對稱範圍
LA2A_MODES = ("compress", "limit")
DEFAULT_LA2A_PEAK_REDUCTION = 0.60       # 載入即生效：預設做明顯的 opto leveling（門檻 ~-26dBFS）
DEFAULT_LA2A_GAIN_DB = 0.0
DEFAULT_LA2A_MODE = "compress"

_LA2A_THRESHOLD_AT_ZERO_DB = -6.0        # Peak Reduction=0：門檻高，幾乎不壓
_LA2A_THRESHOLD_AT_FULL_DB = -40.0       # Peak Reduction=100：門檻很低，整體壓平
_LA2A_COMPRESS_RATIO = 3.0
_LA2A_COMPRESS_KNEE_DB = 10.0            # Compress：寬柔膝點（LA-2A 招牌的柔和感）
_LA2A_LIMIT_RATIO = 12.0
# 給 AI 混音建議說明 Peak Reduction 怎麼換算成壓縮量（`ui.ai_advisor`，2026-10-30）
LA2A_THRESHOLD_RANGE_DB = (_LA2A_THRESHOLD_AT_ZERO_DB, _LA2A_THRESHOLD_AT_FULL_DB)
LA2A_COMPRESS_RATIO = _LA2A_COMPRESS_RATIO
LA2A_COMPRESS_KNEE_DB = _LA2A_COMPRESS_KNEE_DB


def la2a_peak_reduction_for(detector_db: float, target_gr_db: float = 1.0) -> float:
    """偵測電平（`LA2A.input_level_db()`）是 `detector_db` 的地方，要壓到 `target_gr_db` 時 Peak Reduction（0~1）
    要轉到多少（Compress 模式：ratio 3、soft knee 10 dB，照 `_gain_reduction_db()` 反推門檻；門檻＝
    `_LA2A_THRESHOLD_AT_ZERO_DB` 線性降到 `_LA2A_THRESHOLD_AT_FULL_DB`）。可能 < 0（轉到 0 也壓得到）或 > 1。
    範例人聲（大聲的地方偵測電平約 -23.6 dBFS）：算出壓 1 dB 要約 53、壓 3 dB 約 65；實際量到 45 → 大聲的地方 0.4 dB、
    60 → 平均 1.6／大聲的地方 2.6 dB、30 以下完全不壓（2026-10-30）。"""
    slope = 1.0 - 1.0 / _LA2A_COMPRESS_RATIO
    knee, half = _LA2A_COMPRESS_KNEE_DB, _LA2A_COMPRESS_KNEE_DB / 2.0
    target = max(target_gr_db, 1e-3)
    if target <= slope * half:  # 還在 knee 裡：slope*(d+half)^2/(2*knee) = target
        delta = math.sqrt(2.0 * knee * target / slope) - half
    else:
        delta = target / slope
    threshold = detector_db - delta
    return (_LA2A_THRESHOLD_AT_ZERO_DB - threshold) / (_LA2A_THRESHOLD_AT_ZERO_DB - _LA2A_THRESHOLD_AT_FULL_DB)
_LA2A_LIMIT_KNEE_DB = 3.0                # Limit：窄膝點、比例陡
_LA2A_MAX_GR_DB = 32.0                   # 安全上限
_LA2A_DETECT_SMOOTH_MS = 3.0            # 偵測電平的一階平滑（去 zipper noise）
_LA2A_ATTACK_MS = 10.0                   # opto attack（固定，不開放 UI）
_LA2A_FAST_RELEASE_MS = 60.0            # release 快段
_LA2A_SLOW_RELEASE_MS_MIN = 600.0       # release 慢段（program memory 空）
_LA2A_SLOW_RELEASE_MS_MAX = 6000.0      # release 慢段（program memory 滿：壓得越久越慢）
_LA2A_GR_KNEE_DB = 6.0                  # 還剩 > 這個衰減量 → release 走快段
_LA2A_MEM_RISE_MS = 800.0              # program memory 充電時間常數（正在壓時）
_LA2A_MEM_FALL_MS = 3000.0             # program memory 放電時間常數（沒在壓時）
_LA2A_MEM_ACTIVE_GR_DB = 1.0          # 衰減量 > 這個值才算「正在壓」、memory 才充電
_LA2A_TUBE_DRIVE = 0.6                 # 輸出級 tanh 軟飽和驅動量（小訊號＝單位增益）
_LA2A_LEVEL_FLOOR_DB = -90.0


@dataclass
class LA2AParams:
    """LA-2A 風格光學壓縮器參數（道地 2 旋鈕 + Compress/Limit）。

    `enabled` 是電源開關（旁通），跟 `Compressor1176Params.enabled` 一樣**預設
    開啟**、載入音軌就套用預設的溫和 leveling。`peak_reduction` 0.0~1.0（UI 顯示
    0~100，是「把訊號推過偵測門檻」的壓縮量控制、**不是** threshold、**不是**
    固定 dB 衰減量）。`gain_db` 是純輸出 makeup。`mode` = `"compress"`（柔和
    ~3:1，預設）／`"limit"`（比例更陡）。"""

    enabled: bool = True
    peak_reduction: float = DEFAULT_LA2A_PEAK_REDUCTION
    gain_db: float = DEFAULT_LA2A_GAIN_DB
    mode: str = DEFAULT_LA2A_MODE


def is_la2a_bypassed(params: LA2AParams) -> bool:
    """給 UI 判斷插件是不是「使用中」（右上角分頁外框）用：純粹看電源開關。跟 `Compressor1176`／
    `DeEsser` 一樣，LA-2A 沒有「參數中性＝沒有效果」的狀態（peak_reduction 再小，
    只要訊號夠大一樣會壓一點），所以用明確的 `enabled` 判斷。"""
    return not params.enabled


class LA2A:
    """單一音軌用的 LA-2A 風格光學壓縮器處理器，內部保存偵測電平／增益衰減包絡／
    program memory 狀態供逐 block 即時處理延續（跟 `Compressor1176` 保存 envelope
    是同樣的設計動機：每個 block 不從零狀態重算，銜接才不會有 click）。"""

    def __init__(self, sample_rate: int, params: LA2AParams | None = None) -> None:
        self.sample_rate = sample_rate
        self._params = params or LA2AParams()
        self._reset_state()

    def _reset_state(self) -> None:
        self._det = 0.0            # 平滑後的偵測電平（線性）
        self._gr_db = 0.0          # 目前增益衰減（dB，>=0）
        self._mem = 0.0            # program memory 0~1（壓得越久越接近 1）
        self._last_gr_db = 0.0
        self._last_output_db = _LA2A_LEVEL_FLOOR_DB
        self._last_input_db = _LA2A_LEVEL_FLOOR_DB

    def set_params(self, params: LA2AParams) -> None:
        self._params = params

    def reset(self) -> None:
        """全部狀態歸零（音軌重新載入時呼叫，避免用到舊音訊殘留的包絡/記憶）。"""
        self._reset_state()

    def gain_reduction_db(self) -> float:
        """最近一次 `process()` 這個 block 內的最大瞬時增益衰減量(dB，正值＝壓了
        多少)，給 UI 的「增益衰減」錶輪詢用。旁通或還沒處理過時是 0。"""
        return self._last_gr_db

    def output_level_db(self) -> float:
        """最近一次 `process()` 輸出這個 block 的峰值電平(dBFS)，給 UI 的「輸出
        電平」錶輪詢用（LA-2A 之後、音量推桿之前）。旁通時量的是原始輸入電平。"""
        return self._last_output_db

    def input_level_db(self) -> float:
        """最近一次 `process()` 這個 block 偵測電平（跨聲道峰值、3ms 平滑——就是拿去跟門檻比的那個）的最大值
        (dBFS)。2026-10-30 混音分析用：算 Peak Reduction 要轉到多少才會壓到人聲大聲的地方（比樣本峰值低好幾 dB，
        用樣本峰值算會以為轉一點點就會壓）。旁通時也量。"""
        return self._last_input_db

    def process(self, block: np.ndarray) -> np.ndarray:
        """block: shape (frames, channels)。`enabled=False`（旁通）時原樣通過，
        只更新輸出電平量測。"""
        params = self._params
        if block.size == 0:
            return block

        if not params.enabled:
            peak = float(np.abs(block).max())
            self._last_output_db = (
                20.0 * math.log10(peak) if peak > _MIN_LINEAR else _LA2A_LEVEL_FLOOR_DB
            )
            # 偵測器照樣跑（向量化，跟下面逐 sample 的同一條遞迴），輸入電平才量得到、開回來時狀態也接得上
            c = _time_coeff(_LA2A_DETECT_SMOOTH_MS, self.sample_rate)
            det, _zf = lfilter([1.0 - c], [1.0, -c], np.abs(block).max(axis=1).astype(np.float64), zi=[c * self._det])
            self._det = float(det[-1])
            self._last_input_db = _level_db(float(det.max()), _LA2A_LEVEL_FLOOR_DB)
            self._last_gr_db = 0.0
            return block

        frames = block.shape[0]
        pr = min(1.0, max(0.0, float(params.peak_reduction)))
        threshold_db = _LA2A_THRESHOLD_AT_ZERO_DB + pr * (
            _LA2A_THRESHOLD_AT_FULL_DB - _LA2A_THRESHOLD_AT_ZERO_DB
        )
        if params.mode == "limit":
            ratio, knee_db = _LA2A_LIMIT_RATIO, _LA2A_LIMIT_KNEE_DB
        else:
            ratio, knee_db = _LA2A_COMPRESS_RATIO, _LA2A_COMPRESS_KNEE_DB

        makeup = _lin_from_db(params.gain_db)
        sr = self.sample_rate
        detect_coeff = _time_coeff(_LA2A_DETECT_SMOOTH_MS, sr)
        attack_coeff = _time_coeff(_LA2A_ATTACK_MS, sr)
        mem_rise = _time_coeff(_LA2A_MEM_RISE_MS, sr)
        mem_fall = _time_coeff(_LA2A_MEM_FALL_MS, sr)
        rel_span = _LA2A_SLOW_RELEASE_MS_MAX - _LA2A_SLOW_RELEASE_MS_MIN

        detector = np.abs(block).max(axis=1).astype(np.float64).tolist()
        out = block.astype(np.float64)

        det = self._det
        gr = self._gr_db
        mem = self._mem
        gains = [0.0] * frames
        max_gr = 0.0
        max_det = 0.0

        for i in range(frames):
            det = detect_coeff * det + (1.0 - detect_coeff) * detector[i]
            if det > max_det:
                max_det = det
            lvl_db = 20.0 * math.log10(det) if det > _MIN_LINEAR else _MIN_DB
            target = _gain_reduction_db(lvl_db, threshold_db, ratio, knee_db)
            if target > _LA2A_MAX_GR_DB:
                target = _LA2A_MAX_GR_DB

            if target > gr:
                gr = attack_coeff * gr + (1.0 - attack_coeff) * target
            else:
                # 雙段 program-dependent release：還剩越多衰減量 → 越靠近快段；
                # 快回完剩一點點 → 拉長到慢段，慢段長度再被 program memory 調變。
                frac = gr / _LA2A_GR_KNEE_DB
                if frac > 1.0:
                    frac = 1.0
                slow_ms = _LA2A_SLOW_RELEASE_MS_MIN + mem * rel_span
                rel_ms = slow_ms + (_LA2A_FAST_RELEASE_MS - slow_ms) * frac
                rel_coeff = math.exp(-1.0 / (rel_ms * 0.001 * sr))
                gr = rel_coeff * gr + (1.0 - rel_coeff) * target

            # program memory＝「側鏈被推得多久」：偵測到的目標衰減還在（輸入仍在
            # 驅動壓縮）就往 1 充，輸入一掉、target 歸零就往 0 放。gate 在 target
            # 而不是當下的 gr，release 尾巴的行為才乾淨可預測。
            if target > _LA2A_MEM_ACTIVE_GR_DB:
                mem = mem_rise * mem + (1.0 - mem_rise)  # 往 1 充電
            else:
                mem = mem_fall * mem  # 往 0 放電

            gains[i] = 10.0 ** (-gr / 20.0)
            if gr > max_gr:
                max_gr = gr

        self._det = det
        self._gr_db = gr
        self._mem = mem
        self._last_gr_db = max_gr
        self._last_input_db = _level_db(max_det, _LA2A_LEVEL_FLOOR_DB)

        out = out * np.asarray(gains, dtype=np.float64)[:, None] * makeup

        if _LA2A_TUBE_DRIVE > 0.0:
            out = np.tanh(out * _LA2A_TUBE_DRIVE) * (1.0 / _LA2A_TUBE_DRIVE)

        peak = float(np.abs(out).max())
        self._last_output_db = (
            20.0 * math.log10(peak) if peak > _MIN_LINEAR else _LA2A_LEVEL_FLOOR_DB
        )
        return out.astype(np.float32, copy=False)


# ═══════════════════════════════════════════════════════════════════════
# Reverb 混響（混音流程4）
# ═══════════════════════════════════════════════════════════════════════
#
# ── 運作模式：拉一條旁通軌道（send/return），處理過再混回人聲 ─────────────
# 使用者指定的模型，跟 DAW 裡「aux send → 殘響效果器 → return 回主軌」同一回事，
# **不是**把混響串在人聲訊號鏈裡面：
#
#   人聲（訊號鏈最後一段 LA-2A 之後） ──────────────────────────┐ 乾訊號原封不動
#        │                                                       ▼
#        └─ send（左右聲道合成 mono）→ Pre-delay → 混響（純濕訊號）→ ×混響量 ─→ (+) → 音量推桿
#
# 乾訊號完全不經過混響器，所以「混響量=0」＝ bit-transparent 的原訊號（濕訊號乘上
# 0、加回去不改一個 bit）。混響器本身只吐「純濕訊號」（沒有 dry/wet 比例的概念），
# 混回人聲的比例由「混響量」旋鈕決定（return level，放在混響器**之後**——旋鈕一轉
# 立刻聽到變化，包括已經在響的尾巴；若放在 send 端，長殘響要等舊尾巴衰減完才聽得出差別）。
#
# ── 給學員的介面只有三個控制（使用者指定）──────────────────────────────
#   * 空間類型 PLATE / ROOM / HALL
#   * 混響量（0~100，內部 0.0~1.0）
#   * Pre-delay（0~100ms）：send 進混響器前的延遲，讓人聲先「出來」、殘響晚一點才
#     跟上，咬字更清楚。只延遲濕訊號，乾訊號不動。
# Decay / 阻尼 / 高低切等都是各空間類型內建的固定值（見 `_REVERB_SPECS`），不開放調整。
#
# ── DSP：合成脈衝響應 + 零延遲分塊 FFT 卷積 ──────────────────────────────
# 沒有 `pedalboard`（沒裝）也不想為了一顆混響多一個二進位依賴，所以自己做。三種空間各
# 有一組程式合成的雙聲道（左右去相關，自然有寬度）脈衝響應（IR），用卷積套用：
#   * 為什麼不用 Schroeder/FDN 這類演算法式混響：它們要逐 sample 遞迴（回授），沒有
#     numba 的環境下純 Python 迴圈跑不動即時（LA-2A 的逐 sample 迴圈只有 ~2 個狀態）；
#     卷積全部是向量化 FFT，CPU 低且可預測。
#   * IR 合成（`_synth_reverb_ir()`）：白噪音切成 8 個倍頻帶，每帶乘上自己的指數衰減
#     （各頻帶的 RT60 不同＝高頻衰減快，這是房間/空氣吸收的真實行為，也是三種空間
#     聽起來不一樣的主因），再疊上起音包絡（HALL 的殘響是慢慢「長」出來的）、稀疏的
#     早期反射（ROOM/HALL）、150Hz 高通（混響回送不要糊低頻），最後以人聲頻段
#     （300~3kHz）的平均增益正規化成單位增益——所以三種空間在同一個混響量下聽起來
#     一樣大聲，差別只在聲音的「形狀」，不會切換類型就突然變大/小聲。
#   * 卷積是兩段式均勻分塊（`_PartitionedConvolver`）：前 `_REVERB_HEAD_PARTITIONS`
#     塊用跟 audio callback 一樣大的小分塊（**callback 大小＝分塊大小時零延遲**），
#     之後的長尾巴用大 8 倍的分塊（FFT 次數少很多）。CPU 跟 IR 長度幾乎無關。
#     callback 比最小分塊（256）還小時（Buffer Size 64/128）會多出 `latency` 個
#     sample 的固定延遲，Reverb 會從 pre-delay 預算裡扣掉，濕訊號時間軸不受影響。
#
# 執行緒安全模型跟其他效果器一致：`set_params()` 只換 `self._params` 參照；切換空間類型時
# 在 UI 執行緒先建好新的卷積器、用單一屬性（`self._desired`）原子換上去，audio callback
# 在下一個 block 開頭發現不一樣就換過去（新舊濕訊號交叉淡化一個 block）；所有 DSP 狀態
# 只有 audio callback 執行緒經 `process()` 讀寫。

REVERB_TYPES = ("plate", "room", "hall")
REVERB_TYPE_LABELS = {"plate": "PLATE", "room": "ROOM", "hall": "HALL"}
DEFAULT_REVERB_TYPE = "plate"          # 人聲最經典的混響
REVERB_AMOUNT_RANGE = (0.0, 1.0)       # 內部 0~1，UI 顯示 0~100（跟 DeEsser amount 同慣例）
DEFAULT_REVERB_AMOUNT = 0.0            # aux send 預設不送：學員自己轉旋鈕才「加上」混響
REVERB_PRE_DELAY_RANGE_MS = (0.0, 100.0)
DEFAULT_REVERB_PRE_DELAY_MS = 20.0

# 混響量 → 回送增益(dB)：`-30 * (1 - amount^0.75)`。amount=1 → 0dB（濕訊號跟乾訊號同
# 一個人聲頻段電平，很重的混響），amount=0.3 → ~-18dB（人聲常見的「聽得到但不糊」），
# amount→0 → 趨近 -30dB 再硬切成 0（完全不加）。曲線指數 0.75 讓旋鈕前半段（細微調整的
# 區域）每格的 dB 變化比後半段小，比線性 dB 好控制。**起始值，要拿真人聲回來 A/B 調。**
_REVERB_RETURN_FLOOR_DB = -30.0
_REVERB_AMOUNT_CURVE = 0.75

_REVERB_MIN_HOP = 256                  # 分塊大小下限（callback 更小時改用固定延遲換 CPU）
_REVERB_MAX_HOP = 2048                 # 分塊大小上限（callback 更大時一次跑多個分塊）
_REVERB_HEAD_PARTITIONS = 8            # 小分塊段涵蓋幾塊；尾巴段的分塊 = 這段的長度
_REVERB_NORM_BAND_HZ = (300.0, 3000.0)  # IR 正規化量測頻段（人聲主要能量）
_REVERB_HIGHPASS_HZ = 150.0            # 混響回送高通（內建、不開放）
_REVERB_BAND_HZ = (125.0, 250.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0, 16000.0)
_REVERB_FADE_OUT_FRAC = 0.04           # IR 尾端淡出比例（避免截斷 click）


@dataclass(frozen=True)
class _ReverbSpec:
    """一種空間的 IR 合成規格。`rt60_s`／`band_gain` 各 8 個值，對應 `_REVERB_BAND_HZ`
    的 8 個倍頻帶；`rt60_s` 是該頻帶衰減 60dB 的時間（秒）。"""

    length_s: float
    rt60_s: tuple[float, ...]
    band_gain: tuple[float, ...]
    onset_delay_ms: float       # 擴散殘響的起點（之前只有早期反射）
    onset_rise_ms: float        # 擴散殘響的起音時間常數（越大越像慢慢長出來）
    er_count: int               # 早期反射（稀疏脈衝）個數，0＝沒有
    er_window_ms: tuple[float, float]
    er_decay_ms: float          # 早期反射振幅的衰減時間常數
    er_gain: float              # 早期反射峰值相對擴散殘響標準差的倍數
    seed: int


# PLATE（鋼板混響）：沒有「房間」，聲音一出來就是極密的擴散殘響；明亮、細緻、高頻
#   延伸得久（鋼板沒有空氣吸收），低頻比較短。人聲最常用，不糊。
# ROOM（房間）：很短，主要特徵是前 40ms 內幾個清楚的早期反射（牆面），之後迅速衰減；
#   偏暗（牆面/家具吸高頻），像在小房間裡講話的空間感。
# HALL（音樂廳）：長、寬、慢慢長出來；早期反射稀疏且延後，殘響起音有一段緩升，高頻被空氣
#   吸收得快（越往後越暗）。人聲會顯得「在一個大空間裡」。
_REVERB_SPECS = {
    "plate": _ReverbSpec(
        length_s=2.4,
        rt60_s=(1.2, 1.7, 1.9, 2.0, 1.9, 1.7, 1.4, 1.0),
        band_gain=(0.5, 0.8, 1.0, 1.0, 1.1, 1.2, 1.1, 0.8),
        onset_delay_ms=0.0, onset_rise_ms=2.0,
        er_count=0, er_window_ms=(0.0, 0.0), er_decay_ms=1.0, er_gain=0.0,
        seed=1101,
    ),
    "room": _ReverbSpec(
        length_s=0.9,
        rt60_s=(0.55, 0.50, 0.45, 0.42, 0.38, 0.30, 0.20, 0.12),
        band_gain=(1.0, 1.1, 1.0, 0.9, 0.8, 0.6, 0.4, 0.2),
        onset_delay_ms=7.0, onset_rise_ms=12.0,
        er_count=14, er_window_ms=(3.0, 38.0), er_decay_ms=22.0, er_gain=4.0,
        seed=2202,
    ),
    "hall": _ReverbSpec(
        length_s=3.4,
        rt60_s=(2.8, 2.8, 2.6, 2.4, 2.0, 1.6, 1.1, 0.7),
        band_gain=(0.8, 1.0, 1.0, 1.0, 0.9, 0.8, 0.6, 0.4),
        onset_delay_ms=8.0, onset_rise_ms=35.0,
        er_count=10, er_window_ms=(12.0, 90.0), er_decay_ms=60.0, er_gain=2.5,
        seed=3303,
    ),
}

_REVERB_IR_CACHE: dict[tuple[str, int], np.ndarray] = {}


def _next_pow2(n: int) -> int:
    return 1 << max(0, int(n) - 1).bit_length()


def _synth_reverb_ir(kind: str, sample_rate: int) -> np.ndarray:
    """合成一種空間的雙聲道脈衝響應，回傳 shape (2, length) float32，已正規化成
    人聲頻段單位增益。**完全決定性**（固定亂數種子）：同樣的 kind／取樣率永遠產生
    同一組 IR，所以測試可重現、存檔不需要記 IR。"""
    spec = _REVERB_SPECS[kind]
    length = int(round(spec.length_s * sample_rate))
    n_fft = _next_pow2(length)
    freqs = np.fft.rfftfreq(n_fft, 1.0 / sample_rate)
    octave = np.log2(np.maximum(freqs, 1.0) / _REVERB_BAND_HZ[0])
    last = len(_REVERB_BAND_HZ) - 1

    # 8 個倍頻帶的「單位分割」權重（相鄰兩帶在對數頻率軸上線性交叉，總和恆為 1，
    # 所以不乘衰減時 8 帶加回來剛好是原本的白噪音）。最低/最高帶往外延伸到 0／Nyquist。
    weights = []
    for k in range(last + 1):
        w = np.clip(1.0 - np.abs(octave - k), 0.0, 1.0)
        if k == 0:
            w = np.where(octave < 0, 1.0, w)
        if k == last:
            w = np.where(octave > last, 1.0, w)
        weights.append(w)

    t = np.arange(length) / sample_rate
    band_env = [
        gain * np.power(10.0, -3.0 * t / rt)
        for gain, rt in zip(spec.band_gain, spec.rt60_s)
    ]
    onset_t = t - spec.onset_delay_ms * 0.001
    onset = np.where(
        onset_t > 0.0, 1.0 - np.exp(-np.maximum(onset_t, 0.0) / (spec.onset_rise_ms * 0.001)), 0.0
    )

    ir = np.zeros((2, length), dtype=np.float64)
    for ch in range(2):
        rng = np.random.default_rng(spec.seed + ch)
        spectrum = np.fft.rfft(rng.standard_normal(n_fft))
        tail = np.zeros(length)
        for w, env in zip(weights, band_env):
            tail += np.fft.irfft(spectrum * w, n_fft)[:length] * env
        ir[ch] = tail * onset

    # 早期反射：稀疏脈衝（略微圓滑），左右聲道各自獨立的時間／正負號，振幅隨時間衰減。
    # 峰值定義成「擴散殘響標準差的 er_gain 倍」，這樣不管 IR 整體電平如何，反射都會
    # 從擴散底噪中清楚凸出來。
    if spec.er_count > 0:
        lo_s, hi_s = spec.er_window_ms[0] * 0.001, spec.er_window_ms[1] * 0.001
        ref_lo, ref_hi = int(0.020 * sample_rate), int(0.120 * sample_rate)
        ref = float(ir[:, ref_lo:ref_hi].std()) or 1.0
        for ch in range(2):
            rng = np.random.default_rng(spec.seed + 100 + ch)
            times = np.sort(rng.uniform(lo_s, hi_s, spec.er_count))
            signs = rng.choice((-1.0, 1.0), spec.er_count)
            amps = ref * spec.er_gain * np.exp(-(times - lo_s) / (spec.er_decay_ms * 0.001)) * signs
            for tt, a in zip(times, amps):
                i = int(tt * sample_rate)
                ir[ch, i - 1 : i + 2] += a * np.array((0.5, 1.0, 0.5))

    # 內建高通（混響回送不要糊低頻）＋尾端淡出（IR 在 -60dB 附近截斷時避免 click）
    sos = butter(2, _REVERB_HIGHPASS_HZ / (sample_rate / 2.0), btype="high", output="sos")
    ir = sosfilt(sos, ir, axis=1)
    fade = max(1, int(length * _REVERB_FADE_OUT_FRAC))
    ir[:, -fade:] *= 0.5 * (1.0 + np.cos(np.linspace(0.0, np.pi, fade)))

    # 正規化：人聲頻段（300~3kHz）平均功率增益 = 1（兩個聲道平均）
    power = np.abs(np.fft.rfft(ir, axis=1)) ** 2
    f = np.fft.rfftfreq(length, 1.0 / sample_rate)
    band = (f >= _REVERB_NORM_BAND_HZ[0]) & (f <= _REVERB_NORM_BAND_HZ[1])
    ir /= math.sqrt(float(power[:, band].mean()))
    return ir.astype(np.float32)


def reverb_impulse_response(kind: str, sample_rate: int) -> np.ndarray:
    """某種空間在指定取樣率下的脈衝響應（有快取，同一組 (kind, sr) 只合成一次，回傳的
    陣列是共用的、**不可修改**）。第一次呼叫約 50~150ms。"""
    key = (kind, int(sample_rate))
    ir = _REVERB_IR_CACHE.get(key)
    if ir is None:
        ir = _synth_reverb_ir(kind, int(sample_rate))
        ir.setflags(write=False)
        _REVERB_IR_CACHE[key] = ir
    return ir


def reverb_return_gain(amount: float) -> float:
    """混響量(0~1) → 回送線性增益。0 → 恰好 0.0（完全不加）。見 `_REVERB_RETURN_FLOOR_DB`。"""
    a = min(1.0, max(0.0, float(amount)))
    if a <= 0.0:
        return 0.0
    return 10.0 ** (_REVERB_RETURN_FLOOR_DB * (1.0 - a**_REVERB_AMOUNT_CURVE) / 20.0)


class _ConvStage:
    """均勻分塊頻域卷積（UPOLS：overlap-save + 頻域延遲線）的一段：把脈衝響應的一個片段
    `ir_seg`（從整條 IR 的第 `offset` 個 sample 開始）切成 `hop` 長的分塊，每收滿 `hop`
    個輸入 sample 就算出對應的 `hop` 個輸出 sample（時間上對應輸入分塊的位置，再往後
    平移 `offset`），由外層 `_PartitionedConvolver` 疊進輸出累加器。"""

    def __init__(self, ir_seg: np.ndarray, hop: int, offset: int) -> None:
        channels, seg_len = ir_seg.shape
        self.hop = hop
        self.offset = offset
        self.parts = max(1, -(-seg_len // hop))
        padded = np.zeros((channels, self.parts * hop), dtype=np.float32)
        padded[:, :seg_len] = ir_seg
        spectra = np.fft.rfft(padded.reshape(channels, self.parts, hop), n=2 * hop, axis=-1)
        # 沿分塊軸反轉：頻域延遲線的視窗是「最舊→最新」，最新的輸入要乘第 0 塊 IR。
        self._h_rev = np.ascontiguousarray(spectra[:, ::-1, :]).astype(np.complex64)
        # 兩倍長的環形頻域延遲線：每筆寫兩份（slot 與 slot+parts），任何時刻最近
        # `parts` 筆都是一段連續的視窗（`[pos+1, pos+1+parts)`），不用每個 hop 重排複製。
        self._fdl = np.zeros((2 * self.parts, hop + 1), dtype=np.complex64)
        self._prev = np.zeros(hop, dtype=np.float32)
        self._fill = np.zeros(hop, dtype=np.float32)
        self.reset()

    def reset(self) -> None:
        self._fdl[:] = 0.0
        self._prev[:] = 0.0
        self._fill[:] = 0.0
        self._filled = 0
        self._pos = 0
        self._hop_index = 0

    def _step(self, block: np.ndarray) -> np.ndarray:
        spec = np.fft.rfft(np.concatenate((self._prev, block)))
        self._fdl[self._pos] = spec
        self._fdl[self._pos + self.parts] = spec
        window = self._fdl[self._pos + 1 : self._pos + 1 + self.parts]
        acc = np.einsum("kb,ckb->cb", window, self._h_rev)
        out = np.fft.irfft(acc, n=2 * self.hop, axis=-1)[:, self.hop :]
        self._prev = block.copy()
        self._pos = (self._pos + 1) % self.parts
        return out

    def feed(self, x: np.ndarray, emit) -> None:
        """餵進任意長度的輸入；每湊滿一個分塊就呼叫 `emit(起始時間(sample), 輸出(ch, hop))`。"""
        i, n = 0, x.shape[0]
        while i < n:
            take = min(self.hop - self._filled, n - i)
            self._fill[self._filled : self._filled + take] = x[i : i + take]
            self._filled += take
            i += take
            if self._filled == self.hop:
                emit(self._hop_index * self.hop + self.offset, self._step(self._fill))
                self._hop_index += 1
                self._filled = 0


class _PartitionedConvolver:
    """單聲道輸入 → 多聲道輸出的兩段式分塊卷積器（見上方 Reverb 說明）。

    時間軸約定：輸入第 n 個 sample 的絕對時間是 n；第 0 段（小分塊）算出的輸出區間
    必然落在「已經收齊的輸入」之內，第 1 段（尾巴）的輸出因為整條 IR 平移了 `offset`
    （≥ 它自己的分塊大小）而一定來得及。輸出以 `latency` 個 sample 的固定延遲讀出：
    callback 大小是分塊的整數倍時 latency=0（零延遲），否則 latency = hop - gcd(N, hop)，
    剛好是「任何時刻都讀得到已算好的輸出」的最小延遲。"""

    def __init__(self, ir: np.ndarray, block_size: int) -> None:
        self.channels = ir.shape[0]
        self.ir_length = ir.shape[1]
        block_size = max(1, int(block_size))
        hop = min(_REVERB_MAX_HOP, max(_REVERB_MIN_HOP, 1 << (block_size.bit_length() - 1)))
        head = hop * _REVERB_HEAD_PARTITIONS
        self._stages = [_ConvStage(ir[:, :head], hop, 0)]
        if self.ir_length > head:
            self._stages.append(_ConvStage(ir[:, head:], head, head))
        self.hop = hop
        self.latency = hop - math.gcd(block_size, hop)
        self._chunk = max(block_size, hop)
        last = self._stages[-1]
        self._size = _next_pow2(last.offset + last.hop + 2 * self._chunk + hop)
        self._acc = np.zeros((self.channels, self._size), dtype=np.float32)
        self.reset()

    def reset(self) -> None:
        for stage in self._stages:
            stage.reset()
        self._acc[:] = 0.0
        self._t_out = -self.latency  # 下一個要讀出的絕對時間（起點之前讀到的是零）

    def _emit(self, start: int, y: np.ndarray) -> None:
        n = y.shape[1]
        if start + n <= self._t_out:
            return  # 整塊已經過期（只有 callback 大小忽大忽小時才可能發生），丟掉
        if start < self._t_out:
            y = y[:, self._t_out - start :]
            start, n = self._t_out, y.shape[1]
        idx = start % self._size
        first = min(n, self._size - idx)
        self._acc[:, idx : idx + first] += y[:, :first]
        if first < n:
            self._acc[:, : n - first] += y[:, first:]

    def _read(self, n: int) -> np.ndarray:
        idx = self._t_out % self._size
        out = np.empty((n, self.channels), dtype=np.float32)
        first = min(n, self._size - idx)
        out[:first] = self._acc[:, idx : idx + first].T
        self._acc[:, idx : idx + first] = 0.0
        if first < n:
            out[first:] = self._acc[:, : n - first].T
            self._acc[:, : n - first] = 0.0
        self._t_out += n
        return out

    def process(self, x: np.ndarray) -> np.ndarray:
        """x: shape (frames,) float32 → 回傳 shape (frames, channels) float32。"""
        n = x.shape[0]
        if n > self._chunk:  # 超長 block 切段處理，維持累加器大小的保證
            return np.concatenate(
                [self.process(x[i : i + self._chunk]) for i in range(0, n, self._chunk)]
            )
        for stage in self._stages:
            stage.feed(x, self._emit)
        return self._read(n)


@dataclass
class ReverbParams:
    """Reverb 參數：空間類型 + 混響量 + Pre-delay ＋ 開關（`enabled`）。介面原本只有前三個
    控制（使用者指定）；2026-10-20 使用者要求「所有插件統一新增開關(bypass)」，標題列多了
    電源鈕。混響量 0 也等於沒有效果。"""

    reverb_type: str = DEFAULT_REVERB_TYPE
    amount: float = DEFAULT_REVERB_AMOUNT
    pre_delay_ms: float = DEFAULT_REVERB_PRE_DELAY_MS
    enabled: bool = True  # 放最後：既有程式用位置參數建 ReverbParams("plate", 0.3, 20.0)


def is_reverb_bypassed(params: ReverbParams) -> bool:
    """給 UI 判斷「使用中」（右上角分頁外框）、引擎判斷要不要留殘響緩衝用：開關關掉，或混響量為 0
    （沒有送進混響器）＝ 沒有效果。"""
    return not params.enabled or params.amount <= 0.0


def _reverb_target_gain(params: ReverbParams) -> float:
    """混響回送的目標增益；旁通時是 0（`Reverb.process()` 在一個 block 內滑過去）。"""
    return reverb_return_gain(params.amount) if params.enabled else 0.0


class Reverb:
    """單一音軌用的 Reverb（旁通軌道 send/return，見上方說明）。

    `process(block)` 回傳「乾訊號 + 混響回送」：乾訊號原封不動，濕訊號 = send(mono)
    → Pre-delay → 卷積 → ×混響量。呼叫端（`PlaybackEngine`）要保證「連續 block 連續呼叫」；
    位置不連續（seek／暫停後換位置／靜音再取消）時要呼叫 `reset()` 清掉舊尾巴。"""

    def __init__(
        self, sample_rate: int, params: ReverbParams | None = None, block_size: int = 512
    ) -> None:
        self.sample_rate = sample_rate
        self.block_size = block_size
        self._params = params or ReverbParams()
        self._max_delay = int(round(sample_rate * REVERB_PRE_DELAY_RANGE_MS[1] / 1000.0))
        self._hist = np.zeros(self._max_delay, dtype=np.float32)
        self._cur_delay: int | None = None
        self._gain = _reverb_target_gain(self._params)  # 首個 block 不要從 0 淡入
        self._bypass_idle = False  # 旁通、而且回送已經滑到 0、舊尾巴清掉了
        self._tail_len = 0
        self._active: tuple[str, _PartitionedConvolver] | None = None
        # 三種 IR 一次合成好（同一個取樣率全程只做一次，~0.3s）：重的是 IR 合成，換空間類型時
        # 只剩建卷積器（~8ms）。不先暖好的話，第一次在「播放中」切到某種空間，UI 執行緒會
        # 連續算上百 ms 的 numpy，audio callback 搶不到 GIL 就會爆音。
        for kind in REVERB_TYPES:
            reverb_impulse_response(kind, sample_rate)
        self._desired = (self._kind(self._params), self._build(self._kind(self._params)))
        self._quiet = 1 << 60  # 連續幾個 sample 沒有輸入；初始＝尾巴已經完全結束

    @staticmethod
    def _kind(params: ReverbParams) -> str:
        return params.reverb_type if params.reverb_type in REVERB_TYPES else DEFAULT_REVERB_TYPE

    def _build(self, kind: str) -> _PartitionedConvolver:
        return _PartitionedConvolver(reverb_impulse_response(kind, self.sample_rate), self.block_size)

    @property
    def params(self) -> ReverbParams:
        return self._params

    def set_params(self, params: ReverbParams) -> None:
        self._params = params
        kind = self._kind(params)
        if self._desired[0] != kind:
            # UI 執行緒先把（比較重的）新卷積器建好，再用單一屬性寫入原子換上；
            # audio 執行緒下一個 block 開頭發現 `_desired` 變了才換過去。
            self._desired = (kind, self._build(kind))

    def reset(self) -> None:
        """清掉所有殘響狀態（audio 執行緒呼叫）：seek／位置不連續／音軌重新載入時用，
        避免舊位置的尾巴串進新位置。"""
        if self._active is not None:
            self._active[1].reset()
        self._hist[:] = 0.0
        self._cur_delay = None
        self._quiet = 1 << 60
        self._gain = _reverb_target_gain(self._params)

    def tail_active(self) -> bool:
        """輸入已經停止之後，混響尾巴還沒完全結束嗎？（引擎用來決定人聲播完後要不要
        繼續餵零讓尾巴響完。）"""
        return self._quiet <= self._tail_len

    def tail_frames(self) -> int:
        """從最後一個輸入 sample 起算，尾巴最長會持續幾個 sample（IR 長度 + Pre-delay
        上限 + 卷積器延遲）。"""
        return self._tail_len

    def process(self, block: np.ndarray) -> np.ndarray:
        """block: shape (frames, channels)。回傳同 shape：乾訊號 + 混響回送。

        旁通（`enabled=False`）：回送增益在一個 block 內滑到 0（不會爆音），之後輸出就是原封
        不動的乾訊號、不跑卷積；滑到 0 的同時把舊尾巴清掉，重新打開時才不會冒出關掉前的殘響，
        回送從 0 滑回目前的混響量。"""
        frames = block.shape[0]
        if frames == 0:
            return block
        params = self._params

        if not params.enabled and self._gain == 0.0:
            if not self._bypass_idle:
                self.reset()  # 清掉延遲線／卷積器裡的舊尾巴（`_gain` 照樣是 0）
                self._bypass_idle = True
            return block
        self._bypass_idle = False

        fade_old: _PartitionedConvolver | None = None
        desired = self._desired
        if desired is not self._active:
            if self._active is not None:
                fade_old = self._active[1]
            self._active = desired
            conv = desired[1]
            self._tail_len = conv.ir_length + self._max_delay + conv.latency + conv.hop
        else:
            conv = desired[1]

        send = block[:, 0] if block.shape[1] == 1 else block.mean(axis=1, dtype=np.float32)
        if send.any():
            self._quiet = 0
        else:
            self._quiet += frames

        target_gain = _reverb_target_gain(params)
        if self._quiet > self._tail_len and fade_old is None:
            # 靜音已經超過整條尾巴：延遲線／卷積器裡全是零，輸出必為零，省下這段 CPU。
            self._gain = target_gain
            return block

        delay = max(
            0,
            min(
                self._max_delay,
                int(round(params.pre_delay_ms * 0.001 * self.sample_rate)) - conv.latency,
            ),
        )
        wet = conv.process(self._delay(send, delay))

        if fade_old is not None:
            # 換空間類型：舊卷積器再吐一個 block（輸入零，尾巴自然衰減）跟新的交叉淡化。
            ramp = np.linspace(0.0, 1.0, frames + 1, dtype=np.float32)[1:, None]
            wet = wet * ramp + fade_old.process(np.zeros(frames, dtype=np.float32)) * (1.0 - ramp)

        g0, g1 = self._gain, target_gain
        self._gain = g1
        if g0 == 0.0 and g1 == 0.0:
            return block
        if g0 == g1:
            wet = wet * np.float32(g1)
        else:
            wet = wet * np.linspace(g0, g1, frames + 1, dtype=np.float32)[1:, None]

        if block.shape[1] == 1:
            wet = wet.mean(axis=1, keepdims=True)
        return (block + wet).astype(np.float32, copy=False)

    def _delay(self, send: np.ndarray, delay: int) -> np.ndarray:
        """Pre-delay：整數 sample 延遲線。延遲時間改變時，新舊兩個延遲的輸出在這個 block
        內線性交叉淡化（不會 click，也沒有改延遲時的音高滑動）。"""
        frames = send.shape[0]
        hist_len = self._hist.shape[0]
        ext = np.concatenate((self._hist, send.astype(np.float32, copy=False)))
        old = delay if self._cur_delay is None else self._cur_delay
        new_tap = ext[hist_len - delay : hist_len - delay + frames]
        if old == delay:
            out = new_tap
        else:
            ramp = np.linspace(0.0, 1.0, frames + 1, dtype=np.float32)[1:]
            old_tap = ext[hist_len - old : hist_len - old + frames]
            out = old_tap * (1.0 - ramp) + new_tap * ramp
        self._cur_delay = delay
        if hist_len:
            self._hist = ext[-hist_len:].copy()
        return out


# ═══════════════════════════════════════════════════════════════════════
# Saturation 飽和（2026-10-24，只套用在人聲軌，預設放在 Reverb 之後）
# ═══════════════════════════════════════════════════════════════════════
#
# 使用者指定：放在 Reverb 後面、兩顆旋鈕——**TUBE＝中頻 1~10kHz 做管式飽和的提升、TAPE＝高頻
# 10~20kHz 做磁帶飽和的提升**。做法是「分頻段的並聯激勵器」（exciter）：
#
#     y = x + k_tube·shape_tube(中頻帶) + k_tape·shape_tape(高頻帶)
#
# - 頻段：單一個 2 階帶通（中頻 1k~10k、高頻 10k~20k，兩端 -3dB），從原訊號分出來，飽和後
#   **疊回**原訊號（乾訊號不動）。小訊號時飽和曲線≈直線，結果就是頻段提升：旋鈕 100％ 在頻段
#   中心 +6dB（`_SAT_MAX_BOOST`），頻段外只會微微提升、不會變小（見 `_saturation_band_sos()`）；
#   聲音越大越被壓圓，同時長出諧波。
# - 旋鈕同時控制「疊回多少」與「推多兇」（drive，TUBE 最多 +18dB、TAPE 最多 +24dB——人聲在
#   10k 以上的能量小很多，要推更兇才飽和得起來）。飽和曲線都正規化成原點斜率 1，drive 只決定
#   多大的訊號會被壓圓，不改變小訊號的提升量。
# - TUBE：偏壓的 tanh（不對稱 → 偶次諧波，溫暖、比較「甜」），不對稱會產生直流 → 諧波部分過
#   一個 15Hz 一階高通。TAPE：x/√(1+x²)（對稱 → 奇次諧波、膝部比 tanh 更軟，像磁帶的壓縮感）。
# - **4x oversampling**：非線性會產生超過奈奎斯特的諧波，不 oversample 會折回來變成刺耳的非諧波
#   雜音（高頻帶的 3 次諧波全部在 30kHz 以上）。整個訊號（乾＋兩個頻段）一起升／降取樣，用同一
#   組橢圓低通（`_saturation_os_sos()`：20.5kHz 以下起伏 ≤0.1dB、原奈奎斯特以上 -80dB），乾訊號跟
#   提升的頻段經過一樣的濾波器、相位對齊——如果只把頻段送進 oversampling，它的相位跟乾訊號對不上，
#   10~20kHz 疊回去時某些頻率會互相抵消，「提升」變成「凹陷」。兩個頻段的帶通也設計在 4x 取樣率上
#   （在原取樣率設計的話，44.1kHz 時 20kHz 太靠近奈奎斯特，TAPE 在 20kHz 只剩 +0.4dB）。代價：作用
#   中時整個人聲多了這組濾波器（20.5kHz 以下 0～+0.2dB，面板曲線有畫進去），兩顆旋鈕都 0 時完全
#   不處理（bit-exact）。
# - 改旋鈕：疊回量與 drive 在 block 內逐 sample 線性斜坡，不會有 zipper；開關／旋鈕從 0 開始時
#   用 `_bypass_crossfade()` 在一個 block 內淡入淡出。沒有延遲（IIR）。
# **還沒有真人聽感驗證**：頻段、最大提升量、drive 上限、偏壓都是起始值。

SATURATION_TUBE_BAND_HZ = (1000.0, 10000.0)   # 中頻：管式飽和
SATURATION_TAPE_BAND_HZ = (10000.0, 20000.0)  # 高頻：磁帶飽和
DEFAULT_SATURATION_TUBE = 0.0  # 0~1；預設 0＝不加（跟 Reverb 混響量一樣，學員自己轉才「加上」）
DEFAULT_SATURATION_TAPE = 0.0

_SAT_MAX_BOOST = 1.0          # 旋鈕 100％ 時頻段疊回的倍數（小訊號：頻段中心 +6dB）
_SAT_TUBE_DRIVE_DB = 18.0     # 旋鈕 100％ 時中頻帶推進飽和曲線的增益
_SAT_TAPE_DRIVE_DB = 24.0     # 高頻帶（人聲在這裡能量小，要推更兇）
# 管式曲線的偏壓：越大越不對稱、偶次諧波越多。0.9：2kHz -10dBFS 推滿時 H2 -17dB、H3 -28dB（偶次為主）；
# 0.35 時 H3 反而比 H2 大（-24 vs -27dB），不像管子。
_SAT_TUBE_BIAS = 0.9
_SAT_OVERSAMPLE = 4
_SAT_OS_PASSBAND_HZ = 20500.0  # 抗鏡像／抗混疊低通（橢圓）：通帶上限、起伏、原奈奎斯特以上的衰減
# 2026-11-04 從 0.1 改成 0.01dB：升降各一次，0.1 的起伏在 15～20kHz 最密，面板曲線推高 TAPE 時高頻那段看起來一抖一抖、
# 結尾還勾一下（使用者：「提升後高頻的曲線不平滑」）。0.01dB 看不出來，44.1kHz 時 12 → 13 階
_SAT_OS_RIPPLE_DB = 0.01
_SAT_OS_STOP_DB = 80.0
_SAT_DC_HZ = 15.0             # 管式諧波的去直流高通


# ── LOW：人聲低中頻（厚度區）飽和（2026-11-04，使用者給的 SPEC.md；使用者決定「在飽和插件新增低頻旋鈕，作法參考文件」）──
#
# 跟 TUBE／TAPE 一樣是並聯：乾訊號全頻保留，只把低中頻帶飽和後疊回去（文件 §3 也是並聯）。濕訊號路徑（4x 取樣率，
# 跟 TUBE／TAPE 共用升降取樣）：
#     [近講效應補償：動態 low shelf] → 帶通（Band Low～Band High，2 階：相位在 ±90° 內，疊回去只加不減，見
#     `_saturation_band_sos()`）→ 高通（HPF，預設 80Hz，**只在送進飽和的那一路**）→ 電平正規化 g＝target/max(env, floor)
#     → 飽和曲線（Tape／Tube／Soft Clip）→ 還原 g → 殘差（壓圓＋諧波）去直流、後置濾波（切 Band Low 以下、
#     Band High×5 以上）→ 帶通＋殘差 ×LOW 旋鈕
# 疊回之後（原取樣率）還有 300–500Hz 的去悶 bell（De-mud，0～-6dB，0＝不處理）。
# - LOW 旋鈕＝文件的 Amount（0～100％，預設 0＝沒有效果，跟 TUBE／TAPE 一樣；文件的預設 30％ 是「開始用」時的建議值）。
#   小訊號時就是頻段提升（100％ 在頻段中心 +6dB）。濕訊號除以 drive（文件的式子沒有）：Drive 只決定飽和多兇、
#   不改小訊號的提升量，跟 TUBE／TAPE 的旋鈕一致。
# - 電平無關驅動（文件 §5）：env＝帶通後的 RMS 包絡（attack 10ms、release 100ms），target -18dBFS、floor -60dBFS。
#   關掉時 g＝1（傳統的「越大聲越失真」）。
# - 頻段：固定／學習（兩種在 DSP 裡一樣，學習只是頻段由「學習」算出來）／即時追蹤（`pitch.F0Tracker`）。頻段移動時
#   濾波器係數每 256 個樣本（4x，≈1.45ms）重算一次、在對數頻率上 60ms 滑過去，不會有拉鍊雜音。
# - 文件的 Input／Output Gain、Oversampling 不做：MixMentor 有推桿；飽和器本來就是固定 4x（文件預設）。

SATURATION_LOW_MODES = ("fixed", "learn", "track")
SATURATION_LOW_CHARACTERS = ("tape", "tube", "softclip")
# 預設集（文件 §4.1）：(Band Low, Band High)
SATURATION_LOW_PRESETS = {"default": (100.0, 300.0), "male": (90.0, 250.0), "female": (180.0, 500.0)}
DEFAULT_SATURATION_LOW = 0.0
LOW_BAND_LO_RANGE_HZ = (60.0, 800.0)
LOW_BAND_HI_RANGE_HZ = (120.0, 2000.0)
LOW_DRIVE_RANGE_DB = (0.0, 24.0)
DEFAULT_LOW_DRIVE_DB = 6.0
LOW_HPF_RANGE_HZ = (20.0, 200.0)
DEFAULT_LOW_HPF_HZ = 80.0
LOW_DEMUD_RANGE_DB = (-6.0, 0.0)
_LOW_TARGET_DB = -18.0        # 電平正規化的參考（RMS）
_LOW_FLOOR_DB = -60.0         # 低於這個不再放大（不把雜訊推進飽和）
_LOW_ATTACK_MS = 10.0
_LOW_RELEASE_MS = 100.0
_LOW_BAND_GLIDE_SEC = 0.06    # 頻段改變時在對數頻率上滑過去的時間常數
_LOW_SUBBLOCK = 256           # 頻段移動中：每幾個（4x）樣本重算一次係數
_LOW_POST_LP_RATIO = 5.0      # 後置低通＝Band High × 5（最高 8kHz）：限制過高的泛音
_LOW_POST_LP_MAX_HZ = 8000.0
_LOW_PROX_SHELF_HZ = 300.0    # 近講效應補償的 low shelf 轉角
_LOW_PROX_MAX_DB = 6.0        # 補償量上限 ±6dB（文件 §7）
_LOW_SOFTCLIP_KNEE = 0.7      # Soft Clip：膝部以下是直線
_LOW_HPF_ORDER = 4            # 送進飽和那一路的高通：只影響飽和、不疊回去，相位無所謂，用陡一點的（-24dB/oct）
_LOW_DEMUD_HZ = 400.0         # 去悶 bell（300–500Hz）
_LOW_DEMUD_Q = 1.0
_LOW_DEMUD_GLIDE_SEC = 0.05


@dataclass
class SaturationParams:
    """飽和的參數：`tube`／`tape`／`low` 是 0~1（UI 顯示 0~100）。`enabled=False`＝旁通。
    `low_*`：LOW 旋鈕（低中頻飽和，2026-11-04）的設定，見上方說明；`low_learned_f0`／`low_prox_ref_db` 是「學習」
    的結果（0＝還沒學習）。2026-11-10 起 App 的面板只有 `low` 旋鈕（使用者：不給低頻細部調整的選項），`low_*` 一律用
    這裡的預設值、不存檔；DSP 照樣支援全部模式。新的欄位一律加在最後（既有程式用位置參數建前三個）。"""

    tube: float = DEFAULT_SATURATION_TUBE
    tape: float = DEFAULT_SATURATION_TAPE
    enabled: bool = True
    low: float = DEFAULT_SATURATION_LOW
    low_mode: str = "fixed"
    low_band_lo: float = SATURATION_LOW_PRESETS["default"][0]
    low_band_hi: float = SATURATION_LOW_PRESETS["default"][1]
    low_drive_db: float = DEFAULT_LOW_DRIVE_DB
    low_character: str = "tape"
    low_level_independent: bool = True
    low_hpf_hz: float = DEFAULT_LOW_HPF_HZ
    low_proximity: bool = False
    low_demud_db: float = 0.0
    low_learned_f0: float = 0.0
    low_prox_ref_db: float = 0.0


def _clamp(value, lo: float, hi: float, default: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return default if not math.isfinite(v) else max(lo, min(hi, v))


def low_band(params: SaturationParams) -> tuple[float, float]:
    """LOW 的頻段（夾在範圍內；Band High 至少 Band Low × 1.2）。"""
    lo = _clamp(params.low_band_lo, *LOW_BAND_LO_RANGE_HZ, SATURATION_LOW_PRESETS["default"][0])
    hi = _clamp(params.low_band_hi, *LOW_BAND_HI_RANGE_HZ, SATURATION_LOW_PRESETS["default"][1])
    return lo, max(hi, min(lo * 1.2, LOW_BAND_HI_RANGE_HZ[1]))


def _low_demud_db(params: SaturationParams) -> float:
    return _clamp(params.low_demud_db, *LOW_DEMUD_RANGE_DB, 0.0)


def is_saturation_bypassed(params: SaturationParams) -> bool:
    """開關關掉，或三顆旋鈕都是 0、也沒有去悶（沒有效果）。"""
    return not params.enabled or (params.tube <= 0.0 and params.tape <= 0.0 and params.low <= 0.0
                                  and _low_demud_db(params) >= 0.0)


def _saturation_band_sos(band: tuple[float, float], sample_rate: int) -> np.ndarray:
    """頻段帶通：**單一個 2 階帶通**（RBJ constant-0dB-peak，中心＝兩端的幾何平均、Q＝中心/頻寬，
    兩端 -3dB）。不能用「2 階高通串 2 階低通」：那是 4 階帶通，頻段外相位會轉超過 ±90°，疊回原訊號
    時頻段外反而變小（實測 TUBE 100％ 讓 14kHz -1.4dB、TAPE 讓 6kHz -1.3dB）。2 階帶通的相位只在
    ±90° 之間，疊回去只會加、不會減（跟 peaking EQ 的提升同一個道理）。"""
    lo, hi = band
    center = min(math.sqrt(lo * hi), sample_rate * 0.4)
    q = center / max(hi - lo, 1.0)
    w0 = 2.0 * math.pi * center / sample_rate
    alpha = math.sin(w0) / (2.0 * q)
    a0 = 1.0 + alpha
    return np.array([[alpha / a0, 0.0, -alpha / a0, 1.0, -2.0 * math.cos(w0) / a0, (1.0 - alpha) / a0]])


def _saturation_os_sos(sample_rate: int) -> np.ndarray:
    """升／降取樣共用的抗鏡像／抗混疊低通（設計在 4x 取樣率上）：**橢圓濾波器**，通帶到
    min(20.5kHz, 0.93×奈奎斯特) 起伏 ≤0.1dB，原奈奎斯特以上 -80dB（44.1kHz 時 12 階，跟原本的 12 階
    Butterworth 一樣花 CPU）。原本用 Butterworth（截止 0.97×奈奎斯特）：20kHz 升降各掉一次共 -1.5dB，
    而且 24kHz 只擋 -12dB——20kHz 的訊號升取樣後在 24.1kHz 的鏡像漏進飽和、降回來又折到 20kHz，
    實測跟理論差 0.26dB。"""
    nyquist = 0.5 * sample_rate
    passband = min(_SAT_OS_PASSBAND_HZ, 0.93 * nyquist)
    os_rate = sample_rate * _SAT_OVERSAMPLE
    order, wn = ellipord(passband, nyquist, _SAT_OS_RIPPLE_DB, _SAT_OS_STOP_DB, fs=os_rate)
    sos = ellip(min(order, 16), _SAT_OS_RIPPLE_DB, _SAT_OS_STOP_DB, wn, btype="low",
                fs=os_rate, output="sos").astype(np.float64)
    # 偶數階橢圓低通在 DC 是 -起伏（-0.1dB），升降兩次整個人聲就小 0.2dB：把 DC 增益正規化成 0dB，
    # 通帶改成在 0～+0.1dB 之間起伏（低頻不會比沒開的時候小）。
    _, h0 = sosfreqz(sos, worN=np.array([0.0]), fs=os_rate)
    sos[0, :3] /= abs(h0[0])
    return sos


def _rbj_highpass(freq_hz: float, q: float, sample_rate: int) -> np.ndarray:
    """RBJ 2 階高通（一個 SOS section）。"""
    w0 = 2.0 * math.pi * _safe_freq(freq_hz, sample_rate) / sample_rate
    alpha, cw = math.sin(w0) / (2.0 * q), math.cos(w0)
    a0 = 1.0 + alpha
    b = (1.0 + cw) / 2.0
    return np.array([[b / a0, -(1.0 + cw) / a0, b / a0, 1.0, -2.0 * cw / a0, (1.0 - alpha) / a0]])


def _rbj_lowpass(freq_hz: float, q: float, sample_rate: int) -> np.ndarray:
    """RBJ 2 階低通（一個 SOS section）。"""
    w0 = 2.0 * math.pi * _safe_freq(freq_hz, sample_rate) / sample_rate
    alpha, cw = math.sin(w0) / (2.0 * q), math.cos(w0)
    a0 = 1.0 + alpha
    b = (1.0 - cw) / 2.0
    return np.array([[b / a0, (1.0 - cw) / a0, b / a0, 1.0, -2.0 * cw / a0, (1.0 - alpha) / a0]])


def _low_post_lp_hz(band_hi: float, sample_rate: int) -> float:
    return min(band_hi * _LOW_POST_LP_RATIO, _LOW_POST_LP_MAX_HZ, 0.45 * sample_rate)


def saturation_response_db(params: SaturationParams, sample_rate: int, freqs_hz: np.ndarray) -> np.ndarray:
    """小訊號的頻率響應（dB），跟 `Saturator` 實際的一樣：
    (1 + k_tube·H_中頻 + k_tape·H_高頻 + k_low·H_低中頻)×H_抗混疊²×H_去悶
    （頻段濾波器設計在 4x 取樣率上；抗混疊濾波器升、降取樣各一次；近講效應補償是動態的，這裡當 0dB；
    即時追蹤模式畫設定的頻段）。面板的曲線圖用（大訊號時頻段會被飽和壓圓、提升得比這少）。沒有效果／旁通＝0dB。"""
    freqs = np.asarray(freqs_hz, dtype=np.float64)
    if is_saturation_bypassed(params):
        return np.zeros_like(freqs)
    os_rate = sample_rate * _SAT_OVERSAMPLE
    _, h_mid = sosfreqz(_saturation_band_sos(SATURATION_TUBE_BAND_HZ, os_rate), worN=freqs, fs=os_rate)
    _, h_high = sosfreqz(_saturation_band_sos(SATURATION_TAPE_BAND_HZ, os_rate), worN=freqs, fs=os_rate)
    _, h_os = sosfreqz(_saturation_os_sos(sample_rate), worN=freqs, fs=os_rate)
    boost = _clamp_amount(params.tube) * h_mid + _clamp_amount(params.tape) * h_high
    low = _clamp_amount(params.low)
    if low > 0.0:  # 小訊號時 LOW 疊回的只有 2 階帶通（高通只在送進飽和的那一路，見 `_LowSaturation.process_os()`）
        _, h_low = sosfreqz(_saturation_band_sos(low_band(params), os_rate), worN=freqs, fs=os_rate)
        boost = boost + low * h_low
    h = (1.0 + _SAT_MAX_BOOST * boost) * np.abs(h_os) ** 2
    demud = _low_demud_db(params)
    if demud < 0.0:
        _, h_dm = sosfreqz(_peaking_section(_LOW_DEMUD_HZ, demud, _LOW_DEMUD_Q, sample_rate), worN=freqs,
                           fs=sample_rate)
        h = h * h_dm
    return 20.0 * np.log10(np.maximum(np.abs(h), 1e-12))


def _tube_shape(u: np.ndarray) -> np.ndarray:
    """偏壓 tanh，正規化成原點值 0、斜率 1：正半波比負半波早被壓扁（不對稱 → 偶次諧波）。"""
    tb = math.tanh(_SAT_TUBE_BIAS)
    return (np.tanh(u + _SAT_TUBE_BIAS) - tb) / (1.0 - tb * tb)


def _tape_shape(u: np.ndarray) -> np.ndarray:
    """x/√(1+x²)：對稱、原點斜率 1、膝部比 tanh 軟（奇次諧波）。"""
    return u / np.sqrt(1.0 + u * u)


def _low_shape(character: str, u: np.ndarray) -> np.ndarray:
    """LOW 的飽和曲線（文件 §6），都正規化成原點斜率 1：
    - tape：tanh，柔和對稱；
    - tube：偏壓 tanh（跟 TUBE 旋鈕同一條），不對稱、偶次泛音（後面有去直流）；
    - softclip：膝部 0.7 以下完全是直線，超過之後用很快的 tanh 彎到 ±1——膝部比 tanh 硬得多：小聲時比 Tape 乾淨，
      推過膝部之後高次泛音比較多、存在感比較強。（一開始用三次多項式 u − 4u³/27，實測推很兇時高次泛音反而比 tanh 少，
      不夠「硬」。）"""
    if character == "tube":
        return _tube_shape(u)
    if character == "softclip":
        knee = _LOW_SOFTCLIP_KNEE
        mag = np.abs(u)
        over = np.maximum(mag - knee, 0.0)
        return np.sign(u) * np.where(mag <= knee, mag, knee + (1.0 - knee) * np.tanh(over / (1.0 - knee)))
    return np.tanh(u)


def _clamp_amount(value: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0.0
    return 0.0 if not math.isfinite(v) else max(0.0, min(1.0, v))


_SQRT_HALF = math.sqrt(0.5)


class _LowSaturation:
    """LOW 旋鈕的濕訊號路徑（4x 取樣率）＋去悶 bell（原取樣率），見上方「LOW」說明。濾波器狀態、包絡、頻段、
    音高追蹤、近講比例都跨 block 延續；只有 audio callback 執行緒用（`Saturator` 裡）。"""

    def __init__(self, sample_rate: int) -> None:
        from .pitch import F0Tracker, ProximityMeter  # pitch 不 import effects，這裡才 import 避免載入順序問題

        self.sample_rate = sample_rate
        self.os_rate = sample_rate * _SAT_OVERSAMPLE
        self._dc_b, self._dc_a = butter(1, _SAT_DC_HZ, btype="highpass", fs=self.os_rate)
        self._att = math.exp(-1.0 / (_LOW_ATTACK_MS * 1e-3 * sample_rate))
        self._rel = math.exp(-1.0 / (_LOW_RELEASE_MS * 1e-3 * sample_rate))
        self._target_rms = 10.0 ** (_LOW_TARGET_DB / 20.0)
        self._floor_rms = 10.0 ** (_LOW_FLOOR_DB / 20.0)
        self._prox = ProximityMeter(sample_rate)
        self._tracker = F0Tracker(sample_rate)
        self._hpf_sos: tuple[float, np.ndarray] | None = None  # (頻率, sos)：頻率變了才重新設計
        self._demud = 0.0
        self._demud_zi: np.ndarray | None = None
        self.reset_wet()

    def reset_wet(self) -> None:
        """濕訊號路徑從乾淨狀態起跑（LOW 從 0 開始、或整個飽和器重新開始時）。"""
        self._zi: dict[str, np.ndarray] = {}
        self._band: tuple[float, float] | None = None   # 目前頻段（log2 Hz），移動中會滑向目標
        self._env_sq = 0.0
        self._li: float | None = None                   # 電平無關的混合量（0＝關、1＝開，切換時斜坡）
        self._char: str | None = None
        self._tracking = False
        self.prox_db = 0.0                              # 目前的近講補償量（dB，開發／測試看）
        self._prox.reset()

    def reset(self) -> None:
        self.reset_wet()
        self._demud = 0.0
        self._demud_zi = None

    # ── 濾波器 ──
    def _filt(self, name: str, sos: np.ndarray, x: np.ndarray) -> np.ndarray:
        zi = self._zi.get(name)
        if zi is None or zi.shape != (sos.shape[0], 2, x.shape[1]):
            zi = np.zeros((sos.shape[0], 2, x.shape[1]))
        y, self._zi[name] = sosfilt(sos, x, axis=0, zi=zi)
        return y

    def _segments(self, target: tuple[float, float], n: int) -> list:
        """這個 block 的頻段：不動就一段；移動中每 `_LOW_SUBBLOCK` 個樣本一段，在對數頻率上滑向目標。"""
        tl, th = math.log2(target[0]), math.log2(target[1])
        if self._band is None:
            self._band = (tl, th)
        cl, ch = self._band
        if abs(cl - tl) < 1e-3 and abs(ch - th) < 1e-3:
            self._band = (tl, th)
            return [(0, n, target[0], target[1])]
        a = 1.0 - math.exp(-_LOW_SUBBLOCK / (_LOW_BAND_GLIDE_SEC * self.os_rate))
        segs = []
        for s in range(0, n, _LOW_SUBBLOCK):
            cl += a * (tl - cl)
            ch += a * (th - ch)
            segs.append((s, min(n, s + _LOW_SUBBLOCK), 2.0 ** cl, 2.0 ** ch))
        if abs(cl - tl) < 1e-3 and abs(ch - th) < 1e-3:
            cl, ch = tl, th
        self._band = (cl, ch)
        return segs

    def _seg_filter(self, name: str, design, x: np.ndarray, segs: list) -> np.ndarray:
        if len(segs) == 1:
            return self._filt(name, design(segs[0][2], segs[0][3]), x)
        out = np.empty_like(x)
        for start, end, lo, hi in segs:
            out[start:end] = self._filt(name, design(lo, hi), x[start:end])
        return out

    def current_band(self) -> tuple[float, float] | None:
        """目前實際用的頻段（Hz；還沒處理過是 None）。即時追蹤模式下會跟著音高動。"""
        return None if self._band is None else (2.0 ** self._band[0], 2.0 ** self._band[1])

    # ── 處理 ──
    def process_os(self, xu: np.ndarray, mono: np.ndarray, p: SaturationParams,
                   amt0: float, amt1: float, drv0: float, drv1: float) -> np.ndarray:
        """`xu`＝升取樣後的輸入（4x）、`mono`＝原取樣率的單聲道輸入（音高追蹤、近講比例用）。回傳要疊回的濕訊號。"""
        from .pitch import band_for_f0

        os_n = xu.shape[0]
        n = mono.size
        os_rate = self.os_rate
        # 頻段：固定／學習＝設定的頻段；即時追蹤＝跟著音高（追蹤器自己有平滑＋遲滯＋無聲保持）
        if p.low_mode == "track":
            if not self._tracking:
                self._tracker.reset(low_band(p)[0])
                self._tracking = True
            target = band_for_f0(self._tracker.update(mono))
        else:
            self._tracking = False
            target = low_band(p)
        segs = self._segments(target, os_n)

        # 近講效應補償（low shelf，學習過才有參考比例）→ 帶通（疊回去的線性部分只有這個 2 階帶通：相位在 ±90° 內，
        # 只加不減）。高通只加在「送進飽和」的那一路：文件的 80Hz 高通如果也串在疊回去的部分，相位會轉超過 90°，
        # 頻段下面反而凹下去（實測 40Hz -0.5dB、頻段中心只 +5.4dB），跟 `_saturation_band_sos()` 說的是同一件事。
        ratio = self._prox.update(mono)
        corr = 0.0
        if p.low_proximity and p.low_learned_f0 > 0.0 and ratio is not None:
            corr = max(-_LOW_PROX_MAX_DB, min(_LOW_PROX_MAX_DB, float(p.low_prox_ref_db) - ratio))
        self.prox_db = corr
        w = self._filt("prox", _lowshelf_section(_LOW_PROX_SHELF_HZ, corr, _SQRT_HALF, os_rate), xu)
        mu = self._seg_filter("bp", lambda lo, hi: _saturation_band_sos((lo, hi), os_rate), w, segs)
        hpf = _clamp(p.low_hpf_hz, *LOW_HPF_RANGE_HZ, DEFAULT_LOW_HPF_HZ)
        if self._hpf_sos is None or self._hpf_sos[0] != hpf:
            self._hpf_sos = (hpf, butter(_LOW_HPF_ORDER, hpf, btype="highpass", fs=os_rate, output="sos"))
        md = self._filt("hpf", self._hpf_sos[1], mu)  # 送進飽和的：80Hz 以下不推

        # 電平無關驅動：g＝target/max(env, floor)，包絡在原取樣率算（attack／release 不對稱，逐樣本），再內插回 4x
        sq = md[::_SAT_OVERSAMPLE].mean(axis=1) ** 2
        env = np.empty(n)
        e, att, rel = self._env_sq, self._att, self._rel
        for i in range(n):
            v = sq[i]
            c = att if v > e else rel
            e = c * e + (1.0 - c) * v
            env[i] = e
        self._env_sq = e
        g_li = self._target_rms / np.maximum(np.sqrt(env), self._floor_rms)
        li_target = 1.0 if p.low_level_independent else 0.0
        li0 = li_target if self._li is None else self._li
        self._li = li_target
        g = 1.0 + (g_li - 1.0) * np.linspace(li0, li_target, n + 1)[1:]
        g_os = np.interp(np.arange(os_n) / _SAT_OVERSAMPLE, np.arange(n), g)[:, None]
        gd = g_os * np.power(10.0, np.linspace(drv0, drv1, os_n + 1)[1:, None] / 20.0)

        # 飽和：y = shape(drive·g·x)/(drive·g)；殘差＝壓圓的部分＋泛音。換曲線時這個 block 交叉淡化
        char = p.low_character if p.low_character in SATURATION_LOW_CHARACTERS else "tape"
        res = _low_shape(char, md * gd) / gd - md
        if self._char is not None and self._char != char:
            ramp = np.linspace(0.0, 1.0, os_n + 1)[1:, None]
            res = (_low_shape(self._char, md * gd) / gd - md) * (1.0 - ramp) + res * ramp
        self._char = char
        zi = self._zi.get("dc")
        if zi is None or zi.shape != (1, res.shape[1]):
            zi = np.zeros((1, res.shape[1]))
        res, self._zi["dc"] = lfilter(self._dc_b, self._dc_a, res, axis=0, zi=zi)
        # 後置濾波：切掉 Band Low 以下、限制過高的泛音（只濾殘差：頻段本身是 2 階帶通，疊回去只加不減）
        res = self._seg_filter("post_hp", lambda lo, hi: _rbj_highpass(lo, _SQRT_HALF, os_rate), res, segs)
        res = self._seg_filter(
            "post_lp", lambda lo, hi: _rbj_lowpass(_low_post_lp_hz(hi, self.sample_rate), _SQRT_HALF, os_rate),
            res, segs)
        amt = np.linspace(amt0, amt1, os_n + 1)[1:, None]
        return (_SAT_MAX_BOOST * amt) * (mu + res)

    def demud(self, y: np.ndarray, target_db: float) -> np.ndarray:
        """去悶 bell（300–500Hz，原取樣率，整個訊號）。改變時每 64 個樣本重算係數、滑過去；回到 0 之後不處理。"""
        if target_db == 0.0 and self._demud == 0.0:
            self._demud_zi = None
            return y
        n, ch = y.shape
        if self._demud_zi is None or self._demud_zi.shape[-1] != ch:
            self._demud_zi = np.zeros((1, 2, ch))
        if abs(self._demud - target_db) < 1e-3:
            self._demud = target_db
            segs = [(0, n, target_db)]
        else:
            a = 1.0 - math.exp(-64 / (_LOW_DEMUD_GLIDE_SEC * self.sample_rate))
            segs, cur = [], self._demud
            for s in range(0, n, 64):
                cur += a * (target_db - cur)
                segs.append((s, min(n, s + 64), cur))
            self._demud = target_db if abs(cur - target_db) < 1e-3 else cur
        out = np.empty_like(y)
        for start, end, gain in segs:
            sos = _peaking_section(_LOW_DEMUD_HZ, gain, _LOW_DEMUD_Q, self.sample_rate)
            out[start:end], self._demud_zi = sosfilt(sos, y[start:end], axis=0, zi=self._demud_zi)
        if target_db == 0.0 and abs(self._demud) < 0.01:
            self._demud = 0.0
        return out

    @property
    def demud_db(self) -> float:
        return self._demud


class Saturator:
    """單一音軌的飽和處理器（見上方說明）。內部保存頻段濾波器、oversampling 濾波器、去直流的
    `zi`，逐 block 延續；`_cur` 是上一個 block 結尾實際套用的 (tube, tape)，換參數時從它斜坡到
    新值。只有 audio callback 執行緒呼叫 `process()`；UI 執行緒只透過 `set_params()` 換參數物件。"""

    def __init__(self, sample_rate: int, params: SaturationParams | None = None) -> None:
        self.sample_rate = sample_rate
        self._params = params or SaturationParams()
        os_rate = sample_rate * _SAT_OVERSAMPLE
        # 頻段濾波器設計在 oversampling 後的取樣率上：在原取樣率設計的話，帶通在奈奎斯特一定歸零，
        # 44.1kHz 時 20kHz 太靠近奈奎斯特（22.05kHz），TAPE 在 20kHz 只剩 +0.4dB；在 4x 取樣率上
        # 20kHz 離奈奎斯特很遠，頻段形狀跟類比的一樣（兩端 -3dB）。
        self._mid_sos = _saturation_band_sos(SATURATION_TUBE_BAND_HZ, os_rate)
        self._high_sos = _saturation_band_sos(SATURATION_TAPE_BAND_HZ, os_rate)
        self._os_sos = _saturation_os_sos(sample_rate)
        self._dc_b, self._dc_a = butter(1, _SAT_DC_HZ, btype="highpass", fs=os_rate)
        self._low = _LowSaturation(sample_rate)
        self._cur = (0.0, 0.0, 0.0, DEFAULT_LOW_DRIVE_DB)  # (tube, tape, low, low_drive_db) 上一個 block 結尾的值
        self._active = False
        self._low_running = False
        self._prev_block: np.ndarray | None = None
        self._reset_state()

    @property
    def params(self) -> SaturationParams:
        return self._params

    def set_params(self, params: SaturationParams) -> None:
        self._params = params

    def reset(self) -> None:
        """清掉濾波器狀態、套用量歸零（下一個 block 從 0 淡入）。"""
        self._cur = (0.0, 0.0, 0.0, self._cur[3])
        self._active = False
        self._reset_state()

    def _reset_state(self) -> None:
        self._zi_mid: np.ndarray | None = None
        self._zi_high: np.ndarray | None = None
        self._zi_up: np.ndarray | None = None
        self._zi_dc: np.ndarray | None = None
        self._zi_down: np.ndarray | None = None
        self._low.reset()
        self._low_running = False
        self._prev_xu: np.ndarray | None = None
        self._prev_mono: np.ndarray | None = None

    def low_stage(self) -> _LowSaturation:
        """LOW 路徑（測試／開發看目前頻段、近講補償量用）。"""
        return self._low

    @staticmethod
    def _targets(p: SaturationParams) -> tuple[float, float, float, float]:
        drive = _clamp(p.low_drive_db, *LOW_DRIVE_RANGE_DB, DEFAULT_LOW_DRIVE_DB)
        if not p.enabled:
            return 0.0, 0.0, 0.0, drive
        return _clamp_amount(p.tube), _clamp_amount(p.tape), _clamp_amount(p.low), drive

    def process(self, block: np.ndarray) -> np.ndarray:
        p = self._params  # 這個 block 只讀一次（UI 執行緒隨時可能換參數物件）
        target = self._targets(p)
        demud = _low_demud_db(p) if p.enabled else 0.0
        was_active = self._active
        now_active = target[0] > 0.0 or target[1] > 0.0 or target[2] > 0.0 or demud < 0.0
        if not was_active and not now_active:
            if block.shape[0]:
                self._prev_block = block.copy()  # 記住上一個 block：開始作用時先拿它把濾波器暖好
            return block  # 三顆旋鈕都 0、沒有去悶／旁通：完全不處理（bit-exact，也不花 CPU）
        if block.shape[0] == 0:
            return block
        if not was_active:
            # 從 0 開始：濾波器從乾淨狀態起跑，先拿上一個 block（沒作用時記下來的）跑一次、輸出丟掉，升降取樣的
            # 橢圓濾波器、LOW 的帶通／包絡都進入穩態，淡入的時候才不會帶進起跑暫態（實測不暖的話 LOW 0→100 那一下
            # 二階差分是穩態的 7 倍）
            self._reset_state()
            prev = self._prev_block
            if prev is not None and prev.shape[1] == block.shape[1]:
                zero = (0.0, 0.0, 0.0, target[3])
                self._run(prev, p, zero, zero, 0.0, prime=True)
        wet = self._run(block, p, self._cur, target, demud)
        self._cur = target
        self._active = now_active
        return _bypass_crossfade(block, wet, was_active, now_active)

    @staticmethod
    def _zi(zi: np.ndarray | None, sections: int, channels: int) -> np.ndarray:
        if zi is None or zi.shape[-1] != channels:
            return np.zeros((sections, 2, channels))
        return zi

    def _run(self, block: np.ndarray, p: SaturationParams, start: tuple, end: tuple, demud: float,
             prime: bool = False) -> np.ndarray:
        """`prime=True`：只是暖濾波器（輸出丟掉），LOW 路徑也照跑。"""
        n, ch = block.shape
        x = block.astype(np.float64)

        # 升取樣，乾訊號跟各頻段都從升取樣後的訊號分出來（同一組抗混疊濾波器 → 相位對齊）
        os_n = n * _SAT_OVERSAMPLE
        up = np.zeros((os_n, ch))
        up[::_SAT_OVERSAMPLE] = x * _SAT_OVERSAMPLE  # zero-stuff，補回能量
        xu, self._zi_up = sosfilt(self._os_sos, up, axis=0,
                                  zi=self._zi(self._zi_up, self._os_sos.shape[0], ch))
        mu, self._zi_mid = sosfilt(self._mid_sos, xu, axis=0,
                                   zi=self._zi(self._zi_mid, self._mid_sos.shape[0], ch))
        hu, self._zi_high = sosfilt(self._high_sos, xu, axis=0,
                                    zi=self._zi(self._zi_high, self._high_sos.shape[0], ch))

        a_tube = np.linspace(start[0], end[0], os_n + 1)[1:, None]
        a_tape = np.linspace(start[1], end[1], os_n + 1)[1:, None]
        d_tube = np.power(10.0, a_tube * (_SAT_TUBE_DRIVE_DB / 20.0))
        d_tape = np.power(10.0, a_tape * (_SAT_TAPE_DRIVE_DB / 20.0))

        # 飽和後的頻段 = 頻段 + 殘差（壓圓的部分＋諧波）；管式殘差去直流
        tube_res = _tube_shape(mu * d_tube) / d_tube - mu
        if self._zi_dc is None or self._zi_dc.shape[-1] != ch:
            self._zi_dc = np.zeros((1, ch))
        tube_res, self._zi_dc = lfilter(self._dc_b, self._dc_a, tube_res, axis=0, zi=self._zi_dc)
        tape_res = _tape_shape(hu * d_tape) / d_tape - hu

        y_os = xu + (_SAT_MAX_BOOST * a_tube) * (mu + tube_res) + (_SAT_MAX_BOOST * a_tape) * (hu + tape_res)
        # LOW：低中頻飽和（旋鈕 0 的時候整段不跑）。從 0 開始時濕訊號路徑先拿上一個 block 暖好（帶通、包絡進入穩態），
        # 旋鈕再從 0 斜坡上去
        mono = x.mean(axis=1)
        if start[2] > 0.0 or end[2] > 0.0 or prime:
            if not self._low_running:
                self._low.reset_wet()
                if self._prev_xu is not None and self._prev_xu.shape[1] == ch:
                    self._low.process_os(self._prev_xu, self._prev_mono, p, 0.0, 0.0, start[3], start[3])
                self._low_running = True
            y_os = y_os + self._low.process_os(xu, mono, p, start[2], end[2], start[3], end[3])
        else:
            self._low_running = False
        self._prev_xu, self._prev_mono = xu, mono
        y_os, self._zi_down = sosfilt(self._os_sos, y_os, axis=0,
                                      zi=self._zi(self._zi_down, self._os_sos.shape[0], ch))
        y = self._low.demud(y_os[::_SAT_OVERSAMPLE], demud)
        return y.astype(np.float32)
