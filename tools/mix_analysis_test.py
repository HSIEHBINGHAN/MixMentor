"""混音分析（AI 混音建議第 2 步，2026-10-29）的測試。在專案根目錄執行：
    python tools/mix_analysis_test.py      (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

A. 量測本身準不準（合成訊號，答案事先知道）：K 加權係數／LUFS、「在唱」與句尾、人聲比伴奏、遮蔽、音色斜率與共鳴、
   動態（大小聲差、峰值比主體）、齒音（響度與位置）、寬度、空間感、錄音檢查（破音、音量、底噪、哼聲、噴麥、頻寬、
   房間回音）、存檔格式、給 AI 的文字
B. 引擎整合：分軌渲染＝播放的人聲／伴奏（偏移、推桿、延遲補償、效果器）、原本的引擎不受影響、進度、取消
C. 範例歌曲（預設效果器）：完整分析、耗時、結果合理
"""
import json
import math
import sys
import threading
import time
from pathlib import Path

import numpy as np

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scipy.signal import sosfilt  # noqa: E402

from ui import effects as fx  # noqa: E402
from ui import mix_analysis as ma  # noqa: E402
from ui.audio_io import load_audio  # noqa: E402
from ui.mix_analysis import STATUS_HIGH, STATUS_LOW, STATUS_NA, STATUS_OK, STATUS_WARN, MixAnalysis, Stems  # noqa: E402
from ui.playback_engine import VST_KEY_PREFIX, PlaybackEngine  # noqa: E402
from ui.vst_host import VstProcessor  # noqa: E402

SR = 48000
RNG = np.random.default_rng(7)
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def db(x: float) -> float:
    return 10 * math.log10(max(x, 1e-30))


def rms_db(x: np.ndarray) -> float:
    return db(float(np.mean(np.square(x.astype(np.float64)))))


def t_axis(sec: float, sr: int = SR) -> np.ndarray:
    return np.arange(int(round(sec * sr))) / sr


def tone(sec: float, f0: float = 220.0, level_db: float = -20.0, sr: int = SR) -> np.ndarray:
    """有泛音的「母音」，RMS 正好是 level_db。"""
    t = t_axis(sec, sr)
    x = sum((0.6 ** k) * np.sin(2 * np.pi * f0 * (k + 1) * t + k) for k in range(5))
    return x * (10 ** (level_db / 20) / math.sqrt(np.mean(x ** 2)))


def noise(n: int, level_db: float) -> np.ndarray:
    return RNG.standard_normal(n) * 10 ** (level_db / 20)


def phrases(on: float = 2.0, off: float = 1.0, count: int = 4, lead: float = 0.5, **kw) -> tuple[np.ndarray, list[float]]:
    """一句一句的人聲：開頭空 lead 秒，之後 on 秒唱／off 秒停 × count。回傳 (mono, 句尾時間)。"""
    parts, ends, t = [np.zeros(int(lead * SR))], [], lead
    for _ in range(count):
        parts.append(tone(on, **kw))
        parts.append(np.zeros(int(off * SR)))
        t += on
        ends.append(t)
        t += off
    return np.concatenate(parts), ends


def stereo(x: np.ndarray) -> np.ndarray:
    return np.stack([x, x], axis=1).astype(np.float32)


def stems_of(vocal, backing=None, dry=None, raw=None) -> Stems:
    vocal = vocal if vocal.ndim == 2 else stereo(vocal)
    backing = np.zeros_like(vocal) if backing is None else (backing if backing.ndim == 2 else stereo(backing))
    dry = vocal if dry is None else (dry if dry.ndim == 2 else stereo(dry))
    raw = dry if raw is None else (raw if raw.ndim == 2 else stereo(raw))
    return Stems(SR, vocal, backing, dry, raw, content_frames=vocal.shape[0])


def pink(n: int) -> np.ndarray:
    spec = np.fft.rfft(RNG.standard_normal(n))
    f = np.fft.rfftfreq(n, 1 / SR)
    spec[1:] /= np.sqrt(f[1:])
    spec[0] = 0
    x = np.fft.irfft(spec, n)
    return x / np.sqrt(np.mean(x ** 2)) * 0.1


