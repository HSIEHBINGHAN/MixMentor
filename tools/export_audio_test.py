"""匯出音訊（V1.4.3，2026-10-27）的測試。在專案根目錄執行：
    python tools/export_audio_test.py     (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

A. 離線渲染／寫檔（`ui.audio_export`＋`PlaybackEngine.offline_copy()／offline_blocks()`，不開視窗）
  1. 匯出的聲音＝播放時聽到的：七個內建效果器全開（含 Reverb、飽和），跟「一直呼叫 audio callback」的輸出逐樣本比對
  2. 長度：全曲結尾還有殘響尾巴 → 多算到尾巴安靜為止（不會多 5 秒靜音）；尾巴在結尾前就結束 → 剛好全曲長度
  3. 延遲補償：人聲掛一個有延遲的（假）VST → 檔案跟沒掛一模一樣（0 秒對齊、長度一樣）；跟即時輸出去掉延遲後一樣
  4. 削波：整數格式超過 ±1 被削掉並回報；32-bit 浮點保留
  5. 五種格式＋中文路徑都寫得出來、讀得回來；MP3 在 96 kHz 時直接告訴使用者不支援
  6. 取消：沒有留下暫存檔、原本同名的檔案沒被動到；失敗（資料夾不存在／檔案被佔用）：訊息看得懂、暫存檔刪掉
  7. 路徑／格式判斷、檔名清洗；靜音軌；匯出不影響原本的引擎；匯出完下一次播放會清掉插件狀態
B. 真實視窗（`MixPage`，上次匯出的資料夾／格式寫進暫存 ini，不碰使用者的 QSettings）
  8. 按鈕在「儲存專案」右邊；Step1 不能按、Step2 可以；匯出中不能再按；1060 寬（使用者的螢幕）七個分頁照樣放得下
     （兩顆按鈕改短文字、專案名稱欄縮窄），放寬恢復
  9. 按下去 → 播放暫停 → 選位置（測試換掉原生對話框）→ 進度視窗 → 完成視窗；檔案內容＝目前的混音
  10. 下一次匯出的預設資料夾／格式＝上次的；補副檔名撞到既有檔案會再問
  11. 取消、失敗、「開啟所在資料夾」、關 App 時還在匯出
  12. 真的 VST（Dragonfly Plate）：匯出裡有它的殘響、開關有作用；匯出完插件狀態會清掉
截圖存在 %TEMP%\\mixmentor_export_audio。
"""
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import shiboken6  # noqa: E402
import soundfile as sf  # noqa: E402
from PySide6.QtCore import QEventLoop, QSettings, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QScrollArea  # noqa: E402

from ui import theme  # noqa: E402
from ui.audio_export import (  # noqa: E402
    EXPORT_FORMATS, ExportError, check_supported, format_by_key, render_to_file, resolve_export_target,
    safe_file_stem,
)
from ui.audio_io import LoadedAudio, _build_envelope, resample_linear  # noqa: E402
from ui.effects import (  # noqa: E402
    Compressor1176Params, DeEsserParams, LA2AParams, ModifyEQParams, ReverbParams, SaturationParams,
    SurgicalEQParams,
)
from ui.playback_engine import VST_KEY_PREFIX, PlaybackEngine  # noqa: E402
from ui.vst_host import VstInfo, VstProcessor  # noqa: E402

SR = 44100
SHOTS = Path(tempfile.gettempdir()) / "mixmentor_export_audio"
PLATE = ROOT / "tools" / "test_plugins" / "DragonflyPlateReverb.vst3"
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


# ── 合成音軌 ─────────────────────────────────────────

def instrumental(sec: float, amp: float = 0.25) -> np.ndarray:
    t = np.arange(int(sec * SR)) / SR
    sig = amp * (np.sin(2 * np.pi * 220 * t) + 0.5 * np.sin(2 * np.pi * 330 * t + 0.3)) / 1.5
    return np.stack([sig, 0.9 * sig], axis=1).astype(np.float32)


def vocal(sec: float, seed: int = 1) -> np.ndarray:
    """像人聲的東西：一段一段的（有起音／停頓，壓縮器跟殘響才有事做），母音＋齒音雜訊。"""
    rng = np.random.default_rng(seed)
    n = int(sec * SR)
    t = np.arange(n) / SR
    env = (np.sin(2 * np.pi * 1.3 * t) > -0.2).astype(np.float64)
    env = np.convolve(env, np.ones(400) / 400, mode="same")
    tone = 0.5 * np.sin(2 * np.pi * 180 * t) + 0.25 * np.sin(2 * np.pi * 360 * t) + 0.12 * np.sin(2 * np.pi * 720 * t)
    hiss = 0.15 * rng.standard_normal(n) * (np.sin(2 * np.pi * 0.7 * t) > 0.6)
    sig = 0.6 * env * (tone + hiss)
    return np.stack([sig, sig], axis=1).astype(np.float32)


