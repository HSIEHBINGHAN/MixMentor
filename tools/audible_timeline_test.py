"""播放引擎「已出聲」時間軸＋輸出延遲的單元／整合測試。在專案根目錄執行：
    python tools/audible_timeline_test.py     (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

涵蓋（見 `ui/playback_engine.py` 模組說明「顯示跟聲音同步」）：
1. `_record_audible()` 的出聲時間：MME 這種可信的 `outputBufferDacTime` 用量到的值；
   DirectSound 這種只回報零頭的改用 stream.latency；單元測試沒有 time_info → 用 stream.latency。
2. `_mix_block()` 收集的錶數值：只有這個 block 真的跑過的處理器才有欄位；靜音／不在範圍內
   的軌只有電平（MIN），沒有 GR 欄位。
3. `drain_audible_meters()`：還沒出聲的 block 不給；多個 block 取最大值；沒有新 block 時回傳
   目前正在出聲的 block（錶不閃）；最後一個 block 播完回傳 None。
4. `audible_position_seconds()`：剛開始（第一個 block 還在緩衝）停在起點；之後內插；播放中
   seek → 新位置的聲音出來之前停在目標；沒有時間軸＝引擎位置。
5. `is_output_active()`：播放中 True；自然播完、最後的 block 還沒出完聲之前 True；沒有 stream
   一律看 `_playing`。
6. 真的開（靜音）stream：輸出延遲有照 `output_latency_for()` 要求（遠低於舊的 'high'）；
   `raise_latency_if_underrun()` 在斷音 2 次以上時加大 1.5 倍並重開、位置不歸零、到上限就停。
"""
import sys
import time
from pathlib import Path
from types import SimpleNamespace

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

from ui.effects import Compressor1176Params, DeEsserParams, LA2AParams  # noqa: E402
from ui.playback_engine import (  # noqa: E402
    MAX_OUTPUT_LATENCY_SEC,
    METER_COMP_GR,
    METER_DEESS_GR,
    METER_DEESS_LEVEL,
    METER_LA2A_GR,
    METER_LEVEL,
    MIN_LEVEL_DB,
    PlaybackEngine,
    output_latency_for,
)

