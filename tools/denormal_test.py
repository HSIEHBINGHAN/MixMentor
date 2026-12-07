"""防 denormal 測試（V1.6.4，使用者回報「甲乙丙丁」專案播放卡頓）。在專案根目錄執行：
    python tools/denormal_test.py        (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

原因：人聲後面一段數位靜音（全 0），IIR 濾波器的狀態衰減成 denormal（去齒音的升降取樣濾波器還會卡在 ~1e-321
不歸零），CPU 算 denormal 慢幾十倍 → 靜音那段每個 block 都超時。修法：`_mix_block()` 算的期間把執行緒設成
FTZ＋DAZ（`playback_engine._denormals_off()`）。不開音效裝置，直接呼叫 `_callback()`。

A. 照使用者專案的設定開全部內建效果器，人聲 3 秒後全 0：靜音 4 秒後各處理器的狀態沒有 denormal；
   同樣的東西用舊行為（不設 FTZ/DAZ）跑，狀態裡真的有 denormal（證明這個測試抓得到原本的 bug）
B. 輸出跟舊行為一樣（差別只在 denormal 範圍，聽不到）
C. 靜音段每個 block 的處理時間跟有聲音的時候差不多（舊行為是 ~3 倍）
D. `_mix_block()` 算完把執行緒的設定還原（呼叫端的計算不受影響）
"""
import sys
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

from ui import playback_engine  # noqa: E402
from ui.effects import (  # noqa: E402
    Compressor1176Params,
    DeEsserParams,
    LA2AParams,
    ModifyEQParams,
    ReverbParams,
    SaturationParams,
    SurgicalEQParams,
)
from ui.playback_engine import PlaybackEngine  # noqa: E402

SR, BLOCK = 44100, 512
VOX_SEC, TOTAL_SEC = 3.0, 8.0
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def make_engine() -> PlaybackEngine:
    rng = np.random.default_rng(7)
    t = np.arange(int(TOTAL_SEC * SR)) / SR
    vox = 0.3 * np.sin(2 * np.pi * 220 * t) * (1 + 0.5 * np.sin(2 * np.pi * 3 * t))
    vox += 0.05 * rng.standard_normal(t.size)            # 帶一點齒音頻段的能量，去齒音才有事做
    vox[t >= VOX_SEC] = 0.0                              # 之後全 0（跟使用者的人聲檔一樣是數位靜音）
    inst = 0.1 * rng.standard_normal(t.size)
    eng = PlaybackEngine(sample_rate=SR, blocksize=BLOCK, master_volume=1.0)
    eng.load_track("instrumental", np.stack([inst, inst], axis=1).astype(np.float32), SR)
    eng.load_track("vocal", np.stack([vox, vox], axis=1).astype(np.float32), SR)
    # 使用者專案（甲乙丙丁）的設定
    eng.set_eq_params("vocal", SurgicalEQParams(highpass_hz=80.0, attack_hz=6100.0, attack_gain_db=-1.5))
    eng.set_compressor_params("vocal", Compressor1176Params(input_gain_db=-5.9, output_gain_db=8.1, attack_ms=0.3,
                                                            release_ms=400.0, ratio="4"))
    eng.set_deesser_params("vocal", DeEsserParams(amount=0.31, mode="wide"))
    eng.set_modify_eq_params("vocal", ModifyEQParams(chest_hz=99.0, chest_gain_db=3.1, effort_hz=1550.0,
                                                     effort_gain_db=1.9, air_hz=9500.0, air_gain_db=2.7))
    eng.set_la2a_params("vocal", LA2AParams(peak_reduction=0.6))
    eng.set_reverb_params("vocal", ReverbParams(reverb_type="hall", amount=0.4, pre_delay_ms=20.0))
    eng.set_saturation_params("vocal", SaturationParams(tube=0.4, tape=0.5))
    return eng


def state_arrays(obj, prefix: str, depth: int = 0):
    """處理器裡所有浮點 ndarray（濾波器狀態、卷積累加器…），往下找兩層 `ui` 自己的物件。"""
    if obj is None or depth > 2:
        return
    for name, val in vars(obj).items():
        if isinstance(val, np.ndarray) and val.dtype.kind == "f":
            yield f"{prefix}.{name}", val
        elif isinstance(val, (list, tuple)):
            for i, v in enumerate(val):
                if hasattr(v, "__dict__") and type(v).__module__.startswith("ui"):
                    yield from state_arrays(v, f"{prefix}.{name}[{i}]", depth + 1)
        elif hasattr(val, "__dict__") and not isinstance(val, type) and type(val).__module__.startswith("ui"):
            yield from state_arrays(val, f"{prefix}.{name}", depth + 1)


