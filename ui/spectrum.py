"""
EQ 曲線圖上的即時頻譜（2026-10-28，V1.6.0）。不碰 Qt，方便獨立測試。

使用者要求「增加 EQ 可視的即時頻譜」，選了「只顯示處理後」：刪減EQ／修飾EQ 的曲線圖背後畫**經過這個 EQ 之後**
的人聲頻譜（在處理順序裡 EQ 的位置量，音量推桿之前），調頻段時看得到聲音哪裡變了。

資料流（跟所有錶同一套「已出聲」時間軸，見 `playback_engine` 模組說明）：

1. audio callback 執行緒：EQ 處理完的那段聲音（左右平均成 mono）寫進 `SpectrumTap` 的環狀緩衝，`count`＝累計
   寫了幾個樣本；這個 block 寫完時的 `count` 記進錶數值（`METER_SPECTRUM`）。
2. UI 執行緒（`Step2Workspace._on_meter_tick`，16ms）：`drain_audible_meters()` 拿到「現在聽到的那個 block」的
   `count`，往回讀 FFT 長度的樣本 → `SpectrumAnalyzer.analyze()` → `SpectrumBallistics` 平滑 → 曲線圖重畫。
   所以頻譜跟耳朵聽到的同步，不會早一個輸出延遲。

環狀緩衝不上鎖也安全：UI 讀的是**已經出聲**的那段（寫完至少一個輸出延遲了），寫入端正在寫的是最新的那段，
緩衝夠大（`SPECTRUM_HISTORY_SEC`）就碰不到；UI 卡太久、要的資料已經被蓋掉時 `read()` 回 None（這一格不更新）。

分析：Hann 窗 FFT（~93ms，`spectrum_fft_size()`）→ 20Hz~20kHz 每 1/24 八度一個點，每個點是附近 FFT 格子功率的加權平均
（對數頻率上左右對稱的三角形，左右各到 ±1/3 八度；權重再乘 1/f，見 `SpectrumAnalyzer`）→ dB（滿刻度正弦剛好落在一格上
＝0dB）＋斜率補償：以 1kHz 為中心每八度 +4.5dB（跟 FabFilter Pro-Q 預設一樣；人聲的能量集中在低中頻，不補的話 5k 以上
幾乎看不到）。低頻 FFT 格子比三角形還稀（範圍裡不到 2 格）時改成直接內插。

**平均的權重要乘 1/f**：一開始用「±1/12 八度內的平均功率」（方框），寬度跟頻率成正比 → 一根正弦在每個包含它的點上
都是「能量 ÷ 格子數」，越低頻的點格子越少、值越高 → 窄的峰（共鳴、泛音）整個往左偏，3kHz 畫在 2.88kHz（差半音，
學員照著頻譜找共鳴會放錯位置）。三角形在對數頻率上對稱、每格再乘 1/f（＝在對數頻率軸上積分）→ 峰值位置正確，
寬頻訊號（白雜訊）的值不變。
"""

from __future__ import annotations

import math

import numpy as np

SPECTRUM_FREQ_RANGE_HZ = (20.0, 20000.0)
SPECTRUM_POINTS_PER_OCTAVE = 24       # 顯示點的密度（10 個八度 → 240 點，跟 EQ 曲線的 240 點差不多）
# 平滑的寬度（三角形左右各到 ±這麼多八度）。2026-11-30 1/6 → 1/3（使用者：「降低 EQ 頻譜圖的銳利度，不要看起來斷斷續續」）：
# ±1/6 時人聲的每個泛音各自一根尖峰、中間凹下去，整條線一根一根的；範例人聲唱歌時相鄰點的起伏（二次差分）平均
# 1.19 → 0.47 dB，整體形狀（哪一段多、哪一段少）照樣看得出來。峰值位置照樣準（三角形對稱）。
SPECTRUM_SMOOTH_OCTAVES = 1.0 / 3.0
SPECTRUM_FFT_SEC = 0.093              # FFT 長度（秒）：44.1k／48k＝4096 點，頻率解析度 ~11Hz
SPECTRUM_TILT_DB_PER_OCT = 4.5        # 斜率補償（Pro-Q 預設值）
SPECTRUM_TILT_PIVOT_HZ = 1000.0
SPECTRUM_HISTORY_SEC = 1.0            # 環狀緩衝保留多久：涵蓋輸出延遲（最多 0.3 秒）＋UI 偶爾卡一下＋FFT 長度

