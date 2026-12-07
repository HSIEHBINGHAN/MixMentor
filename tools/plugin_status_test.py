"""右上角「使用中插件外框」＋開發者視窗「一鍵開關所有插件」（2026-10-28）的測試。在專案根目錄執行：
    python tools/plugin_status_test.py     (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

1. 分頁外框：使用中的插件（`active_effect_keys()`）＝ 2px 薄荷綠外框，其他沒有；分頁大小不因此改變；
   2026-11-02 起「使用中」＝開關開著（不管參數是不是預設值）：改參數不影響、按電源鈕（真實滑鼠點擊）旁通才熄掉；
   展開面板／加 VST 都跟著變；tooltip 寫「使用中／旁通」；給 AI 的「實際有改變聲音」（`effective_effect_keys()`）照舊；
   右側混音摘要沒有「使用中效果器」（2026-10-29 拿掉）
3. 新開始一個混音（上一首旁通過、調過）：七個插件全部亮外框
2. 一鍵開關所有插件：有開著的 → 全部旁通（面板、引擎、外框都跟著）、聲音真的變成原音；
   再按一次 → 開回原本開著的那些（原本就旁通的維持旁通）；沒有記錄時全部打開；不在 Step2 時按鈕停用
截圖存在 %TEMP%\\mixmentor_plugin_status（只抓這個測試自己的視窗）。
"""
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QColor, QFont, QFontMetrics  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ui import theme  # noqa: E402
from ui.audio_io import LoadedAudio, _build_envelope  # noqa: E402
from ui.effects import ReverbParams, SaturationParams, SurgicalEQParams  # noqa: E402

SHOTS = Path(tempfile.gettempdir()) / "mixmentor_plugin_status"
PLATE = ROOT / "tools" / "test_plugins" / "DragonflyPlateReverb.vst3"
SR = 44100
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def loaded(name: str, samples: np.ndarray) -> LoadedAudio:
    return LoadedAudio(path=f"C:/fake/{name}.wav", filename=f"{name}.wav", sample_rate=SR, channels=2,
                       duration_sec=len(samples) / SR, envelope=_build_envelope(samples, 400), samples=samples)


def tone(sec: float, freq: float, amp: float) -> np.ndarray:
    t = np.arange(int(sec * SR)) / SR
    sig = (amp * np.sin(2 * np.pi * freq * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t))).astype(np.float32)
    return np.stack([sig, sig], axis=1)


def mint_pixels(btn) -> int:
    """按鈕畫出來的樣子裡，接近薄荷綠（ACCENT2）的像素數。"""
    img = btn.grab().toImage()
    target = QColor(theme.ACCENT2)
    n = 0
    for y in range(img.height()):
        for x in range(img.width()):
            c = img.pixelColor(x, y)
            if abs(c.red() - target.red()) < 40 and abs(c.green() - target.green()) < 40 and abs(c.blue() - target.blue()) < 40:
                n += 1
    return n


