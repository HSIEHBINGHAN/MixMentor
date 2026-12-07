"""「輸出跟隨 Windows 預設裝置」測試。在專案根目錄執行：
    python tools/default_output_test.py     (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

涵蓋：
- 引擎：device=None（跟隨預設）每次 play() 都會重新初始化 PortAudio 問一次現在的預設輸出；
  指定特定裝置則不會。播放中 `restart_on_default_change()` 會換一條新的 stream、播放位置
  不歸零、仍在播放；沒在播放／指定特定裝置時什麼都不做。播到結尾自動停止之後再按播放
  （殘留的 stream 要先關才能重新初始化 PortAudio）不會崩潰。
- UI：設定頁輸出裝置第一項是「系統預設（跟隨 Windows）」；`_resolve_output_device()` 對它回傳
  None；`Step2Workspace` 在預設輸出 ID 改變、正在播放且跟隨預設時，會延遲一下重開 stream，
  其餘情況（ID 沒變／沒在播放／指定特定裝置）都不會動。
全程用靜音的音訊，開真正的 stream 但不出聲；不會動到使用者的 QSettings。
"""
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
import sounddevice as sd  # noqa: E402
from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ui import playback_engine  # noqa: E402
from ui.pages import mix_workspace  # noqa: E402
from ui.pages.mix_page import MixPage  # noqa: E402
from ui.pages.settings_page import FOLLOW_SYSTEM_DEFAULT, SettingsPage  # noqa: E402
from ui.playback_engine import PlaybackEngine  # noqa: E402

_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def wait_until(pred, timeout_ms: int = 5000) -> bool:
    waited = 0
    while waited < timeout_ms:
        if pred():
            return True
        QTest.qWait(50)
        waited += 50
    return pred()


def silent_engine(device, seconds: float = 30.0) -> PlaybackEngine:
    engine = PlaybackEngine(sample_rate=44100, device=device, blocksize=512)
    engine.load_track("vocal", np.zeros((int(44100 * seconds), 2), dtype=np.float32), 44100)
    return engine


def first_output_device_index() -> int:
    return next(i for i, d in enumerate(sd.query_devices()) if d["max_output_channels"] > 0)


def count_refresh_calls(monkey_calls: list):
    real = playback_engine._refresh_portaudio

    def counting() -> None:
        monkey_calls.append(1)
        real()

    playback_engine._refresh_portaudio = counting
    return real


def test_engine() -> None:
    print("引擎：重新查預設輸出")
    calls: list = []
    real = count_refresh_calls(calls)
    try:
        engine = silent_engine(device=None)
        check(engine.follows_system_default(), "device=None → 跟隨系統預設")
        engine.play()
        check(len(calls) == 1, "play() 前重新初始化 PortAudio 一次")
        check(engine.is_playing(), "play() 之後正在播放")
        old_stream = engine._stream

        # 數位輸出之類的裝置串流啟動有延遲，等位置真的開始走、而且走了一段再比較
        started = wait_until(lambda: engine.position_seconds() > 0.3, 8000)
        pos_before = engine.position_seconds()
        check(started, f"播放位置有在走（{pos_before:.2f}s）")

        restarted = engine.restart_on_default_change()
        check(restarted, "播放中 restart_on_default_change() → True")
        check(len(calls) == 2, "重開前又重新問了一次預設輸出")
        check(engine._stream is not None and engine._stream is not old_stream, "換了一條新的 stream")
        check(engine.is_playing(), "重開後仍在播放")
        wait_until(lambda: engine.position_seconds() > pos_before + 0.1, 8000)
        pos_after = engine.position_seconds()
        check(
            pos_after > pos_before,
            f"重開後位置從原處繼續往前走，沒有歸零（{pos_before:.2f}s → {pos_after:.2f}s）",
        )
        engine.pause()

        n = len(calls)
        check(engine.restart_on_default_change() is False, "沒在播放 → 不重開")
        check(len(calls) == n, "沒在播放 → 不重新初始化 PortAudio")

        pinned = silent_engine(device=first_output_device_index())
        check(not pinned.follows_system_default(), "指定特定裝置 → 不跟隨預設")
        n = len(calls)
        pinned.play()
        check(len(calls) == n, "指定特定裝置：play() 不重新初始化 PortAudio")
        check(pinned.restart_on_default_change() is False, "指定特定裝置：不重開")
        pinned.pause()
    finally:
        playback_engine._refresh_portaudio = real

    print("引擎：播到結尾自動停止後再播放")
    short = silent_engine(device=None, seconds=0.25)
    short.play()
    check(wait_until(lambda: not short.is_playing(), 3000), "播到結尾自動停止")
    leftover = short._stream
    try:
        short.seek(0.0)
        short.play()
        ok = True
    except Exception as exc:  # noqa: BLE001
        print("   ", exc)
        ok = False
    check(ok and short.is_playing(), "自動停止之後再按播放：不崩潰、重新開始播放")
    check(short._stream is not leftover, "殘留的舊 stream 已被換掉")
    short.stop()


