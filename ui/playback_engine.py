"""
即時混音播放引擎。不碰任何Qt元件，純DSP＋sounddevice，方便獨立單元測試
（直接呼叫 `_mix_block()` 餵合成資料驗證混音數學，不需要真的有音效裝置）。

架構：兩軌（或更多，用slot字串當key）各自有音量(dB)／靜音／時間偏移(秒)，
`play()` 開一個 sounddevice callback stream，每個block即時把各軌未靜音的
片段依增益疊加起來，clip在[-1,1]避免爆音。

執行緒安全：音量/靜音/offset都是單一 Python 屬性的原子寫入（CPython GIL
保證不會有torn read/write），setter不用額外上鎖；只有「整組track重新載入」
「play/pause/stop」這幾個生命週期操作才用鎖保護，避免跟正在跑的callback
互相干擾。

效果器（刪減EQ／1176風格壓縮器，見`effects.py`）是有狀態的：`track.eq`／
`track.compressor`本身的參照寫入一樣是原子的（UI執行緒呼叫`set_eq_params()`／
`set_compressor_params()`安全），但`SurgicalEQ`的濾波器記憶(`zi`)、
`Compressor1176`的envelope狀態都只會被`process()`（只從`_mix_block()`呼叫）
讀寫，等於只有audio callback執行緒會碰，同樣不需要額外上鎖。注意這也代表
`_mix_block()`原本「不推進position、方便重複呼叫測試」的說明，對套用了這些
效果器的音軌不再是嚴格idempotent——同一個position重複呼叫`_mix_block()`兩次，
第二次會因為濾波器/envelope狀態已經前進而得到不同結果。這是即時DSP的正常/正確
行為（每個block只該被處理一次），驗證音質要用「照順序連續呼叫」而不是「同
position重複呼叫」的方式。訊號鏈順序是
EQ → 壓縮(1176) → 去齒音(De-Esser) → 修飾EQ(ModifyEQ) → LA-2A → 音量推桿
（跟規格書FR圖上「EQ→Compressor→De-esser→...」一致，修飾EQ 是使用者後來加的
流程5，指定接在去齒音之後；LA-2A 光學壓縮器是流程6，使用者指定接在修飾EQ 之後、
當作訊號鏈最後一段效果器，跟前面那顆 1176 串接使用）。De-Esser（`effects.py`的
`DeEsser`）／修飾EQ（`ModifyEQ`，7 段 biquad + zi）／LA-2A（`LA2A`，opto envelope
+ program memory）跟 EQ／壓縮器一樣是有狀態的，`track.deesser`／`track.modify_eq`／
`track.la2a` 參照的原子寫入 UI 執行緒安全，內部狀態只有 callback 執行緒經
`process()` 碰。

Reverb（流程4，`effects.py` 的 `Reverb`）**不是串在訊號鏈裡的效果器，而是一條旁通
軌道（send/return）**：LA-2A 之後把訊號分出一條 send，經 pre-delay 與混響後再混回
人聲，乾訊號不經過混響器；整個動作包在 `Reverb.process()` 裡（回傳乾+濕），所以引擎
這邊看起來跟其他效果器一樣是 `segment = track.reverb.process(segment)`，位置在
LA-2A 之後、音量推桿之前（推桿／靜音對乾濕一起生效）。它跟其他效果器有兩個不同，都在
`_mix_block()` 處理：①**殘響尾巴比人聲長**——人聲這軌的範圍播完之後，只要
`reverb.tail_active()` 就繼續餵零讓尾巴響完（`tail_only`），不能像其他效果器一樣「軌道
範圍外就整個跳過」；②**尾巴是時間連續的狀態**——靠 `track.tail_next_pos` 偵測位置不
連續（seek／停止後重播／靜音後取消），不連續就 `reverb.reset()`，避免舊位置的尾巴串進
新位置（暫停→繼續則位置連續、尾巴接著響）。③**播到全曲結尾時尾巴不能被截掉**——自然播到
結尾、而且 Reverb 的尾巴還在時，`_callback()` 不直接自動停止，而是再多播 `END_BUFFER_SEC`
（5 秒）讓尾巴響完（`_tail_end_frame`）；緩衝期間 `position_seconds()` 夾在全曲長度，UI 看起來
是播放頭停在最右邊。使用者按暫停（`pause()`）一樣當場停，不走緩衝。④**循環播放**（`loop`，2026-11-03
混音頁打開）時沒有③：播到結尾在同一個 block 裡接回開頭，接回去不算位置不連續，尾巴疊到開頭接著響。

**顯示跟聲音同步（「已出聲」時間軸）**：callback 算好的 block 要先進音訊裝置的輸出緩衝，
過一段「輸出延遲」才真的出聲（MME 預設 'high' 實測 ~216ms，用 WASAPI loopback 驗證過）。
UI 如果直接讀 DSP 當下的狀態，錶／播放頭就會比聲音**早**這麼多。所以每個 block 在
`_callback()` 裡記下「它何時出聲」（PortAudio 的 `outputBufferDacTime`，換算到
`time.perf_counter()` 時鐘）＋當下各錶的數值（`_mix_block()` 收集），排進 `_audible`；
UI 只讀「已經出聲」的部分：`drain_audible_meters()`（錶）、`audible_position_seconds()`
（播放頭）、`is_output_active()`（最後幾個 block 還沒出完聲之前不要把 UI 切回停止）。
`position_seconds()` 仍是「已經算到哪」，給測試／診斷用。輸出延遲本身也壓低了
（`output_latency_for()`，跟著 Buffer Size 走），改參數→聽到變化也跟著變快。

**處理順序可以改＋VST（2026-10-20）**：上面寫的順序是預設值（`BUILTIN_CHAIN`）。每軌的
`track.chain` 是處理器 key 的 tuple（內建六個＋`"vst:<id>"`），`_mix_block()` 照這個順序跑；
UI 拖曳分頁改順序 → `set_chain_order()`（整個 tuple 原子換掉，callback 每個 block 只讀一次）。
VST 由 `add_vst()`／`remove_vst()` 加減（`ui.vst_host.VstProcessor`）。「有尾巴」的處理器（Reverb、
所有 VST——VST 不知道是不是殘響類，一律當作可能有尾巴，由 `tail_active()` 看輸出判斷）的規則
跟原本 Reverb 一樣：從**第一個**有尾巴的處理器開始改成吃整個 block（範圍外補零）；人聲播完後
只要還有尾巴就從那個處理器開始餵零（後面的處理器照樣處理尾巴）；位置不連續就全部 `reset()`。
2026-10-24 預設順序最後多了 Saturation 飽和（`effects.Saturator`，Reverb 之後，沒有尾巴：放在 Reverb
後面時會照樣處理殘響尾巴）。

**延遲補償（PDC，2026-10-26）**：有些 VST 本身有延遲（例如 MAutoPitch 1024 個樣本＝23ms，pedalboard
串流處理時不會幫忙補）。以前人聲會比伴奏晚這麼多——伴奏裡如果本來就有原唱（範例伴奏就有），聽起來像
「兩個人聲」。現在 `_mix_block()` 每個 block 算每軌 VST 延遲的加總（`_track_latency()`，旁通的 VST 也
算），延遲最大的那軌決定整體延遲 `_pdc_frames`，其他軌經過自己的延遲線（`track.pdc_buf`）延後差額，
所有軌重新對齊。播放頭／時間照「內容」的位置記（`_record_audible()` 的起點減掉整體延遲）；播到結尾時
延遲線裡最後一段要播完才停；seek／位置不連續時延遲線清空（跟 Reverb 尾巴一樣）。

**匯出音訊（離線渲染，2026-10-27）**：`offline_copy()` 複製一份沒有音效裝置的引擎（音軌資料共用），掛上處理器後
用 `offline_blocks()` 從 0 秒照順序算到結尾——跟 audio callback 走同一個 `_mix_block()`，所以匯出的聲音就是播放時
聽到的；不經過主音量（設定頁的「主音量」是監聽音量）、不削波（由 `ui.audio_export` 依格式決定）。

**防 denormal（2026-10-29，V1.6.4）**：人聲有一段數位靜音（全 0）時，IIR 濾波器的狀態會衰減成 denormal（次正規
浮點數，float64 小於 2.2e-308），x86 CPU 算這種數字慢幾十倍；去齒音 4 倍升降取樣濾波器的狀態甚至會卡在 ~1e-321
不再歸零。結果整段靜音每個 block 都要 ~9–13ms（512 @ 44.1kHz 的預算是 11.6ms）→ 播放卡頓（使用者的「甲乙丙丁」
專案：人聲 33 秒之後全 0）。做法跟 JUCE 的 `ScopedNoDenormals` 一樣：`_mix_block()` 算每個 block 時把這條執行緒的
CPU 設成 flush-to-zero＋denormals-are-zero（`_denormals_off()`），算完還原——內建效果器、VST、之後新增的效果器
都涵蓋到，播放、匯出、AI 分析的離線渲染都走這裡，所以匯出跟播放一樣。差別只在 < -6000dB 的數值，聽不到。

**EQ 曲線圖的即時頻譜（2026-10-28）**：`spectrum_tap(slot, key)` 在某個處理器處理完的地方接一個分接頭
（`ui.spectrum.SpectrumTap`）。`_render_track()` 每個 block 那個處理器跑完就把輸出寫進去，寫完的累計樣本數記進錶數值
`(METER_SPECTRUM, slot, key)`——UI 照「已出聲」時間軸讀，頻譜跟聲音同步。離線引擎（`offline_copy()`）沒有分接頭。
"""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from bisect import bisect_right
from collections import deque
from dataclasses import dataclass, field

