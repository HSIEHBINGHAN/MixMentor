"""
AI 混音建議第 3 步（2026-10-30；整體規劃見 AI_MIX_ADVISOR_PLAN.md）：要送給 AI 的內容、AI 回覆的解析、存進專案的格式。
不碰 Qt（對話視窗在 `ui/pages/ai_chat.py`）。

送給 AI 的東西（**不送音訊**）：
1. `MixAnalysis.prompt_text()`：MixMentor 自己量的七個面向＋錄音檢查（`ui.mix_analysis`）；
2. `state_text()`：目前的混音設定（`Step2Workspace.get_state()` 轉成面板上的單位，例如去齒強度 0.31 → 31）；
3. `catalog_text()`：MixMentor 能調的控制和範圍。**從程式常數產生**（`ui.effects`／`ui.playback_engine`），
   效果器改了範圍這裡自動跟著變，AI 不會建議調不到的東西。每個控制有一個代號 `effect.param`，
   AI 回覆裡用同一個代號，對話視窗的「帶我去調」照代號找到面板上的控制；
4. 學員有沒有開「引導教學模式」（開著＝初學者，名詞要順便解釋）。

AI 回覆：請它只回一個 JSON（`{"summary", "suggestions": [{effect, param, value, why, how}]}`），模型支援結構化輸出時
另外送 `ADVICE_RESPONSE_FORMAT`。`parse_advice()` 容忍多餘的文字／```json 圍欄；完全看不懂就回傳 None，
對話視窗改成直接顯示文字。追問（`followup_message()`）請它用一般文字回答。

存進專案（`AdviceRecord`，專案檔的 `ai_advice` 欄位）：只存最近一次的分析結果和建議，不存整段對話
（使用者 2026-10-29 的決定）。
"""

from __future__ import annotations

import json
import math
import re
import time
from dataclasses import dataclass, field

from .effects import (
    ATTACK_FREQ_RANGE_HZ,
    ATTACK_RANGE_MS,
    EQ_GAIN_RANGE_DB,
    EQ_Q_RANGE,
    HIGHPASS_RANGE_HZ,
    INPUT_GAIN_RANGE_DB,
    LA2A_COMPRESS_RATIO,
    LA2A_GAIN_RANGE_DB,
    LA2A_THRESHOLD_RANGE_DB,
    MODIFY_EQ_BANDS,
    MODIFY_EQ_GAIN_RANGE_DB,
    MODIFY_EQ_Q_RANGE,
    MUD_FREQ_RANGE_HZ,
    NASAL_FREQ_RANGE_HZ,
    OUTPUT_GAIN_RANGE_DB,
    RATIO_LABELS,
    RELEASE_RANGE_MS,
    REVERB_PRE_DELAY_RANGE_MS,
    REVERB_TYPE_LABELS,
    SATURATION_TAPE_BAND_HZ,
    SATURATION_TUBE_BAND_HZ,
    SURGICAL_EQ_NODE_NAMES,
    ModifyEQParams,
    SaturationParams,
    SurgicalEQParams,
    eq_neighbor_limits,
    low_band,
)
from .mix_analysis import RESONANCE_WARN_DB, STATUS_LABELS, MixAnalysis
from .playback_engine import BUILTIN_CHAIN, VOLUME_RANGE_DB, VST_KEY_PREFIX

ADVICE_VERSION = 1
MAX_SUGGESTIONS = 3
# 推理型的免費模型會先「想」一段（也算在 max_tokens 裡），給寬一點。2026-12-01 4000 → 8000：使用者回報聊天室只顯示一段
# 沒寫完的 JSON，用真金鑰實驗（範例歌曲、Nemotron 3.5 Super VL、effort low，開／關引導教學模式各 5 次）：4000 時被截斷
# 開 5／5、關 3／5（想的部分平均 3988／3385，10 月實測只有 1761）；8000 時 0／10，想 3227～5122、總共最多 5353 token，
# 每次 36～77 秒（開／關的思考量差不多：4259／4233，4000 那次的差別是剛好卡在上限附近）。
ADVICE_MAX_TOKENS = 8000
FOLLOWUP_MAX_TOKENS = 2500
MAX_FOLLOWUP_TURNS = 6        # 追問最多帶最近幾輪（一問一答算一輪）
# 推理型模型（`FreeModel.reasoning`）的思考量。2026-10-30 用真金鑰實測 Nemotron 3.5 Super VL（甲乙丙丁專案、提示 4677 token）：
# 不設 → 想到 4000 token 用完、內容是空的（75 秒）；effort low → 17 秒、想 1761 token、建議正確；關掉 → 3 秒，但說明裡
# 會寫出代號、用詞較差。所以用 low，被截斷（finish_reason "length"、內容空的）時再用 off 問一次。
REASONING_LOW = {"effort": "low"}
REASONING_OFF = {"enabled": False}

# ── MixMentor 能調的控制（代號 effect.param） ─────────

EFFECT_LABELS = {
    "mixer": "音量推桿",
    "eq": "刪減EQ",
    "compressor": "1176 壓縮",
    "deesser": "去齒音",
    "modify_eq": "修飾EQ",
    "la2a": "LA-2A",
    "reverb": "Reverb",
    "saturation": "飽和",
}
# 跟刪減EQ 曲線上的名字一致（`effects.SURGICAL_EQ_NODE_NAMES`；2026-12-01 起是 Band 1～4，以前是「聲音貼耳度/混濁度」…）
_HIGHPASS_NAME = f"{SURGICAL_EQ_NODE_NAMES['highpass']}（高通）"
SURGICAL_EQ_BANDS = (
    ("mud", SURGICAL_EQ_NODE_NAMES["mud"], MUD_FREQ_RANGE_HZ),
    ("nasal", SURGICAL_EQ_NODE_NAMES["nasal"], NASAL_FREQ_RANGE_HZ),
    ("attack", SURGICAL_EQ_NODE_NAMES["attack"], ATTACK_FREQ_RANGE_HZ),
)
# 面板上顯示 0~100、存檔（`*Params`）是 0~1 的參數
SCALED_100 = {("deesser", "amount"), ("la2a", "peak_reduction"), ("reverb", "amount"),
              ("saturation", "tube"), ("saturation", "tape"), ("saturation", "low")}
