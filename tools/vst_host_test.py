"""VST 偵測／載入／處理器／引擎處理順序的測試（不開視窗）。在專案根目錄執行：
    python tools/vst_host_test.py     (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

用 `tools/test_plugins/` 裡的兩個真的 VST3（Dragonfly Plate Reverb／Early Reflections）：
1. 找檔案：VST3 bundle、PE 標頭判斷 32／64 位元、沒有 VSTPluginMain 的 DLL 不算 VST2
2. 子行程掃描：名稱／廠商／類別／參數數；快取（第二次不開子行程）；壞檔案＝載入失敗；
   假的掃描程式模擬「當機」「卡住」→ 那個插件標成當機／逾時，其他照樣掃完
3. 載入＋`VstProcessor`：輸出形狀、開關（關＝原樣通過、開→關→開不爆音）、尾巴偵測、
   插件少回傳樣本（延遲）時補零對齊、插件丟例外時自動旁通
4. 存檔：`capture_state()`／`restore_state()` 換一個新實體也還原參數
5. 引擎：VST 輸出＝單獨跑插件（逐 sample）、處理順序真的會改變結果、`set_chain_order()` 清洗、
   人聲結束後 VST 殘響尾巴繼續響、seek 清掉舊尾巴、只有 VST 尾巴時播完「尾巴一安靜就停」、
   多執行緒壓力（callback 全速跑＋UI 執行緒狂換順序／加減 VST）
"""
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from ui import vst_host  # noqa: E402
from ui.playback_engine import BUILTIN_CHAIN, END_BUFFER_SEC, PlaybackEngine  # noqa: E402
from ui.vst_host import (  # noqa: E402
    STATUS_CRASHED,
    STATUS_FAILED,
    STATUS_OK,
    STATUS_TIMEOUT,
    FoundFile,
    VstProcessor,
    capture_state,
    find_plugin_files,
    load_plugin,
    restore_state,
    scan_plugins,
)

PLUGINS = ROOT / "tools" / "test_plugins"
PLATE = PLUGINS / "DragonflyPlateReverb.vst3"
EARLY = PLUGINS / "DragonflyEarlyReflections.vst3"
SR = 44100
BLOCK = 512
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def noise(n: int, amp: float = 0.05, seed: int = 0) -> np.ndarray:
    return (np.random.default_rng(seed).standard_normal((n, 2)) * amp).astype(np.float32)


class FakePlugin:
    """假插件：輸出＝輸入×gain＋offset；可以模擬延遲（像 pedalboard 對有延遲的插件那樣：第一次
    少回傳 `short_first` 個樣本，那幾個樣本留在插件裡，之後每次都晚這麼多吐出來）或丟例外。"""

    def __init__(self, gain=1.0, offset=0.0, short_first=0, raise_after=None):
        self.gain, self.offset, self.short_first, self.raise_after = gain, offset, short_first, raise_after
        self.calls = 0
        self.resets = 0
        self.reported_latency_samples = short_first
        self._held = None

    def process(self, x, sr, buffer_size=8192, reset=False):
        self.calls += 1
        if self.raise_after is not None and self.calls > self.raise_after:
            raise RuntimeError("boom")
        y = x * self.gain + self.offset
        if not self.short_first:
            return y
        if self._held is not None:
            y = np.concatenate([self._held, y], axis=1)
        n = x.shape[1] if self._held is not None else x.shape[1] - self.short_first
        self._held = y[:, n:]
        return y[:, :n]

    def reset(self):
        self.resets += 1


