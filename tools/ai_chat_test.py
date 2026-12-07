"""AI 混音建議第 3 步：右下角浮動按鈕＋對話視窗（2026-10-30）的測試。在專案根目錄執行：
    python tools/ai_chat_test.py          (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

**不打真的 API、不用真的金鑰**：本機起一個假的 OpenRouter（`http.server`），對話視窗的 client 指過去。設定（金鑰、
「看過說明」）存在暫存 ini、專案存在暫存資料夾，環境變數 `OPENROUTER_API_KEY` 測試開始時先拿掉，最後確認使用者的
QSettings 沒被碰（只比對「看過說明」那個值，不讀金鑰）。

A. 純函式（`ui.ai_advisor`）：控制清單涵蓋每個效果器的每個參數、範圍跟程式常數一致；目前設定轉成面板單位；
   回覆解析（純 JSON、```json、前後有字、代號寫法不同、超過 3 個、看不懂）；送出的訊息內容；對話紀錄修剪；存檔格式
B. 對話視窗（假伺服器）：第一次的說明、沒有金鑰、請 AI 給建議（請求內容、結構化輸出、被拒絕改不加再試）、建議卡片、
   「帶我去調」訊號、看不懂的回覆、錯誤＋重試、模型下架重抓列表、追問（帶對話＋現在的設定）、取消、空回覆、
   存檔→還原、還原後追問、清空
C. 混音頁（真實視窗）：按鈕只在 Step2、位置（1460／1060 寬）、真的點按鈕開關、真的按「分析我的混音」（背景分析、
   進度視窗、先暫停播放）、建議卡片、「帶我去調」（收起對話、打開分頁、捲到控制、框住它；每一個控制代號都找得到）、
   文字沒被切、字級 ≥14、存專案→開啟還原、舊專案、關 App 時取消
截圖存在 %TEMP%\\mixmentor_ai_chat。

輸入框用 `setText()` 填問題、再用真的 Enter 鍵送出：`QTest.keyClicks()` 打中文字會讓 Python 直接閃退（0xC0000409）。
"""
import json
import os
import sys
import tempfile
import threading
import time
from dataclasses import asdict, fields
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
from PySide6.QtCore import QEventLoop, QPoint, QRectF, QSettings, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QFont, QFontInfo  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QScrollArea  # noqa: E402

from ui import ai_advisor, ai_client, project_store, theme  # noqa: E402
from ui.ai_advisor import (  # noqa: E402
    ADVICE_RESPONSE_FORMAT, CONTROLS, EFFECT_LABELS, MAX_SUGGESTIONS, NOT_CONTROLS, REASONING_LOW, REASONING_OFF,
    AdviceRecord, advice_messages, catalog_text, find_control, parse_advice, state_text, trim_history,
)
from ui.audio_io import LoadedAudio, _build_envelope  # noqa: E402
from ui.effects import (  # noqa: E402
    INPUT_GAIN_RANGE_DB, Compressor1176Params, DeEsserParams, LA2AParams, ModifyEQParams, ReverbParams,
    SaturationParams, SurgicalEQParams,
)
from ui.mix_analysis import (  # noqa: E402
    STATUS_HIGH, STATUS_LOW, STATUS_NA, STATUS_OK, STATUS_WARN, Finding, MixAnalysis,
)

SR = 44100
SHOTS = Path(tempfile.gettempdir()) / "mixmentor_ai_chat"
TMP = Path(tempfile.mkdtemp(prefix="mixmentor_ai_chat_"))
KEY = "sk-or-v1-0123456789abcdef0123456789abcdef"  # 假的，只有假伺服器認得
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def temp_settings(name: str) -> QSettings:
    path = TMP / f"{name}.ini"
    if path.exists():
        path.unlink()
    return QSettings(str(path), QSettings.Format.IniFormat)


def pump(ms: int) -> None:
    """等真實時間（QEventLoop：放 GIL，背景分析執行緒跑得動；網路回覆也進得來）。"""
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def wait_until(cond, timeout_ms: int = 10000) -> bool:
    deadline = time.perf_counter() + timeout_ms / 1000
    while not cond():
        if time.perf_counter() > deadline:
            return False
        pump(20)
    return True


# ── 假資料 ────────────────────────────────────────────

ADVICE = {
    "summary": "整體不錯，人聲稍微被伴奏蓋住、句子之間的起伏有點大。",
    "suggestions": [
        {"effect": "mixer", "param": "vocal_volume_db", "value": "+2 dB",
         "why": "人聲比伴奏 -3.5 dB，低於參考範圍。", "how": "把人聲的音量推桿往右推 2 格。"},
        {"effect": "compressor", "param": "input_gain_db", "value": "+4 dB",
         "why": "動態 13 dB，比參考範圍大。", "how": "打開「壓縮」分頁，INPUT 旋鈕往右轉到 +4 dB。"},
        {"effect": "modify_eq", "param": "air_gain_db", "value": "+2 dB",
         "why": "音色斜率 -6 dB／八度，偏悶。", "how": "修飾EQ 的空氣感節點往上拖 2 dB。"},
    ],
}


def chat_payload(text: str) -> dict:
    return {"id": "gen-1", "choices": [{"message": {"role": "assistant", "content": text}}]}


def advice_text(advice=None) -> str:
    return json.dumps(advice or ADVICE, ensure_ascii=False)


MODELS = [
    {"id": "nvidia/nemotron-3.5-super-vl:free", "name": "NVIDIA: Nemotron 3.5 Super VL (free)", "context_length": 1000000,
     "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]},
     "supported_parameters": ["reasoning", "response_format", "structured_outputs"]},
    {"id": "google/gemma-4-31b-it:free", "name": "Google: Gemma 4 31B (free)", "context_length": 262144,
     "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]},
     "supported_parameters": ["response_format"]},
]


def fake_analysis() -> MixAnalysis:
    a = MixAnalysis(sample_rate=SR, duration_sec=83.0, singing_sec=52.0)
    a.findings = [
        Finding("level", "人聲比伴奏", STATUS_LOW, -3.5, "dB", (-3.0, 2.0), -0.4, "人聲比伴奏小 3.5 dB，容易被伴奏蓋住。"),
        Finding("masking", "遮蔽（被伴奏蓋住的頻段）", STATUS_OK, -5.0, "dB", message="中高頻沒有明顯被伴奏蓋住的頻段。"),
        Finding("tone", "音色（高低頻比例）", STATUS_LOW, -6.0, "dB/oct", (-5.5, -1.5), message="高頻比較少。"),
        Finding("dynamics", "動態（句子之間的大小聲差）", STATUS_HIGH, 13.0, "dB", (5.0, 11.0), message="起伏大。"),
        Finding("esses", "齒音（聽起來比母音大多少）", STATUS_OK, -4.0, "dB", (-9.0, 1.0), message="剛好。"),
        Finding("width", "寬度", STATUS_LOW, 0.3, "%", (3.0, 30.0), message="幾乎是單聲道。"),
        Finding("space", "空間感（句尾的殘響）", STATUS_NA, None, "dB", (-35.0, -18.0), message="量不到。"),
    ]
    a.recording = [
        Finding("clipping", "破音（削波）", STATUS_WARN, 2.0, "處", message="原始錄音有 2 處破音。"),
        Finding("rec_level", "錄音音量", STATUS_OK, -20.0, "dBFS", message="正常。"),
        Finding("noise", "底噪", STATUS_NA, message="量不到。"),
    ]
    a.mix = {"lufs": -14.2, "peak_db": -0.8, "vocal_lufs": -18.0, "backing_lufs": -15.0}
    return a


# ── 假的 OpenRouter ───────────────────────────────────

class FakeOpenRouter:
    """`/models` 回 `MODELS`；`/chat/completions` 依序吃 `queue`（(狀態碼, 內容, 延遲)），空的時候回 ADVICE。"""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.queue: list = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args) -> None:
                pass

            def _serve(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                fake.requests.append({"method": method, "path": self.path, "headers": dict(self.headers.items()),
                                      "body": body})
                status, payload, delay = fake.respond(method, self.path, self.headers)
                if delay:
                    time.sleep(delay)
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

            def do_GET(self) -> None:  # noqa: N802
                self._serve("GET")

            def do_POST(self) -> None:  # noqa: N802
                self._serve("POST")

        class Server(ThreadingHTTPServer):
            def handle_error(self, request, client_address) -> None:
                pass

        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}/api/v1"

    def respond(self, method, path, headers):
        if path == "/api/v1/models" and method == "GET":
            return 200, {"data": MODELS}, 0
        if path == "/api/v1/chat/completions" and method == "POST":
            if not headers.get("Authorization", "").startswith("Bearer sk-or-"):
                return 401, {"error": {"code": 401, "message": "No auth credentials found"}}, 0
            if self.queue:
                return self.queue.pop(0)
            return 200, chat_payload(advice_text()), 0
        return 404, {"error": {"code": 404, "message": "Not Found"}}, 0

    def chats(self) -> list[dict]:
        return [json.loads(r["body"].decode("utf-8")) for r in self.requests if r["path"].endswith("/chat/completions")]

    def count(self, suffix: str) -> int:
        return sum(1 for r in self.requests if r["path"].endswith(suffix))


