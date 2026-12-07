"""新手引導第 3 階段（2026-11-17）：引導教學模式的常駐提示氣泡＋「混音教學」頁＋首頁標籤（真實主視窗）。
在專案根目錄執行：
    python tools/onboarding_hints_test.py     (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

A. 內容：提示表、主題表沒問題；11 個主題照規格的順序；七個效果器都有提示和主題；首頁四個標籤對到對的主題
B. 常駐提示（真實視窗、真的點側邊欄的「引導教學模式」）：
   關著不畫、勾了才畫、取消就收起來；Step1／載入後／Step2／七個效果器面板／AI 對話視窗各畫哪些；
   氣泡都在頁面裡、不互相重疊、不蓋到任何按鈕／推桿、氣泡以外不擋滑鼠；捲動會跟著移；
   點一下氣泡＝暫時關掉那個提示（換頁還是關著、取消再勾選引導教學模式就回來、不存設定、螢幕上沒有殘影）；
   AI「帶我去調」的框出現時氣泡讓開（被框住的那個提示不畫）；新手導覽進行中不畫；
   刪減EQ 原本的建議範圍色塊照樣跟著開關；混音參數、專案檔、設定都不受影響
C. 首頁四個標籤 → 「混音教學」對應主題；卡片右上角的箭頭 → 「混音教學」
D. 「混音教學」頁：11 個主題切換、「前往」按鈕（還沒進混音工作區時停用＋說明、進去之後真的打開效果器／AI 助理）、
   「開始新手導覽」、看過導覽了沒、引導教學模式的狀態；切主題不影響混音；三種視窗大小沒有橫向捲軸、文字沒被切
E. 字體 +4（App 預設「特大」，子行程）：三種視窗大小、每個畫面的氣泡都在頁面裡、不重疊、不蓋到控制
用暫存 ini（不碰使用者的設定、金鑰）、暫存專案資料夾；截圖存到 %TEMP%\\mixmentor_onboarding_hints。
"""
import json
import os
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
SHOTS = Path(tempfile.gettempdir()) / "mixmentor_onboarding_hints"
SHOTS.mkdir(exist_ok=True)
TMP = Path(tempfile.mkdtemp(prefix="mixmentor_onboarding_hints_"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ.pop("OPENROUTER_API_KEY", None)
OFFSET = int(sys.argv[sys.argv.index("--offset") + 1]) if "--offset" in sys.argv else 0

import PySide6.QtCore as QtCore  # noqa: E402

_RealSettings = QtCore.QSettings
_INI = str(TMP / "settings.ini")


class _IsolatedSettings(_RealSettings):
    def __init__(self, *args, **kwargs):
        if args[:2] == ("MixMentor", "MixMentor"):
            super().__init__(_INI, _RealSettings.Format.IniFormat)
        else:
            super().__init__(*args, **kwargs)


QtCore.QSettings = _IsolatedSettings

from PySide6.QtCore import QEventLoop, QPoint, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton, QScrollArea  # noqa: E402

from ui import theme  # noqa: E402

theme.set_font_offset(OFFSET)  # 一定要在 import 畫面之前（氣泡、面板的尺寸常數跟著字級）

_fails: list[str] = []
EFFECT_KEYS = ("eq", "compressor", "deesser", "modify_eq", "la2a", "reverb", "saturation")


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def wait_ms(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def wait_until(cond, timeout_ms: int = 30000) -> bool:
    waited = 0
    while waited < timeout_ms and not cond():
        wait_ms(50)
        waited += 50
    return bool(cond())


def make_app() -> QApplication:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    font = QFont(theme.FONT_FAMILY)
    font.setPixelSize(theme.fs(14))
    app.setFont(font)
    return app


def screen_matches_render(win, rect, tolerance: int = 40) -> bool:
    """螢幕上實際顯示的（抓視窗本身，不抓桌面）跟現在重畫一次的一樣：沒有該消失卻留在螢幕上的殘影。"""
    shown = win.screen().grabWindow(win.winId(), rect.x(), rect.y(), rect.width(), rect.height()).toImage()
    fresh = win.grab(rect).toImage()
    if shown.size() != fresh.size():
        fresh = fresh.scaled(shown.size())
    diff = total = 0
    for y in range(0, shown.height(), 2):
        for x in range(0, shown.width(), 2):
            a, b = shown.pixelColor(x, y), fresh.pixelColor(x, y)
            total += 1
            if max(abs(a.red() - b.red()), abs(a.green() - b.green()), abs(a.blue() - b.blue())) > tolerance:
                diff += 1
    return total > 0 and diff / total < 0.02


def mouse_problems(win, layer, bubbles) -> list[str]:
    """圖層只在氣泡上收滑鼠（點一下關掉），氣泡以外（尤其是按鈕）滑鼠照樣穿過去；沒有氣泡時整層不收。"""
    from PySide6.QtGui import QRegion
    from ui.tutorial_hints import bubble_region
    transparent = layer.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    if not bubbles:
        return [] if transparent or not layer.isVisible() else ["沒有氣泡時圖層會擋滑鼠"]
    problems = []
    region = QRegion()
    for b in bubbles:
        region = region.united(bubble_region(b))
    if transparent or layer.mask() != region:
        problems.append("圖層的遮罩不是剛好包住氣泡")
    for b in bubbles:
        if win.childAt(b.box.center()) is not layer:
            problems.append(f"{b.hint_id} 點不到（不能點一下關掉）")
    from ui.tutorial_overlay import visible_rect
    page = win.page(win.current_page())
    for btn in page.findChildren(QPushButton):
        rect = visible_rect(btn, win)  # 看得到的部分（捲出去的不算）
        if rect is not None and win.childAt(rect.center()) is layer:
            problems.append(f"按鈕「{btn.text()[:6]}」被氣泡圖層擋住")
    return problems


def bubble_problems(win) -> list[str]:
    """畫著的氣泡：在頁面裡、不互相重疊、不蓋到控制／AI 對話視窗／「帶我去調」、不蓋到其他提示指著的東西、
    只在氣泡上收滑鼠。"""
    from ui.tutorial_content import HINT_INSIDE, HINTS
    hints = win.hints()
    layer = hints.layer()
    bubbles = hints.bubbles()
    problems = []
    if bubbles and layer.geometry() != win.rect():
        problems.append("圖層沒有蓋滿主視窗")
    problems += mouse_problems(win, layer, bubbles)
    bounds = hints._bounds()
    controls = hints._controls()
    occluders = hints._occluders()
    by_id = {h.id: h for h in HINTS}
    solid = [(b.hint_id, b.ring) for b in bubbles if HINT_INSIDE not in by_id[b.hint_id].sides]
    for i, b in enumerate(bubbles):
        if not bounds.contains(b.box) or not win.rect().contains(b.box):
            problems.append(f"{b.hint_id} 超出頁面 {b.box.getRect()}")
        for other in bubbles[i + 1:]:
            if b.box.intersects(other.box):
                problems.append(f"{b.hint_id} 跟 {other.hint_id} 重疊")
        for c in controls:
            if b.box.intersects(c):
                problems.append(f"{b.hint_id} 蓋到控制 {c.getRect()}")
                break
        for o in occluders:
            if b.box.intersects(o):
                problems.append(f"{b.hint_id} 蓋到 AI 對話視窗／帶我去調 {o.getRect()}")
        for hid, ring in solid:
            if b.box.intersects(ring):
                problems.append(f"{b.hint_id} 蓋到 {hid} 指著的東西")
    return problems


def open_window(size=(1440, 900)):
    from ui import project_store
    from ui.main_window import MainWindow
    project_store.PROJECTS_DIR = TMP / "projects"
    project_store.PROJECTS_DIR.mkdir(exist_ok=True)
    settings = QtCore.QSettings("MixMentor", "MixMentor")
    settings.setValue("master_volume", 0)
    settings.setValue("guided_tutorial", False)
    settings.setValue("onboarding_completed_version", 1)
    settings.sync()
    from ui.tutorial import tutorial_mode
    tutorial_mode().set_enabled(False, persist=False)
    win = MainWindow()
    win.resize(*size)
    win.show()
    QTest.qWaitForWindowExposed(win)
    wait_ms(300)
    return win, settings


def settle(win, ms: int = 350) -> None:
    wait_ms(ms)
    win.hints().refresh()


# ── E. 字體 +4（子行程） ──────────────────────────────

def run_font_scale() -> None:
    make_app()
    from ui.tutorial import tutorial_mode
    win, _settings = open_window((1280, 720))
    mix = win.page("mix")
    tutorial_mode().set_enabled(True, persist=False)
    win.go_to("mix")
    sizes = ((1060, 768), (1280, 720), (1440, 900))
    shown_total: dict[str, int] = {}

    def survey(label: str) -> None:
        for w, h in sizes:
            win.resize(w, h)
            settle(win, 300)
            ids = win.hints().shown_ids()
            for i in ids:
                shown_total[i] = shown_total.get(i, 0) + 1
            problems = bubble_problems(win)
            check(not problems, f"+{OFFSET} {w}×{h} {label}：{len(ids)} 個氣泡都在頁面裡、不重疊、不蓋到控制 "
                                f"{problems[:3] if problems else ''}")
            win.grab().save(str(SHOTS / f"f{OFFSET}_{w}x{h}_{label}.png"))

    survey("step1")
    QTest.mouseClick(mix._example_button, Qt.MouseButton.LeftButton)
    wait_until(mix.is_audio_ready)
    survey("step1_loaded")
    QTest.mouseClick(mix._start_button, Qt.MouseButton.LeftButton)
    wait_until(lambda: mix.current_step() == 1)
    survey("step2")
    for key in EFFECT_KEYS:
        mix.open_effect(key)
        survey(f"panel_{key}")
    mix._stage_tabs._panel_btns["saturation"].click()
    mix.show_ai_panel()
    survey("ai_panel")
    mix.hide_ai_panel()
    win.resize(1280, 720)  # 使用者的螢幕（混音頁 1060 寬）
    settle(win)
    must = ("import_instrumental", "import_vocal", "example", "loading_note", "stage_tabs", "timeline",
            "vocal_fader", "ai_button", "ai_results", "ai_cards") + tuple(f"effect_{k}" for k in EFFECT_KEYS)
    missing = [i for i in must if not shown_total.get(i)]
    check(not missing, f"+{OFFSET}：主要的提示至少在一種大小畫得出來 {missing}")
    mix.shutdown()
    win.hide()


# ── 主要測試 ─────────────────────────────────────────

def run() -> None:
    make_app()
    from ui import project_store
    from ui.pages.mix_workspace import _CURVE_MARGIN, _CURVE_MARGIN_PLAIN
    from ui.tutorial import SETTINGS_KEY as GUIDED_KEY
    from ui.tutorial import tutorial_mode
    from ui.tutorial_content import (
        GOTO_NEEDS_STEP2_NOTE, HINTS, HOME_TAG_TOPICS, TOPICS, TOUR_STATUS_DONE, TOUR_STATUS_TODO,
        TUTORIAL_MODE_OFF, TUTORIAL_MODE_ON, topic_by_id, validate_hints, validate_topics,
    )

    print("── A. 內容 ──")
    check(not validate_hints(HINTS), f"提示表沒問題（{len(HINTS)} 則）{validate_hints(HINTS)}")
    check(not validate_topics(TOPICS), f"主題表沒問題 {validate_topics(TOPICS)}")
    titles = [t.title for t in TOPICS]
    want = ["混音入門", "刪減EQ", "1176", "去齒音", "修飾EQ", "LA-2A", "Reverb", "飽和", "AI", "儲存", "VST"]
    check(len(TOPICS) == 11 and all(w in t for w, t in zip(want, titles)), f"11 個主題、照規格的順序 {titles}")
    check(all(t.purpose and t.explain and t.cautions for t in TOPICS), "每個主題都有用途、白話說明、注意事項")
    hint_ids = {h.id for h in HINTS}
    check(all(f"effect_{k}" in hint_ids for k in EFFECT_KEYS), "七個效果器都有常駐提示")
    effect_hints = [h for h in HINTS if h.id.startswith("effect_")]
    check(all(all(lab in h.text for lab in ("做什麼：", "什麼時候用：", "注意：")) for h in effect_hints),
          "效果器提示都有：做什麼／什麼時候用／注意")
    goto_effects = {t.goto[1] for t in TOPICS if t.goto and t.goto[0] == "effect"}
    check(goto_effects == set(EFFECT_KEYS), f"七個效果器的主題都能打開那個效果器 {sorted(goto_effects)}")
    ai_text = " ".join(h.text for h in HINTS if h.ai)
    check(all(s in ai_text for s in ("聽不到聲音", "不會自動改參數", "帶我去調", "✓ 剛好")),
          "AI 提示：分析標籤的意思、建議卡片、帶我去調、聽不到聲音、不會自動改參數")
    check([t for _l, t in HOME_TAG_TOPICS] == ["surgical_eq", "compressor_1176", "reverb", "deesser"]
          and [l for l, _t in HOME_TAG_TOPICS] == ["EQ 是什麼？", "Compressor 教學", "Reverb 入門", "De-esser 技巧"],
          "首頁四個標籤 → 刪減EQ／1176／Reverb／去齒音")

    win, settings = open_window()
    mix = win.page("mix")
    hints = win.hints()
    layer = hints.layer()
    checkbox = win.sidebar._guided_tutorial_checkbox
    keys_before = set(settings.allKeys())

    print("── B. 常駐提示 ──")
    win.go_to("mix")
    settle(win)
    check(not checkbox.isChecked() and not layer.isVisible() and hints.bubbles() == [],
          "引導教學模式關著：圖層不顯示、沒有氣泡")
    QTest.mouseClick(checkbox, Qt.MouseButton.LeftButton, pos=QPoint(8, checkbox.height() // 2))
    settle(win)
    ids = hints.shown_ids()
    check(tutorial_mode().is_enabled() and layer.isVisible()
          and set(ids) == {"import_instrumental", "import_vocal", "example", "loading_note"},
          f"真的勾側邊欄的「引導教學模式」：Step1 的四個提示 {ids}")
    check(settings.value(GUIDED_KEY, type=bool) is True, "勾選照舊存在 guided_tutorial（下次開 App 還原）")
    check(not bubble_problems(win), f"Step1：氣泡在頁面裡、不重疊、不蓋到按鈕、按鈕照樣點得到 {bubble_problems(win)}")
    box = {b.hint_id: b for b in hints.bubbles()}
    for slot in ("instrumental", "vocal"):
        card = win.tutorial_target(f"mix.import_{slot}")
        b = box[f"import_{slot}"].box
        check(QtCore.QRect(card.mapTo(win, QPoint(0, 0)), card.size()).contains(b), f"匯入{slot}的提示疊在那張卡片的下面")
    win.grab().save(str(SHOTS / "b1_step1.png"))

    # 2026-11-19 使用者要求：點一下氣泡＝暫時關掉那個提示，直到下次重新開啟引導教學模式
    vocal_box = box["import_vocal"].box
    check(win.childAt(vocal_box.center()) is layer and layer.cursor().shape() == Qt.CursorShape.PointingHandCursor
          and "點一下" in layer.toolTip(), "氣泡點得到（手指游標、提示「點一下先關掉」）；氣泡以外照樣穿過去")
    beside = vocal_box.adjusted(-30, 0, 0, 0).topLeft() + QPoint(10, vocal_box.height() // 2)  # 氣泡左邊一點（卡片上）
    check(win.childAt(beside) is not layer, "氣泡旁邊（卡片上）不會被圖層擋住")
    QTest.mouseClick(layer, Qt.MouseButton.LeftButton, pos=vocal_box.center())  # 真的點氣泡
    settle(win)
    ids = hints.shown_ids()
    check("import_vocal" not in ids and hints.dismissed() == {"import_vocal"}
          and {"import_instrumental", "example", "loading_note"} <= set(ids) and not bubble_problems(win),
          f"點「匯入人聲」的氣泡：只有它收起來，其他照舊 {ids}")
    check(not mix.is_audio_ready() and mix._audio["vocal"] is None, "點氣泡不會點到下面的卡片（沒有開檔案、沒有載入）")
    wait_ms(120)
    check(screen_matches_render(win, vocal_box), "螢幕上那個氣泡真的消失了（沒有殘影）")
    QTest.mouseClick(layer, Qt.MouseButton.LeftButton, pos=box["example"].box.center())
    settle(win)
    check("example" not in hints.shown_ids() and hints.dismissed() == {"import_vocal", "example"}, "再點「使用範例」的氣泡：也收起來")
    win.go_to("home")
    win.go_to("mix")
    settle(win)
    check(not {"import_vocal", "example"} & set(hints.shown_ids()), "換頁再回來：點掉的提示還是不畫")
    QTest.mouseClick(checkbox, Qt.MouseButton.LeftButton, pos=QPoint(8, checkbox.height() // 2))  # 取消勾選
    settle(win)
    check(hints.bubbles() == [] and layer.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents),
          "取消勾選：氣泡收起來、圖層完全不收滑鼠")
    QTest.mouseClick(checkbox, Qt.MouseButton.LeftButton, pos=QPoint(8, checkbox.height() // 2))  # 再勾回來
    settle(win)
    check(hints.dismissed() == set() and {"import_instrumental", "import_vocal", "example", "loading_note"} == set(hints.shown_ids()),
          "再勾回來（重新開啟引導教學模式）：點掉的提示全部回來")
    check(not any("hint" in k or "dismiss" in k for k in settings.allKeys()), "點掉的提示只記在記憶體，沒有寫進設定")

    QTest.mouseClick(mix._example_button, Qt.MouseButton.LeftButton)
    check(wait_until(mix.is_audio_ready), "真的點「選擇範例」載入兩軌")
    settle(win)
    check(hints.shown_ids() == ["loading_note"], f"載入之後：匯入／範例的提示收起來，只剩載入注意 {hints.shown_ids()}")
    QTest.mouseClick(mix._start_button, Qt.MouseButton.LeftButton)
    check(wait_until(lambda: mix.current_step() == 1), "按「開始混音」進到 Step2")
    settle(win)
    ws = mix._workspace
    state0 = json.dumps(ws.get_state(), sort_keys=True, default=str)
    ids = hints.shown_ids()
    check({"stage_tabs", "timeline", "vocal_fader", "transport", "summary", "ai_button"} <= set(ids),
          f"Step2：效果器分頁、時間位置、音量推桿、音軌與播放、混音摘要、AI 助理 {ids}")
    check(not bubble_problems(win), f"Step2：氣泡沒有問題 {bubble_problems(win)}")
    fader = {b.hint_id: b for b in hints.bubbles()}["vocal_fader"]
    slider = win.tutorial_target("mix.vocal_fader")
    check(fader.side == "right" and fader.ring == QtCore.QRect(slider.mapTo(win, QPoint(0, 0)), slider.size()),
          "音量推桿的提示在人聲推桿右邊、指著推桿")
    win.grab().save(str(SHOTS / "b2_step2.png"))

    curve = ws._eq_panel._curve
    check(curve._margin() == _CURVE_MARGIN, "刪減EQ 曲線：教學模式開著，上面留位置給建議範圍的文字")
    for key in EFFECT_KEYS:
        btn = mix._stage_tabs._panel_btns[key]
        QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
        settle(win, 400)
        panel = win.tutorial_target(f"mix.panel_{key}")
        placed = {b.hint_id: b for b in hints.bubbles()}
        b = placed.get(f"effect_{key}")
        panel_rect = QtCore.QRect(panel.mapTo(win, QPoint(0, 0)), panel.size())
        check(panel.isVisible() and b is not None and not b.box.intersects(panel_rect) and not bubble_problems(win),
              f"真的點「{btn.text()}」分頁：面板旁邊有說明（不蓋到面板） {bubble_problems(win)[:2]}")
        if key == "eq":
            eq_on = curve.grab().toImage()
            win.grab().save(str(SHOTS / "b3_panel_eq.png"))
    QTest.mouseClick(mix._stage_tabs._panel_btns["saturation"], Qt.MouseButton.LeftButton)  # 收起來
    settle(win)
    check(not any(i.startswith("effect_") for i in hints.shown_ids()), "面板收起來：效果器的說明也收起來")

    # 捲動：氣泡跟著目標走
    QTest.mouseClick(mix._stage_tabs._panel_btns["la2a"], Qt.MouseButton.LeftButton)
    settle(win)
    scroll = mix.findChild(QScrollArea, "mixScroll")
    bar = scroll.verticalScrollBar()
    win.resize(1440, 760)
    settle(win)
    before = {b.hint_id: b.box for b in hints.bubbles()}
    bar.setValue(min(bar.maximum(), bar.value() + 60))
    wait_ms(400)
    after = {b.hint_id: b.box for b in hints.bubbles()}
    moved = [i for i in before if i in after and after[i].top() < before[i].top()]
    check(bar.maximum() > 0 and moved and not bubble_problems(win),
          f"捲動頁面：氣泡跟著往上移 {moved}（150ms 內重新定位）")
    bar.setValue(0)
    win.resize(1440, 900)
    QTest.mouseClick(mix._stage_tabs._panel_btns["la2a"], Qt.MouseButton.LeftButton)
    settle(win)

    # AI 對話視窗開著：只畫 AI 的提示、不蓋到對話視窗
    mix.show_ai_panel()
    settle(win)
    check(set(hints.shown_ids()) == {"ai_results", "ai_cards"} and not bubble_problems(win),
          f"AI 對話視窗開著：只有 AI 的兩個提示、不蓋到對話視窗 {hints.shown_ids()}")
    check(all(b.side == "left" for b in hints.bubbles()), "AI 的提示在對話視窗左邊")
    win.grab().save(str(SHOTS / "b4_ai_panel.png"))
    mix.hide_ai_panel()
    settle(win)
    check("ai_button" in hints.shown_ids(), "收起對話視窗：AI 按鈕的提示回來")

    # AI「帶我去調」的框：氣泡讓開、被框住的那個提示不畫
    check(mix.guide_to("mixer", "vocal_volume_db", "人聲音量：建議 -2 dB"), "AI「帶我去調」（框住人聲推桿）")
    settle(win, 450)
    guide = mix._guide
    ids = hints.shown_ids()
    check(guide is not None and guide.isVisible() and "vocal_fader" not in ids and not bubble_problems(win),
          f"帶我去調的框出現：推桿的提示讓開、其他氣泡不蓋到框和提示 {ids}")
    win.grab().save(str(SHOTS / "b5_guide.png"))
    mix._stop_guide()
    settle(win)
    check("vocal_fader" in hints.shown_ids(), "框消失：推桿的提示回來")

    # 新手導覽進行中不畫
    win.start_onboarding()
    settle(win)
    check(win.onboarding().is_running() and hints.bubbles() == [], "新手導覽進行中：不畫常駐提示")
    win.onboarding().controller.abort()
    settle(win)
    check(not win.onboarding().is_running() and hints.bubbles(), "導覽結束：常駐提示回來")

    # 取消勾選
    QTest.mouseClick(checkbox, Qt.MouseButton.LeftButton, pos=QPoint(8, checkbox.height() // 2))
    settle(win)
    check(not tutorial_mode().is_enabled() and not layer.isVisible() and hints.bubbles() == []
          and not hints._timer.isActive(), "取消勾選：圖層收起來、沒有氣泡、計時器停了")
    check(curve._margin() == _CURVE_MARGIN_PLAIN, "刪減EQ 曲線：建議範圍跟著收起來")
    QTest.mouseClick(mix._stage_tabs._panel_btns["eq"], Qt.MouseButton.LeftButton)
    settle(win)
    check(curve.grab().toImage() != eq_on, "刪減EQ 曲線開／關教學模式畫得不一樣（色塊和文字照舊）")
    QTest.mouseClick(mix._stage_tabs._panel_btns["eq"], Qt.MouseButton.LeftButton)
    check(json.dumps(ws.get_state(), sort_keys=True, default=str) == state0, "上面這些都沒有改到任何混音參數")

    print("── C. 首頁 ──")
    home = win.page("home")
    for label, topic_id in HOME_TAG_TOPICS:
        win.go_to("home")
        wait_ms(100)
        btn = home.tag_buttons[topic_id]
        QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
        wait_ms(100)
        check(btn.text() == label and win.current_page() == "tutorial"
              and win.page("tutorial").current_topic() == topic_id, f"首頁「{label}」→ 混音教學「{topic_by_id(topic_id).title}」")
    win.go_to("home")
    wait_ms(100)
    chevrons = [b for b in home.findChildren(QPushButton) if b.text() == "›"]
    went = []
    for b in chevrons:
        win.go_to("home")
        QTest.mouseClick(b, Qt.MouseButton.LeftButton)
        went.append(win.current_page())
    check("tutorial" in went, f"首頁「混音教學」卡片右上角的箭頭 → 混音教學 {went}")

    print("── D. 混音教學頁 ──")
    page = win.page("tutorial")
    win.go_to("tutorial")
    wait_ms(100)
    check(type(page).__name__ == "TutorialPage", "「混音教學」不再是空白頁")
    order = list(page.topic_buttons)
    check(order == [t.id for t in TOPICS], "左邊 11 個主題，照順序")
    for topic in TOPICS:
        QTest.mouseClick(page.topic_buttons[topic.id], Qt.MouseButton.LeftButton)
        ok = (page.current_topic() == topic.id and page.topic_title.text() == topic.title
              and topic.purpose in page.topic_purpose.text() and page.topic_buttons[topic.id].isChecked())
        texts = " ".join(lab.text() for lab in page.findChildren(type(page.topic_title)))
        ok = ok and all(c in texts for c in topic.cautions) and all(p in texts for p in topic.explain.split("\n"))
        check(ok, f"點「{topic.title}」：名稱、用途、白話說明、注意事項")
    check(json.dumps(ws.get_state(), sort_keys=True, default=str) == state0, "切主題不影響混音")

    # 「前往」：在混音工作區 → 打開效果器
    page.show_topic("la2a")
    check(page.goto_button.isEnabled() and not page.goto_note.isVisible(), "已經在混音工作區：「打開 LA-2A」可以按")
    QTest.mouseClick(page.goto_button, Qt.MouseButton.LeftButton)
    wait_ms(300)
    check(win.current_page() == "mix" and ws._la2a_panel.isVisible() and mix._stage_tabs._panel_btns["la2a"].isChecked(),
          "按「打開 LA-2A ›」：到混音頁、LA-2A 面板打開")
    check(json.dumps(ws.get_state(), sort_keys=True, default=str) == state0, "打開效果器沒有改任何參數")
    win.go_to("tutorial")
    page.show_topic("ai")
    QTest.mouseClick(page.goto_button, Qt.MouseButton.LeftButton)
    wait_ms(200)
    check(win.current_page() == "mix" and mix._ai_panel.isVisible(), "按「打開 AI 助理 ›」：到混音頁、AI 助理打開")
    mix.hide_ai_panel()
    win.go_to("tutorial")
    page.show_topic("vst")
    wait_ms(100)
    check(page.goto_button.isEnabled() and win.tutorial_goto_unavailable("page", "vst") == "",
          "「前往偵測VST插件」可以按（不真的去，免得開始掃描）")
    check(page.goto_button.width() <= page.goto_button.sizeHint().width() + 4, "「前往」按鈕維持自己的寬度（不撐滿整排）")
    page.show_topic("save_export")
    QTest.mouseClick(page.goto_button, Qt.MouseButton.LeftButton)
    check(win.current_page() == "mix", "「前往開始混音 ›」→ 混音頁")

    # 還沒進混音工作區：效果器／AI 的「前往」停用＋說明
    mix._go_to_step(0)
    win.go_to("tutorial")
    page.show_topic("reverb")
    check(not page.goto_button.isEnabled() and page.goto_note.isVisible() and page.goto_note.text() == GOTO_NEEDS_STEP2_NOTE,
          "還在 Step1：「打開 Reverb」停用，說明要先進混音工作區")
    QTest.mouseClick(page.goto_button, Qt.MouseButton.LeftButton)
    check(win.current_page() == "tutorial", "停用的按鈕按了沒反應")
    page.show_topic("mix_basics")
    check(page.goto_button.isEnabled(), "「前往開始混音」不用條件")
    QTest.mouseClick(mix._start_button, Qt.MouseButton.LeftButton)
    wait_until(lambda: mix.current_step() == 1)

    # 導覽狀態、引導教學模式狀態
    win.go_to("home")
    win.go_to("tutorial")
    check(page.tour_status_label.text() == TOUR_STATUS_DONE, "看過導覽：顯示「已經看過了」")
    settings.remove("onboarding_completed_version")
    win.go_to("home")
    win.go_to("tutorial")
    check(page.tour_status_label.text() == TOUR_STATUS_TODO, "還沒看過：建議先看一次")
    check(page.mode_state_label.text() == TUTORIAL_MODE_OFF, "引導教學模式關著：顯示「未開啟」")
    tutorial_mode().set_enabled(True, persist=False)
    check(page.mode_state_label.text() == TUTORIAL_MODE_ON, "勾了之後（不用重新進頁面）：顯示「已開啟」")
    QTest.mouseClick(page.start_tour_button, Qt.MouseButton.LeftButton)
    wait_ms(200)
    tour = win.onboarding()
    check(tour.is_running() and tour.overlay.is_showing() and hints.bubbles() == [],
          "按「▶ 開始新手導覽」：導覽開始（常駐提示先收起來）")
    tour.controller.abort()
    tutorial_mode().set_enabled(False, persist=False)

    # 版面：三種大小沒有橫向捲軸、文字沒被切
    tscroll = page.findChild(QScrollArea, "tutorialScroll")
    for w, h in ((1060, 768), (1280, 720), (1440, 900)):
        win.resize(w, h)
        for topic_id in ("mix_basics", "ai", "vst"):
            page.show_topic(topic_id)
            wait_ms(120)
            content = tscroll.widget()
            cut = [lab.text()[:10] for lab in page.findChildren(type(page.topic_title))
                   if lab.isVisible() and lab.height() < lab.heightForWidth(lab.width()) - 1]
            check(content.minimumSizeHint().width() <= tscroll.viewport().width() and not cut,
                  f"{w}×{h}「{topic_by_id(topic_id).title}」：沒有橫向捲軸、文字沒被切 {cut}")
        win.grab().save(str(SHOTS / f"d_tutorial_{w}x{h}.png"))

    print("── 存檔、設定 ──")
    win.resize(1440, 900)
    win.go_to("mix")
    tutorial_mode().set_enabled(True, persist=False)
    QTest.mouseClick(mix._save_button, Qt.MouseButton.LeftButton)
    wait_ms(200)
    files = list((TMP / "projects").glob("*.json"))
    text = files[0].read_text(encoding="utf-8") if files else ""
    check(files and not any(word in text for word in ("tutorial", "hint", "onboarding", "guided")),
          "存專案：專案檔裡沒有任何教學狀態")
    added = set(settings.allKeys()) - keys_before
    check(not any("hint" in k for k in settings.allKeys()) and added <= {"last_page", "export_dir", "export_format"},
          f"設定只多了原本就有的 key，沒有新的教學 key {sorted(added)}")

    win.close()
    wait_ms(100)
    check(not hints._timer.isActive(), "關 App：提示的計時器停了")
    tutorial_mode().set_enabled(False, persist=False)


if __name__ == "__main__":
    if "--offset" in sys.argv:
        print(f"── E. 字體 +{OFFSET}（子行程） ──")
        run_font_scale()
    else:
        run()
        print("── E. 字體 +4（子行程） ──")
        proc = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--offset", "4"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        print("\n".join(line for line in proc.stdout.splitlines() if line.startswith("  [")))
        if proc.returncode != 0:
            _fails.append(f"字體 +4 子行程失敗（{proc.returncode}）")
            print(proc.stderr[-2000:])
    print(f"\n截圖：{SHOTS}")
    if _fails:
        print(f"\n{len(_fails)} 項失敗")
        sys.exit(1)
    print("\n全部通過")