class FakeDelayPlugin:
    """假的 VST：純延遲 `latency` 個樣本，回報延遲 `latency`（跟 MAutoPitch 一樣 pedalboard 串流不補償）。"""

    def __init__(self, latency: int) -> None:
        self.reported_latency_samples = latency
        self._buf = np.zeros((2, latency), np.float32)
        self.resets = 0

    def process(self, x, sample_rate, buffer_size=None, reset=False):  # noqa: ANN001
        ext = np.concatenate([self._buf, x], axis=1)
        self._buf = ext[:, ext.shape[1] - self._buf.shape[1]:]
        return ext[:, : x.shape[1]]

    def reset(self) -> None:
        self.resets += 1
        self._buf[:] = 0


def add_effects(eng: PlaybackEngine, reverb: float = 0.35) -> None:
    eng.set_eq_params("vocal", SurgicalEQParams(mud_gain_db=-3.0, attack_gain_db=2.0))
    eng.set_compressor_params("vocal", Compressor1176Params())
    eng.set_deesser_params("vocal", DeEsserParams())
    eng.set_modify_eq_params("vocal", ModifyEQParams(presence_gain_db=3.0, air_gain_db=2.0))
    eng.set_la2a_params("vocal", LA2AParams())
    eng.set_reverb_params("vocal", ReverbParams(amount=reverb))
    eng.set_saturation_params("vocal", SaturationParams(tube=0.4, tape=0.3))


def make_engine(inst_sec=6.0, vox_sec=3.0, vox_offset=0.4, inst_offset=-0.1, reverb=0.35, effects=True,
                inst_db=0.0, vox_db=-2.0, blocksize=512, inst_amp=0.25) -> PlaybackEngine:
    eng = PlaybackEngine(sample_rate=SR, blocksize=blocksize, master_volume=1.0)
    eng.load_track("instrumental", instrumental(inst_sec, inst_amp), SR)
    eng.load_track("vocal", vocal(vox_sec), SR)
    eng.set_offset_sec("vocal", vox_offset)
    eng.set_offset_sec("instrumental", inst_offset)
    eng.set_volume_db("instrumental", inst_db)
    eng.set_volume_db("vocal", vox_db)
    if effects:
        add_effects(eng, reverb)
    return eng


def export_copy(live: PlaybackEngine, reverb: float = 0.35, effects: bool = True,
                vst_latency: int | None = None) -> PlaybackEngine:
    """跟 `Step2Workspace.build_export_engine()` 一樣：offline_copy（同樣的 block 大小）＋掛上全新的處理器。"""
    eng = live.offline_copy()
    if effects:
        add_effects(eng, reverb)
    if vst_latency is not None:
        eng.add_vst("vocal", VST_KEY_PREFIX + "fake", VstProcessor(FakeDelayPlugin(vst_latency), SR))
    return eng


def realtime_render(eng: PlaybackEngine) -> np.ndarray:
    """跟播放時一模一樣：從 0 秒一直呼叫 audio callback，直到它自己停（含結尾的殘響緩衝）。"""
    import sounddevice as sd

    blocks = []
    eng.seek(0.0)
    eng._playing = True
    while True:
        out = np.zeros((eng.blocksize, 2), np.float32)
        try:
            eng._callback(out, eng.blocksize, None, None)
        except sd.CallbackStop:
            blocks.append(out)
            break
        blocks.append(out)
    eng._playing = False
    return np.concatenate(blocks)


def read(path) -> np.ndarray:
    return sf.read(str(path), dtype="float32", always_2d=True)[0]


# ── A. 離線渲染／寫檔 ─────────────────────────────────

