"""
OpenRouter 連線（AI 混音建議第 1 步，2026-10-29；整體規劃見 AI_MIX_ADVISOR_PLAN.md）。

- **只用免費模型**（ID 結尾 `:free`，使用者 2026-10-29 決定）。免費模型名單常變，所以模型不寫死：
  `pick_free_model()` 從模型列表照 `PREFERRED_FREE_MODELS` 挑第一個還在的，都不在就照規則挑一個。
- 連線用 Qt 的 `QNetworkAccessManager`：非同步、不卡畫面、不用另外裝套件。`OpenRouterClient` 的每個方法
  回傳一個 `AiRequest`，結束時發 `finished(AiResult)`；錯誤一律轉成給使用者看的中文（`AiResult.error`），
  OpenRouter 的原文留在 `AiResult.detail`。
- `ConnectionTest`：設定頁「測試連線」的流程（確認金鑰 → 挑模型 → 請模型回一句話 → 再查一次剩餘次數）。
  請模型回話會用掉 1 次免費額度，其他幾個請求不算次數。
- **API 金鑰**：使用者在設定頁輸入，存在 QSettings 的 `openrouter_api_key`（明文，使用者 2026-10-29 選的）；
  沒存的話讀環境變數 `OPENROUTER_API_KEY`（開發用），再沒有就用下載版內建的（`bundled_api_key()`，2026-11-04
  試做版）。不進專案檔、不寫進任何 log，開發者視窗只顯示 `mask_key()` 遮過的樣子。測試一律用暫存 ini，不碰使用者的設定。
- 不送 App 歸屬標頭（`HTTP-Referer`／`X-Title`）：送了 App 名稱可能出現在 OpenRouter 的公開排行榜上。
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field

from PySide6.QtCore import QByteArray, QObject, QSettings, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
KEYS_PAGE_URL = "https://openrouter.ai/keys"
PRIVACY_PAGE_URL = "https://openrouter.ai/settings/privacy"

SETTINGS_KEY_API_KEY = "openrouter_api_key"
ENV_API_KEY = "OPENROUTER_API_KEY"
KEY_PREFIX = "sk-or-"  # OpenRouter 的金鑰都是這樣開頭

META_TIMEOUT_MS = 20_000   # 查金鑰、模型列表
# 免費模型有時要排隊，給久一點。2026-10-30 實測 AI 建議（提示約 4700 token、思考量 low）：同一個請求 17 秒～88 秒都有
CHAT_TIMEOUT_MS = 150_000

FREE_SUFFIX = ":free"
# 免費模型的偏好順序（2026-10-29 的列表挑的，第 3 步實際用學員的問題試過之後再調）。
# 第一個：能看圖、支援 JSON schema（第 3、4 步的結構化建議／magic.METER 截圖都用得到）。
PREFERRED_FREE_MODELS = (
    "nvidia/nemotron-3.5-super-vl:free",
    "google/gemma-4-31b-it:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    "dots-studio/dots-3-note-preview:free",
    "google/gemma-4-26b-a4b-it:free",
)
# 不是拿來對話的：內容審查、寫程式、向量嵌入
_EXCLUDED_MODEL_WORDS = ("safety", "guard", "code", "embed")

TEST_PROMPT = "這是連線測試，請只回覆「OK」。"
TEST_MAX_TOKENS = 32


# ── API 金鑰 ──────────────────────────────────────────

def _settings_or_default(settings: QSettings | None) -> QSettings:
    return settings if settings is not None else QSettings("MixMentor", "MixMentor")


def stored_api_key(settings: QSettings | None = None) -> str:
    """設定頁存的金鑰（沒存就是空字串）。"""
    return str(_settings_or_default(settings).value(SETTINGS_KEY_API_KEY, "") or "")


def api_key(settings: QSettings | None = None) -> str:
    """實際要用的金鑰：設定頁存的優先，再來環境變數 `OPENROUTER_API_KEY`，最後是下載版內建的（`bundled_api_key()`）。"""
    return stored_api_key(settings) or os.environ.get(ENV_API_KEY, "").strip() or bundled_api_key()


def api_key_source(settings: QSettings | None = None) -> str:
    """"settings"／"env"／"bundled"／""（都沒有）。"""
    if stored_api_key(settings):
        return "settings"
    if os.environ.get(ENV_API_KEY, "").strip():
        return "env"
    return "bundled" if bundled_api_key() else ""


# 下載版內建的金鑰（2026-11-04 使用者要求：試做版直接帶開發者自己的金鑰，測試的人不用自己申請）。打包時才放進去：
# `packaging/build_trial.py --bundle-key` 讀打包那台電腦設定頁存的金鑰、混淆後寫進 `assets/config/trial.key`，
# 金鑰本身不印、不經過任何人。開發時沒有這個檔。**只是混淆、不是加密**：拿到下載包的人有心還是挖得出來，
# 所以只能給信任的內測者，測完要到 openrouter.ai/keys 刪掉換新的。設定頁不會顯示它（輸入框只放使用者自己存的）。
_BUNDLE_MASK = b"MixMentor/trial-build"
_bundled_cache: list[str] = []


def _bundled_key_path():
    from .app_paths import resource_dir

    return resource_dir() / "assets" / "config" / "trial.key"


def encode_bundled_key(key: str) -> bytes:
    import base64

    raw = key.strip().encode("utf-8")
    return base64.b64encode(bytes(b ^ _BUNDLE_MASK[i % len(_BUNDLE_MASK)] for i, b in enumerate(raw)))


def decode_bundled_key(data: bytes) -> str:
    import base64

    try:
        raw = base64.b64decode(data.strip(), validate=True)
    except ValueError:
        return ""
    try:
        return bytes(b ^ _BUNDLE_MASK[i % len(_BUNDLE_MASK)] for i, b in enumerate(raw)).decode("utf-8").strip()
    except UnicodeDecodeError:
        return ""


def bundled_api_key() -> str:
    """下載版內建的金鑰（沒有就是空字串）。讀一次就記住。"""
    if not _bundled_cache:
        try:
            _bundled_cache.append(decode_bundled_key(_bundled_key_path().read_bytes()))
        except OSError:
            _bundled_cache.append("")
    return _bundled_cache[0]


def check_api_key(key: str) -> str:
    """金鑰格式有問題就回傳原因（給使用者看），沒問題回傳空字串。不檢查是不是 `sk-or-` 開頭（見 `looks_like_openrouter_key()`）。"""
    if not key:
        return "請先貼上金鑰。"
    if any(ch.isspace() for ch in key):
        return "金鑰中間不能有空白或換行，請重新複製一次。"
    if not key.isascii() or not key.isprintable():
        return "金鑰裡有不是英數字的字元，請重新複製一次。"
    return ""


def looks_like_openrouter_key(key: str) -> bool:
    return key.startswith(KEY_PREFIX)


def clean_api_key(text: str) -> str:
    """去掉貼上時常多出來的頭尾空白、引號。"""
    return text.strip().strip("\"'").strip()


def save_api_key(key: str, settings: QSettings | None = None) -> None:
    s = _settings_or_default(settings)
    s.setValue(SETTINGS_KEY_API_KEY, key)
    s.sync()


def clear_api_key(settings: QSettings | None = None) -> None:
    s = _settings_or_default(settings)
    s.remove(SETTINGS_KEY_API_KEY)
    s.sync()


def mask_key(key: str) -> str:
    """給畫面／開發者視窗顯示用：`sk-or-v1-…a1b2`。"""
    if not key:
        return ""
    if len(key) <= 12:
        return "•" * len(key)
    head = key[:9] if key.startswith(KEY_PREFIX) else key[:3]
    return f"{head}…{key[-4:]}"


# ── 模型 ──────────────────────────────────────────────

@dataclass(frozen=True)
class FreeModel:
    id: str
    name: str
    context_length: int = 0
    image_input: bool = False
    structured_outputs: bool = False
    reasoning: bool = False  # 推理型：吃 `reasoning` 參數（AI 建議用 effort low，見 ui.ai_advisor）


def free_models(models: list) -> list[FreeModel]:
    """`GET /models` 的 `data` → 免費、輸出文字的模型。"""
    result = []
    for m in models or []:
        if not isinstance(m, dict):
            continue
        model_id = str(m.get("id") or "")
        if not model_id.endswith(FREE_SUFFIX):
            continue
        arch = m.get("architecture") or {}
        outputs = arch.get("output_modalities") or ["text"]
        if "text" not in outputs:
            continue
        params = m.get("supported_parameters") or []
        result.append(FreeModel(
            id=model_id,
            name=str(m.get("name") or model_id),
            context_length=int(m.get("context_length") or 0),
            image_input="image" in (arch.get("input_modalities") or []),
            structured_outputs="structured_outputs" in params,
            reasoning="reasoning" in params,
        ))
    return result


def _excluded(model_id: str) -> bool:
    low = model_id.lower()
    return any(word in low for word in _EXCLUDED_MODEL_WORDS)


def pick_free_model(models: list[FreeModel], need_image: bool = False) -> FreeModel | None:
    """照 `PREFERRED_FREE_MODELS` 挑第一個還在的；都不在就從其他免費模型挑（排除審查／寫程式用的，
    支援 JSON schema 的優先，再來 context 長的）。`need_image`：要能看圖（magic.METER 截圖用）。"""
    candidates = [m for m in models if m.image_input or not need_image]
    by_id = {m.id: m for m in candidates}
    for model_id in PREFERRED_FREE_MODELS:
        if model_id in by_id:
            return by_id[model_id]
    rest = [m for m in candidates if not _excluded(m.id)]
    rest.sort(key=lambda m: (not m.structured_outputs, -m.context_length, m.id))
    return rest[0] if rest else None


# ── 金鑰資訊（剩餘次數） ──────────────────────────────

@dataclass(frozen=True)
class KeyInfo:
    label: str = ""
    is_free_tier: bool | None = None       # True＝從來沒儲值過（免費模型每天 50 次）
    free_used: int | None = None           # 今天（UTC，台灣早上 8 點換日）已經用掉的免費次數
    free_limit: int | None = None
    free_remaining: int | None = None


def _int_or_none(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_key_info(payload: dict) -> KeyInfo:
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ValueError("缺少 data")
    daily = data.get("free_model_daily_requests") or {}
    free_tier = data.get("is_free_tier")
    return KeyInfo(
        label=str(data.get("label") or ""),
        is_free_tier=free_tier if isinstance(free_tier, bool) else None,
        free_used=_int_or_none(daily.get("used")),
        free_limit=_int_or_none(daily.get("limit")),
        free_remaining=_int_or_none(daily.get("remaining")),
    )


def finish_reason(payload) -> str:
    """回覆為什麼停（"stop"／"length"＝寫到 max_tokens 被截斷…）；看不到就是空字串。"""
    try:
        return str(payload["choices"][0].get("finish_reason") or "")
    except (KeyError, IndexError, TypeError, AttributeError):
        return ""


def chat_text(payload: dict) -> str:
    """`chat/completions` 回覆的文字（`content` 是字串或分段的 list 都可以）。"""
    message = payload["choices"][0].get("message") or {}
    content = message.get("content")
    if isinstance(content, list):
        return "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return str(content or "")


def _parse_chat(payload: dict) -> dict:
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ValueError("沒有 choices")
    return payload


# ── 錯誤訊息 ──────────────────────────────────────────

def error_message(status: int, detail: str = "") -> str:
    """HTTP 狀態碼（＋OpenRouter 的原文）→ 給使用者看的中文。"""
    low = detail.lower()
    if status == 400:
        return "請求的格式有問題，OpenRouter 沒有接受。"
    if status == 401:
        return f"API 金鑰不對或已經被停用。請到 {KEYS_PAGE_URL} 確認，重新貼上金鑰。"
    if status == 402:
        return "OpenRouter 帳號的餘額不足。帳號餘額是負的時候，連免費模型也不能用。"
    if status == 403:
        return "這次送出的內容被 OpenRouter 的內容審查擋下來了。"
    if status == 404 and ("data policy" in low or "privacy" in low):
        return f"OpenRouter 帳號的隱私設定擋掉了免費模型。請到 {PRIVACY_PAGE_URL} 允許免費模型的資料政策，再測一次。"
    if status == 404:
        return "這個免費模型目前不能用（可能已經下架）。"
    if status == 408:
        return "OpenRouter 太久沒有回應（逾時），請稍後再試。"
    if status == 429:
        return "請求太頻繁，或今天的免費次數用完了（沒儲值的帳號每天 50 次、每分鐘 20 次），請稍後再試。"
    if status in (502, 503):
        return "免費模型的供應商暫時沒有回應，請稍後再試。"
    if status >= 500:
        return f"OpenRouter 暫時出問題（HTTP {status}），請稍後再試。"
    return f"OpenRouter 回應錯誤（HTTP {status}）。"


_E = QNetworkReply.NetworkError
_TIMEOUT_ERRORS = {_E.OperationCanceledError, _E.TimeoutError}
_SSL_ERRORS = {_E.SslHandshakeFailedError}


def network_error_message(error: QNetworkReply.NetworkError) -> str:
    """連線本身失敗（沒有收到 HTTP 回應）→ 中文。"""
    if error in _TIMEOUT_ERRORS:
        return "OpenRouter 太久沒有回應（逾時），請檢查網路連線後再試。"
    if error in _SSL_ERRORS:
        return "跟 OpenRouter 建立加密連線失敗，請檢查電腦的日期時間或網路環境。"
    return "連不上 OpenRouter，請檢查網路連線。"


def _error_object(payload) -> dict | None:
    """回覆裡的 `error`：最外層的，或 HTTP 200 但模型生到一半出錯時 `choices[0].error`。"""
    if not isinstance(payload, dict):
        return None
    err = payload.get("error")
    if isinstance(err, dict):
        return err
    choices = payload.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        err = choices[0].get("error")
        if isinstance(err, dict):
            return err
    return None


def _error_detail(err: dict) -> str:
    detail = str(err.get("message") or "（沒有說明）")
    meta = err.get("metadata")
    if isinstance(meta, dict) and meta.get("raw"):
        detail = f"{detail}（{str(meta['raw'])[:200]}）"
    return detail


# ── 請求 ──────────────────────────────────────────────

@dataclass
class AiResult:
    ok: bool
    status: int = 0          # HTTP 狀態碼；連線失敗是 0
    data: object = None      # 成功時：KeyInfo／list[FreeModel]／chat 的 JSON
    error: str = ""          # 給使用者看的中文
    detail: str = ""         # OpenRouter 的原文（除錯用）
    elapsed: float = 0.0     # 秒


class AiRequest(QObject):
    """一個進行中的請求。結束（成功、失敗、`abort()`）時發一次 `finished(AiResult)`，結果也留在 `result`。"""

    finished = Signal(object)

    def __init__(self, reply: QNetworkReply, parse, parent: QObject) -> None:
        super().__init__(parent)
        self.result: AiResult | None = None
        self._reply = reply
        self._parse = parse
        self._aborted = False
        self._started = time.perf_counter()
        reply.finished.connect(self._on_finished)

    def abort(self) -> None:
        if self.result is None:
            self._aborted = True
            self._reply.abort()

    def _on_finished(self) -> None:
        reply = self._reply
        status = _int_or_none(reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)) or 0
        body = bytes(reply.readAll().data())
        net_error = reply.error()
        reply.deleteLater()
        self.result = self._build_result(status, body, net_error, time.perf_counter() - self._started)
        self.finished.emit(self.result)
        self.deleteLater()  # 掛在 client 底下（不然沒人留參考時會被回收、訊號接不到），用完就清掉

    def _build_result(self, status: int, body: bytes, net_error, elapsed: float) -> AiResult:
        if self._aborted:
            return AiResult(False, status, error="已取消。", elapsed=elapsed)
        if status == 0:
            return AiResult(False, 0, error=network_error_message(net_error), detail=self._reply.errorString(),
                            elapsed=elapsed)
        try:
            payload = json.loads(body.decode("utf-8")) if body.strip() else None
        except (UnicodeDecodeError, ValueError):
            payload = None
        err = _error_object(payload)
        if status != 200 or err is not None:
            detail = _error_detail(err) if err is not None else ""
            # 200 但內容是 error（例如模型生到一半出錯）：用 error.code 當狀態碼
            code = status if status != 200 else (_int_or_none(err.get("code")) or 500)
            return AiResult(False, code, payload, error_message(code, detail), detail, elapsed)
        try:
            if not isinstance(payload, dict):
                raise ValueError("不是 JSON 物件")
            data = self._parse(payload)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            return AiResult(False, status, payload, "OpenRouter 回傳的內容看不懂，請稍後再試。", str(exc), elapsed)
        return AiResult(True, status, data, elapsed=elapsed)


class OpenRouterClient(QObject):
    """OpenRouter API。`base_url` 測試時換成本機的假伺服器。"""

    def __init__(self, base_url: str = OPENROUTER_BASE_URL, meta_timeout_ms: int = META_TIMEOUT_MS,
                 chat_timeout_ms: int = CHAT_TIMEOUT_MS, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.base_url = base_url.rstrip("/")
        self.meta_timeout_ms = meta_timeout_ms
        self.chat_timeout_ms = chat_timeout_ms
        self._nam = QNetworkAccessManager(self)
        # 最近一次抓到的免費模型（同一次開 App 裡共用，第 3 步的對話視窗直接拿來挑模型）
        self.free_models: list[FreeModel] | None = None

    def _request(self, path: str, timeout_ms: int, key: str = "") -> QNetworkRequest:
        request = QNetworkRequest(QUrl(f"{self.base_url}{path}"))
        request.setTransferTimeout(timeout_ms)
        request.setRawHeader(b"Accept", b"application/json")
        if key:
            request.setRawHeader(b"Authorization", f"Bearer {key}".encode("ascii"))
        return request

    def key_info(self, key: str) -> AiRequest:
        """`GET /key`：金鑰對不對、今天的免費次數還剩多少（不算次數）。"""
        reply = self._nam.get(self._request("/key", self.meta_timeout_ms, key))
        return AiRequest(reply, parse_key_info, self)

    def models(self) -> AiRequest:
        """`GET /models`（不用金鑰、不算次數）→ `list[FreeModel]`，順便更新 `self.free_models`。"""
        reply = self._nam.get(self._request("/models", self.meta_timeout_ms))

        def parse(payload: dict) -> list[FreeModel]:
            data = payload.get("data")
            if not isinstance(data, list):
                raise ValueError("缺少 data")
            self.free_models = free_models(data)
            return self.free_models

        return AiRequest(reply, parse, self)

    def chat(self, key: str, model: str, messages: list, max_tokens: int | None = None,
             extra: dict | None = None) -> AiRequest:
        """`POST /chat/completions`。成功時 `data` 是回覆的 JSON（`chat_text()` 取文字）。"""
        body = {"model": model, "messages": messages}
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        if extra:
            body.update(extra)
        request = self._request("/chat/completions", self.chat_timeout_ms, key)
        request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
        reply = self._nam.post(request, QByteArray(json.dumps(body, ensure_ascii=False).encode("utf-8")))
        return AiRequest(reply, _parse_chat, self)


_shared: OpenRouterClient | None = None


def shared_client() -> OpenRouterClient:
    """全 App 共用一個（設定頁、之後的 AI 對話視窗），模型列表抓一次大家都用。"""
    global _shared
    if _shared is None:
        _shared = OpenRouterClient()
    return _shared


# ── 「測試連線」 ──────────────────────────────────────

@dataclass
class ConnectionReport:
    ok: bool
    error: str = ""
    detail: str = ""
    key_info: KeyInfo | None = None
    text_model: FreeModel | None = None
    image_model: FreeModel | None = None
    reply_seconds: float = 0.0
    reply_text: str = ""
    steps: list[str] = field(default_factory=list)  # 跑過的步驟（測試用）


class ConnectionTest(QObject):
    """確認金鑰 → 抓免費模型、挑一個 → 請它回一句話（用掉 1 次免費額度）→ 再查一次剩餘次數。
    `progress(str)` 給畫面顯示目前在做什麼，`finished(ConnectionReport)` 只發一次。"""

    progress = Signal(str)
    finished = Signal(object)

    def __init__(self, client: OpenRouterClient, key: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._client = client
        self._key = key
        self._report = ConnectionReport(ok=False)
        self._pending: AiRequest | None = None
        self._done = False

    def start(self) -> None:
        self._step("key", "確認金鑰…（1/3）", self._client.key_info(self._key), self._on_key)

    def abort(self) -> None:
        if self._pending is not None:
            self._pending.abort()

    def _step(self, name: str, text: str, request: AiRequest, handler) -> None:
        self._report.steps.append(name)
        if text:
            self.progress.emit(text)
        self._pending = request
        request.finished.connect(handler)

    def _fail(self, result: AiResult) -> None:
        self._report.error = result.error
        self._report.detail = result.detail
        self._finish()

    def _finish(self) -> None:
        if self._done:
            return
        self._done = True
        self._pending = None
        self.finished.emit(self._report)

    def _on_key(self, result: AiResult) -> None:
        if not result.ok:
            self._fail(result)
            return
        self._report.key_info = result.data
        self._step("models", "找可以用的免費模型…（2/3）", self._client.models(), self._on_models)

    def _on_models(self, result: AiResult) -> None:
        if not result.ok:
            self._fail(result)
            return
        model = pick_free_model(result.data)
        if model is None:
            self._report.error = "目前找不到可以用的免費模型，請稍後再試。"
            self._finish()
            return
        self._report.text_model = model
        self._report.image_model = pick_free_model(result.data, need_image=True)
        messages = [{"role": "user", "content": TEST_PROMPT}]
        self._step("chat", f"請 {model.name} 回一句話…（3/3）",
                   self._client.chat(self._key, model.id, messages, max_tokens=TEST_MAX_TOKENS), self._on_chat)

    def _on_chat(self, result: AiResult) -> None:
        if not result.ok:
            self._fail(result)
            return
        self._report.reply_seconds = result.elapsed
        try:
            self._report.reply_text = chat_text(result.data).strip()
        except (KeyError, IndexError, TypeError, AttributeError):
            self._report.reply_text = ""
        self._report.ok = True
        # 剛剛用掉 1 次，再查一次剩幾次；查不到就沿用第一次的結果
        self._step("key_after", "", self._client.key_info(self._key), self._on_key_after)

    def _on_key_after(self, result: AiResult) -> None:
        if result.ok:
            self._report.key_info = result.data
        self._finish()