_LA2A_DB_PER_10 = abs(LA2A_THRESHOLD_RANGE_DB[1] - LA2A_THRESHOLD_RANGE_DB[0]) / 10.0  # Peak Reduction 每 10 門檻降幾 dB
_DEESS_MODE_LABELS = {"split": "分離頻段", "wide": "寬頻"}
_LA2A_MODE_LABELS = {"compress": "Compress", "limit": "Limit"}


@dataclass(frozen=True)
class Control:
    effect: str
    param: str
    label: str      # 面板上的名字
    spec: str       # 範圍／選項（面板上的單位）
    note: str = ""  # 這個控制做什麼

    @property
    def code(self) -> str:
        return f"{self.effect}.{self.param}"


def _r(lo: float, hi: float, unit: str = "", signed: bool = False) -> str:
    fmt = "{:+g}" if signed else "{:g}"
    return f"{fmt.format(lo)} ~ {fmt.format(hi)}{(' ' + unit) if unit else ''}"


def _band(lo_hi: tuple) -> str:
    lo, hi = lo_hi
    return f"{lo:g} ~ {hi:g} Hz" if hi < 1000 else f"{lo / 1000:g} ~ {hi / 1000:g} kHz" if lo >= 1000 else \
        f"{lo:g} Hz ~ {hi / 1000:g} kHz"


def _enabled(effect: str) -> Control:
    return Control(effect, "enabled", "開關", "開／旁通", "旁通＝這個效果器完全不處理")


def _eq_band_controls(effect: str, slug: str, name: str, suggested: tuple, gain_range: tuple, q_range: tuple,
                      shelf: str = "") -> list[Control]:
    shape = {"lowshelf": "低頻架（shelf）", "highshelf": "高頻架（shelf）"}.get(shelf, "鐘形（bell）")
    q_note = "轉角的斜率，越大越陡" if shelf else "越大越窄"
    return [
        Control(effect, f"{slug}_hz", f"{name} 頻率",
                f"建議 {_band(suggested)}（曲線上可以拖到 20 Hz ~ 20 kHz，不能越過相鄰頻段）", shape),
        Control(effect, f"{slug}_gain_db", f"{name} 增益", _r(*gain_range, "dB", signed=True), "0＝不動"),
        Control(effect, f"{slug}_q", f"{name} Q", _r(*q_range), f"{q_note}（滑鼠停在節點上滾滾輪調）"),
    ]


def _build_controls() -> tuple[Control, ...]:
    vol = _r(*VOLUME_RANGE_DB, "dB", signed=True)
    controls = [
        Control("mixer", "vocal_volume_db", "人聲音量推桿", vol, "人聲軌最後的音量（所有效果器之後）"),
        Control("mixer", "instrumental_volume_db", "伴奏音量推桿", vol, "伴奏軌的音量"),
        _enabled("eq"),
        Control("eq", "highpass_hz", f"{_HIGHPASS_NAME}頻率",
                f"建議 {_band(HIGHPASS_RANGE_HZ)}（可以拖到更高，不能越過相鄰頻段）",
                "切掉這個頻率以下的低頻（24 dB／八度），沒有增益"),
    ]
    for slug, name, suggested in SURGICAL_EQ_BANDS:
        controls += _eq_band_controls("eq", slug, name, suggested, EQ_GAIN_RANGE_DB, EQ_Q_RANGE)
    controls += [
        _enabled("compressor"),
        Control("compressor", "input_gain_db", "Input", _r(*INPUT_GAIN_RANGE_DB, "dB", signed=True),
                "決定壓縮量：轉大＝把人聲推過內部固定門檻（-18 dBFS）、壓得更多（沒有 threshold 旋鈕）。"
                "大約：Input 每加 1 dB，壓縮量多 (1 − 1/Ratio) dB（4:1 時約 0.75 dB）"),
        Control("compressor", "output_gain_db", "Output", _r(*OUTPUT_GAIN_RANGE_DB, "dB", signed=True),
                "壓縮後補回音量（makeup）"),
        Control("compressor", "attack_ms", "Attack", _r(*ATTACK_RANGE_MS, "ms"), "越小越快抓住起音"),
        Control("compressor", "release_ms", "Release", _r(*RELEASE_RANGE_MS, "ms"), "壓完多快放開"),
        Control("compressor", "ratio", "Ratio", "／".join(RATIO_LABELS.values()), "ALL＝全按模式，很兇、有破音感"),
        _enabled("deesser"),
        Control("deesser", "amount", "去齒強度", "0 ~ 100",
                "越大越積極（偵測靈敏度＋衰減量一起變），不是固定的 dB；齒音越重壓越多。"
                "大約：50 時齒音壓 4 dB 左右，100 時最多壓 10 dB（母音不壓）"),
        Control("deesser", "mode", "處理模式", "／".join(_DEESS_MODE_LABELS.values()),
                "分離頻段＝只壓 5 kHz 以上；寬頻＝整個聲音一起壓"),
        _enabled("modify_eq"),
    ]
    for slug, name, kind, suggested, _default in MODIFY_EQ_BANDS:
        controls += _eq_band_controls("modify_eq", slug, name, suggested, MODIFY_EQ_GAIN_RANGE_DB,
                                      MODIFY_EQ_Q_RANGE, kind if kind != "peaking" else "")
    controls += [
        _enabled("la2a"),
        Control("la2a", "peak_reduction", "Peak Reduction", "0 ~ 100",
                f"壓縮量：越大門檻越低、壓越多。門檻從 {LA2A_THRESHOLD_RANGE_DB[0]:g} dBFS（0）線性降到 "
                f"{LA2A_THRESHOLD_RANGE_DB[1]:g} dBFS（100），每 10 約低 {_LA2A_DB_PER_10:.1f} dB。"
                "人聲大聲的地方碰不到門檻就完全不壓，所以轉小一點可能就變成完全不壓；"
                "要轉到多少才會壓，看分析結果「效果器實際壓了多少」裡 LA-2A 那一行（照這首歌送進來的音量算的），"
                f"超過那個值之後（Compress，約 {LA2A_COMPRESS_RATIO:g}:1）每 10 大約多壓 "
                f"{_LA2A_DB_PER_10 * (1 - 1 / LA2A_COMPRESS_RATIO):.1f} dB"),
        Control("la2a", "gain_db", "Gain", _r(*LA2A_GAIN_RANGE_DB, "dB", signed=True), "輸出補償"),
        Control("la2a", "mode", "模式", "／".join(_LA2A_MODE_LABELS.values()),
                "Compress＝柔（約 3:1），Limit＝硬（約 12:1）"),
        _enabled("reverb"),
        Control("reverb", "reverb_type", "空間類型", "／".join(REVERB_TYPE_LABELS.values()),
                "PLATE 明亮、ROOM 小房間、HALL 大廳"),
        Control("reverb", "amount", "混響量", "0 ~ 100", "送去混響的量，0＝沒有混響（乾聲不受影響）"),
        Control("reverb", "pre_delay_ms", "Pre-delay", _r(*REVERB_PRE_DELAY_RANGE_MS, "ms"),
                "人聲跟殘響之間的間隔，大一點人聲比較清楚"),
        _enabled("saturation"),
        Control("saturation", "tube", "TUBE", "0 ~ 100", f"中頻 {_band(SATURATION_TUBE_BAND_HZ)} 管式飽和提升（溫暖）"),
        Control("saturation", "tape", "TAPE", "0 ~ 100",
                f"高頻 {_band(SATURATION_TAPE_BAND_HZ)} 磁帶飽和提升（空氣感）"),
        # LOW（2026-11-04；2026-11-10 起面板上只有這顆旋鈕，排在 TUBE 左邊）
        Control("saturation", "low", "LOW", "0 ~ 100",
                f"低頻 {_band(low_band(SaturationParams()))} 人聲厚度區的飽和（飽滿溫暖）；"
                "100 時頻段中心約 +6 dB，大聲小聲飽和程度一樣"),
    ]
    return tuple(controls)