# 顯示範圍（曲線圖整個高度，跟 EQ 的 ±12dB 增益軸無關）。用範例人聲（峰值 -1dBFS）校準：唱歌時各點最高
# ~-22（上面留給 EQ 提升）、大部分在 -40~-70、12k 以上 -60~-85；底部以下不畫。
# 2026-10-30 底部 -84 → -96（使用者：「EQ 低頻的頻譜好少，比 Pro-Q 3 差好多」）：範例人聲 125~300Hz 長期平均其實比
# 1kHz 大 9~10dB，但斜率補償在 125Hz 拉低 13.5dB，那裡的中位數 -86~-98 → 一半以上的時間在底部以下、整段沒畫。
SPECTRUM_TOP_DB = -12.0
SPECTRUM_BOTTOM_DB = -96.0

# 彈道：上升要快（不然子音、齒音一閃就過看不到），下降依實際經過時間每秒降幾 dB，畫面才不會一直抖。
# 2026-10-30 36 → 20 dB/s（同上）：句子、字之間低頻很快掉光，看起來低頻很少（125Hz 看得到的時間 36% → 54%（12dB/s 時））。
# 2026-11-30 上升 20 → 50ms（同上「不要斷斷續續」）：最兇的那幾格（第 99.5 百分位）一格跳 6.2 → 4.4 dB；0.1 秒照樣追上 86%。
SPECTRUM_ATTACK_SEC = 0.05
SPECTRUM_FALL_DB_PER_S = 20.0
# 暫停／播完／出錯停下來：頻譜在這段時間內平滑地降到底部再消失（2026-11-30 使用者：「人聲如果暫停，不要讓圖直接
# 消失，而是緩慢的在 0.5 秒落下」；以前跟錶一樣立刻清掉）。面板收合照樣立刻清掉（看不到了）。
SPECTRUM_RELEASE_SEC = 0.5


def _next_pow2(n: int) -> int:
    return 1 << max(0, int(n) - 1).bit_length()


def spectrum_fft_size(sample_rate: int) -> int:
    """取樣率對應的 FFT 長度：最接近 `SPECTRUM_FFT_SEC` 的 2 的冪（44.1k／48k＝4096、96k＝8192、192k＝16384）。"""
    return 1 << max(10, round(math.log2(sample_rate * SPECTRUM_FFT_SEC)))


def spectrum_freqs() -> np.ndarray:
    """顯示點的頻率（Hz，對數等距）。"""
    lo, hi = SPECTRUM_FREQ_RANGE_HZ
    count = int(round(math.log2(hi / lo) * SPECTRUM_POINTS_PER_OCTAVE)) + 1
    return np.geomspace(lo, hi, count)


class SpectrumTap:
    """處理鏈中間的「分接頭」：audio callback 執行緒 `write()`，UI 執行緒 `read()`（見模組說明）。"""

    def __init__(self, sample_rate: int) -> None:
        self.capacity = _next_pow2(int(sample_rate * SPECTRUM_HISTORY_SEC) + spectrum_fft_size(sample_rate))
        self._buf = np.zeros(self.capacity, dtype=np.float32)
        self._max_block = 0
        self.count = 0  # 累計寫了幾個樣本（只會增加）

    def write(self, block: np.ndarray) -> None:
        """audio callback 執行緒：寫進一段（(n, 聲道) 或 (n,)），多聲道先平均成 mono。資料寫完才更新 `count`。"""
        n = int(block.shape[0])
        if n == 0:
            return
        mono = block.mean(axis=1) if block.ndim == 2 else block
        cap = self.capacity
        if n > cap:
            mono = mono[-cap:]
        if n > self._max_block:
            self._max_block = n
        start = self.count % cap
        first = min(mono.shape[0], cap - start)
        self._buf[start:start + first] = mono[:first]
        if first < mono.shape[0]:
            self._buf[:mono.shape[0] - first] = mono[first:]
        self.count = self.count + n

    def read(self, end: int, length: int) -> np.ndarray | None:
        """UI 執行緒：累計第 `end` 個樣本之前的 `length` 個（還沒寫過的部分是 0）。那段已經被蓋掉（或可能正在被
        寫入）時回 None。"""
        start = end - length
        if end > self.count or start < self.count + self._max_block - self.capacity:
            return None
        return np.take(self._buf, np.arange(start, end), mode="wrap")

    def clear(self) -> None:
        """清掉舊的聲音（播放開始／停止時，沒有 callback 在寫）。`count` 照樣只增不減。"""
        self._buf.fill(0.0)