def main() -> None:
    check(vst_host.VST_HOST_AVAILABLE, f"pedalboard 可以 import（{vst_host.VST_HOST_ERROR or 'OK'}）")
    check(PLATE.is_dir() and EARLY.is_dir(), "測試插件存在（tools/test_plugins）")

    # ── 1. 找檔案 ──
    print("\n── 1. 找檔案 ──")
    found = find_plugin_files([PLUGINS], [])
    paths = sorted(Path(f.path).name for f in found)
    check(paths == ["DragonflyEarlyReflections.vst3", "DragonflyPlateReverb.vst3"] and all(f.fmt == "VST3" for f in found),
          f"VST3 bundle 找到兩個、不往 bundle 裡面找（{paths}）")
    sys32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "kernel32.dll"
    wow = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "SysWOW64" / "kernel32.dll"
    m64, ex64 = vst_host._pe_info(sys32)
    check(m64 == 0x8664 and "CreateFileW" in ex64 and "VSTPluginMain" not in ex64,
          "PE 標頭：System32\\kernel32.dll 是 64 位元、匯出表讀得到、不是 VST2")
    if wow.is_file():
        m32, _ = vst_host._pe_info(wow)
        check(m32 == 0x14C, "PE 標頭：SysWOW64\\kernel32.dll 是 32 位元")
    tmp = Path(tempfile.mkdtemp(prefix="mixmentor_vst_test_"))
    fake_vst2_dir = tmp / "vst2"
    fake_vst2_dir.mkdir()
    (fake_vst2_dir / "not_a_plugin.dll").write_bytes(sys32.read_bytes()[:4096])
    check(not find_plugin_files([], [fake_vst2_dir]), "VST2 資料夾裡沒有匯出 VSTPluginMain 的 DLL 不算插件")

    # ── 2. 掃描（子行程）＋快取 ──
    print("\n── 2. 子行程掃描＋快取 ──")
    cache = tmp / "cache.json"
    t0 = time.perf_counter()
    infos = scan_plugins(found, cache_path=cache)
    t_scan = time.perf_counter() - t0
    by_name = {i.name: i for i in infos}
    plate = by_name.get("Dragonfly Plate Reverb")
    early = by_name.get("Dragonfly Early Reflections")
    check(plate is not None and early is not None, f"掃到兩個插件（{sorted(by_name)}，{t_scan:.2f}s）")
    if plate is None:
        print("找不到測試插件，後面的測試無法進行")
        sys.exit(1)
    check(plate.status == STATUS_OK and plate.vendor == "Michael Willis" and "Reverb" in plate.category
          and not plate.is_instrument, f"Plate：可用、廠商／類別正確（{plate.vendor}／{plate.category}）")
    check(plate.num_params == 9, f"Plate：可自動化參數 9 個（內部的 Buffer Size／Sample Rate 不算）→ {plate.num_params}")
    check(plate.load_path.endswith(os.path.join("x86_64-win", "DragonflyPlateReverb.vst3")),
          "實際載入路徑是 bundle 裡的檔案（pedalboard 直接載 bundle 會失敗）")
    orig_worker = vst_host.run_scan_worker
    vst_host.run_scan_worker = lambda *a, **k: (_ for _ in ()).throw(AssertionError("不該再開子行程"))
    try:
        t0 = time.perf_counter()
        cached = scan_plugins(found, cache_path=cache)
        t_cached = time.perf_counter() - t0
        check(sorted(i.name for i in cached) == sorted(i.name for i in infos) and t_cached < 0.5,
              f"第二次用快取、不開子行程（{t_cached * 1000:.0f}ms）")
    except AssertionError as exc:
        check(False, f"快取沒生效：{exc}")
    finally:
        vst_host.run_scan_worker = orig_worker
    bogus = tmp / "bogus.vst3"
    bogus.write_bytes(os.urandom(4096))
    bad = scan_plugins([FoundFile(str(bogus), "VST3")], cache_path=None)
    check(len(bad) == 1 and bad[0].status == STATUS_FAILED and bad[0].error, f"壞檔案：載入失敗＋錯誤訊息（{bad[0].error[:60]}）")

    # 假的掃描程式：path 含 crash → 子行程直接結束；含 hang → 卡住
    fake_worker = tmp / "fake_worker.py"
    fake_worker.write_text(
        "import json, os, sys, time\n"
        "req = json.loads(sys.stdin.readline())\n"
        "for p in req['paths']:\n"
        "    print(json.dumps({'event': 'start', 'path': p}), flush=True)\n"
        "    if 'crash' in p: os._exit(3)\n"
        "    if 'hang' in p: time.sleep(60)\n"
        "    print(json.dumps({'event': 'result', 'path': p, 'plugins': [{'plugin_name': p, 'name': os.path.basename(p)}]}), flush=True)\n"
        "print(json.dumps({'event': 'done'}), flush=True)\n",
        encoding="utf-8",
    )
    orig = vst_host._SCAN_WORKER
    vst_host._SCAN_WORKER = fake_worker
    try:
        t0 = time.perf_counter()
        res = vst_host.run_scan_worker(["a.vst3", "crash.vst3", "b.vst3", "hang.vst3", "c.vst3"], timeout_sec=1.5)
        dt = time.perf_counter() - t0
    finally:
        vst_host._SCAN_WORKER = orig
    check(res.get("crash.vst3", {}).get("status") == STATUS_CRASHED, "掃描程式當掉：那個插件標成「掃描時當機」")
    check(res.get("hang.vst3", {}).get("status") == STATUS_TIMEOUT, "插件卡住：超過時限標成「逾時」")
    check(all("plugins" in res.get(p, {}) for p in ("a.vst3", "b.vst3", "c.vst3")) and dt < 10,
          f"其他插件照樣掃完（重開子行程接著掃，{dt:.1f}s）")

    # ── 3. 載入＋VstProcessor ──
    print("\n── 3. 載入＋VstProcessor ──")
    plugin = load_plugin(plate.path, plate.plugin_name, plate.load_path)
    proc = VstProcessor(plugin, SR)
    x = noise(BLOCK)
    y = proc.process(x)
    check(y.shape == (BLOCK, 2) and y.dtype == np.float32 and np.isfinite(y).all(), "輸出 (frames, 2) float32、沒有 NaN")
    check(not np.allclose(y, x), "Plate 有改變聲音（不是直通）")
    proc.enabled = False
    y_fade = proc.process(x)
    y_off = proc.process(x)
    check(np.array_equal(y_off, x), "關掉之後：原樣通過（bit-exact）")
    check(not np.array_equal(y_fade, x) and np.abs(y_fade[-1] - x[-1]).max() < 1e-6,
          "開→關那個 block 交叉淡化（結尾已經是乾訊號）")
    proc.enabled = True
    resets_before = proc._was_on
    y_on = proc.process(x)
    check(not resets_before and np.abs(y_on[0] - x[0]).max() < 1e-3 and not np.allclose(y_on[-1], x[-1]),
          "關→開那個 block 從乾訊號淡入（開頭≈乾、結尾＝濕，不爆音）")
    # 尾巴：衝擊後餵零，尾巴先 active、整段安靜之後 inactive
    plugin.decay_s = 0.5
    proc.reset()
    imp = np.zeros((BLOCK, 2), np.float32)
    imp[0] = 0.5
    proc.process(imp)
    zeros = np.zeros((BLOCK, 2), np.float32)
    proc.process(zeros)
    check(proc.tail_active(), "衝擊之後尾巴還在響：tail_active=True")
    for _ in range(int(20 * SR / BLOCK)):
        out = proc.process(zeros)
        if not proc.tail_active():
            break
    check(not proc.tail_active(), "尾巴響完、安靜 0.5 秒後：tail_active=False")
    # 延遲：插件第一次少回傳 100 個樣本 → 補零，整體＝輸入延遲 100
    fake = FakePlugin(short_first=100)
    fproc = VstProcessor(fake, SR)
    sig = noise(BLOCK * 6, seed=3)
    out = np.concatenate([fproc.process(sig[i:i + BLOCK]) for i in range(0, len(sig), BLOCK)])
    check(np.array_equal(out[100:], sig[:-100]) and np.all(out[:100] == 0), "插件少回傳樣本：前面補零、之後對齊（延遲 100 個樣本）")
    # 例外：自動旁通
    boom = VstProcessor(FakePlugin(raise_after=2), SR)
    for _ in range(2):
        boom.process(x)
    y_err = boom.process(x)
    check(boom.error == "boom" and np.array_equal(y_err, x) and not boom.tail_active(),
          "插件丟例外：記下錯誤、原樣通過、callback 不會掛掉")

    # ── 4. 存檔 ──
    print("\n── 4. 存檔（capture／restore）──")
    p1 = load_plugin(plate.path, plate.plugin_name, plate.load_path)
    p1.parameters["decay_s"].raw_value = 0.5
    p1.parameters["algorithm"].raw_value = 1.0
    p1.parameters["wet_level"].raw_value = 0.37
    VstProcessor(p1, SR).process(x)
    data = capture_state(p1)
    p2 = load_plugin(plate.path, plate.plugin_name, plate.load_path)
    restore_state(p2, data)
    check(abs(p2.decay_s - p1.decay_s) < 1e-3 and p2.algorithm == "Tank" and abs(p2.wet_level - p1.wet_level) < 0.01,
          f"新實體還原參數（decay {p2.decay_s:.2f}s、{p2.algorithm}、wet {p2.wet_level:.0f}%）")
    p3 = load_plugin(plate.path, plate.plugin_name, plate.load_path)
    restore_state(p3, {"identifier": "別的插件", "state": data["state"], "params": {"decay_s": 0.5, "nope": 1}})
    check(abs(p3.decay_s - p1.decay_s) < 1e-3, "identifier 不同：不套插件 state，但參數照樣套（不認得的參數略過）")

    # ── 5. 引擎 ──
    print("\n── 5. 引擎：處理順序＋VST ──")

    def make_engine(seconds: float = 2.0, vocal_amp: float = 0.05) -> PlaybackEngine:
        eng = PlaybackEngine(sample_rate=SR, blocksize=BLOCK)
        eng.load_track("vocal", noise(int(seconds * SR), vocal_amp, seed=7), SR)
        return eng

    eng = make_engine()
    ref_plugin = load_plugin(plate.path, plate.plugin_name, plate.load_path)
    eng_plugin = load_plugin(plate.path, plate.plugin_name, plate.load_path)
    eng.add_vst("vocal", "vst:aaaa0001", VstProcessor(eng_plugin, SR))
    check(eng.chain_order("vocal") == BUILTIN_CHAIN + ("vst:aaaa0001",), "add_vst：加在處理順序最後")
    ref = VstProcessor(ref_plugin, SR)
    vocal = eng._tracks["vocal"].samples
    same = True
    for i in range(20):
        got = eng._mix_block(BLOCK)
        want = ref.process(vocal[i * BLOCK:(i + 1) * BLOCK].copy())
        same &= np.allclose(got, want, atol=1e-6)
        eng._position += BLOCK
    check(same, "引擎輸出＝單獨跑同一個插件（沒有其他效果器時）")

    eng = make_engine()
    eng.add_vst("vocal", "vst:mul", VstProcessor(FakePlugin(gain=2.0), SR))
    eng.add_vst("vocal", "vst:add", VstProcessor(FakePlugin(offset=0.1), SR))
    a = eng._mix_block(BLOCK).copy()
    eng.set_chain_order("vocal", ["vst:add", "vst:mul"])
    order = eng.chain_order("vocal")
    check(order[:2] == ("vst:add", "vst:mul") and set(order) == set(BUILTIN_CHAIN) | {"vst:add", "vst:mul"},
          "set_chain_order：照指定排、漏掉的內建處理器補在後面")
    b = eng._mix_block(BLOCK).copy()
    v = eng._tracks["vocal"].samples[:BLOCK]
    check(np.allclose(a, v * 2 + 0.1, atol=1e-6) and np.allclose(b, (v + 0.1) * 2, atol=1e-6),
          "處理順序真的改變結果：×2→+0.1 vs +0.1→×2")
    eng.set_chain_order("vocal", ["bogus", "vst:mul", "vst:mul", "eq"])
    check(eng.chain_order("vocal")[:2] == ("vst:mul", "eq") and "bogus" not in eng.chain_order("vocal")
          and len(eng.chain_order("vocal")) == len(BUILTIN_CHAIN) + 2, "不認得的 key 丟掉、重複的只留一個")
    eng.remove_vst("vocal", "vst:mul")
    check("vst:mul" not in eng.chain_order("vocal") and "vst:mul" not in eng._tracks["vocal"].vsts, "remove_vst：順序和處理器都拿掉")

    # 尾巴：人聲 0.5s，VST 殘響 decay 3s → 人聲結束後還在響；seek 回去清掉舊尾巴
    eng = make_engine(seconds=0.5, vocal_amp=0.2)
    tail_plugin = load_plugin(plate.path, plate.plugin_name, plate.load_path)
    tail_plugin.decay_s = 3.0
    tail_plugin.dry_level = 0.0
    tail_plugin.wet_level = 100.0
    tproc = VstProcessor(tail_plugin, SR)
    eng.add_vst("vocal", "vst:tail", tproc)
    levels = []
    for _ in range(int(1.5 * SR / BLOCK)):
        levels.append(float(np.abs(eng._mix_block(BLOCK)).max()))
        eng._position += BLOCK
    after = levels[int(0.7 * SR / BLOCK):]
    check(max(after) > 1e-3, f"人聲播完之後 VST 殘響尾巴繼續響（0.7~1.5s 峰值 {max(after):.4f}）")
    resets = []
    orig_reset = tproc.reset
    tproc.reset = lambda: (resets.append(1), orig_reset())
    eng.seek(0.1)
    eng._mix_block(BLOCK)
    check(resets, "seek（位置不連續）：VST 被 reset，舊尾巴不會串進新位置")

    # 播到結尾：只有 VST（沒有尾巴的類型）→ 尾巴一安靜就停，不必等滿 5 秒
    class _Status:
        output_underflow = False

    def run_to_end(eng: PlaybackEngine, limit: int = 2000) -> int:
        out = np.zeros((BLOCK, 2), np.float32)
        n = 0
        try:
            while n < limit:
                eng._callback(out, BLOCK, None, _Status())
                n += 1
        except Exception as exc:  # sd.CallbackStop
            if type(exc).__name__ != "CallbackStop":
                raise
        return n

    eng = make_engine(seconds=1.0)
    eng.set_reverb_params("vocal", None)
    eng.add_vst("vocal", "vst:eq", VstProcessor(FakePlugin(gain=0.5), SR))
    eng._playing = True
    n = run_to_end(eng)
    secs = n * BLOCK / SR
    check(1.0 <= secs < 1.0 + END_BUFFER_SEC - 3, f"只有沒尾巴的 VST：播完 ~0.5 秒後就停（{secs:.2f}s，不是 {1 + END_BUFFER_SEC:.0f}s）")
    eng = make_engine(seconds=1.0, vocal_amp=0.2)
    eng.add_vst("vocal", "vst:tail", VstProcessor(tail_plugin, SR))
    tail_plugin.reset()
    eng._playing = True
    n = run_to_end(eng)
    secs = n * BLOCK / SR
    check(secs > 2.0, f"VST 殘響（decay 3s）：播完之後等尾巴響完才停（{secs:.2f}s）")

    # 多執行緒壓力
    print("\n── 6. 多執行緒壓力 ──")
    eng = make_engine(seconds=3.0)
    eng.add_vst("vocal", "vst:p1", VstProcessor(load_plugin(plate.path, plate.plugin_name, plate.load_path), SR))
    stop = threading.Event()
    errors: list[str] = []
    count = [0]

    def audio() -> None:
        while not stop.is_set():
            try:
                out = eng._mix_block(BLOCK)
                if not np.isfinite(out).all():
                    errors.append("NaN")
                eng._position = (eng._position + BLOCK) % (2 * SR)
                count[0] += 1
            except Exception as exc:  # noqa: BLE001
                errors.append(repr(exc))

    th = threading.Thread(target=audio, daemon=True)
    th.start()
    rng = np.random.default_rng(1)
    extra = load_plugin(early.path, early.plugin_name, early.load_path) if early else None
    t_end = time.perf_counter() + 4.0
    ops = 0
    while time.perf_counter() < t_end:
        keys = list(eng.chain_order("vocal"))
        rng.shuffle(keys)
        eng.set_chain_order("vocal", keys)
        if extra is not None:
            if "vst:p2" in eng.chain_order("vocal"):
                eng.remove_vst("vocal", "vst:p2")
            else:
                eng.add_vst("vocal", "vst:p2", VstProcessor(extra, SR))
        eng.vst_processor("vocal", "vst:p1").enabled = bool(rng.integers(0, 2))
        ops += 1
        time.sleep(0.002)
    stop.set()
    th.join()
    check(not errors and count[0] > 500, f"callback 全速跑 {count[0]} 次＋UI 執行緒換順序／加減 VST {ops} 次：沒有例外／NaN（{errors[:3]}）")

    test_latency_compensation()