def brickwall(x: np.ndarray, cutoff: float, low: float = 0.0) -> np.ndarray:
    """FFT 直接把 cutoff 以上（和 low 以下）清掉。"""
    spec = np.fft.rfft(x)
    f = np.fft.rfftfreq(x.shape[0], 1 / SR)
    spec[(f > cutoff) | (f < low)] = 0
    return np.fft.irfft(spec, x.shape[0])


# ── A. 量測 ───────────────────────────────────────────

def part_a() -> None:
    print("\n[A1] K 加權、響度")
    table = np.array([[1.53512485958697, -2.69169618940638, 1.19839281085285, 1.0, -1.69065929318241, 0.73248077421585],
                      [1.0, -2.0, 1.0, 1.0, -1.99004745483398, 0.99007225036621]])
    check(np.abs(ma.k_weighting_sos(48000) - table).max() < 1e-6, "48kHz 的 K 加權係數＝BS.1770 標準表")
    for sr in (48000, 44100):
        t = np.arange(10 * sr) / sr
        sine = np.sin(2 * np.pi * 997 * t)
        one = np.stack([sine, np.zeros_like(sine)], axis=1)
        both = np.stack([sine, sine], axis=1) * 10 ** (-20 / 20)
        l1, l2 = ma.integrated_loudness(one, sr), ma.integrated_loudness(both, sr)
        check(abs(l1 + 3.01) < 0.05 and abs(l2 + 20.0) < 0.05,
              f"{sr}Hz：0dBFS 997Hz 只有左聲道 {l1:.2f} LUFS（標準 -3.01）、兩聲道 -20dBFS {l2:.2f} LUFS（-20.0）")
    check(ma.integrated_loudness(np.zeros((SR * 3, 2)), SR) == -math.inf, "完全安靜 → -inf")

    print("\n[A2] 「在唱」與句尾")
    x, ends = phrases()
    x = x + noise(x.shape[0], -80)
    gate = ma.singing_gate(x, SR)
    check(gate is not None and abs(gate - (-20 - 25)) < 1.0, f"門檻＝大聲的音框 -25dB（{gate:.1f}）")
    mask, frame = ma._activity(x, SR, ma.FRAME_SEC, gate)
    check(abs(mask.sum() * frame / SR - 8.0) <= 0.1, f"在唱的時間 {mask.sum() * frame / SR:.2f} 秒（實際 8.0）")
    found = ma.phrase_ends(x, SR, gate)
    errors = [abs(f / SR - e) for f, e in zip(found, ends)]
    check(len(found) == 4 and max(errors) <= 0.011, f"找到 4 個句尾，誤差 ≤ 10ms（{[round(f / SR, 3) for f in found]}）")
    check(ma.singing_gate(np.zeros(SR * 3), SR) is None, "完全安靜 → 沒有門檻")
    short, _ = phrases(on=1.0, off=0.2, count=4)
    short = np.concatenate([short, np.zeros(SR)])
    check(len(ma.phrase_ends(short, SR, ma.singing_gate(short, SR))) == 1, "停不到 0.3 秒的不算句尾（只剩最後一句）")

    print("\n[A3] 人聲比伴奏、遮蔽")
    n = SR * 6
    sing = np.ones(n, dtype=bool)
    v, b = stereo(noise(n, -20)), stereo(noise(n, -23))
    level = ma.measure_level(v, b, SR, sing)
    check(abs(level - 3.0) < 0.15, f"同樣頻譜、差 3dB → {level:.2f} dB")
    check(ma.measure_level(v, np.zeros_like(v), SR, sing) is None, "伴奏沒聲音 → None")
    extra = brickwall(noise(n, -10), 5000, low=2500)  # 2.5~5kHz 多一大塊（全頻 -10dB 白雜訊留下的那段）
    bands = {bd["band"]: bd["vocal_minus_backing_db"] for bd in ma.measure_masking(v[:, 0], b[:, 0] + extra, SR, sing)}
    expected = db(10 ** (-2.0) / (10 ** (-2.3) + 10 ** (-1.0)))  # 同一個頻段寬度，直接比功率密度
    check(abs(bands["2.5–5 kHz"] - expected) < 0.7 and abs(bands["500 Hz–1 kHz"] - 3.0) < 0.7,
          f"2.5–5k 被蓋 {bands['2.5–5 kHz']:.1f} dB（應該 {expected:.1f}）、其他段 +3（{bands['500 Hz–1 kHz']:.1f}）")
    res = ma.analyze(stems_of(np.concatenate([v[:, 0], np.zeros(SR)]),
                              np.concatenate([b[:, 0] + extra, np.zeros(SR)])))
    masking = res.finding("masking")
    check(masking.status == STATUS_WARN and "2.5–5 kHz" in masking.message and "咬字" in masking.message,
          f"analyze()：{masking.message}")

    print("\n[A4] 音色")
    white, pk = noise(SR * 8, -20), pink(SR * 8)
    sing = np.ones(white.shape[0], dtype=bool)
    sw, sp = ma.measure_tone(white, SR, sing), ma.measure_tone(pk, SR, sing)
    check(abs(sw["slope_db_per_oct"] - 3.0) < 0.3 and abs(sp["slope_db_per_oct"]) < 0.3,
          f"斜率：白雜訊 {sw['slope_db_per_oct']:+.2f}（+3）、粉紅 {sp['slope_db_per_oct']:+.2f}（0）")
    peaked = sosfilt(np.atleast_2d(fx._peaking_section(2500.0, 10.0, 4.0, SR)), pk)
    sr_ = ma.measure_tone(peaked, SR, sing)
    check(abs(math.log2(sr_["resonance_hz"] / 2500.0)) <= 1 / 6 and sr_["resonance_db"] >= 6,
          f"2.5kHz +10dB 的共鳴 → 找到 {sr_['resonance_hz']:.0f} Hz、突出 {sr_['resonance_db']:.1f} dB")
    check(sp["resonance_db"] < 3, f"粉紅雜訊沒有共鳴（最突出 {sp['resonance_db']:.1f} dB）")

    print("\n[A5] 動態")
    segs = []
    for _ in range(3):
        segs += [tone(1.2, level_db=-10), tone(2.8, level_db=-22)]
    x = np.concatenate(segs)
    mask, frame = ma._activity(x, SR, ma.FRAME_SEC, ma.singing_gate(x, SR))
    d = ma.measure_dynamics(x, SR, mask, frame)
    crest = 20 * math.log10(np.abs(tone(1.0, level_db=-10)).max()) - (-10)
    check(abs(d["range_db"] - 12.0) < 0.3, f"大聲 30%／小聲 70%、差 12dB → 大小聲差 {d['range_db']:.2f}")
    check(abs(d["peak_over_body_db"] - (12.0 + crest)) < 0.3,
          f"峰值比主體 {d['peak_over_body_db']:.2f}（12＋波形峰值因數 {crest:.2f}）")
    flat = tone(8.0, level_db=-15)
    mask, frame = ma._activity(flat, SR, ma.FRAME_SEC, ma.singing_gate(flat, SR))
    check(ma.measure_dynamics(flat, SR, mask, frame)["range_db"] < 0.2, "一樣大聲 → 大小聲差 0")

    print("\n[A6] 齒音")
    vowel = tone(10.0, f0=300.0, level_db=-20)
    burst = np.zeros_like(vowel)
    hf = brickwall(noise(vowel.shape[0], 0), 9000, low=6000)
    hf *= 10 ** (-14 / 20) / math.sqrt(np.mean(hf ** 2))
    times = (2.0, 5.0, 8.0)
    for c in times:
        a, b_ = int((c - 0.05) * SR), int((c + 0.05) * SR)
        burst[a:b_] = hf[a:b_]
    x = vowel + burst
    e = ma.measure_esses(x, SR, ma.singing_gate(x, SR), x)
    k = ma.k_weighting_sos(SR)
    kv, kb = sosfilt(k, vowel), sosfilt(k, hf)
    expected = db(np.mean(kv ** 2) + np.mean(kb ** 2)) - db(np.mean(kv ** 2))
    # 取的是比較大聲的齒音（第 90 百分位），20ms 的雜訊音框本身會起伏 ±0.8dB → 比平均高 ~1dB
    check(e is not None and expected - 0.3 <= e["esses_db"] <= expected + 1.8,
          f"齒音比母音 +6dB 的雜訊 → 聽起來 {e['esses_db']:+.1f} dB（K 加權後平均 {expected:+.1f}，取大聲的會高一點）")
    found = sorted(item["time_sec"] for item in e["loudest"])
    check(len(found) == 3 and all(abs(f - c) <= 0.06 for f, c in zip(found, times)), f"最刺耳的三個位置 {found}")
    check(ma.measure_esses(vowel, SR, ma.singing_gate(vowel, SR), vowel) is None, "沒有齒音 → None")

    print("\n[A7] 寬度")
    n = SR * 4
    sing = np.ones(n, dtype=bool)
    m, n1, n2 = noise(n, -20), noise(n, -20), noise(n, -20)
    w_mono = ma.measure_width(stereo(m), sing)
    w_wide = ma.measure_width(np.stack([n1, n2], axis=1), sing)
    w_half = ma.measure_width(np.stack([m + n1, m + n2], axis=1), sing)
    check(w_mono < 0.01 and abs(w_wide - 100) < 3 and abs(w_half - 100 / math.sqrt(3)) < 2,
          f"單聲道 {w_mono:.2f}%、左右不相關 {w_wide:.1f}%（100）、一半一半 {w_half:.1f}%（57.7）")
    check(ma.measure_width(np.stack([m, -m], axis=1), sing) == ma.WIDTH_MAX, f"反相 → 上限 {ma.WIDTH_MAX:.0f}%")

    print("\n[A8] 空間感")
    dry, ends = phrases(on=2.0, off=1.0, count=4, level_db=-20)
    wet = dry.copy()
    for e_ in ends:
        a, b_ = int((e_ + 0.05) * SR), int((e_ + 0.3) * SR)
        wet[a:b_] += noise(b_ - a, -40)
    s = ma.measure_space(wet, SR, ma.phrase_ends(dry, SR, ma.singing_gate(dry, SR)))
    check(abs(s["space_db"] + 20.0) < 0.6 and s["phrases"] == 4, f"句尾後 -20dB 的尾巴 → {s['space_db']:.2f} dB（4 句）")
    s_dry = ma.measure_space(dry, SR, ma.phrase_ends(dry, SR, ma.singing_gate(dry, SR)))
    check(s_dry["space_db"] == ma.SPACE_FLOOR_DB, f"沒有尾巴 → 報到下限 {ma.SPACE_FLOOR_DB}")
    one, _ = phrases(count=1)
    check(ma.measure_space(one, SR, ma.phrase_ends(one, SR, ma.singing_gate(one, SR))) is None, "只有一句 → 量不到")

    print("\n[A9] 錄音檢查")
    base, _ = phrases(on=2.0, off=1.0, count=4, level_db=-20)
    floor = noise(base.shape[0], -70)

    def rec(raw) -> dict:
        return {f.key: f for f in ma._recording_checks(stereo(raw), SR)}

    clip = base.copy() * 3
    clip_at = (1.0, 1.5, 4.0, 7.2)
    for c in clip_at:
        i = int(c * SR)
        clip[i:i + 5] = 1.0
    clip[int(4.5 * SR)] = 1.0  # 單一個樣本不算
    clip[int(8.0 * SR)] = -1.0
    r = rec(clip)
    check(r["clipping"].status == STATUS_WARN and r["clipping"].value == 4
          and r["clipping"].details["times_sec"] == [round(c, 2) for c in clip_at],
          f"破音 4 處（{r['clipping'].details['times_sec']}），單一個樣本的不算")
    r = rec(base + floor)
    check(r["clipping"].status == STATUS_OK and r["rec_level"].status == STATUS_OK, "正常的錄音：沒有破音、音量正常")
    check(r["noise"].status == STATUS_OK and abs(r["noise"].value + 70) < 1.5,
          f"底噪 {r['noise'].value} dBFS（-70）、跟歌聲差 {r['noise'].details['snr_db']} dB")
    check(r["hum"].status == STATUS_OK, f"沒有哼聲（{r['hum'].value} dB）")
    check(r["plosives"].status == STATUS_OK and r["bandwidth"].status == STATUS_OK and r["room"].status == STATUS_OK,
          f"沒有噴麥、頻寬 {r['bandwidth'].value} kHz、房間回音 {r['room'].value} dB")
    hot = base / np.abs(base).max() * 0.99
    check(rec(hot)["rec_level"].status == STATUS_HIGH, "峰值 -0.09dBFS → 太滿")
    check(rec(base * 10 ** (-30 / 20) + floor * 0.01)["rec_level"].status == STATUS_LOW, "主體 -50dBFS → 太小聲")
    r = rec(base + noise(base.shape[0], -50))  # -45 會剛好等於「在唱」的門檻（-20-25），空白整段被當成在唱
    check(r["noise"].status == STATUS_WARN and abs(r["noise"].details.get("snr_db", 0) - 30) < 1.5,
          f"底噪 -50dBFS → 跟歌聲只差 {r['noise'].details.get('snr_db')} dB（30），要注意")
    for mains in (60.0, 50.0):
        t = t_axis(base.shape[0] / SR)
        hum = sum(np.sin(2 * np.pi * mains * h * t) for h in range(1, 5)) * 10 ** (-55 / 20)
        r = rec(base + floor + hum)
        check(r["hum"].status == STATUS_WARN and r["hum"].details["base_hz"] == mains,
              f"{mains:.0f}Hz 哼聲 → 抓到 {r['hum'].details['base_hz']:.0f}Hz、突出 {r['hum'].value} dB")
    r = rec(base)
    check(r["noise"].status == STATUS_NA and r["hum"].status == STATUS_NA and r["room"].status == STATUS_NA,
          "空白是數位靜音（剪輯過）→ 底噪、哼聲、房間回音都量不到（不是「很乾」）")
    pops = base + floor
    pop_at = (1.0, 4.5, 10.2)
    w = np.hanning(int(0.05 * SR))
    for c in pop_at:
        i = int(c * SR)
        pops[i:i + w.shape[0]] += 0.3 * w * np.sin(2 * np.pi * 40 * np.arange(w.shape[0]) / SR)
    r = rec(pops)
    check(r["plosives"].status == STATUS_WARN and r["plosives"].value == 3
          and all(abs(a - b_) <= 0.05 for a, b_ in zip(r["plosives"].details["times_sec"], pop_at)),
          f"噴麥 3 處（{r['plosives'].details['times_sec']}）")
    low_male, _ = phrases(on=2.0, off=1.0, count=4, f0=85.0, level_db=-20)
    check(rec(low_male + floor)["plosives"].status == STATUS_OK, "男低音 85Hz 一直唱不算噴麥")
    wide, _ = phrases(on=2.0, off=1.0, count=4)
    wide_noise = np.where(np.abs(wide) > 0, noise(wide.shape[0], -20), 0.0)
    # 手機錄音／低品質壓縮檔：底噪也一起被切掉（全頻寬的底噪會把高頻撐住，那就不是頻寬不足）
    r_full, r_cut = rec(wide_noise + floor), rec(brickwall(wide_noise + floor, 7000))
    check(r_full["bandwidth"].status == STATUS_OK and r_full["bandwidth"].value >= 18,
          f"全頻寬 → {r_full['bandwidth'].value} kHz")
    check(r_cut["bandwidth"].status == STATUS_WARN and abs(r_cut["bandwidth"].value - 7.0) <= 0.6,
          f"7kHz 以上切掉 → {r_cut['bandwidth'].value} kHz，要注意")
    roomy = base + floor
    for e_ in (2.5, 5.5, 8.5, 11.5):
        a, b_ = int(e_ * SR), int((e_ + 0.4) * SR)
        roomy[a:b_] += noise(b_ - a, -40) * np.exp(-np.arange(b_ - a) / SR / 0.3)
    r = rec(roomy)
    check(r["room"].status == STATUS_WARN, f"錄音帶回音 → {r['room'].value} dB，要注意")

    print("\n[A10] 存檔格式、給 AI 的文字")
    vocal, _ = phrases(count=5)
    res = ma.analyze(stems_of(vocal + noise(vocal.shape[0], -70), noise(vocal.shape[0], -22)))
    data = json.loads(json.dumps(res.to_dict(), ensure_ascii=False))  # 一般 JSON（沒有 numpy 型別）
    back = MixAnalysis.from_dict(data)
    check(back is not None and back.to_dict() == res.to_dict(), "to_dict → JSON → from_dict 一樣")
    check(MixAnalysis.from_dict({"version": 99}) is None and MixAnalysis.from_dict("壞掉") is None
          and MixAnalysis.from_dict({"version": 1, "findings": [{"nope": 1}]}) is None, "舊版／壞掉的 → None")
    keys = [f.key for f in res.findings]
    rec_keys = [f.key for f in res.recording]
    check(keys == ["level", "masking", "tone", "dynamics", "esses", "width", "space"]
          and rec_keys == ["clipping", "rec_level", "noise", "hum", "plosives", "bandwidth", "room"],
          f"七個面向＋七項錄音檢查（{keys}）")
    text = res.prompt_text()
    check(all(f.label in text for f in res.findings + res.recording) and "LUFS" in text and "參考範圍" in text,
          "給 AI 的文字有每一項、響度、參考範圍")
    print("     " + text.replace("\n", "\n     "))
    silent = ma.analyze(stems_of(np.zeros(SR * 5)))
    check(not silent.findings and "沒辦法分析" in silent.notes[-1], f"人聲完全沒聲音 → {silent.notes}")
    short = ma.analyze(stems_of(tone(2.0)))
    check(any("資料太少" in n for n in short.notes), "只唱 2 秒 → 標「資料太少」")


