"""
新手引導的內容（2026-11-17 起，使用者選的「混合式新手引導」）：教學文字一律集中在這裡，不散落在各頁面。

三層：
1. 第一次使用的完整導覽（`ONBOARDING_STEPS`，`ui/tutorial_controller.py` 管步驟、`ui/tutorial_overlay.py` 畫卡片和框）；
2. 引導教學模式開著時，功能旁邊的常駐提示氣泡（`HINTS`，`ui/tutorial_hints.py` 畫）；
3. 「混音教學」頁的單項主題（`TOPICS`，`ui/pages/tutorial_page.py`；首頁四個標籤 → `HOME_TAG_TOPICS`）。

規則（使用者給的規格）：
- 只引導 App 裡真的有的東西；不虛構按鈕、快捷鍵、功能。
- 步驟只描述「畫面上的哪個東西」（`target` 是名稱，由各頁面的 `tutorial_target(name)` 找到真的元件），
  不直接碰效果器參數、DSP、播放引擎；`page` 是要切過去的頁面（安全動作），條件（`wait_for`）由程式判斷。
- 導覽紀錄是版本化的：導覽內容改了要讓大家再看一次，就把 `ONBOARDING_VERSION` 加 1。
"""

from __future__ import annotations

from dataclasses import dataclass

from .theme import BUTTON_ICONS, button_text

# 文字裡提到按鈕時，寫法跟按鈕上一樣（`theme.BUTTON_ICONS`，2026-11-30 起按鈕不放圖示）
_SAVE_BTN = button_text("💾", "儲存專案", " ")
_EXPORT_BTN = button_text("📤", "匯出音訊", " ")
_ANALYZE_BTN = button_text("🔍", "混音分析", " ")
_GUIDE_BTN = button_text("🎯", "帶我去調", " ")
_NARROW_ICONS_NOTE = "，或只剩 💾、📤 圖示" if BUTTON_ICONS else ""

# 導覽內容的版本：存的「看完的版本」比這個小 → 下次啟動會再問一次
ONBOARDING_VERSION = 1

# QSettings（跟 App 其他設定同一個 "MixMentor"/"MixMentor"，只加這兩個 key，不清除、不覆蓋別的）
SETTINGS_COMPLETED_VERSION = "onboarding_completed_version"   # int：完成（或跳過）的導覽版本，0＝還沒
SETTINGS_AUTO_PROMPT_DISABLED = "onboarding_auto_prompt_disabled"  # bool：「不再自動顯示」

# 「下一步」的條件（`TourStep.wait_for`）：沒達成時「下一步」不能按（「跳過這一步」可以），達成時自動前進
CONDITION_AUDIO_READY = "audio_ready"  # 開始混音 Step1：伴奏、人聲都載入成功
CONDITION_IN_STEP2 = "in_step2"        # 已經進到混音工作區（Step2）
CONDITION_GUIDED_TUTORIAL = "guided_tutorial"  # 側邊欄「引導教學模式」開著（實戰教學的氣泡條件用）
CONDITIONS = (CONDITION_AUDIO_READY, CONDITION_IN_STEP2, CONDITION_GUIDED_TUTORIAL)


@dataclass(frozen=True)
class TourStep:
    """導覽的一步。"""

    id: str                       # 唯一 ID（測試、之後的紀錄用）
    title: str
    body: str                     # 內文；用 "\n" 分段
    page: str = ""                # 進到這一步時切到哪個頁面（MainWindow 的頁面 key；"" ＝不切）
    target: str = ""              # 要框的元件名稱（"" ＝純文字卡片）
    extra_targets: tuple = ()     # 同時框住的其他元件名稱（例如「儲存專案」＋「匯出音訊」）
    wait_for: str = ""            # 「下一步」的條件（`CONDITIONS` 之一；"" ＝沒有條件）
    wait_hint: str = ""           # 條件還沒達成時，卡片上的提示
    # 最後一步額外的按鈕：((動作 ID, 按鈕文字), …)，例如開始混音實戰教學。有的話它們是主要按鈕（紫色漸層、最右邊），
    # 結束導覽的那顆（`finish_text`）變成次要的、排在它們左邊
    actions: tuple = ()
    requires: str = ""            # 要框的東西要在這個條件下才看得到（例如進到混音工作區）；沒達成時卡片多一句說明
    # 這一步額外畫的提示氣泡（跟引導教學模式的常駐提示同款，但不管引導教學模式開不開都畫）：((目標名稱, 文字), …)
    bubbles: tuple = ()
    finish_text: str = "完成"     # 最後一步「結束導覽（記成完成）」那顆按鈕的字
    # ── 下面是混音實戰教學（2026-11-30）用的；新欄位一律加在最後（有地方用位置參數建 TourStep） ──
    next_text: str = ""           # 不是最後一步時「下一步」那顆的字（"" ＝「下一步 ›」）
    # 這一步帶使用者調的效果器（`MixPage` 的分頁／面板 key，例如 "eq"）：面板還沒打開時卡片顯示 `open_body`、
    # 框 `mix.tab_<effect>`（請使用者自己點開）；打開了顯示 `body`、框 `mix.panel_<effect>`
    effect: str = ""
    open_body: str = ""
    bubble_when: str = ""         # `bubbles` 的顯示條件（條件名稱，"!" 開頭＝不成立時才畫；"" ＝一直畫）

    def targets(self) -> tuple:
        return tuple(t for t in (self.target, *self.extra_targets) if t)