import numpy as np

from .audio_io import resample_linear
from .effects import (
    Compressor1176,
    Compressor1176Params,
    DEESS_NA_DB,
    DeEsser,
    DeEsserParams,
    LA2A,
    LA2AParams,
    ModifyEQ,
    ModifyEQParams,
    Reverb,
    ReverbParams,
    SaturationParams,
    Saturator,
    SurgicalEQ,
    SurgicalEQParams,
    is_reverb_bypassed,
)
from .spectrum import SpectrumTap

try:
    import sounddevice as sd
except Exception:  # pragma: no cover - 防禦性處理，沒有音效裝置的環境也要能建構引擎
    sd = None

ENGINE_CHANNELS = 2
DEFAULT_SAMPLE_RATE = 44100
DEFAULT_BLOCKSIZE = 1024
VOLUME_RANGE_DB = (-15.0, 15.0)
MIN_LEVEL_DB = -60.0  # 電平表的地板值（視為靜音）
END_BUFFER_SEC = 5.0  # 播到全曲結尾時，Reverb 殘響尾巴還在的話，多留幾秒緩衝讓尾巴響完再自動停

# 跟 PortAudio 要多少輸出延遲：至少 50ms、大約 4 個 block。sounddevice 預設的 'high' 在
# Windows MME 是 ~216ms（錶／播放頭會比聲音早這麼多，轉旋鈕也要這麼久才聽得到）。
# 留 4 個 block 是給偶發的 DSP 尖峰（Reverb 尾段大分塊 FFT 每 8 個 block 跑一次，512 時
# 最差 ~18ms）＋UI 執行緒搶 GIL 的餘裕；Buffer Size 調大＝延遲變大但更不容易斷音。
OUTPUT_LATENCY_BLOCKS = 4
MIN_OUTPUT_LATENCY_SEC = 0.05
# 安全網：比較慢的電腦如果還是斷音（同一次開 stream 之後 underflow 達 UNDERRUN_RESTART_COUNT
# 次），自動把輸出延遲加大 LATENCY_BOOST_STEP 倍並重開 stream，最多到 MAX_OUTPUT_LATENCY_SEC
# （比舊的 'high' 216ms 再多一點）。錶／播放頭依實際出聲時間對齊，延遲變大也照樣同步。
UNDERRUN_RESTART_COUNT = 2
LATENCY_BOOST_STEP = 1.5
MAX_OUTPUT_LATENCY_SEC = 0.3

# 「已出聲」時間軸保留幾個 block：只需要涵蓋輸出延遲（最多 MAX_OUTPUT_LATENCY_SEC）＋UI
# 輪詢間隔；最小的 64 buffer 時 512 個也有 0.74 秒。
AUDIBLE_HISTORY_BLOCKS = 512

# 每個 block 記下的錶數值種類，key 是 (種類, slot)。只有這個 block 真的跑過的處理器才會有值
# （軌道靜音／不在範圍內＝沒有），UI 拿不到就當作沒訊號。
METER_LEVEL = "level"              # 各軌輸出電平（音量推桿之後、主音量之前）dBFS
METER_COMP_GR = "comp_gr"          # 1176 增益衰減 dB（block 平均）
METER_DEESS_GR = "deess_gr"        # De-Esser 衰減 dB（block 內最大）
METER_DEESS_LEVEL = "deess_level"  # De-Esser 輸出電平 dBFS
METER_LA2A_GR = "la2a_gr"          # LA-2A 增益衰減 dB（block 內最大）
METER_LA2A_LEVEL = "la2a_level"    # LA-2A 輸出電平 dBFS
METER_LA2A_INPUT = "la2a_in"       # LA-2A 輸入電平 dBFS（block 內峰值；混音分析算 Peak Reduction 要轉多少才會壓）
# EQ 曲線圖的即時頻譜：key 是 (METER_SPECTRUM, slot, 處理器 key)，值是分接頭寫完這個 block 時的累計樣本數
METER_SPECTRUM = "spectrum"

# 內建處理器的預設順序（＝以前寫死的訊號鏈）。`track.chain` 另外可以有 VST（`VST_KEY_PREFIX` 開頭）。
# 2026-10-24 加了 Saturation 飽和（使用者指定放在 Reverb 之後）。
BUILTIN_CHAIN = ("eq", "compressor", "deesser", "modify_eq", "la2a", "reverb", "saturation")
VST_KEY_PREFIX = "vst:"


def is_vst_key(key: str) -> bool:
    return key.startswith(VST_KEY_PREFIX)


def normalize_chain(keys, vst_keys) -> list[str]:
    """處理順序的清洗規則（引擎跟 UI 共用）：不認得的 key 丟掉、重複的只留第一個；漏掉的內建
    處理器插在它在預設順序裡的「前一個」後面（前一個也不在就插在「後一個」前面，都不在才放最後）
    ——舊存檔的順序沒有後來才加的效果器（例如 Saturation），它會出現在預設位置（Reverb 後面），
    不會被丟到 VST 後面；漏掉的 VST 放最後。"""
    known = set(BUILTIN_CHAIN) | set(vst_keys)
    order: list[str] = []
    for key in keys:
        if key in known and key not in order:
            order.append(key)
    for i, key in enumerate(BUILTIN_CHAIN):
        if key in order:
            continue
        prev = next((k for k in reversed(BUILTIN_CHAIN[:i]) if k in order), None)
        if prev is not None:
            order.insert(order.index(prev) + 1, key)
            continue
        nxt = next((k for k in BUILTIN_CHAIN[i + 1:] if k in order), None)
        if nxt is not None:
            order.insert(order.index(nxt), key)
        else:
            order.append(key)
    order += [k for k in vst_keys if k not in order]
    return order


def _has_tail(key: str) -> bool:
    """輸出可能比輸入長的處理器（殘響／延遲）：內建 Reverb＋所有 VST。"""
    return key == "reverb" or is_vst_key(key)


def output_latency_for(blocksize: int, sample_rate: int) -> float:
    """依 Buffer Size 決定要跟 PortAudio 要求的輸出延遲（秒）。"""
    return max(MIN_OUTPUT_LATENCY_SEC, OUTPUT_LATENCY_BLOCKS * blocksize / sample_rate)


# 防 denormal（見模組說明）：Windows CRT 的 `_controlfp_s`，`_MCW_DN` 這兩個位元＝`_DN_FLUSH` 時 SSE 的 MXCSR
# 開 FTZ＋DAZ（只影響呼叫的那條執行緒）。不是 Windows／載入失敗就什麼都不做。
_MCW_DN = 0x03000000
_DN_FLUSH = 0x01000000


def _load_controlfp():
    if sys.platform != "win32":
        return None
    try:
        fn = ctypes.CDLL("ucrtbase")._controlfp_s
    except (OSError, AttributeError):
        return None
    fn.argtypes = [ctypes.POINTER(ctypes.c_uint), ctypes.c_uint, ctypes.c_uint]
    fn.restype = ctypes.c_int
    return fn


_controlfp_s = _load_controlfp()


