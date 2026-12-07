"""六個插件統一開關（bypass）測試。在專案根目錄執行：
    python tools/plugin_bypass_test.py      (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

規格見 PLUGIN_PANEL_SPEC.md §3。
DSP：
- 刪減EQ／修飾EQ：旁通時輸出跟輸入逐 sample 相同；切換那個 block 交叉淡化（跟「一直開著」或
  「一直關著」的輸出比，相鄰 sample 不會多出跳點）；重新打開後跟一直開著的參考輸出完全一樣
  （旁通期間濾波器照樣在跑，記憶是熱的）。
- Reverb：旁通後回送在一個 block 內淡出，之後輸出＝輸入、尾巴清掉（`tail_active()` False）；
  重新打開時回送從 0 淡入，不會冒出關掉前的殘響。
- `is_bypassed()`／`is_modify_eq_bypassed()`／`is_reverb_bypassed()`：開關關掉就算旁通。
UI（真實視窗＋真實點擊）：
- 六個面板標題列右邊都有「啟用中／旁通」狀態文字＋電源鈕，電源鈕在面板裡的位置六個都一樣；
- 點電源鈕 → 狀態文字／tooltip 變、引擎收到 enabled=False、不再算「使用中」（`active_effect_keys()`）；
- 重置 → 開關回到開；存檔 → 還原後開關狀態一樣。
"""
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ui import theme  # noqa: E402
from ui.audio_io import LoadedAudio, _build_envelope  # noqa: E402
from ui.effects import (  # noqa: E402
    ModifyEQ,
    ModifyEQParams,
    Reverb,
    ReverbParams,
    SurgicalEQ,
    SurgicalEQParams,
    is_bypassed,
    is_modify_eq_bypassed,
    is_reverb_bypassed,
)
from ui.pages.mix_page import MixPage  # noqa: E402

SR = 44100
BLK = 512
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def blocks(seconds: float, seed: int = 0) -> list[np.ndarray]:
    rng = np.random.default_rng(seed)
    n = int(seconds * SR) // BLK * BLK
    t = np.arange(n) / SR
    x = 0.3 * np.sin(2 * np.pi * 220 * t) + 0.05 * rng.standard_normal(n)
    st = np.stack([x, 0.8 * x], axis=1).astype(np.float32)
    return [st[i:i + BLK] for i in range(0, n, BLK)]


def max_jump(signal: np.ndarray) -> float:
    return float(np.abs(np.diff(signal[:, 0])).max())


def test_eq(name: str, cls, params_on, params_off) -> None:
    print(f"\n{name}")
    data = blocks(0.6)
    ref_on = cls(SR, params_on)
    dut = cls(SR, params_on)
    toggle_off, toggle_on = 20, 35  # 第幾個 block 關、第幾個 block 開
    out, ref = [], []
    for i, b in enumerate(data):
        if i == toggle_off:
            dut.set_params(params_off)
        if i == toggle_on:
            dut.set_params(params_on)
        out.append(dut.process(b))
        ref.append(ref_on.process(b))
    out_a, ref_a = np.concatenate(out), np.concatenate(ref)
    check(not np.array_equal(ref[5], data[5]), "開著（有增益）：輸出跟輸入不一樣")
    bypassed = range(toggle_off + 1, toggle_on)
    check(all(np.array_equal(out[i], data[i]) for i in bypassed), "旁通中：輸出跟輸入逐 sample 完全相同")
    after = range(toggle_on + 1, len(data))
    check(all(np.array_equal(out[i], ref[i]) for i in after),
          "重新打開後跟一直開著的參考輸出完全相同（旁通時濾波器照樣在跑）")
    dry_a = np.concatenate(data)
    base = max(max_jump(ref_a), max_jump(dry_a))
    worst = max_jump(out_a)
    check(worst <= base * 1.05, f"切換時沒有跳點（相鄰 sample 最大差 {worst:.4f}，不切換時 {base:.4f}）")


