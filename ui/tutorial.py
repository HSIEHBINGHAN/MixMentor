"""
引導教學模式（側邊欄「引導教學模式」核選方塊）——全 App 共用的開關（2026-10-26 接上功能）。

CLAUDE.md「下一步」的規劃：教學內容要用**統一的標記方式**，核選方塊勾選／取消時一次全部顯示或隱藏，
不要每個頁面自己寫死顯示／隱藏邏輯。這個模組就是那個統一機制：

- `tutorial_mode()`：全域唯一的 `TutorialMode`（QObject）：`is_enabled()`／`set_enabled()`／`changed(bool)`。
- 教學用的一般元件（說明文字、提示框…）：`bind_visible(widget)`——只有教學模式開著時才顯示。
- 自繪的教學內容（例如刪減EQ 曲線上各問題的建議範圍色塊＋文字）：畫之前看 `is_enabled()`，並把
  `changed` 接到自己的 `update()`。

勾選狀態存在 QSettings 的 `guided_tutorial`（下次開 App 還原）。測試要切換又不想寫到使用者的設定：
`set_enabled(..., persist=False)`，或把 `tutorial_mode()._settings` 換成暫存的 ini。
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QSettings, Signal
from PySide6.QtWidgets import QWidget

SETTINGS_KEY = "guided_tutorial"


class TutorialMode(QObject):
    changed = Signal(bool)

    def __init__(self, settings: QSettings | None = None) -> None:
        super().__init__()
        self._settings = settings if settings is not None else QSettings("MixMentor", "MixMentor")
        self._enabled = bool(self._settings.value(SETTINGS_KEY, False, type=bool))

    def is_enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, on: bool, persist: bool = True) -> None:
        on = bool(on)
        if persist:
            self._settings.setValue(SETTINGS_KEY, on)
        if on == self._enabled:
            return
        self._enabled = on
        self.changed.emit(on)


_instance: TutorialMode | None = None


def tutorial_mode() -> TutorialMode:
    global _instance
    if _instance is None:
        _instance = TutorialMode()
    return _instance


def bind_visible(widget: QWidget) -> QWidget:
    """這個元件是教學內容：只有教學模式開著時才顯示（現在就套用一次，之後跟著切換）。"""
    mode = tutorial_mode()
    widget.setVisible(mode.is_enabled())
    mode.changed.connect(widget.setVisible)
    return widget
