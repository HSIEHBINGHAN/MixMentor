"""
MixMentor 進入點
"""

import sys

# 下載版（PyInstaller 打包）的 VST 掃描子行程就是 MixMentor.exe 自己（`--vst-scan-worker`）：不建視窗、
# 不載入 Qt，直接跑掃描（見 `ui/vst_scan_worker.py`）。要在 import PySide6 之前判斷。
if __name__ == "__main__" and "--vst-scan-worker" in sys.argv[1:]:
    from ui.vst_scan_worker import main as _scan_worker_main

    sys.exit(_scan_worker_main())

from PySide6 import QtCore  # noqa: E402
from PySide6.QtGui import QFont, QIcon  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ui import smoke_test, theme  # noqa: E402
from ui.app_paths import resource_dir  # noqa: E402


def _set_windows_app_id() -> None:
    """Windows 工作列顯示 MixMentor 自己的圖示（2026-11-30 換新圖示時加的）：從 run.bat 用 python.exe 啟動時，沒有自己的
    AppUserModelID 的話，工作列把它當成 Python、顯示 Python 的圖示（跟其他 Python 程式擠在一起）。要在建任何視窗之前設。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MixMentor.MixMentor")
    except Exception:
        pass


def main() -> None:
    _set_windows_app_id()
    # 下載版的自我檢查（`--smoke-test <資料夾>`）：設定／使用者資料都改到那個資料夾，要在讀任何設定之前
    smoke_dir = smoke_test.requested(sys.argv)
    if smoke_dir is not None:
        smoke_test.prepare(smoke_dir)
    app = QApplication(sys.argv)
    # 用 Fusion 樣式讓自訂 QSS（下拉選單、滑桿等）在各平台上渲染一致，
    # 不會被原生佈景主題蓋掉。
    app.setStyle("Fusion")
    icon = resource_dir() / "assets" / "icon" / "mixmentor.ico"  # 2026-11-30 起是「MXM」圖示（packaging/make_icon.py）
    if icon.is_file():
        app.setWindowIcon(QIcon(str(icon)))
    # 字體大小（設定頁，2026-11-02）：在建任何畫面之前讀，樣式裡的字級都照它算（`theme.fs()`），改了要重開才生效。
    # 用 `QtCore.QSettings`（不是 import 進來的名字）：自我檢查模式會把它換成寫暫存 ini 的版本
    settings = QtCore.QSettings("MixMentor", "MixMentor")
    theme.set_font_offset(int(settings.value(theme.SETTINGS_FONT_OFFSET, theme.DEFAULT_FONT_OFFSET) or 0))
    # 全域預設字體（沒有在 QSS 指定字級的元件，以及 QPainter 自繪文字都會吃這個）：標準 14px＋字體大小設定
    default_font = QFont(theme.FONT_FAMILY)
    default_font.setPixelSize(theme.fs(14))
    app.setFont(default_font)
    if smoke_dir is not None:
        sys.exit(smoke_test.run(app, smoke_dir, sys.argv))
    from ui.main_window import MainWindow  # 在設好字體大小之後才 import（有些模組載入時就算好字級）

    window = MainWindow()
    window.showMaximized()
    # 新手引導（2026-11-17）：第一次使用（還沒看完導覽、沒按過「不再自動顯示」）跳出歡迎提示。
    # 等視窗顯示、版面排好再問（太早的話卡片會用到還沒排好的位置）
    QtCore.QTimer.singleShot(600, window.maybe_prompt_onboarding)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
