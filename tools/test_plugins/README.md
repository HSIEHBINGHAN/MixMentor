# 測試用 VST3 插件

`tools/vst_host_test.py`、`tools/vst_ui_test.py` 用這兩個真的 VST3 測試載入、處理、存檔、處理順序。

| 插件 | 來源 | 授權 |
|---|---|---|
| DragonflyPlateReverb.vst3 | Dragonfly Reverb 3.2.10（Michael Willis），官方 GitHub release `dragonfly-reverb-3.2.10-win64.zip`：https://github.com/michaelwillis/dragonfly-reverb/releases/tag/3.2.10 | GPLv3 |
| DragonflyEarlyReflections.vst3 | 同上 | GPLv3 |

只放了 64 位元 Windows 的 VST3 bundle（`Contents/x86_64-win/*.vst3`），沒有安裝到系統。2026-10-20 經使用者同意下載。
想在 App 裡試用：到「偵測VST插件」頁按「新增資料夾…」，選這個資料夾。
