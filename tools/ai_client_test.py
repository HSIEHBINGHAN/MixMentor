"""AI 混音建議第 1 步：OpenRouter 連線＋設定頁金鑰（2026-10-29）的測試。在專案根目錄執行：
    python tools/ai_client_test.py          (Windows 中文輸出：set PYTHONIOENCODING=utf-8)
    python tools/ai_client_test.py --live   另外抓一次真的 OpenRouter 模型列表（不用金鑰、不算次數）

**不打真的 API、不用真的金鑰**：本機起一個假的 OpenRouter（`http.server`），`OpenRouterClient` 指過去。
金鑰存在暫存 ini，環境變數 `OPENROUTER_API_KEY` 測試開始時先拿掉，最後確認使用者的 QSettings 沒被碰。

A. 純函式：金鑰清理／檢查／遮罩、存取（暫存 ini、環境變數）、免費模型篩選與挑選、剩餘次數、回覆文字、錯誤訊息
B. 連線（假伺服器）：標頭（Bearer、沒有歸屬標頭）、請求內容（中文不跑掉）、各種錯誤碼、200 裡的 error、
   看不懂的回覆、逾時、連不上、取消、請求物件用完會清掉；「測試連線」流程的成功／各步驟失敗
C. 設定頁（真實視窗）：版面、字級、顯示／隱藏、儲存（清理、空白、格式警告）、沒儲存就測、測試連線成功／失敗、
   測試中按鈕停用、清除（確認／取消）、環境變數、關 App 時取消；開發者視窗只顯示遮過的金鑰
截圖存在 %TEMP%\\mixmentor_ai_client。
"""
import json
import os
import socket
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QEvent, QEventLoop, QSettings, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget  # noqa: E402

from ui import ai_client, theme  # noqa: E402
from ui.ai_client import (  # noqa: E402
    ConnectionTest, FreeModel, KeyInfo, OpenRouterClient, chat_text, check_api_key, clean_api_key,
    error_message, free_models, mask_key, parse_key_info, pick_free_model,
)

SHOTS = Path(tempfile.gettempdir()) / "mixmentor_ai_client"
TMP = Path(tempfile.mkdtemp(prefix="mixmentor_ai_"))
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


# 模型列表的樣本：免費／付費、能看圖、支援 JSON schema、審查用、寫程式用、只輸出圖片、壞掉的項目
def model_entry(model_id, image=False, schema=False, ctx=131072, outputs=("text",)):
    return {
        "id": model_id, "name": model_id.split("/")[-1].replace(":free", " (free)"), "context_length": ctx,
        "architecture": {"input_modalities": ["text", "image"] if image else ["text"], "output_modalities": list(outputs)},
        "supported_parameters": ["tools"] + (["structured_outputs"] if schema else []),
    }


MODELS_FULL = [
    model_entry("openai/gpt-paid", image=True, schema=True),
    model_entry("nvidia/nemotron-3.5-super-vl:free", image=True, schema=True, ctx=1000000),
    model_entry("google/gemma-4-31b-it:free", image=True, ctx=262144),
    model_entry("nvidia/nemotron-3.5-content-safety:free", image=True),
    model_entry("cohere/north-mini-code:free", schema=True, ctx=900000),
    model_entry("someone/image-maker:free", outputs=("image",)),
    "壞掉的項目",
    {"name": "沒有 id"},
]
MODELS_NO_PREFERRED = [
    model_entry("a/small:free", ctx=65536),
    model_entry("b/big:free", ctx=262144),
    model_entry("c/schema:free", schema=True, ctx=32768),
    model_entry("d/vision:free", image=True, ctx=128000),
    model_entry("e/llama-guard:free", schema=True, ctx=999999),
]


# ── 假的 OpenRouter ───────────────────────────────────

