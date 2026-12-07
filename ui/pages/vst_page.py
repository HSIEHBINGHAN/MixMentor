"""
「偵測VST插件」頁面（2026-10-20，取代原本的空白佔位頁）。

掃描這台電腦的 VST 插件（Windows 標準位置＋使用者自己加的資料夾），列出每個插件的名稱／廠商／
類別／能不能用；勾選「加入人聲軌」就把它加進混音的人聲處理順序最後（`MixPage` 右上角自動多一個
分頁，可以拖曳換順序）。實際的載入／混音由 `MixPage.add_vst()`／`remove_vst_plugin()` 負責，這頁
只發 `vst_toggled(VstInfo, bool)`，由 `MainWindow` 轉接；混音裡的 VST 變了（開啟專案、在面板上按
「從混音移除」…）`MainWindow` 再呼叫 `set_selected_keys()` 同步勾選。

掃描在背景執行緒跑（`_ScanThread`），真的載入插件的部分又在子行程裡（見 `ui/vst_host.py`），
壞掉的插件不會讓 App 當掉。掃描結果依檔案修改時間快取，第二次開這頁幾乎是瞬間的。
"""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QSettings, Qt, QThread, Signal
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .. import theme, widgets
from ..vst_host import (
    STATUS_CRASHED,
    STATUS_FAILED,
    STATUS_INSTRUMENT,
    STATUS_OK,
    STATUS_TIMEOUT,
    STATUS_UNAVAILABLE,
    STATUS_VST2,
    STATUS_X86,
    VST_HOST_AVAILABLE,
    VST_HOST_ERROR,
    VstInfo,
    default_cache_path,
    default_vst2_folders,
    default_vst3_folders,
    find_plugin_files,
    scan_plugins,
)

SETTINGS_CUSTOM_FOLDERS = "vst/custom_folders"

# 狀態 → (標籤文字, 底色, 字色, 不能勾的原因)
_STATUS_STYLE = {
    STATUS_OK: ("可使用", theme.STATUS_DONE_BG, theme.STATUS_DONE_TEXT, ""),
    STATUS_INSTRUMENT: ("樂器（不適用）", theme.PANEL_ELEVATED, theme.TEXT_SECONDARY,
                        "這是樂器（合成器／取樣器），不是效果器，不能掛在人聲上"),
    STATUS_VST2: ("VST2（不支援）", theme.PANEL_ELEVATED, theme.TEXT_SECONDARY,
                  "目前只支援 VST3；這個插件如果有 VST3 版本，請安裝 VST3 版"),
    STATUS_X86: ("32 位元（不支援）", theme.PANEL_ELEVATED, theme.TEXT_SECONDARY,
                 "這是 32 位元的插件，64 位元的 MixMentor 載入不了"),
    STATUS_FAILED: ("載入失敗", "rgba(240, 101, 90, 0.14)", theme.DANGER_TEXT, "插件載入失敗"),
    STATUS_CRASHED: ("掃描時當機", "rgba(240, 101, 90, 0.14)", theme.DANGER_TEXT,
                     "這個插件在掃描時當掉了，為了安全不載入"),
    STATUS_TIMEOUT: ("載入逾時", "rgba(240, 101, 90, 0.14)", theme.DANGER_TEXT, "這個插件載入太久"),
    STATUS_UNAVAILABLE: ("無法載入", "rgba(240, 101, 90, 0.14)", theme.DANGER_TEXT,
                         "沒有安裝 VST 載入元件（pedalboard）"),
}