def run() -> None:
    from ui.developer_window import DeveloperWindow
    from ui.pages.mix_page import _TAB_FRAME, _TAB_PADDING_X, MixPage
    from ui.vst_host import VstInfo

    SHOTS.mkdir(exist_ok=True)
    page = MixPage()
    page.resize(1460, 960)
    page.show()
    QTest.qWaitForWindowExposed(page)
    dev = DeveloperWindow(None, plugin_counter=page.plugin_switch_counts, plugin_toggler=page.toggle_all_plugins)
    dev.show()
    QTest.qWaitForWindowExposed(dev)

    print("\n[0] 還沒進 Step2")
    dev.refresh()
    check(not dev._plugins_btn.isEnabled() and "Step2" in dev._plugins_label.text(),
          f"開發者視窗：按鈕停用（{dev._plugins_label.text()}）")

    page._audio = {"instrumental": loaded("inst", tone(6.0, 220, 0.3)), "vocal": loaded("vox", tone(5.0, 330, 0.5))}
    page._on_start_mixing()
    QTest.qWait(150)
    ws, tabs = page._workspace, page._stage_tabs
    btns = tabs._panel_btns

    print("\n[1] 分頁外框（2026-11-02 起：開關開著＝使用中，不管參數是不是預設值）")
    active = set(ws.active_effect_keys())
    builtin = {"eq", "compressor", "deesser", "modify_eq", "la2a", "reverb", "saturation"}
    check(active == builtin and tabs.running() == active,
          f"剛載入：七個插件電源都開著 → 全部使用中（{sorted(active)}），分頁外框同步")
    check(set(ws.effective_effect_keys()) == {"compressor", "deesser", "la2a"},
          "給 AI 的「實際有改變聲音」照舊：預設值的 EQ／Reverb／飽和不算（AI 才知道它們等於沒作用）")
    from PySide6.QtWidgets import QLabel
    texts = [lb.text() for lb in ws._summary.findChildren(QLabel)]
    check(not any("使用中效果器" in t or "尚未套用效果器" in t for t in texts) and not hasattr(ws._summary, "_effects_label"),
          "右側混音摘要沒有「使用中效果器」了（2026-10-29 拿掉，看分頁外框就好）")
    lit = {k: mint_pixels(b) for k, b in btns.items()}
    check(all(lit[k] > 40 for k in active) and all(lit[k] == 0 for k in btns if k not in active),
          f"使用中的分頁有薄荷綠外框、其他沒有（{lit}）")
    check("2px solid" in btns["compressor"].styleSheet() and "2px solid" in btns["eq"].styleSheet(),
          "使用中 2px 外框（參數還是預設值的刪減EQ 也有）")
    bold = QFont(btns["eq"].font())
    bold.setPixelSize(14)
    bold.setBold(True)
    fm = QFontMetrics(bold)
    widths_ok = all(b.width() == fm.horizontalAdvance(b.text()) + 2 * (_TAB_PADDING_X + _TAB_FRAME) for b in btns.values())
    check(widths_ok and _TAB_PADDING_X + _TAB_FRAME == 13, "分頁寬度＝粗體字寬＋每邊 13（跟加外框之前一樣）")
    sizes = {k: b.size() for k, b in btns.items()}
    check("● 使用中" in btns["compressor"].toolTip() and "● 使用中" in btns["reverb"].toolTip(),
          "tooltip 寫使用中（混響量 0 的 Reverb 也是）")
    page.grab().save(str(SHOTS / "tabs_default.png"))

    ws._eq_panel.apply_saved_params(SurgicalEQParams(mud_gain_db=-3.0))
    ws._reverb_panel.apply_saved_params(ReverbParams(amount=0.3))
    ws._saturation_panel.apply_saved_params(SaturationParams(tube=0.4))
    QTest.qWait(50)
    check(tabs.running() == builtin and {"eq", "reverb", "saturation"} <= set(ws.effective_effect_keys()),
          "改參數（EQ 增益、混響量、飽和）：外框照樣亮著；給 AI 的「實際有改變聲音」多了這三個")
    ws._reverb_panel.apply_saved_params(ReverbParams(amount=0.0))
    QTest.qWait(50)
    check("reverb" in tabs.running() and "reverb" not in ws.effective_effect_keys(),
          "Reverb 混響量轉回 0：外框還是亮著（開關開著）")
    QTest.mouseClick(ws._reverb_panel._power_btn, Qt.MouseButton.LeftButton)
    QTest.qWait(50)
    check("reverb" not in tabs.running() and mint_pixels(btns["reverb"]) == 0
          and "○ 旁通" in btns["reverb"].toolTip(), "真的點 Reverb 的電源鈕（旁通）→ 外框消失、tooltip 寫旁通")
    QTest.mouseClick(ws._reverb_panel._power_btn, Qt.MouseButton.LeftButton)
    QTest.mouseClick(ws._compressor_panel._power_btn, Qt.MouseButton.LeftButton)
    QTest.qWait(50)
    check("compressor" not in tabs.running() and mint_pixels(btns["compressor"]) == 0, "真的點 1176 的電源鈕（旁通）→ 外框消失")
    QTest.mouseClick(ws._compressor_panel._power_btn, Qt.MouseButton.LeftButton)
    QTest.qWait(50)
    check("compressor" in tabs.running(), "再點一次（啟用）→ 外框回來")
    QTest.mouseClick(btns["compressor"], Qt.MouseButton.LeftButton)
    QTest.qWait(50)
    check(btns["compressor"].isChecked() and "2px solid" in btns["compressor"].styleSheet()
          and "qlineargradient" in btns["compressor"].styleSheet() and mint_pixels(btns["compressor"]) > 40,
          "展開中的分頁（漸層底）使用中也有薄荷綠外框")
    QTest.mouseClick(btns["eq"], Qt.MouseButton.LeftButton)
    QTest.qWait(50)
    check(not btns["compressor"].isChecked() and "compressor" in tabs.running() and "2px solid" in btns["compressor"].styleSheet(),
          "切到別的分頁 → 收合的那個照樣亮外框")
    check({k: b.size() for k, b in btns.items() if k in sizes} == sizes, "外框亮暗、展開收合都不改變分頁大小")
    page.grab().save(str(SHOTS / "tabs_changed.png"))
    QTest.mouseClick(btns["eq"], Qt.MouseButton.LeftButton)

    vst_key = None
    if PLATE.exists():
        vst_key = ws.add_vst(VstInfo(path=str(PLATE)))
        QTest.qWait(50)
        check(vst_key in btns and vst_key in tabs.running() and mint_pixels(btns[vst_key]) > 40,
              "加 VST → 新分頁一出現就亮外框")
        ws._vsts[vst_key].panel.set_enabled(False)
        QTest.qWait(50)
        check(vst_key not in tabs.running(), "VST 旁通 → 外框消失")
        ws._vsts[vst_key].panel.set_enabled(True)
    else:
        print("  [SKIP] 沒有 tools/test_plugins/DragonflyPlateReverb.vst3")

    print("\n[2] 開發者視窗：一鍵開關所有插件")
    ws._deesser_panel.set_enabled(False)  # 使用者原本就旁通的
    QTest.qWait(50)
    dev.refresh()
    on, total = page.plugin_switch_counts()
    check(total == 7 + (1 if vst_key else 0) and on == total - 1 and dev._plugins_btn.isEnabled()
          and dev._plugins_label.text() == f"插件：{on}／{total} 個開著" and "關閉所有插件" in dev._plugins_btn.text(),
          f"顯示 {dev._plugins_label.text()}、按鈕「{dev._plugins_btn.text().strip()}」")
    dev.grab().save(str(SHOTS / "developer_window_on.png"))
    QTest.mouseClick(dev._plugins_btn, Qt.MouseButton.LeftButton)
    QTest.qWait(80)
    panels = [ws._panel_for(k) for k in ws.chain_order()]
    vocal = ws._engine._tracks["vocal"]
    engine_off = all(not getattr(vocal, k)._params.enabled for k in
                     ("eq", "compressor", "deesser", "modify_eq", "la2a", "reverb", "saturation"))
    vst_off = all(not v.processor.enabled for v in ws._vsts.values())
    check(all(not p.is_enabled() for p in panels) and engine_off and vst_off,
          "按下去 → 每個面板的開關、引擎裡的處理器、VST 都旁通")
    check(tabs.running() == set() and all(mint_pixels(b) == 0 for b in btns.values()), "右上角外框全部熄掉")
    check(dev._plugins_label.text() == f"插件：0／{total} 個開著" and "開啟所有插件" in dev._plugins_btn.text(),
          f"按鈕變「{dev._plugins_btn.text().strip()}」")
    # 聲音真的是原音：伴奏靜音、人聲 0dB，旁通後（第一個 block 是交叉淡化）輸出＝人聲原始樣本
    eng = ws._engine
    eng.set_muted("instrumental", True)
    eng.seek(1.0)
    eng._mix_block(eng.blocksize)
    eng._position += eng.blocksize
    for _ in range(3):  # 等交叉淡化／有尾巴的處理器淡出
        eng._mix_block(eng.blocksize)
        eng._position += eng.blocksize
    start = eng._position
    out = eng._mix_block(eng.blocksize, monitor=False)
    dry = vocal.samples[start:start + eng.blocksize]
    diff = float(np.abs(out - dry).max())
    check(diff < 1e-6, f"全部旁通後的聲音＝人聲原音（最大差 {diff:.1e}）")
    eng.set_muted("instrumental", False)
    dev.grab().save(str(SHOTS / "developer_window_off.png"))
    page.grab().save(str(SHOTS / "tabs_all_off.png"))

    QTest.mouseClick(dev._plugins_btn, Qt.MouseButton.LeftButton)
    QTest.qWait(80)
    states = {k: ws._panel_for(k).is_enabled() for k in ws.chain_order()}
    check(not states["deesser"] and all(v for k, v in states.items() if k != "deesser"),
          "再按一次 → 開回原本開著的那些，原本就旁通的去齒音維持旁通")
    with_vst = {vst_key} if vst_key else set()
    check(tabs.running() == (builtin - {"deesser"}) | with_vst, f"外框回到原本的樣子（{sorted(tabs.running())}）")
    for p in panels:  # 使用者自己一個一個關掉（沒有「一鍵關」的記錄）
        p.set_enabled(False)
    QTest.mouseClick(dev._plugins_btn, Qt.MouseButton.LeftButton)
    QTest.qWait(80)
    check(all(ws._panel_for(k).is_enabled() for k in ws.chain_order()), "全部是手動關的（沒有記錄）→ 一鍵全部打開")

    print("\n[3] 新開始一個混音（2026-11-02 使用者回報的情況）")
    ws._reverb_panel.set_enabled(False)
    ws._compressor_panel.set_enabled(False)
    ws._saturation_panel.apply_saved_params(SaturationParams(tube=0.6))
    QTest.qWait(50)
    page._go_to_step(0)
    page._on_start_mixing()  # 回 Step1 再按「開始混音」：效果器回到預設、電源全開
    QTest.qWait(150)
    lit = {k: mint_pixels(btns[k]) for k in builtin}
    check(tabs.running() == builtin | with_vst and all(n > 40 for n in lit.values()),
          f"上一首旁通過、調過的插件，新的混音一開始七個全部亮外框（{lit}）")
    page.grab().save(str(SHOTS / "tabs_new_mix.png"))

    page._go_to_step(0)
    dev.refresh()
    check(not dev._plugins_btn.isEnabled(), "回到 Step1 → 按鈕停用")
    dev.close()
    page.shutdown()
    page.close()


if __name__ == "__main__":
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    font = QFont(theme.FONT_FAMILY)
    font.setPixelSize(14)
    app.setFont(font)
    run()
    print(f"\n截圖：{SHOTS}")
    if _fails:
        print(f"❌ {len(_fails)} 項失敗")
        for f in _fails:
            print("   -", f)
        sys.exit(1)
    print("✅ 全部通過")