class FakeOpenRouter:
    """`/api/v1/key`、`/api/v1/models`、`/api/v1/chat/completions`。`override()` 換掉某個端點的回應。"""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.models = MODELS_FULL
        self.free_used = 0
        self.overrides: dict = {}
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
                status, payload, delay = fake.respond(method, self.path, self.headers, body)
                if delay:
                    time.sleep(delay)
                data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass  # 客戶端已經放棄（逾時／取消）

            def do_GET(self) -> None:  # noqa: N802
                self._serve("GET")

            def do_POST(self) -> None:  # noqa: N802
                self._serve("POST")

        class Server(ThreadingHTTPServer):
            def handle_error(self, request, client_address) -> None:
                pass  # 客戶端逾時／取消時連線被中斷，不用印出來

        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}/api/v1"

    def reset(self) -> None:
        self.requests.clear()
        self.overrides.clear()
        self.models = MODELS_FULL
        self.free_used = 0

    def override(self, method: str, path: str, status: int, payload, delay: float = 0.0) -> None:
        self.overrides[(method, path)] = (status, payload, delay)

    def paths(self) -> list[str]:
        return [f"{r['method']} {r['path']}" for r in self.requests]

    def respond(self, method, path, headers, body):
        if (method, path) in self.overrides:
            return self.overrides[(method, path)]
        auth = headers.get("Authorization", "")
        if path == "/api/v1/models" and method == "GET":
            return 200, {"data": self.models}, 0
        if path == "/api/v1/key" and method == "GET":
            if not auth.startswith("Bearer sk-or-"):
                return 401, {"error": {"code": 401, "message": "No auth credentials found"}}, 0
            return 200, {"data": {"label": "sk-or-v1-012...def", "is_free_tier": True, "free_model_daily_requests": {
                "used": self.free_used, "limit": 50, "remaining": 50 - self.free_used}}}, 0
        if path == "/api/v1/chat/completions" and method == "POST":
            if not auth.startswith("Bearer sk-or-"):
                return 401, {"error": {"code": 401, "message": "No auth credentials found"}}, 0
            self.free_used += 1
            return 200, {"id": "gen-1", "choices": [{"message": {"role": "assistant", "content": "OK"}}]}, 0
        return 404, {"error": {"code": 404, "message": "Not Found"}}, 0


def wait_signal(signal, timeout_ms: int = 8000):
    box: list = []
    loop = QEventLoop()

    def done(value) -> None:
        box.append(value)
        loop.quit()

    signal.connect(done)
    QTimer.singleShot(timeout_ms, loop.quit)
    if not box:
        loop.exec()
    return box[0] if box else None


def wait_until(cond, timeout_ms: int = 8000) -> bool:
    deadline = time.perf_counter() + timeout_ms / 1000
    while not cond():
        if time.perf_counter() > deadline:
            return False
        QTest.qWait(20)
    return True


def closed_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


# ── A. 純函式 ─────────────────────────────────────────