# ── A. 純函式 ─────────────────────────────────────────

def part_a() -> None:
    print("── A. 送什麼給 AI、怎麼解析 ──")
    codes = {c.code for c in CONTROLS}
    params_by_effect = {
        "eq": SurgicalEQParams, "compressor": Compressor1176Params, "deesser": DeEsserParams,
        "modify_eq": ModifyEQParams, "la2a": LA2AParams, "reverb": ReverbParams, "saturation": SaturationParams,
    }
    missing = [f"{e}.{f.name}" for e, cls in params_by_effect.items() for f in fields(cls)
               if f"{e}.{f.name}" not in codes and (e, f.name) not in NOT_CONTROLS]
    check(not missing, f"控制清單涵蓋七個效果器的每一個參數（{len(CONTROLS)} 個；漏掉：{missing or '無'}；"
          f"學員調不到的 {len(NOT_CONTROLS)} 個欄位不算控制）")
    check(not ({f"{e}.{p}" for e, p in NOT_CONTROLS} & codes) and "saturation.low" in codes
          and not any(c.startswith("saturation.low_") for c in codes),
          "飽和 LOW 只有旋鈕是控制，細部參數（頻段、Drive…）不在清單裡（2026-11-10 不給學員調）")
    extra = [c for c in codes if not c.startswith("mixer.") and c.split(".")[1]
             not in {f.name for f in fields(params_by_effect[c.split(".")[0]])}]
    check(not extra, f"清單裡沒有效果器其實沒有的參數（{extra or '無'}）")
    check({"mixer.vocal_volume_db", "mixer.instrumental_volume_db"} <= codes, "兩軌的音量推桿也在清單裡")
    catalog = catalog_text()
    lo, hi = INPUT_GAIN_RANGE_DB
    check(f"{lo:+g} ~ {hi:+g} dB" in catalog and "compressor.input_gain_db" in catalog,
          f"範圍從程式常數來（1176 Input {lo:+g} ~ {hi:+g} dB）")
    check(set(ADVICE_RESPONSE_FORMAT["json_schema"]["schema"]["properties"]["suggestions"]["items"]["properties"]
              ["effect"]["enum"]) == set(EFFECT_LABELS), "結構化輸出的 effect 選項＝控制清單的效果器")

    state = {
        "instrumental": {"volume_db": -3.0, "muted": True, "offset_sec": 0.0},
        "vocal": {"volume_db": 2.0, "muted": False, "offset_sec": 0.25,
                  "deesser": {"enabled": True, "amount": 0.31, "mode": "wide"},
                  "reverb": {"enabled": False, "reverb_type": "hall", "amount": 0.4, "pre_delay_ms": 20.0},
                  "saturation": {"enabled": True, "tube": 0.0, "tape": 0.0},
                  "chain": ["eq", "compressor", "deesser", "vst:abcd1234", "modify_eq", "la2a", "reverb", "saturation"],
                  "vsts": [{"id": "abcd1234", "name": "MAutoPitch", "enabled": True}]},
    }
    text = state_text(state, ["deesser"], {"vst:abcd1234": "MAutoPitch"})
    check("去齒強度 31" in text and "混響量 40" in text, "0~1 的參數轉成面板上的 0~100（去齒強度 31、混響量 40）")
    check("伴奏 -3 dB（靜音中）" in text and "人聲 +2 dB" in text and "時間偏移 +0.25 秒" in text,
          "音量推桿、靜音、時間偏移")
    check("Reverb（旁通（關掉））" in text and "去齒音（開著）" in text and "（使用中）" in text
          and "等於沒作用" in text, "開關、使用中、參數中性")
    check("去齒音 → 🔌" not in text and "去齒音 → MAutoPitch → 修飾EQ" in text, "處理順序照拖曳後的順序、VST 用名字")
    check("讀不到它的內部設定" in text, "VST：跟 AI 說讀不到設定，不要建議怎麼調")

    print("\n  回覆解析")
    a = parse_advice(advice_text())
    check(a is not None and len(a.suggestions) == 3 and a.suggestions[1].control is not None
          and a.suggestions[1].title == "1176 壓縮 · Input", "純 JSON → 3 個建議、找得到控制、標題")
    check(a.suggestions[0].title == "人聲音量推桿" and a.suggestions[0].has_target, "音量推桿的標題、帶我去調")
    fenced = parse_advice("好的，以下是建議：\n```json\n" + advice_text() + "\n```\n希望有幫助！")
    check(fenced is not None and len(fenced.suggestions) == 3, "```json 圍欄＋前後有字也解析得到")
    odd = parse_advice(json.dumps({"summary": "x", "suggestions": [
        {"effect": "compressor.input_gain_db", "value": 3, "why": "a", "how": "b"},
        {"effect": "1176 壓縮", "param": "Release_MS", "value": "200", "why": "a", "how": "b"},
        {"effect": "去齒音", "param": "amount", "value": "40", "why": "a"},
        {"effect": "delay", "param": "time", "value": "1", "why": "a", "how": "b"},
        {"effect": "eq", "param": "x", "value": "1", "why": "", "how": ""},
    ]}, ensure_ascii=False))
    s = odd.suggestions
    check(len(s) == MAX_SUGGESTIONS, f"最多留 {MAX_SUGGESTIONS} 個、沒有理由也沒有做法的丟掉（{len(s)}）")
    check((s[0].effect, s[0].param, s[0].value) == ("compressor", "input_gain_db", "3"),
          "代號寫成 effect.param、數字的建議值 → 拆開、轉文字")
    check((s[1].effect, s[1].param) == ("compressor", "release_ms") and s[2].effect == "deesser",
          "效果器寫中文名字、參數大小寫不同 → 對得上")
    check(not parse_advice("建議把人聲調大聲一點。") and not parse_advice("{壞掉") and not parse_advice("[]")
          and not parse_advice('{"foo": 1}'), "看不懂的回覆 → None（改成直接顯示文字）")
    bad = parse_advice(json.dumps({"summary": "還不錯", "suggestions": [
        {"effect": "delay", "param": "time", "value": "1", "why": "a", "how": "b"}]}))
    check(bad is not None and not bad.suggestions[0].has_target, "清單外的效果器：留著建議，但沒有「帶我去調」")
    check(not find_control("mixer", "master") and not parse_advice(json.dumps({"summary": "", "suggestions": []})),
          "空的回覆 → None")

    print("\n  送出的訊息")
    analysis = fake_analysis()
    msgs = advice_messages(analysis, text, tutorial=True)
    body = json.dumps(msgs, ensure_ascii=False)
    check([m["role"] for m in msgs] == ["system", "user"], "系統提示＋一則請求")
    check(analysis.prompt_text() in msgs[1]["content"] and text in msgs[1]["content"]
          and catalog in msgs[1]["content"] and "引導教學模式" in msgs[1]["content"] and "只回一個 JSON" in body,
          "請求裡有：分析、目前設定、控制清單、教學模式、回覆格式")
    check("sk-or" not in body and "samples" not in body, "訊息裡沒有金鑰、沒有音訊")
    system = msgs[0]["content"]
    check("效果器實際壓了多少" in system and "幾乎不壓" in system and "塑造音色" in system,
          "系統提示：照實際壓縮量建議、不建議會讓它不壓的值、尊重用來上色的效果器（使用者回報 LA-2A）")
    check("la2a.peak_reduction" in catalog and "完全不壓" in catalog, "控制清單：LA-2A 碰不到門檻就完全不壓")
    check("混音新手" in system and "只回答學員問的事" in system and "學員問觀念" in system,
          "系統提示：新手白話、不要一次丟一堆參數、問觀念只解釋（2026-11-13 使用者回報 LA2A 是甚麼講太細）")

    print("\n  追問：觀念 vs 自己的混音")
    concept = ["LA2A是甚麼", "什麼是壓縮？", "1176 跟 LA-2A 差在哪", "去齒音有什麼用", "Reverb 的 Pre-delay 是什麼意思",
               "What is a de-esser?"]
    mix = ["Input 要轉多少？", "那 Release 呢？", "LA-2A 是什麼？我現在要開嗎", "我的人聲太悶怎麼辦", "目前的壓縮是什麼狀態",
           "人聲跟伴奏音量差別太大", "要不要加 Reverb"]
    wrong = ([q for q in concept if ai_advisor.question_kind(q) != ai_advisor.QUESTION_CONCEPT]
             + [q for q in mix if ai_advisor.question_kind(q) != ai_advisor.QUESTION_MIX])
    check(not wrong, f"分得出問觀念（{len(concept)} 題）還是問自己的混音（{len(mix)} 題）：分錯 {wrong or '無'}")
    concept_msg = ai_advisor.followup_message("LA2A是甚麼", text)["content"]
    mix_msg = ai_advisor.followup_message("我的人聲太悶怎麼辦", text)["content"]
    check(text not in concept_msg and "學員現在的設定" not in concept_msg and "不要給調整建議" in concept_msg
          and "不要提學員目前的設定" in concept_msg and "不要用 JSON" in concept_msg,
          "問觀念：不附目前的設定，請它用白話解釋、不要給建議、不要提參數")
    check(text in mix_msg and "200 字以內" in mix_msg and "最多講 1～2 個控制" in mix_msg,
          "問自己的混音：附目前的設定，但要短、最多講 1～2 個控制")

    print("\n  EQ 節點拖得到問題頻率嗎（使用者回報：AI 說頻率維持 250 Hz，削不到 396 Hz 的共鳴）")
    nodes = ai_advisor.eq_nodes_for(396.0, {}, SR)
    codes = [f"{n['effect']}.{n['slug']}" for n in nodes]
    # 2026-12-01 起刪減EQ 的節點叫 Band 1～4、預設 80／125／315／700 Hz；2026-12-07 起修飾EQ 的節點叫色塊文字、
    # 預設 140／250／400／1700／4000／6500／13000 Hz（飽滿度 250 被溫暖感 400 擋住，最高到 356 Hz）
    check(codes == ["modify_eq.boxy", "eq.nasal", "eq.attack"],
          f"預設位置：396 Hz 拖得到的鐘形節點、近的在前（{codes}）；高通、shelf、被鄰居擋住的（Band 2、飽滿度）不列")
    moved = {"vocal": {"eq": {"nasal_hz": 420.0}}}
    moved_codes = [f"{n['effect']}.{n['slug']}" for n in ai_advisor.eq_nodes_for(396.0, moved, SR)]
    check(moved_codes == ["modify_eq.boxy", "eq.nasal"],
          f"Band 3 移到 420 Hz → Band 4 被它擋住（最低到 471 Hz）、刪減EQ 剩 Band 3（{moved_codes}）")
    check([n["slug"] for n in ai_advisor.eq_nodes_for(90.0, {}, SR)] == ["mud"],
          "90 Hz（轟鳴那段）：Band 2 拖得到")
    check(ai_advisor.eq_nodes_for(60.0, {}, SR) == [], "60 Hz：只有高通／shelf 在那裡 → 沒有鐘形節點拖得到")
    res_analysis = fake_analysis()
    tone = res_analysis.finding("tone")
    tone.details = {"resonance_hz": 396.0, "resonance_db": 7.8}
    reach = ai_advisor.eq_reach_text(res_analysis, {})
    check("396 Hz 附近特別突出" in reach and "修飾EQ「溫暖感」：現在在 400 Hz" in reach
          and "刪減EQ「Band 3」：現在在 315 Hz" in reach and "聲音貼耳度" not in reach,
          "給 AI 的清單：問題頻率＋哪些節點（刪減EQ 用 Band 編號）、現在在哪")
    tone.details = {"resonance_hz": 60.0, "resonance_db": 7.0}
    check("沒有節點拖得到" in ai_advisor.eq_reach_text(res_analysis, {}), "拖不到的時候直接說")
    tone.details = {"resonance_hz": 396.0, "resonance_db": 4.0}
    check(ai_advisor.eq_reach_text(res_analysis, {}) == "", "沒有突出到「要注意」→ 不給清單")
    tone.details = {"resonance_hz": 396.0, "resonance_db": 7.8}
    msgs_eq = advice_messages(res_analysis, text, False, {})
    check("可以拖到這個頻率的 EQ 節點" in msgs_eq[1]["content"] and "先把 EQ 節點拖到那個頻率" in msgs_eq[0]["content"],
          "請求裡有節點清單、系統提示有規則 10（先移頻率再調增益）")
    head = msgs + [{"role": "assistant", "content": "a"}]
    hist = head + [{"role": "user", "content": f"q{i}"} if i % 2 == 0 else {"role": "assistant", "content": f"a{i}"}
                   for i in range(20)]
    trimmed = trim_history(hist, len(head), max_turns=3)
    check(trimmed[:len(head)] == head and len(trimmed) == len(head) + 6 and trimmed[-1]["content"] == "a19",
          "對話紀錄：開頭（系統＋分析＋第一個建議）一定留著，後面只留最近 3 輪")

    print("\n  存檔格式")
    rec = AdviceRecord(analysis, parse_advice(advice_text()), "", "m/id:free", "Model", 1761800000.0)
    back = AdviceRecord.from_dict(json.loads(json.dumps(rec.to_dict(), ensure_ascii=False)))
    check(back is not None and back.analysis.to_dict() == analysis.to_dict()
          and back.advice.to_dict() == rec.advice.to_dict() and back.model_name == "Model"
          and back.created_at == rec.created_at, "存檔 → 讀回來一樣（分析、建議、模型、時間）")
    check(json.loads(back.reply_text())["suggestions"][1]["param"] == "input_gain_db", "追問時放回去的「上次的回覆」")
    text_rec = AdviceRecord.from_dict(AdviceRecord(analysis, None, "直接的文字").to_dict())
    check(text_rec.advice is None and text_rec.text == "直接的文字" and text_rec.reply_text() == "直接的文字",
          "AI 回覆看不懂時存原文")
    cut = advice_text()[:advice_text().index('{"effect": "compressor"')] + '{"effect": "comp'
    old_cut = AdviceRecord.from_dict(AdviceRecord(analysis, None, cut).to_dict())
    check(old_cut.text == "" and old_cut.advice is not None and old_cut.advice.summary == ADVICE["summary"]
          and len(old_cut.advice.suggestions) == 1,
          "修之前存的「沒寫完的 JSON」原文 → 讀回來救回寫完的總評和建議、不再當原文顯示")
    lost = AdviceRecord.from_dict(AdviceRecord(analysis, None, '{"summary": "整體聽').to_dict())
    check(lost.text == "" and lost.advice is None, "連總評都沒寫完的 → 當作沒有 AI 建議（畫面給「請 AI 給建議」）")
    check(all(AdviceRecord.from_dict(x) is None for x in (None, {}, [], "x", {"version": 99},
                                                          {"version": 1, "analysis": {"version": 99}})),
          "格式不對（舊版、壞掉）→ 當作沒分析過")

    print("\n  重新分析：上一次的建議一起送（2026-11-17 使用者：照建議調了，重新分析還是被挑毛病）")
    from dataclasses import replace as dc_replace

    before_state = {"instrumental": {"volume_db": 0.0}, "vocal": {
        "volume_db": 0.0, "compressor": asdict(Compressor1176Params()), "modify_eq": asdict(ModifyEQParams()),
        "reverb": {"amount": 0.2, "reverb_type": "plate", "pre_delay_ms": 20.0, "enabled": True}}}
    snap = ai_advisor.control_values(before_state)
    check(snap["mixer.vocal_volume_db"] == 0.0 and snap["compressor.input_gain_db"] == Compressor1176Params().input_gain_db
          and snap["reverb.amount"] == 0.2 and "saturation.low" not in snap and "mixer.instrumental_volume_db" in snap,
          f"控制值快照：推桿、效果器參數都讀得到，沒有的效果器不列（{len(snap)} 個）")
    after_state = json.loads(json.dumps(before_state))
    after_state["vocal"]["volume_db"] = 2.0                       # 照建議 1：人聲 +2 dB
    after_state["vocal"]["reverb"]["amount"] = 0.35               # 另外自己改的
    prev = AdviceRecord(analysis, parse_advice(advice_text()), "", "m", "Model", 1761800000.0, snap)
    now = fake_analysis()
    now.findings = [dc_replace(f, value=-1.0, status=STATUS_OK) if f.key == "level" else f for f in now.findings]
    msgs_re = advice_messages(now, text, False, state=after_state, previous=prev)
    body_re = msgs_re[1]["content"]
    check("這是重新分析" in body_re and "上一次的建議" in body_re and "人聲音量推桿：建議 +2 dB" in body_re,
          "重新分析：送上一次的建議")
    check("人聲比伴奏：-3.5 dB → -1.0 dB（偏低 → 剛好）" in body_re, "各項數字的變化（上一次 → 這一次、狀態）")
    check("（學員有調：+0.0 dB → +2.0 dB）" in body_re and "1176 壓縮 · Input" in body_re
          and "（學員沒有動這個控制）" in body_re, "每個建議標出學員有沒有照著調")
    check("Reverb的混響量：20 → 35" in body_re and "人聲音量推桿：+0.0 dB → +2.0 dB" in body_re,
          "學員改過的控制（含建議以外的）")
    check("不要為了湊數挑毛病" in body_re and "不要提出跟上一次相反的建議" in body_re
          and "suggestions 給空陣列" in body_re, "重新分析的規則：好了就不要再挑、不要相反、都在範圍內就不給")
    check("這是重新分析" not in advice_messages(now, text, False, state=after_state)[1]["content"],
          "第一次分析（沒有上一次）不加")
    same = advice_messages(now, text, False, state=before_state, previous=prev)[1]["content"]
    check("沒有改任何控制" in same, "上一次之後什麼都沒改 → 直接說沒改")
    no_settings = advice_messages(now, text, False, state=after_state,
                                  previous=AdviceRecord(analysis, None, "看不懂的回覆"))[1]["content"]
    check("上一次的回覆：看不懂的回覆" in no_settings and "改過的控制" not in no_settings,
          "舊存檔（沒有控制值快照）、上一次回覆看不懂：照樣比數字、放原文")
    rec_s = AdviceRecord.from_dict(json.loads(json.dumps(prev.to_dict(), ensure_ascii=False)))
    old = prev.to_dict()
    old.pop("settings")
    check(rec_s.settings == snap and AdviceRecord.from_dict(old).settings == {},
          "控制值快照存進專案、讀回來一樣；舊存檔沒有＝空的")