# `*Params` 裡學員調不到的欄位，不放進控制清單：飽和 LOW 的細部參數（頻段、飽和曲線、Drive…）一律用預設值
# （2026-11-10 使用者：「飽和插件不要給使用者低頻細部調整的選項」）
NOT_CONTROLS = {("saturation", name) for name in SaturationParams.__dataclass_fields__ if name.startswith("low_")}


CONTROLS: tuple[Control, ...] = _build_controls()
CONTROLS_BY_CODE: dict[str, Control] = {c.code: c for c in CONTROLS}


def find_control(effect: str, param: str) -> Control | None:
    return CONTROLS_BY_CODE.get(f"{effect}.{param}")


UI_LAYOUT_TEXT = """MixMentor 的介面（告訴學員在哪裡調時照這個說）：
- 音量推桿：在每一軌最左邊（伴奏軌、人聲軌各一條橫的推桿），旁邊是靜音鈕。沒有獨立的「音量推桿面板」。
- 效果器：在右上角的分頁（刪減EQ、壓縮、去齒音、修飾EQ、LA-2A、Reverb、飽和），點一下會在人聲軌下面展開那個效果器的面板；\
分頁由左到右＝處理順序，可以拖曳換順序。
- 兩種 EQ 沒有拉桿：直接在曲線上拖節點改頻率／增益，滑鼠停在節點上滾滾輪改 Q。
- 每個效果器面板的標題列右邊有電源鈕（開／旁通）和「重置」。"""


def catalog_text() -> str:
    lines = [UI_LAYOUT_TEXT, "",
             "MixMentor 可以調的控制（代號：面板上的名字，範圍或選項，說明；代號只給程式看，說明文字裡不要寫代號）："]
    for effect, label in EFFECT_LABELS.items():
        lines.append(f"【{label}】")
        for c in CONTROLS:
            if c.effect == effect:
                lines.append(f"- {c.code}：{c.label}，{c.spec}" + (f"。{c.note}" if c.note else ""))
    return "\n".join(lines)


# ── 目前的混音設定 → 文字 ─────────────────────────────

def _num(value, digits: int = 1, signed: bool = False) -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    text = f"{v:+.{digits}f}" if signed else f"{v:.{digits}f}"
    return text.rstrip("0").rstrip(".") if "." in text and not signed else text


def _scaled(value) -> str:
    try:
        return f"{float(value) * 100:.0f}"
    except (TypeError, ValueError):
        return "—"


def _onoff(params: dict) -> str:
    return "開著" if params.get("enabled", True) else "旁通（關掉）"


def _eq_band_text(params: dict, slug: str, name: str) -> str:
    return (f"{name} {_num(params.get(f'{slug}_hz'), 0)} Hz {_num(params.get(f'{slug}_gain_db'), 1, signed=True)} dB "
            f"Q {_num(params.get(f'{slug}_q'), 2)}")


def effect_state_line(key: str, params: dict) -> str:
    """一個內建效果器目前的設定（面板上的單位）。"""
    p = params or {}
    if key == "eq":
        bands = "；".join(_eq_band_text(p, slug, name) for slug, name, _r_ in SURGICAL_EQ_BANDS)
        body = f"高通 {_num(p.get('highpass_hz'), 0)} Hz；{bands}"
    elif key == "compressor":
        ratio = RATIO_LABELS.get(str(p.get("ratio")), str(p.get("ratio")))
        body = (f"Input {_num(p.get('input_gain_db'), 1, True)} dB、Output {_num(p.get('output_gain_db'), 1, True)} dB、"
                f"Attack {_num(p.get('attack_ms'), 2)} ms、Release {_num(p.get('release_ms'), 0)} ms、Ratio {ratio}")
    elif key == "deesser":
        body = f"去齒強度 {_scaled(p.get('amount'))}、模式 {_DEESS_MODE_LABELS.get(p.get('mode'), p.get('mode'))}"
    elif key == "modify_eq":
        body = "；".join(_eq_band_text(p, slug, name) for slug, name, *_rest in MODIFY_EQ_BANDS)
    elif key == "la2a":
        body = (f"Peak Reduction {_scaled(p.get('peak_reduction'))}、Gain {_num(p.get('gain_db'), 1, True)} dB、"
                f"模式 {_LA2A_MODE_LABELS.get(p.get('mode'), p.get('mode'))}")
    elif key == "reverb":
        body = (f"{REVERB_TYPE_LABELS.get(p.get('reverb_type'), p.get('reverb_type'))}、混響量 {_scaled(p.get('amount'))}、"
                f"Pre-delay {_num(p.get('pre_delay_ms'), 0)} ms")
    elif key == "saturation":
        body = f"LOW {_scaled(p.get('low'))}、TUBE {_scaled(p.get('tube'))}、TAPE {_scaled(p.get('tape'))}"
    else:
        body = ""
    return f"- {EFFECT_LABELS.get(key, key)}（{_onoff(p)}）：{body}"


