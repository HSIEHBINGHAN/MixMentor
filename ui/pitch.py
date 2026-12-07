"""人聲音高（f0）偵測＋低頻飽和的「學習」（2026-11-04，飽和插件的 LOW 旋鈕，規格見使用者給的 SPEC.md）。不碰 Qt。
2026-11-10 使用者決定面板上不給 LOW 細部調整的選項，App 目前沒有呼叫學習／即時追蹤（LOW 用固定頻段）；
這裡的功能和 `tools/pitch_test.py` 留著，之後要開放時接 UI 就好。

- **YIN＋pYIN 的有聲機率**（使用者選「自己實作」，不另外裝套件）：
  - 差分函數 d(τ) 用 FFT 算（一次一批音框），累積平均正規化 d'(τ)；
  - pYIN 的做法：門檻不是固定一個，而是一個 Beta 分佈（平均 0.15）。每個門檻選「第一個低於門檻的谷」，
    各個谷分到的機率＝落在它那段的門檻機率；**有聲機率**＝所有谷分到的機率加總，f0＝機率最大的那個谷（拋物線內插）。
    沒有做 pYIN 後半段的 HMM（Viterbi 平滑）：學習只取中位數、即時追蹤另外有平滑＋遲滯，用不到。
- `learn_band()`：整軌人聲 → 有聲、信心夠、不是靜音的音框的 f0 中位數 → 頻段
  `Band Low = clamp(f0_med, 80, 600)`、`Band High = Band Low × 2.5`；同時記近講效應的參考比例（見下）。
- `F0Tracker`：即時追蹤模式用。每個 block 對最近一個音框跑一次 YIN，**平滑**（對數頻率一階、300 ms）、
  **遲滯**（跟目前的目標差超過半音才更新）、**無聲段保持**上一個值。
- 近講效應：`band_energy_ratio_db()`＝100–250 Hz 能量 / 1–3 kHz 能量（dB）。學習時記中位數當參考，
  播放時 `ProximityMeter` 持續量，差多少就用動態 low shelf 修正（`effects.Saturator`）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy.signal import butter, sosfilt
from scipy.special import betainc

F0_MIN_HZ = 60.0
F0_MAX_HZ = 800.0
FRAME_SEC = 0.046            # 音框長度（44.1 kHz 時 2028 點）：要涵蓋 60 Hz 的週期兩次以上
HOP_SEC = 0.0116             # 學習時的音框間隔（≈ 512 點）
# pYIN 的門檻分佈 Beta(2, 11.33)（平均 0.15，pYIN 論文的三種之一）。平均 0.1（Beta(2, 18)）太嚴：雜訊只比人聲小
# 10dB 時只有 3～4 成的音框算有聲；0.15 時全部算，白雜訊、換氣聲照樣 0％。
_PRIOR_A, _PRIOR_B = 2.0, 11.33
VOICED_PROB = 0.5            # 有聲機率至少這麼多才算「信心夠」
SILENCE_DB = -50.0           # 音框 RMS 低於這個當靜音，不算
BAND_LOW_RANGE_HZ = (80.0, 600.0)
BAND_RATIO = 2.5             # Band High = Band Low × 2.5
BAND_HIGH_MAX_HZ = 2000.0
PROX_LOW_HZ = (100.0, 250.0)
PROX_HIGH_HZ = (1000.0, 3000.0)
TRACK_SMOOTH_SEC = 0.3       # 即時追蹤：頻率平滑（規格 200–500 ms）
TRACK_HYSTERESIS_ST = 0.5    # 即時追蹤：差超過半音才更新


def frame_length(sample_rate: int) -> int:
    return int(round(FRAME_SEC * sample_rate))


def band_for_f0(f0_hz: float) -> tuple[float, float]:
    """f0 → (Band Low, Band High)。"""
    lo = min(max(float(f0_hz), BAND_LOW_RANGE_HZ[0]), BAND_LOW_RANGE_HZ[1])
    return lo, min(lo * BAND_RATIO, BAND_HIGH_MAX_HZ)


# ── YIN／pYIN ─────────────────────────────────────────

def _cmnd(frames: np.ndarray, tau_max: int) -> np.ndarray:
    """一批音框（F × W）的累積平均正規化差分函數 d'(τ)，τ = 0..tau_max。"""
    n_frames, width = frames.shape
    length = width - tau_max  # 積分長度
    n_fft = 1 << int(math.ceil(math.log2(width + length)))
    seg0 = frames[:, :length]
    spec_frame = np.fft.rfft(frames, n_fft, axis=1)
    spec_seg = np.fft.rfft(seg0, n_fft, axis=1)
    corr = np.fft.irfft(np.conj(spec_seg) * spec_frame, n_fft, axis=1)[:, :tau_max + 1]  # r(τ)
    sq = np.concatenate([np.zeros((n_frames, 1)), np.cumsum(frames * frames, axis=1)], axis=1)
    e0 = sq[:, length][:, None]
    taus = np.arange(tau_max + 1)
    e_tau = sq[:, taus + length] - sq[:, taus]  # Σ x_{j+τ}²，j < length
    d = np.maximum(e0 + e_tau - 2.0 * corr, 0.0)
    out = np.ones_like(d)
    cum = np.cumsum(d[:, 1:], axis=1)
    out[:, 1:] = d[:, 1:] * taus[1:] / np.maximum(cum, 1e-12)
    return out