# ── B. 對話視窗（假伺服器） ──────────────────────────

def bubbles(panel, kind: str):
    from ui.pages.ai_chat import _Bubble
    return [w for w in panel.messages() if isinstance(w, _Bubble) and w.kind == kind]


def part_b(fake: FakeOpenRouter) -> None:
    from ui.pages.ai_chat import SETTINGS_PRIVACY_ACK, AiChatPanel, AiContext, _AnalysisCard, _request_extra

    print("\n── B. 對話視窗（假的 OpenRouter） ──")
    settings = temp_settings("panel")
    client = ai_client.OpenRouterClient(base_url=fake.base_url, chat_timeout_ms=8000, meta_timeout_ms=8000)
    panel = AiChatPanel(settings, client)
    panel.resize(420, 640)
    panel.show()
    QTest.qWaitForWindowExposed(panel)
    context = {"state": "目前的混音設定：測試用", "tutorial": False}
    panel.set_context_provider(lambda: AiContext(context["state"], context["tutorial"]))
    emitted: dict = {"guide": [], "settings": 0, "analysis": 0}
    panel.guide_requested.connect(lambda e, p, h: emitted["guide"].append((e, p, h)))
    panel.settings_requested.connect(lambda: emitted.__setitem__("settings", emitted["settings"] + 1))
    panel.analysis_requested.connect(lambda: emitted.__setitem__("analysis", emitted["analysis"] + 1))

    print("[1] 第一次用：說明")
    check(panel.privacy_button is not None and not panel.analyze_button.isEnabled() and not panel.input.isEnabled(),
          "先顯示「會送出什麼」的說明，按了解之前不能分析、不能問")
    QTest.mouseClick(panel.analyze_button, Qt.MouseButton.LeftButton)
    check(emitted["analysis"] == 0, "還沒按了解：點分析沒反應")
    QTest.mouseClick(panel.privacy_button, Qt.MouseButton.LeftButton)
    pump(50)
    check(settings.value(SETTINGS_PRIVACY_ACK, False, type=bool) and panel.analyze_button.isEnabled()
          and panel.input.isEnabled(), "按「了解」→ 記住（暫存設定）、可以用了")
    check(any("分析我的混音" in b.label.text() for b in bubbles(panel, "note")), "換成使用說明")
    QTest.mouseClick(panel.analyze_button, Qt.MouseButton.LeftButton)
    check(emitted["analysis"] == 1, "點「分析我的混音」→ 發 analysis_requested（分析由混音頁做）")
    again = AiChatPanel(settings, client)
    check(again.privacy_button is None and again.analyze_button.isEnabled(), "看過說明之後，新的對話視窗不會再問")
    again.deleteLater()

    print("\n[2] 沒有金鑰")
    panel.analysis_started()
    check(not panel.analyze_button.isEnabled(), "分析中：按鈕停用")
    panel.analysis_ready(fake_analysis())
    pump(50)
    cards = [w for w in panel.messages() if isinstance(w, _AnalysisCard)]
    check(len(cards) == 1 and cards[0].problem_count == 1, "分析卡片（錄音檢查只列有問題的：破音）")
    errors = bubbles(panel, "error")
    check(len(errors) == 1 and "金鑰" in errors[0].label.text() and fake.count("/chat/completions") == 0,
          "沒有金鑰：不連線，說明怎麼設定")
    QTest.mouseClick(errors[0].buttons[0], Qt.MouseButton.LeftButton)
    check(emitted["settings"] == 1, "「前往設定頁」→ settings_requested")
    check(panel.analyze_button.text().endswith("重新分析"), "分析過之後按鈕變「重新分析」")

    print("\n[3] 有金鑰：請 AI 給建議")
    ai_client.save_api_key(KEY, settings)
    fake.requests.clear()
    QTest.mouseClick(errors[0].buttons[1], Qt.MouseButton.LeftButton)  # 重試
    check(panel.is_busy(), "等回覆時停用按鈕")
    check(wait_until(lambda: panel.suggestion_cards(), 8000), "收到回覆 → 建議卡片")
    check(fake.count("/models") == 1 and fake.count("/chat/completions") == 1, "先抓模型列表、再問一次")
    req = fake.chats()[0]
    headers = [r for r in fake.requests if r["path"].endswith("/chat/completions")][0]["headers"]
    check(req["model"] == "nvidia/nemotron-3.5-super-vl:free" and req.get("response_format") == ADVICE_RESPONSE_FORMAT,
          "挑偏好清單的免費模型、支援結構化輸出就送 response_format")
    check(req.get("reasoning") == REASONING_LOW, "推理型模型：思考量 low（不設會想到 token 用完、內容空的）")
    plain = ai_client.FreeModel("g/plain:free", "plain", structured_outputs=False, reasoning=False)
    check(_request_extra(plain, True, True) == {}, "不支援結構化輸出／思考量的模型：不加這兩個參數")
    check(headers.get("Authorization") == f"Bearer {KEY}" and "HTTP-Referer" not in headers
          and "X-Title" not in headers, "Bearer 金鑰、沒有 App 歸屬標頭")
    user = req["messages"][1]["content"]
    check(fake_analysis().prompt_text() in user and context["state"] in user, "請求裡有分析數字＋目前設定")
    check("這是重新分析" not in user, "第一次分析：沒有「上一次」")
    cards = panel.suggestion_cards()
    check([c.suggestion.title for c in cards] == ["人聲音量推桿", "1176 壓縮 · Input", "修飾EQ · 空氣感 增益"],
          f"三張卡片照順序（{[c.suggestion.title for c in cards]}）")
    check(all(c.guide_button is not None for c in cards), "每張都有「帶我去調」")
    ai = bubbles(panel, "ai")
    check(len(ai) == 1 and ai[0].label.text() == ADVICE["summary"], "總評")
    check(panel.status_label.text() == "AI 模型：Nemotron 3.5 Super VL（免費）"
          and "NVIDIA: Nemotron 3.5 Super VL (free)" in panel.status_label.toolTip(),
          f"標題下面顯示用哪個模型（短名稱，全名在 tooltip：{panel.status_label.text()}）")
    QTest.mouseClick(cards[1].guide_button, Qt.MouseButton.LeftButton)
    check(emitted["guide"] and emitted["guide"][-1][:2] == ("compressor", "input_gain_db")
          and "+4 dB" in emitted["guide"][-1][2], f"「帶我去調」→ guide_requested（{emitted['guide'][-1:]}）")
    rec = panel.record()
    check(rec.advice is not None and rec.model_id == "nvidia/nemotron-3.5-super-vl:free", "記錄：建議＋模型")
    SHOTS.mkdir(exist_ok=True)
    panel.grab().save(str(SHOTS / "panel_advice.png"))

    print("\n[4] 模型不吃 response_format（400）→ 不加再問一次")
    fake.requests.clear()
    fake.queue = [(400, {"error": {"code": 400, "message": "response_format not supported"}}, 0)]
    panel.analysis_ready(fake_analysis())
    check(wait_until(lambda: fake.count("/chat/completions") == 2 and not panel.is_busy(), 8000),
          "400 之後自動再問一次")
    chats = fake.chats()
    check("response_format" in chats[0] and "response_format" not in chats[1], "第二次沒有 response_format")
    re_user = chats[0]["messages"][1]["content"]
    check("這是重新分析" in re_user and "人聲音量推桿：建議 +2 dB" in re_user and "人聲比伴奏：-3.5 dB → -3.5 dB" in re_user,
          "重新分析（對話視窗真的按的流程）：請求裡有上一次的建議和數字變化")
    check(len(panel.suggestion_cards()) == 6 and not bubbles(panel, "error")[1:], "成功顯示建議（沒有多出錯誤）")
    check(fake.count("/models") == 0, "模型列表同一次開 App 只抓一次")

    print("\n[5] 看不懂的回覆、錯誤、重試")
    fake.queue = [(200, chat_payload("**建議**：把人聲推大 2 dB。"), 0)]
    panel.analysis_ready(fake_analysis())
    wait_until(lambda: not panel.is_busy() and panel.record().text, 8000)
    last_ai = bubbles(panel, "ai")[-1]
    check(panel.record().advice is None and panel.record().text.startswith("**建議**")
          and last_ai.label.textFormat() == Qt.TextFormat.MarkdownText, "不是 JSON → 直接顯示（Markdown）、存原文")
    n_err = len(bubbles(panel, "error"))
    fake.queue = [(429, {"error": {"code": 429, "message": "Rate limit exceeded"}}, 0)]
    panel.analysis_ready(fake_analysis())
    wait_until(lambda: len(bubbles(panel, "error")) > n_err, 8000)
    err = bubbles(panel, "error")[-1]
    check("太頻繁" in err.label.text() and err.buttons and err.buttons[0].text() == "重試", "429 → 中文說明＋重試")
    n_cards = len(panel.suggestion_cards())
    QTest.mouseClick(err.buttons[0], Qt.MouseButton.LeftButton)
    check(wait_until(lambda: len(panel.suggestion_cards()) == n_cards + 3, 8000), "按重試 → 成功")
    fake.requests.clear()
    fake.queue = [(404, {"error": {"code": 404, "message": "No endpoints found"}}, 0)]
    panel.analysis_ready(fake_analysis())
    wait_until(lambda: not panel.is_busy() and fake.count("/chat/completions") == 1, 8000)
    check(client.free_models is None and "下架" in bubbles(panel, "error")[-1].label.text(), "404 → 模型下架，清掉列表")
    QTest.mouseClick(bubbles(panel, "error")[-1].buttons[0], Qt.MouseButton.LeftButton)
    check(wait_until(lambda: fake.count("/models") == 1 and not panel.is_busy(), 8000), "重試時重新抓模型列表")
    fake.requests.clear()
    truncated = {"id": "gen-2", "choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": "",
                                                                                    "reasoning": "想很久…"}}]}
    fake.queue = [(200, truncated, 0)]
    n_cards = len(panel.suggestion_cards())
    panel.analysis_ready(fake_analysis())
    check(wait_until(lambda: len(panel.suggestion_cards()) == n_cards + 3, 8000), "想太久被截斷（內容空的）→ 自動再問一次 → 成功")
    chats = fake.chats()
    check(len(chats) == 2 and chats[0]["reasoning"] == REASONING_LOW and chats[1]["reasoning"] == REASONING_OFF
          and "response_format" in chats[1], "第二次關掉思考（其他參數一樣）")
    fake.queue = [(200, chat_payload(""), 0)]
    n_err = len(bubbles(panel, "error"))
    panel.analysis_ready(fake_analysis())
    wait_until(lambda: len(bubbles(panel, "error")) > n_err, 8000)
    check("沒有給出內容" in bubbles(panel, "error")[-1].label.text(), "空的回覆（不是被截斷）→ 請再試一次")

    # 2026-12-01 使用者回報：聊天室只顯示一段沒寫完的 `{"summary": "…", "suggestions": [{"effect": "re`
    full = advice_text()
    cut_after_one = full[:full.index('{"effect": "compressor"')] + '{"effect": "compressor", "param": "inp'
    cut_in_summary = full[:30]

    def cut_payload(text: str) -> dict:
        return {"id": "gen-3", "choices": [{"finish_reason": "length", "message": {"role": "assistant", "content": text}}]}

    def raw_json_shown() -> bool:
        return any('{"summary"' in b.label.text() or '"suggestions"' in b.label.text() for b in bubbles(panel, "ai"))

    fake.requests.clear()
    fake.queue = [(200, cut_payload(cut_after_one), 0)]
    n_cards = len(panel.suggestion_cards())
    panel.analysis_ready(fake_analysis())
    check(wait_until(lambda: len(panel.suggestion_cards()) == n_cards + 3, 8000) and not raw_json_shown(),
          "JSON 寫到一半被截斷（有內容）→ 不思考再問一次 → 成功，沒有顯示原始 JSON")
    chats = fake.chats()
    check(len(chats) == 2 and chats[1]["reasoning"] == REASONING_OFF, "第二次關掉思考")
    fake.requests.clear()
    fake.queue = [(200, cut_payload(cut_after_one), 0), (200, cut_payload(cut_after_one), 0)]
    n_cards = len(panel.suggestion_cards())
    panel.analysis_ready(fake_analysis())
    wait_until(lambda: not panel.is_busy() and fake.count("/chat/completions") == 2, 8000)
    wait_until(lambda: len(panel.suggestion_cards()) > n_cards, 3000)
    note = bubbles(panel, "note")[-1]
    rec = panel.record()
    check(rec.advice is not None and rec.advice.summary == ADVICE["summary"] and len(rec.advice.suggestions) == 1
          and len(panel.suggestion_cards()) == n_cards + 1 and not raw_json_shown() and rec.text == "",
          "重問還是被截斷 → 救回寫完的總評和 1 個建議（第 2 個沒寫完的不顯示），沒有顯示原始 JSON")
    check("截斷" in note.label.text() and note.buttons and note.buttons[0].text() == "請 AI 重新給建議",
          "下面說明「被截斷了，只顯示寫完的部分」＋「請 AI 重新給建議」")
    check(panel._history[-1]["content"] == rec.reply_text() and '"compressor", "param": "inp' not in panel._history[-1]["content"],
          "追問用的對話紀錄放整理過的（不是沒寫完的 JSON）")
    fake.queue = [(200, cut_payload(cut_in_summary), 0), (200, cut_payload(cut_in_summary), 0)]
    n_err = len(bubbles(panel, "error"))
    panel.analysis_ready(fake_analysis())
    wait_until(lambda: len(bubbles(panel, "error")) > n_err, 8000)
    err = bubbles(panel, "error")[-1]
    check("沒寫完" in err.label.text() and err.buttons and err.buttons[0].text() == "重試" and not raw_json_shown(),
          "連總評都沒寫完 → 「AI 的回覆沒寫完」＋重試，不顯示原始 JSON")

    print("\n[6] 追問")
    fake.queue = []
    panel.analysis_ready(fake_analysis())
    wait_until(lambda: not panel.is_busy(), 8000)
    fake.requests.clear()
    context["state"] = "目前的混音設定：學員已經把 Input 轉到 +4"
    fake.queue = [(200, chat_payload("轉到 **+4 dB** 剛好。"), 0)]
    panel.input.setText("Input 要轉多少？")
    QTest.keyClick(panel.input, Qt.Key.Key_Return)
    check(panel.input.text() == "" and bubbles(panel, "user")[-1].label.text() == "Input 要轉多少？", "按 Enter 送出、顯示問題")
    check(wait_until(lambda: not panel.is_busy() and "+4 dB" in bubbles(panel, "ai")[-1].label.text(), 8000),
          "AI 的回答")
    msgs = fake.chats()[0]["messages"]
    check([m["role"] for m in msgs] == ["system", "user", "assistant", "user"] and json.loads(msgs[2]["content"])
          == ADVICE, "帶著前面的分析＋建議")
    check("Input 要轉多少？" in msgs[3]["content"] and "已經把 Input 轉到 +4" in msgs[3]["content"]
          and "不要用 JSON" in msgs[3]["content"] and "response_format" not in fake.chats()[0],
          "追問帶現在的設定、請它用一般文字")
    fake.queue = [(200, chat_payload("第二個回答"), 0)]
    panel.input.setText("那 Release 呢？")
    QTest.mouseClick(panel.send_button, Qt.MouseButton.LeftButton)
    wait_until(lambda: not panel.is_busy(), 8000)
    msgs = fake.chats()[1]["messages"]
    check(len(msgs) == 6 and msgs[4]["content"] == "轉到 **+4 dB** 剛好。", "第二次追問帶上一輪的問答")
    check(fake.chats()[1].get("reasoning") == REASONING_LOW, "追問也用思考量 low")
    fake.requests.clear()
    fake.queue = [(200, truncated, 0), (200, chat_payload("不思考的回答"), 0)]
    panel.input.setText("第三個問題")
    QTest.keyClick(panel.input, Qt.Key.Key_Return)
    wait_until(lambda: not panel.is_busy(), 8000)
    chats = fake.chats()
    check(len(chats) == 2 and chats[1]["reasoning"] == REASONING_OFF and chats[1]["messages"] == chats[0]["messages"]
          and bubbles(panel, "ai")[-1].label.text() == "不思考的回答"
          and [b.label.text() for b in bubbles(panel, "user")].count("第三個問題") == 1,
          "追問被截斷 → 同一個問題不思考再問一次（問題只出現一次）")
    fake.requests.clear()
    fake.queue = [(200, chat_payload("LA-2A 是一種很溫柔的壓縮器……"), 0)]
    panel.input.setText("LA2A是甚麼")
    QTest.keyClick(panel.input, Qt.Key.Key_Return)
    wait_until(lambda: not panel.is_busy(), 8000)
    last = fake.chats()[0]["messages"][-1]["content"]
    check(last.startswith("LA2A是甚麼") and "已經把 Input 轉到 +4" not in last and "學員現在的設定" not in last
          and "不要給調整建議" in last, "問觀念（LA2A是甚麼）：送出去的問題沒附目前的設定、請它只解釋（使用者回報）")

    print("\n[7] 取消")
    fake.queue = [(200, chat_payload("太慢了"), 3.0)]
    panel.input.setText("慢慢想")
    QTest.keyClick(panel.input, Qt.Key.Key_Return)
    wait_until(lambda: panel._thinking is not None, 2000)
    pump(300)
    QTest.mouseClick(panel._thinking.cancel_button, Qt.MouseButton.LeftButton)
    check(wait_until(lambda: not panel.is_busy(), 2000) and bubbles(panel, "note")[-1].label.text() == "已取消。",
          "按取消 → 馬上停、顯示已取消")
    pump(3200)
    check("太慢了" not in [b.label.text() for b in bubbles(panel, "ai")], "取消之後回覆不會再跑進來")

    print("\n[8] 存檔 → 還原")
    data = panel.saved_state()
    check(data and data["advice"]["suggestions"][1]["param"] == "input_gain_db" and data["analysis"]["findings"],
          "saved_state：最近一次的分析＋建議")
    check(KEY not in json.dumps(data, ensure_ascii=False), "存檔內容沒有金鑰")
    restored = AiChatPanel(settings, client)
    restored.set_context_provider(lambda: AiContext("目前的混音設定：還原後", False))
    restored.resize(420, 640)
    restored.show()
    restored.restore(json.loads(json.dumps(data, ensure_ascii=False)))
    pump(50)
    check(len(restored.suggestion_cards()) == 3 and any(isinstance(w, _AnalysisCard) for w in restored.messages())
          and any("上次的分析" in b.label.text() for b in bubbles(restored, "note")), "還原：分析卡片＋建議卡片")
    check(restored.analyze_button.text().endswith("重新分析") and "Nemotron" in restored.status_label.text(),
          "還原後按鈕是「重新分析」、顯示當時的模型")
    fake.requests.clear()
    fake.queue = [(200, chat_payload("還原後的回答"), 0)]
    restored.input.setText("繼續問")
    QTest.keyClick(restored.input, Qt.Key.Key_Return)
    wait_until(lambda: not restored.is_busy(), 8000)
    msgs = fake.chats()[0]["messages"]
    check([m["role"] for m in msgs] == ["system", "user", "assistant", "user"]
          and json.loads(msgs[2]["content"])["suggestions"][0]["param"] == "vocal_volume_db"
          and fake_analysis().prompt_text() in msgs[1]["content"], "還原後追問：用存檔的分析＋建議重建對話")
    only_analysis = AiChatPanel(settings, client)
    only_analysis.restore(AdviceRecord(fake_analysis()).to_dict())
    notes = bubbles(only_analysis, "note")
    check(any(b.buttons and b.buttons[0].text() == "請 AI 給建議" for b in notes), "只有分析（當時沒有 AI 建議）→「請 AI 給建議」")
    only_analysis.restore({"version": 99})
    check(only_analysis.record() is None and not only_analysis.suggestion_cards(), "格式不對 → 全新的對話")
    restored.reset()
    check(restored.record() is None and restored.saved_state() is None and len(restored.messages()) == 1,
          "清空：只剩使用說明")
    fake.queue = [(200, chat_payload("x"), 2.0)]
    restored.input.setText("關掉")
    QTest.keyClick(restored.input, Qt.Key.Key_Return)
    wait_until(lambda: restored._thinking is not None, 2000)
    restored.shutdown()
    check(restored._pending is None and not restored.is_busy() and restored._thinking is None,
          "shutdown：還在等的請求取消、按鈕恢復")
    for p in (panel, restored, only_analysis):
        p.close()
        p.deleteLater()
    fake.queue = []