def state_text(state: dict, active_keys=(), vst_names: dict | None = None) -> str:
    """`Step2Workspace.get_state()` → 給 AI 的文字。`active_keys`：實際有改變聲音的插件（`effective_effect_keys()`，
    開著但參數中性的會標「等於沒作用」）；
    `vst_names`：VST key → 顯示名稱。"""
    state = state or {}
    vocal = state.get("vocal") or {}
    inst = state.get("instrumental") or {}
    vst_names = vst_names or {}
    active = set(active_keys or ())

    def track(t: dict, name: str) -> str:
        text = f"{name} {_num(t.get('volume_db', 0.0), 0, signed=True)} dB"
        if t.get("muted"):
            text += "（靜音中）"
        if abs(float(t.get("offset_sec") or 0.0)) >= 0.005:
            text += f"、時間偏移 {_num(t.get('offset_sec'), 2, signed=True)} 秒"
        return text

    lines = [
        "目前的混音設定（數值照面板上的單位）：",
        f"- 音量推桿：{track(vocal, '人聲')}；{track(inst, '伴奏')}",
    ]
    chain = [k for k in vocal.get("chain") or BUILTIN_CHAIN]
    names = [vst_names.get(k, "VST") if k.startswith(VST_KEY_PREFIX) else EFFECT_LABELS.get(k, k) for k in chain]
    lines.append(f"- 人聲處理順序（由左到右）：{' → '.join(names)}")
    for key in BUILTIN_CHAIN:
        if key in vocal:
            line = effect_state_line(key, vocal[key])
            if key in active:
                line += "（使用中）"
            elif vocal[key].get("enabled", True):
                line += "（參數是中性的，等於沒作用）"
            lines.append(line)
    for entry in vocal.get("vsts") or []:
        if isinstance(entry, dict):
            state_word = "開著" if entry.get("enabled", True) else "旁通"
            lines.append(f"- VST「{entry.get('name') or entry.get('plugin_name') or 'VST'}」（{state_word}）："
                         "MixMentor 讀不到它的內部設定，不要建議怎麼調它")
    return "\n".join(lines)


# ── 哪些 EQ 節點拖得到問題頻率 ────────────────────────
# 2026-10-30 真金鑰實測：分析抓到 396 Hz 突出，AI 卻說「把貼耳度/混濁度節點往下拉、頻率維持 250 Hz」，削不到問題頻率。
# 節點不能越過相鄰頻段（`effects.eq_neighbor_limits()`），所以照現在的位置算好哪些節點拖得到，連同規則 10 一起給 AI。

# (效果器, 參數 dataclass, ((頻段 slug, 名稱, 能削／提升單一頻率嗎), …由低到高))：高通、shelf 也要列（它們是別人的鄰居）
_EQ_LAYOUTS = (
    ("eq", SurgicalEQParams,
     (("highpass", _HIGHPASS_NAME, False),) + tuple((slug, name, True) for slug, name, _r in SURGICAL_EQ_BANDS)),
    ("modify_eq", ModifyEQParams,
     tuple((slug, name, kind == "peaking") for slug, name, kind, *_rest in MODIFY_EQ_BANDS)),
)


def eq_nodes_for(freq_hz: float, state: dict | None, sample_rate: int) -> list[dict]:
    """照現在的節點位置，哪些鐘形節點拖得到 `freq_hz`（近的在前）：[{effect, slug, name, hz, gain_db}]。"""
    vocal = (state or {}).get("vocal") or {}
    found = []
    for effect, cls, bands in _EQ_LAYOUTS:
        defaults = cls()
        params = vocal.get(effect) or {}
        freqs = []
        for slug, _name, _bell in bands:
            try:
                freqs.append(float(params.get(f"{slug}_hz", getattr(defaults, f"{slug}_hz"))))
            except (TypeError, ValueError):
                freqs.append(float(getattr(defaults, f"{slug}_hz")))
        for i, (slug, name, bell) in enumerate(bands):
            lo, hi = eq_neighbor_limits(freqs, i, sample_rate)
            if bell and lo <= freq_hz <= hi:
                found.append({"effect": effect, "slug": slug, "name": name, "hz": freqs[i],
                              "gain_db": params.get(f"{slug}_gain_db", 0.0)})
    found.sort(key=lambda node: abs(math.log2(freq_hz / max(node["hz"], 1.0))))
    return found


def eq_reach_text(analysis: MixAnalysis | None, state: dict | None) -> str:
    """分析抓到特別突出的頻率（音色的共鳴，達到「要注意」）時：可以拖到那個頻率的節點清單。沒有就是空字串。"""
    tone = analysis.finding("tone") if analysis is not None else None
    d = (tone.details if tone is not None else None) or {}
    try:
        freq, prominence = float(d.get("resonance_hz")), float(d.get("resonance_db"))
    except (TypeError, ValueError):
        return ""
    if not (math.isfinite(freq) and math.isfinite(prominence)) or prominence < RESONANCE_WARN_DB:
        return ""
    head = (f"【分析抓到 {freq:.0f} Hz 附近特別突出（比周圍高 {prominence:.1f} dB）。可以拖到這個頻率的 EQ 節點"
            f"（照現在的位置算，近的在前；節點不能越過左右相鄰的頻段）】")
    nodes = eq_nodes_for(freq, state, analysis.sample_rate or 44100)
    if not nodes:
        return head + "\n- 現在沒有節點拖得到（被相鄰的頻段擋住），要先把旁邊的節點移開。"
    lines = [head]
    for node in nodes:
        e, slug = node["effect"], node["slug"]
        lines.append(f"- {EFFECT_LABELS[e]}「{node['name']}」：現在在 {node['hz']:.0f} Hz"
                     f"（代號 {e}.{slug}_hz／{e}.{slug}_gain_db／{e}.{slug}_q）")
    return "\n".join(lines)