def test_settings_and_resolver() -> None:
    print("設定頁／裝置解析")
    page = SettingsPage()
    box = page._output_box
    check(box.itemText(0) == FOLLOW_SYSTEM_DEFAULT, "輸出裝置第一項是「系統預設（跟隨 Windows）」")
    check(box.count() > 1, f"後面還列出真實裝置（共 {box.count() - 1} 個）")
    if not QSettings("MixMentor", "MixMentor").contains("output_device"):
        check(box.currentText() == FOLLOW_SYSTEM_DEFAULT, "沒存過輸出裝置 → 預設選「跟隨系統預設」")
    else:
        print("  [SKIP] 使用者已存過輸出裝置，略過預設值檢查")

    check(mix_workspace._resolve_output_device(FOLLOW_SYSTEM_DEFAULT) is None, "「跟隨系統預設」→ None")
    check(mix_workspace._resolve_output_device(None) is None, "沒存設定 → None")
    real_name = sd.query_devices(first_output_device_index())["name"].strip()
    resolved = mix_workspace._resolve_output_device(real_name)
    check(isinstance(resolved, int), f"真實裝置名稱 → 裝置 index（{real_name!r} → {resolved}）")


def test_workspace() -> None:
    print("Step2Workspace：預設輸出改變時跟著換")
    if QSettings("MixMentor", "MixMentor").contains("output_device"):
        print("  [SKIP] 使用者已存過輸出裝置，略過（避免動到真實設定）")
        return
    if mix_workspace.QMediaDevices is None:
        print("  [SKIP] 沒有 QtMultimedia")
        return

    page = MixPage()
    page.resize(1460, 960)
    page.show()
    QTest.qWaitForWindowExposed(page)
    page._on_pick_example()
    wait_until(lambda: all(page._audio[s] is not None for s in ("instrumental", "vocal")), 30000)
    page._on_start_mixing()
    QTest.qWait(100)

    ws = page._workspace
    engine = ws._engine
    check(engine is not None and engine.follows_system_default(), "未存設定 → 引擎跟隨系統預設")
    check(ws._media_devices is not None, "有建立預設輸出監看（QMediaDevices）")
    for slot in ("instrumental", "vocal"):  # 靜音，開真的 stream 但不出聲
        ws._headers[slot].set_muted(True)

    restarts: list = []
    real_restart = engine.restart_on_default_change

    def counting_restart() -> bool:
        restarts.append(1)
        return real_restart()

    engine.restart_on_default_change = counting_restart

    # 1) 沒在播放：預設輸出換了也不理
    ws._default_output_id = b"fake-old-default"
    ws._on_audio_outputs_changed()
    QTest.qWait(mix_workspace.DEFAULT_OUTPUT_SWITCH_DELAY_MS + 200)
    check(not restarts, "沒在播放 → 不重開")

    # 2) 播放中、預設輸出 ID 沒變：不重開
    ws._on_play_toggle(True)
    check(engine.is_playing(), "按播放後正在播放")
    ws._on_audio_outputs_changed()  # 上一步已經把 _default_output_id 更新成真實值
    QTest.qWait(mix_workspace.DEFAULT_OUTPUT_SWITCH_DELAY_MS + 200)
    check(not restarts, "預設輸出 ID 沒變（例如多了一顆麥克風）→ 不重開")

    # 3) 播放中、預設輸出 ID 變了：延遲後重開一次，仍在播放
    old_stream = engine._stream
    ws._default_output_id = b"fake-old-default"
    ws._on_audio_outputs_changed()
    check(not restarts, "訊號當下不立刻重開（先等新裝置準備好）")
    check(wait_until(lambda: len(restarts) == 1, 3000), "延遲後重開 stream 一次")
    QTest.qWait(200)
    check(engine._stream is not old_stream and engine.is_playing(), "stream 換新的、仍在播放")
    check(ws._transport._error_label.text() == "", "沒有錯誤訊息")

    # 4) 連續兩次通知只重開一次（debounce）
    restarts.clear()
    ws._default_output_id = b"fake-1"
    ws._on_audio_outputs_changed()
    ws._default_output_id = b"fake-2"
    ws._on_audio_outputs_changed()
    QTest.qWait(mix_workspace.DEFAULT_OUTPUT_SWITCH_DELAY_MS + 400)
    check(len(restarts) == 1, f"連續通知只重開一次（實際 {len(restarts)} 次）")

    ws._on_play_toggle(False)
    ws.shutdown()
    page.close()


def main() -> int:
    app = QApplication.instance() or QApplication([])  # noqa: F841
    test_engine()
    test_settings_and_resolver()
    test_workspace()
    print()
    if _fails:
        print(f"FAILED ({len(_fails)})")
        for m in _fails:
            print("  -", m)
        return 1
    print("ALL PASSED")
    return 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    import os

    os._exit(code)  # QtMultimedia 在結束階段偶爾卡住，直接結束程序