def part_functions() -> None:
    print("\n[A1] 金鑰：清理、檢查、遮罩")
    check(clean_api_key(f'  "{KEY}"\n') == KEY and clean_api_key(f"'{KEY}'") == KEY, "頭尾空白、引號會去掉")
    check(check_api_key(KEY) == "", "正常的金鑰沒問題")
    check("貼上" in check_api_key(""), "空的 → 請先貼上")
    check("空白" in check_api_key("sk-or-v1-abc def"), "中間有空白 → 擋下")
    check("字元" in check_api_key("sk-or-v1-金鑰"), "有中文 → 擋下")
    check(ai_client.looks_like_openrouter_key(KEY) and not ai_client.looks_like_openrouter_key("abc123"),
          "sk-or- 開頭才像 OpenRouter 的金鑰")
    masked = mask_key(KEY)
    check(masked == "sk-or-v1-…cdef" and KEY not in masked, f"遮罩：{masked}")
    check(mask_key("") == "" and mask_key("short") == "•••••", "太短的整個遮掉")

    print("\n[A2] 金鑰存取（暫存 ini、環境變數）")
    s = temp_settings("store")
    check(ai_client.stored_api_key(s) == "" and ai_client.api_key(s) == "" and ai_client.api_key_source(s) == "",
          "一開始什麼都沒有")
    ai_client.save_api_key(KEY, s)
    check(ai_client.stored_api_key(s) == KEY and ai_client.api_key_source(s) == "settings", "存了讀得回來")
    check(KEY in (TMP / "store.ini").read_text(encoding="utf-8"), "存在 ini 裡（明文，使用者選的）")
    os.environ[ai_client.ENV_API_KEY] = "sk-or-v1-env"
    check(ai_client.api_key(s) == KEY, "設定頁存的優先於環境變數")
    ai_client.clear_api_key(s)
    check(ai_client.stored_api_key(s) == "" and not s.contains(ai_client.SETTINGS_KEY_API_KEY), "清除 → 整個拿掉")
    check(ai_client.api_key(s) == "sk-or-v1-env" and ai_client.api_key_source(s) == "env", "沒存 → 用環境變數")
    del os.environ[ai_client.ENV_API_KEY]

    print("\n[A2b] 下載版內建的金鑰（打包時 --bundle-key 才有；這裡用假的金鑰、暫存檔）")
    check(ai_client.bundled_api_key() == "", "開發時沒有內建金鑰")
    blob = ai_client.encode_bundled_key(KEY)
    check(KEY.encode() not in blob and b"sk-or" not in blob and ai_client.decode_bundled_key(blob) == KEY,
          "混淆後檔案裡看不到原文、解得回來")
    check(ai_client.decode_bundled_key(b"not base64!!") == "", "壞掉的檔案 → 當作沒有")
    fake_file = TMP / "trial.key"
    fake_file.write_bytes(blob)
    original_path = ai_client._bundled_key_path
    ai_client._bundled_key_path = lambda: fake_file
    ai_client._bundled_cache.clear()
    try:
        check(ai_client.api_key(s) == KEY and ai_client.api_key_source(s) == "bundled", "沒存、沒環境變數 → 用內建的")
        ai_client.save_api_key("sk-or-v1-mine", s)
        check(ai_client.api_key(s) == "sk-or-v1-mine" and ai_client.api_key_source(s) == "settings", "自己存的優先於內建的")
        os.environ[ai_client.ENV_API_KEY] = "sk-or-v1-env"
        ai_client.clear_api_key(s)
        check(ai_client.api_key_source(s) == "env", "環境變數也優先於內建的")
        del os.environ[ai_client.ENV_API_KEY]
    finally:
        ai_client._bundled_key_path = original_path
        ai_client._bundled_cache.clear()
    check(ai_client.bundled_api_key() == "", "還原：沒有內建金鑰")

    print("\n[A3] 免費模型篩選與挑選")
    models = free_models(MODELS_FULL)
    ids = [m.id for m in models]
    check("openai/gpt-paid" not in ids and "someone/image-maker:free" not in ids and len(ids) == 4,
          f"只留免費、輸出文字的，壞掉的項目略過（{len(ids)} 個）")
    first = models[0]
    check(first.image_input and first.structured_outputs and first.context_length == 1000000,
          "能看圖／JSON schema／context 都讀到")
    check(pick_free_model(models).id == "nvidia/nemotron-3.5-super-vl:free", "照偏好清單挑第一個")
    check(pick_free_model([m for m in models if "nemotron-3.5-super" not in m.id]).id == "google/gemma-4-31b-it:free",
          "第一個不在 → 挑偏好清單的下一個")
    rest = free_models(MODELS_NO_PREFERRED)
    check(pick_free_model(rest).id == "c/schema:free", "偏好的都不在 → 支援 JSON schema 的優先（審查用的排除）")
    check(pick_free_model(rest, need_image=True).id == "d/vision:free", "要看圖 → 只挑能看圖的")
    check(pick_free_model([m for m in rest if m.id != "c/schema:free"]).id == "b/big:free",
          "再來挑 context 最長的")
    check(pick_free_model(free_models([model_entry("x/guard:free"), model_entry("y/code:free")])) is None,
          "只剩審查／寫程式用的 → 沒有可用的")
    check(pick_free_model([]) is None and pick_free_model(rest[:3], need_image=True) is None, "空的／沒有能看圖的 → None")

    print("\n[A4] 剩餘次數、回覆文字")
    info = parse_key_info({"data": {"label": "x", "is_free_tier": True,
                                    "free_model_daily_requests": {"used": 3, "limit": 50, "remaining": 47}}})
    check(info == KeyInfo("x", True, 3, 50, 47), "完整的金鑰資訊")
    info = parse_key_info({"data": {}})
    check(info.free_remaining is None and info.is_free_tier is None, "欄位沒有 → None，不會壞")
    try:
        parse_key_info({"nope": 1})
        check(False, "沒有 data 要丟 ValueError")
    except ValueError:
        check(True, "沒有 data → ValueError")
    check(chat_text({"choices": [{"message": {"content": "你好"}}]}) == "你好", "content 是字串")
    check(chat_text({"choices": [{"message": {"content": [{"type": "text", "text": "A"}, {"text": "B"}]}}]}) == "AB",
          "content 分段 → 接起來")
    check(chat_text({"choices": [{"message": {"content": None}}]}) == "", "content 是 null → 空字串")

    print("\n[A5] 錯誤訊息")
    cases = {401: "金鑰", 402: "餘額", 403: "審查", 404: "下架", 408: "逾時", 429: "50 次", 502: "供應商",
             503: "供應商", 500: "HTTP 500", 418: "HTTP 418"}
    bad = [code for code, word in cases.items() if word not in error_message(code)]
    check(not bad, f"每個狀態碼都有對應的中文{'' if not bad else f'（錯：{bad}）'}")
    msg = error_message(404, "No endpoints found matching your data policy (Free model publication)")
    check("隱私設定" in msg and ai_client.PRIVACY_PAGE_URL in msg, "404＋data policy → 指到隱私設定頁")