def validate_steps(steps) -> list[str]:
    """檢查步驟表（測試用）：ID 不重複、有標題和內文、條件名稱認得。回傳問題清單（空的＝沒問題）。"""
    problems: list[str] = []
    seen: set[str] = set()
    for i, step in enumerate(steps):
        if not step.id or step.id in seen:
            problems.append(f"第 {i + 1} 步的 ID 重複或空白：{step.id!r}")
        seen.add(step.id)
        if not step.title.strip() or not step.body.strip():
            problems.append(f"{step.id}：沒有標題或內文")
        if step.wait_for and step.wait_for not in CONDITIONS:
            problems.append(f"{step.id}：不認得的條件 {step.wait_for!r}")
        if step.wait_for and not step.wait_hint:
            problems.append(f"{step.id}：有條件但沒有寫還沒達成時的提示")
        if step.requires and step.requires not in CONDITIONS:
            problems.append(f"{step.id}：不認得的條件 {step.requires!r}")
        for bubble in step.bubbles:
            if len(bubble) != 2 or not all(isinstance(x, str) and x.strip() for x in bubble):
                problems.append(f"{step.id}：提示氣泡要寫成 (目標名稱, 文字)：{bubble!r}")
        if step.bubble_when and step.bubble_when.lstrip("!") not in CONDITIONS:
            problems.append(f"{step.id}：不認得的氣泡條件 {step.bubble_when!r}")
        if step.effect and not step.open_body.strip():
            problems.append(f"{step.id}：有效果器但沒有寫面板還沒打開時的說明（open_body）")
    return problems


# ── 歡迎提示（第一次啟動） ────────────────────────────

WELCOME_TITLE = "歡迎使用 MixMentor！"
WELCOME_BODY = "我們會用幾個簡單步驟，帶你認識如何匯入人聲與伴奏、調整效果器，以及使用 AI 分析混音。"
WELCOME_START = "開始導覽"
WELCOME_LATER = "稍後再說"
WELCOME_NEVER = "不再自動顯示"

# 導覽開始時已經在混音工作區（例如開著專案）：「選擇音訊」「開始混音」兩步不把使用者拉回去，改顯示這段（使用者確認的決定）
ALREADY_IN_STEP2_NOTE = "你已經在混音工作區了，這一步可以直接按「下一步」。\n（之後想換音訊，可以按左上角的「‹ 返回上一步」回到選擇音訊。）"
# 要框的東西現在看不到（`TourStep.requires` 沒達成）時，卡片最後多一句
REQUIRES_NOTES = {
    CONDITION_IN_STEP2: "（要先載入兩軌、按「開始混音」進到混音工作區，才看得到這裡說的地方；也可以先看文字說明。）",
}
# 使用者自己切到別的頁面時，卡片最後多一句
OTHER_PAGE_NOTE = "（這一步在「{page}」頁，回到那一頁就看得到。）"
PAGE_NAMES = {"mix": "開始混音", "home": "首頁", "tutorial": "混音教學"}

# 卡片額外按鈕的動作 ID
ACTION_START_PRACTICE = "start_practice"  # 新手導覽最後一步：結束導覽、開始混音實戰教學
ACTION_USE_EXAMPLE = "use_example"        # 混音實戰教學準備時：載入範例（跟按「選擇範例」一樣）

# ── 第一次使用的完整導覽 ──────────────────────────────
# 目標名稱由 MainWindow.tutorial_target() 轉給各頁面（`mix.xxx` → MixPage.tutorial_target("xxx")）；
# 側邊欄是 `sidebar.xxx`（Sidebar.tutorial_target()，例如 "sidebar.guided_tutorial"＝引導教學模式核取方塊）

ONBOARDING_STEPS: tuple[TourStep, ...] = (
    TourStep(
        "intro", "認識 MixMentor",
        "MixMentor 可以讓你匯入人聲與伴奏，使用內建效果器調整人聲，再透過 AI 分析結果取得混音建議。\n"
        "接下來會依序帶你認識：選擇音訊 → 開始混音 → 音軌與播放 → 效果器 → AI 助理 → 儲存與匯出。\n"
        "隨時可以按「跳過這一步」，或右上角的 ✕ 結束導覽。",
    ),
    TourStep(
        "choose_audio", "選擇音訊",
        "有三種方式：\n"
        "・匯入伴奏：選擇 WAV 或 MP3。\n"
        "・匯入人聲：選擇單獨錄製的人聲乾聲。\n"
        "・使用範例：一次載入內建的人聲與伴奏。\n"
        "如果你是第一次使用，建議先選擇範例，這樣可以直接開始練習。",
        page="mix", target="mix.import_instrumental", extra_targets=("mix.import_vocal", "mix.example"),
        wait_for=CONDITION_AUDIO_READY,
        wait_hint="等伴奏和人聲兩軌都載入完成，就會自動到下一步。（不想載入也可以按「跳過這一步」）",
    ),
    TourStep(
        "start_mixing", "開始混音",
        "兩軌都準備完成後，按下這個按鈕，就能進入混音工作區。",
        page="mix", target="mix.start_button",
        wait_for=CONDITION_IN_STEP2,
        wait_hint="按下「開始混音」進到混音工作區，就會自動到下一步。（按鈕是灰色的，代表兩軌還沒載入完成）",
    ),
    TourStep(
        "tracks", "認識音軌與播放",
        "・上方是伴奏，下方是人聲。\n"
        "・按左下角的「播放」可以播放與暫停。\n"
        "・拖曳每一軌左邊的音量推桿，可以調整那一軌的音量。\n"
        "・點一下或拖曳波形上方的時間尺，可以移動播放位置。\n"
        "・按住波形左右拖曳，可以調整人聲與伴奏的時間位置。\n"
        "範例音訊已經對齊，不需要移動波形。",
        page="mix", target="mix.instrumental_track", extra_targets=("mix.vocal_track", "mix.transport"),
        requires=CONDITION_IN_STEP2,
    ),
    TourStep(
        "effects", "認識效果器",
        "上方的七個效果器分頁都只會處理人聲，不會處理伴奏：\n"
        "・刪減EQ：削減不需要的頻率\n"
        "・壓縮：讓人聲大小聲更平均\n"
        "・去齒音：減少刺耳的嘶嘶聲\n"
        "・修飾EQ：調整人聲音色\n"
        "・LA-2A：讓人聲更平滑\n"
        "・Reverb：增加空間感\n"
        "・飽和：增加溫暖與厚度\n"
        "以「刪減EQ」為例：點一下這個分頁會打開它的面板，曲線上的彩色節點可以拖曳調整，再點一次就收起來。"
        "勾選側邊欄的「引導教學模式」，曲線上還會顯示各種問題的建議範圍。",
        page="mix", target="mix.tab_eq", requires=CONDITION_IN_STEP2,
    ),
    TourStep(
        "ai", "認識 AI 助理",
        "AI 可以根據混音分析數字與目前的效果器設定，提供白話建議。\n"
        "・音訊分析在你的電腦上進行，不會上傳音訊。\n"
        "・AI 看的是分析數字與設定，不是直接聽你的聲音。\n"
        "・要取得 AI 建議，需要先在「設定」頁填入 OpenRouter API 金鑰。\n"
        "・AI 建議不會自動套用，要你自己動手調整；建議卡片上的「帶我去調」可以幫你找到要調的地方。",
        page="mix", target="mix.ai_button", requires=CONDITION_IN_STEP2,
    ),
    TourStep(
        "save_export", "儲存與匯出",
        "儲存專案會記住你的混音設定與音訊檔案路徑；匯出音訊則會真正產生可以播放的音檔（WAV、FLAC 或 MP3）。\n"
        "專案不會複製音訊檔案，請不要任意移動或刪除原始音訊。\n"
        f"（視窗比較窄時，按鈕上的字會縮短成「儲存」「匯出」{_NARROW_ICONS_NOTE}。）",
        page="mix", target="mix.save_button", extra_targets=("mix.export_button",), requires=CONDITION_IN_STEP2,
    ),
    TourStep(
        "done", "完成",
        "太好了！你已經認識 MixMentor 的基本操作。\n"
        "接下來可以自由調整效果器，聆聽變化，也可以隨時開啟引導教學模式，查看功能說明。",
        # 2026-11-25 使用者要求：原本的「完成」「前往混音教學」改成「開始混音實戰教學」「先不用」。
        # 兩顆都把基本導覽記成完成；「開始混音實戰教學」接著開始混音實戰教學（2026-11-30 起，`PRACTICE_STEPS`；
        # 11-25～11-30 之間是打開「混音教學」頁）
        actions=((ACTION_START_PRACTICE, "開始混音實戰教學"),),
        # 2026-11-19 使用者要求：最後一步在側邊欄的「引導教學模式」旁邊加同款的提示氣泡
        bubbles=(("sidebar.guided_tutorial", "可以在此開關提示"),),
        finish_text="先不用",
    ),
)