# ── B. 引擎整合 ───────────────────────────────────────

class FakeDelayPlugin:
    """假的 VST：純延遲 `latency` 個樣本（跟 export_audio_test 同一個）。"""

    def __init__(self, latency: int) -> None:
        self.reported_latency_samples = latency
        self._buf = np.zeros((2, latency), np.float32)

    def process(self, x, sample_rate, buffer_size=None, reset=False):  # noqa: ANN001
        ext = np.concatenate([self._buf, x], axis=1)
        self._buf = ext[:, ext.shape[1] - self._buf.shape[1]:]
        return ext[:, : x.shape[1]]

    def reset(self) -> None:
        self._buf[:] = 0


def add_effects(eng: PlaybackEngine) -> None:
    eng.set_eq_params("vocal", fx.SurgicalEQParams(mud_gain_db=-3.0))
    eng.set_compressor_params("vocal", fx.Compressor1176Params())
    eng.set_deesser_params("vocal", fx.DeEsserParams())
    eng.set_modify_eq_params("vocal", fx.ModifyEQParams())
    eng.set_la2a_params("vocal", fx.LA2AParams())
    eng.set_reverb_params("vocal", fx.ReverbParams(amount=0.3))
    eng.set_saturation_params("vocal", fx.SaturationParams())


def part_b() -> None:
    print("\n[B] 引擎整合")
    vocal, _ = phrases(count=3)
    backing = noise(int(9.0 * SR), -25)
    live = PlaybackEngine(sample_rate=SR, blocksize=512)
    live.load_track("instrumental", stereo(backing), SR)
    live.load_track("vocal", stereo(vocal), SR)
    live.set_offset_sec("vocal", 0.5)
    live.set_volume_db("vocal", -6.0)
    live.set_volume_db("instrumental", 3.0)
    live.set_muted("instrumental", True)  # 使用者把伴奏靜音了：分析照樣算進來
    g_v, g_b = 10 ** (-6 / 20), 10 ** (3 / 20)

    eng = live.offline_copy()
    stems = ma.render_stems(eng)
    total = live.total_frames()
    n = total + int(ma.STEM_TAIL_SEC * SR)
    placed = np.zeros(n)
    placed[int(0.5 * SR):int(0.5 * SR) + vocal.shape[0]] = vocal
    check(stems.vocal.shape == (n, 2) and stems.content_frames == total, f"長度＝全曲＋1 秒尾巴（{n}）")
    check(np.abs(stems.dry[:, 0] - placed).max() < 1e-6, "乾聲照偏移 0.5 秒放到時間軸上")
    check(np.abs(stems.vocal[:, 0] - placed * g_v).max() < 1e-5, "沒有效果器：人聲＝乾聲 × 推桿（-6dB），沒有伴奏")
    bk = np.zeros(n)
    bk[:backing.shape[0]] = backing
    check(np.abs(stems.backing[:, 0] - bk * g_b).max() < 1e-5, "伴奏＝原始 × 推桿（+3dB），使用者靜音了也照樣算")
    check(stems.backing_muted and not stems.vocal_muted, "記下伴奏是靜音")
    check(live.track_source("instrumental")[3] is True and live.track_source("vocal")[3] is False,
          "原本的引擎靜音狀態沒被改")

    eng = live.offline_copy()
    eng.add_vst("vocal", VST_KEY_PREFIX + "fake", VstProcessor(FakeDelayPlugin(1000), SR))
    stems = ma.render_stems(eng)
    check(np.abs(stems.vocal[:, 0] - placed * g_v).max() < 1e-5
          and np.abs(stems.backing[:, 0] - bk * g_b).max() < 1e-5,
          "有 1000 樣本延遲的 VST：延遲補償後人聲、伴奏都還是對齊時間軸")

    eng = live.offline_copy()
    add_effects(eng)
    stems = ma.render_stems(eng)
    ref = live.offline_copy()
    add_effects(ref)
    ref.set_muted("instrumental", True)
    expected = np.concatenate(list(ref.offline_blocks(ma.STEM_TAIL_SEC)))[:n]
    check(np.abs(stems.vocal[:expected.shape[0]] - expected).max() < 1e-6,
          "有效果器（含 Reverb）：人聲＝匯出時只開人聲的結果（逐樣本）")

    seen: list[float] = []
    eng = live.offline_copy()
    stems = ma.render_stems(eng, progress=seen.append)
    check(seen and all(b >= a for a, b in zip(seen, seen[1:])) and seen[-1] >= 0.999, f"進度一路往上到 1（{len(seen)} 次）")
    cancel = threading.Event()
    eng = live.offline_copy()
    check(ma.render_stems(eng, progress=lambda p: cancel.set(), cancel=cancel) is None, "取消 → None")
    eng = live.offline_copy()
    add_effects(eng)
    res = ma.analyze_engine(eng)
    check(res is not None and len(res.findings) == 7 and any("伴奏目前是靜音" in n_ for n_ in res.notes),
          f"analyze_engine()：七個面向、注意事項 {res.notes}")
    part_b_processing(live, res)
    no_vocal = PlaybackEngine(sample_rate=SR)
    no_vocal.load_track("instrumental", stereo(backing), SR)
    try:
        ma.render_stems(no_vocal.offline_copy())
        check(False, "沒有人聲軌要丟 AnalysisError")
    except ma.AnalysisError as exc:
        check("人聲" in str(exc), f"沒有人聲軌 → {exc}")