def _clear_layout(layout: QLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        child_widget = item.widget()
        if child_widget is not None:
            child_widget.setParent(None)
            child_widget.deleteLater()
            continue
        child_layout = item.layout()
        if child_layout is not None:
            _clear_layout(child_layout)


def _category_text(category: str) -> str:
    """VST3 的類別字串（例如 "Fx|Reverb|Stereo"）→ 給人看的（"Reverb"）。"""
    parts = [p for p in category.split("|") if p and p not in ("Fx", "Stereo", "Mono", "Instrument")]
    return " / ".join(parts)


def _normalize_folders(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    return [str(v) for v in value if v]


class _ScanThread(QThread):
    """背景掃描：列檔案（快）→ 沒快取的 VST3 丟給子行程載入（慢）。"""

    progress = Signal(int, int, str)        # 已完成, 總數, 正在掃的路徑
    finished_scan = Signal(object)          # list[VstInfo]

    def __init__(self, vst3_folders: list[Path], vst2_folders: list[Path], cache_path: Path,
                 force: bool, parent=None) -> None:
        super().__init__(parent)
        self._vst3 = vst3_folders
        self._vst2 = vst2_folders
        self._cache_path = cache_path
        self._force = force
        self.cancel_event = threading.Event()

    def run(self) -> None:  # noqa: N802 (Qt override)
        try:
            found = find_plugin_files(self._vst3, self._vst2)
            infos = scan_plugins(
                found, cache_path=self._cache_path, force=self._force, cancel=self.cancel_event,
                progress=lambda done, total, path: self.progress.emit(done, total, path or ""),
            )
        except Exception as exc:  # noqa: BLE001 - 掃描失敗也要讓頁面回到可操作的狀態
            infos = [VstInfo(path="", name="掃描失敗", status=STATUS_FAILED, error=str(exc))]
        self.finished_scan.emit(infos)


class VstPage(QWidget):
    """勾選／取消勾選發 `vst_toggled(VstInfo, bool)`。"""

    vst_toggled = Signal(object, bool)

    def __init__(self, settings: QSettings | None = None, cache_path: Path | None = None,
                 vst3_folders: list[Path] | None = None, vst2_folders: list[Path] | None = None,
                 auto_scan: bool = True) -> None:
        super().__init__()
        self._settings = settings if settings is not None else QSettings("MixMentor", "MixMentor")
        self._cache_path = cache_path if cache_path is not None else default_cache_path()
        self._default_vst3 = vst3_folders if vst3_folders is not None else default_vst3_folders()
        self._default_vst2 = vst2_folders if vst2_folders is not None else default_vst2_folders()
        self._custom_folders = _normalize_folders(self._settings.value(SETTINGS_CUSTOM_FOLDERS, []))
        self._auto_scan = auto_scan
        self._infos: list[VstInfo] = []
        self._scanned = False
        self._thread: _ScanThread | None = None
        self._selected: set[str] = set()
        self._row_errors: dict[str, str] = {}
        self._checks: dict[str, QWidget] = {}  # VstInfo.key -> 核取方塊

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._build_scroll_area())
        self._refresh_folders()
        self._refresh_results()

    # ── 版面 ────────────────────────────────────────────

    def _build_scroll_area(self) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setObjectName("vstScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet(f"QScrollArea#vstScroll {{ background-color: {theme.BG_MAIN}; }}")

        content = widgets.styled_frame(f"background-color: {theme.BG_MAIN};")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(36, 28, 36, 28)
        layout.setSpacing(18)

        title = widgets.GradientLabel("偵測 VST 插件", size=28)
        subtitle = QLabel(
            "掃描這台電腦上的 VST3 插件。勾選「加入人聲軌」後，它會接在人聲處理順序的最後，"
            "混音頁右上角也會多一個分頁——拖曳分頁就能調整處理順序。"
        )
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(15)}px;")
        layout.addWidget(title)
        layout.addWidget(subtitle)

        if not VST_HOST_AVAILABLE:
            warn = QLabel(f"⚠ 沒有安裝 VST 載入元件（pedalboard），只能列出插件、不能加進混音。（{VST_HOST_ERROR}）")
            warn.setWordWrap(True)
            warn.setStyleSheet(
                f"color: {theme.DANGER_TEXT}; font-size: {theme.fs(14)}px; background-color: rgba(240, 101, 90, 0.12); "
                f"border-radius: 10px; padding: 10px 14px;"
            )
            layout.addWidget(warn)

        layout.addWidget(self._build_folder_card())

        header = QHBoxLayout()
        header.setSpacing(12)
        self._summary_label = QLabel()
        self._summary_label.setStyleSheet(f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(16)}px; font-weight: bold;")
        header.addWidget(self._summary_label)
        header.addStretch()
        self._force_link = widgets.link_label("全部重新掃描（不用快取）")
        self._force_link.setToolTip("插件更新過、或清單看起來不對時用：每個插件都重新載入一次")
        self._force_link.clicked.connect(lambda: self.start_scan(force=True))
        header.addWidget(self._force_link)
        layout.addLayout(header)

        self._list_col = QVBoxLayout()
        self._list_col.setSpacing(10)
        layout.addLayout(self._list_col)
        layout.addStretch()

        scroll.setWidget(content)
        return scroll

    def _build_folder_card(self) -> QFrame:
        card = widgets.styled_frame(
            f"background-color: {theme.PANEL}; border: 1px solid {theme.BORDER}; border-radius: 14px;"
        )
        col = QVBoxLayout(card)
        col.setContentsMargins(18, 14, 18, 14)
        col.setSpacing(8)
        head = QLabel("掃描位置")
        head.setStyleSheet(f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(15)}px; font-weight: bold; background: transparent;")
        col.addWidget(head)
        self._folders_col = QVBoxLayout()
        self._folders_col.setSpacing(4)
        col.addLayout(self._folders_col)

        buttons = QHBoxLayout()
        buttons.setSpacing(12)
        add_btn = widgets.outline_button(theme.button_text("➕", "新增資料夾…"))
        add_btn.setToolTip("插件裝在其他地方（例如 D:\\VST3）時，把那個資料夾加進來")
        add_btn.clicked.connect(self._on_add_folder)
        buttons.addWidget(add_btn)
        self._scan_btn = widgets.gradient_button(theme.button_text("🔍", "重新掃描"))
        self._scan_btn.clicked.connect(lambda: self.start_scan(force=False))
        buttons.addWidget(self._scan_btn)
        self._status_label = QLabel()
        self._status_label.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(14)}px; background: transparent;")
        buttons.addWidget(self._status_label, 1)
        col.addLayout(buttons)
        return card

    # ── 掃描位置 ────────────────────────────────────────

    def _vst3_folders(self) -> list[Path]:
        return list(self._default_vst3) + [Path(f) for f in self._custom_folders]

    def _vst2_folders(self) -> list[Path]:
        return list(self._default_vst2) + [Path(f) for f in self._custom_folders]

    def _refresh_folders(self) -> None:
        _clear_layout(self._folders_col)
        for folder in self._default_vst3:
            self._folders_col.addWidget(self._folder_row(str(folder), "VST3", removable=False))
        existing_vst2 = [f for f in self._default_vst2 if f.is_dir()]
        vst2_row = QLabel(
            f"VST2 常見位置 {len(self._default_vst2)} 個（存在 {len(existing_vst2)} 個；VST2 只偵測、不支援）"
        )
        vst2_row.setToolTip("\n".join(str(f) for f in self._default_vst2))
        vst2_row.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px; background: transparent;")
        self._folders_col.addWidget(vst2_row)
        for folder in self._custom_folders:
            self._folders_col.addWidget(self._folder_row(folder, "自訂", removable=True))

    def _folder_row(self, folder: str, kind: str, removable: bool) -> QWidget:
        row_w = QWidget()
        row = QHBoxLayout(row_w)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        exists = Path(folder).is_dir()
        mark = QLabel("✓" if exists else "—")
        mark.setFixedWidth(16)
        mark.setStyleSheet(
            f"color: {theme.ACCENT2 if exists else theme.TEXT_MUTED}; font-size: {theme.fs(14)}px; background: transparent;"
        )
        row.addWidget(mark)
        tag = QLabel(kind)
        tag.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px; background: transparent;")
        # 固定寬度讓各列路徑對齊；照字型算（設定頁「字體大小」放大時「VST3」才不會被切）
        tag_font = QFont(tag.font())
        tag_font.setPixelSize(theme.fs(14))
        tag.setFixedWidth(max(QFontMetrics(tag_font).horizontalAdvance(t) for t in ("VST3", "自訂")) + 4)
        row.addWidget(tag)
        path = QLabel(folder + ("" if exists else "（不存在）"))
        path.setStyleSheet(
            f"color: {theme.TEXT_SECONDARY if exists else theme.TEXT_MUTED}; font-size: {theme.fs(14)}px; background: transparent;"
        )
        path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        row.addWidget(path, 1)
        if removable:
            remove = widgets.link_label("移除")
            remove.clicked.connect(lambda _c=False, f=folder: self._remove_folder(f))
            row.addWidget(remove)
        return row_w

    def _on_add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "選擇 VST 插件所在的資料夾")
        if folder:
            self.add_custom_folder(folder)

    def add_custom_folder(self, folder: str) -> None:
        folder = str(Path(folder))
        if folder in self._custom_folders:
            return
        self._custom_folders.append(folder)
        self._settings.setValue(SETTINGS_CUSTOM_FOLDERS, self._custom_folders)
        self._refresh_folders()
        self.start_scan(force=False)

    def _remove_folder(self, folder: str) -> None:
        if folder in self._custom_folders:
            self._custom_folders.remove(folder)
            self._settings.setValue(SETTINGS_CUSTOM_FOLDERS, self._custom_folders)
            self._refresh_folders()
            self.start_scan(force=False)

    # ── 掃描 ────────────────────────────────────────────

    def on_activated(self) -> None:
        """MainWindow 每次導覽進來呼叫：第一次自動掃描（有快取的話很快）。"""
        if self._auto_scan and not self._scanned and self._thread is None:
            self.start_scan(force=False)

    def is_scanning(self) -> bool:
        return self._thread is not None

    def start_scan(self, force: bool = False) -> None:
        if self._thread is not None:
            return
        self._scan_btn.setEnabled(False)
        self._force_link.setEnabled(False)
        self._status_label.setText("掃描中…")
        thread = _ScanThread(self._vst3_folders(), self._vst2_folders(), self._cache_path, force, self)
        thread.progress.connect(self._on_progress)
        thread.finished_scan.connect(self._on_scan_finished)
        thread.finished.connect(thread.deleteLater)
        self._thread = thread
        thread.start()

    def _on_progress(self, done: int, total: int, path: str) -> None:
        self._status_label.setText(f"掃描中… {done + 1} / {total}：{Path(path).name}")

    def _on_scan_finished(self, infos: list) -> None:
        self._thread = None
        self._scanned = True
        self._infos = [i for i in infos if i.path or i.error]
        self._scan_btn.setEnabled(True)
        self._force_link.setEnabled(True)
        self._status_label.setText("掃描完成")
        self._refresh_results()

    def shutdown(self) -> None:
        """關閉 App 時：停止掃描（子行程一起結束），等背景執行緒收完。"""
        thread = self._thread
        if thread is not None:
            thread.cancel_event.set()
            thread.wait(8000)

    # ── 結果清單 ────────────────────────────────────────

    def infos(self) -> list[VstInfo]:
        return list(self._infos)

    def _refresh_results(self) -> None:
        _clear_layout(self._list_col)
        self._checks.clear()
        usable = sum(1 for i in self._infos if i.usable)
        if not self._scanned:
            self._summary_label.setText("尚未掃描")
        else:
            self._summary_label.setText(f"找到 {len(self._infos)} 個插件，{usable} 個可以加進混音")
        if self._scanned and not self._infos:
            self._list_col.addWidget(self._build_empty_state())
            return
        # 可以用的排前面，其餘照掃描順序
        for info in sorted(self._infos, key=lambda i: (not i.usable, i.fmt != "VST3")):
            self._list_col.addWidget(self._build_row(info))

    def _build_empty_state(self) -> QFrame:
        card = widgets.styled_frame(
            f"background-color: {theme.PANEL}; border: 1px solid {theme.BORDER}; border-radius: 16px;"
        )
        layout = QVBoxLayout(card)
        layout.setContentsMargins(28, 28, 28, 28)
        layout.setSpacing(8)
        icon = QLabel("🔌")
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setStyleSheet(f"font-size: {theme.fs(30)}px; background: transparent;")
        layout.addWidget(icon)
        text = QLabel(
            "這台電腦上沒有找到 VST3 插件。\n"
            "把插件安裝到 C:\\Program Files\\Common Files\\VST3，或用「新增資料夾」加入插件所在的資料夾，再重新掃描。"
        )
        text.setWordWrap(True)
        text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        text.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(15)}px; background: transparent;")
        layout.addWidget(text)
        return card

    def _build_row(self, info: VstInfo) -> QFrame:
        card = widgets.styled_frame(
            f"background-color: {theme.PANEL}; border: 1px solid {theme.BORDER}; border-radius: 14px;"
        )
        row = QHBoxLayout(card)
        row.setContentsMargins(16, 12, 16, 12)
        row.setSpacing(14)

        label, bg, fg, reason = _STATUS_STYLE.get(info.status, _STATUS_STYLE[STATUS_FAILED])
        check = widgets.checkbox("加入人聲軌")
        check.setEnabled(info.usable and VST_HOST_AVAILABLE)
        check.setChecked(info.key in self._selected)
        check.setToolTip("勾選：加進混音的人聲處理順序最後；取消：從混音移除" if info.usable else reason)
        check.toggled.connect(lambda checked, i=info: self._on_check_toggled(i, checked))
        self._checks[info.key] = check
        row.addWidget(check, alignment=Qt.AlignmentFlag.AlignVCenter)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        name = QLabel(info.name or info.plugin_name or Path(info.path).stem)
        name.setStyleSheet(
            f"color: {theme.TEXT_PRIMARY if info.usable else theme.TEXT_SECONDARY}; font-size: {theme.fs(16)}px; "
            f"font-weight: bold; background: transparent;"
        )
        text_col.addWidget(name)
        meta_parts = [p for p in (info.vendor, _category_text(info.category), info.fmt,
                                  f"v{info.version}" if info.version else "") if p]
        meta = QLabel("　·　".join(meta_parts))
        meta.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(14)}px; background: transparent;")
        text_col.addWidget(meta)
        path = QLabel(info.path)
        path.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: {theme.fs(14)}px; background: transparent;")
        path.setWordWrap(True)
        path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        text_col.addWidget(path)
        error = self._row_errors.get(info.key) or (info.error if not info.usable else "")
        if error:
            err = QLabel(f"⚠ {error}")
            err.setWordWrap(True)
            err.setStyleSheet(f"color: {theme.DANGER_TEXT}; font-size: {theme.fs(14)}px; background: transparent;")
            text_col.addWidget(err)
        row.addLayout(text_col, 1)

        pill = widgets.pill_badge(label, bg, fg)
        if reason and not info.usable:
            pill.setToolTip(reason)
        row.addWidget(pill, alignment=Qt.AlignmentFlag.AlignVCenter)
        return card

    def _on_check_toggled(self, info: VstInfo, checked: bool) -> None:
        self._row_errors.pop(info.key, None)
        self.vst_toggled.emit(info, checked)

    # ── 對外：同步勾選／顯示錯誤（MainWindow 呼叫） ─────────

    def set_selected_keys(self, keys: set[str]) -> None:
        """混音裡現在有哪些插件（`VstInfo.key`）：靜默更新核取方塊。"""
        self._selected = set(keys)
        for key, check in self._checks.items():
            want = key in self._selected
            if check.isChecked() != want:
                check.blockSignals(True)
                check.setChecked(want)
                check.blockSignals(False)

    def show_row_error(self, plugin_key: str, message: str) -> None:
        self._row_errors[plugin_key] = message
        self._refresh_results()