# ══ 混音實戰教學（2026-11-30，規格在 PRACTICE_TUTORIAL_SPEC.md） ══
# 用混音頁現在載入的伴奏和人聲，一步一步帶使用者自己動手：對齊 → 七個效果器 → 完成。
# 程式不檢查使用者調了什麼（混音沒有標準答案），使用者自己按「下一步」；教學不替使用者改參數、開面板、勾引導教學模式。
# 進度不存進專案；做完（最後一步按「完成」）只在 App 設定記一個版本號，「混音教學」頁顯示做過了沒。

PRACTICE_VERSION = 1
SETTINGS_PRACTICE_COMPLETED_VERSION = "practice_completed_version"  # int：做完的實戰教學版本，0＝還沒

# 卡片可以縮成小膠囊（2026-11-30 使用者：「卡片會擋到上方混音區域，點叉叉又會直接結束教學」→ 選了「卡片可以縮小＋✕ 改成
# 縮小、結束改成明確的按鈕」）。✕ 跟「—」一樣只是縮小；要結束按「結束教學」（不記成做過了）。
PRACTICE_CLOSE_TOOLTIP = "先縮小（教學不會結束，點小膠囊就能展開；要結束請按「結束教學」）"
PRACTICE_MINIMIZE_TOOLTIP = "縮小成小膠囊，讓出畫面（教學不會結束，點一下就能展開）"
PRACTICE_END_TEXT = "結束教學"
PRACTICE_END_TOOLTIP = "結束實戰教學（不會記成做過了；可以在「混音教學」頁重新開始）"
PRACTICE_PILL_LABEL = "實戰教學"
PRACTICE_PILL_TOOLTIP = "點一下展開教學卡片（教學還在進行）"
PRACTICE_PILL_EXPAND = "展開 ▴"
# 還沒進到混音工作區（Step2）時，不管在第幾步，卡片都先請使用者準備好兩軌（使用者 2026-11-25 訂的）
PRACTICE_PREP_TITLE = "先準備伴奏和人聲"
PRACTICE_PREP_LOAD = ("實戰教學會用你載入的伴奏和人聲，一步一步帶你自己動手調。\n"
                      "先匯入伴奏和人聲，或按「用範例」直接載入內建的範例。")
PRACTICE_PREP_LOAD_NO_EXAMPLE = ("實戰教學會用你載入的伴奏和人聲，一步一步帶你自己動手調。\n"
                                 "先匯入伴奏和人聲。")
PRACTICE_PREP_START = "伴奏和人聲都載入好了。按「開始混音」進到混音工作區，實戰教學就會開始。"
PRACTICE_PREP_WAIT = "進到混音工作區之後才能繼續。"
PRACTICE_USE_EXAMPLE = "用範例"
# 效果器那幾步要點的分頁（跟右上角分頁上的字一樣）
PRACTICE_EFFECT_TABS = {"eq": "刪減EQ", "compressor": "壓縮", "deesser": "去齒音", "modify_eq": "修飾EQ",
                        "la2a": "LA-2A", "reverb": "Reverb", "saturation": "飽和"}
# 面板還沒打開時「下一步」不能按（2026-11-30 使用者：調完一個按「下一步」，接著下意識又按「下一步」，
# 就跳過了下一個效果器 → 點開分頁這個動作不能跳過）
PRACTICE_OPEN_TAB_WAIT = "點開右上角的「{tab}」分頁之後才能按「下一步」。"


# 兩種 EQ 的建議範圍色塊只在引導教學模式開著時畫；教學不替使用者勾，沒勾就指給他看
# （刪減EQ：使用者 2026-11-30 確認；修飾EQ：2026-12-07 使用者要求一樣加上）
_ZONE_BUBBLE = dict(bubbles=(("sidebar.guided_tutorial", "勾選這裡，曲線上會標出建議範圍"),),
                    bubble_when=f"!{CONDITION_GUIDED_TUTORIAL}")