def _beta_cdf(x):
    return betainc(_PRIOR_A, _PRIOR_B, np.clip(x, 0.0, 1.0))


def _pyin_frame(dp: np.ndarray, tau_min: int) -> tuple[int, float, float]:
    """一個音框的 d' → (τ 的整數部分, 拋物線內插後的 τ, 有聲機率)。沒有候選就是 (0, 0, 0)。"""
    seg = dp[tau_min:]
    if seg.size < 3:
        return 0, 0.0, 0.0
    mid = seg[1:-1]
    is_min = (mid < seg[:-2]) & (mid <= seg[2:]) & (mid < 1.0)
    idx = np.nonzero(is_min)[0] + 1
    if idx.size == 0:
        return 0, 0.0, 0.0
    values = seg[idx]
    upper = np.minimum(np.concatenate([[1.0], np.minimum.accumulate(values)[:-1]]), 1.0)
    probs = np.where(values < upper, _beta_cdf(upper) - _beta_cdf(values), 0.0)
    total = float(probs.sum())
    if total <= 0.0:
        return 0, 0.0, 0.0
    k = int(np.argmax(probs))
    tau = int(idx[k]) + tau_min
    # 拋物線內插（谷底的位置）
    if 1 <= tau < dp.size - 1:
        a, b, c = dp[tau - 1], dp[tau], dp[tau + 1]
        denom = a - 2.0 * b + c
        shift = 0.5 * (a - c) / denom if abs(denom) > 1e-12 else 0.0
        fine = tau + max(-1.0, min(1.0, shift))
    else:
        fine = float(tau)
    return tau, fine, min(total, 1.0)


def _tau_range(sample_rate: int, fmin: float, fmax: float) -> tuple[int, int]:
    return max(2, int(sample_rate / fmax)), int(math.ceil(sample_rate / fmin)) + 1


