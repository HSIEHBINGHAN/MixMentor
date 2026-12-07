# MixMentor De-Esser（去齒音）調參手冊

> 這份文件是給**新對話專門調 De-Esser 聽感**用的獨立交接文件。
> 專案整體進度看 `CLAUDE.md`；這裡只聚焦 De-Esser 的 DSP 參數、演算法、調參流程。

---

## 0. 現在的狀態

### 2026-11-03（V1.9.1）：使用者重新定了強度對照，已校準

使用者原話：「去齒音的旋鈕調整一下，**50 的時候大概壓 -4 即可，最高到 -10**。並調整插件顯示音量衰減的電平，改成 -10」。

- 量法（`tools/deesser_dsp_test.py` 第 10 段）：範例人聲（`夜空中最亮的星副歌人聲.wav`）走預設效果器鏈（De-Esser 前面有手術EQ＋1176），
  每個 block 的衰減（＝面板衰減錶顯示的 block 內最大）→ 齒音事件（連續 > 0.5 dB 的 block）的峰值。
- 這段人聲的偵測值：齒音事件的峰值 emphasis 中位數 **-2.4 dB**、最大 **+0.1**；母音主體約 **-21**（p75 -18.4）。
- 映射改成 `threshold_db = -9 − 7·amount`、`slope = 0.14 + 0.52·amount`（上限照舊 10 dB）：

| 強度 | 改之前（齒音峰值中位數／最大） | 現在 |
|---|---|---|
| 0 | 2.5／3.2 dB | 1.1／1.3 dB |
| 30 | 4.7／5.6 | 2.6／3.3 |
| **50** | **6.4／7.5** | **4.1／5.0** |
| 70 | 7.6／9.8 | 5.9／7.0 |
| **100** | 10 上限，但門檻 -22 會咬到母音主體（事件數 53 → 97） | **9.0／10.0**，門檻 -16，母音不壓（事件數 50 → 52） |

- 面板的「衰減」錶改成 **0～10 dB**（`mix_workspace._DEESS_REDUCTION_MAX_DB`，刻度 0／-2／…／-10），跟 DSP 上限一樣，壓到最多就是滿格。
- §2b 的公式、參考數字已經改成新的；下面「2026-08-27」那段是當時的歷史。

### 2026-08-27

- De-Esser（流程3）**功能已完成**：DSP + UI 都在、已串進即時播放引擎、面板可用。
- **UI 不用再動**（橫向 16:9 插件面板、去齒強度旋鈕、分離頻段/寬頻、旁通、音量/衰減 meter 都做好了）。
- **要調的是 DSP 聽感** —— 偵測器係數與時間常數，全部在 `ui/effects.py`。
- 合成訊號驗證過**關係性**（自適應、跟音量脫鉤、母音不誤觸、無 click…）。
- **絕對 dB 校準沒定案**：需要真實人聲 A/B 才能定「50% 強度該壓多少、門檻設哪、齒音頻段抓哪」。

### 使用者的目標（原話）

1. 「衰減控制在 **-3 ~ -6** 差不多是最好的。在 **50% 強度下不需要壓那麼多**。」
2. 「我們沒有正確抓到唇齒音，我看起來都只是抓到比較大聲的部分而已。」

### 已針對回饋做的第一輪調整

| 問題 | 之前 | 改成 |
|---|---|---|
| 抓到「大聲」而非「齒音」 | STFT 齒音頻段能量 / (齒音+有聲頻段能量) 比值當 score | **側鏈相對電平**：`emphasis_db = 齒音側鏈 dB − 全頻帶 dB`。只看頻譜形狀、跟音量無關 |
| 50% 壓太多 | `threshold=0.30·(1−0.6·amount)`、`drive=6+18·amount`、上限 12dB | `threshold_db=-10−12·amount`、`slope=0.32+0.30·amount`、上限 **10dB** |

合成訊號驗證：同一段齒音音量小 12dB → 衰減 6.5→6.5dB（完全一樣）；大聲純母音 → 衰減 0.00dB。
**但合成的「齒音」偏極端**，真實人聲的 emphasis 分布跟門檻/斜率都要重調。

---

## 1. 三個驗證工具（都在 `tools/`，專案根目錄執行）

