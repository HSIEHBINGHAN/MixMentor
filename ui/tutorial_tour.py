"""
新手引導的協調器（2026-11-17，第 2 階段）：把步驟控制（`TutorialController`）、畫面（`TutorialOverlay`）跟 App 串起來。

- 進到一步：切到那一步的頁面（安全動作：只切頁，不碰混音）→ 照名稱找要框的元件（`MainWindow.tutorial_target()`）→ 顯示卡片。
- 條件（兩軌載入好了沒、進到混音工作區了沒）由 `MainWindow.tutorial_condition()` 判斷；混音頁的音訊／步驟變了、
  主視窗切頁時重新檢查：條件**在這一步裡**從沒達成變成達成 → 自動到下一步。進到這一步時就已經達成 → 不自動跳
  （讓使用者看得到說明，自己按「下一步」）。
- 導覽開始時已經在混音工作區：「選擇音訊」「開始混音」不把使用者拉回去，改顯示「你已經在混音工作區了」（使用者確認的決定）。
- 只框、只說明：不替使用者載入音訊、按「開始混音」、播放、開面板、改參數，也不碰 AI（不開對話視窗、不分析、
  不碰 AI 第一次使用的說明）、不開設定頁。AI「帶我去調」的 `GuideHighlight` 是另一個元件，這裡不碰。
- 歡迎提示只由 `main.py` 觸發（`maybe_prompt()`）：測試、自我檢查也會建 MainWindow，不能被對話框擋住。
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QSettings, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel

from . import theme, widgets
from .tutorial_content import (
    ACTION_START_PRACTICE,
    ALREADY_IN_STEP2_NOTE,
    CONDITION_IN_STEP2,
    ONBOARDING_STEPS,
    Hint,
    OTHER_PAGE_NOTE,
    PAGE_NAMES,
    REQUIRES_NOTES,
    WELCOME_BODY,
    WELCOME_LATER,
    WELCOME_NEVER,
    WELCOME_START,
    WELCOME_TITLE,
    TourStep,
)
from .tutorial_controller import TutorialController
from .tutorial_hints import TOUR_BUBBLE_SIDES, TourBubbles
from .tutorial_overlay import TutorialOverlay


class WelcomeDialog(widgets.CardDialog):
    """第一次啟動的歡迎提示：開始導覽／稍後再說／不再自動顯示（按 Esc、關掉＝稍後再說）。"""

    CHOICE_START = "start"
    CHOICE_LATER = "later"
    CHOICE_NEVER = "never"

    def __init__(self, parent) -> None:
        super().__init__(parent, width=460 + 20 * theme.FONT_OFFSET)
        self.choice = self.CHOICE_LATER
        layout = self.card_layout
        layout.setSpacing(12)
        title = QLabel(f"👋  {WELCOME_TITLE}")
        title.setStyleSheet(f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(20)}px; font-weight: bold; "
                            f"background: transparent;")
        layout.addWidget(title)
        body = widgets.WrapLabel(WELCOME_BODY)
        body.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(15)}px; background: transparent;")
        layout.addWidget(body)
        layout.addSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.never_button = widgets.link_label(WELCOME_NEVER)
        self.never_button.clicked.connect(lambda: self._choose(self.CHOICE_NEVER))
        row.addWidget(self.never_button, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addStretch()
        self.later_button = widgets.outline_button(WELCOME_LATER)
        self.later_button.setStyleSheet(self.later_button.styleSheet() + "QPushButton { text-align: center; }")
        self.later_button.clicked.connect(lambda: self._choose(self.CHOICE_LATER))
        row.addWidget(self.later_button)
        self.start_button = widgets.gradient_button(WELCOME_START)
        self.start_button.clicked.connect(lambda: self._choose(self.CHOICE_START))
        self.start_button.setDefault(True)
        row.addWidget(self.start_button)
        layout.addLayout(row)

    def _choose(self, choice: str) -> None:
        self.choice = choice
        self.accept()


class TourCoordinator(QObject):
    """`window` 要有：`go_to(key)`、`current_page()`、`page(key)`、`page_changed` 訊號、`tutorial_target(name)`、
    `tutorial_condition(name)`；混音頁要有 `audio_state_changed`／`step_changed` 訊號。"""

    # 最後一步按了「開始混音實戰教學」（導覽已經記成完成、收起來了）：MainWindow 接著開始實戰教學
    practice_requested = Signal()

    def __init__(self, window, settings: QSettings | None = None, steps=None) -> None:
        super().__init__(window)
        self._window = window
        self.controller = TutorialController(ONBOARDING_STEPS if steps is None else steps, settings=settings,
                                             condition_checker=window.tutorial_condition, parent=self)
        # 某一步額外的提示氣泡（最後一步指著側邊欄的「引導教學模式」；2026-11-19）。先建：卡片在它上面
        # 開著的 AI 助理蓋在框和氣泡上面（2026-12-01，跟混音實戰教學一樣）
        on_top = getattr(window, "tutorial_on_top", None)
        self.bubbles = TourBubbles(window, on_top=on_top)
        # 卡片也讓開 AI「帶我去調」的框和提示、開著的 AI 對話視窗（2026-11-17 第 4 階段：兩個同時出現時不互相蓋住）、
        # 這一步的提示氣泡
        self.overlay = TutorialOverlay(window, obstacles=self._card_obstacles, on_top=on_top)
        self._welcome: WelcomeDialog | None = None
        self._last_met = False      # 這一步的條件上一次檢查時達成了沒（從沒達成變成達成 → 自動下一步）
        self._entering = False      # 正在進到某一步（切頁會觸發 refresh，那時先不管）

        c = self.controller
        c.step_changed.connect(self._on_step)
        c.completed.connect(lambda _reason: self._hide())
        c.cancelled.connect(self._hide)
        o = self.overlay
        o.back_requested.connect(c.back)
        o.next_requested.connect(c.next)
        o.skip_step_requested.connect(c.skip_step)
        # ✕＝先關掉、不算完成（2026-11-17 使用者改的：原本是「跳過整套導覽＝記成完成」，使用者按 ✕ 想先關掉，
        # 結果之後都不會再問）。下次啟動還會問；不想再被問就在歡迎提示按「不再自動顯示」
        o.close_requested.connect(c.abort)
        o.action_requested.connect(self._on_action)
        window.page_changed.connect(lambda _key: self.refresh())
        mix = window.page("mix")
        mix.audio_state_changed.connect(self.refresh)
        mix.step_changed.connect(lambda _i: self.refresh())

    # ── 對外 ──────────────────────────────────────────────

    def is_running(self) -> bool:
        return self.controller.is_running()

    def welcome_dialog(self) -> WelcomeDialog | None:
        return self._welcome

    def maybe_prompt(self) -> bool:
        """啟動時（`main.py`）：還沒看完這個版本的導覽、也沒按過「不再自動顯示」就跳出歡迎提示。"""
        if not self.controller.should_auto_prompt() or self.is_running() or self._welcome is not None:
            return False
        self.show_welcome()
        return True

    def show_welcome(self) -> WelcomeDialog:
        if self._welcome is None:
            dialog = WelcomeDialog(self._window)
            dialog.finished.connect(lambda _r, d=dialog: self._on_welcome_finished(d))
            self._welcome = dialog
            dialog.open()
        return self._welcome

    def start(self) -> bool:
        """手動開始（或重新開始）導覽。"""
        self._close_welcome()
        return self.controller.start()

    def reset(self) -> bool:
        """開發者視窗的「重置新手教學」：中途的導覽結束（不記成完成）、清掉導覽紀錄，然後馬上跳出歡迎提示
        （跟第一次啟動一樣）。回傳有沒有跳出提示。"""
        self._close_welcome()
        self.controller.abort()
        self.controller.reset_progress()
        return self.maybe_prompt()

    def shutdown(self) -> None:
        """關 App：導覽中途結束不記成完成；收起卡片、停計時器。"""
        self._close_welcome()
        self.controller.abort()
        self.overlay.shutdown()
        self.bubbles.shutdown()

    def _hide(self) -> None:
        self.overlay.hide()
        self.bubbles.hide()

    def _card_obstacles(self) -> list:
        occluders = getattr(self._window, "tutorial_occluders", None)
        return [*(occluders() if occluders is not None else []), *self.bubbles.boxes()]

    # ── 歡迎提示 ──────────────────────────────────────────

    def _on_welcome_finished(self, dialog: WelcomeDialog) -> None:
        if self._welcome is not dialog:
            return
        self._welcome = None
        dialog.deleteLater()
        if dialog.choice == WelcomeDialog.CHOICE_START:
            self.controller.start()
        elif dialog.choice == WelcomeDialog.CHOICE_NEVER:
            self.controller.set_auto_prompt_disabled(True)
        else:
            self.controller.postpone()

    def _close_welcome(self) -> None:
        dialog, self._welcome = self._welcome, None
        if dialog is not None:
            dialog.finished.disconnect()
            dialog.reject()
            dialog.deleteLater()

    # ── 步驟 ──────────────────────────────────────────────

    def _on_step(self, index: int, step: TourStep) -> None:
        self._entering = True
        try:
            self._last_met = self.controller.condition_met(step)
            if step.page and self._window.current_page() != step.page:
                self._window.go_to(step.page)  # 安全動作：只切頁
        finally:
            self._entering = False
        # 氣泡先放好（卡片要讓開它），卡片再顯示（疊在氣泡上面）
        self.bubbles.show(Hint(f"tour_{step.id}_{i}", target, "", text, sides=TOUR_BUBBLE_SIDES)
                          for i, (target, text) in enumerate(step.bubbles))
        self.overlay.show_step(step, index, self.controller.step_count(), targets=lambda s=step: self._targets(s),
                               can_next=self.controller.condition_met(step), body=self._body(step))

    def refresh(self) -> None:
        """音訊／步驟／頁面變了：重新檢查條件（從沒達成變成達成 → 自動下一步）、更新卡片上的說明。"""
        if self._entering or not self.controller.is_running():
            return
        step = self.controller.current_step()
        met = self.controller.condition_met(step)
        if step.wait_for and met and not self._last_met:
            self._last_met = True
            self.controller.next()
            return
        self._last_met = met
        self.overlay.set_can_next(met, step.wait_hint)
        self.overlay.set_body(self._body(step))

    def _targets(self, step: TourStep) -> list:
        return [w for w in (self._window.tutorial_target(name) for name in step.targets()) if w is not None]

    def _body(self, step: TourStep) -> str:
        window = self._window
        if step.wait_for and window.tutorial_condition(CONDITION_IN_STEP2):
            return f"{ALREADY_IN_STEP2_NOTE}"
        body = step.body
        if step.page and window.current_page() != step.page:
            body += "\n" + OTHER_PAGE_NOTE.format(page=PAGE_NAMES.get(step.page, step.page))
        elif step.requires and not window.tutorial_condition(step.requires):
            body += "\n" + REQUIRES_NOTES.get(step.requires, "")
        return body

    def _on_action(self, action: str) -> None:
        if action == ACTION_START_PRACTICE:
            self.controller.finish()
            self.practice_requested.emit()