def test_reverb() -> None:
    print("\nReverb")
    data = blocks(1.5, seed=3)
    on = ReverbParams("hall", 0.6, 20.0)
    off = ReverbParams("hall", 0.6, 20.0, enabled=False)
    rv = Reverb(SR, on, block_size=BLK)
    out = []
    toggle_off, toggle_on = 60, 100
    for i, b in enumerate(data):
        if i == toggle_off:
            rv.set_params(off)
        if i == toggle_on:
            rv.set_params(on)
        out.append(rv.process(b))
        if i == toggle_on - 1:
            tail_when_off = rv.tail_active()
    check(not np.array_equal(out[toggle_off - 1], data[toggle_off - 1]), "開著：有濕訊號")
    fade = out[toggle_off] - data[toggle_off]
    check(np.abs(fade[-16:]).max() < np.abs(fade[:16]).max() * 0.2 + 1e-9,
          "關掉那個 block：回送在 block 內淡出")
    check(all(np.array_equal(out[i], data[i]) for i in range(toggle_off + 1, toggle_on)),
          "旁通中：輸出跟輸入逐 sample 完全相同（不跑卷積）")
    check(not tail_when_off, "旁通後舊尾巴清掉（tail_active=False）")
    wet_in = out[toggle_on] - data[toggle_on]
    check(np.abs(wet_in[:32]).max() < 1e-3, "重新打開：回送從 0 淡入，沒有冒出關掉前的殘響")
    check(not np.array_equal(out[toggle_on + 20], data[toggle_on + 20]), "重新打開一陣子後濕訊號回來了")

    print("\n旁通判斷函式")
    check(is_bypassed(SurgicalEQParams(mud_gain_db=3.0, enabled=False))
          and not is_bypassed(SurgicalEQParams(mud_gain_db=3.0)), "is_bypassed：開關關掉就算旁通")
    check(is_modify_eq_bypassed(ModifyEQParams(air_gain_db=2.0, enabled=False))
          and not is_modify_eq_bypassed(ModifyEQParams(air_gain_db=2.0)), "is_modify_eq_bypassed：同上")
    check(is_reverb_bypassed(ReverbParams(amount=0.5, enabled=False))
          and not is_reverb_bypassed(ReverbParams(amount=0.5)), "is_reverb_bypassed：同上")


def make_audio(name: str, seconds: float = 6.0) -> LoadedAudio:
    rng = np.random.default_rng(len(name))
    x = (0.2 * rng.standard_normal(int(SR * seconds))).astype(np.float32)
    samples = np.stack([x, x], axis=1)
    return LoadedAudio(path=f"C:/fake/{name}", filename=name, sample_rate=SR, channels=2,
                       duration_sec=seconds, envelope=_build_envelope(samples, 400), samples=samples)


def new_page() -> MixPage:
    page = MixPage()
    page.resize(1060, 720)
    page._audio = {"instrumental": make_audio("inst.wav"), "vocal": make_audio("vox.wav")}
    page._on_start_mixing()
    page.show()
    QTest.qWaitForWindowExposed(page)
    QTest.qWait(100)
    return page


# (面板屬性, 分頁 key, 開關名稱, 引擎處理器屬性)
PANELS = [
    ("_eq_panel", "eq", "刪減EQ", "eq"),
    ("_compressor_panel", "compressor", "1176", "compressor"),
    ("_deesser_panel", "deesser", "De-Esser", "deesser"),
    ("_modify_eq_panel", "modify_eq", "修飾EQ", "modify_eq"),
    ("_la2a_panel", "la2a", "LA-2A", "la2a"),
    ("_reverb_panel", "reverb", "Reverb", "reverb"),
    ("_saturation_panel", "saturation", "飽和", "saturation"),  # 2026-10-24
]