def _practice_effect(step_id: str, effect: str, title: str, intro: str, body: str, **kw) -> TourStep:
    """第 2～8 步：面板還沒打開時請使用者點開分頁（`open_body`，「下一步」不能按），打開了顯示說明（`body`）。"""
    return TourStep(step_id, title, body + "\n調好了就按「下一步」。", page="mix", wait_for=CONDITION_IN_STEP2,
                    wait_hint=PRACTICE_PREP_WAIT, effect=effect,
                    open_body=f"{intro}\n點一下右上角的「{PRACTICE_EFFECT_TABS[effect]}」分頁，打開它的面板。", **kw)


PRACTICE_STEPS: tuple[TourStep, ...] = (
    TourStep(
        "align", "對齊伴奏與人聲",
        "先按「播放」，聽聽人聲跟伴奏有沒有對上（拍子、歌詞的位置）。\n"
        "沒對上的話，按住人聲的波形左右拖；要更準，點一下人聲的波形選取它，再按 ← → 微調"
        "（每按一次 10 毫秒，按住 Shift 每次 0.1 秒）。\n"
        "聽起來對齊了，就按「對好了」。",
        page="mix", target="mix.vocal_lane", extra_targets=("mix.play_button",),
        wait_for=CONDITION_IN_STEP2, wait_hint=PRACTICE_PREP_WAIT,
        bubbles=(("mix.vocal_lane", "點一下選取，再按 ← → 微調"),),
        next_text="對好了",
    ),
    _practice_effect(
        "eq", "eq", "刪減EQ：先修問題",
        "第一個要調的是刪減EQ：削掉人聲裡不好聽的頻率。",
        "邊播放邊聽：人聲有沒有轟轟的、悶悶的、鼻音重，或低頻有雜音？\n"
        "四個節點由左到右是 Band 1～4：Band 1 是高通（只能左右拖，切掉它左邊的低頻雜音），"
        "Band 2～4 拖到哪個頻率就處理哪裡。左右拖節點改頻率、上下拖改增益；"
        "滑鼠停在節點上滾滾輪改 Q（影響範圍的寬窄）；雙擊節點歸零。\n"
        "真的聽到問題才削，削 2～4 dB 通常就有感。",
        **_ZONE_BUBBLE,
    ),
    _practice_effect(
        "compressor", "compressor", "壓縮（1176）：讓大小聲平均",
        "接著是壓縮：把太大聲的地方自動壓小，讓人聲大小聲比較平均。",
        "1176 一開始就開著、已經在壓了，先播放聽聽看，再決定要不要調。\n"
        "INPUT 轉大＝壓得更多；OUTPUT 是壓完補回音量；ATTACK／RELEASE 是多快開始壓、多快放開；"
        "RATIO 是壓的比例（ALL 很兇）。\n"
        "看上方的指針錶，大聲的地方壓 3～6 dB 通常就夠。壓完先用 OUTPUT 補回音量再比較。",
    ),
    _practice_effect(
        "deesser", "deesser", "去齒音：壓下刺耳的嘶嘶聲",
        "再來是去齒音：唱到「ㄙ、ㄕ、ㄘ」時常常特別刺耳。",
        "去齒音一開始就開著（強度 50），已經在處理了。播放時注意「ㄙ、ㄕ、ㄘ」刺不刺耳，再決定要不要調。\n"
        "「去齒強度」越大壓得越多（大約 50 壓 4 dB）；「寬頻」是整體一起降低，「分離頻段」只降低 5 kHz 以上的刺耳高頻。"
        "右邊的「衰減」錶顯示正在壓多少。\n"
        "強度太大，人聲會像口齒不清。",
    ),
    _practice_effect(
        "modify_eq", "modify_eq", "修飾EQ：調整音色",
        "問題修完了，接著用修飾EQ 調味：加厚、加亮、加空氣感。",
        "七個節點由左到右：厚度、飽滿度、溫暖感、中頻清晰度、穿透力、明亮度、空氣感。一開始都是 0，還沒有作用。\n"
        "操作跟刪減EQ 一樣：拖節點改頻率和增益、滾輪改 Q、雙擊歸零。一次調 1～3 dB 就有感；"
        "人聲被伴奏蓋住時，可以試著稍微提升「穿透力」。",
        **_ZONE_BUBBLE,
    ),
    _practice_effect(
        "la2a", "la2a", "LA-2A：讓人聲更平滑",
        "接下來是 LA-2A：比 1176 溫柔的壓縮器，把整體撫平，讓人聲跟伴奏黏在一起。",
        "LA-2A 一開始就開著。先播放，看右邊的「增益衰減」錶有沒有在動；沒動代表人聲碰不到門檻、完全沒在壓，"
        "把 PEAK REDUCTION 轉大。\n"
        "PEAK REDUCTION 是壓縮量，GAIN 是壓完補回音量；模式「壓縮」比較柔和，「限制」比較陡。\n"
        "大聲的地方壓 2～4 dB 就很自然，壓太多人聲會變扁。",
    ),
    _practice_effect(
        "reverb", "reverb", "Reverb：加上空間感",
        "人聲處理好了，接著加一點空間感，讓人聲跟伴奏融在一起。",
        "AMOUNT（混響量）預設是 0，還聽不到混響，要自己轉才會有。\n"
        "先選空間：PLATE 明亮細緻（人聲最經典）、ROOM 短而自然、HALL 長而寬廣；再慢慢轉大 AMOUNT。"
        "PRE-DELAY 是人聲和殘響之間的間隔，大一點人聲比較清楚。\n"
        "加太多人聲會變遠、變糊，在伴奏裡「剛好聽得到」通常就夠。",
    ),
    _practice_effect(
        "saturation", "saturation", "飽和：加一點溫暖和厚度",
        "最後是飽和：在聲音裡加一點泛音，聽起來更溫暖、更有存在感。",
        "三顆旋鈕一開始都是 0（沒有作用）。由左到右：LOW（低頻，厚度・飽滿）、TUBE（中頻，管式・溫暖）、"
        "TAPE（高頻，磁帶・空氣感）；右邊的曲線顯示哪一段被加強。\n"
        "一點點就有感，加太多會變吵、刺耳，整體也會變大聲。",
    ),
    TourStep(
        "done", "完成！",
        "七個效果器都走過一次了！從頭播一次整首聽聽看，哪裡不滿意可以回去再調。\n"
        f"滿意的話按「{_SAVE_BTN}」存起來（教學不會自動存）。想知道還能改哪裡，可以按「{_ANALYZE_BTN}」請 AI 給建議。",
        page="mix", target="mix.save_button", wait_for=CONDITION_IN_STEP2, wait_hint=PRACTICE_PREP_WAIT,
    ),
)