class DelayPlugin:
    """假插件：輸出＝輸入延後 `latency` 個樣本、每次都回傳完整長度（跟 MAutoPitch 經過 pedalboard 串流
    處理時一樣：回報 1024、輸出就真的晚 1024，pedalboard 不補償）。"""

    def __init__(self, latency: int):
        self.reported_latency_samples = latency
        self._buf = np.zeros((2, latency), np.float32)

    def process(self, x, sr, buffer_size=8192, reset=False):
        ext = np.concatenate([self._buf, x], axis=1)
        self._buf = ext[:, x.shape[1]:]
        return ext[:, : x.shape[1]]

    def reset(self):
        self._buf[:] = 0


def _click_track(seconds: float, at: list[float], amp: float = 0.5) -> np.ndarray:
    x = np.zeros((int(seconds * SR), 2), np.float32)
    for t in at:
        x[int(t * SR)] = amp
    return x


def _peaks(y: np.ndarray, thresh: float = 0.05) -> list[int]:
    idx = np.where(np.abs(y[:, 0]) > thresh)[0]
    out: list[int] = []
    for i in idx:
        if not out or i - out[-1] > 50:
            out.append(int(i))
    return out


def test_latency_compensation() -> None:
    print("\n── 7. 延遲補償（PDC）──")
    lat = 1024
    clicks = _click_track(2.0, [0.5, 1.0])

    def engine_with(latency_plugin: bool, enabled: bool = True) -> PlaybackEngine:
        eng = PlaybackEngine(sample_rate=SR, blocksize=BLOCK)
        eng.load_track("instrumental", clicks, SR)  # 伴奏裡也有同一個聲音（像範例伴奏裡有原唱）
        eng.load_track("vocal", clicks, SR)
        if latency_plugin:
            proc = VstProcessor(DelayPlugin(lat), SR, enabled=enabled)
            eng.add_vst("vocal", "vst:lat", proc)
        return eng

    def render(eng: PlaybackEngine, seconds: float) -> np.ndarray:
        out = []
        for _ in range(int(seconds * SR / BLOCK)):
            out.append(eng._mix_block(BLOCK).copy())
            eng._position += BLOCK
        return np.concatenate(out)

    base = _peaks(render(engine_with(False), 1.5))
    eng = engine_with(True)
    y = render(eng, 1.5)
    got = _peaks(y)
    check(eng._pdc_frames == lat and abs(eng.plugin_latency_seconds() - lat / SR) < 1e-12,
          f"整體延遲＝VST 回報的延遲（{eng._pdc_frames} 樣本＝{eng.plugin_latency_seconds() * 1000:.1f}ms）")
    check(got == [b + lat for b in base] and abs(float(np.abs(y).max()) - 1.0) < 1e-6,
          f"人聲（經過 1024 延遲的 VST）跟伴奏對齊：每個聲音只出現一次、兩軌疊在同一點（{base} → {got}）")
    eng_off = engine_with(True, enabled=False)
    check(_peaks(render(eng_off, 1.5)) == got, "VST 旁通：時間點完全一樣（旁通時乾訊號也延遲，切換不會錯位）")
    eng = engine_with(True)
    render(eng, 0.2)
    eng.vst_processor("vocal", "vst:lat").enabled = False
    y_toggle = render(eng, 1.3)
    eng.vst_processor("vocal", "vst:lat").enabled = True
    check(_peaks(y_toggle) == [p - int(0.2 * SR // BLOCK) * BLOCK for p in got],
          "播放中按開關：聲音位置不變，不會冒出第二個")

    # seek：延遲線裡舊位置的聲音丟掉
    eng = engine_with(True)
    eng._position = int(0.5 * SR) - 256  # click 在這個 block 裡，還沒播出來就 seek 走
    eng._mix_block(BLOCK)
    eng.seek(1.5)
    after = render(eng, 0.3)
    check(not _peaks(after), "seek 之後：延遲線裡舊位置的聲音不會冒出來")

    # 播到結尾：延遲線裡最後一段要播完才停
    end_clicks = _click_track(1.0, [1.0 - 300 / SR])  # 結尾前 300 個樣本的 click
    eng = PlaybackEngine(sample_rate=SR, blocksize=BLOCK)
    eng.load_track("instrumental", end_clicks, SR)
    eng.load_track("vocal", end_clicks, SR)
    eng.add_vst("vocal", "vst:lat", VstProcessor(DelayPlugin(lat), SR))
    eng.set_reverb_params("vocal", None)

    class _Status:
        output_underflow = False

    eng._playing = True
    outs = []
    buf = np.zeros((BLOCK, 2), np.float32)
    try:
        for _ in range(400):
            eng._callback(buf, BLOCK, None, _Status())
            outs.append(buf.copy())
    except Exception as exc:  # sd.CallbackStop
        if type(exc).__name__ != "CallbackStop":
            raise
        outs.append(buf.copy())
    y_end = np.concatenate(outs)
    want = len(end_clicks) - 300 + lat
    check(_peaks(y_end) == [want], f"播到結尾：最後那個聲音（延遲之後在 {want}）有播出來、沒被截掉（{_peaks(y_end)}）")
    check(len(y_end) < len(end_clicks) + SR, f"播完延遲線就停（共 {len(y_end) / SR:.2f}s，不會多等 5 秒）")

    # 播放頭：照內容的位置（有延遲時 block 起點往前 1024）
    eng = engine_with(True)
    eng._playing = True
    eng._position = SR
    eng._callback(np.zeros((BLOCK, 2), np.float32), BLOCK, None, _Status())
    check(eng._audible[-1].start == SR - lat, "播放頭：已出聲時間軸記的是內容位置（block 起點 − 延遲）")

    # 真的 MAutoPitch（有裝才測）
    mp = Path(os.environ.get("CommonProgramFiles", r"C:\Program Files\Common Files")) / "VST3" / "MeldaProduction" / "Pitch Shift" / "MAutoPitch.vst3"
    if mp.exists():
        eng = engine_with(False)
        real = VstProcessor(load_plugin(str(mp), "MAutoPitch"), SR)
        eng.add_vst("vocal", "vst:mp", real)
        y = render(eng, 1.5)
        pk = _peaks(y, 0.2)
        check(real.latency_samples == 1024 and eng._pdc_frames == 1024 and all(abs(p - (b + 1024)) <= 2 for p, b in zip(pk, base)) and len(pk) == len(base),
              f"真的 MAutoPitch（延遲 {real.latency_samples}）：伴奏跟人聲對齊，每個聲音只出現一次（{pk}）")
    else:
        print("  [SKIP] 沒有安裝 MAutoPitch，略過真插件的對齊測試")

    print()
    if _fails:
        print(f"❌ {len(_fails)} 項失敗")
        for f in _fails:
            print("   -", f)
        sys.exit(1)
    print("✅ 全部通過")


if __name__ == "__main__":
    main()
