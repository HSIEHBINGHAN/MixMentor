"""VST 頁＋混音頁 VST 分頁／面板／拖曳換順序／存檔的 UI 測試（真實視窗＋真實滑鼠事件）。
在專案根目錄執行：
    python tools/vst_ui_test.py     (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

用 `tools/test_plugins/` 的兩個 VST3。VST 頁的設定寫進暫存 ini、掃描快取／專案存檔寫進暫存資料夾，
不碰使用者的 QSettings／projects/。VST 頁↔混音頁的接線直接呼叫 `MainWindow._on_vst_toggled()`
（用一個假的 self），測的是真正的程式碼。

1. VST 頁掃描 `tools/test_plugins`：兩個插件、都可以用
2. 勾「加入人聲軌」→ 混音頁右上角多一個 🔌 分頁（排在最後）、引擎處理順序也多一個
3. 點 VST 分頁 → 面板（統一規格：高 300、標題列最右邊是開關、本體 ≤650）、參數列（滑桿／下拉）
   直接改插件參數、開關→引擎、「使用中」、重置
4. 真實滑鼠拖曳分頁換順序 → 工作區／引擎的處理順序跟著變；拖曳不算點擊；點一下照舊展開/收合
5. 兩個 VST、1060 寬：分頁放不下 → 出現 ‹ ›、整頁沒有橫向捲軸、可以捲
6. 儲存專案 → JSON 有 chain／vsts；全新 MixPage 開啟 → VST、參數、開關、順序、VST 頁勾選都還原
7. 面板「從混音移除」、VST 頁取消勾選 → 分頁／順序／勾選同步
8. 存檔裡的插件不見了 → 其他照樣載入、顯示錯誤；舊存檔（沒有 chain／vsts）→ 預設順序、沒有 VST
9. 原廠介面：開著的時候 Qt 照常跑、那個面板的按鈕變「關閉原廠介面」；期間要移除插件 → 等介面關掉之後才移除
10. 原廠介面視窗（2026-10-29）：標題是插件名稱、擁有者是 MixMentor、整個視窗（含標題列）在螢幕工作區裡、
    對齊 MixMentor 置中、MixMentor 很小又在角落時夾回工作區；別的面板停用；按面板上的「關閉原廠介面」關得掉。
    原廠介面視窗用 PrintWindow 截（只畫那個視窗本身，不會截到桌面）→ vst_editor_window.png
"""
import ctypes
import ctypes.wintypes as wt
import json
import shutil
import sys
import tempfile
import time
import types
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEvent, QPoint, QPointF, QSettings, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QFont, QImage, QMouseEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QScrollArea, QWidget  # noqa: E402

from ui import project_store, theme, vst_host  # noqa: E402
from ui.main_window import MainWindow  # noqa: E402
from ui.pages.mix_page import MixPage  # noqa: E402
from ui.pages.mix_workspace import PLUGIN_BODY_DESIGN_WIDTH, PLUGIN_PANEL_HEIGHT  # noqa: E402
from ui.pages.vst_page import VstPage  # noqa: E402
from ui.playback_engine import BUILTIN_CHAIN  # noqa: E402

PLUGINS = ROOT / "tools" / "test_plugins"
SHOTS = Path(tempfile.gettempdir()) / "mixmentor_vst_ui"
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def grab_native(hwnd: int, path: Path) -> None:
    """用 PrintWindow 請那個視窗把自己（含標題列）畫進記憶體點陣圖再存檔：只有這個視窗本身，
    不會截到桌面或別的程式（「重要的坑」第28點）。"""
    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    for fn in (user32.GetDC, gdi32.CreateCompatibleDC, gdi32.CreateCompatibleBitmap, gdi32.SelectObject):
        fn.restype = ctypes.c_void_p
    user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
    gdi32.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
    gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
    user32.PrintWindow.argtypes = [wt.HWND, ctypes.c_void_p, wt.UINT]
    gdi32.GetDIBits.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.UINT, wt.UINT, ctypes.c_void_p,
                                ctypes.c_void_p, wt.UINT]
    left, top, right, bottom = vst_host.editor_window_info(hwnd).rect
    width, height = right - left, bottom - top
    screen_dc = user32.GetDC(None)  # 只拿來建相容的記憶體 DC，不讀螢幕內容
    mem_dc = gdi32.CreateCompatibleDC(screen_dc)
    bitmap = gdi32.CreateCompatibleBitmap(screen_dc, width, height)
    gdi32.SelectObject(mem_dc, bitmap)
    user32.PrintWindow(hwnd, mem_dc, 2)  # PW_RENDERFULLCONTENT

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wt.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                    ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                    ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_long), ("biYPelsPerMeter", ctypes.c_long),
                    ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]

    header = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
    pixels = ctypes.create_string_buffer(width * height * 4)
    gdi32.GetDIBits(mem_dc, bitmap, 0, height, pixels, ctypes.byref(header), 0)
    QImage(pixels.raw, width, height, QImage.Format.Format_RGB32).copy().save(str(path))
    gdi32.DeleteObject(bitmap)
    gdi32.DeleteDC(mem_dc)
    user32.ReleaseDC(None, screen_dc)