def part_b_processing(live: PlaybackEngine, res: MixAnalysis) -> None:
    """效果器實際壓了多少（2026-10-30，使用者回報「照 AI 調的話 LA-2A 幾乎不會壓」）。"""
    print("\n  效果器實際壓了多少")
    proc = res.processing
    check(set(proc) == {"compressor", "la2a", "deesser"}
          and all(0 <= p["avg_db"] <= p["p95_db"] and 0 <= p["active_pct"] <= 100 for p in proc.values()),
          f"三個壓縮類效果器都有：平均 ≤ 第 95 百分位、比例 0~100（{ {k: (p['avg_db'], p['p95_db']) for k, p in proc.items()} }）")
    check(ma.analyze_engine(live.offline_copy()).processing == {}, "沒有掛效果器 → 沒有這一段")

    def la2a(pr: float, enabled: bool = True) -> dict:
        eng = live.offline_copy()
        add_effects(eng)
        eng.set_la2a_params("vocal", fx.LA2AParams(peak_reduction=pr, enabled=enabled))
        return ma.analyze_engine(eng).processing["la2a"]

    low, mid, high = la2a(0.0), la2a(0.6), la2a(1.0)
    check(ma.is_idle(low) and low["avg_db"] <= mid["avg_db"] <= high["avg_db"] and high["avg_db"] > low["avg_db"] + 3,
          f"Peak Reduction 0 → 幾乎不壓；越大壓越多（平均 {low['avg_db']} → {mid['avg_db']} → {high['avg_db']} dB）")
    start, at_3 = high["start_at"], high["at_3db"]
    check(low["input_peak_db"] == high["input_peak_db"] and start < at_3,
          f"送進 LA-2A 的電平跟 Peak Reduction 無關（{high['input_peak_db']} dBFS）；壓 1 dB 要 {start}、壓 3 dB 要 {at_3}")
    if 5 <= start <= 95 and at_3 <= 100:
        at_start, at_three, below = la2a(start / 100), la2a(at_3 / 100), la2a(max(0, start - 15) / 100)
        check(0.3 <= at_start["p95_db"] <= 2.0, f"轉到算出來的 {start}：大聲的地方真的壓到約 1 dB（{at_start['p95_db']}）")
        check(2.0 <= at_three["p95_db"] <= 4.5, f"轉到算出來的 {at_3}：大聲的地方真的壓到約 3 dB（{at_three['p95_db']}）")
        check(below["p95_db"] < 0.6, f"比 {start} 低 15：大聲的地方也幾乎不壓（{below['p95_db']}）")
    else:
        print(f"  [SKIP] 合成人聲算出來的起點 {start} 不在 5~95，略過實測對照")
    off = la2a(0.6, enabled=False)
    check(off["avg_db"] == 0.0 and off["input_peak_db"] == mid["input_peak_db"] and off["start_at"] == mid["start_at"],
          "LA-2A 旁通：不壓，但輸入電平照樣量得到（開回來之前就知道要轉多少）")
    text = res.prompt_text()
    check("【效果器實際壓了多少（人聲在唱的時候）】" in text and "Peak Reduction 低於約" in text,
          "給 AI 的文字：實際壓縮量＋LA-2A 要轉到多少才會壓")
    back = MixAnalysis.from_dict(json.loads(json.dumps(res.to_dict())))
    old = res.to_dict()
    old.pop("processing")
    check(back.processing == proc and MixAnalysis.from_dict(old).processing == {}, "存檔讀回來一樣；舊存檔沒有 → 空的")


