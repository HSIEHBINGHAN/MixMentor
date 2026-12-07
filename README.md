# MixMentor

互動式 AI 混音教學 App。匯入伴奏和人聲，照著引導一步一步調效果器，再請 AI 分析混音、用白話給建議。
Windows 桌面程式，Python＋PySide6。

目前版本 **V1.12.7**。版本歷史在 App 的「關於我們 → 查看更新日誌」，或看 [`ui/changelog.py`](ui/changelog.py)。

## 功能

- **兩軌混音工作區**：匯入伴奏／人聲（WAV、MP3），調音量、靜音、拖曳對齊，即時播放＋電平表
- **人聲效果器**：刪減EQ、1176 風格壓縮、去齒音、修飾EQ、LA-2A 光學壓縮、Reverb、飽和；
  處理順序可以拖曳分頁調整，EQ 有即時頻譜
- **VST3 插件**：偵測電腦裡的 VST3、加進人聲軌，自動做延遲補償
- **AI 助理**：混音分析（七個面向＋錄音檢查），用 OpenRouter 的免費模型給建議，「帶我去調」直接框出要調的控制
- **教學**：新手導覽、引導教學模式（建議範圍、提示氣泡）、混音教學頁、九步的混音實戰教學
- **專案**：儲存／開啟專案，匯出音訊（WAV、FLAC、MP3）

## 執行

開發和測試都在 Windows 10／11 上，Python 3.12。

```powershell
pip install -r requirements.txt
python main.py
```

也可以雙擊 `run.bat`。

### 範例音檔沒有附上

App 的「使用範例」用的是〈夜空中最亮的星〉副歌人聲／伴奏，有版權，所以沒有放進這個 repo。
要用的話，把自己的人聲和伴奏 WAV 放到 `assets/examples/`，並照 [`assets/examples/examples.json`](assets/examples/examples.json)
改檔名。`tools/` 裡有一部分測試也會用到範例音檔。

### AI 助理的金鑰

AI 助理用 [OpenRouter](https://openrouter.ai) 的免費模型（只用 `:free` 結尾的）。到
<https://openrouter.ai/keys> 申請金鑰，貼到 App 的「設定 → AI 混音建議」；開發時也可以用環境變數 `OPENROUTER_API_KEY`。
金鑰只存在本機的 Windows 登錄檔，不會寫進專案檔。分析時送出的是分析數字和目前的設定，不會送出音訊。

## 測試

`run_all_tests.bat` 會依序跑 `tools\*_test.py` 並彙整結果，log 在 `%TEMP%\mixmentor_test_logs`。
加參數只跑部分，例如 `run_all_tests.bat dsp`。很多是開真實視窗的 UI 測試。

## 打包

```powershell
python packaging/build_trial.py
```

需要 PyInstaller，產出在 `release/`（one-folder 版本＋ZIP）。
`--bundle-key` 會把這台電腦設定頁存的 OpenRouter 金鑰混淆後放進下載包——**只是混淆、不是加密**，帶金鑰的下載包不要公開散布。

## 文件

- [`PLUGIN_PANEL_SPEC.md`](PLUGIN_PANEL_SPEC.md)：效果器面板的統一規格（新增或修改面板前先看）
- [`PRACTICE_TUTORIAL_SPEC.md`](PRACTICE_TUTORIAL_SPEC.md)：混音實戰教學的規格
- [`DEESSER_TUNING.md`](DEESSER_TUNING.md)：去齒音的參數與調參方式
- [`AI_MIX_ADVISOR_PLAN.md`](AI_MIX_ADVISOR_PLAN.md)：AI 混音建議的規劃
- [`docs/onboarding_for_gpt/`](docs/onboarding_for_gpt/)：功能總覽（含截圖）

## 授權

[GPLv3](LICENSE)。App 用 [pedalboard](https://github.com/spotify/pedalboard)（Spotify，GPLv3）支援 VST3，所以整個專案以 GPLv3 釋出。
`tools/test_plugins/` 裡的 Dragonfly Reverb 測試插件也是 GPLv3，來源見[那裡的 README](tools/test_plugins/README.md)。
