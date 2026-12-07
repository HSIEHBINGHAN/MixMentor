"""LA-2A 光學壓縮器（流程6）UI 整合測試：真實視窗 + QTest 模擬點擊。在專案根目錄執行：
    python tools/la2a_ui_test.py            (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

- MixPage 走完整流程進 Step2
- 分頁順序含「LA-2A」（排在修飾EQ 之後、Reverb 之前；Reverb 已是可點分頁）
- 「LA-2A」分頁能展開面板、跟其他效果器分頁互斥
- 旋鈕/模式/電源改動 → engine 收到 LA2AParams
- meter 由真實 DSP 狀態驅動
- reset → 回預設（電源仍 ON）
- 含 LA-2A 的 _mix_block 有界無 NaN
- 截圖存到系統暫存資料夾（la2a_panel.png / la2a_fullpage.png），不進專案
"""
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
from PySide6.QtCore import Qt, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from ui.audio_io import LoadedAudio, _build_envelope  # noqa: E402
from ui.effects import is_la2a_bypassed  # noqa: E402
from ui.pages.mix_page import MixPage  # noqa: E402

OUT = Path(tempfile.gettempdir())
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def make_audio(name: str, seconds: float = 2.0, sr: int = 44100) -> LoadedAudio:
    n = int(seconds * sr)
    t = np.arange(n) / sr
    sig = (0.35 * np.sin(2 * np.pi * 200 * t) + 0.06 * np.sin(2 * np.pi * 5500 * t)).astype(np.float32)
    samples = np.stack([sig, sig], axis=1)
    return LoadedAudio(
        path=f"C:/fake/{name}.wav", filename=f"{name}.wav", sample_rate=sr, channels=2,
        duration_sec=seconds, envelope=_build_envelope(samples, 400), samples=samples,
    )


