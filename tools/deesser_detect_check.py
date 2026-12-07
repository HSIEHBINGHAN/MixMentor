"""確認 De-Esser 的偵測器「有沒有真的抓到唇齒音」，而不是只抓到比較大聲的段落。

這是 De-Esser 聽感調參的**第一步**（見專案根目錄 DEESSER_TUNING.md §4）：在動任何
係數之前，先用真實人聲確認 `emphasis_db`（齒音頻段相對電平）這條偵測訊號的觸發點
真的落在「ㄙ／ㄕ／ㄘ／ㄗ／ㄈ」上。

作法：monkeypatch `ui.effects._deess_target_reduction_db`，把 `process()` 逐 sample
呼叫它時的 (emphasis_db, sc_level_db, 目標衰減) 全部側錄下來 —— 完全是外掛實際在做的
運算，不是另外重寫一份。再用一組**獨立**的 STFT 分析交叉驗證：

  * corr(衰減量, 全頻帶響度)  → 應該接近 0。高＝偵測器在跟音量走（使用者回報的問題）
  * corr(衰減量, 高頻能量占比) → 應該偏高。高＝偵測器在跟「頻譜形狀」走（想要的行為）

用法（在專案根目錄執行）：
    python tools/deesser_detect_check.py "路徑\到\乾人聲.wav"
    python tools/deesser_detect_check.py                 # 不給就抓 assets/examples/ 第一個
    python tools/deesser_detect_check.py --amount 0.5    # 用哪個「去齒強度」跑偵測（預設 0.5）

輸出到 <輸入檔同資料夾>/deesser_detect/：
    偵測分析.png          波形／頻譜圖／emphasis 曲線＋門檻／衰減量，觸發區塊四張圖對齊
    report.txt            全域統計＋相關係數＋逐個「偵測到的齒音事件」時間碼表
    A_偵測獨奏.wav        只留下偵測有觸發的片段（其餘 -24dB）—— 聽聽看是不是都是齒音
    B_殘量_齒音已移除.wav  反過來：把觸發片段壓掉 —— 聽聽看還有沒有漏抓的「ㄙ」
    C_側鏈訊號.wav        偵測側鏈帶通後的訊號 —— 偵測器實際「聽到」的東西
"""
import argparse
import sys
from pathlib import Path

try:  # 專案路徑含中文，Windows 主控台 cp1252 直接 print 會 UnicodeEncodeError
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

import numpy as np
import soundfile as sf
from scipy.signal import butter, sosfilt, stft

import ui.effects as fx
from ui.audio_io import load_audio
from ui.effects import (
    DeEsser, DeEsserParams,
    _DEESS_SC_BAND_HZ, _DEESS_SC_ABS_FLOOR_DB, _DEESS_MAX_REDUCTION_DB,
)

BLK = 512
EXAMPLES = _ROOT / "assets" / "examples"
GR_EVENT_DB = 0.5        # 逐 sample 衰減量高於此 → 算「偵測有觸發」
EVENT_MERGE_MS = 40.0    # 相鄰事件間隔小於此就併成一個
VOCAL_FLOOR_DB = -45.0   # 全頻帶低於此視為「沒在唱」，統計佔比時排除


def find_input() -> Path:
    for ext in ("*.wav", "*.mp3", "*.flac", "*.WAV", "*.MP3"):
        hits = sorted(EXAMPLES.glob(ext))
        if hits:
            return hits[0]
    raise SystemExit(f"沒給路徑，也在 {EXAMPLES} 找不到音檔。")


def db(x):
    return 20.0 * np.log10(np.maximum(np.abs(x), 1e-9))


def smooth_mask(mask: np.ndarray, sr: int, ms: float = 10.0) -> np.ndarray:
    """對 0/1 遮罩做短的移動平均，避免切換時 click。"""
    w = max(1, int(sr * ms / 1000.0))
    k = np.ones(w) / w
    return np.convolve(mask.astype(np.float64), k, mode="same")


