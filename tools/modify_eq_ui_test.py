"""修飾EQ（流程5）UI 整合測試：真實視窗 + QTest 模擬點擊。在專案根目錄執行：
    python tools/modify_eq_ui_test.py            (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

- MixPage 走完整流程進 Step2
- 「修飾EQ」分頁能展開面板、跟其他效果器分頁互斥
- 2026-10-26 起拉桿取消（面板裡沒有任何 QSlider）：曲線拖曳 → 面板參數 + 推進 engine
  （曲線編輯器本身的滑鼠操作在 tools/eq_curve_ui_test.py）
- 截圖存到系統暫存資料夾（modify_eq_panel.png / modify_eq_fullpage.png），不進專案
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
from PySide6.QtWidgets import QApplication, QSlider  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from ui.audio_io import LoadedAudio, _build_envelope  # noqa: E402
from ui.effects import is_modify_eq_bypassed  # noqa: E402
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
    sig = (0.2 * np.sin(2 * np.pi * 220 * t) + 0.05 * np.sin(2 * np.pi * 6000 * t)).astype(np.float32)
    samples = np.stack([sig, sig], axis=1)
    return LoadedAudio(
        path=f"C:/fake/{name}.wav", filename=f"{name}.wav", sample_rate=sr, channels=2,
        duration_sec=seconds, envelope=_build_envelope(samples, 400), samples=samples,
    )


def run() -> None:
    page = MixPage()
    page.resize(1460, 940)
    page._audio = {"instrumental": make_audio("inst"), "vocal": make_audio("vox")}
    page._on_start_mixing()
    page.show()
    QTest.qWaitForWindowExposed(page)
    QTest.qWait(60)

    ws = page._workspace
    tabs = page._stage_tabs
    mpanel = ws._modify_eq_panel

    check(mpanel is not None, "Step2Workspace._modify_eq_panel 已建立")
    labels = [tabs._panel_btns[k].text() for k in ("eq", "compressor", "deesser", "modify_eq")]
    check(labels == ["刪減EQ", "壓縮", "去齒音", "修飾EQ"], f"分頁順序 {labels}")
    check(not mpanel.isVisible(), "修飾EQ 面板預設收合")
    check(len(mpanel._keys) == 7 and not mpanel.findChildren(QSlider), f"7 個頻段、沒有拉桿（{mpanel._keys}）")

    QTest.mouseClick(tabs._modify_eq_btn, Qt.MouseButton.LeftButton)
    QTest.qWait(30)
    check(mpanel.isVisible(), "點修飾EQ 分頁 → 面板展開")

    QTest.mouseClick(tabs._eq_btn, Qt.MouseButton.LeftButton)
    QTest.qWait(30)
    check(ws._eq_panel.isVisible() and not mpanel.isVisible(), "切到刪減EQ → 修飾EQ 自動收合（互斥）")

    QTest.mouseClick(tabs._compressor_btn, Qt.MouseButton.LeftButton)
    QTest.qWait(30)
    check(ws._compressor_panel.isVisible() and not ws._eq_panel.isVisible(), "壓縮分頁仍正常（互斥沒被打壞）")

    QTest.mouseClick(tabs._modify_eq_btn, Qt.MouseButton.LeftButton)
    QTest.qWait(30)
    check(mpanel.isVisible() and not ws._compressor_panel.isVisible(), "切回修飾EQ → 壓縮自動收合")

    mpanel._on_curve_dragged("brightness", 7000.0, -5.0)
    QTest.qWait(20)
    p = mpanel.current_params()
    check(abs(p.brightness_hz - 7000) < 2 and abs(p.brightness_gain_db - (-5)) < 0.01,
          f"曲線拖曳 → brightness = {p.brightness_hz:.0f}Hz {p.brightness_gain_db:+.0f}dB")
    track = ws._engine._tracks["vocal"]
    check(track.modify_eq is not None and abs(track.modify_eq._params.brightness_gain_db - (-5.0)) < 0.01,
          f"engine 收到 brightness_gain_db = {track.modify_eq._params.brightness_gain_db:+.1f}")

    check(not is_modify_eq_bypassed(mpanel.current_params()), "有增益 → 不是 bypassed")
    ws._refresh_active_effects()
    check("modify_eq" in ws.active_effect_keys(), f"修飾EQ 算使用中：{ws.active_effect_keys()}")

    mix = ws._engine._mix_block(1024)
    check(np.all(np.isfinite(mix)) and np.abs(mix).max() <= 1.0, "含修飾EQ 的 _mix_block 有界無 NaN")

    mpanel.reset()
    QTest.qWait(20)
    check(is_modify_eq_bypassed(mpanel.current_params()), "reset → 全部增益歸 0（bypassed）")

    for slug, g in (("chest", 4), ("boxy", -3), ("presence", 3), ("air", 5)):
        mpanel._on_curve_dragged(slug, getattr(mpanel.current_params(), f"{slug}_hz"), g)
    QTest.qWait(60)

    mpanel.grab().save(str(OUT / "modify_eq_panel.png"))
    page.grab().save(str(OUT / "modify_eq_fullpage.png"))
    print(f"  截圖： {OUT / 'modify_eq_panel.png'} / modify_eq_fullpage.png")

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