def denormal_states(eng: PlaybackEngine) -> dict[str, int]:
    track = eng._tracks["vocal"]
    found = {}
    for key in playback_engine.BUILTIN_CHAIN:
        for name, arr in state_arrays(getattr(track, key, None), key):
            a = np.abs(arr)
            n = int(((a > 0) & (a < np.finfo(arr.dtype).tiny)).sum())
            if n:
                found[name] = n
    return found


def render(eng: PlaybackEngine, until_sec: float):
    """從目前位置照 callback 的方式跑到 `until_sec`，回傳 (輸出, 每個 block 的耗時 ms)。"""
    out, times = [], []
    buf = np.zeros((BLOCK, 2), np.float32)
    eng._playing = True
    while eng._position < int(until_sec * SR):
        t0 = time.perf_counter()
        try:
            eng._callback(buf, BLOCK, None, None)
        except Exception as exc:  # noqa: BLE001 - CallbackStop＝播到結尾
            if type(exc).__name__ != "CallbackStop":
                raise
            out.append(buf.copy())
            break
        times.append((time.perf_counter() - t0) * 1000)
        eng._audible.clear()
        out.append(buf.copy())
    eng._playing = False
    return np.concatenate(out), np.array(times)


def run(with_fix: bool):
    original = playback_engine._denormals_off
    if not with_fix:
        playback_engine._denormals_off = lambda: None  # 舊行為：不設 FTZ/DAZ
    try:
        eng = make_engine()
        render(eng, 0.5)                                  # 暖機（第一次呼叫 scipy／FFT 比較慢）
        y1, t_sound = render(eng, VOX_SEC)
        y2, _ = render(eng, VOX_SEC + 3.0)                # 人聲結束後 3 秒：Reverb 尾巴大致放完
        states = denormal_states(eng)
        y3, t_silence = render(eng, TOTAL_SEC)
        return np.concatenate([y1, y2, y3]), t_sound, t_silence, states
    finally:
        playback_engine._denormals_off = original


def main() -> None:
    if playback_engine._controlfp_s is None:
        print("[SKIP] 這個平台沒有 _controlfp_s（不是 Windows），沒有 FTZ/DAZ 可測")
        return

    print("── A. 人聲後面全 0：處理器狀態裡的 denormal ──")
    y_old, ts_old, tq_old, st_old = run(with_fix=False)
    y_new, ts_new, tq_new, st_new = run(with_fix=True)
    check(bool(st_old), f"舊行為（不設 FTZ/DAZ）：狀態裡有 denormal（{st_old}）——測試抓得到原本的 bug")
    check(not st_new, f"修正後：靜音 3 秒時所有處理器狀態都沒有 denormal（{st_new or '無'}）")

    print("\n── B. 聲音沒變 ──")
    diff = float(np.abs(y_new.astype(np.float64) - y_old.astype(np.float64)).max())
    check(np.all(np.isfinite(y_new)), "輸出沒有 NaN／Inf")
    check(diff < 1e-30, f"跟舊行為的輸出最大差 {diff:.1e}（< 1e-30，只差在 denormal）")
    check(float(np.abs(y_new[int((VOX_SEC + 0.2) * SR):int((VOX_SEC + 1.0) * SR)]).max()) > 1e-4,
          "人聲結束後 Reverb 尾巴照樣響（FTZ 沒有把正常的小訊號吃掉）")

    print("\n── C. 靜音段的處理時間 ──")
    ratio_old = tq_old.mean() / ts_old.mean()
    ratio_new = tq_new.mean() / ts_new.mean()
    print(f"  有聲音 {ts_new.mean():.2f}ms／靜音 {tq_new.mean():.2f}ms（舊行為 {ts_old.mean():.2f}／{tq_old.mean():.2f}ms，"
          f"預算 {BLOCK / SR * 1000:.1f}ms）")
    check(ratio_new < 1.6, f"修正後靜音段每個 block 是有聲音時的 {ratio_new:.2f} 倍（< 1.6；舊行為 {ratio_old:.2f} 倍）")

    print("\n── D. 執行緒設定有還原 ──")
    sub = np.array([5e-324, 1e-310])
    eng = make_engine()
    eng._mix_block(BLOCK)
    check(bool(np.all(sub * 1.0 == sub)), "`_mix_block()` 之後呼叫端的 denormal 運算照常（沒有被留在 FTZ/DAZ）")
    saved = playback_engine._denormals_off()
    check(bool(np.all(sub * 1.0 == 0.0)), "`_denormals_off()` 期間 denormal 被當 0")
    playback_engine._restore_denormals(saved)
    check(bool(np.all(sub * 1.0 == sub)), "`_restore_denormals()` 之後恢復")

    print()
    if _fails:
        print(f"❌ {len(_fails)} 項失敗：")
        for m in _fails:
            print("   -", m)
        sys.exit(1)
    print("✅ 全部通過")


if __name__ == "__main__":
    main()