# ── 提示 ──────────────────────────────────────────────

SYSTEM_PROMPT = """你是 MixMentor 的 AI 混音老師。MixMentor 是給初學者練習人聲混音的桌面 App：一軌伴奏、一軌人聲，\
人聲可以串刪減EQ、1176 壓縮、去齒音、修飾EQ、LA-2A、Reverb、飽和（順序可以拖曳改），也可以掛 VST。
規則：
1. 學員是混音新手。用繁體中文（台灣用語）、生活化的白話，口吻像老師帶學生：簡單、具體、不說教。少用術語，\
用到就順便用一句話解釋；不要一次丟一堆數字或參數；只回答學員問的事，不要多講學員沒問的。
2. 根據 MixMentor 量到的分析數字給建議。參考範圍是經驗值、不是硬性標準，在範圍內的項目不用硬改。
3. 每個建議先用一句白話說為什麼（最多引用一個最重要的數字），再說怎麼調（哪個分頁的哪個控制、往哪個方向、大概調多少）。
4. 只能建議 MixMentor 面板上有的控制，數值要在範圍內、用面板上的單位。VST 的內部設定 MixMentor 讀不到，不要建議怎麼調 VST。\
說明文字裡用面板上的名字（例如「壓縮分頁的 INPUT 旋鈕」），不要寫 compressor.input_gain_db 這種代號。
5. 量不到的東西（標「量不到」的項目、MixMentor 沒有的效果器，例如 delay）要直說，不要猜。
6. 錄音本身的問題（破音、噴麥、底噪…）要說明後製救不救得回來；救不回來的（例如破音）寫在 summary 提醒就好，\
不要硬找一個控制當成建議。
7. 一次最多 3 個建議，最影響聽感的先講；混音已經不錯時就少給，也稱讚做得好的地方。\
各項都在參考範圍內時可以不給建議，不要為了湊數挑毛病。
8. 建議調 1176、LA-2A、去齒音時，要看「效果器實際壓了多少」：先說現在平均壓幾 dB、建議改成平均壓幾 dB，\
再用控制清單裡的換算估要調多少。LA-2A 照那一行算好的「低於約多少幾乎不壓」「壓到約 3 dB 要多少」來估，\
不要建議低於「幾乎不壓」那個值（除非學員想關掉它）。一次改 1～3 dB 的壓縮量就好。\
這些換算是給你估數字用的：寫給學員時一句白話就好（例如「大聲的地方再多壓一點，大約多 2 dB」），不要把整串換算寫出來。
9. 壓縮器、飽和、Reverb 除了修問題，也常用來塑造音色（例如 LA-2A 讓人聲平滑、溫暖、黏在一起）。\
相關數字在參考範圍內時，不要只因為「已經很穩定」就建議關小或拿掉；學員說了自己的偏好就照偏好，\
提出保留偏好的做法（例如保留 LA-2A，改調 1176）。
10. 要削掉或提升某個頻率（例如分析抓到的共鳴）時，先把 EQ 節點拖到那個頻率，再調增益和 Q。\
不要只調增益、頻率卻留在原處（那樣處理不到問題頻率）。節點從「可以拖到這個頻率的 EQ 節點」清單挑（近的優先）。\
建議裡要寫出頻率、增益、Q，例如「把刪減EQ 的 Band 2 節點拖到約 400 Hz、往下拉 3 dB、Q 約 2～3（共鳴很窄，Q 大一點）」。
11. 學員問觀念（例如「LA-2A 是什麼」「壓縮是什麼」「1176 跟 LA-2A 差在哪」）時，只用白話解釋它是什麼、聽起來怎樣、\
通常拿來做什麼；不要扯到學員目前的設定、分析數字或參數數值，也不要給調整建議——除非學員問的是自己的混音要怎麼調。"""

ADVICE_FORMAT = """回覆格式：只回一個 JSON 物件，前後不要加任何文字或 ```：
{"summary": "分析報告", "suggestions": [{"effect": "compressor", "param": "input_gain_db", "value": "+3 dB", "why": "…", "how": "…"}]}
- summary：分析報告，2～3 句（120 字以內）、新手聽得懂的白話：先說整體狀況和做得好的地方，再點出最需要改善的一兩點。\
寫給新手看，不要堆數字
- suggestions：0～3 個，最重要的放前面
- effect、param：照上面「可以調的控制」清單的代號（effect.param 拆成兩欄，例如 compressor 和 input_gain_db）
- value：建議調到多少，用面板上的單位（例如「+3 dB」「40」「HALL」；EQ 節點寫「約 400 Hz、-3 dB、Q 2」）——數字放這裡就好
- why：為什麼要調，一兩句白話（最多引用一個數字）；how：在哪個分頁的哪個控制、往哪個方向調，一兩句（用面板上的名字，不要寫代號）"""

# 追問（2026-11-13 使用者：「AI 助理的回覆盡量讓新手看得懂，不要講太詳細的參數。我問簡單的 LA2A 是甚麼，他會講太詳細，
# 還會參考目前的參數給建議」）：觀念問題（`question_kind()`）不附目前的設定、請它只解釋；問自己混音的照舊附設定，但要短、少數字。
FOLLOWUP_FORMAT = ("（請用一般文字回答，不要用 JSON；繁體中文、200 字以內、新手聽得懂的白話。只回答學員問的事；"
                   "要調的話最多講 1～2 個控制，說清楚是哪個分頁的哪個控制、往哪個方向、大概多少（一個數字就好），"
                   "不要列一長串參數；用面板上的名字、不要寫代號。）")
CONCEPT_FORMAT = ("（這是觀念問題，學員只是想知道它是什麼。請用新手聽得懂的白話回答，3～4 句、150 字以內：它是什麼、"
                  "聽起來有什麼效果、通常拿來做什麼，可以用生活中的比喻。不要提學員目前的設定、分析數字或任何參數數值，"
                  "也不要給調整建議。如果 MixMentor 裡有這個效果器，最後用一句話說它在哪個分頁就好。"
                  "用一般文字回答，不要用 JSON。）")

