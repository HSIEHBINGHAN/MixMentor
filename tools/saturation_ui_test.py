"""Saturation 飽和面板的 UI 測試（真實視窗＋真實滑鼠事件）。在專案根目錄執行：
    python tools/saturation_ui_test.py     (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

1. 右上角多一個「飽和」分頁，預設排在 Reverb 後面；1060 寬時七個內建分頁放得下（不用捲）
2. 點分頁 → 面板（統一規格：高 300、標題列最右邊是開關、本體 ≤650）、兩顆旋鈕＋頻段說明
3. 真實滑鼠拖旋鈕 → 引擎的飽和參數、曲線圖、「使用中」；雙擊歸零；開關→旁通；重置
4. 儲存專案 → JSON 有 vocal.saturation；全新 MixPage 開啟 → 旋鈕、開關、引擎都還原
5. 舊存檔（沒有 saturation 欄位、順序裡沒有 saturation）→ 預設 0、飽和排在 Reverb 後面
6. LOW 旋鈕（2026-11-04；2026-11-10 起只有旋鈕、排在 TUBE 左邊，沒有細部調整的選項）
7. LOW 存檔只存旋鈕；試做時存過細部參數的專案 → 只取旋鈕
專案存檔寫進暫存資料夾，不碰 projects/；截圖存到 %TEMP%\\mixmentor_saturation_ui。
"""
import json
import shutil
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QScrollArea  # noqa: E402

from ui import project_store, theme  # noqa: E402
from ui.pages.mix_page import MixPage  # noqa: E402
from ui.pages.mix_workspace import PLUGIN_BODY_DESIGN_WIDTH, PLUGIN_PANEL_HEIGHT  # noqa: E402
from ui.playback_engine import BUILTIN_CHAIN  # noqa: E402

SHOTS = Path(tempfile.gettempdir()) / "mixmentor_saturation_ui"
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def wait_until(pred, timeout_ms: int = 30000) -> bool:
    waited = 0
    while waited < timeout_ms:
        if pred():
            return True
        QTest.qWait(50)
        waited += 50
    return pred()