SR = 44100
BLK = 512
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def make_engine(seconds: float = 3.0) -> PlaybackEngine:
    n = int(seconds * SR)
    t = np.arange(n) / SR
    vocal = (0.5 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    eng = PlaybackEngine(sample_rate=SR, blocksize=BLK)
    eng.load_track("vocal", np.stack([vocal, vocal], 1), SR)
    eng.load_track("instrumental", np.zeros((n, 2), np.float32), SR)
    eng.set_compressor_params("vocal", Compressor1176Params())
    eng.set_deesser_params("vocal", DeEsserParams())
    eng.set_la2a_params("vocal", LA2AParams())
    return eng


def run_block(eng: PlaybackEngine, time_info=None):
    """跑一次 callback，回傳它記進時間軸的 block（播到結尾的 CallbackStop 也照樣記錄了）。"""
    out = np.zeros((BLK, 2), np.float32)
    try:
        eng._callback(out, BLK, time_info, None)
    except Exception as exc:  # noqa: BLE001
        if type(exc).__name__ != "CallbackStop":
            raise
    return eng._audible[-1]


def section(title: str) -> None:
    print(f"\n{title}")


def real_time_pacing(blocks, blk_sec: float) -> None:
    """測試直接連續呼叫 callback，block 之間只隔幾 ms（DSP 的時間），不像真實播放每個 block
    間隔 blocksize/sr。把出聲時間排回真實節奏，才能測「下一個 block 還沒開始出聲」這類情況。"""
    base = blocks[0].t
    for i, b in enumerate(blocks):
        b.t = base + i * blk_sec


def loop_section(blk_sec: float) -> None:
    """循環播放（`PlaybackEngine.loop`，2026-11-03 混音頁打開）：跨過結尾的 block 無縫接回開頭。"""
    section("7. 循環播放（loop）")
    rng = np.random.default_rng(3)
    n = int(0.5 * SR)
    inst = (0.1 * rng.standard_normal((n, 2))).astype(np.float32)
    vox = (0.1 * rng.standard_normal((n // 2, 2))).astype(np.float32)
    eng = PlaybackEngine(sample_rate=SR, blocksize=BLK)
    eng.master_volume = 1.0
    eng.load_track("instrumental", inst, SR)
    eng.load_track("vocal", vox, SR)
    eng.set_offset_sec("vocal", (n - n // 2) / SR)  # 人聲剛好播到全曲結尾
    check(eng.loop is False, "引擎預設不循環（單元測試、播到結尾的殘響緩衝照舊）")
    eng.loop = True
    total = n
    eng._position = total - 300
    out = np.zeros((BLK, 2), np.float32)
    eng._callback(out, BLK, None, None)  # 循環時不會 CallbackStop
    full = inst.copy()
    full[n - n // 2:] += vox
    want = np.concatenate([full[total - 300:], full[:BLK - 300]])
    check(np.allclose(out, want, atol=1e-6), "跨過結尾的 block：前 300 個樣本是結尾、後面接著開頭（無縫，逐樣本相同）")
    check(eng._position == BLK - 300 and eng.position_seconds() < 0.02,
          f"位置接回開頭（{eng._position} 個樣本），沒有自動停止（沒有 CallbackStop）")
    a, b = list(eng._audible)[-2:]
    check((a.start, a.frames, b.start, b.frames) == (total - 300, 300, 0, BLK - 300)
          and abs((b.t - a.t) - 300 / SR) < 1e-9, "時間軸記成兩段：結尾 300 個、開頭 212 個，第二段晚 300 個樣本出聲")
    check(eng.audible_position_seconds(b.t + 0.001) < 0.002, "接回去的那一刻起播放頭就在開頭")
    eng.seek(eng.total_seconds())
    eng._callback(out, BLK, None, None)
    check(np.allclose(out, full[:BLK], atol=1e-6) and eng._position == BLK, "停在結尾（seek 到最後）再播 → 從頭播")

    # 殘響尾巴：從結尾接回開頭不算位置不連續，尾巴疊到開頭接著響；人聲還沒開始的那段也照樣響
    from ui.effects import ReverbParams

    def reverb_engine(loop: bool) -> PlaybackEngine:
        e = PlaybackEngine(sample_rate=SR, blocksize=BLK)
        e.master_volume = 1.0
        e.load_track("instrumental", np.zeros((n, 2), np.float32), SR)
        e.load_track("vocal", vox, SR)
        e.set_offset_sec("vocal", (n - n // 2) / SR)
        e.set_reverb_params("vocal", ReverbParams(amount=0.8))
        e.loop = loop
        return e

    eng = reverb_engine(True)
    eng.seek((n - n // 2) / SR)
    blocks = []
    for _ in range(int((n // 2) / BLK) + 3):
        o = np.zeros((BLK, 2), np.float32)
        eng._callback(o, BLK, None, None)
        blocks.append(o.copy())
    after = np.concatenate(blocks)[n // 2 + 32:]  # 接回開頭之後（人聲 0.25 秒後才開始，伴奏全零）
    tail_rms = float(np.sqrt(np.mean(after ** 2)))
    check(eng._position < n - n // 2 and tail_rms > 1e-4,
          f"接回開頭、人聲還沒開始的那段聽得到結尾的殘響尾巴（RMS {20 * np.log10(tail_rms):.0f} dBFS）")
    check(all(np.isfinite(b).all() for b in blocks), "沒有 NaN")
    eng = reverb_engine(True)
    eng.seek((n - BLK) / SR)  # 這個 block 剛好播到結尾，下一個 callback 開頭位置＝結尾
    eng._callback(out, BLK, None, None)
    eng._callback(out, BLK, None, None)
    check(float(np.abs(out).max()) > 1e-4 and eng._position == BLK,
          "block 剛好在結尾結束 → 下一個從頭開始，尾巴照樣接著響")
    off = reverb_engine(False)
    off.seek((n - BLK) / SR)
    stopped = False
    for _ in range(3):
        try:
            off._callback(out, BLK, None, None)
        except Exception as exc:  # noqa: BLE001
            stopped = type(exc).__name__ == "CallbackStop"
            break
    check(not stopped and off._tail_end_frame is not None, "不循環時照舊：有殘響尾巴就進結尾緩衝（不會接回開頭）")


def main() -> None:
    blk_sec = BLK / SR

    section("1. 出聲時間（lead）的來源")
    eng = make_engine()
    eng._stream_latency = 0.2
    b = run_block(eng, SimpleNamespace(currentTime=100.0, outputBufferDacTime=100.215))
    check(abs(eng._last_lead - 0.215) < 1e-9, f"MME：用量到的 outputBufferDacTime（lead {eng._last_lead * 1000:.1f}ms）")
    b = run_block(eng, SimpleNamespace(currentTime=100.0, outputBufferDacTime=100.0035))
    check(abs(eng._last_lead - 0.2) < 1e-9, f"DirectSound 式的零頭（3.5ms ≪ 200ms）→ 改用 stream.latency（{eng._last_lead * 1000:.0f}ms）")
    b = run_block(eng, None)
    check(abs(eng._last_lead - 0.2) < 1e-9, "沒有 time_info（單元測試）→ 用 stream.latency")
    t0 = time.perf_counter()
    check(t0 - 0.05 < b.t - 0.2 <= t0, "block 出聲時間＝callback 開始的 perf_counter＋lead")

    section("2. 每個 block 收集的錶數值")
    eng = make_engine()
    b = run_block(eng)
    keys = set(b.meters)
    want = {(METER_LEVEL, "vocal"), (METER_LEVEL, "instrumental"), (METER_COMP_GR, "vocal"),
            (METER_DEESS_GR, "vocal"), (METER_DEESS_LEVEL, "vocal"), (METER_LA2A_GR, "vocal")}
    check(want <= keys, f"人聲有 1176／De-Esser／LA-2A 的欄位、兩軌都有電平（{len(keys)} 個欄位）")
    check(b.meters[(METER_LEVEL, "vocal")] > -20.0, f"人聲電平有讀數（{b.meters[(METER_LEVEL, 'vocal')]:.1f} dB）")
    check(b.meters[(METER_LEVEL, "instrumental")] == MIN_LEVEL_DB, "全零的伴奏軌 → MIN 電平")
    eng.set_muted("vocal", True)
    b = run_block(eng)
    check(b.meters.get((METER_LEVEL, "vocal")) == MIN_LEVEL_DB and (METER_COMP_GR, "vocal") not in b.meters,
          "人聲靜音 → 只有 MIN 電平、沒有 GR 欄位（處理器沒跑）")
    eng.set_muted("vocal", False)
    eng.seek(eng.total_seconds())  # 範圍外
    b = run_block(eng)
    check((METER_COMP_GR, "vocal") not in b.meters and b.meters[(METER_LEVEL, "vocal")] == MIN_LEVEL_DB,
          "不在音軌範圍內 → 沒有 GR 欄位")

    section("3. drain_audible_meters()")
    eng = make_engine()
    eng._stream_latency = 0.1
    blocks = [run_block(eng) for _ in range(4)]
    real_time_pacing(blocks, blk_sec)
    t1 = blocks[0].t
    check(eng.drain_audible_meters(t1 - 0.001) is None, "第一個 block 還沒出聲 → None")
    got = eng.drain_audible_meters(blocks[2].t + 0.001)
    want_gr = max(b.meters[(METER_COMP_GR, "vocal")] for b in blocks[:3])
    check(got is not None and abs(got[(METER_COMP_GR, "vocal")] - want_gr) < 1e-12,
          f"三個 block 一起出聲 → 取最大值（GR {want_gr:.2f} dB）")
    again = eng.drain_audible_meters(blocks[2].t + 0.002)
    check(again == blocks[2].meters, "沒有新 block 開始出聲 → 回傳目前正在出聲的那個（錶不閃）")
    got4 = eng.drain_audible_meters(blocks[3].t + 0.001)
    check(got4 == blocks[3].meters, "下一個 block 出聲 → 只給新的那個")
    check(eng.drain_audible_meters(blocks[3].t + blk_sec + 0.05) is None, "最後一個 block 播完 → None（錶自然落下）")

    section("4. audible_position_seconds()")
    eng = make_engine()
    eng.seek(1.0)
    check(abs(eng.audible_position_seconds() - 1.0) < 1e-9, "沒有時間軸（暫停中）＝引擎位置")
    eng._stream_latency = 0.1
    blocks = [run_block(eng) for _ in range(3)]
    real_time_pacing(blocks, blk_sec)
    check(abs(eng.audible_position_seconds(blocks[0].t - 0.05) - 1.0) < 1e-6,
          "剛開始播、第一個 block 還在緩衝 → 停在起點")
    mid = eng.audible_position_seconds(blocks[1].t + blk_sec / 2)
    check(abs(mid - (1.0 + 1.5 * blk_sec)) < 2 / SR, f"播放中：依出聲時間內插（{mid:.4f}s）")
    check(eng.position_seconds() - mid > 1.4 * blk_sec,
          f"引擎已經算到的位置（{eng.position_seconds():.4f}s）比聽到的位置超前")
    eng.seek(2.0)
    check(abs(eng.audible_position_seconds(blocks[2].t + 0.001) - 2.0) < 1e-9,
          "播放中 seek：舊位置的聲音還在播 → 播放頭停在 seek 目標，不會被拉回去")
    nb = run_block(eng)
    nb.t = blocks[2].t + blk_sec
    check(abs(eng.audible_position_seconds(nb.t - 0.001) - 2.0) < 1e-9, "新位置的 block 還沒出聲 → 仍停在目標")
    check(abs(eng.audible_position_seconds(nb.t + 0.005) - (2.0 + 0.005)) < 2 / SR, "新位置出聲後照常前進")

    section("5. is_output_active()")
    eng = make_engine(seconds=0.05)
    eng._stream_latency = 0.1
    eng._playing = True
    check(eng.is_output_active(), "播放中 → True")
    eng._stream = object()  # 假裝有 stream（只看是不是 None）
    try:
        for _ in range(20):
            run_block(eng)
            if not eng._playing:
                break
        stopped = not eng._playing
        last = eng._audible[-1]
        check(stopped and not eng._playing, "播到結尾自動停止（_playing=False）")
        check(eng.is_output_active(last.t - 0.01), "最後一個 block 還沒出完聲 → 仍然 active（UI 不要先切回停止）")
        check(not eng.is_output_active(last.t + blk_sec + 0.001), "最後一個 block 出完聲 → 不再 active")
    finally:
        eng._stream = None
    check(not eng.is_output_active(), "沒有 stream（單元測試直接呼叫 callback）→ 只看 _playing")

    loop_section(blk_sec)

    section("6. 真的開 stream：輸出延遲＋斷音安全網")
    eng = make_engine(seconds=30.0)
    eng.master_volume = 0.0  # 靜音
    want = output_latency_for(BLK, SR)
    try:
        eng.play()
    except Exception as exc:  # noqa: BLE001
        print(f"  [SKIP] 開不了音訊裝置：{exc}")
        return
    try:
        lat0 = eng._stream.latency
        check(lat0 < 0.1, f"要求 {want * 1000:.0f}ms → stream 回報 {lat0 * 1000:.0f}ms（舊的 'high' 是 ~210ms）")
        time.sleep(0.4)
        check(eng.raise_latency_if_underrun() is False, "沒有斷音 → 不重開")
        pos_before = eng.audible_position_seconds()
        eng._underflows += 2  # 模擬：這個 stream 開起來之後斷音 2 次
        check(eng.raise_latency_if_underrun() is True, "斷音 2 次 → 加大延遲並重開 stream")
        lat1 = eng._stream.latency
        check(lat1 > lat0 * 1.2, f"輸出延遲加大（{lat0 * 1000:.0f} → {lat1 * 1000:.0f}ms）")
        check(eng.is_playing(), "重開後仍在播放")
        time.sleep(0.3)
        pos_after = eng.audible_position_seconds()
        check(pos_after > pos_before, f"位置沒有歸零（{pos_before:.2f}s → {pos_after:.2f}s）")
        check(eng.raise_latency_if_underrun() is False, "重開之後的新 stream 還沒斷音 → 不再重開")
        for _ in range(6):
            eng._underflows += 2
            eng.raise_latency_if_underrun()
        check(eng._effective_latency() <= MAX_OUTPUT_LATENCY_SEC + 1e-9,
              f"一直斷音也只加到上限（{eng._effective_latency() * 1000:.0f}ms ≤ {MAX_OUTPUT_LATENCY_SEC * 1000:.0f}ms）")
        eng._underflows += 2
        check(eng.raise_latency_if_underrun() is False, "已經到上限 → 不再重開")
    finally:
        eng.stop()


if __name__ == "__main__":
    main()
    print()
    if _fails:
        print(f"❌ {len(_fails)} 項失敗")
        for m in _fails:
            print("   -", m)
        sys.exit(1)
    print("✅ 全部通過")