def _denormals_off() -> int | None:
    """這條執行緒開始把 denormal 當 0（FTZ＋DAZ），回傳原本的設定給 `_restore_denormals()`；不支援回傳 None。"""
    if _controlfp_s is None:
        return None
    cur = ctypes.c_uint()
    if _controlfp_s(ctypes.byref(cur), 0, 0) != 0:  # mask 0＝只讀
        return None
    saved = cur.value & _MCW_DN
    if saved != _DN_FLUSH:
        _controlfp_s(ctypes.byref(cur), _DN_FLUSH, _MCW_DN)
    return saved


def _restore_denormals(saved: int | None) -> None:
    if saved is not None and saved != _DN_FLUSH:
        _controlfp_s(ctypes.byref(ctypes.c_uint()), saved, _MCW_DN)

# offset的「有意義範圍」([-30, 最長音軌+30]之類)是動態的、由UI依目前載入的音軌長度算出來，
# 引擎這裡不知道也不需要知道那個範圍——只放一個很寬鬆的保護值，防止UI傳進來異常大的數字
# 讓 total_seconds() 算出離譜的結果，不是真正的UX限制。
_OFFSET_SANITY_BOUND_SEC = 3600.0


class PlaybackEngineError(Exception):
    """開啟音訊輸出裝置失敗時丟出，訊息面向使用者。"""


@dataclass
class _EngineTrack:
    samples: np.ndarray  # 已經統一成引擎sample_rate、ENGINE_CHANNELS聲道的資料
    volume_db: float = 0.0
    muted: bool = False
    offset_sec: float = 0.0
    eq: SurgicalEQ | None = None  # 目前只有vocal slot會被設定，engine本身不認識slot語意
    compressor: Compressor1176 | None = None  # 同上，目前只有vocal slot會被設定
    deesser: DeEsser | None = None  # 同上（去齒音，流程3），目前只有vocal slot會被設定
    modify_eq: ModifyEQ | None = None  # 同上（修飾EQ，流程5），目前只有vocal slot會被設定
    la2a: LA2A | None = None  # 同上（LA-2A 光學壓縮器，流程6，訊號鏈最後一段），目前只有vocal slot會被設定
    reverb: Reverb | None = None  # 同上（Reverb 混響，流程4，旁通軌道 send/return），目前只有vocal slot會被設定
    saturation: Saturator | None = None  # 同上（Saturation 飽和，2026-10-24，預設在 Reverb 之後）
    # 處理順序（內建 key＋"vst:<id>"），UI 執行緒整個換掉、callback 每個 block 只讀一次
    chain: tuple = BUILTIN_CHAIN
    vsts: dict = field(default_factory=dict)  # "vst:<id>" -> ui.vst_host.VstProcessor
    # 下一個「連續」的 position；對不上就代表 seek／暫停換位置，有尾巴的處理器要清掉舊尾巴
    tail_next_pos: int | None = None
    # 延遲補償的延遲線（別軌有 VST 延遲時，這軌延後多少就存多少還沒播的樣本）；None＝不用延遲
    pdc_buf: np.ndarray | None = None


@dataclass(slots=True)
class _AudibleBlock:
    """一個已經送進輸出緩衝的 block：它何時出聲、播的是哪一段、當下各錶的數值。"""

    seq: int      # 遞增編號（UI 端用來記「錶讀到哪裡了」）
    t: float      # 這個 block 第一個 sample 出聲的時間（`time.perf_counter()` 時鐘）
    start: int    # block 起點的播放位置（frame）
    frames: int
    gen: int      # seek 世代：`seek()` 之後算的 block 才是新世代
    meters: dict  # {(METER_*, slot): 數值}


def _refresh_portaudio() -> None:
    """重新初始化 PortAudio，讓「系統預設輸出」重新向 Windows 查一次。

    PortAudio 只在初始化（App 啟動）時抓一次預設裝置，之後 Windows 的預設輸出換了
    （插耳機、切藍牙、遠端桌面軟體的虛擬喇叭搶預設…）它並不知道。呼叫端必須保證此時
    沒有任何開著的 stream：`Pa_Terminate` 會讓它們的指標失效，之後再 close 會出事。"""
    if sd is None:
        return
    try:
        sd._terminate()
    except Exception:  # noqa: BLE001 - 失敗就維持原狀，沿用舊的預設裝置
        return
    try:
        sd._initialize()
    except Exception:  # noqa: BLE001 - 之後開 stream 會失敗並轉成使用者看得懂的錯誤
        pass


def _gain_from_db(db: float) -> float:
    return float(10.0 ** (db / 20.0))


def _to_engine_channels(samples: np.ndarray) -> np.ndarray:
    """統一成 ENGINE_CHANNELS(=2) 聲道：mono複製成兩聲道，多於2聲道只取前兩聲道。"""
    channels = samples.shape[1]
    if channels == ENGINE_CHANNELS:
        return samples
    if channels == 1:
        return np.repeat(samples, ENGINE_CHANNELS, axis=1)
    return samples[:, :ENGINE_CHANNELS]


