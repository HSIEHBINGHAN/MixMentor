"""
專案存檔／讀取／列表（純檔案I/O，不碰任何Qt元件，比照 `audio_io.py`／`playback_engine.py`
的慣例，方便獨立測試）。

一個專案 = 一份 JSON 檔案，存在 `projects/` 資料夾下，檔名是專案的 id（uuid hex，不是
專案名稱）——這樣使用者改名、或兩個專案同名，都不會撞檔名／不用處理重新命名檔案的問題。

只記錄音訊來源檔案的「路徑」，不複製音檔進專案資料夾（節省空間、存檔快，做法也跟多數
DAW一致）。代價是使用者若把原始音訊檔案搬走或刪除，之後開啟專案時 `ui.audio_io.load_audio()`
會讀取失敗——這種情況由呼叫端（`MixPage.open_project()`）處理：沿用 Step1 既有的「檔案
讀取失敗顯示紅字錯誤＋保留『選擇檔案』按鈕」流程，讓使用者自己重新匯入取代掉失效的路徑，
這一層不用特別做「重新連結」邏輯。

`tracks` 欄位結構（由 `Step2Workspace.get_state()` 產生、`apply_state()` 還原）：

    tracks.instrumental / tracks.vocal:
        path, volume_db, muted, offset_sec
    tracks.vocal 另外有（值都是對應 `*Params` dataclass 的 asdict()）：
        eq          刪減EQ（SurgicalEQParams）
        compressor  1176壓縮器（Compressor1176Params）
        deesser     去齒音（DeEsserParams）
        modify_eq   修飾EQ（ModifyEQParams）
        la2a        LA-2A（LA2AParams）
        reverb      Reverb 混響（ReverbParams：reverb_type = plate／room／hall、amount 0~1、
                    pre_delay_ms 0~100）
        saturation  飽和（SaturationParams：tube 0~1＝中頻 1~10kHz 管式、tape 0~1＝高頻
                    10~20kHz 磁帶；2026-10-24）。2026-11-04 加 LOW（低中頻飽和）：low 0~1。
                    只存 tube／tape／low／enabled 四個欄位（2026-11-10 起 LOW 的細部參數不給學員調、
                    一律用 SaturationParams 預設值；試做期間存進去的 low_* 欄位開啟時忽略）。
                    舊存檔沒有 low＝0（沒有效果）
    七個效果器都有 `enabled`（統一開關，False＝旁通；2026-10-20 起 eq／modify_eq／reverb
    也有，以前只有 compressor／deesser／la2a）。
        chain       處理順序（2026-10-20）：內建 key（eq／compressor／deesser／modify_eq／la2a／
                    reverb／saturation）＋"vst:<id>"，由左到右＝訊號流向；舊存檔順序裡沒有的
                    內建效果器會插在預設位置（`playback_engine.normalize_chain()`）
        vsts        VST（2026-10-20）：[{id（8 碼 hex）, path（VST3 bundle／檔案）, plugin_name,
                    load_path, name, vendor, enabled, identifier, params{參數名: raw 0~1},
                    state（插件自己的 state，base64）}]；插件不見了的那筆開啟時略過並顯示錯誤
    舊存檔沒有 chain／vsts＝預設順序、沒有 VST。

專案最外層另外有 `ai_advice`（2026-10-30，AI 混音建議）：最近一次的分析結果＋AI 建議
（`ai_advisor.AdviceRecord.to_dict()`：version、created_at、model_id、model_name、analysis（`MixAnalysis.to_dict()`）、
advice（{summary, suggestions: [{effect, param, value, why, how}]} 或 null）、text（AI 回覆看不懂時的原文）、
settings（2026-11-17：分析當時的控制值 {控制代號: 存檔的值}，下次重新分析時比學員改了什麼；舊存檔沒有＝空的））。
只存最近一次、不存整段對話；沒分析過就沒有這個欄位，格式不對開啟時當作沒分析過。
2026-11-02 起分析完（或 AI 回覆）自動用 `save_ai_advice()` 寫進目前這個專案（還沒存過的新混音照舊等「儲存專案」）；
「混音分析」頁可以切換看各專案存的這一份。

新增欄位都是「加欄位、不升 SCHEMA_VERSION」：讀取端對缺欄位一律維持預設值，所以舊存檔
（沒有 compressor／deesser／modify_eq／la2a／reverb／saturation，或沒有 `enabled`＝開）照樣能開。**2026-10-04 規則：之後的新實作
必須在同一次實作內一併完成存檔**——同步更新上面的欄位說明與 `ui/pages/mix_workspace.py`
的 `get_state()`/`apply_state()`，並驗證存檔→重新開啟後數值還原。
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path

from .app_paths import user_data_dir

# 開發時是專案資料夾的 `projects/`；打包成下載版之後是 `%APPDATA%\MixMentor\projects`（見 `app_paths`）
PROJECTS_DIR = user_data_dir() / "projects"

SCHEMA_VERSION = 1


class ProjectStoreError(Exception):
    """讀寫專案檔案失敗時丟出，訊息面向使用者。"""


def _project_path(project_id: str) -> Path:
    return PROJECTS_DIR / f"{project_id}.json"


def save_project(project_id: str | None, name: str, tracks: dict, ai_advice: dict | None = None) -> str:
    """存一份專案。`project_id=None` 表示新專案，會產生一個新的id；否則覆蓋寫入既有
    檔案（單純的「儲存」語意，不是「另存新檔」）。回傳這次存檔實際用的id（新專案時是
    新產生的id，否則原樣傳回）。`ai_advice`：最近一次的 AI 分析／建議（沒有就不寫這個欄位）。"""
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)

    now = time.time()
    is_new = project_id is None
    if is_new:
        project_id = uuid.uuid4().hex[:12]

    created_at = now
    if not is_new:
        existing = load_project(project_id)
        if existing is not None:
            created_at = existing.get("created_at", now)

    record = {
        "version": SCHEMA_VERSION,
        "id": project_id,
        "name": name,
        "created_at": created_at,
        "updated_at": now,
        "tracks": tracks,
    }
    if ai_advice is not None:
        record["ai_advice"] = ai_advice

    try:
        _project_path(project_id).write_text(
            json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as exc:
        raise ProjectStoreError(f"無法寫入專案檔案（{exc}）") from exc
    return project_id


def save_ai_advice(project_id: str, ai_advice: dict | None) -> bool:
    """只更新一個已存專案的 `ai_advice`（2026-11-02：分析完自動存進那個專案，不用再按「儲存專案」）。
    音軌設定、名稱、`updated_at` 都不動（分析不算「編輯」，「我的專案」的排序不會因此改變）。專案不存在回傳 False。"""
    record = load_project(project_id)
    if record is None:
        return False
    if ai_advice is None:
        record.pop("ai_advice", None)
    else:
        record["ai_advice"] = ai_advice
    try:
        _project_path(project_id).write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        raise ProjectStoreError(f"無法寫入專案檔案（{exc}）") from exc
    return True


def load_project(project_id: str) -> dict | None:
    """讀取單一專案的完整內容。找不到或格式錯誤一律回傳 None（不丟例外），呼叫端當作
    「這個專案已經不存在」處理，理論上只會發生在檔案被使用者手動刪除／搬走的情況。"""
    path = _project_path(project_id)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 存檔格式壞掉一律當「讀不到」，不讓例外往外爆
        return None
    return data if isinstance(data, dict) else None


def list_projects() -> list[dict]:
    """列出所有已存專案的完整內容，依最後更新時間新到舊排序。單一專案檔案損毀時直接
    跳過（不影響其他專案列出），理論上只會發生在檔案被手動改壞的情況。"""
    if not PROJECTS_DIR.is_dir():
        return []
    results = []
    for path in PROJECTS_DIR.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - 同上，壞檔直接跳過
            continue
        if isinstance(data, dict) and data.get("id"):
            results.append(data)
    results.sort(key=lambda d: d.get("updated_at", 0), reverse=True)
    return results


def delete_project(project_id: str) -> None:
    """刪除一份專案檔案。檔案本來就不存在也當作刪除成功（呼叫端不用先檢查存在）。"""
    try:
        _project_path(project_id).unlink(missing_ok=True)
    except OSError as exc:
        raise ProjectStoreError(f"無法刪除專案檔案（{exc}）") from exc