# ── B. 連線（假伺服器） ───────────────────────────────

def part_client(fake: FakeOpenRouter) -> None:
    client = OpenRouterClient(fake.base_url, meta_timeout_ms=3000, chat_timeout_ms=3000)

    print("\n[B1] 正常的請求")
    fake.reset()
    result = wait_signal(client.key_info(KEY).finished)
    check(result is not None and result.ok and result.data.free_remaining == 50, "GET /key → 剩 50 次")
    req = fake.requests[-1]
    headers = {k.lower(): v for k, v in req["headers"].items()}
    check(req["path"] == "/api/v1/key" and headers.get("authorization") == f"Bearer {KEY}", "路徑、Bearer 金鑰")
    check("x-title" not in headers and "http-referer" not in headers, "沒有送 App 歸屬標頭（不上排行榜）")
    result = wait_signal(client.models().finished)
    check(result.ok and len(result.data) == 4 and client.free_models == result.data, "GET /models → 4 個免費，存進 client")
    check("authorization" not in {k.lower() for k in fake.requests[-1]["headers"]}, "抓模型列表不送金鑰")
    messages = [{"role": "user", "content": "人聲太乾怎麼辦？"}]
    result = wait_signal(client.chat(KEY, "google/gemma-4-31b-it:free", messages, max_tokens=64,
                                     extra={"temperature": 0.3}).finished)
    check(result.ok and chat_text(result.data) == "OK" and result.elapsed > 0, "POST /chat/completions → 回覆文字")
    req = fake.requests[-1]
    body = json.loads(req["body"].decode("utf-8"))
    headers = {k.lower(): v for k, v in req["headers"].items()}
    check(req["method"] == "POST" and headers.get("content-type") == "application/json", "POST、Content-Type JSON")
    check(body == {"model": "google/gemma-4-31b-it:free", "messages": messages, "max_tokens": 64, "temperature": 0.3},
          "請求內容（中文沒跑掉、max_tokens、額外參數）")

    print("\n[B2] 錯誤")
    chat = "/api/v1/chat/completions"
    error_cases = [
        (401, {"error": {"code": 401, "message": "User not found."}}, 401, "金鑰", "User not found."),
        (402, {"error": {"code": 402, "message": "Insufficient credits"}}, 402, "餘額", "Insufficient"),
        (429, {"error": {"code": 429, "message": "Rate limit exceeded: free-models-per-day"}}, 429, "50 次", "free-models"),
        (404, {"error": {"code": 404, "message": "No endpoints found matching your data policy"}}, 404, "隱私設定", "data policy"),
        (503, {"error": {"code": 503, "message": "No available provider", "metadata": {"raw": "upstream busy"}}},
         503, "供應商", "upstream busy"),
        (500, b"<html>Internal Server Error</html>", 500, "HTTP 500", ""),
        (200, {"error": {"code": 502, "message": "Provider returned error"}}, 502, "供應商", "Provider returned"),
        (200, {"choices": [{"error": {"code": 429, "message": "upstream rate limited"}}]}, 429, "50 次", "upstream"),
        (200, b"{not json", 200, "看不懂", ""),
        (200, {"choices": []}, 200, "看不懂", ""),
    ]
    for status, payload, want_code, word, detail_word in error_cases:
        fake.reset()
        fake.override("POST", chat, status, payload)
        result = wait_signal(client.chat(KEY, "m:free", messages).finished)
        ok = (result is not None and not result.ok and result.status == want_code and word in result.error
              and detail_word in result.detail)
        check(ok, f"HTTP {status} {str(payload)[:46]} → {result.error if result else '沒有結果'}")

    print("\n[B3] 逾時、連不上、取消、清理")
    fake.reset()
    slow = OpenRouterClient(fake.base_url, meta_timeout_ms=300, chat_timeout_ms=300)
    fake.override("GET", "/api/v1/key", 200, {"data": {}}, delay=1.5)
    started = time.perf_counter()
    result = wait_signal(slow.key_info(KEY).finished)
    check(result is not None and not result.ok and result.status == 0 and "逾時" in result.error
          and time.perf_counter() - started < 1.4, f"300ms 沒回應 → 逾時（{result.error if result else '-'}）")
    # Windows 連到沒開的埠會重試約 2 秒才放棄，逾時要給長一點才看得到「連不上」
    dead = OpenRouterClient(f"http://127.0.0.1:{closed_port()}/api/v1", meta_timeout_ms=10000)
    result = wait_signal(dead.models().finished)
    check(result is not None and not result.ok and result.status == 0 and "連不上" in result.error,
          f"連不上 → {result.error if result else '-'}")
    fake.override("GET", "/api/v1/key", 200, {"data": {}}, delay=1.0)
    request = client.key_info(KEY)
    QTimer.singleShot(100, request.abort)
    result = wait_signal(request.finished)
    check(result is not None and not result.ok and result.error == "已取消。", "abort() → 已取消")
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    QTest.qWait(50)
    leftovers = [c for c in client.children() if isinstance(c, ai_client.AiRequest)]
    check(not leftovers, f"請求物件用完就清掉（剩 {len(leftovers)} 個）")

    print("\n[B4] 「測試連線」流程")
    fake.reset()
    test = ConnectionTest(client, KEY)
    progress: list[str] = []
    test.progress.connect(progress.append)
    test.start()
    report = wait_signal(test.finished)
    check(report is not None and report.ok and report.steps == ["key", "models", "chat", "key_after"],
          f"成功：確認金鑰 → 模型 → 回話 → 再查次數（{report.steps if report else '-'}）")
    check(report.text_model.id == "nvidia/nemotron-3.5-super-vl:free" and report.image_model.image_input,
          "挑到對話／看圖的模型")
    check(report.key_info.free_remaining == 49 and report.reply_text == "OK", "剩餘次數是回話之後的（49）")
    check(len(progress) == 3 and progress[0].startswith("確認金鑰") and "（3/3）" in progress[2],
          f"進度文字 3 段（{progress}）")
    sent = json.loads(next(r for r in fake.requests if r["method"] == "POST")["body"].decode("utf-8"))
    check(sent["max_tokens"] == ai_client.TEST_MAX_TOKENS and sent["messages"][0]["content"] == ai_client.TEST_PROMPT,
          "測試只問一句短的")

    fake.reset()
    fake.override("GET", "/api/v1/key", 401, {"error": {"code": 401, "message": "User not found."}})
    report = wait_signal(_run_test(client, KEY))
    check(not report.ok and report.steps == ["key"] and "金鑰" in report.error
          and not any(r["method"] == "POST" for r in fake.requests), "金鑰錯 → 停在第 1 步，沒有用掉次數")
    fake.reset()
    fake.models = [model_entry("x/guard:free")]
    report = wait_signal(_run_test(client, KEY))
    check(not report.ok and report.steps == ["key", "models"] and "找不到" in report.error, "沒有可用的免費模型 → 停在第 2 步")
    fake.reset()
    fake.override("POST", chat, 404, {"error": {"code": 404, "message": "No endpoints found matching your data policy"}})
    report = wait_signal(_run_test(client, KEY))
    check(not report.ok and report.steps == ["key", "models", "chat"] and "隱私設定" in report.error
          and "data policy" in report.detail, "隱私設定擋掉 → 停在第 3 步，有原文")
    fake.reset()
    fake.override("GET", "/api/v1/models", 200, {"data": MODELS_FULL}, delay=1.0)
    test = ConnectionTest(client, KEY)
    test.start()
    QTimer.singleShot(250, test.abort)
    report = wait_signal(test.finished)
    check(report is not None and not report.ok and report.error == "已取消。", "測到一半取消 → 已取消")