def drag_knob_up(knob, pixels: int) -> None:
    start = QPoint(knob.width() // 2, knob.height() // 2)
    QTest.mousePress(knob, Qt.MouseButton.LeftButton, pos=start)
    for step in range(1, 6):
        QTest.mouseMove(knob, QPoint(start.x(), start.y() - pixels * step // 5))
    QTest.mouseRelease(knob, Qt.MouseButton.LeftButton, pos=QPoint(start.x(), start.y() - pixels))
    QTest.qWait(20)


def new_page(width: int = 1460, height: int = 960) -> MixPage:
    page = MixPage()
    page.resize(width, height)
    page.show()
    QTest.qWaitForWindowExposed(page)
    return page


def low_section(page: MixPage, ws, tmp: Path, pages: list) -> None:
    """LOW 旋鈕（人聲低中頻飽和，2026-11-04，使用者給的 SPEC.md）。2026-11-10 使用者：「飽和插件不要給使用者
    低頻細部調整的選項，先將該旋鈕移到中頻的左邊」→ 只有一顆旋鈕、排在 TUBE 左邊，細部參數一律用預設值。"""
    from ui.effects import SaturationParams

    print("\n[6] LOW 旋鈕（只有旋鈕、排在中頻 TUBE 左邊）")
    panel = ws._saturation_panel
    panel.reset()
    if not panel.isVisible():
        QTest.mouseClick(page._stage_tabs._panel_btns["saturation"], Qt.MouseButton.LeftButton)
        QTest.qWait(100)
    track = ws._engine._tracks["vocal"]
    default = SaturationParams()
    check(panel._low_knob.value() == 0 and track.saturation.params.low == 0, "LOW 預設 0（沒有效果）")

    def x_of(knob) -> int:
        return knob.mapTo(panel, QPoint(0, 0)).x()

    xs = {name: x_of(getattr(panel, f"_{name}_knob")) for name in ("low", "tube", "tape")}
    check(xs["low"] < xs["tube"] < xs["tape"], f"由左到右 LOW → TUBE → TAPE（x {xs['low']}／{xs['tube']}／{xs['tape']}）")
    texts = [lb.text() for lb in panel.findChildren(QLabel) if lb.isVisible()]
    check("低頻 100–300Hz" in texts and "厚度・飽滿" in texts, "LOW 下面兩行說明：低頻 100–300Hz／厚度・飽滿")
    knob_tops = {name: getattr(panel, f"_{name}_knob").mapTo(panel, QPoint(0, 0)).y() for name in ("low", "tube", "tape")}
    captions = {t: lb.mapTo(panel, QPoint(0, 0)).y() for lb in panel.findChildren(QLabel) if lb.isVisible()
                for t in [lb.text()] if t in ("低頻 100–300Hz", "中頻 1k–10kHz", "高頻 10k–20kHz")}
    check(len(set(knob_tops.values())) == 1 and len(set(captions.values())) == 1,
          f"三顆旋鈕、三行頻段說明的高度對齊（{sorted(set(knob_tops.values()))}／{sorted(set(captions.values()))}）")
    buttons = [b.text() for b in panel.body.findChildren(QPushButton) if b.isVisible()]
    check(not buttons and not hasattr(panel, "open_low_settings") and not hasattr(ws, "start_low_learn"),
          f"本體沒有任何按鈕（沒有「學習」「設定」、沒有 LOW 的設定視窗）{buttons or ''}")
    check(panel.height() == PLUGIN_PANEL_HEIGHT and panel.body.minimumSize().width() <= PLUGIN_BODY_DESIGN_WIDTH,
          f"三顆旋鈕照樣是統一規格（高 {panel.height()}、本體最小寬 {panel.body.minimumSize().width()}）")
    mix_scroll = page.findChild(QScrollArea, "mixScroll")
    check(mix_scroll.horizontalScrollBar().maximum() == 0, "1060 寬整頁沒有橫向捲軸")
    drag_knob_up(panel._low_knob, 80)
    low = panel._low_knob.value()
    p = track.saturation.params
    check(low > 20 and abs(p.low - low / 100) < 1e-9 and panel._curve._params.low == low / 100,
          f"往上拖 LOW → {low:.0f}，引擎、曲線同步")
    check(p == SaturationParams(tube=p.tube, tape=p.tape, enabled=p.enabled, low=p.low),
          f"其他 LOW 參數都是預設值（{default.low_mode}、{default.low_band_lo:.0f}–{default.low_band_hi:.0f}Hz、"
          f"{default.low_character}、Drive {default.low_drive_db:.0f} dB、電平無關 {default.low_level_independent}）")
    panel._tube_knob.set_value(40.0)
    QTest.qWait(50)
    panel.grab().save(str(SHOTS / "saturation_panel_low.png"))

    print("\n[7] 存檔 → 開啟（只存旋鈕＋開關）")
    want = track.saturation.params
    QTest.mouseClick(page._save_button, Qt.MouseButton.LeftButton)
    pid = page._current_project_id
    path = tmp / f"{pid}.json"
    saved = json.loads(path.read_text(encoding="utf-8"))["tracks"]["vocal"]["saturation"]
    check(sorted(saved) == ["enabled", "low", "tape", "tube"] and abs(saved["low"] - want.low) < 1e-12,
          f"存檔 vocal.saturation 只有 {sorted(saved)}（low＝{saved['low']:.2f}）")
    page4 = new_page()
    pages.append(page4)
    page4.open_project(pid)
    check(wait_until(lambda: page4._stack.currentIndex() == 1), "open_project 前進到 Step2")
    QTest.qWait(100)
    got = page4._workspace._engine._tracks["vocal"].saturation.params
    p4 = page4._workspace._saturation_panel
    check(got == want and p4._low_knob.value() == round(want.low * 100, 6),
          f"還原：LOW {p4._low_knob.value():.0f}、TUBE {p4._tube_knob.value():.0f}、引擎參數完全一樣")
    # 試做期間（2026-11-04～11-10）存過細部參數的專案：只取旋鈕，其他用預設值（學員改不到，不能留著）
    data = json.loads(path.read_text(encoding="utf-8"))
    data["tracks"]["vocal"]["saturation"].update(
        low_mode="track", low_band_lo=180.0, low_band_hi=500.0, low_drive_db=20.0, low_character="softclip",
        low_level_independent=False, low_proximity=True, low_demud_db=-4.0, low_learned_f0=251.0)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    page5 = new_page()
    pages.append(page5)
    page5.open_project(pid)
    check(wait_until(lambda: page5._stack.currentIndex() == 1), "open_project 前進到 Step2")
    QTest.qWait(100)
    got = page5._workspace._engine._tracks["vocal"].saturation.params
    check(got == want, "試做時存過 LOW 細部參數的專案 → 只還原旋鈕，頻段／Drive／曲線…都是預設值")
    data["tracks"]["vocal"]["saturation"] = {"tube": 0.3, "tape": 0.2, "enabled": True}
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    page6 = new_page()
    pages.append(page6)
    page6.open_project(pid)
    check(wait_until(lambda: page6._stack.currentIndex() == 1), "open_project 前進到 Step2")
    QTest.qWait(100)
    got = page6._workspace._engine._tracks["vocal"].saturation.params
    check(got == SaturationParams(tube=0.3, tape=0.2), "舊存檔（只有 TUBE／TAPE）→ LOW 0")


def run() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="mixmentor_sat_ui_"))
    SHOTS.mkdir(exist_ok=True)
    project_store.PROJECTS_DIR = tmp
    pages = []
    try:
        print("\n[1] 分頁")
        page = new_page(1060, 720)
        pages.append(page)
        page._on_pick_example()
        check(wait_until(lambda: all(page._audio[s] is not None for s in ("instrumental", "vocal"))), "範例音訊載入完成")
        page._on_start_mixing()
        QTest.qWait(200)
        ws, tabs = page._workspace, page._stage_tabs
        order = tabs.order()
        check(order[-2:] == ["reverb", "saturation"] and tabs._panel_btns["saturation"].text() == "飽和",
              f"「飽和」分頁排在 Reverb 後面（{[tabs._panel_btns[k].text() for k in order]}）")
        check(ws._engine.chain_order("vocal")[-2:] == ("reverb", "saturation"), "引擎處理順序：Reverb → 飽和")
        mix_scroll = page.findChild(QScrollArea, "mixScroll")
        check(not tabs._right_arrow.isVisible() and mix_scroll.horizontalScrollBar().maximum() == 0,
              "1060 寬：七個內建分頁放得下（不用捲、整頁沒有橫向捲軸）")
        page.grab().copy(0, 0, page.width(), 90).save(str(SHOTS / "tabs_1060.png"))

        print("\n[2] 面板")
        QTest.mouseClick(tabs._panel_btns["saturation"], Qt.MouseButton.LeftButton)
        QTest.qWait(100)
        panel = ws._saturation_panel
        check(panel.isVisible() and not ws._reverb_panel.isVisible(), "點「飽和」→ 面板展開（跟其他分頁互斥）")
        check(panel.height() == PLUGIN_PANEL_HEIGHT, f"面板高 {panel.height()}（統一規格 {PLUGIN_PANEL_HEIGHT}）")
        body_min = panel.body.minimumSize().width()
        check(body_min <= PLUGIN_BODY_DESIGN_WIDTH, f"本體內容最小寬 {body_min} ≤ {PLUGIN_BODY_DESIGN_WIDTH}")
        power = panel._power_btn
        check(power.mapTo(panel, QPoint(power.width(), 0)).x() >= panel.width() - 14, "開關在標題列最右邊")
        texts = [lb.text() for lb in panel.findChildren(QLabel)]
        check(any("中頻 1k–10kHz" in t for t in texts) and any("高頻 10k–20kHz" in t for t in texts),
              "兩顆旋鈕下面有頻段說明（中頻 1k–10kHz／高頻 10k–20kHz）")
        check(panel._tube_knob.value() == 0 and panel._tape_knob.value() == 0, "預設兩顆都是 0（沒有效果）")
        track = ws._engine._tracks["vocal"]
        check(track.saturation is not None and track.saturation.params.tube == 0 and track.saturation.params.tape == 0,
              "引擎裡有飽和器、參數是 0")
        check("saturation" in ws.active_effect_keys() and "saturation" not in ws.effective_effect_keys(),
              "旋鈕 0：開關開著就算使用中（2026-11-02 起分頁外框只看開關），但給 AI 的「實際有作用」不算")

        print("\n[3] 旋鈕／開關")
        drag_knob_up(panel._tube_knob, 60)
        drag_knob_up(panel._tape_knob, 100)
        tube, tape = panel._tube_knob.value(), panel._tape_knob.value()
        p = track.saturation.params
        check(tube > 10 and tape > tube and abs(p.tube - tube / 100) < 1e-9 and abs(p.tape - tape / 100) < 1e-9,
              f"往上拖 → TUBE {tube:.0f}、TAPE {tape:.0f}，引擎同步（{p.tube:.2f}／{p.tape:.2f}）")
        check(panel._curve._params.tube == p.tube and panel._curve._params.tape == p.tape, "曲線圖跟著更新")
        check("saturation" in ws.active_effect_keys() and "saturation" in ws.effective_effect_keys(),
              f"有轉 → 使用中、也實際有作用：{ws.effective_effect_keys()}")
        panel._tube_knob.set_value(60.0)
        panel._tape_knob.set_value(80.0)
        QTest.qWait(50)
        panel.grab().save(str(SHOTS / "saturation_panel.png"))
        QTest.mouseClick(power, Qt.MouseButton.LeftButton)
        QTest.qWait(30)
        check(not track.saturation.params.enabled and panel._bypass_label.text() == "旁通"
              and "saturation" not in ws.active_effect_keys(),
              "按開關 → 旁通（引擎 enabled=False、不算使用中）")
        panel.grab().save(str(SHOTS / "saturation_panel_bypass.png"))
        QTest.mouseClick(power, Qt.MouseButton.LeftButton)
        QTest.qWait(30)
        check(track.saturation.params.enabled, "再按一次 → 啟用")
        QTest.mouseDClick(panel._tube_knob, Qt.MouseButton.LeftButton)
        QTest.qWait(30)
        check(panel._tube_knob.value() == 0 and track.saturation.params.tube == 0, "TUBE 旋鈕雙擊 → 歸零（引擎同步）")
        panel.reset()
        check(panel._tape_knob.value() == 0 and track.saturation.params.tape == 0 and track.saturation.params.enabled,
              "重置 → 兩顆歸零、開關打開")

        print("\n[4] 存檔 → 開啟")
        panel._tube_knob.set_value(70.0)
        panel._tape_knob.set_value(40.0)
        QTest.mouseClick(power, Qt.MouseButton.LeftButton)  # 存成旁通
        QTest.mouseClick(page._save_button, Qt.MouseButton.LeftButton)
        pid = page._current_project_id
        path = tmp / f"{pid}.json"
        saved = json.loads(path.read_text(encoding="utf-8"))["tracks"]["vocal"]
        sat_saved = saved.get("saturation") or {}
        check({k: sat_saved.get(k) for k in ("tube", "tape", "enabled")} == {"tube": 0.7, "tape": 0.4, "enabled": False},
              f"存檔 vocal.saturation：tube／tape／enabled＝{[sat_saved.get(k) for k in ('tube', 'tape', 'enabled')]}")
        check(saved.get("chain", [])[-2:] == ["reverb", "saturation"], "存檔的處理順序含飽和")
        page2 = new_page()
        pages.append(page2)
        page2.open_project(pid)
        check(wait_until(lambda: page2._stack.currentIndex() == 1), "open_project 前進到 Step2")
        QTest.qWait(100)
        p2 = page2._workspace._saturation_panel
        eng_p = page2._workspace._engine._tracks["vocal"].saturation.params
        check(p2._tube_knob.value() == 70 and p2._tape_knob.value() == 40 and not p2.is_enabled()
              and p2._bypass_label.text() == "旁通", "旋鈕 70／40、旁通都還原（面板）")
        check(abs(eng_p.tube - 0.7) < 1e-9 and abs(eng_p.tape - 0.4) < 1e-9 and not eng_p.enabled, "引擎參數還原")

        print("\n[5] 舊存檔")
        data = json.loads(path.read_text(encoding="utf-8"))
        data["tracks"]["vocal"].pop("saturation")
        data["tracks"]["vocal"]["chain"] = ["eq", "compressor", "deesser", "modify_eq", "la2a", "reverb"]
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        page3 = new_page()
        pages.append(page3)
        page3.open_project(pid)
        check(wait_until(lambda: page3._stack.currentIndex() == 1), "open_project 前進到 Step2")
        QTest.qWait(100)
        ws3 = page3._workspace
        p3 = ws3._saturation_panel
        check(p3._tube_knob.value() == 0 and p3._tape_knob.value() == 0 and p3.is_enabled(), "舊存檔沒有 saturation → 預設 0、開著")
        check(ws3.chain_order() == list(BUILTIN_CHAIN) and page3._stage_tabs.order() == list(BUILTIN_CHAIN)
              and ws3._engine.chain_order("vocal") == BUILTIN_CHAIN, "舊存檔的順序沒有 saturation → 補在 Reverb 後面")

        low_section(page, ws, tmp, pages)
    finally:
        for pg in pages:
            try:
                pg.shutdown()
                pg.close()
            except Exception:  # noqa: BLE001
                pass
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n截圖：{SHOTS}")
    if _fails:
        print(f"\n❌ {len(_fails)} 項失敗")
        for f in _fails:
            print("   -", f)
        sys.exit(1)
    print("\n✅ 全部通過")


if __name__ == "__main__":
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    font = QFont(theme.FONT_FAMILY)
    font.setPixelSize(14)
    app.setFont(font)
    run()