# ══ 常駐提示氣泡（引導教學模式開著時，畫在按鈕旁邊；使用者 2026-11-17 選的「半透明氣泡標在該按鈕旁」） ══
# 看得到目標才畫（不在這一頁、在 Step1／Step2 另一邊、面板收著、被捲出去 → 不畫）；旁邊放不下也不畫，不會硬擠。
# 清單順序＝擺放的優先順序（前面的先挑位置，後面的避開前面的氣泡）。

HINT_INSIDE = "inside"  # `Hint.sides` 用：疊在目標裡面（大區塊，例如混音摘要卡片下面的空白），不是旁邊


@dataclass(frozen=True)
class Hint:
    """一個提示氣泡。"""

    id: str
    target: str                   # 目標元件名稱（跟導覽一樣：`頁面.名稱`，由 `MainWindow.tutorial_target()` 找）
    title: str
    text: str                     # 內文；用 "\n" 分行。「做什麼：」「什麼時候用：」「注意：」開頭的行，標籤會加粗
    sides: tuple = ("below", "above", "right", "left")  # 依序試哪一邊；`HINT_INSIDE`＝疊在目標裡面
    when: str = ""                # 額外的顯示條件（`MainWindow.tutorial_condition()` 的名稱；"!" 開頭＝不成立時才顯示）
    protect: tuple = ()           # 疊在目標裡面時，不能蓋到的元件名稱（例如卡片裡的「選擇檔案」按鈕）
    ai: bool = False              # AI 助理的提示：AI 對話視窗開著時照樣顯示（其他提示的目標被對話視窗蓋住就不畫）


HINT_LABELS = ("做什麼：", "什麼時候用：", "注意：")  # 內文這幾個開頭的標籤會加粗


AI_PANEL_CLOSED = "!mix.ai_panel_open"  # AI 對話視窗開著時只顯示 AI 的提示（畫面已經很滿）


def _effect_hint(key: str, title: str, what: str, when: str, caution: str) -> Hint:
    return Hint(f"effect_{key}", f"mix.panel_{key}", title, f"做什麼：{what}\n什麼時候用：{when}\n注意：{caution}",
                sides=("right", "left", "below", "above"), when=AI_PANEL_CLOSED)


HINTS: tuple[Hint, ...] = (
    # ── Step1：選擇音訊 ──
    Hint("import_instrumental", "mix.import_instrumental", "🎵 匯入伴奏",
         "選 WAV 或 MP3 的伴奏（最好不要有原唱的聲音）。",
         sides=(HINT_INSIDE,), when="!mix.instrumental_loaded", protect=("mix.import_instrumental_button",)),
    Hint("import_vocal", "mix.import_vocal", "🎤 匯入人聲",
         "選單獨錄的人聲（乾聲、沒加效果最好）。",
         sides=(HINT_INSIDE,), when="!mix.vocal_loaded", protect=("mix.import_vocal_button",)),
    Hint("example", "mix.example", "🎧 使用範例",
         "一次載入內建的人聲＋伴奏，第一次用最快。",
         sides=("above", "below"), when=f"!{CONDITION_AUDIO_READY}"),
    Hint("loading_note", "mix.start_button", "📌 載入注意",
         "伴奏、人聲都載入完成，這個按鈕才會亮。\n專案只記住音訊檔案的位置，原始檔案不要搬走或刪掉。",
         sides=("below", "above")),
    # ── Step2：效果器面板（打開哪個就說明哪個；面板固定高度，所以說明放在面板旁邊） ──
    _effect_hint("eq", "刪減EQ", "削掉人聲裡不好聽的頻率（低頻雜音、轟鳴、混濁、鼻音）。",
                 "最先調，先把問題修掉。",
                 "多半是往下削，2～4 dB 就有感；圖上的色塊是各問題的建議範圍。"),
    _effect_hint("compressor", "壓縮（1176）", "自動壓小太大聲的地方，讓人聲大小聲平均、更有力。",
                 "人聲忽大忽小、有些字突然衝出來。",
                 "INPUT 越大壓越多，看指針錶壓 3～6 dB 就夠；壓完用 OUTPUT 補回音量。"),
    _effect_hint("deesser", "去齒音", "壓下「ㄙ、ㄕ、ㄘ」刺耳的嘶嘶聲，母音不受影響。",
                 "齒音聽起來刺耳時。",
                 "強度太大會像口齒不清；看「衰減」錶，齒音時壓 3～6 dB 就好。"),
    _effect_hint("modify_eq", "修飾EQ", "調音色：加厚、加亮、加空氣感。",
                 "問題修完之後，想讓人聲更好聽。",
                 "一次調 1～3 dB 就有感，加太多會刺耳或混濁；圖上的色塊是建議範圍。"),
    _effect_hint("la2a", "LA-2A", "溫和、慢速的壓縮，讓人聲平滑、跟伴奏黏在一起。",
                 "接在 1176 後面，整體撫平大小聲。",
                 "PEAK REDUCTION 太小會完全不壓，看「增益衰減」錶確認；用 GAIN 補回音量。"),
    _effect_hint("reverb", "Reverb", "加上空間感，讓人聲不要太乾。",
                 "人聲跟伴奏像分開的、太貼耳時。",
                 "AMOUNT 預設 0（沒有混響）；加太多人聲會變遠、變糊。"),
    _effect_hint("saturation", "飽和", "加一點類比的溫暖和厚度（LOW 低頻、TUBE 中頻、TAPE 高頻）。",
                 "人聲聽起來太薄、太乾淨時。",
                 "預設都是 0，一點點就夠，太多會變吵、刺耳。"),
    # ── AI 助理（不另外跳視窗，跟第一次使用的「使用前說明」不重複） ──
    Hint("ai_results", "mix.ai_panel", "📊 看懂分析結果",
         "每一項後面的標籤：✓ 剛好、↓ 偏低、↑ 偏高、⚠ 要注意、— 量不到。\n"
         "數字是跟參考範圍比，不是硬性標準；按「查看詳細分析」看更多。",
         sides=("left",), ai=True),
    Hint("ai_cards", "mix.ai_panel", "🎯 建議卡片",
         "每張卡片寫要調哪個控制、為什麼、建議值。\n"
         "按「帶我去調」會打開效果器、框出那個控制，由你自己動手調——AI 不會自動改參數。",
         sides=("left",), ai=True),
    Hint("ai_button", "mix.ai_fab", "🤖 AI 助理",
         "分析混音、給建議，也能直接問問題。\nAI 聽不到聲音，看的是分析數字。",
         sides=("left", "above"), ai=True),
    # ── Step2：工作區（畫面很擠：每則盡量兩行，字放大時才放得進空隙） ──
    Hint("stage_tabs", "mix.stage_tabs", "🎛 效果器分頁",
         "都只處理人聲。點一下打開、再點收起；綠框＝開著。",
         sides=("below", "left"), when=AI_PANEL_CLOSED),
    Hint("timeline", "mix.ruler", "⏱ 時間位置",
         "點一下時間尺跳到那裡；按住波形左右拖，對齊人聲和伴奏。",
         sides=("below", "above"), when=AI_PANEL_CLOSED),
    Hint("vocal_fader", "mix.vocal_fader", "🎚 音量推桿",
         "拖曳調整這一軌的大小聲；「靜音」暫時關掉這一軌。",
         sides=("right",), when=AI_PANEL_CLOSED),
    Hint("transport", "mix.transport", "▶ 音軌與播放",
         "上面伴奏、下面人聲；按「播放」開始／暫停，會自動循環。",
         sides=("below", "right", "above"), when=AI_PANEL_CLOSED),
    Hint("summary", "mix.summary", "📈 混音摘要",
         "兩軌的即時音量，越往上越大聲；到紅色就太大聲了。",
         sides=(HINT_INSIDE,), when=AI_PANEL_CLOSED),
)


