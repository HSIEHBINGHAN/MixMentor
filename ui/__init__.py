"""MixMentor UI 套件。"""

from .changelog import CHANGELOG

# App 版本號，側邊欄頁尾、開發者工具視窗、「關於我們」共用。**改版時只改 `ui/changelog.py`**（在 CHANGELOG
# 最前面加一筆），這裡自動跟著最新那一筆。版號規則見 `ui/changelog.py` 檔頭。
APP_VERSION = CHANGELOG[0].version