# ── C. 混音頁（真實視窗） ──────────────────────────────

def instrumental(sec: float) -> np.ndarray:
    rng = np.random.default_rng(3)
    t = np.arange(int(sec * SR)) / SR
    sig = 0.12 * (np.sin(2 * np.pi * 110 * t) + 0.5 * np.sin(2 * np.pi * 165 * t)) + 0.03 * rng.standard_normal(t.size)
    return np.stack([sig, 0.9 * sig], axis=1).astype(np.float32)


def vocal(sec: float) -> np.ndarray:
    rng = np.random.default_rng(1)
    n = int(sec * SR)
    t = np.arange(n) / SR
    env = np.convolve((np.sin(2 * np.pi * 0.6 * t) > -0.1).astype(np.float64), np.ones(400) / 400, mode="same")
    tone = 0.5 * np.sin(2 * np.pi * 180 * t) + 0.25 * np.sin(2 * np.pi * 360 * t) + 0.12 * np.sin(2 * np.pi * 720 * t)
    hiss = 0.15 * rng.standard_normal(n) * (np.sin(2 * np.pi * 0.7 * t) > 0.6)
    sig = 0.5 * env * (tone + hiss)
    return np.stack([sig, sig], axis=1).astype(np.float32)


def loaded(name: str, samples: np.ndarray) -> LoadedAudio:
    return LoadedAudio(path=f"C:/fake/{name}.wav", filename=f"{name}.wav", sample_rate=SR, channels=2,
                       duration_sec=len(samples) / SR, envelope=_build_envelope(samples, 400), samples=samples)