def validate_hints(hints) -> list[str]:
    """檢查提示表（測試用）：ID 不重複、有目標／標題／內文、擺放方式認得。"""
    problems: list[str] = []
    seen: set[str] = set()
    for hint in hints:
        if not hint.id or hint.id in seen:
            problems.append(f"提示 ID 重複或空白：{hint.id!r}")
        seen.add(hint.id)
        if "." not in hint.target or not hint.title.strip() or not hint.text.strip():
            problems.append(f"{hint.id}：目標名稱要是「頁面.名稱」，也要有標題和內文")
        for side in hint.sides:
            if side not in ("below", "above", "right", "left", HINT_INSIDE):
                problems.append(f"{hint.id}：不認得的擺放方式 {side!r}")
        if hint.protect and HINT_INSIDE not in hint.sides:
            problems.append(f"{hint.id}：protect 只有疊在目標裡面時才有用")
    return problems


# ══ 「混音教學」頁的主題 ══
# 「前往實際功能」（`Topic.goto`）只放 App 真的找得到的地方：
#   ("page", 頁面 key, 按鈕文字)：切頁；
#   ("effect", 效果器 key, 按鈕文字)：到混音頁、打開那個效果器分頁（要在混音工作區，否則按鈕停用＋說明）；
#   ("ai", "", 按鈕文字)：到混音頁、打開 AI 助理（同上）。

GOTO_PAGE = "page"
GOTO_EFFECT = "effect"
GOTO_AI = "ai"
GOTO_NEEDS_STEP2_NOTE = "要先載入伴奏和人聲、按「開始混音」進到混音工作區，才能直接打開這裡。"


@dataclass(frozen=True)
class Topic:
    id: str
    title: str
    purpose: str                  # 一句話用途
    explain: str                  # 白話說明；用 "\n" 分段
    cautions: tuple = ()          # 使用注意事項（每一條一行）
    goto: tuple = ()              # (種類, 目標, 按鈕文字)；() ＝沒有入口