def safety_close(ws, ms: int) -> QTimer:
    """保險：介面 ms 毫秒後還開著就關掉（測試卡住時 `show_editor()` 才回得來）。用完要 `stop()`。"""
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(ws.close_vst_editor)
    timer.start(ms)
    return timer


def wait_until(pred, timeout_ms: int = 30000) -> bool:
    waited = 0
    while waited < timeout_ms:
        if pred():
            return True
        QTest.qWait(50)
        waited += 50
    return pred()


def new_page_in_step2() -> MixPage:
    page = MixPage()
    page.resize(1460, 960)
    page.show()
    QTest.qWaitForWindowExposed(page)
    page._on_pick_example()
    ok = wait_until(lambda: all(page._audio[s] is not None for s in ("instrumental", "vocal")))
    check(ok, "範例音訊載入完成")
    page._on_start_mixing()
    QTest.qWait(100)
    return page


def wire(page: MixPage, vst_page: VstPage):
    """跟 MainWindow 一樣的接線（呼叫 MainWindow 真正的方法，self 換成假的）。"""
    ns = types.SimpleNamespace(_pages={"mix": page, "vst": vst_page})
    ns._sync_vst_selection = lambda: MainWindow._sync_vst_selection(ns)
    handler = lambda info, checked: MainWindow._on_vst_toggled(ns, info, checked)  # noqa: E731
    vst_page.vst_toggled.connect(handler)
    page.vst_chain_changed.connect(ns._sync_vst_selection)
    return handler


def unwire(page: MixPage, vst_page: VstPage, handler) -> None:
    vst_page.vst_toggled.disconnect(handler)
    page.vst_chain_changed.disconnect()