### A. 離線渲染多個強度給人盲聽 —— 主要調參迴圈

```bash
python tools/deesser_render.py "路徑\到\乾人聲.wav"
```

- 不給路徑 → 自動抓 `assets/examples/` 裡第一個音檔。
- 輸出 `<輸入檔同資料夾>/deesser_out/`：`00_原始(旁通)` / `01_分離頻段_強度30` / `02_...50` / `03_...70` / `04_寬頻_強度50`，各印平均/最大衰減 dB、觸發時間佔比。
- 有裝 matplotlib 會多產一張處理前後頻譜圖。
- **理想素材**：乾聲（沒加過任何效果）、獨唱清唱或配很小聲伴奏、齒音偏重、WAV、10~30 秒、有很多「ㄙ/ㄕ」的歌詞。男女各一段更好。

### B. 合成訊號回歸測試 —— 改係數後確認沒弄壞關係性

```bash
set PYTHONIOENCODING=utf-8   # Windows；把中文輸出印出來用
python tools/deesser_dsp_test.py
```

測：自適應映射、**level-independent**、**母音不誤觸**、split 保低頻 / wide 降寬頻、旁通 bit-transparent、無 NaN、512↔1024 blocksize 一致（無 click）、4x OS 通帶平坦、效能。
**不測絕對 dB**（那個要靠工具 A 的人耳）。

### C. 在 App 裡即時試

開 App →「開始混音」→ 匯入人聲 →「開始混音」→ 右上「去齒音」分頁 → 播放。
看「衰減」錶是不是只在「ㄙ」聲跳、母音/長音不動。

**搭配開發者視窗的 De-Esser 檢視**：設定頁最下面勾「開發者模式」→ 常駐視窗按
「只看 De-Esser」。這個模式每 250ms 刷新，直接顯示：
- 目前參數（enabled／amount／mode，讀面板旋鈕）
- **即時偵測**：`emphasis_db`（block 內 peak）、齒音側鏈絕對電平（含「低於門檻不
  觸發」標示）、目前衰減量、輸出電平 —— 播放中即時跳
- 目前 amount 推導出的 `threshold_db`／`slope`
- 這個 amount 下的映射參考（emphasis −35／−13／−8／−3 → 幾 dB）
- `ui/effects.py` 現行的偵測係數與時間常數（不用翻原始碼）

判斷「有沒有真的抓到齒音」看即時偵測的 `emphasis_db`：母音長音應該是很負的數
（−25~−45），「ㄙ/ㄕ」瞬間會跳到 −3~−15。

---

## 2. 參數總表（全部在 `ui/effects.py`）

### 2a. 對外參數（`DeEsserParams`，`ui/effects.py:447`）—— 不要改結構

| 欄位 | 型別 | 預設 | 說明 |
|---|---|---|---|
| `enabled` | bool | `True` | 旁通開關。`False` = 訊號 bit-transparent 原樣通過 |
| `amount` | float | `0.5` | 「去齒強度」，**0.0~1.0**（UI 顯示 `round(amount*100)` = 0~100）。**不是 threshold、不是固定 dB** |
| `mode` | str | `"wide"` | `"split"`=分離頻段（只降 5kHz 以上）／`"wide"`=寬頻（整體人聲一起降，預設；UI 上寬頻排在分離頻段前面） |

> **API 契約**：`amount` 必須維持 0.0~1.0 float。UI（`_DeEssKnob`）、存檔（之後補）都靠這個格式。

### 2b. 偵測 / 映射係數（`ui/effects.py:436-444` 常數 + `_deess_target_reduction_db()` `:466`）