def run_detector(samples: np.ndarray, sr: int, amount: float):
    """跑一次 De-Esser，側錄逐 sample 的 emphasis_db / sc_level_db / 目標衰減。
    回傳 (per-sample emphasis, sc_level, target_gr, 平滑後 gr, deessed 音檔)。"""
    emph_rec: list[float] = []
    scl_rec: list[float] = []
    tgt_rec: list[float] = []
    orig_fn = fx._deess_target_reduction_db

    def spy(emphasis_db, sc_level_db, amt):
        r = orig_fn(emphasis_db, sc_level_db, amt)
        emph_rec.append(emphasis_db)
        scl_rec.append(sc_level_db)
        tgt_rec.append(r)
        return r

    fx._deess_target_reduction_db = spy
    gr_blocks: list[float] = []
    try:
        de = DeEsser(sr, DeEsserParams(enabled=True, amount=amount, mode="split"))
        out = np.zeros_like(samples)
        n = samples.shape[0]
        for i in range(0, n, BLK):
            blk = samples[i:i + BLK]
            y = de.process(blk)
            out[i:i + blk.shape[0]] = y[:blk.shape[0]]
            gr_blocks.append((de.gain_reduction_db(), blk.shape[0]))
            if i % (BLK * 2000) == 0:
                print(f"    ...{100 * i / n:4.0f}%", end="\r")
    finally:
        fx._deess_target_reduction_db = orig_fn
    print("    ...100%   ")

    emph = np.asarray(emph_rec)
    scl = np.asarray(scl_rec)
    tgt = np.asarray(tgt_rec)
    m = min(len(emph), samples.shape[0])
    emph, scl, tgt = emph[:m], scl[:m], tgt[:m]

    # 逐 sample 實際衰減：用外掛每個 block 實際算出的 gain_reduction_db()（block 內
    # peak），直接展開成逐 sample —— 這是外掛真的套用的值，不是重新推算的。
    gr = np.concatenate([np.full(cnt, v) for v, cnt in gr_blocks])[:m]
    return emph, scl, tgt, gr, out[:m]


def independent_analysis(mono: np.ndarray, sr: int):
    """跟偵測器完全獨立的 STFT 分析，用來交叉驗證。
    回傳每個 STFT frame 的 (時間, 全頻帶 dB, 高頻占比 dB)。"""
    f, t, Z = stft(mono, fs=sr, nperseg=2048, noverlap=1536)
    P = np.abs(Z) ** 2
    total = P.sum(axis=0) + 1e-12
    hi = P[(f >= _DEESS_SC_BAND_HZ[0]) & (f <= min(_DEESS_SC_BAND_HZ[1], sr * 0.45))].sum(axis=0)
    voiced = P[(f >= 120) & (f <= 3500)].sum(axis=0) + 1e-12
    full_db = 10 * np.log10(total)
    hi_ratio_db = 10 * np.log10(hi / total + 1e-12)       # 高頻能量 / 全頻帶
    hi_vs_voiced_db = 10 * np.log10(hi / voiced + 1e-12)  # 高頻 / 低中頻（區分齒音 vs 母音）
    return t, full_db, hi_ratio_db, hi_vs_voiced_db


def find_events(gr: np.ndarray, sr: int):
    hot = gr > GR_EVENT_DB
    if not hot.any():
        return []
    edges = np.diff(hot.astype(np.int8))
    starts = list(np.where(edges == 1)[0] + 1)
    ends = list(np.where(edges == -1)[0] + 1)
    if hot[0]:
        starts.insert(0, 0)
    if hot[-1]:
        ends.append(len(hot))
    spans = list(zip(starts, ends))
    merged = [spans[0]]
    gap = int(sr * EVENT_MERGE_MS / 1000.0)
    for s, e in spans[1:]:
        if s - merged[-1][1] <= gap:
            merged[-1] = (merged[-1][0], e)
        else:
            merged.append((s, e))
    return merged