def labels_ok(widget) -> tuple[list, list]:
    """(被切掉的文字, 小於 14px 的文字)：看得到、會換行的 QLabel 高度要放得下全部的字。"""
    cut, small = [], []
    for label in widget.findChildren(QLabel):
        if not label.isVisible() or not label.text():
            continue
        if label.wordWrap() and label.heightForWidth(label.width()) > label.height() + 1:
            cut.append(label.text()[:20])
        if QFontInfo(label.font()).pixelSize() < 14:
            small.append(label.text()[:20])
    return cut, small


def unread_section(page, fake: FakeOpenRouter) -> None:
    """對話視窗收起來的時候 AI 回了幾則 → 按鈕右上角紅點寫幾則；打開就清掉；開著的時候回覆不算未讀。"""
    from ui.pages.ai_chat import unread_badge_text

    button, panel = page._ai_button, page._ai_panel
    badge = button.badge()
    reopened_clean = button.unread() == 0 and panel.unread_count() == 0
    check(reopened_clean and not badge.isVisible(), "開專案還原的舊對話不算未讀：沒有紅點")
    if not panel.isVisible():
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    fake.queue = [(200, chat_payload("收起來之後才回的答案"), 1.0)]
    panel.input.setText("先問一個問題")
    QTest.keyClick(panel.input, Qt.Key.Key_Return)
    wait_until(lambda: panel._thinking is not None, 2000)
    QTest.mouseClick(panel.close_button, Qt.MouseButton.LeftButton)  # 等回覆的時候收起來
    check(button.isVisible() and button.unread() == 0 and not badge.isVisible(), "收起來、還沒回：沒有紅點")
    check(wait_until(lambda: panel._pending is None, 8000) and button.unread() == 1 and panel.unread_count() == 1,
          f"收起來的時候 AI 回了 → 紅點 1（{button.unread()}）")
    pump(50)

    def badge_ok(label: str) -> None:
        img = badge.grab().toImage()
        dpr = img.devicePixelRatio()
        px = img.pixelColor(int(5 * dpr), int(badge.height() / 2 * dpr))
        bg, gg = button.geometry(), badge.geometry()
        corner = bg.topRight()
        check(badge.isVisible() and px.red() > 180 and px.green() < 90 and px.blue() < 100
              and gg.contains(corner - QPoint(button.BADGE_INSET - 1, -button.BADGE_INSET))
              and gg.bottom() < bg.top() + bg.height() * 0.4 and page.rect().contains(gg),
              f"{label}：紅點（{px.name()}）掛在按鈕右上角、壓在上緣、不蓋「AI」字、整個在頁面裡（{gg.getRect()}）")

    badge_ok("1 則")
    check(badge.text() == "1" and "1 則新訊息" in button.toolTip(), f"寫「1」；提示文字：{button.toolTip().splitlines()[0]}")
    page.grab(button.geometry().adjusted(-12, -14, 14, 6)).save(str(SHOTS / "ai_button_unread_1.png"))
    hit = page.childAt(badge.geometry().center())
    check(hit is button or (hit is not None and button.isAncestorOf(hit)), "點紅點＝點按鈕（紅點不擋滑鼠）")
    fake.queue = [(200, chat_payload("第二則"), 0)]
    panel._ask("關著的時候再問一次")  # 例如學員打開問完又馬上收起來
    wait_until(lambda: panel._pending is None, 8000)
    fake.queue = [(429, {"error": {"code": 429, "message": "Rate limit exceeded"}}, 0)]
    panel._ask("又一個")
    wait_until(lambda: panel._pending is None, 8000)
    check(button.unread() == 3 and badge.text() == "3", f"再一個回答＋一個錯誤訊息（要學員處理）→ 3（{button.unread()}）")
    one = badge.width()
    button.set_unread(120)
    pump(30)
    check(unread_badge_text(120) == "99+" and unread_badge_text(7) == "7" and unread_badge_text(0) == ""
          and badge.text() == "99+" and badge.width() > one and badge.width() > badge.height(),
          f"超過 99 寫「99+」，變成膠囊形（{badge.width()}×{badge.height()}）")
    badge_ok("99+")
    page.grab(button.geometry().adjusted(-24, -14, 20, 6)).save(str(SHOTS / "ai_button_unread_99.png"))
    button.set_unread(panel.unread_count())
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    check(panel.isVisible() and panel.unread_count() == 0 and button.unread() == 0 and not badge.isVisible(),
          "按 AI 按鈕打開 → 看到了，紅點清掉（按鈕藏起來、紅點也藏起來）")
    QTest.mouseClick(panel.close_button, Qt.MouseButton.LeftButton)
    panel._notify_unread()  # 收起來時 AI 回了一則
    pump(30)
    page._go_to_step(0)
    shown_step1 = badge.isVisible()
    page._go_to_step(1)
    pump(30)
    check(not shown_step1 and badge.isVisible() and badge.text() == "1",
          "有未讀時回 Step1：按鈕跟紅點一起藏起來；回到 Step2 紅點還在")
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    check(panel.isVisible() and button.unread() == 0, "再打開 → 清掉")
    fake.queue = [(200, chat_payload("開著的時候回的"), 0)]
    panel._ask("開著問")
    wait_until(lambda: panel._pending is None, 8000)
    check(panel.unread_count() == 0, "對話視窗開著時的回覆：不算未讀")
    QTest.mouseClick(panel.close_button, Qt.MouseButton.LeftButton)
    fake.queue = [(200, chat_payload("x"), 0)]
    panel._ask("關著")
    wait_until(lambda: panel._pending is None, 8000)
    panel.reset()
    check(panel.unread_count() == 0 and button.unread() == 0, "清空對話（新混音／開別的專案）→ 紅點清掉")
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)