| 常數 / 係數 | 現值 | 作用 | 想調時往哪個方向 |
|---|---|---|---|
| `_DEESS_SC_BAND_HZ` | `(4500, 12000)` Hz | 偵測側鏈帶通（butter 4階）。決定「什麼算齒音能量」 | 只抓到高頻嘶聲、漏掉較低的「ㄕ」→ 下限往下（4000/3800）。誤抓到 cymbal/空氣感 → 下限往上（5000） |
| `threshold_db`（在 `_deess_target_reduction_db` 內） | `-9.0 - 7.0*amount`<br>(amount 0.5 → **-12.5dB**，1 → -16)（2026-11-03；以前 `-10 - 12*amount`） | 相對電平門檻。emphasis 高於它才開始壓 | 整體太容易觸發（連普通字都壓）→ 常數項往下（-12、-14）。齒音漏抓 → 常數項往上（-8）。100 時不要低於母音主體（範例人聲 p75 -18.4） |
| `slope`（同上） | `0.14 + 0.52*amount`<br>(amount 0.5 → **0.40**，1 → 0.66)（2026-11-03；以前 `0.32 + 0.30*amount`） | 門檻以上每 1dB 超出量 → 幾 dB 衰減 | 50% 還是壓太多 → 兩個係數都調小。壓不夠狠 → 調大 |
| `_DEESS_MAX_REDUCTION_DB` | `10.0` | 目標衰減天花板（不是固定值，是上限） | 使用者要「最多 -6」→ 設 6~7 |
| `_DEESS_SC_ABS_FLOOR_DB` | `-52.0` dB | 齒音側鏈本身低於此電平不觸發（純氣音/底噪不壓） | 安靜段落的輕微齒音沒被抓 → 往下（-56）。會咬到氣音/換氣 → 往上（-48） |

**映射公式全貌**（`_deess_target_reduction_db(emphasis_db, sc_level_db, amount)`）：
```
if sc_level_db < _DEESS_SC_ABS_FLOOR_DB:  return 0
threshold_db = -9 - 7*amount
slope        = 0.14 + 0.52*amount
over = emphasis_db - threshold_db
return 0 if over <= 0 else min(_DEESS_MAX_REDUCTION_DB, over * slope)
```
參考（amount=0.5）：母音 emphasis≈-35 → 0dB｜一般 s emphasis≈-13 → 0dB｜偏刺耳 s≈-8 → 1.8dB｜很刺耳 sss≈-3 → 3.8dB（範例人聲齒音中位數 -2.4 → 4.0dB）
（2026-08-27 的舊公式 `-10 - 12*amount`／`0.32 + 0.30*amount`：50 時範例人聲齒音壓 6.4dB，使用者覺得太多。）

### 2c. 時間常數（`ui/effects.py:439-441`）

| 常數 | 現值 | 作用 | 想調時 |
|---|---|---|---|
| `_DEESS_ATTACK_MS` | `0.5` | 偵測到齒音 → 衰減拉起來的速度 | 齒音「刺」的頭段沒壓到 → 更快（0.3）。壓下去太生硬/有 click 感 → 慢一點（1.0） |
| `_DEESS_RELEASE_MS` | `55.0` | 齒音結束 → 衰減放掉的速度 | 「s」尾巴被吃太久、後面的字悶掉 → 更快（35）。衰減放太快抖動/chatter → 更慢（80） |
| `_DEESS_ENV_MS` | `2.5` | 側鏈 RMS 包絡時間常數（偵測用的平滑窗） | 偵測抖 / 誤觸短暫瞬態 → 更長（4~5）。反應遲鈍、短齒音漏掉 → 更短（1.5） |

### 2d. 衰減套用相關（通常不用動）

| 常數 | 現值 | 作用 |
|---|---|---|
| `_DEESS_SPLIT_CROSSOVER_HZ` | `5000` Hz | 分離頻段模式：LR4 crossover，只削減這個頻率以上。男聲齒音偏低可考慮 4500 |
| `_DEESS_OVERSAMPLE` | `4` | 4x 升取樣後才套用時變增益（避免時變乘法的邊帶 alias）。不要改 |
| `_DEESS_LEVEL_FLOOR_DB` | `-90` | 「音量」meter 的地板值（純顯示用） |

---

## 3. 演算法流程（`DeEsser.process()`，`ui/effects.py:563`）

