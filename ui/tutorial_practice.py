"""
混音實戰教學的協調器（2026-11-30，規格在 PRACTICE_TUTORIAL_SPEC.md）：用混音頁現在載入的伴奏和人聲，
一步一步帶使用者自己動手調（對齊 → 七個效果器 → 完成）。步驟內容在 `tutorial_content.PRACTICE_STEPS`。

跟新手導覽（`tutorial_tour.TourCoordinator`）共用步驟控制（`TutorialController`，存自己的 QSettings key）、
卡片和框（`TutorialOverlay`）、提示氣泡（`TourBubbles`），差別：
- 程式不檢查使用者調了什麼；沒有「跳過這一步」；不會自動前進。「下一步」要在混音工作區才能按，效果器那幾步還要
  使用者點開了那個面板（2026-11-30 使用者：調完一個按「下一步」，接著下意識再按一次就跳過了下一個 → 點開分頁不能跳過）。
- 每一步畫面跟著狀態變（顯示中每 `REFRESH_MS` 檢查一次，有變才重畫）：
  - 還沒進混音工作區（Step2）：不管第幾步，先請使用者準備兩軌——還沒載入就框匯入卡片＋「用範例」按鈕，
    載入好了就框「開始混音」。
  - 效果器那幾步：面板還沒打開 → 框分頁、請使用者自己點開；打開了 → 框面板、顯示說明。
  - 使用者自己切到別的頁面：卡片多一句「回到開始混音頁就看得到」。
  - 換步或狀態變了，把要框的第一個東西捲進畫面（只捲動）：視窗矮的時候分頁、面板會在畫面外。
- 只有使用者按了卡片上的按鈕才動混音頁：「用範例」＝跟按「選擇範例」一樣。其他一律不碰
  （不改參數、不開面板、不按「開始混音」、不勾引導教學模式、不存專案）。
- 卡片可以縮成小膠囊（「—」或 ✕，2026-11-30 使用者：卡片擋到上方混音區域、點 ✕ 又直接結束教學）：框照樣畫，
  點膠囊展開；換步或畫面狀態變了（有新的說明）自動展開。要結束按卡片上的「結束教學」＝收起來、不記錄；
  最後一步「完成」＝記成做過了（只在 App 設定，不寫進專案）。
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QSettings, QTimer

from .tutorial_content import (
    ACTION_USE_EXAMPLE,
    CONDITION_AUDIO_READY,
    CONDITION_IN_STEP2,
    OTHER_PAGE_NOTE,
    PAGE_NAMES,
    PRACTICE_CLOSE_TOOLTIP,
    PRACTICE_EFFECT_TABS,
    PRACTICE_END_TEXT,
    PRACTICE_END_TOOLTIP,
    PRACTICE_MINIMIZE_TOOLTIP,
    PRACTICE_OPEN_TAB_WAIT,
    PRACTICE_PILL_EXPAND,
    PRACTICE_PILL_LABEL,
    PRACTICE_PILL_TOOLTIP,
    PRACTICE_PREP_LOAD,
    PRACTICE_PREP_LOAD_NO_EXAMPLE,
    PRACTICE_PREP_START,
    PRACTICE_PREP_TITLE,
    PRACTICE_STEPS,
    PRACTICE_USE_EXAMPLE,
    PRACTICE_VERSION,
    SETTINGS_PRACTICE_COMPLETED_VERSION,
    Hint,
    TourStep,
)
from .tutorial_controller import TutorialController
from .tutorial_hints import TOUR_BUBBLE_SIDES, TourBubbles, visible_controls
from .tutorial_overlay import RING_PAD, TutorialOverlay

REFRESH_MS = 150

# 畫面狀態（`_view()` 的第一個值）
VIEW_PREP_LOAD = "prep_load"    # 還沒進混音工作區、兩軌還沒載入好
VIEW_PREP_START = "prep_start"  # 還沒進混音工作區、兩軌載入好了（請按「開始混音」）
VIEW_OPEN_TAB = "open_tab"      # 效果器那幾步：面板還沒打開（請點分頁）
VIEW_STEP = "step"              # 這一步的說明


class PracticeCoordinator(QObject):
    """`window` 要有：`go_to(key)`、`current_page()`、`page(key)`、`page_changed` 訊號、`tutorial_target(name)`、
    `tutorial_condition(name)`；混音頁要有 `audio_state_changed`／`step_changed` 訊號、`has_examples()`、
    `load_example()`、`reveal_tutorial_target(name)`。"""

    def __init__(self, window, settings: QSettings | None = None, steps=None) -> None:
        super().__init__(window)
        self._window = window
        self.controller = TutorialController(
            PRACTICE_STEPS if steps is None else steps, settings=settings, version=PRACTICE_VERSION,
            condition_checker=window.tutorial_condition, parent=self,
            completed_key=SETTINGS_PRACTICE_COMPLETED_VERSION, auto_prompt_key="")
        # 氣泡讓開框住的東西（刪減EQ 那一步的氣泡指著側邊欄，放右邊會蓋到曲線）；卡片再讓開氣泡
        # 開著的 AI 助理蓋在框和氣泡上面（2026-12-01 使用者：「綠色的提示框在 AI 助理介面之上，讓助理視窗在最上層」）
        on_top = getattr(window, "tutorial_on_top", None)
        self.bubbles = TourBubbles(window, avoid=self._ring_rects, on_top=on_top)
        self.overlay = TutorialOverlay(
            window, obstacles=self._card_obstacles, show_skip=False, close_tooltip=PRACTICE_CLOSE_TOOLTIP,
            minimizable=True, minimize_tooltip=PRACTICE_MINIMIZE_TOOLTIP, end_text=PRACTICE_END_TEXT,
            end_tooltip=PRACTICE_END_TOOLTIP, pill_label=PRACTICE_PILL_LABEL, pill_tooltip=PRACTICE_PILL_TOOLTIP,
            pill_expand_text=PRACTICE_PILL_EXPAND, pill_obstacles=self._pill_obstacles, on_top=on_top)
        self._view_key = None
        self._bubble_key = None
        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self.refresh)

        c = self.controller
        c.step_changed.connect(self._on_step)
        c.completed.connect(lambda _reason: self._hide())
        c.cancelled.connect(self._hide)
        o = self.overlay
        o.back_requested.connect(c.back)
        o.next_requested.connect(self._on_next)
        o.end_requested.connect(c.abort)  # 「結束教學」＝收起來、不記成做過了（✕ 只是縮小）
        o.action_requested.connect(self._on_action)
        window.page_changed.connect(lambda _key: self.refresh())
        mix = window.page("mix")
        mix.audio_state_changed.connect(self.refresh)
        mix.step_changed.connect(lambda _i: self.refresh())

    # ── 對外 ──────────────────────────────────────────────

    def is_running(self) -> bool:
        return self.controller.is_running()

    def is_completed(self) -> bool:
        return self.controller.is_completed()

    def start(self) -> bool:
        """從第 1 步開始（已經在進行中就重來）。"""
        return self.controller.start()

    def abort(self) -> None:
        """中途結束、不記成做過了（開始新手導覽、關 App）。"""
        self.controller.abort()

    def shutdown(self) -> None:
        self.controller.abort()
        self.overlay.shutdown()
        self.bubbles.shutdown()

    def _hide(self) -> None:
        self._timer.stop()
        self._view_key = None
        self._bubble_key = None
        self.overlay.hide()
        self.bubbles.hide()

    def _ring_rects(self) -> list:
        pad = RING_PAD + 4  # 框比目標大一圈，外面還有光暈
        return [r.adjusted(-pad, -pad, pad, pad) for r in self.overlay.highlight_rects()]

    def _card_obstacles(self) -> list:
        occluders = getattr(self._window, "tutorial_occluders", None)
        return [*(occluders() if occluders is not None else []), *self.bubbles.boxes()]

    def _pill_obstacles(self) -> list:
        """縮小後的膠囊還要讓開看得到的按鈕（這一頁的、側邊欄的）——縮小就是要讓出畫面，不能反過來蓋到按鈕。"""
        window = self._window
        page = window.page(window.current_page()) if window.current_page() else None
        return visible_controls(page, window) + visible_controls(getattr(window, "sidebar", None), window)

    # ── 步驟 ──────────────────────────────────────────────

    def _on_step(self, _index: int, step: TourStep) -> None:
        if step.page and self._window.current_page() != step.page:
            self._window.go_to(step.page)  # 安全動作：只切頁
        self._view_key = None
        self._bubble_key = None
        self.refresh()
        self._timer.start()

    def _cond(self, name: str) -> bool:
        if name.startswith("!"):
            return not self._cond(name[1:])
        return bool(self._window.tutorial_condition(name))

    def _view(self, step: TourStep) -> tuple:
        """(狀態, 卡片標題, 內文, 要框的目標名稱, 額外按鈕, 氣泡)。"""
        window = self._window
        mix = window.page("mix")
        other_page = bool(step.page) and window.current_page() != step.page
        note = "\n" + OTHER_PAGE_NOTE.format(page=PAGE_NAMES.get(step.page, step.page)) if other_page else ""
        if not window.tutorial_condition(CONDITION_IN_STEP2):
            if window.tutorial_condition(CONDITION_AUDIO_READY):
                return VIEW_PREP_START, PRACTICE_PREP_TITLE, PRACTICE_PREP_START + note, ("mix.start_button",), (), ()
            examples = mix.has_examples()
            body = (PRACTICE_PREP_LOAD if examples else PRACTICE_PREP_LOAD_NO_EXAMPLE) + note
            targets = ("mix.import_instrumental", "mix.import_vocal") + (("mix.example",) if examples else ())
            actions = ((ACTION_USE_EXAMPLE, PRACTICE_USE_EXAMPLE),) if examples else ()
            return VIEW_PREP_LOAD, PRACTICE_PREP_TITLE, body, targets, actions, ()
        if step.effect and not window.tutorial_condition(f"mix.panel_open:{step.effect}"):
            return VIEW_OPEN_TAB, step.title, step.open_body + note, (f"mix.tab_{step.effect}",), (), ()
        bubbles = step.bubbles if not step.bubble_when or self._cond(step.bubble_when) else ()
        targets = (f"mix.panel_{step.effect}",) if step.effect else step.targets()
        return VIEW_STEP, step.title, step.body + note, targets, (), bubbles

    def refresh(self) -> None:
        """狀態變了（音訊、混音頁的步驟、頁面、面板開關、引導教學模式）：有變才重畫卡片、框、氣泡。"""
        c = self.controller
        if not c.is_running():
            return
        step, index = c.current_step(), c.index()
        state, title, body, targets, actions, bubbles = self._view(step)
        # 氣泡先放好（卡片要讓開它）；同一組氣泡不重新顯示（使用者點掉的不會一直冒出來）
        bubble_key = (index, bubbles)
        if bubble_key != self._bubble_key:
            self._bubble_key = bubble_key
            self.bubbles.show(Hint(f"practice_{step.id}_{i}", target, "", text, sides=TOUR_BUBBLE_SIDES)
                              for i, (target, text) in enumerate(bubbles))
        key = (index, state, title, body, targets, actions)
        if key != self._view_key:
            previous = self._view_key
            self._view_key = key
            prep = state in (VIEW_PREP_LOAD, VIEW_PREP_START)  # 準備時不顯示「對好了」（還沒到那一步）
            # 面板還沒打開：「下一步」不能按，提示要點哪個分頁（2026-11-30 使用者：點開分頁不能跳過）
            wait_hint = (PRACTICE_OPEN_TAB_WAIT.format(tab=PRACTICE_EFFECT_TABS.get(step.effect, step.effect))
                         if state == VIEW_OPEN_TAB else step.wait_hint)
            shown = TourStep(step.id, title, body, wait_hint=wait_hint, finish_text=step.finish_text,
                             next_text="" if prep else step.next_text)
            # 換步、或畫面狀態變了（例如使用者剛點開面板）＝有新的說明：縮小中的卡片自動展開，不會漏看；
            # 只是內文多一句（切到別的頁面）不展開
            new_instructions = previous is None or previous[:2] != key[:2]
            self.overlay.show_step(shown, index, c.step_count(), targets=lambda t=targets: self._widgets(t),
                                   can_next=self._can_next(state, step), body=body, actions=actions,
                                   expand=new_instructions)
            # 換步、或畫面狀態變了：把要框的第一個東西捲進畫面——面板在人聲軌下面、分頁在
            # 最上面，視窗矮（使用者的 1280×720＋字體特大）時捲到面板之後，下一步的分頁就在畫面外
            if new_instructions and targets and targets[0].startswith("mix.") \
                    and self._window.current_page() == "mix":
                self._window.page("mix").reveal_tutorial_target(targets[0][len("mix."):])

    def _can_next(self, state: str, step: TourStep) -> bool:
        """要在混音工作區；效果器那幾步還要面板打開著（點開分頁不能跳過）。"""
        return state != VIEW_OPEN_TAB and self.controller.condition_met(step)

    def _on_next(self) -> None:
        """「下一步」：照現在的狀態再判斷一次（畫面 150ms 才更新一次，使用者剛把面板收起來馬上按也擋得住）。"""
        c = self.controller
        if c.is_running() and self._can_next(self._view(c.current_step())[0], c.current_step()):
            c.next()

    def _widgets(self, names) -> list:
        return [w for w in (self._window.tutorial_target(n) for n in names) if w is not None]

    def _on_action(self, action: str) -> None:
        if action == ACTION_USE_EXAMPLE:
            self._window.page("mix").load_example()