def part_c(fake: FakeOpenRouter) -> None:
    from ui.pages.ai_chat import BUTTON_SIZE, SETTINGS_PRIVACY_ACK, AnalysisProgressDialog, _AnalysisCard
    from ui.pages.mix_page import MixPage

    print("\n── C. 混音頁（真實視窗） ──")
    project_store.PROJECTS_DIR = TMP / "projects"
    settings = temp_settings("page")
    ai_client.save_api_key(KEY, settings)
    client = ai_client.OpenRouterClient(base_url=fake.base_url, chat_timeout_ms=8000, meta_timeout_ms=8000)
    page = MixPage(settings=settings, client=client)
    page.resize(1460, 960)
    page.show()
    QTest.qWaitForWindowExposed(page)
    button, panel = page._ai_button, page._ai_panel

    print("[9] 按鈕只在 Step2")
    check(not button.isVisible() and not panel.isVisible(), "Step1：沒有 AI 按鈕")
    page._audio = {"instrumental": loaded("伴奏", instrumental(9.0)), "vocal": loaded("人聲", vocal(7.0))}
    page._project_name_input.setText("AI 測試")
    page._project_name_auto = False
    page._refresh_all()
    page._on_start_mixing()
    pump(150)
    ws = page._workspace
    check(button.isVisible() and not panel.isVisible(), "Step2：右下角出現 AI 按鈕，對話視窗先關著")
    for size in ((1460, 960), (1060, 720)):
        page.resize(*size)
        pump(150)
        bg, pg = button.geometry(), page.rect()
        check(pg.contains(bg) and pg.right() - bg.right() >= 20 and pg.bottom() - bg.bottom() >= 20
              and bg.width() == BUTTON_SIZE, f"{size[0]} 寬：按鈕在右下角、整顆在頁面裡（{bg.getRect()}）")
    from ui.pages.ai_chat import PANEL_ASPECT, panel_geometry
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    pump(100)
    pr = panel.geometry()
    old_area = 420 * 600  # 改大之前（2026-11-02）在 1060×720 是 420×600
    check(panel.isVisible() and page.rect().contains(pr) and abs(pr.width() / pr.height() - PANEL_ASPECT) < 0.01
          and pr.height() >= page.height() - 40 and pr.width() * pr.height() > old_area and not button.isVisible(),
          f"點按鈕 → 對話視窗寬:高維持 7:10、高度用滿混音頁、比以前大（{pr.getRect()}），按鈕先藏起來")
    wide = panel_geometry(1460, 960)
    check(abs(wide.width() / wide.height() - PANEL_ASPECT) < 0.01 and wide.width() <= 1460 * 0.55 + 1,
          f"寬螢幕（1460×960）也照比例：{wide.getRect()}")
    check(panel.privacy_button is not None, "第一次用：說明")
    QTest.mouseClick(panel.privacy_button, Qt.MouseButton.LeftButton)
    pump(100)
    page.grab().save(str(SHOTS / "page_1060_open.png"))
    cut, small = labels_ok(panel)
    check(not cut and not small, f"1060×720：對話視窗的文字沒被切、都 ≥14px（被切：{cut or '無'}；太小：{small or '無'}）")
    QTest.mouseClick(panel.close_button, Qt.MouseButton.LeftButton)
    check(not panel.isVisible() and button.isVisible(), "✕ → 收起來、AI 按鈕回來")
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    check(panel.isVisible() and not button.isVisible(), "再按 AI 按鈕 → 打開")

    print("\n[10] 真的按「分析我的混音」")
    eng = ws._engine
    eng.master_volume = 0.0  # 真的開串流、但不出聲
    ws._on_play_toggle(True)
    pump(300)
    was_playing = eng.is_playing()
    if not was_playing:
        print(f"  [SKIP] 無法開啟輸出裝置，略過「分析前先暫停」（{ws._transport._error_label.text()}）")
    fake.requests.clear()
    QTest.mouseClick(panel.analyze_button, Qt.MouseButton.LeftButton)
    dialog = page._analysis_dialog
    check(isinstance(dialog, AnalysisProgressDialog) and dialog.isVisible() and not page._export_button.isEnabled(),
          "背景分析＋進度視窗（匯出停用）")
    if was_playing:
        check(not eng.is_playing(), "先暫停播放（分析跟播放共用同一個 VST 實體）")
    dialog.grab().save(str(SHOTS / "analysis_progress.png"))
    check(wait_until(lambda: page._analysis_thread is None, 60000), "分析跑完")
    check(any(isinstance(w, _AnalysisCard) for w in panel.messages()), "分析卡片")
    check(wait_until(lambda: len(panel.suggestion_cards()) == 3, 8000), "AI 建議卡片")
    req = fake.chats()[0]["messages"][1]["content"]
    check("目前的混音設定" in req and "1176 壓縮（開著）" in req and "人聲比伴奏" in req,
          "請求裡是真的分析數字＋工作區現在的設定")
    check(page._export_button.isEnabled(), "分析完：匯出可以按了")
    pump(300)  # 等版面排好（卡片剛加進去）
    page.grab().save(str(SHOTS / "page_1060_advice.png"))
    cut, small = labels_ok(panel)
    check(not cut and not small, f"建議卡片的文字沒被切、都 ≥14px（被切：{cut or '無'}；太小：{small or '無'}）")
    check(panel.scroll.horizontalScrollBar().maximum() == 0, "對話視窗沒有橫向捲軸")

    print("\n[11] 帶我去調")
    cards = panel.suggestion_cards()
    QTest.mouseClick(cards[1].guide_button, Qt.MouseButton.LeftButton)  # 1176 Input
    pump(150)
    guide = page._guide
    tab = page._stage_tabs._panel_btns["compressor"]
    knob = ws._compressor_panel._input_knob
    check(not panel.isVisible() and tab.isChecked() and ws._compressor_panel.isVisible(),
          "收起對話視窗、打開「壓縮」分頁")
    ring = guide.ring_rect() if guide is not None else None
    knob_rect = knob.rect().translated(knob.mapTo(page, QPoint(0, 0)))
    check(ring is not None and ring.contains(knob_rect.center()) and ring.width() <= knob_rect.width() + 13,
          f"框住 INPUT 旋鈕（框 {ring.getRect() if ring else None}、旋鈕 {knob_rect.getRect()}）")
    viewport = page.findChild(QScrollArea, "mixScroll").viewport()
    vp = viewport.rect().translated(viewport.mapTo(page, QPoint(0, 0)))
    check(vp.contains(knob_rect.center()), "捲到看得到旋鈕")
    check(guide is not None and "+4 dB" in guide.text() and guide.callout_rect() is not None
          and vp.intersects(guide.callout_rect()), "旁邊有提示（建議值）")
    page.grab().save(str(SHOTS / "page_1060_guide.png"))
    hit = page.childAt(knob_rect.center())
    check(hit is knob or (hit is not None and knob.isAncestorOf(hit)),
          f"框不擋滑鼠：旋鈕中心點到的是旋鈕本身（{type(hit).__name__ if hit else None}），學員直接動手調")
    QTest.mouseClick(cards[2].guide_button, Qt.MouseButton.LeftButton)  # 修飾EQ 空氣感
    pump(150)
    curve = ws._modify_eq_panel._curve
    node = curve.node_rect("air")
    node_center = node.center() + curve.mapTo(page, QPoint(0, 0))
    ring = page._guide.ring_rect() if page._guide else None
    check(ring is not None and ws._modify_eq_panel.isVisible() and not ws._compressor_panel.isVisible()
          and abs(ring.center().x() - node_center.x()) <= 1 and abs(ring.center().y() - node_center.y()) <= 1,
          "修飾EQ 的頻段：框住曲線上那個節點（壓縮分頁收起來）")
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    check(panel.isVisible() and page._guide is None, "再打開對話視窗：提示框收掉、對話還在")
    QTest.mouseClick(cards[0].guide_button, Qt.MouseButton.LeftButton)  # 人聲音量推桿
    pump(150)
    slider = ws._headers["vocal"]._slider
    ring = page._guide.ring_rect() if page._guide else None
    check(ring is not None and ring.contains(slider.rect().center() + slider.mapTo(page, QPoint(0, 0))),
          "音量推桿：框住人聲軌的推桿")
    failed = []
    for control in CONTROLS:
        ok = page.guide_to(control.effect, control.param, control.label)
        pump(40)
        g = page._guide
        if not ok or g is None or g.ring_rect() is None or not vp.contains(g.ring_rect().center()):
            failed.append(control.code)
    check(not failed, f"每一個控制代號（{len(CONTROLS)} 個）都帶得到、框得到、看得到（失敗：{failed or '無'}）")
    check(not page.guide_to("delay", "time") and not page.guide_to("vst:12345678", "x"), "清單外的效果器：不動作")
    page._go_to_step(0)
    check(page._guide is None and not button.isVisible(), "回 Step1：提示框、按鈕都收掉")
    page._go_to_step(1)

    print("\n[12] 存專案 → 開啟")
    QTest.mouseClick(page._save_button, Qt.MouseButton.LeftButton)
    pid = page._current_project_id
    record = json.loads((project_store.PROJECTS_DIR / f"{pid}.json").read_text(encoding="utf-8"))
    ai = record.get("ai_advice") or {}
    check(ai.get("advice", {}).get("summary") == ADVICE["summary"] and ai.get("analysis", {}).get("findings")
          and KEY not in json.dumps(record, ensure_ascii=False), "專案檔有 ai_advice（分析＋建議），沒有金鑰")
    old_id = project_store.save_project(None, "舊專案", record["tracks"])  # 沒有 ai_advice 的舊格式
    check("ai_advice" not in json.loads((project_store.PROJECTS_DIR / f"{old_id}.json").read_text(encoding="utf-8")),
          "沒分析過就不寫 ai_advice")
    page._audio = {"instrumental": None, "vocal": None}
    page._on_start_mixing()  # 沒有兩軌：什麼都不做

    def reopen(project_id: str) -> None:
        page._start_load = lambda slot, path: None  # 不真的讀檔：直接塞回剛才的音訊
        page.open_project(project_id)
        page._audio = {"instrumental": loaded("伴奏", instrumental(9.0)), "vocal": loaded("人聲", vocal(7.0))}
        page._maybe_auto_advance()
        pump(150)

    reopen(pid)
    check(page._stack.currentIndex() == 1 and len(panel.suggestion_cards()) == 3
          and any("上次的分析" in b.label.text() for b in bubbles(panel, "note")), "開專案：還原上次的分析＋建議")
    restored_findings = json.loads(json.dumps(panel.record().analysis.to_dict()["findings"], ensure_ascii=False))
    check(restored_findings == ai["analysis"]["findings"], "分析數字一樣")
    reopen(old_id)
    check(panel.record() is None and not panel.suggestion_cards(), "舊專案（沒有 ai_advice）：全新的對話")
    page.grab().save(str(SHOTS / "page_reopened.png"))

    print("\n[12b] 未讀紅點（2026-11-10：類似 LINE 未讀訊息）")
    unread_section(page, fake)

    print("\n[13] 關 App 時")
    QTest.mouseClick(button, Qt.MouseButton.LeftButton) if not panel.isVisible() else None
    fake.queue = [(200, chat_payload("太晚了"), 2.0)]
    panel.input.setText("最後一個問題")
    QTest.keyClick(panel.input, Qt.Key.Key_Return)
    wait_until(lambda: panel._thinking is not None, 2000)
    pump(200)
    panel.grab().save(str(SHOTS / "panel_waiting.png"))
    cut, small = labels_ok(panel)
    check("一兩分鐘" in " ".join(lab.text() for lab in panel._thinking.findChildren(QLabel)) and not cut and not small,
          f"等待中：提示要等一兩分鐘、文字沒被切（被切：{cut or '無'}；太小：{small or '無'}）")
    QTest.mouseClick(panel.analyze_button, Qt.MouseButton.LeftButton)
    check(page._analysis_thread is None, "等 AI 回覆時不能同時分析")
    page.shutdown()
    check(panel._pending is None, "shutdown：還在等的 AI 請求取消")
    page.close()
    page.deleteLater()
    pump(100)
    check(settings.value(SETTINGS_PRIVACY_ACK, False, type=bool), "「看過說明」記在暫存設定")


def main() -> None:
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    font = QFont(theme.FONT_FAMILY)
    font.setPixelSize(14)
    app.setFont(font)
    os.environ.pop(ai_client.ENV_API_KEY, None)
    user = QSettings("MixMentor", "MixMentor")
    from ui.pages.ai_chat import SETTINGS_PRIVACY_ACK
    ack_before = user.value(SETTINGS_PRIVACY_ACK)
    fake = FakeOpenRouter()

    part_a()
    part_b(fake)
    part_c(fake)

    user.sync()
    check(user.value(SETTINGS_PRIVACY_ACK) == ack_before, "使用者的 QSettings 沒被碰（看過說明的值沒變）")
    fake.server.shutdown()
    print(f"\n截圖：{SHOTS}")
    print()
    if _fails:
        print(f"❌ {len(_fails)} 項失敗：")
        for m in _fails:
            print("   -", m)
        sys.exit(1)
    print("✅ 全部通過")


if __name__ == "__main__":
    main()