# ── C. 範例歌曲 ───────────────────────────────────────

def part_c() -> None:
    print("\n[C] 範例歌曲（預設效果器、沒有 Reverb）")
    ex = ROOT / "assets" / "examples"
    vocal = load_audio(str(ex / "夜空中最亮的星副歌人聲.wav"))
    backing = load_audio(str(ex / "夜空中最亮的星副歌伴奏.wav"))
    live = PlaybackEngine(sample_rate=vocal.sample_rate, blocksize=512)
    live.load_track("instrumental", backing.samples, backing.sample_rate)
    live.load_track("vocal", vocal.samples, vocal.sample_rate)
    eng = live.offline_copy()
    eng.set_eq_params("vocal", fx.SurgicalEQParams())
    eng.set_compressor_params("vocal", fx.Compressor1176Params())
    eng.set_deesser_params("vocal", fx.DeEsserParams())
    eng.set_modify_eq_params("vocal", fx.ModifyEQParams())
    eng.set_la2a_params("vocal", fx.LA2AParams())
    eng.set_reverb_params("vocal", fx.ReverbParams())
    eng.set_saturation_params("vocal", fx.SaturationParams())
    t0 = time.perf_counter()
    stems = ma.render_stems(eng)
    t1 = time.perf_counter()
    res = ma.analyze(stems)
    t2 = time.perf_counter()
    print("     " + res.prompt_text().replace("\n", "\n     "))
    check(t2 - t1 < 5.0, f"分析 {t2 - t1:.1f} 秒（渲染 {t1 - t0:.1f} 秒，83 秒的歌）")
    check(abs(res.duration_sec - 83.0) < 1.0 and 40 < res.singing_sec < 60,
          f"長度 {res.duration_sec} 秒、在唱 {res.singing_sec} 秒")
    status = {f.key: f.status for f in res.findings}
    want = {"level": STATUS_OK, "dynamics": STATUS_OK, "esses": STATUS_OK, "width": STATUS_LOW, "space": STATUS_LOW}
    check(all(status[k] == v for k, v in want.items()) and status["tone"] in (STATUS_OK, STATUS_WARN),
          f"預設效果器、沒有 Reverb：人聲比伴奏／動態／齒音剛好，寬度、空間感偏低（{status}）")
    values = json.dumps(res.to_dict())
    check("NaN" not in values and "Infinity" not in values, "結果裡沒有 NaN／無限大")


if __name__ == "__main__":
    part_a()
    part_b()
    part_c()
    if _fails:
        print(f"\n❌ {len(_fails)} 項失敗")
        for f in _fails:
            print("   -", f)
        sys.exit(1)
    print("\n✅ 全部通過")