def test_ui() -> None:
    print("\nUI（真實視窗、真實點擊）")
    page = new_page()
    ws = page._workspace
    eng = ws._engine
    track = eng._tracks["vocal"]
    # 先讓四個「參數中性就不算使用中」的插件有實際效果，才看得出開關對「使用中」的影響
    ws._eq_panel._on_curve_dragged("mud", 250.0, 3.0)
    ws._modify_eq_panel._on_curve_dragged("air", 13000.0, 2.0)
    ws._reverb_panel._amount_knob.set_value(30.0)
    ws._saturation_panel._tube_knob.set_value(30.0)
    QTest.qWait(30)

    power_x = set()
    for attr, tab, name, proc_attr in PANELS:
        panel = getattr(ws, attr)
        QTest.mouseClick(page._stage_tabs._panel_btns[tab], Qt.MouseButton.LeftButton)
        QTest.qWait(60)
        row = panel.header_row
        last = row.itemAt(row.count() - 1).widget()
        before_last = row.itemAt(row.count() - 2).widget()
        check(last is panel._power_btn and before_last is panel._bypass_label,
              f"{name}：標題列最右邊是「狀態文字＋電源鈕」")
        power_x.add(panel._power_btn.mapTo(panel, QPoint(0, 0)).x())
        check(panel._power_btn.isChecked() and panel._bypass_label.text() == "啟用中"
              and panel._power_btn.toolTip() == f"點擊旁通 {name}", f"{name}：預設開（啟用中）")
        check(tab in ws.active_effect_keys(), f"{name}：開著時算使用中")

        QTest.mouseClick(panel._power_btn, Qt.MouseButton.LeftButton)
        QTest.qWait(30)
        proc = getattr(track, proc_attr)
        proc_params = proc.params if proc_attr == "reverb" else proc._params
        check(not panel.current_params().enabled and not proc_params.enabled,
              f"{name}：點電源鈕 → 面板與引擎都是 enabled=False")
        check(panel._bypass_label.text() == "旁通" and panel._power_btn.toolTip() == f"點擊啟用 {name}",
              f"{name}：狀態文字「旁通」、tooltip「點擊啟用 {name}」")
        check(tab not in ws.active_effect_keys(), f"{name}：旁通後不算使用中")
    check(len(power_x) == 1, f"{len(PANELS)} 個面板的電源鈕位置都一樣（x={sorted(power_x)}）")

    state = ws.get_state()
    check(all(state["vocal"][tab]["enabled"] is False for _a, tab, *_ in PANELS),
          f"存檔內容 {len(PANELS)} 個插件都是 enabled=False")

    page2 = new_page()
    ws2 = page2._workspace
    ws2.apply_state(state)
    QTest.qWait(30)
    restored = [getattr(ws2, a).is_enabled() for a, *_ in PANELS]
    labels = [getattr(ws2, a)._bypass_label.text() for a, *_ in PANELS]
    check(restored == [False] * len(PANELS) and labels == ["旁通"] * len(PANELS),
          f"開啟存檔：{len(PANELS)} 個開關都還原成旁通（{restored}）")
    old = {k: v for k, v in state["vocal"]["eq"].items() if k != "enabled"}
    ws2.apply_state({"vocal": {"eq": old}})
    check(ws2._eq_panel.is_enabled(), "舊存檔（沒有 enabled 欄位）→ 開關維持開")
    page2.close()

    for attr, _tab, name, *_ in PANELS:
        getattr(ws, attr).reset()
    check(all(getattr(ws, a).is_enabled() for a, *_ in PANELS), f"重置 → {len(PANELS)} 個開關都回到開")
    page.grab().save(str(Path(__import__("tempfile").gettempdir()) / "mixmentor_bypass.png"))
    page.close()


def main() -> None:
    test_eq("刪減EQ", SurgicalEQ, SurgicalEQParams(mud_gain_db=6.0, attack_gain_db=-6.0),
            SurgicalEQParams(mud_gain_db=6.0, attack_gain_db=-6.0, enabled=False))
    test_eq("修飾EQ", ModifyEQ, ModifyEQParams(chest_gain_db=6.0, air_gain_db=6.0),
            ModifyEQParams(chest_gain_db=6.0, air_gain_db=6.0, enabled=False))
    test_reverb()
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    font = QFont(theme.FONT_FAMILY)
    font.setPixelSize(14)
    app.setFont(font)
    test_ui()
    print()
    if _fails:
        print(f"❌ {len(_fails)} 項失敗")
        for m in _fails:
            print("   -", m)
        sys.exit(1)
    print("✅ 全部通過")


if __name__ == "__main__":
    main()