def run() -> None:
    page = MixPage()
    page.resize(1460, 960)
    page._audio = {"instrumental": make_audio("inst"), "vocal": make_audio("vox")}
    page._on_start_mixing()
    page.show()
    QTest.qWaitForWindowExposed(page)
    QTest.qWait(60)

    ws = page._workspace
    tabs = page._stage_tabs
    panel = ws._la2a_panel

    check(panel is not None, "Step2Workspace._la2a_panel 已建立")
    labels = [
        tabs._panel_btns[k].text()
        for k in ("eq", "compressor", "deesser", "modify_eq", "la2a")
    ]
    check(labels == ["刪減EQ", "壓縮", "去齒音", "修飾EQ", "LA-2A"], f"分頁順序 {labels}")
    # Reverb（流程4）做完之後排在 la2a 之後、可點，不再有 disabled 佔位分頁
    disabled_texts = [b.text() for b in tabs.findChildren(QPushButton) if not b.isEnabled()]
    check(not disabled_texts and tabs._reverb_btn.text() == "Reverb" and tabs._reverb_btn.isEnabled(),
          f"Reverb 分頁已可點、沒有 disabled 佔位（{disabled_texts}）")
    check(tabs._la2a_btn.isEnabled(), "LA-2A 分頁可點")
    check(not panel.isVisible(), "LA-2A 面板預設收合")

    # 載入即生效：預設 enabled=True → engine 已經有 la2a、且不是 bypassed
    track = ws._engine._tracks["vocal"]
    check(track.la2a is not None, "load_tracks 後 engine.vocal.la2a 已建立（載入即生效）")
    check(not is_la2a_bypassed(panel.current_params()), "預設不是 bypassed（電源預設 ON）")

    QTest.mouseClick(tabs._la2a_btn, Qt.MouseButton.LeftButton)
    QTest.qWait(30)
    check(panel.isVisible(), "點 LA-2A 分頁 → 面板展開")

    QTest.mouseClick(tabs._modify_eq_btn, Qt.MouseButton.LeftButton)
    QTest.qWait(30)
    check(ws._modify_eq_panel.isVisible() and not panel.isVisible(),
          "切到修飾EQ → LA-2A 自動收合（互斥）")

    QTest.mouseClick(tabs._la2a_btn, Qt.MouseButton.LeftButton)
    QTest.qWait(30)
    check(panel.isVisible() and not ws._modify_eq_panel.isVisible(),
          "切回 LA-2A → 修飾EQ 自動收合")

    # 旋鈕 / 模式 / 電源 → engine
    panel._pr_knob.set_value(80.0)
    panel._gain_knob.set_value(4.0)
    panel._mode.set_mode_silent("limit")
    panel._emit_params()
    QTest.qWait(20)
    p = track.la2a._params
    check(abs(p.peak_reduction - 0.80) < 0.01, f"engine 收到 peak_reduction = {p.peak_reduction:.2f}")
    check(abs(p.gain_db - 4.0) < 0.01, f"engine 收到 gain_db = {p.gain_db:.1f}")
    check(p.mode == "limit", f"engine 收到 mode = {p.mode}")

    # meter 由真實 DSP 驅動（跑一段熱訊號過 _mix_block，再手動輪詢一次）
    ws._engine.seek(0.0)
    for _ in range(6):
        ws._engine._mix_block(2048)
    panel.update_meters(
        ws._engine.get_la2a_reduction_db("vocal"),
        ws._engine.get_la2a_output_level_db("vocal"),
    )
    QTest.qWait(20)
    check(panel._reduction_meter._display > 1.0,
          f"增益衰減 meter 有讀數（{panel._reduction_meter._display:.1f} dB，真實 DSP）")
    check(panel._level_meter._display > -60.0,
          f"輸出電平 meter 有讀數（{panel._level_meter._display:.1f} dBFS）")

    # 「使用中」（右上角分頁外框；右側的「使用中效果器」文字 2026-10-29 拿掉了）
    ws._refresh_active_effects()
    check("la2a" in ws.active_effect_keys(), f"LA-2A 算使用中：{ws.active_effect_keys()}")

    # _mix_block 有界
    mix = ws._engine._mix_block(1024)
    check(np.all(np.isfinite(mix)) and np.abs(mix).max() <= 1.0, "含 LA-2A 的 _mix_block 有界無 NaN")

    # 電源旁通 → bypassed + 不再算使用中
    QTest.mouseClick(panel._power_btn, Qt.MouseButton.LeftButton)
    QTest.qWait(20)
    check(is_la2a_bypassed(panel.current_params()), "點電源 → bypassed")
    ws._refresh_active_effects()
    check("la2a" not in ws.active_effect_keys(), "旁通後不再算使用中")

    # reset → 回預設（電源重新 ON、模式回 compress）
    panel.reset()
    QTest.qWait(20)
    rp = panel.current_params()
    check(rp.enabled and rp.mode == "compress" and abs(rp.gain_db) < 0.01,
          f"reset → enabled={rp.enabled} mode={rp.mode} gain={rp.gain_db}")

    # 面板從剛才「切回 LA-2A」就一直是展開的（電源/reset 都不影響分頁狀態），
    # 直接截圖即可——不要再點一次分頁，那會反而收合它。
    check(panel.isVisible(), "截圖前面板仍展開")
    QTest.qWait(40)
    panel.grab().save(str(OUT / "la2a_panel.png"))
    page.grab().save(str(OUT / "la2a_fullpage.png"))
    print(f"  截圖： {OUT / 'la2a_panel.png'} / la2a_fullpage.png")

    ws.shutdown()


def main() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    QTimer.singleShot(0, lambda: (run(), app.quit()))
    app.exec()
    print()
    if _fails:
        print(f"❌ {len(_fails)} 項失敗")
        for m in _fails:
            print("   -", m)
        sys.exit(1)
    print("✅ UI 測試全部通過")


if __name__ == "__main__":
    main()
