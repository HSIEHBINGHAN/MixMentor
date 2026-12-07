"""
「關於我們」頁面（2026-10-20，取代原本的空白佔位頁）。

目前內容：App 名稱／版本＋「查看更新日誌」按鈕（2026-10-27，`ChangelogDialog`，內容在 `ui/changelog.py`），
以及「開源授權聲明」——使用者要求把 pedalboard 是 GPLv3 授權這件事標在這裡（pedalboard 是載入 VST3 插件用的
套件，見 `ui/vst_host.py`）。之後要加第三方元件，就在 `THIRD_PARTY` 加一筆。
"""

from __future__ import annotations

from importlib import metadata

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from .. import APP_VERSION, theme, widgets
from .changelog_dialog import ChangelogDialog

# (套件名稱（pip）, 顯示名稱, 作者, 授權, 用途, 專案網址, 授權全文網址, 授權注意事項)
THIRD_PARTY = [
    (
        "pedalboard",
        "pedalboard",
        "Spotify AB",
        "GPLv3（GNU General Public License v3.0）",
        "載入 VST3 插件（「偵測VST插件」頁、混音中的 VST 處理與原廠介面）",
        "https://github.com/spotify/pedalboard",
        "https://www.gnu.org/licenses/gpl-3.0.html",
        "依 GPLv3 規定：若散布含有 pedalboard 的 MixMentor，整個程式也必須以 GPLv3 授權釋出，"
        "並提供完整原始碼。",
    ),
]


def _installed_version(package: str) -> str:
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return "未安裝"


def _link(url: str) -> str:
    return f'<a href="{url}" style="color: {theme.ACCENT2}; text-decoration: none;">{url}</a>'


class AboutPage(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self._changelog_dialog: ChangelogDialog | None = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._build_scroll_area())

    def _build_scroll_area(self) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setObjectName("aboutScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet(f"QScrollArea#aboutScroll {{ background-color: {theme.BG_MAIN}; }}")

        content = widgets.styled_frame(f"background-color: {theme.BG_MAIN};")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(36, 28, 36, 28)
        layout.setSpacing(18)

        title = widgets.GradientLabel("關於我們", size=28)
        layout.addWidget(title)
        layout.addWidget(self._build_app_card())

        license_title = QLabel("開源授權聲明")
        license_title.setStyleSheet(f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(16)}px; font-weight: bold;")
        layout.addWidget(license_title)
        intro = QLabel("MixMentor 使用了以下第三方開源元件，各自依其授權條款使用：")
        intro.setWordWrap(True)
        intro.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(14)}px;")
        layout.addWidget(intro)
        for entry in THIRD_PARTY:
            layout.addWidget(self._build_license_card(*entry))
        layout.addStretch()

        scroll.setWidget(content)
        return scroll

    def _build_app_card(self) -> QFrame:
        card = widgets.styled_frame(
            f"background-color: {theme.PANEL}; border: 1px solid {theme.BORDER}; border-radius: 14px;"
        )
        row = QHBoxLayout(card)
        row.setContentsMargins(18, 16, 18, 16)
        row.setSpacing(14)
        row.addWidget(widgets.logo_mark(40), alignment=Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(2)
        name = QLabel("MixMentor")
        name.setStyleSheet(f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(18)}px; font-weight: bold; background: transparent;")
        desc = QLabel(f"互動式 AI 混音教學 App　·　版本 {APP_VERSION}")
        desc.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(14)}px; background: transparent;")
        col.addWidget(name)
        col.addWidget(desc)
        row.addLayout(col, 1)
        self._changelog_button = widgets.outline_button(theme.button_text("📜", "查看更新日誌"))
        self._changelog_button.setToolTip("每一版更新了哪些功能")
        self._changelog_button.clicked.connect(self._show_changelog)
        row.addWidget(self._changelog_button, alignment=Qt.AlignmentFlag.AlignVCenter)
        return card

    def _show_changelog(self) -> None:
        if self._changelog_dialog is not None:
            self._changelog_dialog.deleteLater()
        self._changelog_dialog = ChangelogDialog(self)
        self._changelog_dialog.open()

    def _build_license_card(self, package: str, display: str, author: str, license_name: str, purpose: str,
                            url: str, license_url: str, notice: str) -> QFrame:
        card = widgets.styled_frame(
            f"background-color: {theme.PANEL}; border: 1px solid {theme.BORDER_ACCENT}; border-radius: 14px;"
        )
        col = QVBoxLayout(card)
        col.setContentsMargins(18, 14, 18, 14)
        col.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(10)
        name = QLabel(f"{display} {_installed_version(package)}")
        name.setStyleSheet(f"color: {theme.TEXT_PRIMARY}; font-size: {theme.fs(16)}px; font-weight: bold; background: transparent;")
        head.addWidget(name)
        head.addWidget(widgets.pill_badge("GPLv3" if "GPLv3" in license_name else license_name,
                                          "rgba(240, 101, 90, 0.14)", theme.DANGER_TEXT))
        head.addStretch()
        col.addLayout(head)

        def line(label: str, value: str, rich: bool = False) -> QLabel:
            text = QLabel(f"<span style='color:{theme.TEXT_MUTED}'>{label}</span>　{value}")
            text.setTextFormat(Qt.TextFormat.RichText)
            text.setWordWrap(True)
            text.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; font-size: {theme.fs(14)}px; background: transparent;")
            if rich:
                text.setOpenExternalLinks(True)
                text.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
            col.addWidget(text)
            return text

        line("作者", author)
        line("授權", f"<b style='color:{theme.TEXT_PRIMARY}'>{license_name}</b>")
        line("用途", purpose)
        line("專案", _link(url), rich=True)
        line("授權全文", _link(license_url), rich=True)

        warn = QLabel(f"⚠ {notice}")
        warn.setWordWrap(True)
        warn.setStyleSheet(
            f"color: {theme.DANGER_TEXT}; font-size: {theme.fs(14)}px; background-color: rgba(240, 101, 90, 0.10); "
            f"border-radius: 8px; padding: 8px 10px;"
        )
        col.addWidget(warn)
        return card