def pyin_frames(frames: np.ndarray, sample_rate: int, fmin: float = F0_MIN_HZ,
                fmax: float = F0_MAX_HZ) -> tuple[np.ndarray, np.ndarray]:
    """一批音框（F × W，W 要比 sr/fmin 長很多）→ (f0 Hz, 有聲機率)，沒偵測到的 f0 是 0。"""
    frames = np.asarray(frames, dtype=np.float64)
    tau_min, tau_max = _tau_range(sample_rate, fmin, fmax)
    tau_max = min(tau_max, frames.shape[1] // 2)
    dp = _cmnd(frames, tau_max)
    f0 = np.zeros(frames.shape[0])
    prob = np.zeros(frames.shape[0])
    for i in range(frames.shape[0]):
        _tau, fine, p = _pyin_frame(dp[i], tau_min)
        if fine > 0.0:
            f0[i] = sample_rate / fine
            prob[i] = p
    return f0, prob


def track_f0(x: np.ndarray, sample_rate: int, hop: int | None = None,
             batch: int = 256) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """整段單聲道訊號 → 每個音框的 (f0 Hz, 有聲機率, RMS dBFS)。"""
    x = np.asarray(x, dtype=np.float64).ravel()
    width = frame_length(sample_rate)
    hop = hop or max(1, int(round(HOP_SEC * sample_rate)))
    if x.size < width:
        return np.zeros(0), np.zeros(0), np.zeros(0)
    starts = np.arange(0, x.size - width + 1, hop)
    f0 = np.zeros(starts.size)
    prob = np.zeros(starts.size)
    rms = np.zeros(starts.size)
    for b0 in range(0, starts.size, batch):
        st = starts[b0:b0 + batch]
        frames = np.stack([x[s:s + width] for s in st])
        rms[b0:b0 + st.size] = 10.0 * np.log10(np.mean(frames * frames, axis=1) + 1e-20)
        f0[b0:b0 + st.size], prob[b0:b0 + st.size] = pyin_frames(frames, sample_rate)
    return f0, prob, rms


def voiced_mask(f0: np.ndarray, prob: np.ndarray, rms_db: np.ndarray) -> np.ndarray:
    """有聲、信心夠、不是靜音的音框。"""
    return (f0 > 0.0) & (prob >= VOICED_PROB) & (rms_db > SILENCE_DB)


# ── 近講效應的比例 ─────────────────────────────────────

def _band_sos(band: tuple[float, float], sample_rate: int) -> np.ndarray:
    return butter(2, band, btype="bandpass", fs=sample_rate, output="sos")


def band_energy_ratio_db(x: np.ndarray, sample_rate: int, hop: int | None = None) -> np.ndarray:
    """每個音框（跟 `track_f0()` 對齊）的 100–250 Hz 能量 / 1–3 kHz 能量（dB）。"""
    x = np.asarray(x, dtype=np.float64).ravel()
    width = frame_length(sample_rate)
    hop = hop or max(1, int(round(HOP_SEC * sample_rate)))
    if x.size < width:
        return np.zeros(0)
    low = sosfilt(_band_sos(PROX_LOW_HZ, sample_rate), x)
    high = sosfilt(_band_sos(PROX_HIGH_HZ, sample_rate), x)
    starts = np.arange(0, x.size - width + 1, hop)
    cl = np.concatenate([[0.0], np.cumsum(low * low)])
    ch = np.concatenate([[0.0], np.cumsum(high * high)])
    pl = (cl[starts + width] - cl[starts]) / width
    ph = (ch[starts + width] - ch[starts]) / width
    return 10.0 * np.log10((pl + 1e-20) / (ph + 1e-20))


class ProximityMeter:
    """播放時持續量 100–250 Hz / 1–3 kHz 的比例（dB），一階平滑 `smooth_sec`。靜音的 block 不更新（保持）。
    在 audio callback 執行緒用（濾波器狀態跨 block）。"""

    def __init__(self, sample_rate: int, smooth_sec: float = 0.3) -> None:
        self.sample_rate = sample_rate
        self._low = _band_sos(PROX_LOW_HZ, sample_rate)
        self._high = _band_sos(PROX_HIGH_HZ, sample_rate)
        self._smooth_sec = smooth_sec
        self.reset()

    def reset(self) -> None:
        self._zl = np.zeros((self._low.shape[0], 2))
        self._zh = np.zeros((self._high.shape[0], 2))
        self._pl: float | None = None
        self._ph: float | None = None

    def update(self, mono: np.ndarray) -> float | None:
        """送進一個 block（單聲道），回傳目前的比例（dB；還沒量到過是 None）。"""
        if mono.size == 0:
            return self.ratio_db()
        low, self._zl = sosfilt(self._low, mono, zi=self._zl)
        high, self._zh = sosfilt(self._high, mono, zi=self._zh)
        if 10.0 * math.log10(float(np.mean(mono * mono)) + 1e-20) > SILENCE_DB:
            pl, ph = float(np.mean(low * low)), float(np.mean(high * high))
            alpha = 1.0 - math.exp(-mono.size / (self._smooth_sec * self.sample_rate))
            self._pl = pl if self._pl is None else self._pl + alpha * (pl - self._pl)
            self._ph = ph if self._ph is None else self._ph + alpha * (ph - self._ph)
        return self.ratio_db()

    def ratio_db(self) -> float | None:
        if self._pl is None or self._ph is None:
            return None
        return 10.0 * math.log10((self._pl + 1e-20) / (self._ph + 1e-20))


# ── 學習 ──────────────────────────────────────────────

@dataclass
class LearnResult:
    f0_median: float           # Hz（0＝沒有有聲的音框）
    band_lo: float
    band_hi: float
    voiced_frames: int
    total_frames: int
    prox_ref_db: float         # 近講效應的參考比例（100–250 Hz / 1–3 kHz，dB，有聲音框的中位數）


def learn_band(x: np.ndarray, sample_rate: int) -> LearnResult:
    """整軌人聲（單聲道）→ f0 中位數、頻段、近講參考比例。有聲的音框太少（< 10）時 f0 是 0、頻段用預設。"""
    f0, prob, rms = track_f0(x, sample_rate)
    voiced = voiced_mask(f0, prob, rms)
    ratio = band_energy_ratio_db(x, sample_rate)
    n = min(ratio.size, voiced.size)
    if int(voiced.sum()) < 10:
        return LearnResult(0.0, 100.0, 300.0, int(voiced.sum()), int(f0.size), 0.0)
    f0_med = float(np.median(f0[voiced]))
    lo, hi = band_for_f0(f0_med)
    prox = float(np.median(ratio[:n][voiced[:n]])) if n else 0.0
    return LearnResult(f0_med, lo, hi, int(voiced.sum()), int(f0.size), prox)


# ── 即時追蹤 ──────────────────────────────────────────

class F0Tracker:
    """即時追蹤模式：每個 block 對最近一個音框跑一次 YIN，平滑＋遲滯＋無聲保持。audio callback 執行緒用。"""

    def __init__(self, sample_rate: int, initial_f0: float = 100.0) -> None:
        self.sample_rate = sample_rate
        self._width = frame_length(sample_rate)
        self._initial = float(initial_f0)
        self.reset()

    def reset(self, initial_f0: float | None = None) -> None:
        if initial_f0 is not None:
            self._initial = float(initial_f0)
        self._buf = np.zeros(self._width)
        self._filled = 0
        self._target = self._initial
        self._log_f0 = math.log2(self._initial)

    def update(self, mono: np.ndarray) -> float:
        """送進一個 block（單聲道），回傳平滑後的 f0（Hz）。"""
        n = mono.size
        if n == 0:
            return self.f0()
        if n >= self._width:
            self._buf[:] = mono[-self._width:]
        else:
            self._buf[:-n] = self._buf[n:]
            self._buf[-n:] = mono
        self._filled = min(self._width, self._filled + n)
        if self._filled >= self._width:
            rms_db = 10.0 * math.log10(float(np.mean(self._buf * self._buf)) + 1e-20)
            if rms_db > SILENCE_DB:
                f0, prob = pyin_frames(self._buf[None, :], self.sample_rate)
                if f0[0] > 0.0 and prob[0] >= VOICED_PROB:
                    if abs(12.0 * math.log2(f0[0] / self._target)) > TRACK_HYSTERESIS_ST:
                        self._target = float(f0[0])
        alpha = 1.0 - math.exp(-n / (TRACK_SMOOTH_SEC * self.sample_rate))
        self._log_f0 += alpha * (math.log2(self._target) - self._log_f0)
        return self.f0()

    def f0(self) -> float:
        return 2.0 ** self._log_f0

    def target(self) -> float:
        return self._target