TOPICS: tuple[Topic, ...] = (
    Topic(
        "mix_basics", "混音入門：人聲與伴奏",
        "認識混音在做什麼——讓人聲跟伴奏好好地放在一起。",
        "混音就是把錄好的人聲和伴奏調整成一首好聽的歌：人聲要聽得清楚、不刺耳、不忽大忽小，又要跟伴奏融在一起。\n"
        "在 MixMentor 裡，先匯入伴奏和人聲（或用範例），按「開始混音」進到混音工作區，再用音量推桿和七個效果器調整人聲。"
        "所有效果器都只處理人聲，伴奏保持原樣。\n"
        "建議的順序：先調音量平衡 → 刪減EQ 修問題 → 壓縮讓大小聲平均 → 去齒音 → 修飾EQ 調音色 → 最後加 Reverb、飽和。",
        ("伴奏最好不要含原唱，人聲最好是單獨錄的乾聲。",
         "邊播放邊調，一次只改一個地方，比較聽得出差別。",
         "每個效果器標題列右邊的 ⏻ 開關可以旁通，用來比較調整前後。",
         "好不好聽以你的耳朵為準，數字只是參考。"),
        (GOTO_PAGE, "mix", "前往開始混音"),
    ),
    Topic(
        "surgical_eq", "刪減EQ",
        "先修問題：削掉人聲裡不好聽的頻率。",
        "EQ（等化器）是調整不同頻率大小聲的工具，像音響上的低音、高音旋鈕，但更精細。"
        "刪減EQ 有四個節點 Band 1～4：Band 1 是高通，切掉低頻的冷氣聲、碰撞聲；Band 2～4 可以拖到有問題的頻率，"
        "把轟鳴、混濁感、鼻音這類問題削掉。\n"
        "直接在曲線上操作：左右拖節點改頻率、上下拖改增益；滑鼠停在節點上滾滾輪改 Q（影響範圍的寬窄）；雙擊節點歸零。"
        "播放時背後淡藍色的是即時頻譜。",
        ("多半是往下削，削 2～4 dB 通常就有感；削太多人聲會變薄。",
         "勾選側邊欄的「引導教學模式」，曲線上會標出每個問題的建議範圍。",
         "先聽：真的覺得轟、悶、鼻，再去削那一段。"),
        (GOTO_EFFECT, "eq", "打開刪減EQ"),
    ),
    Topic(
        "compressor_1176", "1176 壓縮器",
        "讓人聲大小聲比較平均、更有力道。",
        "壓縮器會自動把太大聲的地方壓小。1176 反應很快，適合抓住突然衝出來的字。\n"
        "這裡沒有門檻旋鈕：INPUT 轉大＝把人聲推進壓縮、壓得更多；OUTPUT 是壓完補回音量；"
        "ATTACK／RELEASE 是多快開始壓、多快放開；RATIO 是壓的比例（ALL＝全按模式，很兇）。上方的指針錶顯示正在壓幾 dB。",
        ("看指針錶，大聲的地方壓 3～6 dB 通常就夠。",
         "壓完人聲會變小聲，先用 OUTPUT 補回來再比較，不然容易誤以為「壓了比較不好聽」。",
         "ALL 模式有破音感，適合特殊效果，不適合一直開。"),
        (GOTO_EFFECT, "compressor", "打開壓縮（1176）"),
    ),
    Topic(
        "deesser", "去齒音",
        "壓下「ㄙ、ㄕ、ㄘ」刺耳的嘶嘶聲。",
        "唱歌時「ㄙ、ㄕ、ㄘ」這類齒音常常特別刺耳。去齒音只在齒音出現時把聲音壓下去，母音不受影響。\n"
        "「去齒強度」越大越積極（大約 50 壓 4 dB）；處理模式選「寬頻」是整體一起降低，選「分離頻段」只降低 5 kHz 以上的刺耳高頻。"
        "右邊的「衰減」錶顯示正在壓多少。",
        ("強度太大，人聲會像口齒不清。",
         "齒音不刺耳就不用加強，預設 50 已經有在處理。",
         "修飾EQ 提升「明亮度」時，齒音也會變明顯，可以兩邊一起調。"),
        (GOTO_EFFECT, "deesser", "打開去齒音"),
    ),
    Topic(
        "modify_eq", "修飾EQ",
        "調音色：加厚、加亮、加空氣感。",
        "刪減EQ 是「修問題」，修飾EQ 是「調味」。七個節點由左到右：厚度、飽滿度、溫暖感、中頻清晰度、"
        "穿透力、明亮度、空氣感。\n"
        "操作跟刪減EQ 一樣：拖節點改頻率和增益、滾輪改 Q、雙擊歸零。",
        ("一次調 1～3 dB 就有感，提升太多會刺耳或混濁。",
         "勾選側邊欄的「引導教學模式」，曲線上會標出每個節點的建議範圍（跟節點同顏色的色塊）。",
         "先用刪減EQ 把問題修掉，再用修飾EQ 調味。",
         "人聲被伴奏蓋住時，可以試著稍微提升「穿透力」。"),
        (GOTO_EFFECT, "modify_eq", "打開修飾EQ"),
    ),
    Topic(
        "la2a", "LA-2A",
        "溫和地壓縮，讓人聲平滑、跟伴奏黏在一起。",
        "LA-2A 是比 1176 溫柔、慢的光學壓縮器，常跟 1176 串著用：1176 先抓住突然變大聲的字，LA-2A 再把整體撫平。\n"
        "PEAK REDUCTION 是壓縮量，越大壓越多；GAIN 是壓完補回音量；模式「壓縮」比較柔和，「限制」比較陡、專門壓突出的峰值。",
        ("PEAK REDUCTION 太小時人聲碰不到門檻，就完全不會壓；看「增益衰減」錶確認有在壓。",
         "大聲的地方壓 2～4 dB 就很自然，壓太多人聲會變扁。",
         "壓完用 GAIN 補回音量再比較。"),
        (GOTO_EFFECT, "la2a", "打開 LA-2A"),
    ),
    Topic(
        "reverb", "Reverb（混響）",
        "加上空間感，讓人聲不要太乾。",
        "Reverb 模擬聲音在空間裡反射的殘響，讓人聲像在房間或大廳裡唱，跟伴奏融在一起。原本的人聲不受影響，殘響是另外加上去的。\n"
        "空間類型：PLATE 明亮細緻（人聲最經典）、ROOM 短而自然、HALL 長而寬廣。AMOUNT 是混響量；"
        "PRE-DELAY 是人聲和殘響之間的間隔，大一點人聲比較清楚。",
        ("AMOUNT 預設是 0（沒有混響），要自己轉才會有。",
         "加太多人聲會變遠、變糊；在伴奏裡「剛好聽得到」通常就夠。",
         "旋鈕雙擊會回到預設值。"),
        (GOTO_EFFECT, "reverb", "打開 Reverb"),
    ),
    Topic(
        "saturation", "飽和（Saturation）",
        "加一點類比的溫暖、厚度和空氣感。",
        "飽和會在聲音裡加入一點泛音，聽起來更溫暖、更有存在感。三顆旋鈕由左到右：LOW（低頻 100–300 Hz，厚度・飽滿）、"
        "TUBE（中頻 1k–10 kHz，管式・溫暖）、TAPE（高頻 10k–20 kHz，磁帶・空氣感）。右邊的曲線顯示哪一段被加強。",
        ("預設三顆都是 0，一點點就有感。",
         "加太多會變吵、刺耳，也會讓整體變大聲。",
         "建議最後再加，先把其他效果器調好。"),
        (GOTO_EFFECT, "saturation", "打開飽和"),
    ),
    Topic(
        "ai", "AI 混音分析",
        "讓 AI 看分析數字，給你白話的調整建議。",
        "在混音工作區按右下角的「AI」打開 AI 助理，按「分析我的混音」：App 會在你的電腦上把整首歌算一次，"
        "量七個面向（人聲比伴奏、遮蔽、音色、動態、齒音、寬度、空間感）和錄音品質，每一項標上 ✓ 剛好、↓ 偏低、↑ 偏高、⚠ 要注意。\n"
        f"接著 AI 會寫一段報告和最多 3 張建議卡片；按卡片的「{_GUIDE_BTN}」會打開對應的效果器、框出要調的控制。"
        "也可以在下面的輸入框直接問問題。",
        ("AI 聽不到聲音，看的是分析數字和你的設定；好不好聽以你的耳朵為準。",
         "AI 不會自動改參數，要你自己動手調。",
         "要先在「設定」頁填入 OpenRouter API 金鑰；沒有金鑰也能分析，只是沒有 AI 建議。",
         "音訊不會上傳，送出去的只有分析數字、設定和你輸入的問題。"),
        (GOTO_AI, "", "打開 AI 助理"),
    ),
    Topic(
        "save_export", "儲存與匯出",
        "把混音存起來下次繼續，或做成可以播放的音檔。",
        f"「{_SAVE_BTN}」會記住專案名稱、音量、時間位置、所有效果器設定和最近一次 AI 分析，之後在「我的專案」可以開啟、繼續調。\n"
        f"「{_EXPORT_BTN}」會把目前聽到的混音做成音檔，可以選 WAV、FLAC 或 MP3。匯出的聲音不受設定頁「主音量」影響。",
        ("專案只記錄音訊檔案的位置，不會複製音檔；原始音訊不要搬走或刪掉。",
         "沒有自動存檔，調完記得按「儲存專案」。",
         f"視窗比較窄時，按鈕上的字會縮短{_NARROW_ICONS_NOTE}。"),
        (GOTO_PAGE, "mix", "前往開始混音"),
    ),
    Topic(
        "vst", "VST 插件（進階）",
        "把電腦裡安裝的 VST3 效果器加進人聲。",
        f"如果電腦裝了其他 VST3 效果器，可以到「偵測VST插件」頁掃描，勾選「加入人聲軌」，混音頁右上角就會多一個「{button_text('🔌', '插件名稱', ' ')}」分頁，"
        "接在處理順序最後。\n"
        "右上角的效果器分頁由左到右就是處理順序，按住拖曳可以換位置。",
        ("只支援 VST3（VST2 只會偵測到、標「不支援」）。",
         "這是進階功能，內建的七個效果器已經夠完成一首混音。",
         "AI 讀不到 VST 插件的內部設定。"),
        (GOTO_PAGE, "vst", "前往偵測VST插件"),
    ),
)