def part_a(tmp: Path) -> None:
    wav32 = format_by_key("wav32f")

    print("\n[1] 匯出的聲音＝播放時聽到的（七個內建效果器全開，block 512）")
    # 人聲一直唱到全曲結尾，結尾之後還有殘響尾巴
    live = make_engine(inst_sec=6.0, vox_sec=3.0, vox_offset=3.0)
    ref = realtime_render(make_engine(inst_sec=6.0, vox_sec=3.0, vox_offset=3.0))
    out = tmp / "match.wav"
    progress = []
    result = render_to_file(export_copy(live), str(out), wav32, progress=lambda d, t: progress.append((d, t)))
    y = read(out)
    total = live.total_frames()
    n = len(y)
    diff = float(np.abs(y - ref[:n]).max())
    check(diff == 0.0, f"逐樣本跟即時輸出一模一樣（最大差 {diff:.1e}，全長 {n} 個樣本）")
    check(float(np.abs(y[:total]).max()) > 0.05, "有聲音（不是兩邊都是 0 才一樣）")
    check(result.frames == n and result.sample_rate == SR, f"回報的長度＝檔案長度（{result.frames}）")
    check(progress and progress[0][1] == total and progress[-1][0] >= total, "進度：total＝全曲長度、最後 ≥ total")
    beyond = float(np.abs(ref[n:]).max()) if len(ref) > n else 0.0
    check(beyond <= 10 ** (-96 / 20), f"剪掉的尾巴在即時輸出裡也是安靜的（最大 {20 * np.log10(max(beyond, 1e-12)):.0f} dBFS）")

    print("\n[2] 長度")
    tail = n - total
    check(0.3 * SR < tail < 5.0 * SR, f"全曲結尾還有殘響 → 多算 {tail / SR:.2f} 秒（< 5 秒緩衝，安靜的部分剪掉）")
    check(float(np.abs(y[-64:]).max()) > 10 ** (-96 / 20) * 0.5, "最後一段還不是完全的 0（剪在尾巴變安靜的地方）")
    early = make_engine(inst_sec=6.0, vox_sec=2.0, vox_offset=0.2)  # 人聲 2.2 秒就結束，尾巴在 6 秒前響完
    r2 = render_to_file(export_copy(early), str(tmp / "early.wav"), wav32)
    check(r2.frames == early.total_frames(), f"尾巴在結尾前就結束 → 剛好全曲長度（{r2.frames} = {early.total_frames()}）")
    dry = make_engine(effects=False)
    r3 = render_to_file(export_copy(dry, effects=False), str(tmp / "dry.wav"), wav32)
    want = np.zeros((dry.total_frames(), 2), np.float32)
    inst = instrumental(6.0)[int(0.1 * SR):]  # 伴奏偏移 -0.1 秒：前面 0.1 秒被略過
    want[: len(inst)] += inst
    vx = vocal(3.0) * 10 ** (-2.0 / 20)
    start = int(round(0.4 * SR))
    want[start:start + len(vx)] += vx
    d3 = float(np.abs(read(tmp / "dry.wav") - want).max())
    check(r3.frames == dry.total_frames() and d3 < 1e-6,
          f"沒有效果器：檔案＝兩軌照偏移／音量疊加（最大差 {d3:.1e}），長度＝全曲")

    print("\n[3] 延遲補償（人聲掛一個延遲 300 樣本的假 VST）")
    base = make_engine(inst_sec=4.0, vox_sec=2.5, vox_offset=0.5)
    render_to_file(export_copy(base), str(tmp / "no_vst.wav"), wav32)
    render_to_file(export_copy(base, vst_latency=300), str(tmp / "vst.wav"), wav32)
    a, b = read(tmp / "no_vst.wav"), read(tmp / "vst.wav")
    check(len(a) == len(b), f"長度一樣（{len(a)} vs {len(b)}）")
    m = min(len(a), len(b))
    check(float(np.abs(a[:m] - b[:m]).max()) < 1e-6, "內容一模一樣：0 秒對齊（延遲被丟掉）、結尾沒被切掉（延遲線放完）")
    live_vst = make_engine(inst_sec=4.0, vox_sec=2.5, vox_offset=0.5)
    live_vst.add_vst("vocal", VST_KEY_PREFIX + "fake", VstProcessor(FakeDelayPlugin(300), SR))
    ref3 = realtime_render(live_vst)
    d = float(np.abs(ref3[300:300 + len(b)] - b).max())
    check(d == 0.0, f"跟即時輸出（整體晚 300 樣本）去掉延遲後一模一樣（最大差 {d:.1e}）")

    print("\n[4] 削波")
    loud = make_engine(effects=False, inst_db=15.0, inst_amp=0.6)
    r16 = render_to_file(export_copy(loud, effects=False), str(tmp / "loud16.wav"), format_by_key("wav16"))
    y16 = read(tmp / "loud16.wav")
    check(r16.clipped_frames > 0 and r16.peak > 1.0, f"WAV 16-bit：回報 {r16.clipped_frames} 個 frame 超過、峰值 {r16.peak_db:+.1f} dB")
    check(float(np.abs(y16).max()) <= 1.0, "檔案裡被削在 ±1 以內（不會繞回變成爆音）")
    rf = render_to_file(export_copy(loud, effects=False), str(tmp / "loudf.wav"), wav32)
    yf = read(tmp / "loudf.wav")
    check(rf.clipped_frames == r16.clipped_frames and abs(float(np.abs(yf).max()) - rf.peak) < 1e-6,
          f"32-bit 浮點：超過的部分原樣保留（檔案峰值 {float(np.abs(yf).max()):.2f}）")

    print("\n[5] 五種格式＋中文路徑")
    folder = tmp / "匯出 測試資料夾"
    folder.mkdir()
    src = make_engine(inst_sec=3.0, vox_sec=2.0, vox_offset=0.3)
    ref5 = None
    for fmt in EXPORT_FORMATS:
        p = folder / f"夜空中最亮的星－{fmt.key}{fmt.ext}"
        r = render_to_file(export_copy(src), str(p), fmt)
        info = sf.info(str(p))
        data = read(p)
        if fmt.key == "wav32f":
            ref5 = data
        ok = info.samplerate == SR and info.channels == 2 and info.subtype == fmt.subtype
        if fmt.container == "MP3":
            ok = ok and abs(info.frames - r.frames) < 4096
            kbps = p.stat().st_size * 8 / (r.frames / SR) / 1000
            check(ok and 300 < kbps < 340, f"{fmt.label}：{info.frames} frames、~{kbps:.0f} kbps")
        else:
            ok = ok and info.frames == r.frames
            check(ok, f"{fmt.label}：{info.subtype}、{info.frames} frames、讀得回來")
    for key, tol in (("wav24", 1e-6), ("wav16", 6e-5), ("flac", 1e-6)):
        fmt = format_by_key(key)
        d = float(np.abs(read(folder / f"夜空中最亮的星－{key}{fmt.ext}") - ref5).max())
        check(d < tol, f"{fmt.label} 跟 32-bit 浮點只差量化誤差（{d:.1e}）")
    check(not list(folder.glob("*.part")), "沒有留下 .part 暫存檔")
    hi = PlaybackEngine(sample_rate=96000, blocksize=512)
    hi.load_track("instrumental", instrumental(1.0), SR)
    reason = check_supported(format_by_key("mp3"), 96000)
    check("48 kHz" in reason and not check_supported(format_by_key("flac"), 96000), f"96 kHz 的 MP3 → {reason[:24]}…")
    try:
        render_to_file(hi.offline_copy(), str(tmp / "hi.mp3"), format_by_key("mp3"))
        check(False, "96 kHz 的 MP3 應該丟 ExportError")
    except ExportError:
        check(not (tmp / "hi.mp3").exists() and not (tmp / "hi.mp3.part").exists(), "96 kHz 的 MP3：丟 ExportError、沒有建檔")

    print("\n[6] 取消、失敗")
    long = make_engine(inst_sec=20.0, vox_sec=10.0)
    target = tmp / "cancel.wav"
    target.write_bytes(b"old file")
    cancel = threading.Event()
    calls = []

    def progress_cancel(done, total):
        calls.append(done)
        if len(calls) == 3:
            cancel.set()

    r = render_to_file(export_copy(long), str(target), format_by_key("wav24"), progress=progress_cancel, cancel=cancel)
    check(r is None and len(calls) == 3, f"取消 → 回傳 None（算了 {len(calls)} 個 block 就停）")
    check(target.read_bytes() == b"old file" and not Path(str(target) + ".part").exists(),
          "原本同名的檔案沒被動到、暫存檔刪掉")
    try:
        render_to_file(export_copy(src), str(tmp / "不存在的資料夾" / "x.wav"), wav32)
        check(False, "資料夾不存在應該失敗")
    except ExportError as exc:
        check("找不到這個資料夾" in str(exc), f"資料夾不存在 → {exc}")
    locked = tmp / "locked.wav"
    locked.write_bytes(b"in use")
    with open(locked, "rb"):  # Windows：開著的檔案不能被取代（跟播放器開著一樣）
        try:
            render_to_file(export_copy(src), str(locked), wav32)
            replaced = True
        except ExportError as exc:
            replaced = False
            check("正在被其他程式使用" in str(exc) and locked.read_bytes() == b"in use",
                  f"檔案被佔用 → {exc}（原檔沒被動到）")
    if replaced:
        print("  [SKIP] 這個系統允許取代開著的檔案")
    check(not Path(str(locked) + ".part").exists(), "失敗時暫存檔刪掉")

    print("\n[7] 路徑／格式判斷、檔名、靜音軌、不影響原本的引擎、播放前清掉插件狀態")
    wav24, wav16, mp3 = (format_by_key(k) for k in ("wav24", "wav16", "mp3"))
    cases = [
        (("C:/a/song", wav16.file_filter), ("C:/a/song.wav", "wav16")),
        (("C:/a/song.wav", wav16.file_filter), ("C:/a/song.wav", "wav16")),
        (("C:/a/song.WAV", wav24.file_filter), ("C:/a/song.WAV", "wav24")),
        (("C:/a/song.mp3", wav24.file_filter), ("C:/a/song.mp3", "mp3")),
        (("C:/a/song.flac", mp3.file_filter), ("C:/a/song.flac", "flac")),
        (("C:/a/song.v2", mp3.file_filter), ("C:/a/song.v2.mp3", "mp3")),
        (("C:/a/song", "不認得的篩選器"), ("C:/a/song.wav", "wav24")),
    ]
    bad = []
    for arg, want in cases:
        p, f = resolve_export_target(*arg)
        if (p, f.key) != want:
            bad.append((arg, (p, f.key)))
    check(not bad, f"resolve_export_target：{len(cases)} 種情況都對{'' if not bad else f'（錯：{bad}）'}")
    stems = {'a/b:c*?"<>|': "a_b_c______", "  夜空. ": "夜空", "...": "未命名專案", "": "未命名專案", "x\ty": "x_y"}
    check(all(safe_file_stem(k) == v for k, v in stems.items()),
          f"safe_file_stem：{[safe_file_stem(k) for k in stems]}")
    muted = make_engine(effects=False)
    muted.set_muted("vocal", True)
    render_to_file(export_copy(muted, effects=False), str(tmp / "muted.wav"), wav32)
    inst_only = np.zeros((muted.total_frames(), 2), np.float32)
    inst_only[: len(inst)] += inst
    check(float(np.abs(read(tmp / "muted.wav") - inst_only).max()) < 1e-6, "人聲靜音 → 檔案只有伴奏")
    both = make_engine(effects=False)
    both.set_muted("vocal", True)
    both.set_muted("instrumental", True)
    rs = render_to_file(export_copy(both, effects=False), str(tmp / "silent.wav"), wav32)
    check(rs.peak == 0.0 and rs.frames == both.total_frames(), "兩軌都靜音 → 全長的靜音、峰值 0（完成視窗會提醒）")

    live = make_engine()
    live.seek(1.5)
    procs = {k: getattr(live._tracks["vocal"], k) for k in ("eq", "compressor", "reverb")}
    copy = live.offline_copy(2048)
    check(all(getattr(copy._tracks["vocal"], k) is None for k in procs) and copy.master_volume == 1.0,
          "offline_copy：沒有處理器（呼叫端掛全新的）、主音量 1.0")
    check(copy._tracks["vocal"].samples is live._tracks["vocal"].samples, "音軌資料共用（不複製）")
    add_effects(copy)
    render_to_file(copy, str(tmp / "copy.wav"), wav32)
    check(live.position_seconds() == 1.5 and all(getattr(live._tracks["vocal"], k) is v for k, v in procs.items()),
          "匯出之後原本的引擎位置（1.5s）、處理器都沒變")
    plugin = FakeDelayPlugin(64)
    live.add_vst("vocal", VST_KEY_PREFIX + "p", VstProcessor(plugin, SR))
    live.seek(0.5)
    live._mix_block(512)
    live._position += 512
    live._mix_block(512)  # 位置連續 → 不會重置
    before = plugin.resets
    live.invalidate_continuity()
    live._position += 512
    live._mix_block(512)
    check(plugin.resets == before + 1, f"invalidate_continuity → 下一個 block 重置插件（{before} → {plugin.resets}）")