def make_plot(path, mono, sr, emph, gr, full_env_db, amount):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams["font.sans-serif"] = [
        "Microsoft JhengHei", "Microsoft YaHei", "PMingLiU", "DejaVu Sans",
    ]
    plt.rcParams["axes.unicode_minus"] = False

    dur = len(mono) / sr
    tt = np.linspace(0, dur, len(mono))
    ds = max(1, len(mono) // 12000)  # 畫圖用抽點

    fig, ax = plt.subplots(4, 1, figsize=(15, 10), sharex=True)

    ax[0].plot(tt[::ds], mono[::ds], lw=0.4, color="#888")
    ax[0].set_ylabel("波形")
    ax[0].set_title(f"De-Esser 偵測驗證（去齒強度 {round(amount*100)}）—— 灰底＝偵測有觸發的區間")

    f, t, Sxx = _spec(mono, sr)
    ax[1].pcolormesh(t, f / 1000, 10 * np.log10(Sxx + 1e-12),
                     shading="gouraud", vmin=-110, vmax=-25, cmap="magma")
    ax[1].axhline(_DEESS_SC_BAND_HZ[0] / 1000, color="#3B82F6", lw=1, ls="--")
    ax[1].set_ylim(0, 16)
    ax[1].set_ylabel("頻率 kHz")
    ax[1].text(0.2, _DEESS_SC_BAND_HZ[0] / 1000 + 0.3, "偵測側鏈帶通下限 4.5 kHz", fontsize=8, color="w")

    for amt, name in ((0.3, "強度30"), (0.5, "強度50"), (0.7, "強度70")):
        thr = -10.0 - 12.0 * amt
        ax[2].axhline(thr, color="#bbb", lw=0.8, ls=":")
        ax[2].text(dur * 1.005, thr, f"{name} 門檻 {thr:.0f}", fontsize=7, va="center")
    ax[2].plot(tt[::ds], emph[::ds], lw=0.6, color="#9B6BFF")
    ax[2].set_ylabel("emphasis dB\n(齒音側鏈 - 全頻帶)")
    ax[2].set_ylim(max(-60, np.percentile(emph, 1) - 3), min(5, emph.max() + 2))

    ax[3].plot(tt[::ds], gr[::ds], lw=0.7, color="#E4572E")
    ax[3].fill_between(tt[::ds], 0, gr[::ds], color="#E4572E", alpha=0.25)
    ax[3].set_ylabel("實際衰減 dB")
    ax[3].set_ylim(0, max(2.0, _DEESS_MAX_REDUCTION_DB))
    ax[3].set_xlabel("時間 (秒)")

    hot = gr > GR_EVENT_DB
    for a in ax:
        a.fill_between(tt[::ds], *a.get_ylim(), where=hot[::ds],
                       color="#888", alpha=0.18, step="mid", lw=0)

    fig.tight_layout()
    fig.savefig(path, dpi=90)
    plt.close(fig)


def _spec(mono, sr):
    from scipy.signal import spectrogram
    return spectrogram(mono, fs=sr, nperseg=1024, noverlap=768)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input", nargs="?", help="乾人聲 WAV/MP3 路徑")
    ap.add_argument("--amount", type=float, default=0.5, help="去齒強度 0~1（預設 0.5）")
    args = ap.parse_args()

    src = Path(args.input) if args.input else find_input()
    print(f"read: {src}")
    audio = load_audio(str(src))
    sr = audio.sample_rate
    x = audio.samples.astype(np.float64)
    if x.ndim == 1:
        x = x[:, None]
    mono = x.mean(axis=1)
    dur = len(mono) / sr
    print(f"  {dur:.1f}s, {sr} Hz, {x.shape[1]} ch, peak {db(mono).max():.1f} dBFS")

    out_dir = src.parent / "deesser_detect"
    out_dir.mkdir(exist_ok=True)

    print("  跑偵測器（逐 sample 側錄）...")
    emph, scl, tgt, gr, deessed = run_detector(x, sr, args.amount)
    m = len(gr)
    mono = mono[:m]
    x = x[:m]

    # ── 獨立 STFT 交叉驗證 ──
    st_t, full_db, hi_ratio_db, hi_vs_voiced_db = independent_analysis(mono, sr)
    # 把逐 sample 的 gr / emphasis 對齊到 STFT frame
    idx = np.clip((st_t * sr).astype(int), 0, m - 1)
    win = int(sr * 0.02)
    gr_frame = np.array([gr[max(0, i - win):i + win].max() if i < m else 0.0 for i in idx])
    voiced_mask = full_db > (full_db.max() + VOCAL_FLOOR_DB)

    def corr(a, b, mask):
        a, b = a[mask], b[mask]
        if len(a) < 8 or a.std() < 1e-6 or b.std() < 1e-6:
            return float("nan")
        return float(np.corrcoef(a, b)[0, 1])

    c_loud = corr(gr_frame, full_db, voiced_mask)
    c_shape = corr(gr_frame, hi_vs_voiced_db, voiced_mask)
    c_ratio = corr(gr_frame, hi_ratio_db, voiced_mask)

    # ── 事件表 ──
    events = find_events(gr, sr)
    total_hot = int((gr > GR_EVENT_DB).sum())
    voiced_samp = 0
    # 逐 sample vocal 活動（用 emphasis 對應的 sc 全頻帶不好取，改用簡單包絡）
    env = np.abs(mono)
    w = int(sr * 0.03)
    env = np.convolve(env, np.ones(w) / w, mode="same")
    voiced_s = env > (10 ** (VOCAL_FLOOR_DB / 20.0) * env.max())
    voiced_samp = int(voiced_s.sum())

    lines = []
    def emit(s=""):
        print(s)
        lines.append(s)

    emit("=" * 66)
    emit(f"De-Esser 偵測驗證  |  {src.name}  |  去齒強度 {round(args.amount*100)}")
    emit("=" * 66)
    thr = -10.0 - 12.0 * args.amount
    slope = 0.32 + 0.30 * args.amount
    emit(f"偵測參數：側鏈帶通 {_DEESS_SC_BAND_HZ[0]:.0f}~{_DEESS_SC_BAND_HZ[1]:.0f} Hz"
         f" | threshold_db {thr:.1f} | slope {slope:.2f}"
         f" | 側鏈絕對門檻 {_DEESS_SC_ABS_FLOOR_DB:.0f} dB | 上限 {_DEESS_MAX_REDUCTION_DB:.0f} dB")
    emit("")
    emit(f"emphasis_db 分布：p50 {np.percentile(emph,50):.1f} | p90 {np.percentile(emph,90):.1f}"
         f" | p99 {np.percentile(emph,99):.1f} | max {emph.max():.1f}")
    emit(f"衰減量：mean(觸發時) {gr[gr>GR_EVENT_DB].mean() if total_hot else 0:.2f} dB"
         f" | max {gr.max():.2f} dB")
    emit(f"觸發時間佔比：全長 {100*total_hot/m:.1f}%  |  只算有在唱的段落 "
         f"{100*total_hot/max(voiced_samp,1):.1f}%")
    emit(f"偵測到的獨立事件：{len(events)} 個"
         f"（約 {len(events)/max(dur,1)*60:.0f} 次/分鐘）")
    emit("")
    emit("── 交叉驗證（跟偵測器獨立的 STFT 分析，只看有在唱的 frame）──")
    emit(f"  corr(衰減量, 全頻帶響度)   = {c_loud:+.2f}   （目標 ≈ 0；越高代表越像『只是抓大聲』）")
    emit(f"  corr(衰減量, 高頻/低中頻)   = {c_shape:+.2f}   （目標偏高；代表在跟『頻譜形狀』走）")
    emit(f"  corr(衰減量, 高頻能量占比)  = {c_ratio:+.2f}   （目標偏高）")
    emit("")
    verdict = "偵測看起來有跟著齒音頻譜形狀走 ✓" if (c_shape > 0.35 and c_loud < 0.5) \
        else "⚠ 偵測跟響度的相關偏高／跟頻譜形狀的相關偏低，可能還是在抓大聲的段落"
    emit(f"初步判讀：{verdict}")
    emit("")
    emit("── 逐個事件（時間碼｜長度｜峰值 emphasis｜峰值衰減｜獨立分析：事件內最高的 高頻/低中頻）──")
    emit("   把播放器游標移到這些時間點，確認那裡真的是『ㄙ／ㄕ／ㄘ／ㄗ／ㄈ』的摩擦音")
    SIB_CONFIRM_DB = -12.0   # 事件內 高頻/低中頻 峰值高於此 → 獨立分析同意「這裡是齒音」
    confirmed = 0
    for k, (s, e) in enumerate(events, 1):
        ts = s / sr
        te = e / sr
        seg_emph = emph[s:e].max()
        seg_gr = gr[s:e].max()
        fmask = (st_t >= ts - 0.03) & (st_t <= te + 0.03)
        seg_hf = hi_vs_voiced_db[fmask].max() if fmask.any() else float("nan")
        ok = seg_hf > SIB_CONFIRM_DB
        confirmed += ok
        emit(f"  {k:3d}. {ts:6.2f}s – {te:6.2f}s  ({(te-ts)*1000:5.0f} ms)   "
             f"emph {seg_emph:5.1f}   GR {seg_gr:4.1f} dB   高頻/低中頻 {seg_hf:5.1f} dB   "
             f"{'✓齒音' if ok else '？存疑'}")
    emit("")
    emit(f"獨立分析同意是齒音的事件：{confirmed}/{len(events)} "
         f"（{100*confirmed/max(len(events),1):.0f}%）"
         f" —— 『存疑』的多半是同一個字裡齒音+母音連在一起、release 尾巴蓋到母音，"
         f"用 A_偵測獨奏.wav 逐一聽比看數字準")
    emit("=" * 66)

    (out_dir / "report.txt").write_text("\n".join(lines), encoding="utf-8")

    # ── 音檔輸出 ──
    hot = (gr > GR_EVENT_DB).astype(np.float64)
    solo_mask = smooth_mask(np.where(hot > 0, 1.0, 0.0), sr)[:, None]
    quiet = 10 ** (-24 / 20)
    solo = x * (quiet + (1 - quiet) * solo_mask)
    resid = x * (quiet + (1 - quiet) * (1 - solo_mask))
    sf.write(out_dir / "A_偵測獨奏.wav", solo.astype(np.float32), sr)
    sf.write(out_dir / "B_殘量_齒音已移除.wav", resid.astype(np.float32), sr)

    sc_hi = min(_DEESS_SC_BAND_HZ[1], sr * 0.45)
    sos = butter(4, [_DEESS_SC_BAND_HZ[0], sc_hi], btype="band", fs=sr, output="sos")
    side = sosfilt(sos, mono)
    side *= 10 ** (-3 / 20) / (np.abs(side).max() + 1e-9)
    sf.write(out_dir / "C_側鏈訊號.wav", side.astype(np.float32), sr)

    try:
        make_plot(out_dir / "偵測分析.png", mono, sr, emph, gr, full_db, args.amount)
        emit_png = True
    except Exception as exc:  # noqa: BLE001
        print(f"(畫圖失敗，跳過：{exc})")
        emit_png = False

    print(f"\ndone -> {out_dir}")
    print("  report.txt / A_偵測獨奏.wav / B_殘量_齒音已移除.wav / C_側鏈訊號.wav"
          + (" / 偵測分析.png" if emit_png else ""))


if __name__ == "__main__":
    main()