# 首頁「混音教學」卡片的四個標籤 → 主題
HOME_TAG_TOPICS: tuple[tuple[str, str], ...] = (
    ("EQ 是什麼？", "surgical_eq"),
    ("Compressor 教學", "compressor_1176"),
    ("Reverb 入門", "reverb"),
    ("De-esser 技巧", "deesser"),
)

# 「混音教學」頁上方的新手導覽卡片
TOUR_CARD_TITLE = "新手導覽"
TOUR_CARD_BODY = "8 個步驟帶你認識：選擇音訊 → 開始混音 → 音軌與播放 → 效果器 → AI 助理 → 儲存與匯出。"
TOUR_CARD_BUTTON = button_text("▶", "開始新手導覽")
TOUR_STATUS_DONE = "✓ 你已經看過導覽了，想複習可以再看一次。"
TOUR_STATUS_TODO = "第一次使用的話，建議先看一次。"
# 混音實戰教學的入口（使用者 2026-11-30：「混音教學」頁放入口、旁邊顯示做過了沒，跟新手導覽一樣）
PRACTICE_CARD_TITLE = "混音實戰教學"
PRACTICE_CARD_BODY = ("用你載入的伴奏和人聲，一步一步自己動手調：對齊 → 刪減EQ → 壓縮 → 去齒音 → 修飾EQ → "
                      "LA-2A → Reverb → 飽和。")
PRACTICE_CARD_BUTTON = button_text("▶", "開始混音實戰教學")
PRACTICE_STATUS_DONE = "✓ 你已經做過實戰教學了，想再練一次可以重新開始。"
PRACTICE_STATUS_TODO = "看完新手導覽之後，建議接著做一次。"
# 「引導教學模式」的說明（開關一律在側邊欄，這一頁不另外做開關）
TUTORIAL_MODE_NOTE = ("想在畫面上直接看說明？勾選側邊欄下面的「引導教學模式」（側邊欄收合時要先展開），"
                      "混音頁的按鈕旁邊會出現說明氣泡，刪減EQ、修飾EQ 的曲線上也會標出建議範圍。"
                      "看過的說明點一下氣泡就能先關掉，取消再勾選「引導教學模式」會全部回來。")
TUTORIAL_MODE_ON = "目前：已開啟"
TUTORIAL_MODE_OFF = "目前：未開啟"


def topic_by_id(topic_id: str) -> Topic | None:
    return next((t for t in TOPICS if t.id == topic_id), None)


def validate_topics(topics) -> list[str]:
    """檢查主題表（測試用）。"""
    problems: list[str] = []
    seen: set[str] = set()
    for topic in topics:
        if not topic.id or topic.id in seen:
            problems.append(f"主題 ID 重複或空白：{topic.id!r}")
        seen.add(topic.id)
        if not (topic.title.strip() and topic.purpose.strip() and topic.explain.strip() and topic.cautions):
            problems.append(f"{topic.id}：要有名稱、用途、說明、注意事項")
        if topic.goto and (len(topic.goto) != 3 or topic.goto[0] not in (GOTO_PAGE, GOTO_EFFECT, GOTO_AI)):
            problems.append(f"{topic.id}：不認得的入口 {topic.goto!r}")
    for _label, topic_id in HOME_TAG_TOPICS:
        if topic_id not in seen:
            problems.append(f"首頁標籤指到不存在的主題 {topic_id!r}")
    return problems