QUESTION_CONCEPT = "concept"  # 問觀念（XX 是什麼、差在哪、有什麼用）
QUESTION_MIX = "mix"          # 問自己的混音（怎麼調、要不要、聽起來太…）
# 問觀念的說法；有問到自己的混音（下面那串）就不算——例如「LA-2A 是什麼？我現在要開嗎」
_CONCEPT_PATTERNS = ("是什麼", "是甚麼", "是啥", "什麼是", "甚麼是", "什麼意思", "甚麼意思", "差別", "差在哪", "有什麼不同",
                     "有甚麼不同", "哪裡不一樣", "有什麼用", "有甚麼用", "用途", "做什麼用", "幹嘛用", "原理", "怎麼運作",
                     "如何運作", "介紹", "解釋一下", "what is", "what's", "difference")
_MIX_PATTERNS = ("我的", "我現在", "我這", "我目前", "目前", "現在的", "現在要", "這首", "這軌", "怎麼調", "要怎麼",
                 "該怎麼", "如何調", "調多少", "轉多少", "開多少", "拉多少", "要不要", "建議", "幫我", "應該", "聽起來",
                 "調成", "改成", "太大", "太小", "太亮", "太暗", "太悶", "太乾", "太濕", "太吵", "太遠", "太近", "不夠",
                 "怎麼辦")


def question_kind(question: str) -> str:
    """學員追問的是觀念還是自己的混音（簡單的關鍵字判斷，判斷不出來就當成問混音、照舊附設定）。"""
    q = question.strip().lower()
    if any(p in q for p in _MIX_PATTERNS):
        return QUESTION_MIX
    return QUESTION_CONCEPT if any(p in q for p in _CONCEPT_PATTERNS) else QUESTION_MIX


def _student_line(tutorial: bool) -> str:
    return ("學員：開著「引導教學模式」（初學者），提到混音名詞時順便用一句話解釋。" if tutorial
            else "學員：一般模式（還是初學者，照規則 1 用白話）。")


def advice_messages(analysis: MixAnalysis, mix_state_text: str, tutorial: bool,
                    state: dict | None = None, previous: "AdviceRecord | None" = None) -> list[dict]:
    """請 AI 根據分析給建議（第一則）。`state`：`Step2Workspace.get_state()`（算哪些 EQ 節點拖得到問題頻率）。
    `previous`：重新分析時上一次的分析＋建議（`reanalysis_text()`：上次建議了什麼、數字怎麼變、學員改了什麼）。"""
    parts = ["請根據下面的分析和設定，給學員混音建議。", analysis.prompt_text(),
             reanalysis_text(previous, analysis, state) if previous is not None else "",
             eq_reach_text(analysis, state), mix_state_text, catalog_text(), _student_line(tutorial), ADVICE_FORMAT]
    content = "\n\n".join(p for p in parts if p)
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": content}]


def context_messages(analysis: MixAnalysis | None, mix_state_text: str, tutorial: bool,
                     state: dict | None = None) -> list[dict]:
    """還沒有 AI 建議就追問（還沒分析，或分析完但 AI 沒回成）：系統提示＋資料＋一句「看過了」，後面接問題。"""
    data = analysis.prompt_text() if analysis is not None else "（學員還沒做混音分析，沒有分析數字。）"
    parts = ["以下是學員的混音資料，等一下學員會問你問題。", data, eq_reach_text(analysis, state), mix_state_text,
             catalog_text(), _student_line(tutorial)]
    content = "\n\n".join(p for p in parts if p)
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": content},
            {"role": "assistant", "content": "好的，我看過了，請問。"}]


def followup_message(question: str, mix_state_text: str) -> dict:
    """學員追問：問自己的混音 → 問題＋現在的設定（可能已經照建議調過了）；問觀念 → 不附設定，請它只用白話解釋。"""
    if question_kind(question) == QUESTION_CONCEPT:
        return {"role": "user", "content": f"{question.strip()}\n\n{CONCEPT_FORMAT}"}
    return {"role": "user",
            "content": f"{question.strip()}\n\n學員現在的設定：\n{mix_state_text}\n\n{FOLLOWUP_FORMAT}"}


# ── 重新分析：跟上一次比（2026-11-17） ─────────────────
# 使用者：「照著 AI 給的建議調整後，重新分析還是會被挑毛病。要不要將上次給予的建議一併回傳給 AI？」——以前每次分析 AI 都當成
# 第一次看這首歌：不知道自己上次建議過什麼、學員改了什麼、數字有沒有變好，就會再找別的毛病、甚至跟上次相反。重新分析時把
# 上次的建議＋各項數字的變化＋學員改過的控制（都由程式算好，不靠 AI 自己比）一起送，再加上重新分析的規則。

REANALYSIS_RULES = """重新分析的規則（這次的建議要接著上一次）：
1. summary 先跟上一次比：哪些項目變好了、哪些已經回到參考範圍，稱讚學員照著調了。
2. 上一次建議過、學員也調了，而且那一項現在「剛好」的：不要再建議那一項，也不要建議往回調。
3. 照著調了、數字有變好但還沒進參考範圍的：建議同一個控制、同一個方向再多調一點，不要換方向、不要改成別的控制。
4. 不要提出跟上一次相反的建議（上次叫學員調大、這次又叫調小），除非數字顯示調過頭了（跑到範圍的另一邊）。
5. 剩下的項目都在參考範圍內時，suggestions 給空陣列，告訴學員混音已經不錯了；不要為了湊數挑毛病。"""

_VALUE_CHANGE_EPS = 1e-3  # 存檔的值差多少算「有改」（0~1 的參數＝面板上 0.1）


def control_values(state: dict | None) -> dict:
    """`Step2Workspace.get_state()` → {控制代號: 存檔的值}，只記控制清單裡有的（重新分析時比學員改了什麼）。"""
    state = state or {}
    vocal = state.get("vocal") or {}
    values = {}
    for c in CONTROLS:
        if c.effect == "mixer":
            slot, _, name = c.param.partition("_")  # vocal_volume_db → vocal／volume_db
            value = (state.get(slot) or {}).get(name)
        else:
            value = (vocal.get(c.effect) or {}).get(c.param)
        if isinstance(value, (bool, int, float, str)):
            values[c.code] = value
    return values