def _run_test(client, key):
    test = ConnectionTest(client, key)
    QTimer.singleShot(0, test.start)
    _run_test.keep = test  # 留著參考，等結果的時候不會被回收
    return test.finished


# ── C. 設定頁（真實視窗） ─────────────────────────────

def _texts(widget) -> list[str]:
    return [w.text() for w in widget.findChildren(QLabel) if w.isVisible()]


def _clipped_labels(widget) -> list[str]:
    """會換行的文字：實際高度放不下全部行數的（CLAUDE.md「重要的坑」第 29 點）。"""
    QTest.qWait(120)  # 版面更新是排進事件佇列的
    return [lb.text()[:14] for lb in widget.findChildren(QLabel)
            if lb.isVisible() and lb.wordWrap() and lb.text() and lb.height() < lb.heightForWidth(lb.width())]


def part_settings_page(fake: FakeOpenRouter) -> None:
    from ui.developer_window import DeveloperWindow
    from ui.pages.settings_page import SettingsPage

    SHOTS.mkdir(exist_ok=True)
    real = QSettings("MixMentor", "MixMentor")
    real_before = (real.contains(ai_client.SETTINGS_KEY_API_KEY), real.value(ai_client.SETTINGS_KEY_API_KEY))

    print("\n[C1] 版面")
    fake.reset()
    settings = temp_settings("page")
    client = OpenRouterClient(fake.base_url, meta_timeout_ms=3000, chat_timeout_ms=3000)
    win = QWidget()
    win.resize(840, 720)
    lay = QVBoxLayout(win)
    lay.setContentsMargins(0, 0, 0, 0)
    page = SettingsPage(settings=settings, client=client)
    lay.addWidget(page)
    win.show()
    QTest.qWaitForWindowExposed(win)
    QTest.qWait(150)
    edit, show_btn = page._ai_key_edit, page._ai_show_btn
    save_btn, test_btn, clear_btn = page._ai_save_btn, page._ai_test_btn, page._ai_clear_btn
    check("AI 混音建議" in _texts(page) and "OpenRouter API 金鑰" in _texts(page), "標題、欄位名稱")
    buttons = [show_btn, save_btn, test_btn, clear_btn]
    check(all(b.isVisible() and b.width() >= b.sizeHint().width() for b in buttons), "按鈕都看得到、文字完整")
    card_right = edit.mapTo(page, edit.rect().topRight()).x()
    show_right = show_btn.mapTo(page, show_btn.rect().topRight()).x()
    check(show_right > card_right and show_right < page.width(), "「顯示」在輸入框右邊、沒有超出頁面")
    small = [lb.text()[:10] for lb in page.findChildren(QLabel) + page.findChildren(QPushButton)
             if 0 < lb.font().pixelSize() < 14]
    check(not small, f"字級都 ≥ 14px{'' if not small else f'（太小：{small}）'}")
    check(edit.echoMode() == QLineEdit.EchoMode.Password and edit.text() == "", "金鑰欄位是密碼模式、一開始是空的")
    check(not page._ai_status.isVisible() and not page._ai_detail.isVisible(), "還沒操作時沒有狀態文字")
    scroll_bar = page.findChild(QWidget, "settingsScroll").verticalScrollBar()
    scroll_bar.setValue(scroll_bar.maximum())
    QTest.qWait(80)
    win.grab().save(str(SHOTS / "settings_ai_empty.png"))

    print("\n[C2] 顯示／隱藏、儲存")
    QTest.mouseClick(test_btn, Qt.MouseButton.LeftButton)
    check("還沒有金鑰" in page._ai_status.text() and not fake.requests, "沒有金鑰就按測試 → 提示去申請，沒有連線")
    edit.setFocus()
    QTest.keyClicks(edit, f'  "{KEY}"  ')
    QTest.mouseClick(show_btn, Qt.MouseButton.LeftButton)
    check(edit.echoMode() == QLineEdit.EchoMode.Normal and show_btn.text() == "隱藏", "按「顯示」→ 看得到、按鈕變「隱藏」")
    QTest.mouseClick(show_btn, Qt.MouseButton.LeftButton)
    check(edit.echoMode() == QLineEdit.EchoMode.Password and show_btn.text() == "顯示", "再按 → 遮起來")
    QTest.mouseClick(save_btn, Qt.MouseButton.LeftButton)
    check(ai_client.stored_api_key(settings) == KEY and edit.text() == KEY, "儲存 → 去掉空白、引號後存起來")
    check(page._ai_status.text().startswith("✓ 金鑰已儲存"), f"狀態：{page._ai_status.text()}")
    edit.setText("sk-or-v1-abc def")
    QTest.mouseClick(save_btn, Qt.MouseButton.LeftButton)
    check("空白" in page._ai_status.text() and ai_client.stored_api_key(settings) == KEY, "中間有空白 → 擋下，舊的不變")
    edit.setText("abcdefghijklmnopqrstuvwxyz")
    QTest.mouseClick(save_btn, Qt.MouseButton.LeftButton)
    check("不像 OpenRouter" in page._ai_status.text() and ai_client.stored_api_key(settings) == "abcdefghijklmnopqrstuvwxyz",
          "不是 sk-or- 開頭 → 存了但提醒")
    edit.setText(KEY)
    QTest.mouseClick(save_btn, Qt.MouseButton.LeftButton)
    edit.setText(KEY + "x")
    QTest.mouseClick(test_btn, Qt.MouseButton.LeftButton)
    check("還沒儲存" in page._ai_status.text() and not fake.requests, "輸入框改了沒儲存就測 → 提醒先儲存")
    edit.setText(KEY)

    print("\n[C3] 測試連線")
    fake.override("GET", "/api/v1/models", 200, {"data": MODELS_FULL}, delay=1.0)
    QTest.mouseClick(test_btn, Qt.MouseButton.LeftButton)
    wait_until(lambda: "（2/3）" in page._ai_status.text(), 3000)
    busy = (not test_btn.isEnabled() and not save_btn.isEnabled() and not clear_btn.isEnabled()
            and test_btn.text() == "測試中…" and "（2/3）" in page._ai_status.text())
    check(busy, f"測試中：三個按鈕停用、顯示進度（{page._ai_status.text()}）")
    check(wait_until(lambda: page._ai_test is None), "測試跑完")
    status = page._ai_status.text()
    check(status.startswith("✓ 連線成功") and "剩 49／50 次" in status and "nemotron-3.5-super-vl (free)" in status
          and "看圖用的模型" in status, f"成功：剩餘次數、模型\n{status}")
    check(test_btn.isEnabled() and test_btn.text() == "測試連線" and save_btn.isEnabled(), "按鈕恢復")
    check(KEY not in "\n".join(_texts(page)), "畫面上的文字沒有出現金鑰")
    clipped = _clipped_labels(page)
    check(not clipped, f"多行結果、說明文字都沒被切{'' if not clipped else f'（被切：{clipped}）'}")
    scroll_bar.setValue(scroll_bar.maximum())
    QTest.qWait(80)
    win.grab().save(str(SHOTS / "settings_ai_ok.png"))

    fake.reset()
    fake.override("GET", "/api/v1/key", 401, {"error": {"code": 401, "message": "User not found."}})
    QTest.mouseClick(test_btn, Qt.MouseButton.LeftButton)
    wait_until(lambda: page._ai_test is None)
    check(page._ai_status.text().startswith("✗ API 金鑰不對") and page._ai_detail.isVisible()
          and "User not found." in page._ai_detail.text(), "金鑰錯：紅字＋OpenRouter 原文")
    clipped = _clipped_labels(page)
    check(not clipped, f"錯誤訊息沒被切{'' if not clipped else f'（被切：{clipped}）'}")
    win.grab().save(str(SHOTS / "settings_ai_error.png"))
    fake.reset()
    fake.override("POST", "/api/v1/chat/completions", 404,
                  {"error": {"code": 404, "message": "No endpoints found matching your data policy"}})
    QTest.mouseClick(test_btn, Qt.MouseButton.LeftButton)
    wait_until(lambda: page._ai_test is None)
    check("隱私設定" in page._ai_status.text(), "隱私設定擋掉 → 說明要去哪裡改")

    print("\n[C4] 清除")
    fake.reset()

    def click_dialog_button(text: str) -> None:
        dialog = QApplication.activeModalWidget()
        btn = next((b for b in dialog.findChildren(QPushButton) if b.text() == text), None) if dialog else None
        if btn is not None:
            QTest.mouseClick(btn, Qt.MouseButton.LeftButton)

    QTimer.singleShot(300, lambda: click_dialog_button("取消"))
    QTest.mouseClick(clear_btn, Qt.MouseButton.LeftButton)
    check(ai_client.stored_api_key(settings) == KEY and edit.text() == KEY, "確認視窗按「取消」→ 金鑰還在")
    QTimer.singleShot(300, lambda: click_dialog_button("清除"))
    QTest.mouseClick(clear_btn, Qt.MouseButton.LeftButton)
    check(ai_client.stored_api_key(settings) == "" and edit.text() == "" and page._ai_status.text() == "已清除金鑰。",
          "按「清除」→ 金鑰清掉")
    QTest.mouseClick(clear_btn, Qt.MouseButton.LeftButton)
    check(page._ai_status.text() == "沒有已儲存的金鑰。", "沒有金鑰時按清除 → 直接說沒有（不跳確認視窗）")

    print("\n[C5] 關 App 時取消")
    ai_client.save_api_key(KEY, settings)
    fake.override("GET", "/api/v1/key", 200, {"data": {}}, delay=1.0)
    QTest.mouseClick(test_btn, Qt.MouseButton.LeftButton)
    QTest.qWait(100)
    page.shutdown()
    check(wait_until(lambda: page._ai_test is None, 3000) and page._ai_status.text() == "✗ 已取消。"
          and test_btn.isEnabled(), "測試中 shutdown() → 取消、按鈕恢復")
    win.close()

    print("\n[C6] 環境變數")
    fake.reset()
    os.environ[ai_client.ENV_API_KEY] = "sk-or-v1-from-env"
    page2 = SettingsPage(settings=temp_settings("env"), client=client)
    page2.resize(840, 720)
    page2.show()
    QTest.qWaitForWindowExposed(page2)
    check("環境變數" in page2._ai_status.text() and page2._ai_key_edit.text() == "", "沒存金鑰、有環境變數 → 說明用的是環境變數")
    QTest.mouseClick(page2._ai_test_btn, Qt.MouseButton.LeftButton)
    wait_until(lambda: page2._ai_test is None)
    sent = {r["headers"].get("Authorization") for r in fake.requests if r["path"] == "/api/v1/key"}
    check(page2._ai_status.text().startswith("✓") and sent == {"Bearer sk-or-v1-from-env"}, "測試用的是環境變數的金鑰")
    page2.close()
    del os.environ[ai_client.ENV_API_KEY]

    print("\n[C6b] 下載版內建的金鑰（假的金鑰、暫存檔）")
    fake.reset()
    fake_file = TMP / "trial_ui.key"
    fake_file.write_bytes(ai_client.encode_bundled_key("sk-or-v1-bundled"))
    original_path = ai_client._bundled_key_path
    ai_client._bundled_key_path = lambda: fake_file
    ai_client._bundled_cache.clear()
    try:
        page3 = SettingsPage(settings=temp_settings("bundled"), client=client)
        page3.resize(840, 720)
        page3.show()
        QTest.qWaitForWindowExposed(page3)
        check("內建" in page3._ai_status.text() and page3._ai_key_edit.text() == "",
              "沒存金鑰、有內建的 → 說明用內建的，輸入框不顯示內建金鑰")
        QTest.mouseClick(page3._ai_show_btn, Qt.MouseButton.LeftButton)
        check(page3._ai_key_edit.text() == "", "按「顯示」也看不到內建金鑰")
        QTest.mouseClick(page3._ai_test_btn, Qt.MouseButton.LeftButton)
        wait_until(lambda: page3._ai_test is None)
        sent = {r["headers"].get("Authorization") for r in fake.requests if r["path"] == "/api/v1/key"}
        check(page3._ai_status.text().startswith("✓") and sent == {"Bearer sk-or-v1-bundled"}, "測試連線用的是內建金鑰")
        page3.close()
    finally:
        ai_client._bundled_key_path = original_path
        ai_client._bundled_cache.clear()

    print("\n[C7] 開發者視窗")
    dev = DeveloperWindow()
    dev._settings = temp_settings("dev")
    dev._settings.setValue(ai_client.SETTINGS_KEY_API_KEY, KEY)
    dev._settings.setValue("master_volume", 80)
    dev.refresh()
    text = dev._output.toPlainText()
    check(KEY not in text and mask_key(KEY) in text and "master_volume" in text, "QSettings 區塊只顯示遮過的金鑰")
    dev._timer.stop()
    dev.close()

    real_after = (real.contains(ai_client.SETTINGS_KEY_API_KEY), real.value(ai_client.SETTINGS_KEY_API_KEY))
    check(real_after == real_before, "使用者的 QSettings 完全沒被碰")


