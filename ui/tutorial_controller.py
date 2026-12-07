"""
新手引導的步驟控制（2026-11-17，第 1 階段）：只管「現在第幾步、能不能往下、完成了沒」，不碰畫面。

- 畫面（卡片、框）是 `ui/tutorial_overlay.py`；把它們跟 App 串起來（切頁、找目標元件、判斷條件）在第 2 階段。
- 步驟內容在 `ui/tutorial_content.py`。
- 跟側邊欄的「引導教學模式」（`ui/tutorial.py`）互不相干：導覽進度不會改那個開關，那個開關也不影響導覽。

QSettings 只用兩個 key（`tutorial_content.SETTINGS_*`）：
- 「完成導覽」「跳過導覽」（`skip_all()`）→ 記下完成的導覽版本（`onboarding_completed_version`）；
- 「稍後再說」→ 什麼都不記（下次啟動照樣會問）；
- 「不再自動顯示」→ `onboarding_auto_prompt_disabled`＝True（只是不自動問，手動照樣能開始）；
- 卡片的 ✕、關掉 App、程式中止導覽（`abort()`）→ 不記成完成（2026-11-17 起 ✕ 是「先關掉」，見 `tutorial_tour.py`）。
不清除、不覆蓋其他設定（OpenRouter 金鑰也存在同一個地方）。
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, QSettings, Signal

from .tutorial_content import (
    ONBOARDING_STEPS,
    ONBOARDING_VERSION,
    SETTINGS_AUTO_PROMPT_DISABLED,
    SETTINGS_COMPLETED_VERSION,
    TourStep,
)

REASON_FINISHED = "finished"  # 走到最後按「完成」
REASON_SKIPPED = "skipped"    # 按「跳過導覽」


class TutorialController(QObject):
    started = Signal()
    step_changed = Signal(int, object)  # 第幾步（0 起算）、TourStep
    completed = Signal(str)             # REASON_FINISHED／REASON_SKIPPED（兩種都記成完成）
    cancelled = Signal()                # 中途被結束、沒記成完成（關 App 等）

    def __init__(self, steps=None, settings: QSettings | None = None, version: int = ONBOARDING_VERSION,
                 condition_checker: Callable[[str], bool] | None = None, parent: QObject | None = None,
                 completed_key: str = SETTINGS_COMPLETED_VERSION,
                 auto_prompt_key: str = SETTINGS_AUTO_PROMPT_DISABLED) -> None:
        """`completed_key`／`auto_prompt_key`：存在哪兩個 QSettings key（混音實戰教學用自己的 key；
        `auto_prompt_key` 空字串＝沒有「不再自動顯示」）。"""
        super().__init__(parent)
        self._steps: tuple[TourStep, ...] = tuple(ONBOARDING_STEPS if steps is None else steps)
        self._settings = settings if settings is not None else QSettings("MixMentor", "MixMentor")
        self._version = version
        self._checker = condition_checker
        self._completed_key = completed_key
        self._auto_prompt_key = auto_prompt_key
        self._index = -1
        self._running = False
        self._skipped: list[str] = []

    # ── 步驟 ────────────────────────────────────────────

    def steps(self) -> tuple[TourStep, ...]:
        return self._steps

    def step_count(self) -> int:
        return len(self._steps)

    def index(self) -> int:
        """目前第幾步（0 起算）；沒有在導覽時是 -1。"""
        return self._index if self._running else -1

    def current_step(self) -> TourStep | None:
        return self._steps[self._index] if self._running else None

    def is_running(self) -> bool:
        return self._running

    def skipped_steps(self) -> list[str]:
        """這一輪導覽用「跳過這一步」跳掉的步驟 ID（照順序）。"""
        return list(self._skipped)

    def set_condition_checker(self, checker: Callable[[str], bool] | None) -> None:
        self._checker = checker

    def condition_met(self, step: TourStep | None = None) -> bool:
        """這一步的「下一步」條件達成了沒（沒有條件＝達成）。"""
        step = step if step is not None else self.current_step()
        if step is None or not step.wait_for:
            return True
        return bool(self._checker(step.wait_for)) if self._checker is not None else False

    def start(self, index: int = 0) -> bool:
        """開始（或重新開始）導覽。已經在導覽中就從指定的步驟重來，不會多開一份。沒有步驟回傳 False。"""
        if not self._steps:
            return False
        self._running = True
        self._skipped = []
        self.started.emit()
        self._go(max(0, min(index, len(self._steps) - 1)))
        return True

    def next(self) -> bool:
        """下一步；條件還沒達成就不動（回傳 False）。最後一步再按＝完成。"""
        if not self._running or not self.condition_met():
            return False
        if self._index >= len(self._steps) - 1:
            self.finish()
        else:
            self._go(self._index + 1)
        return True

    def back(self) -> bool:
        if not self._running or self._index <= 0:
            return False
        self._go(self._index - 1)
        return True

    def skip_step(self) -> bool:
        """跳過這一步（不管條件，也不會替使用者做那一步的事）。最後一步跳過＝完成。"""
        if not self._running:
            return False
        self._skipped.append(self._steps[self._index].id)
        if self._index >= len(self._steps) - 1:
            self.finish()
        else:
            self._go(self._index + 1)
        return True

    def skip_all(self) -> None:
        """跳過整套導覽：記成完成（不會再自動問），手動照樣可以重新開始。"""
        if not self._running:
            return
        self._end()
        self.mark_completed()
        self.completed.emit(REASON_SKIPPED)

    def finish(self) -> None:
        if not self._running:
            return
        self._end()
        self.mark_completed()
        self.completed.emit(REASON_FINISHED)

    def abort(self) -> None:
        """中途結束、不記成完成（關 App 時呼叫）。"""
        if not self._running:
            return
        self._end()
        self.cancelled.emit()

    def _go(self, index: int) -> None:
        self._index = index
        self.step_changed.emit(index, self._steps[index])

    def _end(self) -> None:
        self._running = False
        self._index = -1

    # ── 設定（只碰兩個 key） ─────────────────────────────

    def completed_version(self) -> int:
        try:
            return int(self._settings.value(self._completed_key, 0) or 0)
        except (TypeError, ValueError):
            return 0

    def is_completed(self) -> bool:
        """這個版本的導覽看完（或跳過）了沒。導覽內容升版之後會變回 False。"""
        return self.completed_version() >= self._version

    def mark_completed(self) -> None:
        self._settings.setValue(self._completed_key, self._version)
        self._settings.sync()

    def auto_prompt_disabled(self) -> bool:
        if not self._auto_prompt_key:
            return False
        return bool(self._settings.value(self._auto_prompt_key, False, type=bool))

    def set_auto_prompt_disabled(self, disabled: bool) -> None:
        """「不再自動顯示」：只是不自動問，手動照樣能開始導覽。"""
        if not self._auto_prompt_key:
            return
        self._settings.setValue(self._auto_prompt_key, bool(disabled))
        self._settings.sync()

    def postpone(self) -> None:
        """「稍後再說」：刻意什麼都不記（不等於完成，下次啟動照樣會問）。"""

    def reset_progress(self) -> None:
        """清掉導覽紀錄（開發者視窗的「重置新手教學」）：只刪這兩個 key，其他設定不動。"""
        self._settings.remove(self._completed_key)
        if self._auto_prompt_key:
            self._settings.remove(self._auto_prompt_key)
        self._settings.sync()

    def status_text(self) -> str:
        """給開發者視窗看的一行狀態。"""
        if self._running:
            return f"導覽進行中（第 {self._index + 1}／{len(self._steps)} 步）"
        if self.is_completed():
            return f"已完成（第 {self.completed_version()} 版）"
        if self.auto_prompt_disabled():
            return "還沒完成，已關閉自動提示"
        return "還沒完成（下次啟動會問）"

    def should_auto_prompt(self) -> bool:
        """啟動時要不要問「要不要看導覽」：還沒看完這個版本、也沒按過「不再自動顯示」。"""
        return bool(self._steps) and not self.is_completed() and not self.auto_prompt_disabled()