class SpectrumAnalyzer:
    """一段樣本 → 每個顯示點的 dB（含斜率補償）。只跟取樣率有關的東西（窗、每個點用哪些 FFT 格子、權重）都在建構時
    算好，`analyze()` 只剩 FFT＋一次加權加總（4096 點 ~0.1ms）。"""

    def __init__(self, sample_rate: int) -> None:
        self.sample_rate = sample_rate
        n = spectrum_fft_size(sample_rate)
        self.fft_size = n
        self.freqs = spectrum_freqs()
        self._window = np.hanning(n)
        self._scale = (2.0 / self._window.sum()) ** 2  # 滿刻度正弦剛好在一格上 → 功率 1（0dB）
        df = sample_rate / n
        top_bin = n // 2
        reach = 2.0 ** SPECTRUM_SMOOTH_OCTAVES
        index, weight, starts = [], [], []
        interp = np.zeros(self.freqs.shape[0], dtype=bool)
        offset = 0
        for i, fc in enumerate(self.freqs):
            ks = np.arange(max(1, math.ceil(fc / reach / df)), min(top_bin, math.floor(fc * reach / df)) + 1)  # 跳過 DC
            if ks.shape[0] >= 2:
                w = (1.0 - np.abs(np.log2(ks * df / fc)) / SPECTRUM_SMOOTH_OCTAVES) / (ks * df)
                w /= w.sum()
            else:  # 低頻格子太稀（或超過奈奎斯特）：內插（佔一個權重 0 的位置，`reduceat` 每段都要有東西）
                ks, w = np.array([1]), np.zeros(1)
                interp[i] = True
            starts.append(offset)
            offset += ks.shape[0]
            index.append(ks)
            weight.append(w)
        self._index = np.concatenate(index)
        self._weight = np.concatenate(weight)
        self._starts = np.array(starts, dtype=np.intp)
        self._interp = interp
        self._pos = self.freqs[interp] / df
        self._tilt = SPECTRUM_TILT_DB_PER_OCT * np.log2(self.freqs / SPECTRUM_TILT_PIVOT_HZ)
        self._valid = self.freqs < 0.5 * sample_rate * 0.995  # 奈奎斯特以上沒有東西

    def analyze(self, samples: np.ndarray) -> np.ndarray:
        n = self.fft_size
        x = np.asarray(samples, dtype=np.float64)[-n:]
        if x.shape[0] < n:
            x = np.concatenate((np.zeros(n - x.shape[0]), x))
        power = np.abs(np.fft.rfft(x * self._window)) ** 2 * self._scale
        smoothed = np.add.reduceat(power[self._index] * self._weight, self._starts)
        smoothed[self._interp] = np.interp(self._pos, np.arange(power.shape[0]), power)
        db = 10.0 * np.log10(smoothed + 1e-20) + self._tilt
        db[~self._valid] = SPECTRUM_BOTTOM_DB - 1.0
        return db


class SpectrumBallistics:
    """頻譜的彈道（每個點各自）：比目前高 → 很快追上去（`SPECTRUM_ATTACK_SEC`）；比目前低 → 依經過時間往下降
    （`SPECTRUM_FALL_DB_PER_S`）。沒有新資料（`step(None, dt)`）就一直降，全部降到底以下 → `values` 變 None
    （曲線圖不畫、也不用再重畫）。

    暫停：`start_release()` 之後改用 `step_release(dt)`——每個點從暫停那一刻的高度，在 `SPECTRUM_RELEASE_SEC` 內
    平滑地（smoothstep：起步、落地都慢）降到底部以下，時間到 `values` 變 None。中途又有新資料（`step()`，繼續播放）
    就接著現在的高度照一般彈道走。"""

    def __init__(self) -> None:
        self.values: np.ndarray | None = None
        self._release_from: np.ndarray | None = None
        self._release_elapsed = 0.0

    def start_release(self) -> bool:
        """開始落下；現在沒在畫（`values` 是 None）就回 False。"""
        if self.values is None:
            self._release_from = None
            return False
        self._release_from = self.values.copy()
        self._release_elapsed = 0.0
        return True

    def releasing(self) -> bool:
        return self._release_from is not None

    def step_release(self, dt: float) -> np.ndarray | None:
        start = self._release_from
        if start is None:
            return self.values
        self._release_elapsed += max(0.0, dt)
        p = self._release_elapsed / SPECTRUM_RELEASE_SEC
        if p >= 1.0:
            self.reset()
            return None
        ease = p * p * (3.0 - 2.0 * p)
        floor = np.minimum(start, SPECTRUM_BOTTOM_DB - 1.0)  # 本來就在底部以下的點不動
        self.values = start + (floor - start) * ease
        return self.values

    def step(self, new_db: np.ndarray | None, dt: float) -> np.ndarray | None:
        self._release_from = None
        values = self.values
        fall = SPECTRUM_FALL_DB_PER_S * dt
        if new_db is None:
            if values is None:
                return None
            values = values - fall
        elif values is None:
            values = np.array(new_db, dtype=np.float64)
        else:
            attack = 1.0 - math.exp(-dt / SPECTRUM_ATTACK_SEC) if dt > 0 else 1.0
            rising = new_db > values
            values = np.where(rising, values + (new_db - values) * attack, np.maximum(new_db, values - fall))
        if not np.any(values > SPECTRUM_BOTTOM_DB):
            values = None
        self.values = values
        return values

    def reset(self) -> None:
        self.values = None
        self._release_from = None
        self._release_elapsed = 0.0