class PlaybackEngine:
    def __init__(
        self,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        device: int | str | None = None,
        blocksize: int = DEFAULT_BLOCKSIZE,
        master_volume: float = 1.0,
        output_latency: float | None = None,
    ) -> None:
        self.sample_rate = sample_rate
        self.device = device
        self.blocksize = blocksize
        self.master_volume = master_volume
        # 跟 PortAudio 要求的輸出延遲（秒）；None＝依 blocksize 算（`output_latency_for()`）
        self.output_latency = (
            output_latency if output_latency is not None else output_latency_for(blocksize, sample_rate)
        )

        self._tracks: dict[str, _EngineTrack] = {}
        # 循環播放（2026-11-03，混音頁打開）：播到全曲結尾不停，同一個 block 裡無縫接回開頭，見 `_loop_block()`。
        # 預設關（單元測試、播到結尾的殘響緩衝都照舊）；離線匯出／分析不經過 callback，不受影響。
        self.loop = False
        self._position = 0  # 目前播放位置，單位：frame（相對engine sample_rate）
        # 播到結尾後的「殘響緩衝」何時結束（frame）；None＝沒有在緩衝中。見 `_callback()`。
        self._tail_end_frame: int | None = None
        self._tail_buffer_fixed = True  # 緩衝是內建 Reverb 啟動的（固定長度）；False＝只有 VST 尾巴
        # 延遲補償（2026-10-26）：整體延遲（＝VST 延遲加總最大的那軌，樣本數）、延遲線的連續性
        self._pdc_frames = 0
        self._pdc_next_pos: int | None = None
        self._playing = False
        self._stream: "sd.OutputStream | None" = None
        self._lifecycle_lock = threading.Lock()
        self._levels: dict[str, float] = {}  # slot -> 最近一個 block 的輸出電平(dB)，診斷／測試用

        # 「已出聲」時間軸（見模組說明）：callback 執行緒 append、UI 執行緒 `list()` 複製後讀，
        # 兩者在 CPython 都是持有 GIL 的單一 C 呼叫，不用上鎖。
        self._audible: deque[_AudibleBlock] = deque(maxlen=AUDIBLE_HISTORY_BLOCKS)
        self._block_seq = 0
        self._block_meters: dict = {}  # `_mix_block()` 收集的這個 block 的錶數值
        # 即時頻譜的分接頭 {(slot, 處理器 key): SpectrumTap}；UI 執行緒整個換掉，callback 每軌每個 block 只讀一次
        self._spectrum_taps: dict = {}
        self._mix_position = 0         # `_mix_block()` 實際用的起點（callback 記時間軸用）
        self._stream_latency = 0.0     # 目前 stream 的輸出延遲（秒，PortAudio 回報）
        self._last_lead = 0.0          # 最近一個 block 從 callback 到出聲的時間（秒）
        self._underflows = 0
        self._underflows_at_open = 0   # 開這個 stream 時的累計 underflow 數
        self._latency_boost = 1.0      # 斷音後自動加大的倍數（見 `raise_latency_if_underrun()`）
        # seek 世代：seek 之後、新位置的聲音還沒出來之前，播放頭先停在目標位置
        self._seek_gen = 0
        self._seek_target = 0
        # 以下只有 UI 執行緒（`drain_audible_meters()`）會碰
        self._meter_cursor = 0
        self._meter_current: _AudibleBlock | None = None

    # ── 音軌資料／參數 ──────────────────────────────────

    def load_track(self, slot: str, samples: np.ndarray, source_sample_rate: int) -> None:
        """載入一軌完整PCM資料，內部統一成引擎的取樣率／聲道數。"""
        resampled = resample_linear(samples, source_sample_rate, self.sample_rate)
        resampled = _to_engine_channels(resampled).astype(np.float32, copy=False)
        with self._lifecycle_lock:
            existing = self._tracks.get(slot)
            self._tracks[slot] = _EngineTrack(
                samples=resampled,
                volume_db=existing.volume_db if existing else 0.0,
                muted=existing.muted if existing else False,
                offset_sec=existing.offset_sec if existing else 0.0,
                chain=existing.chain if existing else BUILTIN_CHAIN,
                vsts=existing.vsts if existing else {},
            )

    def track_source(self, slot: str) -> tuple[np.ndarray, int, float, bool] | None:
        """(原始音訊（已轉成引擎取樣率、兩聲道，處理前）, 偏移樣本數, 音量推桿 dB, 靜音嗎)；沒有這軌回傳 None。
        混音分析用（`ui.mix_analysis`：原始人聲判斷「在唱」、錄音檢查）。"""
        track = self._tracks.get(slot)
        if track is None:
            return None
        offset = int(round(track.offset_sec * self.sample_rate))
        return track.samples, offset, track.volume_db, track.muted

    def set_volume_db(self, slot: str, db: float) -> None:
        track = self._tracks.get(slot)
        if track is not None:
            track.volume_db = max(VOLUME_RANGE_DB[0], min(VOLUME_RANGE_DB[1], db))

    def set_muted(self, slot: str, muted: bool) -> None:
        track = self._tracks.get(slot)
        if track is not None:
            track.muted = muted

    def set_offset_sec(self, slot: str, offset: float) -> None:
        """offset可以是負值（代表這軌比全域時間0還早開始，播放到position0時會直接從
        軌道中段開始播，前面那段等於被跳過不播）。有意義的UX範圍由UI依目前音軌長度
        動態決定，這裡只做寬鬆的異常值保護。"""
        track = self._tracks.get(slot)
        if track is not None:
            track.offset_sec = max(-_OFFSET_SANITY_BOUND_SEC, min(_OFFSET_SANITY_BOUND_SEC, offset))

    def set_eq_params(self, slot: str, params: SurgicalEQParams | None) -> None:
        """套用（或更新）刪減EQ參數。`params=None`表示略過EQ處理（不建立/移除處理器）。"""
        track = self._tracks.get(slot)
        if track is None:
            return
        if params is None:
            track.eq = None
            return
        if track.eq is None:
            track.eq = SurgicalEQ(self.sample_rate)
        track.eq.set_params(params)

    def set_compressor_params(self, slot: str, params: Compressor1176Params | None) -> None:
        """套用（或更新）1176風格壓縮器參數，跟`set_eq_params()`同一套模式。
        `params=None`表示略過壓縮處理。"""
        track = self._tracks.get(slot)
        if track is None:
            return
        if params is None:
            track.compressor = None
            return
        if track.compressor is None:
            track.compressor = Compressor1176(self.sample_rate)
        track.compressor.set_params(params)

    def get_gain_reduction_db(self, slot: str) -> float:
        """這一軌壓縮器最近一次處理的平均增益削減量(dB)，給UI的GR VU錶輪詢用；
        沒有套用壓縮器（或壓縮器電源關閉）時是0。"""
        track = self._tracks.get(slot)
        if track is None or track.compressor is None:
            return 0.0
        return track.compressor.gain_reduction_db()

    def set_deesser_params(self, slot: str, params: DeEsserParams | None) -> None:
        """套用（或更新）De-Esser（去齒音，流程3）參數，跟`set_eq_params()`／
        `set_compressor_params()`同一套模式。`params=None`表示略過去齒處理。"""
        track = self._tracks.get(slot)
        if track is None:
            return
        if params is None:
            track.deesser = None
            return
        if track.deesser is None:
            track.deesser = DeEsser(self.sample_rate)
        track.deesser.set_params(params)

    def get_deesser_reduction_db(self, slot: str) -> float:
        """這一軌 De-Esser 最近一次處理的最大瞬時衰減量(dB)，給UI的「衰減」錶輪詢用；
        沒有套用 De-Esser（或旁通）時是 0。"""
        track = self._tracks.get(slot)
        if track is None or track.deesser is None:
            return 0.0
        return track.deesser.gain_reduction_db()

    def get_deesser_output_level_db(self, slot: str) -> float:
        """這一軌 De-Esser 輸出（去齒之後、音量推桿之前）的最近峰值電平(dBFS)，
        給UI的「音量」錶輪詢用；沒有套用 De-Esser 時回傳 MIN_LEVEL_DB。"""
        track = self._tracks.get(slot)
        if track is None or track.deesser is None:
            return MIN_LEVEL_DB
        return track.deesser.output_level_db()

    def get_deesser_emphasis_db(self, slot: str) -> float:
        """這一軌 De-Esser 最近一次偵測到的最大「齒音頻段相對電平」(dB)。純診斷用
        （開發者視窗 De-Esser 模式）；沒有 De-Esser／旁通時回傳哨兵值 DEESS_NA_DB。"""
        track = self._tracks.get(slot)
        if track is None or track.deesser is None:
            return DEESS_NA_DB
        return track.deesser.emphasis_db()

    def get_deesser_sc_level_db(self, slot: str) -> float:
        """這一軌 De-Esser 最近一次齒音側鏈的最大絕對電平(dB)。純診斷用；沒有
        De-Esser／旁通時回傳哨兵值 DEESS_NA_DB。"""
        track = self._tracks.get(slot)
        if track is None or track.deesser is None:
            return DEESS_NA_DB
        return track.deesser.sc_level_db()

    def set_modify_eq_params(self, slot: str, params: ModifyEQParams | None) -> None:
        """套用（或更新）修飾EQ（流程5，訊號鏈最後一段效果器）參數，跟
        `set_eq_params()` 同一套模式。`params=None` 表示略過修飾EQ 處理。"""
        track = self._tracks.get(slot)
        if track is None:
            return
        if params is None:
            track.modify_eq = None
            return
        if track.modify_eq is None:
            track.modify_eq = ModifyEQ(self.sample_rate)
        track.modify_eq.set_params(params)

    def set_la2a_params(self, slot: str, params: LA2AParams | None) -> None:
        """套用（或更新）LA-2A 光學壓縮器（流程6，訊號鏈最後一段效果器）參數，跟
        `set_eq_params()`／`set_compressor_params()` 同一套模式。`params=None` 表示
        略過 LA-2A 處理。"""
        track = self._tracks.get(slot)
        if track is None:
            return
        if params is None:
            track.la2a = None
            return
        if track.la2a is None:
            track.la2a = LA2A(self.sample_rate)
        track.la2a.set_params(params)

    def get_la2a_reduction_db(self, slot: str) -> float:
        """這一軌 LA-2A 最近一次處理的最大瞬時增益衰減量(dB)，給UI的「增益衰減」
        錶輪詢用；沒有套用 LA-2A（或旁通）時是 0。"""
        track = self._tracks.get(slot)
        if track is None or track.la2a is None:
            return 0.0
        return track.la2a.gain_reduction_db()

    def get_la2a_output_level_db(self, slot: str) -> float:
        """這一軌 LA-2A 輸出（壓縮之後、音量推桿之前）的最近峰值電平(dBFS)，給UI
        的「輸出電平」錶輪詢用；沒有套用 LA-2A 時回傳 MIN_LEVEL_DB。"""
        track = self._tracks.get(slot)
        if track is None or track.la2a is None:
            return MIN_LEVEL_DB
        return track.la2a.output_level_db()

    def set_reverb_params(self, slot: str, params: ReverbParams | None) -> None:
        """套用（或更新）Reverb（流程4，旁通軌道 send/return）參數，跟`set_eq_params()`
        同一套模式。`params=None` 表示略過 Reverb 處理（連殘響尾巴一起丟掉）。切換空間類型
        時新的卷積器在這裡（UI 執行緒）先建好，audio callback 下一個 block 才換過去。"""
        track = self._tracks.get(slot)
        if track is None:
            return
        if params is None:
            track.reverb = None
            track.tail_next_pos = None
            return
        if track.reverb is None:
            track.reverb = Reverb(self.sample_rate, params, block_size=self.blocksize)
        else:
            track.reverb.set_params(params)

    def set_saturation_params(self, slot: str, params: SaturationParams | None) -> None:
        """套用（或更新）Saturation 飽和參數（2026-10-24，預設在 Reverb 之後），跟
        `set_eq_params()` 同一套模式。`params=None` 表示略過飽和處理。"""
        track = self._tracks.get(slot)
        if track is None:
            return
        if params is None:
            track.saturation = None
            return
        if track.saturation is None:
            track.saturation = Saturator(self.sample_rate, params)
        else:
            track.saturation.set_params(params)

    # ── 處理順序／VST ───────────────────────────────────

    def chain_order(self, slot: str) -> tuple:
        track = self._tracks.get(slot)
        return track.chain if track is not None else BUILTIN_CHAIN

    def set_chain_order(self, slot: str, keys) -> None:
        """改處理順序（UI 拖曳分頁），清洗規則見 `normalize_chain()`（順序只是排列，不會因此移除
        處理器）。"""
        track = self._tracks.get(slot)
        if track is None:
            return
        track.chain = tuple(normalize_chain(keys, list(track.vsts)))

    def add_vst(self, slot: str, key: str, processor, index: int | None = None) -> None:
        """把一個 VST 處理器（`ui.vst_host.VstProcessor`）加進這軌的處理順序（預設加在最後）。
        先放進字典、再換順序 tuple：callback 看到新順序時字典裡一定已經有它。"""
        track = self._tracks.get(slot)
        if track is None or not is_vst_key(key):
            return
        track.vsts[key] = processor
        if key not in track.chain:
            order = list(track.chain)
            order.insert(len(order) if index is None else max(0, min(index, len(order))), key)
            track.chain = tuple(order)

    def remove_vst(self, slot: str, key: str) -> None:
        """移除一個 VST：先從順序拿掉、再從字典拿掉（callback 正在用的那個 block 手上還有參照，
        處理完才會被回收）。"""
        track = self._tracks.get(slot)
        if track is None:
            return
        track.chain = tuple(k for k in track.chain if k != key)
        track.vsts.pop(key, None)

    def vst_processor(self, slot: str, key: str):
        track = self._tracks.get(slot)
        return track.vsts.get(key) if track is not None else None

    # ── 播放控制 ────────────────────────────────────────

    def play(self) -> None:
        with self._lifecycle_lock:
            if self._playing:
                return
            if sd is None:
                raise PlaybackEngineError("這台機器沒有音訊輸出模組（sounddevice未安裝）")
            # 上一輪播到結尾自動停止（`CallbackStop`）時 stream 還留著沒關；重新初始化
            # PortAudio 之前一定要先關掉，不然殘留的指標會失效。
            self._close_stream_locked()
            self._reset_audible()
            self._open_stream_locked()
            self._playing = True

    def follows_system_default(self) -> bool:
        """是否跟隨 Windows 的預設輸出（沒有指定特定裝置）。"""
        return self.device is None

    def restart_on_default_change(self) -> bool:
        """播放中、且跟隨系統預設輸出時，把 stream 搬到「現在的」系統預設裝置，播放位置
        不變（中間會有一小段空檔）。回傳有沒有真的重開；沒在播放或指定了特定裝置就什麼
        都不做。重開失敗會丟 `PlaybackEngineError`，此時引擎已經停止播放。"""
        with self._lifecycle_lock:
            if not self._playing or self.device is not None:
                return False
            self._close_stream_locked()
            try:
                self._open_stream_locked()
            except PlaybackEngineError:
                self._playing = False
                raise
            return True

    def raise_latency_if_underrun(self) -> bool:
        """UI 執行緒定期呼叫的安全網：這個 stream 開起來之後已經斷音（output underflow）
        `UNDERRUN_RESTART_COUNT` 次以上，就把輸出延遲加大 `LATENCY_BOOST_STEP` 倍並重開 stream
        （播放位置不變，中間會有一小段空檔），之後就不容易再斷。已經到 `MAX_OUTPUT_LATENCY_SEC`
        就不再加。回傳有沒有重開；重開失敗會丟 `PlaybackEngineError`，此時引擎已經停止播放。"""
        with self._lifecycle_lock:
            if not self._playing:
                return False
            if self._underflows - self._underflows_at_open < UNDERRUN_RESTART_COUNT:
                return False
            if self._effective_latency() >= MAX_OUTPUT_LATENCY_SEC:
                self._underflows_at_open = self._underflows  # 已經最大了，不要每次輪詢都進來
                return False
            self._latency_boost *= LATENCY_BOOST_STEP
            self._close_stream_locked()
            try:
                self._open_stream_locked()
            except PlaybackEngineError:
                self._playing = False
                raise
            return True

    def _effective_latency(self) -> float:
        """實際要求的輸出延遲：Buffer Size 決定的值 × 斷音後的自動加大倍數（上限
        `MAX_OUTPUT_LATENCY_SEC`；Buffer Size 本身就比上限大的話照 Buffer Size）。"""
        boosted = min(MAX_OUTPUT_LATENCY_SEC, self.output_latency * self._latency_boost)
        return max(self.output_latency, boosted)

    def _open_stream_locked(self) -> None:
        if self.device is None:
            _refresh_portaudio()  # 跟隨系統預設：每次開 stream 前重新問一次現在的預設是哪個
        self._underflows_at_open = self._underflows
        try:
            self._stream = sd.OutputStream(
                samplerate=self.sample_rate,
                blocksize=self.blocksize,
                device=self.device,
                channels=ENGINE_CHANNELS,
                dtype="float32",
                latency=self._effective_latency(),
                callback=self._callback,
            )
            self._stream_latency = float(self._stream.latency)
            self._last_lead = self._stream_latency
            self._stream.start()
        except Exception as exc:  # noqa: BLE001 - 一律轉成使用者看得懂的錯誤，不整個崩潰
            self._stream = None
            raise PlaybackEngineError(f"無法開啟音訊輸出裝置（{exc}）") from exc

    def pause(self) -> None:
        # `stream.stop()` 會等輸出緩衝裡的聲音播完才返回，所以暫停後「已出聲」的位置就是
        # `_position`，繼續播放時聲音（含 Reverb 尾巴）是連續的。
        with self._lifecycle_lock:
            self._stop_stream_locked()
            self._reset_audible()

    def stop(self) -> None:
        with self._lifecycle_lock:
            self._stop_stream_locked()
            self._reset_audible()
            self._position = 0
            self._tail_end_frame = None

    def _stop_stream_locked(self) -> None:
        self._playing = False
        self._close_stream_locked()

    def _close_stream_locked(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:  # noqa: BLE001 - 關閉階段的例外不影響使用者，忽略即可
                pass
            self._stream = None

    def is_playing(self) -> bool:
        return self._playing

    def position_seconds(self) -> float:
        """目前播放位置（秒）。夾在 `total_seconds()` 以內：結尾的殘響緩衝期間位置其實已經
        超過全曲長度，但對 UI 來說播放頭停在最右邊、時間顯示「全長 / 全長」才合理。"""
        total_frames = int(round(self.total_seconds() * self.sample_rate))
        return min(self._position, total_frames) / self.sample_rate

    def seek(self, seconds: float) -> None:
        """把播放位置移到指定秒數（夾在 [0, total_seconds()] 之間）。不管目前是播放中還是
        暫停都能呼叫：播放中會直接接著從新位置繼續播，暫停中則等下次按播放才會生效。
        單一int屬性的原子寫入（CPython GIL保證），不用額外上鎖，跟其他簡單setter一致。
        seek 也會結束結尾的殘響緩衝（位置換了，舊尾巴本來就會被 `_mix_block()` 清掉）。
        播放中 seek 時，輸出緩衝裡還有一小段舊位置的聲音要播完；這段期間
        `audible_position_seconds()` 停在目標位置（先寫 `_position` 再推進世代，callback 先讀
        世代再讀位置，最差只會讓一個 block 被當成舊世代、多停一個 block）。"""
        target = max(0.0, min(self.total_seconds(), seconds))
        frame = int(round(target * self.sample_rate))
        self._seek_target = frame
        self._position = frame
        self._seek_gen += 1
        self._tail_end_frame = None

    def total_frames(self) -> int:
        return int(round(self.total_seconds() * self.sample_rate))

    def total_seconds(self) -> float:
        if not self._tracks:
            return 0.0
        # 每軌用 max(0, ...) 先夾過：offset是負值、整軌都落在position 0之前結束的話，
        # 那軌實際上完全不會被播出來，不該讓它把 total_seconds 拉成負的。
        return max(
            (
                max(0.0, track.offset_sec + track.samples.shape[0] / self.sample_rate)
                for track in self._tracks.values()
            ),
            default=0.0,
        )

    def get_level_db(self, slot: str) -> float:
        """最近算出來的那個 block 的輸出電平（post-gain，靜音或沒訊號時回傳 MIN_LEVEL_DB）。
        這是「已經算到」的值、比聲音早一個輸出延遲，UI 的電平表要用 `drain_audible_meters()`。"""
        return self._levels.get(slot, MIN_LEVEL_DB)

    # ── 「已出聲」時間軸：UI 只讀這裡，顯示才會跟聲音同步（見模組說明） ──────

    def _reset_audible(self) -> None:
        """播放開始／停止時清掉時間軸（stream 已經關了或還沒開，沒有 callback 在寫）。頻譜分接頭裡的舊聲音也清掉
        （seek 之後重新播放，第一格頻譜才不會混到舊位置）。"""
        self._audible.clear()
        self._meter_current = None
        for tap in self._spectrum_taps.values():
            tap.clear()

    def _record_audible(self, t_start: float, time_info, start: int, frames: int, gen: int,  # noqa: ANN001
                        meters: dict | None = None) -> None:
        """callback 執行緒：記下這個 block 何時出聲＋錶數值。

        出聲時間＝callback 開始的 `perf_counter()` ＋（PortAudio 的 `outputBufferDacTime −
        currentTime`）。用差值而不是直接用 `outputBufferDacTime`，就不用假設 PortAudio 的時鐘
        跟 `perf_counter()` 同源（Windows 上實測同源，差 <0.1ms）。MME 的這個值用 WASAPI
        loopback 驗證過誤差 <1ms；有些 API（DirectSound／WASAPI）回報的值明顯偏小（只有
        stream.latency 的零頭），這時改用 stream.latency。單元測試直接呼叫 callback 時
        `time_info` 是 None：當作立刻出聲（沒有 stream 時 `_stream_latency` 是 0）。"""
        lead = self._stream_latency
        if time_info is not None:
            try:
                measured = float(time_info.outputBufferDacTime - time_info.currentTime)
            except (AttributeError, TypeError):
                measured = -1.0
            if 0.0 < measured < 2.0 and measured >= 0.5 * self._stream_latency:
                lead = measured
        self._last_lead = lead
        self._block_seq += 1
        self._audible.append(_AudibleBlock(self._block_seq, t_start + lead, start, frames, gen,
                                           self._block_meters if meters is None else meters))

    def audible_position_seconds(self, now: float | None = None) -> float:
        """「現在耳朵聽到的」播放位置（秒），給播放頭／時間文字用。`position_seconds()` 是
        已經算到的位置，播放中會比聲音超前一個輸出延遲。

        - 沒在播放（時間軸是空的）：就是 `position_seconds()`。
        - 剛按播放、第一個 block 還在緩衝裡：停在即將出聲的位置。
        - 播放中 seek、新位置的聲音還沒出來：停在 seek 目標。"""
        if now is None:
            now = time.perf_counter()
        blocks = list(self._audible)
        total_frames = int(round(self.total_seconds() * self.sample_rate))
        if not blocks:
            return min(self._position, total_frames) / self.sample_rate
        gen = self._seek_gen
        i = bisect_right(blocks, now, key=lambda b: b.t) - 1
        if i >= 0:
            b = blocks[i]
            if b.gen == gen:
                pos = b.start + min(b.frames, int((now - b.t) * self.sample_rate))
            else:
                pos = self._seek_target
        else:
            pos = blocks[0].start if blocks[0].gen == gen else self._seek_target
        return max(0, min(pos, total_frames)) / self.sample_rate  # 有延遲補償時 block 起點可能是負的

    def drain_audible_meters(self, now: float | None = None) -> dict | None:
        """給 UI 的錶用（**只能有一個地方呼叫**，它會記住讀到哪）：自上次呼叫以來「已經開始
        出聲」的所有 block 的錶數值，同一欄位取最大值（兩次輪詢之間的短促峰值才不會漏掉）。
        key 是 `(METER_*, slot)`；某欄位不在裡面＝那段期間該處理器沒有在處理（沒訊號）。

        這段期間沒有新的 block 開始出聲（輪詢比 block 快）：回傳目前還在出聲的那個 block 的
        數值（錶維持住，不會在 block 之間掉下來閃爍）。沒有任何 block 在出聲（還沒開始出聲、
        已經播完、暫停）回傳 None，UI 讓錶自然落下。"""
        if now is None:
            now = time.perf_counter()
        blocks = list(self._audible)
        if not blocks:
            return None
        agg: dict | None = None
        last: _AudibleBlock | None = None
        first_new = bisect_right(blocks, self._meter_cursor, key=lambda b: b.seq)
        for b in blocks[first_new:]:
            if b.t > now:
                break
            last = b
            if agg is None:
                agg = dict(b.meters)
            else:
                for key, value in b.meters.items():
                    if key not in agg or value > agg[key]:
                        agg[key] = value
        if last is not None:
            self._meter_cursor = last.seq
            self._meter_current = last
            return agg
        cur = self._meter_current
        if cur is None:
            return None
        still_sounding = now < cur.t + cur.frames / self.sample_rate + 0.02 or blocks[-1].t > now
        return cur.meters if still_sounding else None

    def is_output_active(self, now: float | None = None) -> bool:
        """播放中，或已經自然播完、但最後幾個 block 還在輸出緩衝裡沒出完聲。UI 用這個決定
        什麼時候把播放鈕切回「播放」、停止輪詢——跟聲音真的停下來的時間一致。"""
        if self._playing:
            return True
        blocks = self._audible
        if self._stream is None or not blocks:
            return False  # 沒有 stream＝沒有東西在輸出緩衝裡（單元測試直接呼叫 callback 也是這樣）
        if now is None:
            now = time.perf_counter()
        last = blocks[-1]
        return now < last.t + last.frames / self.sample_rate

    def plugin_latency_seconds(self) -> float:
        """延遲補償的整體延遲（VST 延遲加總最大的那軌，秒）。所有音軌都延後這麼多對齊，所以聽起來
        沒有錯位，只是整首晚這麼一點點出聲（播放頭已經算進去）。"""
        return self._pdc_frames / self.sample_rate

    def output_latency_seconds(self) -> float:
        """最近一個 block 從 callback 算好到真的出聲的時間（秒）；沒在播放時是 stream 回報的
        輸出延遲（還沒開過 stream 是 0）。給開發者視窗看。"""
        return self._last_lead

    def underflow_count(self) -> int:
        """這個引擎開過的 stream 累計發生過幾次 output underflow（輸出緩衝被播空＝斷音）。"""
        return self._underflows

    def spectrum_tap(self, slot: str, key: str) -> SpectrumTap:
        """在 `slot` 這軌的處理器 `key`（例如 "eq"）處理完的地方接一個頻譜分接頭（同一個只建一次）。之後那個處理器
        有跑的 block，輸出都會寫進去，錶數值多一欄 `(METER_SPECTRUM, slot, key)`。給 EQ 曲線圖的即時頻譜用。"""
        tap = self._spectrum_taps.get((slot, key))
        if tap is None:
            tap = SpectrumTap(self.sample_rate)
            taps = dict(self._spectrum_taps)
            taps[(slot, key)] = tap
            self._spectrum_taps = taps
        return tap

    # ── 匯出音訊（離線渲染） ─────────────────────────────

    def offline_copy(self, blocksize: int | None = None) -> "PlaybackEngine":
        """匯出音訊用的一份獨立引擎：同樣的音軌（資料共用、不複製）、音量推桿／靜音／偏移、處理順序，但**沒有任何
        處理器**——呼叫端用 `set_*_params()`／`add_vst()` 掛上（全新的狀態，跟從 0 秒開始播一樣）。不開音效裝置、
        主音量 1.0。原本的引擎完全不受影響。"""
        copy = PlaybackEngine(sample_rate=self.sample_rate, blocksize=blocksize or self.blocksize, master_volume=1.0)
        for slot, track in self._tracks.items():
            copy._tracks[slot] = _EngineTrack(
                samples=track.samples, volume_db=track.volume_db, muted=track.muted,
                offset_sec=track.offset_sec, chain=track.chain,
            )
        return copy

    def offline_blocks(self, max_tail_sec: float = END_BUFFER_SEC):
        """從 0 秒照順序算到結尾，一段一段產生跟「內容時間」對齊的輸出（float32，(frames, 2)，沒有經過主音量、
        沒有削波）。全部接起來的第 n 個樣本＝內容的第 n 個樣本：
        - 延遲補償：有延遲的 VST 時整個輸出晚 `pdc` 個樣本 → 開頭丟掉這麼多、結尾多算這麼多把延遲線放完；
        - 全曲結尾之後 Reverb／VST 的尾巴還在就繼續餵零（`tail_pending()`），最多再算 `max_tail_sec` 秒。
        長度至少 `total_frames()`；尾巴後面安靜的部分由呼叫端剪。只給離線引擎用（不能跟播放同時跑）。"""
        total = self.total_frames()
        limit = total + int(round(max_tail_sec * self.sample_rate))
        frames = self.blocksize
        self.seek(0.0)
        skip: int | None = None
        while True:
            mix = self._mix_block(frames, monitor=False)
            self._position += frames
            if skip is None:
                skip = self._pdc_frames  # 第一個 block 就知道整體延遲（VST 回報的延遲在匯出期間不會變）
            drop = min(skip, frames)
            skip -= drop
            if drop < frames:
                yield mix[drop:]
            content_end = self._position - self._pdc_frames  # 已經產生到內容的哪裡
            if content_end >= total and (content_end >= limit or not self.tail_pending()):
                return

    def block_meters(self) -> dict:
        """剛算完的那個 block 各處理器的錶（`METER_*` key，例如 `(METER_LA2A_GR, "vocal")`）。給離線引擎用：
        `offline_blocks()` 每產生一段之後讀，就是那一段的值（混音分析量效果器實際壓了多少）。"""
        return dict(self._block_meters)

    def tail_pending(self) -> bool:
        """有沒有任何一軌的 Reverb／VST 尾巴還在響。"""
        return self._reverb_tail_pending() or self._vst_tail_pending()

    def invalidate_continuity(self) -> None:
        """下一個 block 當作位置不連續（有尾巴的處理器清掉狀態、延遲線清空）。匯出用的是同一個 VST 插件實體，
        匯出完插件裡留著的是歌曲結尾的狀態，不能接著串進下一次播放。"""
        for track in self._tracks.values():
            track.tail_next_pos = None
        self._pdc_next_pos = None

    # ── 混音核心 ────────────────────────────────────────

    def _mix_block(self, frames: int, monitor: bool = True) -> np.ndarray:
        """算出從目前 position 開始、長度 frames 的混音結果（不會推進 position，方便單元測試重複呼叫）。
        順便更新 self._levels（每軌post-gain的峰值），並把這個 block 各錶的數值收進
        `self._block_meters`（只收這個 block 真的跑過的處理器，給 `_callback()` 排進「已出聲」時間軸）。
        `monitor=False`（匯出音訊）：不乘主音量、不削波。算的期間這條執行緒把 denormal 當 0（見模組說明）。"""
        saved = _denormals_off()
        try:
            return self._mix_block_body(frames, monitor)
        finally:
            _restore_denormals(saved)

    def _mix_block_body(self, frames: int, monitor: bool) -> np.ndarray:
        mix = np.zeros((frames, ENGINE_CHANNELS), dtype=np.float32)
        position = self._position  # 只讀一次：UI 執行緒隨時可能 seek()，同一個 block 內不能前後不一致
        self._mix_position = position
        meters: dict = {}
        # 延遲補償（PDC）：每軌 VST 的延遲加總，延遲最大的那軌決定整體延遲，其他軌延後補齊差額
        tracks = list(self._tracks.items())
        latencies = {slot: self._track_latency(track) for slot, track in tracks}
        pdc = max(latencies.values(), default=0)
        self._pdc_frames = pdc
        pdc_reset = self._pdc_next_pos != position  # 位置不連續：延遲線裡舊位置的聲音丟掉
        self._pdc_next_pos = position + frames
        for slot, track in tracks:
            if track.muted:
                track.pdc_buf = None  # 靜音立刻生效，不把延遲線裡剩的聲音放完
                rendered = None
            else:
                rendered = self._render_track(slot, track, position, frames, meters)
            comp = pdc - latencies[slot]
            if not track.muted and (comp > 0 or track.pdc_buf is not None):
                full = np.zeros((frames, ENGINE_CHANNELS), dtype=np.float32)
                if rendered is not None:
                    seg, dst_start, dst_end = rendered
                    full[dst_start:dst_end] = seg
                rendered = (self._pdc_delay(track, full, comp, pdc_reset), 0, frames)
            if rendered is None:
                self._levels[slot] = MIN_LEVEL_DB
                meters[(METER_LEVEL, slot)] = MIN_LEVEL_DB
                continue
            segment, dst_start, dst_end = rendered
            mix[dst_start:dst_end] += segment
            peak = float(np.abs(segment).max()) if segment.size else 0.0
            level = float(20.0 * np.log10(peak)) if peak > 1e-6 else MIN_LEVEL_DB
            self._levels[slot] = level
            meters[(METER_LEVEL, slot)] = level

        self._block_meters = meters
        if monitor:
            mix *= self.master_volume
            np.clip(mix, -1.0, 1.0, out=mix)
        return mix

    @staticmethod
    def _track_latency(track: _EngineTrack) -> int:
        """這軌處理順序裡所有 VST 回報的延遲加總（樣本數）。旁通的 VST 也算（旁通時乾訊號照樣延遲，
        見 `VstProcessor`），開關切換時整體延遲才不會變。內建效果器都沒有延遲。"""
        total = 0
        vsts = track.vsts
        for key in track.chain:
            if is_vst_key(key):
                vst = vsts.get(key)
                if vst is not None:
                    total += vst.latency_samples
        return total

    @staticmethod
    def _pdc_delay(track: _EngineTrack, block: np.ndarray, delay: int, reset: bool) -> np.ndarray:
        """這軌的輸出延後 `delay` 個樣本（延遲補償）。延遲改變時：變長＝補一段靜音、變短＝跳過最舊的
        （加／移除 VST 那一下會有一個小空隙或跳一下，跟 DAW 一樣）。"""
        buf = track.pdc_buf
        channels = block.shape[1]
        if reset or buf is None or buf.shape[1] != channels:
            buf = np.zeros((delay, channels), np.float32)
        elif buf.shape[0] < delay:
            buf = np.concatenate([np.zeros((delay - buf.shape[0], channels), np.float32), buf])
        elif buf.shape[0] > delay:
            buf = buf[buf.shape[0] - delay:]
        ext = np.concatenate([buf, block])
        n = block.shape[0]
        track.pdc_buf = ext[n:] if delay > 0 else None
        return ext[:n]

    def _render_track(self, slot: str, track: _EngineTrack, position: int, frames: int,
                      meters: dict) -> tuple[np.ndarray, int, int] | None:
        """一軌這個 block 的輸出（處理鏈＋音量推桿之後）：(segment, dst_start, dst_end)，segment 放在
        block 的 [dst_start, dst_end)；完全落在音軌範圍外、也沒有尾巴要響的話回傳 None。"""
        if track.samples.shape[0] == 0:
            return None
        offset_frames = int(round(track.offset_sec * self.sample_rate))
        rel = position - offset_frames  # 這個block在track本地座標系的起點
        # 照處理順序排好這個 block 要跑的處理器（順序 tuple 只讀一次：UI 隨時可能拖曳換順序）
        procs = [(key, self._processor_for(track, key)) for key in track.chain]
        procs = [(key, proc) for key, proc in procs if proc is not None]
        # 第一個「有尾巴」的處理器（Reverb／VST）：從它開始吃整個 block、人聲播完後從它開始餵零
        first_tail = next((i for i, (key, _p) in enumerate(procs) if _has_tail(key)), None)
        continuous = track.tail_next_pos == position
        tail_only = False  # 人聲已經播完、只剩殘響／延遲類處理器的尾巴還在響
        if rel + frames <= 0 or rel >= track.samples.shape[0]:
            # 位置連續、尾巴還在響：人聲播完之後（一般情況），或循環播放接回開頭、這軌還沒開始的那段（結尾的尾巴疊到開頭）
            if (
                first_tail is not None
                and continuous
                and any(proc.tail_active() for key, proc in procs[first_tail:] if _has_tail(key))
            ):
                tail_only = True
            else:
                return None  # 完全落在這軌音訊範圍之外
        elif first_tail is not None and not continuous:
            # 位置不連續（seek／停止後重播／靜音取消）：舊尾巴不能串進新位置
            for key, proc in procs[first_tail:]:
                if _has_tail(key):
                    proc.reset()

        gain = _gain_from_db(track.volume_db)
        taps = self._spectrum_taps
        if tail_only:
            segment = np.zeros((frames, ENGINE_CHANNELS), dtype=np.float32)
            dst_start, dst_end = 0, frames
            start_index = first_tail
        else:
            src_start = max(rel, 0)
            src_end = min(rel + frames, track.samples.shape[0])
            dst_start = src_start - rel
            dst_end = dst_start + (src_end - src_start)
            segment = track.samples[src_start:src_end]
            start_index = 0

        for index in range(start_index, len(procs)):
            key, proc = procs[index]
            if index == first_tail and (dst_start, dst_end) != (0, frames):
                # 有尾巴的處理器要吃整個 block（人聲範圍之外補零，尾巴才會在人聲結束／還沒
                # 開始的那段繼續響），所以先補成 frames 長再整段處理。
                padded = np.zeros((frames, ENGINE_CHANNELS), dtype=np.float32)
                padded[dst_start:dst_end] = segment
                segment = padded
                dst_start, dst_end = 0, frames
            # Reverb 是旁通軌道：乾訊號原封不動，send → pre-delay → 混響 → 混回來（見 effects.py）
            segment = proc.process(segment)
            if key == "compressor":
                meters[(METER_COMP_GR, slot)] = proc.gain_reduction_db()
            elif key == "deesser":
                meters[(METER_DEESS_GR, slot)] = proc.gain_reduction_db()
                meters[(METER_DEESS_LEVEL, slot)] = proc.output_level_db()
            elif key == "la2a":
                meters[(METER_LA2A_GR, slot)] = proc.gain_reduction_db()
                meters[(METER_LA2A_LEVEL, slot)] = proc.output_level_db()
                meters[(METER_LA2A_INPUT, slot)] = proc.input_level_db()
            tap = taps.get((slot, key)) if taps else None
            if tap is not None:
                tap.write(segment)
                meters[(METER_SPECTRUM, slot, key)] = tap.count
        if first_tail is not None:
            track.tail_next_pos = position + frames
        # 音量推桿在整條處理鏈之後，所以推桿／靜音對乾濕（含尾巴）一起生效
        return segment * gain, dst_start, dst_end

    @staticmethod
    def _processor_for(track: _EngineTrack, key: str):
        if is_vst_key(key):
            return track.vsts.get(key)
        if key in BUILTIN_CHAIN:
            return getattr(track, key)
        return None

    def _reverb_tail_pending(self) -> bool:
        """有沒有任何一軌的 Reverb 還有殘響尾巴會響（混響量 > 0、沒靜音、尾巴還沒結束）。"""
        return any(
            track.reverb is not None
            and not track.muted
            and not is_reverb_bypassed(track.reverb.params)
            and track.reverb.tail_active()
            for track in self._tracks.values()
        )

    def _vst_tail_pending(self) -> bool:
        """有沒有任何一軌的 VST 最近還有輸出（殘響／延遲類插件的尾巴）。"""
        return any(
            not track.muted and any(vst.tail_active() for vst in list(track.vsts.values()))
            for track in self._tracks.values()
        )

    def _callback(self, outdata, frames, time_info, status) -> None:  # noqa: ANN001 - sounddevice簽章固定
        """每個 block 混音、推進 position，播到結尾時自動停止。

        自然播到全曲結尾時，如果 Reverb 的殘響尾巴還在，不直接停，而是再多播
        `END_BUFFER_SEC` 秒（`_tail_end_frame`）：這段期間所有軌都已經過了結尾，
        `_mix_block()` 只剩 Reverb 的 `tail_only` 路徑在出聲，尾巴就能自然響完。
        只有「播放中跨過結尾」才會進入緩衝——從結尾位置重新按播放（`start` 已經在結尾之後）、
        沒有殘響尾巴（沒開 Reverb／尾巴早已結束）都跟以前一樣當場停；使用者按暫停走
        `pause()`，不經過這裡，也一樣當場停（緩衝中暫停再繼續，位置連續，尾巴接著響完）。

        循環播放（`loop`）時不會停：跨過結尾的 block 交給 `_loop_block()` 接回開頭，沒有上面的緩衝。

        每個 block 都記進「已出聲」時間軸（`_record_audible()`）：時間要在混音**之前**取，
        `outputBufferDacTime − currentTime` 是相對 callback 被叫的那一刻。"""
        t_start = time.perf_counter()
        if status is not None and getattr(status, "output_underflow", False):
            self._underflows += 1
        gen = self._seek_gen  # 先讀世代再讀位置（見 `seek()`）
        if self.loop:
            total_frames = int(round(self.total_seconds() * self.sample_rate))
            if total_frames > 0:
                if self._position >= total_frames:
                    self._wrap_to_start(total_frames)  # 剛好停在結尾（上一個 block 剛好播到結尾、seek 到最後）
                if self._position + frames > total_frames:
                    self._loop_block(outdata, frames, time_info, t_start, gen, total_frames)
                    return
        mix = self._mix_block(frames)
        start = self._mix_position
        outdata[:] = mix
        # 有延遲補償時，這個 block 出聲的其實是 `pdc` 個樣本之前的內容（所有音軌都延後了）：播放頭照
        # 內容的位置記。電平錶量的是延後之後的輸出，時間本來就對。
        self._record_audible(t_start, time_info, start - self._pdc_frames, frames, gen)
        self._position += frames
        total_frames = int(round(self.total_seconds() * self.sample_rate))
        if self.loop and total_frames > 0:
            return  # 循環播放：剛好播到結尾的話，下一個 callback 開頭接回 0（`_wrap_to_start()`），不停也不進緩衝

        end = self._tail_end_frame
        if end is not None and start < total_frames:
            # 殘留的緩衝旗標（緩衝中 seek 回前面、或 UI 執行緒剛好在這個 callback 之間 seek）：作廢
            end = self._tail_end_frame = None
        if end is None:
            if self._position < total_frames:
                return
            if start < total_frames:
                reverb_tail = self._reverb_tail_pending()
                if reverb_tail or self._vst_tail_pending() or self._pdc_frames > 0:
                    self._tail_end_frame = total_frames + int(round(END_BUFFER_SEC * self.sample_rate))
                    # 內建 Reverb：固定緩衝 END_BUFFER_SEC（既有行為）；只有 VST 的尾巴／延遲補償：
                    # 尾巴一安靜下來、延遲線也放完就停（EQ 類 VST 不要每次播完都多等 5 秒）
                    self._tail_buffer_fixed = reverb_tail
                    return
        elif self._position < end:
            if (
                self._tail_buffer_fixed or self._reverb_tail_pending() or self._vst_tail_pending()
                or self._position < total_frames + self._pdc_frames  # 延遲線裡最後一段還沒播完
            ):
                return

        if end is not None:
            self._position = total_frames  # 緩衝用完：位置收回結尾，跟沒有緩衝時停在結尾一致
        self._tail_end_frame = None
        self._playing = False
        raise sd.CallbackStop()

    def _wrap_to_start(self, total_frames: int) -> None:
        """循環播放接回開頭。從結尾接回 0 不算位置不連續：殘響／VST 的尾巴、延遲補償的延遲線照樣接著跑，
        結尾的尾巴會疊到開頭（跟 DAW 的循環一樣）。不是剛好從結尾接過來的（例如 seek 到超過結尾）照舊清掉。"""
        for track in self._tracks.values():
            if track.tail_next_pos == total_frames:
                track.tail_next_pos = 0
        if self._pdc_next_pos == total_frames:
            self._pdc_next_pos = 0
        self._tail_end_frame = None
        self._position = 0

    def _loop_block(self, outdata, frames: int, time_info, t_start: float, gen: int,  # noqa: ANN001
                    total_frames: int) -> None:
        """循環播放、這個 block 跨過全曲結尾：前段播到結尾、後段接著從 0 開始，同一個 block 裡無縫接上
        （不停 stream、不留空檔）。兩段各自記進「已出聲」時間軸，播放頭在接回去的那一刻跳回 0。"""
        n1 = total_frames - self._position
        first = self._mix_block(n1)
        start1, meters1 = self._mix_position, self._block_meters
        if self._seek_gen == gen:  # 這段期間 UI 剛好 seek 了的話，後段照 seek 的位置接
            self._wrap_to_start(total_frames)
        second = self._mix_block(frames - n1)
        outdata[:n1] = first
        outdata[n1:] = second
        self._record_audible(t_start, time_info, start1 - self._pdc_frames, n1, gen, meters1)
        self._record_audible(t_start + n1 / self.sample_rate, time_info, self._mix_position - self._pdc_frames,
                             frames - n1, gen)
        self._position += frames - n1
