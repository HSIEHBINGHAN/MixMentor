"""
色調配色：Midnight Violet
統一給所有畫面共用，之後新增畫面時 import 這裡的色票即可維持視覺一致。
"""

# 背景
BG_SIDEBAR = "#0C0B14"      # 側邊欄底色（比主內容區略深）
BG_MAIN = "#0A0912"         # 主內容區底色
PANEL = "#15131F"           # 卡片底色
PANEL_ELEVATED = "#1C1930"  # 卡片內再分層（巢狀小卡、標籤、icon底色）

# 邊框
BORDER = "#2A2438"
BORDER_ACCENT = "#5A4A94"   # 強調卡片邊框（取代發光效果）

# 品牌強調色
ACCENT = "#9B6BFF"          # 主強調色（紫）
ACCENT_BLUE = "#3B82F6"     # 漸層搭配用（藍），與 ACCENT 組成品牌漸層
ACCENT2 = "#34E4C0"         # 次強調色（薄荷綠）：說明文字、成功狀態

# 狀態色（專案列表用）
STATUS_PROGRESS_BG = "#1E2A47"
STATUS_PROGRESS_TEXT = "#7DA6F5"
STATUS_DONE_BG = "#12362F"
STATUS_DONE_TEXT = "#34E4C0"

# EQ 即時頻譜（2026-10-30 使用者要求顏色醒目一點）：淡藍，跟紫色的 EQ 曲線、彩色節點分得開
SPECTRUM = "#7DA6F5"

# 危險／終止動作色（結束程式）
DANGER_TEXT = "#F0655A"

# 未讀訊息的紅點（AI 助理按鈕，2026-11-10 使用者：「類似 LINE 未讀訊息的展示方法」）：白字在上面對比 ≥4.5
UNREAD_BADGE = "#E0283A"

# 文字
TEXT_PRIMARY = "#F3F1FA"
TEXT_SECONDARY = "#ABA3C7"
TEXT_MUTED = "#6F6789"

FONT_FAMILY = "Microsoft JhengHei"

# 字體大小（2026-11-02 使用者：「整體 App 的字體偏小，能否再改大 4 左右」→ 設定頁「字體大小」）：程式裡寫的字級
# 都是「標準」的大小（內文 14px），實際用 `fs(n)`＝n＋`FONT_OFFSET`。`main.py` 在建任何畫面之前從 QSettings
# （`SETTINGS_FONT_OFFSET`，預設 `DEFAULT_FONT_OFFSET`）讀出來 `set_font_offset()`，改了要重開 App 才生效
# （字級在建元件的時候寫進樣式）。測試沒有設定＝0（標準），要測放大後的版面就在 import 畫面之前 `set_font_offset(4)`。
FONT_SIZE_CHOICES = (("標準", 0), ("大（+2）", 2), ("特大（+4）", 4))
SETTINGS_FONT_OFFSET = "font_size_offset"
DEFAULT_FONT_OFFSET = 4
FONT_OFFSET = 0


def set_font_offset(offset: int) -> None:
    global FONT_OFFSET
    FONT_OFFSET = int(offset) if int(offset) in {o for _n, o in FONT_SIZE_CHOICES} else DEFAULT_FONT_OFFSET


def fs(px: float) -> int:
    """字級（px）：標準大小＋目前的字體大小設定。"""
    return int(round(px)) + FONT_OFFSET


# 按鈕上的圖示（2026-11-30 使用者：「除了左側欄位的按鈕以外，把 AI 助理等等的按鈕上的圖示移除。這個我有可能回檔，
# 請保留原本的版本」）：「圖示＋文字」的按鈕一律寫成 `button_text("💾", "儲存專案")`。
#   False＝按鈕只有文字；**改回 True 就是原本的樣子**（圖示、空格都跟以前一模一樣），改完重開 App。
# 不受影響：側邊欄、只有圖示的按鈕（✕、—、⏻、🗑）、說明文字／標題／提示氣泡裡的圖示。
BUTTON_ICONS = False


def button_text(icon: str, text: str, gap: str = "  ") -> str:
    """按鈕文字：`BUTTON_ICONS` 開著＝「圖示＋gap＋文字」（原本的樣子），關著＝只有文字。"""
    return f"{icon}{gap}{text}" if BUTTON_ICONS and icon else text


# 品牌漸層（藍→紫），QSS 通用寫法
GRADIENT_CSS = (
    f"qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {ACCENT_BLUE}, stop:1 {ACCENT})"
)