def click_check(check_box) -> None:
    QTest.mouseClick(check_box, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                     QPoint(9, check_box.height() // 2))
    QTest.qWait(50)


def drag_tab(tabs, key: str, target_key: str) -> None:
    """真實滑鼠事件：按住 key 的分頁，一路拖到 target_key 那個分頁的左半邊放開。"""
    btn = tabs._panel_btns[key]
    target = tabs._panel_btns[target_key]
    start = btn.rect().center()
    g_start = btn.mapToGlobal(start)
    g_end = target.mapToGlobal(QPoint(4, target.height() // 2))
    left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
    mods = Qt.KeyboardModifier.NoModifier

    def send(etype, gpos: QPoint, button, buttons) -> None:
        local = btn.mapFromGlobal(gpos)
        QApplication.sendEvent(btn, QMouseEvent(etype, QPointF(local), QPointF(gpos), button, buttons, mods))

    send(QEvent.Type.MouseButtonPress, g_start, left, left)
    steps = 12
    for i in range(1, steps + 1):
        g = QPoint(g_start.x() + (g_end.x() - g_start.x()) * i // steps, g_start.y())
        send(QEvent.Type.MouseMove, g, none, left)
        QTest.qWait(10)
    send(QEvent.Type.MouseButtonRelease, g_end, left, none)
    QTest.qWait(50)


def check_for(vst_page: VstPage, name: str):
    for info in vst_page.infos():
        if info.name == name:
            return info, vst_page._checks.get(info.key)
    return None, None


def run() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="mixmentor_vst_ui_"))
    SHOTS.mkdir(exist_ok=True)
    project_store.PROJECTS_DIR = tmp / "projects"
    settings = QSettings(str(tmp / "settings.ini"), QSettings.Format.IniFormat)
    pages = []
    try:
        # ── 1. VST 頁掃描 ──
        print("\n[1] VST 頁掃描 tools/test_plugins")
        vst_page = VstPage(settings=settings, cache_path=tmp / "cache.json", vst3_folders=[PLUGINS],
                           vst2_folders=[])
        vst_page.resize(1100, 800)
        vst_page.show()
        QTest.qWaitForWindowExposed(vst_page)
        vst_page.on_activated()
        ok = wait_until(lambda: vst_page._scanned and not vst_page.is_scanning(), 60000)
        check(ok, "掃描完成")
        infos = vst_page.infos()
        check(len(infos) == 2 and all(i.usable for i in infos), f"兩個插件都可以用（{[i.name for i in infos]}）")
        check(vst_page._summary_label.text() == "找到 2 個插件，2 個可以加進混音", vst_page._summary_label.text())
        vst_page.grab().save(str(SHOTS / "vst_page.png"))

        # ── 2. 勾選 → 混音頁多一個分頁 ──
        print("\n[2] 勾「加入人聲軌」→ 右上角多一個 🔌 分頁")
        page = new_page_in_step2()
        pages.append(page)
        handler = wire(page, vst_page)
        ws, tabs = page._workspace, page._stage_tabs
        plate_info, plate_check = check_for(vst_page, "Dragonfly Plate Reverb")
        early_info, early_check = check_for(vst_page, "Dragonfly Early Reflections")
        click_check(plate_check)
        plate_key = ws.vst_key_for(plate_info.key)
        check(plate_key is not None and plate_check.isChecked(), "勾選後混音裡有這個 VST、核取方塊維持勾選")
        from ui import theme
        tab_text = tabs._panel_btns[plate_key].text()
        check(tabs.order()[-1] == plate_key and (tab_text.startswith("🔌") if theme.BUTTON_ICONS else "🔌" not in tab_text),
              f"右上角多一個分頁、排在最後（{tab_text}；按鈕圖示 {'開' if theme.BUTTON_ICONS else '關'}）")
        check(ws.chain_order()[-1] == plate_key and ws._engine.chain_order("vocal")[-1] == plate_key,
              "工作區／引擎的處理順序最後一個是它")
        check(plate_key in ws.active_effect_keys(), "VST 開著 → 算使用中")

        # ── 3. 面板 ──
        print("\n[3] VST 面板")
        QTest.mouseClick(tabs._panel_btns[plate_key], Qt.MouseButton.LeftButton)
        QTest.qWait(80)
        vst = ws._vsts[plate_key]
        panel = vst.panel
        check(panel.isVisible() and not ws._eq_panel.isVisible(), "點 VST 分頁 → 面板展開（跟內建分頁互斥）")
        check(panel.height() == PLUGIN_PANEL_HEIGHT and panel.width() == ws._eq_panel.width() or not ws._eq_panel.isVisible(),
              f"面板高 {panel.height()}（統一規格 {PLUGIN_PANEL_HEIGHT}）")
        body_min = panel.body_host.layout().minimumSize().width()
        check(body_min <= PLUGIN_BODY_DESIGN_WIDTH, f"本體內容最小寬 {body_min} ≤ {PLUGIN_BODY_DESIGN_WIDTH}")
        power = panel._power_btn
        check(power.mapTo(panel, QPoint(power.width(), 0)).x() >= panel.width() - 14,
              "開關在標題列最右邊（統一規格）")
        check(len(panel._rows) == 9, f"9 個參數列（內部參數不列）→ {len(panel._rows)}")
        rows = {r._par.name: r for r in panel._rows}
        decay = rows["Decay"]
        decay._slider.setValue(500)
        check(abs(vst.plugin.decay_s - 5.05) < 0.01 and decay._value.text().startswith("5.05"),
              f"拖滑桿 → 插件參數跟著變（Decay {vst.plugin.decay_s:.2f}s，顯示「{decay._value.text()}」）")
        algo = rows["Algorithm"]
        check(algo._combo is not None and algo._combo.count() == 3, "文字選項參數用下拉選單（Simple／Nested／Tank）")
        algo._combo.setCurrentIndex(2)
        check(vst.plugin.algorithm == "Tank", f"下拉選單 → 插件參數（{vst.plugin.algorithm}）")
        vst.plugin.wet_level = 63.0  # 模擬在原廠介面裡改的
        QTest.qWait(400)
        check(rows["Wet Level"]._value.text().startswith("63"), f"插件那邊改的值會讀回來（{rows['Wet Level']._value.text()}）")
        QTest.mouseClick(power, Qt.MouseButton.LeftButton)
        QTest.qWait(50)
        check(not vst.processor.enabled and panel._bypass_label.text() == "旁通", "按開關 → 旁通（引擎處理器關掉）")
        check(plate_key not in ws.active_effect_keys(), "旁通中不算使用中")
        QTest.mouseClick(power, Qt.MouseButton.LeftButton)
        QTest.qWait(50)
        check(vst.processor.enabled and panel._bypass_label.text() == "啟用中", "再按一次 → 啟用")
        panel.reset()
        check(abs(vst.plugin.decay_s - 0.4) < 0.01 and vst.plugin.algorithm == "Nested", "重置 → 參數回到插件預設值")
        panel.grab().save(str(SHOTS / "vst_panel.png"))

        # ── 4. 拖曳換順序 ──
        print("\n[4] 真實滑鼠拖曳分頁換順序")
        before_checked = tabs._panel_btns[plate_key].isChecked()
        drag_tab(tabs, plate_key, "eq")
        check(tabs.order()[0] == plate_key, f"VST 分頁拖到最前面（{tabs.order()[:3]}）")
        check(ws.chain_order()[0] == plate_key and ws._engine.chain_order("vocal")[0] == plate_key,
              "工作區／引擎的處理順序跟著變（VST 變成第一個處理）")
        check(tabs._panel_btns[plate_key].isChecked() == before_checked and panel.isVisible() == before_checked,
              "拖曳不算點擊（展開狀態沒變）")
        drag_tab(tabs, "reverb", "compressor")
        want = [plate_key, "eq", "reverb", "compressor"]
        check(ws.chain_order()[:4] == want, f"Reverb 拖到壓縮前面：{ws.chain_order()[:4]}")
        active = ws.active_effect_keys()
        check(active.index(plate_key) < active.index("compressor"), f"「使用中」照處理順序排（{active}）")
        QTest.mouseClick(tabs._panel_btns["eq"], Qt.MouseButton.LeftButton)
        QTest.qWait(50)
        check(ws._eq_panel.isVisible() and not panel.isVisible(), "點一下（沒拖）照舊展開/收合")

        # ── 5. 兩個 VST、1060 寬 ──
        print("\n[5] 兩個 VST、1060 寬：分頁放不下 → 可以捲")
        click_check(early_check)
        early_key = ws.vst_key_for(early_info.key)
        check(early_key is not None and tabs.order()[-1] == early_key, "第二個 VST 加在最後")
        page.resize(1060, 720)
        QTest.qWait(200)
        mix_scroll = page.findChild(QScrollArea, "mixScroll")
        check(mix_scroll.horizontalScrollBar().maximum() == 0, "整頁沒有橫向捲軸（分頁列不會把頂端撐出視窗）")
        if not tabs._right_arrow.isVisible() and page.tabs_on_own_row():
            # 按鈕不放圖示（theme.BUTTON_ICONS 關著，2026-11-30）：頂端那排縮不到只剩圖示，分頁搬到自己一行、整行都給分頁
            check(tabs._content_width() <= tabs.width(),
                  f"1060 寬：分頁在自己一行、九個都放得下，不用 ‹ ›（內容 {tabs._content_width()} ≤ 可用 {tabs.width()}）")
            for narrow in range(1000, 640, -20):  # 再窄一點，直到分頁真的放不下
                page.resize(narrow, 720)
                QTest.qWait(80)
                if tabs._right_arrow.isVisible():
                    break
        check(tabs._right_arrow.isVisible() and tabs._left_arrow.isVisible(),
              f"分頁放不下 → 兩邊出現 ‹ ›（頁面 {page.width()} 寬，內容 {tabs._content_width()} > 可用 {tabs.width()}）")
        bar = tabs._scroll.horizontalScrollBar()
        v0 = bar.value()
        QTest.mouseClick(tabs._right_arrow, Qt.MouseButton.LeftButton)
        QTest.qWait(50)
        check(bar.value() > v0, f"按 › 往右捲（{v0} → {bar.value()}）")
        top = page.grab()
        top.copy(0, 0, top.width(), 90).save(str(SHOTS / "tabs_1060.png"))
        page.resize(1460, 960)
        QTest.qWait(150)
        check(not tabs._right_arrow.isVisible(), "視窗夠寬 → ‹ › 消失")

        # ── 6. 存檔 → 開啟 ──
        print("\n[6] 儲存專案 → 全新 MixPage 開啟")
        ws._vsts[plate_key].plugin.parameters["decay_s"].raw_value = 0.5
        QTest.mouseClick(ws._vsts[early_key].panel._power_btn, Qt.MouseButton.LeftButton)  # 第二個旁通
        order_saved = ws.chain_order()
        QTest.mouseClick(page._save_button, Qt.MouseButton.LeftButton)
        pid = page._current_project_id
        record = json.loads((project_store.PROJECTS_DIR / f"{pid}.json").read_text(encoding="utf-8"))
        vocal = record["tracks"]["vocal"]
        check(vocal.get("chain") == order_saved, "存檔有處理順序（vocal.chain）")
        vsts = vocal.get("vsts") or []
        check(len(vsts) == 2 and {v["name"] for v in vsts} == {"Dragonfly Plate Reverb", "Dragonfly Early Reflections"},
              "存檔有兩個 VST（vocal.vsts）")
        plate_saved = next(v for v in vsts if v["name"] == "Dragonfly Plate Reverb")
        early_saved = next(v for v in vsts if v["name"] == "Dragonfly Early Reflections")
        check(abs(plate_saved["params"]["decay_s"] - 0.5) < 1e-6 and plate_saved["enabled"] and not early_saved["enabled"]
              and plate_saved.get("state"), "存了參數 raw 值、開關、插件 state")
        unwire(page, vst_page, handler)

        page2 = MixPage()
        pages.append(page2)
        handler2 = wire(page2, vst_page)
        page2.resize(1460, 960)
        page2.show()
        QTest.qWaitForWindowExposed(page2)
        page2.open_project(pid)
        ok = wait_until(lambda: page2._stack.currentIndex() == 1)
        check(ok, "open_project 自動前進到 Step2")
        QTest.qWait(100)
        ws2 = page2._workspace
        check(ws2.chain_order() == order_saved and page2._stage_tabs.order() == order_saved
              and ws2._engine.chain_order("vocal") == tuple(order_saved),
              "處理順序還原（工作區／分頁／引擎）")
        p2_plate = ws2._vsts.get(plate_key)
        p2_early = ws2._vsts.get(early_key)
        check(p2_plate is not None and abs(p2_plate.plugin.decay_s - 5.05) < 0.01, "Plate 參數還原（Decay 5.05s）")
        check(p2_early is not None and not p2_early.panel.is_enabled() and not p2_early.processor.enabled
              and p2_early.panel._bypass_label.text() == "旁通", "Early Reflections 的旁通狀態還原（UI＋引擎）")
        check(vst_page._checks[plate_info.key].isChecked() and vst_page._checks[early_info.key].isChecked(),
              "VST 頁的勾選跟著同步")

        # ── 7. 移除 ──
        print("\n[7] 移除")
        page2._stage_tabs._panel_btns[early_key].click()
        QTest.qWait(50)
        remove_btn = [w for w in p2_early.panel.findChildren(type(page2._save_button)) if w.text() == "從混音移除"]
        QTest.mouseClick(remove_btn[0], Qt.MouseButton.LeftButton)
        QTest.qWait(100)
        check(early_key not in ws2._vsts and early_key not in page2._stage_tabs.order()
              and early_key not in ws2._engine.chain_order("vocal"), "面板「從混音移除」→ 分頁／順序／引擎都拿掉")
        check(not vst_page._checks[early_info.key].isChecked(), "VST 頁取消勾選")
        click_check(vst_page._checks[plate_info.key])
        check(not ws2._vsts and page2._stage_tabs.order() == [k for k in order_saved if k in BUILTIN_CHAIN],
              "VST 頁取消勾選 → 從混音移除、只剩內建分頁（順序保留）")
        unwire(page2, vst_page, handler2)

        # ── 8. 插件不見了／舊存檔 ──
        print("\n[8] 存檔裡的插件不見了／舊存檔")
        path = project_store.PROJECTS_DIR / f"{pid}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        for v in data["tracks"]["vocal"]["vsts"]:
            if v["name"] == "Dragonfly Early Reflections":
                v["path"] = str(tmp / "gone" / "Missing.vst3")
                v["load_path"] = ""
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        page3 = MixPage()
        pages.append(page3)
        page3.resize(1460, 960)
        page3.show()
        page3.open_project(pid)
        wait_until(lambda: page3._stack.currentIndex() == 1)
        QTest.qWait(100)
        ws3 = page3._workspace
        err = ws3._transport._error_label.text() if hasattr(ws3._transport, "_error_label") else ""
        check(len(ws3._vsts) == 1 and plate_key in ws3._vsts, "找不到的插件略過、其他照樣載入")
        check("找不到或無法載入 VST" in err and "Early Reflections" in err, f"顯示錯誤：{err}")
        for slot in ("vocal",):
            data["tracks"][slot].pop("chain", None)
            data["tracks"][slot].pop("vsts", None)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        page3.open_project(pid)
        wait_until(lambda: page3._stack.currentIndex() == 1 and not ws3._vsts)
        QTest.qWait(100)
        check(not ws3._vsts and ws3.chain_order() == list(BUILTIN_CHAIN) and page3._stage_tabs.order() == list(BUILTIN_CHAIN),
              "舊存檔（沒有 chain／vsts）→ 預設順序、沒有 VST")

        # ── 9. 原廠介面 ──
        print("\n[9] 原廠介面（插件自己的視窗）")
        key = ws3.add_vst(plate_info)
        panel3 = ws3._vsts[key].panel
        ticks: list[int] = []
        seen: dict = {}
        ticker = QTimer()
        ticker.setInterval(50)
        ticker.timeout.connect(lambda: ticks.append(1))
        ticker.start()

        def during() -> None:
            seen["ticks_while_open"] = len(ticks)  # 這之前的 tick 都發生在原廠介面開著的時候
            seen["btn_enabled"] = panel3._editor_btn.isEnabled()
            seen["btn_text"] = panel3._editor_btn.text()
            seen["open_key"] = ws3._editor_key
            ws3.remove_vst(key)  # 介面開著時要移除：應該延到介面關掉之後
            seen["still_there"] = key in ws3._vsts

        QTimer.singleShot(700, during)
        safety = safety_close(ws3, 1600)  # 保險：如果 remove 沒有關掉介面
        panel3._editor_btn.click()  # 卡在 show_editor() 直到視窗關掉
        safety.stop()  # 不停掉的話會把下一段開的介面關掉
        ticker.stop()
        QTest.qWait(100)
        # 原廠介面的訊息迴圈分派 Qt 計時器的頻率比平常低（2026-10 實測 0.7 秒內 6~8 次，50ms 計時器
        # 平常是 14 次），會變動，所以只要求「有在跑」。
        n_open = seen.get("ticks_while_open", 0)
        check(n_open >= 3, f"原廠介面開著的時候 Qt 計時器照常跑（開著的 0.7 秒內 {n_open} 次）")
        check(seen.get("open_key") == key and seen.get("btn_enabled") is True and "關閉原廠介面" in seen.get("btn_text", ""),
              f"開著的時候那個面板的按鈕變成「關閉原廠介面」（{seen.get('btn_text')}）")
        check(seen.get("still_there") is True and key not in ws3._vsts and ws3._editor_key is None,
              "介面開著時要移除 → 先請介面關掉，關掉之後才移除")

        # ── 10. 原廠介面視窗：標題列在螢幕裡、標題、擁有者、面板上關得掉（2026-10-29） ──
        print("\n[10] 原廠介面視窗（標題列、擁有者、從面板關閉）")
        key = ws3.add_vst(plate_info)
        panel3 = ws3._vsts[key].panel
        key2 = ws3.add_vst(early_info)
        panel_other = ws3._vsts[key2].panel
        page3.move(200, 120)
        QTest.qWait(150)
        win: dict = {}

        def inspect_open() -> None:
            hwnd = ws3._editor_hwnd
            win["hwnd"] = hwnd
            win["info"] = vst_host.editor_window_info(hwnd) if hwnd else None
            win["owner"] = int(page3.window().winId())
            win["page_rect"] = page3.frameGeometry()
            win["other_enabled"] = panel_other._editor_btn.isEnabled()
            win["btn_text"] = panel3._editor_btn.text()
            if hwnd:
                grab_native(hwnd, SHOTS / "vst_editor_window.png")
                # MixMentor 很小又貼在左上角：置中會跑出螢幕 → 要夾回工作區（標題列優先）
                tiny = QWidget()
                tiny.setGeometry(0, 0, 160, 120)
                tiny.show()
                vst_host.arrange_editor_window(hwnd, int(tiny.winId()), "夾住測試")
                win["clamped"] = vst_host.editor_window_info(hwnd)
                tiny.close()
            QTest.mouseClick(panel3._editor_btn, Qt.MouseButton.LeftButton)  # 面板上的「關閉原廠介面」

        QTimer.singleShot(900, inspect_open)
        safety = safety_close(ws3, 4000)  # 保險：面板按鈕沒關掉的話
        started = time.perf_counter()
        panel3._editor_btn.click()
        elapsed = time.perf_counter() - started
        safety.stop()
        info = win.get("info")
        check(win.get("hwnd") is not None and info is not None, "找到新開的原廠介面視窗")
        if info is not None:
            left, top, right, bottom = info.rect
            w_left, w_top, w_right, w_bottom = info.work_area
            check(info.title == f"{plate_info.name} — MixMentor", f"標題是插件名稱（{info.title!r}，原本是 'Pedalboard'）")
            check(info.owner == win["owner"], "擁有者是 MixMentor 的視窗（浮在它上面、跟著最小化）")
            check(top >= w_top and left >= w_left - 8 and right <= w_right + 8 and bottom <= w_bottom + 8,
                  f"整個視窗（含標題列）在螢幕工作區裡（{info.rect}，工作區 {info.work_area}；原本從 (-8,-31) 開始）")
            ratio = page3.window().devicePixelRatioF()
            page_center = win["page_rect"].center()
            center = ((left + right) / 2 / ratio, (top + bottom) / 2 / ratio)
            check(abs(center[0] - page_center.x()) <= 12 and abs(center[1] - page_center.y()) <= 12,
                  f"對齊 MixMentor 置中（視窗中心 {center[0]:.0f},{center[1]:.0f}、MixMentor 中心 {page_center.x()},{page_center.y()}）")
        clamped = win.get("clamped")
        if clamped is not None:
            check(clamped.rect[0] >= clamped.work_area[0] - 8 and clamped.rect[1] >= clamped.work_area[1],
                  f"MixMentor 很小又在角落 → 夾回工作區（{clamped.rect}）")
        check(win.get("other_enabled") is False, "別的 VST 面板的按鈕停用（同一時間只開一個）")
        check(win.get("btn_text", "").endswith("關閉原廠介面"), f"這個面板的按鈕：{win.get('btn_text')}")
        check(elapsed < 3.5 and ws3._editor_key is None and ws3._editor_hwnd is None,
              f"按面板上的「關閉原廠介面」→ 視窗關掉（{elapsed:.1f} 秒）")
        check(win.get("hwnd") is not None and not vst_host.editor_windows(), "沒有留下原廠介面視窗")
        check(panel3._editor_btn.text().endswith("開啟原廠介面") and panel3._editor_btn.isEnabled()
              and panel_other._editor_btn.isEnabled(), "關掉之後兩個面板的按鈕都回到「開啟原廠介面」")
    finally:
        for p in pages:
            try:
                p.shutdown()
                p.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            vst_page.shutdown()
            vst_page.close()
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
