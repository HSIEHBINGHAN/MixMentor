"""程式附帶的檔案在哪、使用者的資料存哪（2026-11-04，打包成給使用者下載的 App 時加的）。

- 開發時（`python main.py`）：都是專案資料夾，跟以前一樣（`projects/`、`assets/`）。
- 打包之後（PyInstaller，`sys.frozen`）：
  - 附帶的檔案（範例音檔）在 PyInstaller 解出來的資料夾（`sys._MEIPASS`，one-folder 版是 exe 旁邊的 `_internal`）；
  - 使用者的資料（存的專案）放 `%APPDATA%\\MixMentor`：程式資料夾可能在 Program Files（不能寫），
    也可能是使用者解壓縮在下載資料夾，換版本時整個資料夾刪掉會連專案一起不見。
  - VST 掃描的快取本來就在 `%APPDATA%\\MixMentor`（`vst_host.default_cache_path()`）。

不碰 Qt，`project_store`／`vst_host` 這些不碰 Qt 的模組也能用。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))
_SOURCE_ROOT = Path(__file__).resolve().parent.parent  # 開發時的專案資料夾


def resource_dir() -> Path:
    """程式附帶的檔案（`assets/` 底下）所在的資料夾。"""
    if FROZEN:
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return _SOURCE_ROOT


def user_data_dir() -> Path:
    """使用者的資料（存的專案）放哪。開發時是專案資料夾；打包之後是 `%APPDATA%\\MixMentor`。"""
    if FROZEN:
        return Path(os.environ.get("APPDATA") or Path.home()) / "MixMentor"
    return _SOURCE_ROOT