```
輸入 block (frames, 2ch)  ── 只從 playback_engine 呼叫，每個 block 只處理一次
   │
   ├─ enabled=False？ → 量輸出電平、回傳原 block（bit-transparent），結束
   │
   ├─ 1. 偵測（base rate、逐 sample、向量化）
   │     mono = 兩聲道平均
   │     sc   = 側鏈帶通(_DEESS_SC_BAND_HZ) 濾 mono          [sosfilt, zi 跨 block]
   │     sc_sq   = 一階遞迴 RMS(sc²)   → sc_db   = 10·log10  [lfilter, zi 跨 block]
   │     full_sq = 一階遞迴 RMS(mono²) → full_db = 10·log10  [lfilter, zi 跨 block]
   │     emphasis_db = sc_db - full_db          ← 關鍵：只反映頻譜形狀
   │
   ├─ 2. 目標衰減 + attack/release（逐 sample Python 迴圈，比照 Compressor1176）
   │     for 每個 sample:
   │         tgt = _deess_target_reduction_db(emphasis_db[i], sc_db[i], amount)
   │         env = (attack 或 release 係數) 平滑到 tgt
   │     gain_db = env（逐 sample）；_last_reduction_db = gain_db.max()
   │     gain_lin = 10^(-gain_db/20)      （<= 1）
   │
   └─ 3. 4x oversample 套用增益
         up = zero-stuff ×4 → 抗鏡像 LP(butter 8階)          [zi 跨 block]
         gain_os = gain_lin 每點複製 4 次
         wide:  y_os = up * gain_os
         split: low = LR4-LP(up), high = LR4-HP(up)           [各自 zi]
                y_os = low + gain_os * high      （只壓高頻，gain=1 時 = allpass(up)）
         y_os → 抗混疊 LP(butter 8階) → 抽取 ×1/4              [zi 跨 block]
         量輸出峰值 → _last_output_level_db
         回傳 y (float32)
```

**訊號鏈位置**：`playback_engine._mix_block()` 裡是
`EQ → 1176壓縮 → 去齒音 → 修飾EQ → LA-2A → 音量推桿`（去齒音接在壓縮器之後、
修飾EQ 之前；修飾EQ 是流程5、LA-2A 是流程6，都在去齒音下游）。

**meter 資料**：`_last_reduction_db`（衰減錶）/ `_last_output_level_db`（音量錶），
由 `PlaybackEngine.get_deesser_reduction_db("vocal")` / `get_deesser_output_level_db("vocal")`
給 UI 每 60ms 輪詢一次（`Step2Workspace._on_poll()`），**非 mock**。

---

## 4. 調參 playbook（症狀 → 調哪個）

| 使用者聽到 / 回報 | 先調 |
|---|---|
| 「還是在壓大聲的段落，不是齒音」 | 偵測邏輯有問題 —— 檢查 `_DEESS_SC_BAND_HZ` 是否涵蓋該人聲的齒音、看開發者視窗「只看 De-Esser」的即時 `emphasis_db`（母音是不是真的很負、齒音才跳高）。理論上新的相對電平法不該有這問題 |
| 「50% 壓太多」 | `threshold_db` 常數項往下（-12 / -14）或 `slope` 兩係數縮小 |
| 「50% 幾乎沒作用」 | `threshold_db` 常數項往上（-8）、`slope` 調大、或 `_DEESS_SC_ABS_FLOOR_DB` 往下 |
| 「人聲變鈍 / 大舌頭 / ㄙ 變 ㄈ」 | 壓過頭了：降 `_DEESS_MAX_REDUCTION_DB`、`slope` 調小；或 split 模式的 `_DEESS_SPLIT_CROSSOVER_HZ` 往上（少動一點低頻） |
| 「s 的頭沒壓到、還是刺」 | `_DEESS_ATTACK_MS` 更快（0.3）、`_DEESS_ENV_MS` 更短 |
| 「s 後面的字悶掉」 | `_DEESS_RELEASE_MS` 更快（35~40） |
| 「衰減錶抖 / 咬字忽大忽小（pumping）」 | `_DEESS_RELEASE_MS` 更慢、`_DEESS_ENV_MS` 更長 |
| 「男聲/低沉的聲音沒抓到齒音」 | `_DEESS_SC_BAND_HZ` 下限往下（3800~4000）、`_DEESS_SPLIT_CROSSOVER_HZ` → 4500 |
| 「寬頻模式有明顯 pumping」 | 那是寬頻的本質；引導使用者用分離頻段，或寬頻的 release 另外調慢 |
| 「有 click / 爆音」 | 檢查有沒有哪個濾波器忘了留 `zi`；跑 `tools/deesser_dsp_test.py` 的 blocksize 一致性測試 |

