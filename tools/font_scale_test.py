"""設定頁「字體大小」（標準／大 +2／特大 +4，2026-11-02）放大之後的版面測試（真實視窗）。在專案根目錄執行：
    python tools/font_scale_test.py          (Windows 中文輸出：set PYTHONIOENCODING=utf-8)
    python tools/font_scale_test.py --offset 2   只跑一種

字級是 `theme.fs(px) = px + theme.FONT_OFFSET`，main.py 在 import 任何畫面之前就設好（有些尺寸在模組載入時算），
所以每一種字級要在**自己的行程**裡測：沒有參數時這個行程測 +4，再開一個子行程測 +2。

使用者的螢幕：邏輯 1280×720、側邊欄展開 → 混音頁 1060 寬。檢查：
- 字級真的套上（App 預設字、`theme.fs()`）；設定頁有「字體大小」、選項／預設值、套用後存成數字；
- 側邊欄「MixMentor」沒被切；設定頁說明文字沒被切、主音量讀數放得下「100%」；
- 混音頁 Step1（真的範例音檔）沒有橫向捲軸；Step2 沒有橫向捲軸、七個內建分頁全部看得到（放不下就搬到下一行，
  不出現 ‹ ›）、頂端按鈕文字沒被切；
- 七個插件面板：同一個高度（`PLUGIN_PANEL_HEIGHT`）、本體放得下、沒有橫向捲軸、文字沒被切、長條錶寬度放得下
  「-60」、標出來的刻度字不疊、1176 指針錶刻度字不疊（-20／0／3 一定有）、去齒音旋鈕下面兩行字放得下；
- 混音摘要的電平錶、AI 助理視窗（比例 0.7、在頁面裡）、「混音分析」頁每一頁（沒有橫向捲軸、文字沒被切、
  「效果器實際壓了多少」的刻度字放得下）、更新日誌視窗（在主視窗裡）、VST 頁的「VST3／自訂」標籤。
截圖存到系統暫存資料夾給人眼確認。測試用暫存 ini（不碰使用者的設定、API 金鑰）、暫存專案資料夾。
"""
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OFFSET = int(sys.argv[sys.argv.index("--offset") + 1]) if "--offset" in sys.argv else 4
OUT = Path(tempfile.gettempdir()) / f"mixmentor_font_scale_{OFFSET}"
OUT.mkdir(exist_ok=True)
for _old in OUT.glob("*.png"):
    _old.unlink()

# MainWindow／設定頁／混音頁直接用 QSettings("MixMentor", "MixMentor")：在 import 畫面之前換成暫存 ini，
# 測試不會讀到、也不會寫到使用者的設定（裡面有 OpenRouter 金鑰）。
import PySide6.QtCore as QtCore  # noqa: E402

_RealSettings = QtCore.QSettings
_INI = str(OUT / "settings.ini")
Path(_INI).unlink(missing_ok=True)


class _IsolatedSettings(_RealSettings):
    def __init__(self, *args, **kwargs):
        if args[:2] == ("MixMentor", "MixMentor"):
            super().__init__(_INI, _RealSettings.Format.IniFormat)
        else:
            super().__init__(*args, **kwargs)


QtCore.QSettings = _IsolatedSettings

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtGui import QFont, QFontMetrics  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QScrollArea  # noqa: E402

from ui import theme  # noqa: E402

_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(f"(+{OFFSET}) {msg}")