def control_value_text(code: str, value) -> str:
    """存檔的值 → 面板上的樣子（0~1 → 0~100、模式的名字、單位）。"""
    effect, _, param = code.partition(".")
    if isinstance(value, bool):
        return ("開" if value else "旁通") if param == "enabled" else ("是" if value else "否")
    if isinstance(value, str):
        labels = {("deesser", "mode"): _DEESS_MODE_LABELS, ("la2a", "mode"): _LA2A_MODE_LABELS,
                  ("reverb", "reverb_type"): REVERB_TYPE_LABELS, ("compressor", "ratio"): RATIO_LABELS}
        return str(labels.get((effect, param), {}).get(value, value))
    if (effect, param) in SCALED_100:
        return _scaled(value)
    if param.endswith("_db"):
        return f"{_num(value, 1, signed=True)} dB"
    if param.endswith("_hz"):
        return f"{_num(value, 0)} Hz"
    if param.endswith("_ms"):
        return f"{_num(value, 2 if float(value) < 1 else 0)} ms"
    return _num(value, 2)


def _changed(before, after) -> bool:
    if isinstance(before, (int, float)) and isinstance(after, (int, float)) \
            and not isinstance(before, bool) and not isinstance(after, bool):
        return abs(float(before) - float(after)) > _VALUE_CHANGE_EPS
    return before != after


def _control_title(code: str) -> str:
    effect, _, param = code.partition(".")
    control = find_control(effect, param)
    label = control.label if control is not None else param
    return label if effect == "mixer" else f"{EFFECT_LABELS.get(effect, effect)}的{label}"


def changed_controls(before: dict, after: dict) -> list[str]:
    """兩次的控制值（`control_values()`）→「人聲音量推桿：+0.0 dB → +3.0 dB」，只列有改的。"""
    return [f"{_control_title(code)}：{control_value_text(code, before[code])} → {control_value_text(code, after[code])}"
            for code in before if code in after and _changed(before[code], after[code])]


def _finding_value(f) -> str:
    if f.value is None:
        return "量不到"
    return f"{f.value:.1f}{(' ' + f.unit) if f.unit else ''}"


def finding_changes(before: MixAnalysis, after: MixAnalysis) -> list[str]:
    """各項分析數字：上一次 → 這一次（狀態也寫上），兩次都有的項目才列。"""
    lines = []
    for f in after.findings + after.recording:
        p = before.finding(f.key)
        if p is None or (p.value is None and f.value is None):  # 兩次都量不到：不用列
            continue
        lines.append(f"{f.label}：{_finding_value(p)} → {_finding_value(f)}"
                     f"（{STATUS_LABELS.get(p.status, p.status)} → {STATUS_LABELS.get(f.status, f.status)}）")
    return lines


def reanalysis_text(previous: "AdviceRecord", analysis: MixAnalysis, state: dict | None) -> str:
    """重新分析時給 AI 的「上一次」：上次的建議、各項數字的變化、之後學員改過的控制、重新分析的規則。"""
    when = time.strftime("%m/%d %H:%M", time.localtime(previous.created_at)) if previous.created_at else "上一次"
    lines = [f"【這是重新分析。上一次（{when}）的分析和建議，學員可能已經照著調了】"]
    now = control_values(state)
    if previous.advice is not None:
        if previous.advice.summary:
            lines.append(f"上一次的總評：{previous.advice.summary}")
        if previous.advice.suggestions:
            lines.append("上一次的建議：")
        for i, s in enumerate(previous.advice.suggestions, 1):
            line = f"{i}. {s.title}：建議 {s.value or '（沒寫）'}。{s.why}"
            code = f"{s.effect}.{s.param}"
            if code in previous.settings and code in now:
                before, after = previous.settings[code], now[code]
                line += (f"（學員有調：{control_value_text(code, before)} → {control_value_text(code, after)}）"
                         if _changed(before, after) else "（學員沒有動這個控制）")
            lines.append(line)
        if not previous.advice.suggestions:
            lines.append("上一次沒有給建議。")
    elif previous.text:
        lines.append(f"上一次的回覆：{previous.text[:300]}")
    else:
        lines.append("上一次只有分析、沒有 AI 建議。")
    changes = finding_changes(previous.analysis, analysis)
    if changes:
        lines.append("各項分析數字的變化（上一次 → 這一次）：")
        lines += [f"- {c}" for c in changes]
    if previous.settings:
        diffs = changed_controls(previous.settings, now)
        lines.append("上一次分析之後學員改過的控制：" + ("" if diffs else "沒有改任何控制。"))
        lines += [f"- {d}" for d in diffs]
    lines.append(REANALYSIS_RULES)
    return "\n".join(lines)


def trim_history(messages: list[dict], keep_head: int, max_turns: int = MAX_FOLLOWUP_TURNS) -> list[dict]:
    """前 `keep_head` 則（系統提示＋分析請求＋第一個回覆）一定留著，後面只留最近 `max_turns` 輪。"""
    head, tail = messages[:keep_head], messages[keep_head:]
    return head + tail[-2 * max_turns:] if max_turns > 0 else head


ADVICE_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "mix_advice",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "summary": {"type": "string"},
                "suggestions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "effect": {"type": "string", "enum": list(EFFECT_LABELS)},
                            "param": {"type": "string"},
                            "value": {"type": "string"},
                            "why": {"type": "string"},
                            "how": {"type": "string"},
                        },
                        "required": ["effect", "param", "value", "why", "how"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["summary", "suggestions"],
            "additionalProperties": False,
        },
    },
}


# ── 回覆解析 ──────────────────────────────────────────

@dataclass
class Suggestion:
    effect: str = ""
    param: str = ""
    value: str = ""
    why: str = ""
    how: str = ""

    @property
    def control(self) -> Control | None:
        return find_control(self.effect, self.param)

    @property
    def has_target(self) -> bool:
        """「帶我去調」找得到地方：代號在清單裡，或至少效果器對得上（標整個面板；音量推桿要對得上是哪一軌）。"""
        return self.control is not None or (self.effect in EFFECT_LABELS and self.effect != "mixer")

    @property
    def title(self) -> str:
        control = self.control
        effect = EFFECT_LABELS.get(self.effect, self.effect or "建議")
        if control is None:
            return effect
        return control.label if self.effect == "mixer" else f"{effect} · {control.label}"