**每次改完係數**：跑 `tools/deesser_dsp_test.py` 確認關係性沒壞 → 跑 `tools/deesser_render.py` 產新版本 → 使用者盲聽 → 再調。

---

## 5. 邊界 —— 不要動的東西

- **不要改 UI**（`_DeEssKnob`/`_DeEssModeSelector`/`_DeEssMeter`/`_DeEsserPanel`，`ui/pages/mix_workspace.py:1446+`），除非 DSP 真的需要新的資料介面。
- **不要動其他效果器**（`SurgicalEQ`、`Compressor1176`）。
- **不要改 `amount` 的 0.0~1.0 格式**、不要把它變成 threshold 或 dB 旋鈕（規格明訂、UI 綁死這個）。
- **不要新增** Male/Female、Frequency、Q、Attack/Release、Threshold、Oversampling 的 UI 控制（規格明訂）。
- `_deess_target_reduction_db()` 是**純函式**（給測試單獨呼叫）—— 調邏輯時保持它 side-effect free。
- 每個濾波器的 `zi` 狀態一定要跨 block 延續（`_reset_state()` 裡列的那些），不然會 click。

---

## 6. 檔案地圖

| 檔案 | 內容 | 關鍵行 |
|---|---|---|
| `ui/effects.py` | `DeEsser` / `DeEsserParams` / `is_deesser_bypassed()` / `_deess_target_reduction_db()`。**調參幾乎只動這個檔**。診斷用：`process()` 每 block 記 `_last_emphasis_db` / `_last_sc_level_db`（peak），`emphasis_db()` / `sc_level_db()` getter，旁通時回哨兵 `DEESS_NA_DB` | 常數區｜映射 `_deess_target_reduction_db`｜`DeEsser.__init__`｜`process()` |
| `ui/playback_engine.py` | De-Esser 串進訊號鏈 + 對 UI 的 getter | `set_deesser_params`｜`get_deesser_reduction_db`｜`get_deesser_output_level_db`｜診斷用 `get_deesser_emphasis_db` / `get_deesser_sc_level_db`｜`_mix_block` 裡 |
| `ui/pages/mix_workspace.py` | De-Esser UI 元件 + `Step2Workspace` 接線（`_on_deesser_changed`、`_on_poll` 餵 meter） | 元件 `:1446+`｜`_DeEsserPanel`｜`_deesser_panel.current_params()` |
| `ui/pages/mix_page.py` | `_StageTabs`「去齒音」分頁（三方互斥） | `_StageTabs`｜`_STAGE_TAB_LABELS` |
| `ui/developer_window.py` + `MainWindow._collect_deesser_state()` | 開發者視窗「只看 De-Esser」檢視：即時參數／偵測／推導值／映射參考／現行係數，每 250ms 刷新 | `_render_deesser`｜`_collect_deesser_state` |
| `tools/deesser_render.py` | 離線 A/B 渲染 | — |
| `tools/deesser_dsp_test.py` | 合成訊號回歸 | — |

---

## 7. 驗收目標（調到什麼程度算完成）

- [ ] 真實人聲：「衰減」錶只在齒音跳，母音/長音不動
- [x] 50% 強度下典型齒音衰減約 **-4 dB**（2026-11-03 使用者改的目標；範例人聲中位數 4.1、最大 5.0），100% 最高 -10 dB
- [ ] 100% 強度明顯更狠但不破音、不變大舌頭
- [ ] 低強度（20~30%）是溫和修飾，不是關掉
- [ ] 男聲、女聲各至少一段驗過
- [ ] 分離頻段：低頻人聲不受影響、只有高頻嘶聲變小
- [ ] 沒有 click / pumping / 咬字忽大忽小
- [ ] `tools/deesser_dsp_test.py` 全過
- [ ] 把最終定案的係數值 + 用哪些音檔驗的，回寫進 `CLAUDE.md` 的 De-Esser 小節、把這份文件標「已定案」

---

## 8. 一句話背景

規格書 FR-6：「針對齒音頻段（約 5~9kHz）動態衰減」。這是流程 3（EQ→壓縮→**去齒音**→Reverb），
教學工具定位——面板刻意只給一顆「去齒強度」旋鈕（0~100，不是 dB），讓初學者不用懂 threshold。
剩下流程 4 = Reverb 還沒做。
