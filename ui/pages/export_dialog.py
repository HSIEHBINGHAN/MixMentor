"""
「匯出音訊」的背景執行緒與對話框（`MixPage` 右上角「匯出音訊」按鈕用，2026-10-27）。

DSP／寫檔都在 `ui.audio_export`（不碰 Qt）；這裡只管：背景執行緒（`ExportThread`，整首歌的 DSP 要算十幾秒到
一分鐘，不能卡住 UI）、進度視窗（`ExportProgressDialog`，可以取消）、完成／失敗視窗（`ExportResultDialog`）。
兩個視窗都是 `widgets.CardDialog`（跟 `confirm_dialog()` 一樣的無邊框深色卡片，不用原生 QMessageBox——樣式會跟
深色介面衝突）；都用 `open()`（視窗層級 modal，不會卡在巢狀事件迴圈裡，測試也比較好操作）。
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QThread, QUrl, Qt, Signal
from PySide6.QtGui import QDesktopServices, QFont, QFontMetrics
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QProgressBar, QWidget

from .. import theme, widgets
from ..audio_export import ExportError, ExportFormat, ExportResult, render_to_file

_CARD_WIDTH = 420
_CARD_MARGINS = (28, 24, 28, 22)
_TEXT_WIDTH = _CARD_WIDTH - _CARD_MARGINS[0] - _CARD_MARGINS[2]
_PROGRESS_STEPS = 1000
_PROGRESS_EMIT_SEC = 0.05  # 背景執行緒最多每 50ms 回報一次進度（每個 block 都發會塞爆事件佇列）


def format_time(seconds: float) -> str:
    total = max(0, int(seconds))
    return f"{total // 60:02d}:{total % 60:02d}"


def format_description(fmt: ExportFormat, sample_rate: int) -> str:
    return f"{fmt.label} · {sample_rate / 1000:g} kHz · 立體聲"


def reveal_in_explorer(path: str) -> None:
    """在檔案總管打開檔案所在的資料夾並選取它（其他系統只打開資料夾）。"""
    path = os.path.normpath(path)
    if sys.platform == "win32":
        subprocess.Popen(f'explorer /select,"{path}"')
    else:
        QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path)))


class ExportThread(QThread):
    """背景執行緒跑 `render_to_file()`。結果用 signal 送回 UI 執行緒（succeeded／failed／cancelled 三選一）。"""

    progressed = Signal(int, int)  # done_frames, total_frames
    succeeded = Signal(object)     # ExportResult
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, engine, path: str, fmt: ExportFormat, parent=None) -> None:
        super().__init__(parent)
        self._engine = engine
        self._path = path
        self._fmt = fmt
        self._cancel = threading.Event()
        self._last_emit = 0.0

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:  # noqa: D102 - QThread
        try:
            result = render_to_file(self._engine, self._path, self._fmt,
                                    progress=self._on_progress, cancel=self._cancel)
        except ExportError as exc:
            self.failed.emit(str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - 任何錯誤都要讓使用者知道，不能讓執行緒默默死掉
            self.failed.emit(f"匯出時發生錯誤（{exc.__class__.__name__}: {exc}）")
            return
        if result is None:
            self.cancelled.emit()
        else:
            self.succeeded.emit(result)

    def _on_progress(self, done: int, total: int) -> None:
        now = time.perf_counter()
        if now - self._last_emit >= _PROGRESS_EMIT_SEC:
            self._last_emit = now
            self.progressed.emit(done, total)


class _CardDialog(widgets.CardDialog):
    def __init__(self, parent: QWidget | None) -> None:
        super().__init__(parent, _CARD_WIDTH, _CARD_MARGINS)


def _header(icon: str, title: str) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setSpacing(10)
    icon_label = QLabel(icon)
    icon_label.setStyleSheet(f"font-size: {theme.fs(20)}px; background: transparent;")
    title_label = QLabel(title)
    title_label.setStyleSheet(f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(18)}px; font-weight: bold;")
    row.addWidget(icon_label, alignment=Qt.AlignmentFlag.AlignVCenter)
    row.addWidget(title_label, 1)
    return row


def breakable(text: str, max_run: int = 24) -> str:
    """讓沒有空格的長路徑也能換行：路徑分隔符號後面（以及太長的英數字串中間）插零寬空白。QLabel 的 wordWrap 只在
    可以斷行的地方斷，中文字之間本來就能斷，路徑不行——斷不開的那一行會被卡片切掉（CLAUDE.md 坑第 29 點同一類）。"""
    out = []
    run = 0
    for ch in text:
        out.append(ch)
        if ch in "\\/_-.":
            out.append("​")
            run = 0
        elif ch.isspace() or ord(ch) >= 0x2E80:  # 空白、中日韓文字前後本來就能斷
            run = 0
        else:
            run += 1
            if run >= max_run:
                out.append("​")
                run = 0
    return "".join(out)


def _text(text: str, color: str = theme.TEXT_SECONDARY, size: int = 15, bold: bool = False,
          wrap: bool = True) -> QLabel:
    label = QLabel(breakable(text) if wrap else text)
    label.setWordWrap(wrap)
    label.setStyleSheet(
        f"color: {color}; font-size: {theme.fs(size)}px; background: transparent;{' font-weight: bold;' if bold else ''}"
    )
    return label


def _elided(text: str, color: str, size: int = 15, bold: bool = False) -> QLabel:
    """一行放不下就從中間省略（路徑／檔名常常沒有空格，wordWrap 斷不開會把卡片撐寬），完整文字放 tooltip。"""
    font = QFont(theme.FONT_FAMILY)
    font.setPixelSize(theme.fs(size))
    font.setBold(bold)
    shown = QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideMiddle, _TEXT_WIDTH)
    label = QLabel(shown)
    label.setFont(font)
    label.setStyleSheet(f"color: {color}; background: transparent;")
    if shown != text:
        label.setToolTip(text)
    return label


class ExportProgressDialog(_CardDialog):
    """匯出中的進度視窗：檔名、格式、進度條、狀態文字、「取消」。

    按「取消」（或 Esc）只是發 `cancel_requested`、文字改成「正在取消…」，視窗等背景執行緒真的停下來
    （`MixPage` 呼叫 `finish()`）才關——不然暫存檔還在寫的時候使用者又按一次匯出就會撞在一起。"""

    cancel_requested = Signal()

    def __init__(self, parent: QWidget | None, file_name: str, description: str, sample_rate: int) -> None:
        super().__init__(parent)
        self._sample_rate = sample_rate
        self._finished = False
        layout = self.card_layout
        layout.addLayout(_header("📤", "匯出音訊"))
        self._name_label = _elided(file_name, theme.TEXT_PRIMARY, bold=True)
        layout.addWidget(self._name_label)
        layout.addWidget(_text(description, theme.TEXT_MUTED, 14))
        layout.addSpacing(4)

        self._bar = QProgressBar()
        self._bar.setRange(0, _PROGRESS_STEPS)
        self._bar.setValue(0)
        self._bar.setTextVisible(False)
        self._bar.setFixedHeight(8)
        self._bar.setStyleSheet(
            f"QProgressBar {{ background-color: {theme.PANEL_ELEVATED}; border: none; border-radius: 4px; }}"
            f"QProgressBar::chunk {{ background: {theme.GRADIENT_CSS}; border-radius: 4px; }}"
        )
        layout.addWidget(self._bar)
        self._status_label = _text("準備中…", theme.TEXT_SECONDARY, 14)
        layout.addWidget(self._status_label)
        layout.addSpacing(6)

        row = QHBoxLayout()
        row.addStretch()
        self._cancel_button = widgets.outline_button("取消")
        self._cancel_button.clicked.connect(self.reject)
        row.addWidget(self._cancel_button)
        layout.addLayout(row)

    def set_progress(self, done: int, total: int) -> None:
        if not self._cancel_button.isEnabled() or total <= 0:
            return  # 取消中：狀態文字維持「正在取消…」
        if done < total:
            self._bar.setValue(int(_PROGRESS_STEPS * done / total))
            sr = self._sample_rate
            self._status_label.setText(
                f"正在計算混音… {100 * done // total}%（{format_time(done / sr)} / {format_time(total / sr)}）"
            )
        else:
            self._bar.setValue(_PROGRESS_STEPS)
            self._status_label.setText("正在收尾（等殘響尾巴響完）…")

    def reject(self) -> None:  # noqa: D102 - Esc／「取消」：請背景執行緒停下來，視窗等它停了才關
        if self._finished:
            super().reject()
            return
        if self._cancel_button.isEnabled():
            self._cancel_button.setEnabled(False)
            self._status_label.setText("正在取消…")
            self.cancel_requested.emit()

    def finish(self) -> None:
        """背景執行緒結束了（完成／取消／失敗）：關掉視窗。"""
        self._finished = True
        self.done(QDialog.DialogCode.Rejected)


class ExportResultDialog(_CardDialog):
    """匯出完成（檔案位置、長度／格式／峰值、削波警告、「開啟所在資料夾」）或失敗（原因）的視窗。"""

    def __init__(self, parent: QWidget | None, result: ExportResult | None = None, error: str = "") -> None:
        super().__init__(parent)
        self.result = result
        layout = self.card_layout
        self.warning_text = ""
        self.reveal_button = None
        if result is None:
            layout.addLayout(_header("❌", "匯出失敗"))
            layout.addWidget(_text(error or "匯出時發生錯誤。"))
        else:
            layout.addLayout(_header("✅", "匯出完成"))
            path = Path(result.path)
            layout.addWidget(_elided(path.name, theme.TEXT_PRIMARY, bold=True))
            layout.addWidget(_elided(str(path.parent), theme.TEXT_MUTED, 14))
            layout.addSpacing(2)
            layout.addWidget(_text(
                f"長度 {format_time(result.duration_sec)} · {format_description(result.fmt, result.sample_rate)}",
                theme.TEXT_SECONDARY, 14,
            ))
            peak = f"{result.peak_db:+.1f} dBFS" if result.peak > 1e-9 else "—"
            layout.addWidget(_text(f"峰值 {peak} · 花了 {result.elapsed_sec:.0f} 秒", theme.TEXT_SECONDARY, 14))
            self.warning_text = export_warning(result)
            if self.warning_text:
                layout.addSpacing(2)
                layout.addWidget(_text(f"⚠ {self.warning_text}", theme.DANGER_TEXT, 14))
        layout.addSpacing(8)

        row = QHBoxLayout()
        row.setSpacing(10)
        if result is not None:
            self.reveal_button = widgets.outline_button(theme.button_text("📂", "開啟所在資料夾"))
            self.reveal_button.clicked.connect(self._reveal)
            row.addWidget(self.reveal_button, 1)
        else:
            row.addStretch(1)
        self.done_button = widgets.gradient_button("完成")
        self.done_button.clicked.connect(self.accept)
        row.addWidget(self.done_button, 1)
        layout.addLayout(row)

    def _reveal(self) -> None:
        if self.result is not None:
            reveal_in_explorer(self.result.path)
        self.accept()


def export_warning(result: ExportResult) -> str:
    """完成視窗要提醒使用者的事（沒有就是空字串）：整首靜音、削波。"""
    if result.peak <= 1e-9:
        return "整首都是靜音——兩軌是不是都被靜音了？"
    if result.clipped_frames:
        if result.fmt.float_output:
            return (f"峰值超過 0 dBFS（{result.peak_db:+.1f} dB）。32-bit 浮點檔保留了超出的部分，"
                    f"但用一般播放器播放時還是會削波，建議把音量推桿調低一點。")
        seconds = result.clipped_frames / result.sample_rate
        return (f"有 {result.clipped_frames:,} 個取樣點（約 {seconds:.2f} 秒）超過 0 dBFS，已被削掉（會有削波失真）。"
                f"建議把音量推桿調低一點再匯出一次。")
    return ""