def wait_ms(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def shot(widget, name: str) -> None:
    widget.grab().save(str(OUT / f"{name}.png"))


def clipped_labels(root, skip=()) -> list[str]:
    """看得到、但放不下自己文字的 QLabel：會換行的看高度、不換行的看寬度（`skip` 的型別刻意省略，不算）。"""
    bad = []
    for lab in root.findChildren(QLabel):
        if not lab.isVisible() or not lab.text() or isinstance(lab, tuple(skip)):
            continue
        if lab.wordWrap():
            need = lab.heightForWidth(lab.width())
            if lab.height() + 1 < need:
                bad.append(f"「{lab.text()[:16]}」高 {lab.height()} < {need}")
        elif lab.width() + 1 < lab.sizeHint().width():
            bad.append(f"「{lab.text()[:16]}」寬 {lab.width()} < {lab.sizeHint().width()}")
    return bad


def clipped_buttons(root) -> list[str]:
    return [f"「{b.text()[:12]}」寬 {b.width()} < {b.sizeHint().width()}"
            for b in root.findChildren(QPushButton)
            if b.isVisible() and b.text() and b.width() + 1 < b.sizeHint().width()]


def summary(items: list[str]) -> str:
    return "" if not items else "：" + "；".join(items[:5])


def run() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    theme.set_font_offset(OFFSET)  # 跟 main.py 一樣：在 import 畫面之前
    font = QFont(theme.FONT_FAMILY)
    font.setPixelSize(theme.fs(14))
    app.setFont(font)

    from ui import project_store

    project_store.PROJECTS_DIR = OUT / "projects"
    project_store.PROJECTS_DIR.mkdir(exist_ok=True)
    from ui.ai_advisor import AdviceRecord, parse_advice
    from ui.audio_io import load_audio
    from ui.main_window import MainWindow
    from ui.mix_analysis import analyze_engine
    from ui.pages import ai_chat
    from ui.pages import analysis_page as ap_mod
    from ui.pages import mix_page as mp
    from ui.pages import mix_workspace as mw
    from ui.pages import settings_page as sp
    from ui.pages.changelog_dialog import ChangelogDialog

    print(f"\n== 字級 +{OFFSET} ==")
    check(theme.FONT_OFFSET == OFFSET and theme.fs(14) == 14 + OFFSET, f"theme.fs(14) = {theme.fs(14)}")
    check(app.font().pixelSize() == 14 + OFFSET, f"App 預設字 {app.font().pixelSize()}px")
    check(mw.PLUGIN_PANEL_HEIGHT == 300 + 8 * OFFSET, f"插件面板高度 {mw.PLUGIN_PANEL_HEIGHT}")

    win = MainWindow()
    win.resize(1280, 720)
    win.show()
    QTest.qWaitForWindowExposed(win)
    wait_ms(300)

    # ── 1. 側邊欄、設定頁 ───────────────────────────────
    print("\n== 側邊欄、設定頁 ==")
    brand = win.sidebar._brand_label
    check(brand.width() >= brand.sizeHint().width(), f"側邊欄「MixMentor」放得下（{brand.width()} ≥ {brand.sizeHint().width()}）")
    win.go_to("settings")
    settings = win._pages["settings"]
    wait_ms(200)
    box = settings._font_size_box
    names = [box.itemText(i) for i in range(box.count())]
    check(names == [n for n, _o in theme.FONT_SIZE_CHOICES], f"字體大小選項 {names}")
    check(box.currentText() == sp._font_size_label(theme.DEFAULT_FONT_OFFSET),
          f"沒存過設定時預設「{box.currentText()}」（特大）")
    bad = clipped_labels(settings) + clipped_buttons(settings)
    check(not bad, "設定頁文字沒被切" + summary(bad))
    readout = settings._volume_readout
    check(readout.width() >= QFontMetrics(readout.font()).horizontalAdvance("100%"), "主音量讀數放得下「100%」")
    other = next(n for n, o in theme.FONT_SIZE_CHOICES if o != OFFSET)
    box.setCurrentText(other)
    settings.display_apply_requested.disconnect()  # 「套用」也會套用顯示模式（預設全螢幕），測試要維持 1280×720
    settings._on_apply()
    stored = int(settings._settings.value(theme.SETTINGS_FONT_OFFSET))
    check(stored == sp._font_size_offset(other), f"套用「{other}」→ 存成 {stored}")
    check("重新開啟" in settings._status_label.text(), f"提示要重開：「{settings._status_label.text()}」")
    box.setCurrentText(sp._font_size_label(OFFSET))
    settings._on_apply()
    check("重新開啟" not in settings._status_label.text(), "選回目前的字級就不用提示重開")
    scroll = settings.findChild(QScrollArea)
    scroll.widget().grab().save(str(OUT / "settings.png"))

    # ── 2. 混音頁 Step1／Step2 ─────────────────────────
    print("\n== 混音頁（1060 寬） ==")
    mix = win._pages["mix"]
    win.go_to("mix")
    ex = ROOT / "assets" / "examples"
    mix._audio = {"instrumental": load_audio(str(ex / "夜空中最亮的星副歌伴奏.wav")),
                  "vocal": load_audio(str(ex / "夜空中最亮的星副歌人聲.wav"))}
    mix._project_name_input.setText("夜空中最亮的星")
    mix._project_name_auto = False
    mix._refresh_all()
    wait_ms(300)
    hbar = mix.findChild(QScrollArea, "mixScroll").horizontalScrollBar()
    check(mix.width() == 1060, f"混音頁 {mix.width()} 寬")
    check(hbar.maximum() == 0, f"Step1 沒有橫向捲軸（溢出 {hbar.maximum()}px）")
    shot(win, "mix_step1")
    mix._on_start_mixing()
    wait_ms(400)
    tabs = mix._stage_tabs
    check(hbar.maximum() == 0, f"Step2 沒有橫向捲軸（溢出 {hbar.maximum()}px）")
    check(not (tabs._left_arrow.isVisible() or tabs._right_arrow.isVisible()), "七個分頁全部看得到（沒有 ‹ ›）")
    viewport = tabs._scroll.viewport()
    outside = [k for k, b in tabs._panel_btns.items()
               if b.geometry().right() > viewport.width() + tabs._scroll.horizontalScrollBar().value()]
    check(not outside, f"分頁都在分頁列裡面（分頁{'在下一行' if mix.tabs_on_own_row() else '在頂端那排'}）"
          + summary(outside))
    if OFFSET >= 4:
        check(mix.tabs_on_own_row(), "+4：頂端那排放不下分頁 → 分頁搬到下一行")
    if mix.tabs_on_own_row():
        top_y = mix._save_button.mapTo(mix, mix._save_button.rect().topLeft()).y()
        tab_y = tabs.mapTo(mix, tabs.rect().topLeft()).y()
        check(tab_y > top_y + mix._save_button.height(), f"分頁在頂端按鈕下面（{tab_y} > {top_y}）")
    bad = clipped_buttons(mix) + [f"專案名稱 {mix._project_name_input.width()}"] * (mix._project_name_input.width() < 140)
    check(not bad, f"頂端按鈕沒被切（{[b[0].text() for b in mix._top_buttons]}）" + summary(bad))
    shot(win, "mix_step2")

    print("\n== 七個插件面板 ==")
    ws = mix._workspace
    heights = set()
    for key in list(tabs._order):
        tabs._panel_btns[key].setChecked(True)
        wait_ms(250)
        panel = ws._panel_for(key)
        heights.add(panel.height())
        body = panel.body_host
        bad = clipped_labels(panel) + clipped_buttons(panel)
        for knob in panel.findChildren(mw._Knob1176):
            texts = [knob._label_text] + [knob._format_for(v) for v in (*knob._range, knob.value())]
            fm = QFontMetrics(_pixel_font(knob.font(), theme.fs(14)))
            widest = max(fm.horizontalAdvance(t) for t in texts)
            if widest > knob.width():
                bad.append(f"旋鈕 {knob._label_text} 字寬 {widest} > {knob.width()}")
        check(hbar.maximum() == 0 and body.width() >= body.minimumSizeHint().width() and not bad,
              f"{key}：沒有橫向捲軸（{hbar.maximum()}）、本體 {body.width()} ≥ {body.minimumSizeHint().width()}、"
              f"文字沒被切" + summary(bad))
        panel.grab().save(str(OUT / f"panel_{key}.png"))
    tabs._panel_btns[tabs._order[-1]].setChecked(False)
    check(heights == {mw.PLUGIN_PANEL_HEIGHT}, f"七個面板同一個高度 {sorted(heights)}")

    # 加 VST 分頁（2026-11-04 抓到：新按鈕還沒顯示就量寬度 → 分頁列太窄、按鈕疊在一起）
    vst_path = ROOT / "tools" / "test_plugins" / "DragonflyPlateReverb.vst3"
    if vst_path.exists():
        from ui.vst_host import _infos_from_result, run_scan_worker

        result = run_scan_worker([str(vst_path)]).get(str(vst_path), {})
        infos = _infos_from_result(str(vst_path), result)
        error = mix.add_vst(infos[0]) if infos else "掃描失敗"
        wait_ms(300)
        geo = [(tabs._panel_btns[k].x(), tabs._panel_btns[k].width()) for k in tabs._order]
        overlap = [tabs._order[i] for i in range(1, len(geo)) if geo[i][0] < geo[i - 1][0] + geo[i - 1][1]]
        check(not error and len(tabs._order) == 8 and not overlap and tabs._inner.width() >= tabs._content_width()
              and hbar.maximum() == 0,
              f"加 VST 分頁：八個分頁不疊在一起、分頁列寬度跟著變（{tabs._inner.width()} ≥ {tabs._content_width()}）"
              + summary(([error] if error else []) + overlap))
        shot(win, "mix_step2_vst")

    print("\n== 錶、旋鈕 ==")
    fm14 = QFontMetrics(_pixel_font(app.font(), theme.fs(14)))
    meters = (ws.findChildren(mw._DeEssMeter) + ws.findChildren(mw._LA2AMeter)
              + ws._summary.findChildren(mw._LevelMeter))
    narrow = [type(m).__name__ for m in meters
              if m.width() < m._track_rect().right() + 6 + fm14.horizontalAdvance("-60")]
    check(len(meters) >= 6 and not narrow, f"{len(meters)} 支長條錶放得下刻度字「-60」" + summary(narrow))
    ys = [0.0, 13.0, 26.0, 39.0, 52.0, 65.0]
    stride = mw._tick_label_stride(ys, fm14.capHeight() + 4)
    labelled = ys[::stride]
    check(all(b - a >= fm14.capHeight() + 4 for a, b in zip(labelled, labelled[1:])),
          f"間距 13px 的刻度隔 {stride} 個標一次，標出來的字不疊")
    check(mw._tick_label_stride([0.0, 40.0, 80.0], 17) == 1, "間距夠的時候每個刻度都標")
    vu = ws.findChild(mw._GainReductionMeter1176)
    rects = vu.tick_label_rects(QFontMetrics(_pixel_font(vu.font(), theme.fs(14))))
    overlaps = [(a, b) for a in rects for b in rects if a < b and rects[a].intersects(rects[b])]
    check({-20, 0, 3} <= set(rects) and not overlaps,
          f"1176 指針錶刻度字不疊（標了 {sorted(rects)}）" + summary([str(o) for o in overlaps]))
    knob = ws.findChild(mw._DeEssKnob)
    need = int(mw._DEESS_KNOB_DIAMETER) + mw._DEESS_KNOB_LABEL_GAP + knob._label_h + knob._hint_h
    check(knob.height() >= need and knob.width() >= QFontMetrics(knob._hint_font).horizontalAdvance(mw._DEESS_KNOB_HINT),
          f"去齒音旋鈕下面兩行字放得下（高 {knob.height()} ≥ {need}）")
    bad = clipped_labels(ws._summary)
    check(not bad, "混音摘要文字沒被切" + summary(bad))

    # ── 3. AI 助理、混音分析頁 ──────────────────────────
    print("\n== AI 助理、混音分析頁 ==")
    analysis = analyze_engine(ws.build_export_engine())
    advice = parse_advice('{"summary": "人聲跟伴奏的平衡不錯；人聲偏乾，加一點 Reverb 會更有空間感。", '
                          '"suggestions": [{"effect": "reverb", "param": "amount", "value": "25", '
                          '"why": "空間感量不到殘響", "how": "Reverb 分頁的混響量轉到 25"}]}')
    record = AdviceRecord(analysis, advice, model_name="NVIDIA: Nemotron 3.5 Super VL (free)")
    mix._settings.setValue("ai_privacy_ack", True)
    mix.show_ai_panel()
    mix._ai_panel.restore(record.to_dict())
    wait_ms(400)
    geo = mix._ai_panel.geometry()
    check(mix.rect().contains(geo) and abs(geo.width() / geo.height() - ai_chat.PANEL_ASPECT) < 0.01,
          f"AI 助理視窗 {geo.width()}×{geo.height()} 在頁面裡、比例 {ai_chat.PANEL_ASPECT}")
    shot(win, "ai_panel")
    mix.hide_ai_panel()

    page = win._pages["analysis"]
    page.set_record(record, "夜空中最亮的星")
    win.go_to("analysis")
    wait_ms(300)
    page_bad = []
    for i, title in enumerate(page.page_titles()):
        page.go_to_page(i)
        wait_ms(150)
        if page.scroll.horizontalScrollBar().maximum() > 0:
            page_bad.append(f"第 {i + 1} 頁有橫向捲軸")
        page_bad += [f"第 {i + 1} 頁 {b}" for b in clipped_labels(page)]
        page.scroll.widget().grab().save(str(OUT / f"analysis_{i:02d}.png"))
    check(not page_bad, f"混音分析頁 {len(page.page_titles())} 頁：沒有橫向捲軸、文字沒被切" + summary(page_bad))
    bars = page.findChildren(ap_mod._GainReductionBar)
    check(bars and all(b.height() >= 20 + fm14.height() for b in bars),
          f"「效果器實際壓了多少」{len(bars)} 條的刻度字放得下")

    dlg = ChangelogDialog(win)
    dlg.show()
    wait_ms(300)
    top_left = dlg.mapToGlobal(dlg.rect().topLeft())
    inside = win.frameGeometry().contains(top_left) and dlg.height() <= win.height()
    bad = clipped_labels(dlg)
    check(inside and not bad, f"更新日誌視窗在主視窗裡（{dlg.width()}×{dlg.height()}）、文字沒被切" + summary(bad))
    shot(dlg, "changelog")
    dlg.close()

    vst = win._pages["vst"]
    tags = [lab for lab in vst.findChildren(QLabel) if lab.text() in ("VST3", "自訂")]
    check(tags and all(lab.width() >= QFontMetrics(_pixel_font(lab.font(), theme.fs(14))).horizontalAdvance(lab.text())
                       for lab in tags), f"VST 頁 {len(tags)} 個「VST3／自訂」標籤放得下")

    for key in ("home", "projects", "about"):
        win.go_to(key)
        wait_ms(200)
        p = win._pages[key]
        scroll = p.findChild(QScrollArea)
        h_over = scroll.horizontalScrollBar().maximum() if scroll is not None else 0
        check(h_over == 0, f"{key}：沒有橫向捲軸")
        shot(win, f"page_{key}")

    vst.shutdown()
    ws.shutdown()
    win.hide()
    win.deleteLater()
    print(f"\n截圖：{OUT}")


def _pixel_font(base: QFont, px: int) -> QFont:
    f = QFont(base)
    f.setPixelSize(px)
    return f


def main() -> None:
    run()
    code = 1 if _fails else 0
    if "--offset" not in sys.argv:
        print("\n== 子行程：字級 +2 ==", flush=True)
        child = subprocess.run([sys.executable, __file__, "--offset", "2"])
        code = code or child.returncode
    print()
    if _fails:
        print(f"❌ {len(_fails)} 項失敗")
        for m in _fails:
            print("   -", m)
    if code:
        if not _fails:
            print("❌ 子行程（+2）有失敗")
        sys.exit(1)
    print("✅ 全部通過")


if __name__ == "__main__":
    main()