@dataclass
class Advice:
    summary: str = ""
    suggestions: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"summary": self.summary, "suggestions": [vars(s).copy() for s in self.suggestions]}


_LABEL_TO_EFFECT = {label: key for key, label in EFFECT_LABELS.items()}
_FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value:g}"
    return str(value).strip()


def _normalize_target(effect: str, param: str) -> tuple[str, str]:
    """AI 偶爾把代號寫成 `compressor.input_gain_db`、寫中文名字、大小寫不一樣。"""
    effect, param = effect.strip(), param.strip()
    if "." in effect and not param:
        effect, param = effect.split(".", 1)
    elif "." in param:
        prefix, rest = param.split(".", 1)
        if prefix in EFFECT_LABELS or not effect:
            effect, param = prefix, rest
    effect = _LABEL_TO_EFFECT.get(effect, effect.lower())
    return effect, param.lower()


def _find_json_object(text: str):
    text = _FENCE.sub("", text.strip())
    try:
        return json.loads(text)
    except ValueError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(text[start:end + 1])
    except ValueError:
        return None


def parse_advice(text: str) -> Advice | None:
    """AI 回覆 → `Advice`。看不懂（不是 JSON、沒有 summary 也沒有建議）回傳 None。建議最多留 `MAX_SUGGESTIONS` 個。"""
    data = _find_json_object(text or "")
    if not isinstance(data, dict):
        return None
    return _advice_from(data.get("summary"), data.get("suggestions"))


_SUMMARY_KEY = re.compile(r'"summary"\s*:\s*"')
_SUGGESTIONS_KEY = re.compile(r'"suggestions"\s*:\s*\[')


def looks_like_json(text: str) -> bool:
    """AI 回覆看起來是 JSON（可能沒寫完）：不能把原文直接丟給學員看。"""
    return _FENCE.sub("", (text or "").strip()).lstrip().startswith("{")


def parse_advice_partial(text: str) -> Advice | None:
    """AI 回覆被截斷、JSON 沒寫完時，救回寫完的部分（2026-12-01 使用者回報：聊天室只顯示一段沒寫完的
    `{"summary": "…", "suggestions": [{"effect": "re`）：寫完的總評（字串要完整）＋寫完的建議（整個物件要完整）。
    什麼都救不回來回傳 None。"""
    text = _FENCE.sub("", (text or "").strip())
    summary = ""
    m = _SUMMARY_KEY.search(text)
    if m:
        try:
            summary, _end = json.decoder.scanstring(text, m.end())
        except ValueError:
            summary = ""  # 總評本身就沒寫完
    items = []
    m = _SUGGESTIONS_KEY.search(text)
    if m:
        decoder, pos = json.JSONDecoder(), m.end()
        while True:
            while pos < len(text) and text[pos] in " \t\r\n,":
                pos += 1
            if pos >= len(text) or text[pos] != "{":
                break
            try:
                item, pos = decoder.raw_decode(text, pos)
            except ValueError:
                break  # 這一個沒寫完
            items.append(item)
    return _advice_from(summary, items)


def _advice_from(summary_raw, raw) -> Advice | None:
    summary = _text(summary_raw)
    suggestions = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        effect, param = _normalize_target(_text(item.get("effect")), _text(item.get("param")))
        s = Suggestion(effect, param, _text(item.get("value")), _text(item.get("why")), _text(item.get("how")))
        if s.why or s.how:
            suggestions.append(s)
    if not summary and not suggestions:
        return None
    return Advice(summary, suggestions[:MAX_SUGGESTIONS])


# ── 存進專案（專案檔的 `ai_advice`） ──────────────────

@dataclass
class AdviceRecord:
    """最近一次的分析結果＋AI 建議（建議可能沒有：還沒設金鑰、AI 出錯時只有分析）。"""

    analysis: MixAnalysis
    advice: Advice | None = None
    text: str = ""            # AI 回覆看不懂（不是 JSON）時的原文，直接顯示
    model_id: str = ""
    model_name: str = ""
    created_at: float = field(default_factory=time.time)
    # 分析當時的控制值（`control_values()`，2026-11-17）：下次重新分析時比學員改了什麼。舊存檔沒有＝空的（只比分析數字）
    settings: dict = field(default_factory=dict)

    def reply_text(self) -> str:
        """AI 當時的回覆（追問時放回對話紀錄，讓 AI 知道前面建議過什麼）。"""
        if self.advice is not None:
            return json.dumps(self.advice.to_dict(), ensure_ascii=False)
        return self.text

    def to_dict(self) -> dict:
        return {
            "version": ADVICE_VERSION,
            "created_at": self.created_at,
            "model_id": self.model_id,
            "model_name": self.model_name,
            "analysis": self.analysis.to_dict(),
            "advice": self.advice.to_dict() if self.advice is not None else None,
            "text": self.text,
            "settings": dict(self.settings),
        }

    @classmethod
    def from_dict(cls, data) -> "AdviceRecord | None":
        """格式不對（舊版、壞掉）回傳 None，當作沒分析過。"""
        if not isinstance(data, dict) or data.get("version") != ADVICE_VERSION:
            return None
        analysis = MixAnalysis.from_dict(data.get("analysis"))
        if analysis is None:
            return None
        advice = None
        raw = data.get("advice")
        if isinstance(raw, dict):
            advice = parse_advice(json.dumps(raw, ensure_ascii=False))
        try:
            created = float(data.get("created_at") or 0.0)
        except (TypeError, ValueError):
            created = 0.0
        raw_settings = data.get("settings")
        settings = {str(k): v for k, v in raw_settings.items() if isinstance(v, (bool, int, float, str))} \
            if isinstance(raw_settings, dict) else {}
        text = _text(data.get("text"))
        if advice is None and looks_like_json(text):
            # 2026-12-01 修之前存的：AI 回覆被截斷、原文是一段沒寫完的 JSON（會自動存進專案）。救回寫完的部分；
            # 救不回來就當作沒有 AI 建議（畫面上給「請 AI 給建議」），不要把 JSON 原文顯示出來
            advice = parse_advice(text) or parse_advice_partial(text)
            text = ""
        return cls(analysis, advice, text, _text(data.get("model_id")),
                   _text(data.get("model_name")), created, settings)