def part_live() -> None:
    print("\n[L] 真的 OpenRouter 模型列表（不用金鑰、不算次數）")
    client = OpenRouterClient(meta_timeout_ms=20000)
    result = wait_signal(client.models().finished, 25000)
    if result is None or not result.ok:
        check(False, f"抓不到模型列表：{result.error if result else '逾時'}（{result.detail if result else ''}）")
        return
    text_model, image_model = pick_free_model(result.data), pick_free_model(result.data, need_image=True)
    print(f"  免費模型 {len(result.data)} 個：{', '.join(m.id for m in result.data)}")
    check(text_model is not None, f"對話用：{text_model.id if text_model else '-'}")
    check(image_model is not None, f"看圖用：{image_model.id if image_model else '-'}")


if __name__ == "__main__":
    os.environ.pop(ai_client.ENV_API_KEY, None)  # 開發機上設了也不影響測試
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    font = QFont(theme.FONT_FAMILY)
    font.setPixelSize(14)
    app.setFont(font)
    fake_server = FakeOpenRouter()
    part_functions()
    part_client(fake_server)
    part_settings_page(fake_server)
    if "--live" in sys.argv:
        part_live()
    fake_server.server.shutdown()
    print(f"\n截圖：{SHOTS}")
    if _fails:
        print(f"❌ {len(_fails)} 項失敗")
        for f in _fails:
            print("   -", f)
        sys.exit(1)
    print("✅ 全部通過")