# ── B. 真實視窗 ──────────────────────────────────────

def pump(ms: int) -> None:
    """等真實時間：用 QEventLoop（放 GIL，背景匯出執行緒才跑得動；QTest.qWait 等待時不放 GIL）。"""
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def wait_until(pred, timeout_ms: int = 60000) -> bool:
    waited = 0
    while waited < timeout_ms:
        if pred():
            return True
        pump(50)
        waited += 50
    return pred()


def loaded(name: str, samples: np.ndarray) -> LoadedAudio:
    return LoadedAudio(path=f"C:/fake/{name}.wav", filename=f"{name}.wav", sample_rate=SR, channels=2,
                       duration_sec=len(samples) / SR, envelope=_build_envelope(samples, 400), samples=samples)


def part_b(tmp: Path) -> None:
    from ui.pages import export_dialog
    from ui.pages.mix_page import SETTINGS_EXPORT_DIR, SETTINGS_EXPORT_FORMAT, MixPage

    SHOTS.mkdir(exist_ok=True)
    settings = QSettings(str(tmp / "settings.ini"), QSettings.Format.IniFormat)
    out_dir = tmp / "我的匯出"
    out_dir.mkdir()
    page = MixPage(settings=settings)
    page.resize(1460, 960)
    page.show()
    QTest.qWaitForWindowExposed(page)
    page._project_name_input.setText("測試:專案?")
    page._project_name_auto = False

    print("\n[8] 按鈕位置與狀態")
    save, export = page._save_button, page._export_button
    sg, eg = save.geometry(), export.geometry()
    check(export.parent() is save.parent() and eg.left() > sg.right() and abs(eg.center().y() - sg.center().y()) <= 1,
          f"「匯出音訊」在「儲存專案」右邊、同一排（{sg.right()} → {eg.left()}）")
    check(export.text().endswith("匯出音訊") and export.width() >= export.sizeHint().width(), f"文字完整（{export.text()}）")
    check(not export.isEnabled() and "開始混音" in export.toolTip(), "Step1：不能按，tooltip 說要先開始混音")
    page._audio = {"instrumental": loaded("inst", instrumental(8.0)), "vocal": loaded("vox", vocal(4.0))}
    page._refresh_all()
    check(not export.isEnabled(), "Step1 兩軌都載入了也不能按（引擎還沒照這兩軌建）")
    page._on_start_mixing()
    pump(100)
    ws = page._workspace
    eng = ws._engine
    esr = eng.sample_rate  # 引擎取樣率照使用者的設定（只讀不改）
    check(export.isEnabled() and "選擇存放位置" in export.toolTip(), "Step2：可以按")
    page.grab().save(str(SHOTS / "step2_top_row.png"))
    tabs = page._stage_tabs
    from ui import theme
    from ui.pages import mix_page as mp
    full = (mp._SAVE_BUTTON_DEFAULT_TEXT, mp._EXPORT_BUTTON_TEXT, mp._ANALYZE_BUTTON_TEXT)
    short = (mp._SAVE_BUTTON_SHORT_TEXT, mp._EXPORT_BUTTON_SHORT_TEXT, mp._ANALYZE_BUTTON_SHORT_TEXT)

    def top_texts() -> tuple:
        return save.text(), export.text(), page._analyze_button.text()

    check(top_texts() == full and page._project_name_input.width() == 220,
          f"寬的時候（1460）：完整文字 {top_texts()}、專案名稱 220")
    check(theme.BUTTON_ICONS or not any("💾" in t or "📤" in t or "🔍" in t for t in top_texts()),
          "按鈕不放圖示（theme.BUTTON_ICONS 關著，2026-11-30）")
    page.resize(1060, 720)  # 使用者的螢幕（1280×720、側邊欄展開）
    pump(200)
    arrows = tabs._left_arrow.isVisible() or tabs._right_arrow.isVisible()
    check(not arrows and tabs.width() >= tabs.sizeHint().width(),
          f"1060 寬：七個內建分頁全部看得到、不用捲（{tabs.width()} ≥ {tabs.sizeHint().width()}）")
    if theme.BUTTON_ICONS:
        # 2026-10-30 多了「混音分析」之後，1060 寬連短的文字也放不下（差 93px）→ 三顆按鈕只剩圖示、tooltip 有名稱
        narrow_ok = top_texts() == ("💾", "📤", "🔍") and 140 <= page._project_name_input.width() < 220
        narrow_msg = "按鈕只剩圖示"
    else:
        # 按鈕不放圖示：沒有「只剩圖示」那一級，放不下就把分頁搬到下面一行（跟字體放大時一樣）
        narrow_ok = top_texts() in (full, short) and (page.tabs_on_own_row() or top_texts() == short)
        narrow_msg = f"按鈕 {top_texts()}、分頁{'在下面一行' if page.tabs_on_own_row() else '在同一排'}"
    check(narrow_ok and save.toolTip() in ("儲存專案", "") and export.toolTip().startswith("匯出音訊")
          and page._analyze_button.toolTip().startswith("混音分析"),
          f"1060 寬：{narrow_msg}（tooltip 有名稱）、專案名稱 {page._project_name_input.width()}")
    check(all(b.width() >= b.sizeHint().width() for b in (save, export, page._analyze_button)), "1060 寬：按鈕文字沒被切")
    bar = page.findChild(QScrollArea, "mixScroll").horizontalScrollBar()
    check(bar.maximum() == 0, "1060 寬：整頁沒有橫向捲軸")
    page.grab().save(str(SHOTS / "step2_top_row_1060.png"))
    narrow_save = save.text()
    page._flash_save_button(theme.button_text("✅", "已儲存"), revert_ms=50)
    pump(150)
    check(save.text() == narrow_save == page._save_label(), f"窄的時候存檔後恢復成原本的文字（{narrow_save}）")
    page.resize(1230, 960)
    pump(200)
    check(top_texts() == short if theme.BUTTON_ICONS else top_texts() in (full, short),
          f"中間寬度（1230）：{top_texts()}")
    page.resize(1460, 960)
    pump(200)
    check(top_texts() == full and page._project_name_input.width() == 220, "再放寬 → 恢復完整文字")

    # 改一些參數（跟使用者在介面上調一樣）
    ws._headers["vocal"].set_volume_db(-3)
    ws._lanes["vocal"].set_offset(1.0)
    ws._on_offset_changed("vocal", 1.0)
    ws._reverb_panel.apply_saved_params(ReverbParams(reverb_type="hall", amount=0.4))
    ws._saturation_panel.apply_saved_params(SaturationParams(tube=0.5, tape=0.2))

    print("\n[9] 按「匯出音訊」→ 選位置 → 進度 → 完成")
    asked = []
    answers = [(str(out_dir / "混音"), format_by_key("wav24").file_filter)]

    def fake_dialog(default_path, filters, selected):
        asked.append((default_path, filters, selected))
        return answers.pop(0) if answers else ("", "")

    page._get_save_file_name = fake_dialog
    eng.master_volume = 0.0  # 真的開串流、但不出聲（只改這次的引擎）
    eng.seek(2.0)
    ws._on_play_toggle(True)
    pump(300)
    was_playing = eng.is_playing()
    if not was_playing:
        print(f"  [SKIP] 無法開啟輸出裝置，略過「匯出前先暫停」（{ws._transport._error_label.text()}）")
    QTest.mouseClick(export, Qt.MouseButton.LeftButton)
    pos_before = eng.position_seconds()  # 暫停在這裡
    if was_playing:
        check(not eng.is_playing() and "播放" in ws._transport._play_btn.text(),
              f"按下去先暫停播放（停在 {pos_before:.2f}s）")
    default_path, filters, selected = asked[0]
    check(Path(default_path).name == "測試_專案_.wav" and selected == format_by_key("wav24").file_filter,
          f"預設檔名＝專案名稱（清掉不能用的字元）、格式 WAV 24-bit（{Path(default_path).name}）")
    check(filters.count(";;") == len(EXPORT_FORMATS) - 1, f"格式選單有 {len(EXPORT_FORMATS)} 種")
    dlg = page._export_dialog
    check(dlg is not None and dlg.isVisible() and not export.isEnabled(), "進度視窗開著、匯出按鈕停用")
    check(dlg is not None and dlg.windowModality() == Qt.WindowModality.WindowModal, "進度視窗擋住其他操作（modal）")
    wait_until(lambda: dlg._bar.value() > 0, 20000)
    dlg.grab().save(str(SHOTS / "progress_dialog.png"))
    check(dlg._bar.value() > 0 and "%" in dlg._status_label.text(), f"進度：{dlg._status_label.text()}")
    ok = wait_until(lambda: page._export_thread is None, 120000)
    check(ok, "匯出完成")
    result_dlg = page._export_result_dialog
    check(result_dlg is not None and result_dlg.isVisible() and result_dlg.result is not None, "完成視窗")
    pump(150)
    if result_dlg is not None:
        result_dlg.grab().save(str(SHOTS / "result_dialog.png"))
    final = out_dir / "混音.wav"
    check(final.is_file() and not list(out_dir.glob("*.part")), f"檔案寫好了（{final.name}，補上了副檔名），沒有暫存檔")
    check(export.isEnabled() and page._export_dialog is None and not (shiboken6.isValid(dlg) and dlg.isVisible()),
          "進度視窗關了、按鈕恢復")
    check(eng.position_seconds() == pos_before, f"播放位置沒變（{pos_before:.2f}s）")
    check(all(t.tail_next_pos is None for t in eng._tracks.values()), "下一次播放會先清掉有尾巴的處理器")
    # 內容＝目前的混音：同一個狀態再建一次匯出引擎、輸出浮點比對
    ref_path = tmp / "ui_ref.wav"
    render_to_file(ws.build_export_engine(), str(ref_path), format_by_key("wav32f"))
    got, ref = read(final), read(ref_path)
    d = float(np.abs(got - ref).max()) if got.shape == ref.shape else float("inf")
    check(d < 1e-6, f"內容＝目前的混音（音量 -3dB、偏移 1s、HALL 0.4、飽和；24-bit 量化差 {d:.1e}）")
    vox_start = int(round(1.0 * esr))
    inst_only = resample_linear(instrumental(8.0), SR, esr)[:vox_start]
    before = float(np.abs(got[:vox_start] - inst_only).max())
    after = float(np.abs(got[vox_start:vox_start + esr] - resample_linear(instrumental(8.0), SR, esr)[vox_start:vox_start + esr]).max())
    check(before < 1e-5 and after > 0.05, f"1 秒之前只有伴奏（差 {before:.1e}）、之後有人聲（偏移有套用）")
    check(str(settings.value(SETTINGS_EXPORT_DIR)) == str(out_dir) and settings.value(SETTINGS_EXPORT_FORMAT) == "wav24",
          "記住這次的資料夾、格式（寫在測試的暫存 ini）")
    revealed = []
    orig_reveal = export_dialog.reveal_in_explorer
    export_dialog.reveal_in_explorer = revealed.append
    QTest.mouseClick(result_dlg.reveal_button, Qt.MouseButton.LeftButton)
    export_dialog.reveal_in_explorer = orig_reveal
    check(revealed == [str(final)] and not result_dlg.isVisible(), "「開啟所在資料夾」→ 選到這個檔案、視窗關掉")

    print("\n[10] 第二次匯出：預設＝上次的資料夾／格式；補副檔名撞到既有檔案")
    answers.append((str(out_dir / "mp3版"), format_by_key("mp3").file_filter))
    QTest.mouseClick(export, Qt.MouseButton.LeftButton)
    check(Path(asked[-1][0]).parent == out_dir and asked[-1][2] == format_by_key("wav24").file_filter,
          "預設資料夾＝上次的、格式＝上次的")
    wait_until(lambda: page._export_thread is None, 120000)
    mp3_path = out_dir / "mp3版.mp3"
    check(mp3_path.is_file() and settings.value(SETTINGS_EXPORT_FORMAT) == "mp3", "MP3 匯出，記住 MP3")
    page._export_result_dialog.accept()
    confirms = []
    import ui.widgets as widgets_mod
    orig_confirm = widgets_mod.confirm_dialog
    widgets_mod.confirm_dialog = lambda *a, **k: (confirms.append(a[1]), False)[1]
    answers.append((str(out_dir / "混音"), format_by_key("wav24").file_filter))
    mtime = final.stat().st_mtime_ns
    QTest.mouseClick(export, Qt.MouseButton.LeftButton)
    widgets_mod.confirm_dialog = orig_confirm
    check(confirms and "混音.wav" in confirms[0] and page._export_thread is None and final.stat().st_mtime_ns == mtime,
          "補上 .wav 之後撞到既有檔案 → 再問一次；選不要 → 不匯出、原檔不動")

    print("\n[11] 取消、失敗、關 App 時還在匯出")
    eng.load_track("instrumental", instrumental(60.0), SR)  # 長一點，才來得及按取消
    answers.append((str(out_dir / "取消.wav"), format_by_key("wav24").file_filter))
    QTest.mouseClick(export, Qt.MouseButton.LeftButton)
    dlg = page._export_dialog
    wait_until(lambda: dlg._bar.value() > 0, 20000)
    QTest.mouseClick(dlg._cancel_button, Qt.MouseButton.LeftButton)
    check("取消" in dlg._status_label.text() and not dlg._cancel_button.isEnabled(), "按取消 → 「正在取消…」、按鈕停用")
    ok = wait_until(lambda: page._export_thread is None, 20000)
    check(ok and page._export_dialog is None and not (shiboken6.isValid(dlg) and dlg.isVisible()),
          "背景停下來之後視窗才關")
    check(not (out_dir / "取消.wav").exists() and not list(out_dir.glob("*.part")), "取消 → 沒有檔案、沒有暫存檔")
    check(page._export_result_dialog is None or not page._export_result_dialog.isVisible(), "取消不跳完成視窗")
    answers.append((str(tmp / "沒有這個資料夾" / "x.wav"), format_by_key("wav24").file_filter))
    QTest.mouseClick(export, Qt.MouseButton.LeftButton)
    wait_until(lambda: page._export_thread is None, 20000)
    fail = page._export_result_dialog
    check(fail is not None and fail.isVisible() and fail.result is None and fail.reveal_button is None,
          "資料夾不存在 → 失敗視窗（沒有「開啟所在資料夾」）")
    if fail is not None:
        pump(150)
        fail.grab().save(str(SHOTS / "failure_dialog.png"))
        from PySide6.QtCore import QRect
        from PySide6.QtGui import QFontMetrics
        from PySide6.QtWidgets import QLabel
        msg = next(lb for lb in fail.findChildren(QLabel) if "找不到" in lb.text())
        br = QFontMetrics(msg.font()).boundingRect(QRect(0, 0, msg.width(), 10000), Qt.TextFlag.TextWordWrap,
                                                   msg.text())
        check(br.width() <= msg.width() and br.height() <= msg.height() + 2,
              f"錯誤訊息裡的長路徑會換行、整段放得下（需要 {br.width()}×{br.height()}，有 {msg.width()}×{msg.height()}）")
        fail.accept()
    answers.append((str(out_dir / "關掉.wav"), format_by_key("wav24").file_filter))
    QTest.mouseClick(export, Qt.MouseButton.LeftButton)
    wait_until(lambda: page._export_dialog is not None and page._export_dialog._bar.value() > 0, 20000)
    page.shutdown()
    check(page._export_thread is None and not (out_dir / "關掉.wav").exists() and not list(out_dir.glob("*.part")),
          "匯出中關 App（shutdown）→ 停下來、沒有留下檔案")
    page.close()

    print("\n[12] 真的 VST（Dragonfly Plate Reverb）")
    if not PLATE.exists():
        print("  [SKIP] 沒有 tools/test_plugins/DragonflyPlateReverb.vst3")
        return
    page = MixPage(settings=settings)
    page.resize(1460, 960)
    page.show()
    QTest.qWaitForWindowExposed(page)
    page._audio = {"instrumental": loaded("inst", instrumental(4.0, 0.0)), "vocal": loaded("vox", vocal(2.0))}
    page._on_start_mixing()
    ws = page._workspace
    key = ws.add_vst(VstInfo(path=str(PLATE)))
    answers.append((str(out_dir / "plate"), format_by_key("wav32f").file_filter))
    page._get_save_file_name = fake_dialog
    QTest.mouseClick(page._export_button, Qt.MouseButton.LeftButton)
    wait_until(lambda: page._export_thread is None, 60000)
    page._export_result_dialog.accept()
    wet = read(out_dir / "plate.wav")
    esr = ws._engine.sample_rate
    vox_end = 2 * esr
    tail_energy = float(np.abs(wet[vox_end + esr // 10:]).max()) if len(wet) > vox_end + esr // 10 else 0.0
    check(tail_energy > 1e-3, f"人聲結束之後還有 Plate 的殘響（{20 * np.log10(max(tail_energy, 1e-12)):.0f} dBFS）")
    check(ws._engine._tracks["vocal"].tail_next_pos is None, "匯出完：下一次播放會先重置插件")
    ws._vsts[key].panel.set_enabled_silent(False)
    ws._on_vst_enabled(key, False)
    answers.append((str(out_dir / "plate_off"), format_by_key("wav32f").file_filter))
    QTest.mouseClick(page._export_button, Qt.MouseButton.LeftButton)
    wait_until(lambda: page._export_thread is None, 60000)
    page._export_result_dialog.accept()
    off = read(out_dir / "plate_off.wav")
    check(len(off) == ws._engine.total_frames() and float(np.abs(off[vox_end + esr // 10:]).max()) < 1e-4,
          f"VST 關掉（旁通）→ 沒有殘響、長度＝全曲（{len(off) / esr:.2f}s）")
    page.shutdown()
    page.close()


if __name__ == "__main__":
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    font = QFont(theme.FONT_FAMILY)
    font.setPixelSize(14)
    app.setFont(font)
    tmp = Path(tempfile.mkdtemp(prefix="mixmentor_export_"))
    try:
        part_a(tmp)
        part_b(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n截圖：{SHOTS}")
    if _fails:
        print(f"❌ {len(_fails)} 項失敗")
        for f in _fails:
            print("   -", f)
        sys.exit(1)
    print("✅ 全部通過")
