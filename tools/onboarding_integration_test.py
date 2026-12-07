"""新手引導第 4 階段（2026-11-17）：整合測試與品質檢查（真實主視窗）。在專案根目錄執行：
    python tools/onboarding_integration_test.py     (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

A. 視窗尺寸：1440×900／1280×720（使用者的螢幕）／1060×768，側邊欄展開／收合，字體 +0 與 +4（子行程）：
   - 新手導覽從頭走到尾（使用者自己點範例、「開始混音」、分頁、AI 按鈕）：每一步卡片都在視窗裡、內容沒被切、
     不壓到框、不造成水平捲軸；「音軌與播放」那步七個效果器面板一個一個打開＋頁面捲到各種位置（目標在畫面邊緣）
   - 引導教學模式的氣泡：Step1／Step2／七個面板／AI 對話視窗／捲到各種位置，都在頁面裡、不重疊、不蓋到控制
   - 「混音教學」頁、首頁沒有水平捲軸
B. 生命週期：切頁時卡片跟著更新；四種結束方式都把卡片／框收起來、計時器停掉；連續開始／重置導覽 20 次不會多出元件、
   不會多接訊號；AI「帶我去調」跟導覽同時出現互不干擾；關 App 後計時器停了、全域「引導教學模式」的訊號都解除了
C. 設定與資料：沒有呼叫 QSettings.clear()、只刪過導覽自己的兩個 key；金鑰、guided_tutorial、其他設定都沒變；
   專案檔裡沒有任何教學狀態
＋ 側邊欄收合（真的點箭頭）、引導教學模式核取方塊收合時藏起來、氣泡照樣跟著開關
用暫存 ini（不碰使用者的設定、金鑰）、暫存 APPDATA、暫存專案資料夾；截圖存到 %TEMP%\\mixmentor_onboarding_integration。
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
SHOTS = Path(tempfile.gettempdir()) / "mixmentor_onboarding_integration"
SHOTS.mkdir(exist_ok=True)
TMP = Path(tempfile.mkdtemp(prefix="mixmentor_onboarding_integration_"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ.pop("OPENROUTER_API_KEY", None)
OFFSET = int(sys.argv[sys.argv.index("--offset") + 1]) if "--offset" in sys.argv else 0

import PySide6.QtCore as QtCore  # noqa: E402

_RealSettings = QtCore.QSettings
_INI = str(TMP / "settings.ini")
CLEAR_CALLS: list[str] = []    # 有人呼叫 QSettings.clear() 就記下來（不能有）
REMOVED_KEYS: list[str] = []   # 被 remove() 的 key（只能是導覽自己的）


class _IsolatedSettings(_RealSettings):
    """App 的設定一律改開暫存 ini；順便記下 clear()／remove()。"""

    def __init__(self, *args, **kwargs):
        if args[:2] == ("MixMentor", "MixMentor"):
            super().__init__(_INI, _RealSettings.Format.IniFormat)
        else:
            super().__init__(*args, **kwargs)

    def clear(self):
        CLEAR_CALLS.append(self.fileName())
        super().clear()

    def remove(self, key):
        REMOVED_KEYS.append(key)
        super().remove(key)


QtCore.QSettings = _IsolatedSettings

from PySide6.QtCore import SIGNAL, QEvent, QEventLoop, QPoint, QRect, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QScrollArea  # noqa: E402

from ui import theme  # noqa: E402

theme.set_font_offset(OFFSET)  # 一定要在 import 畫面之前（卡片、氣泡、面板的尺寸常數跟著字級）

FAKE_KEY = "sk-or-v1-0123456789abcdef0123456789abcdef"  # 假的
EFFECT_KEYS = ("eq", "compressor", "deesser", "modify_eq", "la2a", "reverb", "saturation")
_fails: list[str] = []
_infos: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def info(msg: str) -> None:
    print(f"  [INFO] {msg}")
    _infos.append(msg)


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


def flush_deletes() -> None:
    wait_ms(30)
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    QApplication.processEvents()


def make_app() -> QApplication:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    font = QFont(theme.FONT_FAMILY)
    font.setPixelSize(theme.fs(14))
    app.setFont(font)
    return app


def seed_settings() -> "_IsolatedSettings":
    """模擬使用者自己的設定（假的金鑰），導覽還沒看過（第一次啟動）。"""
    settings = QtCore.QSettings("MixMentor", "MixMentor")
    for key, value in {
        "master_volume": 0,              # 播放不出聲
        "openrouter_api_key": FAKE_KEY,
        "guided_tutorial": False,
        "font_size_offset": OFFSET,
        "developer_mode": False,
        "buffer_size": "512",
        "export_format": "wav24",
        "vst/custom_folders": ["D:/Plugins/VST3"],
    }.items():
        settings.setValue(key, value)
    settings.sync()
    return settings


def open_window(size):
    from ui import project_store
    from ui.main_window import MainWindow
    project_store.PROJECTS_DIR = TMP / "projects"
    project_store.PROJECTS_DIR.mkdir(exist_ok=True)
    win = MainWindow()
    win.resize(*size)
    win.show()
    QTest.qWaitForWindowExposed(win)
    wait_ms(300)
    return win


def settle(win, ms: int = 300) -> None:
    wait_ms(ms)
    win.onboarding().overlay.reposition()
    win.hints().refresh()


# ── 量測 ──────────────────────────────────────────────

def page_hscroll(win) -> bool:
    """目前這一頁有沒有水平捲軸。"""
    page = win.page(win.current_page())
    for area in page.findChildren(QScrollArea):
        bar = area.horizontalScrollBar()
        if area.isVisible() and bar.isVisible() and bar.maximum() > 0:
            return True
    return False


def tutorial_widgets(win) -> list:
    overlay = win.onboarding().overlay
    return [overlay.card(), overlay._highlight, win.hints().layer(), win.onboarding().bubbles.layer()]


def tutorial_hscroll_problem(win, label: str) -> str:
    """水平捲軸是不是教學元件造成的：教學元件都不在版面裡（主視窗的直接子元件、不在 layout）；
    暫時藏起來量一次，有沒有捲軸要一樣。原本就有的捲軸（跟教學無關）記成 INFO。"""
    layout = win.layout()
    for w in tutorial_widgets(win):
        if w.parentWidget() is not win or layout.indexOf(w) != -1:
            return f"{type(w).__name__} 在版面裡"
    with_tutorial = page_hscroll(win)
    shown = [w for w in tutorial_widgets(win) if w.isVisible()]
    for w in shown:
        w.setVisible(False)
    QApplication.processEvents()
    without = page_hscroll(win)
    for w in shown:
        w.setVisible(True)
    win.onboarding().overlay.reposition()
    QApplication.processEvents()
    if with_tutorial != without:
        return "教學元件造成水平捲軸"
    if with_tutorial:
        note = f"+{OFFSET} {label}：「{win.current_page()}」頁本來就有水平捲軸（關掉教學也一樣，不是教學造成的）"
        if note not in _infos:
            info(note)
    return ""


def guide_rects(win) -> list[QRect]:
    mix = win.page("mix")
    guide = mix._guide
    if guide is None or win.current_page() != "mix":
        return []
    offset = mix.mapTo(win, QPoint(0, 0))
    ring = guide.ring_rect()
    rects = [ring.translated(offset)] if ring is not None else []
    callout = guide.callout_rect(ring) if ring is not None else None
    if callout is not None:
        rects.append(callout.translated(offset))
    return rects


def free_spot_exists(win) -> bool:
    """另外找一次（寬度每 8px 試一次、整個視窗掃過）：有沒有不壓到框、不蓋到「帶我去調」的位置。"""
    from PySide6.QtCore import QSize
    from ui.tutorial_overlay import CARD_WIDTH, EDGE_MARGIN, MIN_CARD_WIDTH, RING_PAD, find_box
    overlay = win.onboarding().overlay
    card = overlay.card()
    bounds = win.rect().adjusted(EDGE_MARGIN, EDGE_MARGIN, -EDGE_MARGIN, -EDGE_MARGIN)
    rings = [r.adjusted(-RING_PAD, -RING_PAD, RING_PAD, RING_PAD) for r in overlay.highlight_rects()]
    avoid = None
    for ring in rings:
        avoid = ring if avoid is None else avoid.united(ring)
    obstacles = rings + guide_rects(win) + win.onboarding().bubbles.boxes()
    floor = max(MIN_CARD_WIDTH, card.minimumSizeHint().width())
    for w in range(floor, max(floor, min(CARD_WIDTH, bounds.width())) + 1, 8):
        if find_box(QSize(w, card.height_for(w)), avoid, bounds, obstacles=obstacles) is not None:
            return True
    return False


UNAVOIDABLE: dict[str, list[str]] = {}  # 情境 → 放不下、只好壓到框的步驟（記成 INFO）


def card_problems(win, label: str, tag: str = "") -> list[str]:
    from ui.tutorial_overlay import RING_PAD, overlap_area
    from ui.widgets import WrapLabel
    overlay = win.onboarding().overlay
    card = overlay.card()
    problems = []
    if not overlay.is_showing():
        return ["卡片沒顯示"]
    box = card.geometry()
    if not win.rect().contains(box):
        problems.append(f"卡片超出視窗 {box.getRect()}")
    if card.width() < card.minimumSizeHint().width():
        problems.append(f"卡片比按鈕列窄、按鈕被擠扁（{card.width()} < {card.minimumSizeHint().width()}）")
    if card.height() < card.height_for(card.width()) - 1:
        problems.append(f"卡片內容被切（{card.height()} < {card.height_for(card.width())}）")
    cut = [lab.text()[:8] for lab in card.findChildren(WrapLabel)
           if lab.isVisible() and lab.height() < lab.heightForWidth(lab.width()) - 1]
    if cut:
        problems.append(f"卡片文字被切 {cut}")
    rings = [r.adjusted(-RING_PAD, -RING_PAD, RING_PAD, RING_PAD) for r in overlay.highlight_rects()]
    tour_bubbles = win.onboarding().bubbles.bubbles()
    for b in tour_bubbles:
        if not win.rect().contains(b.box) or b.box.intersects(b.ring):
            problems.append(f"導覽的提示氣泡超出視窗或蓋到目標 {b.box.getRect()}")
    covered = rings + guide_rects(win) + [b.box for b in tour_bubbles]
    if any(box.intersects(r) for r in covered):
        if free_spot_exists(win):
            problems.append(f"有空位，卡片卻壓到框／「帶我去調」 {box.getRect()}")
        else:
            UNAVOIDABLE.setdefault(label, []).append(f"{tag}（壓到 {overlap_area(box, covered)} px²）")
    hs = tutorial_hscroll_problem(win, label)
    if hs:
        problems.append(hs)
    return problems


def bubble_problems(win, label: str) -> list[str]:
    """畫著的氣泡：在頁面裡、不互相重疊、不蓋到控制／AI 對話視窗／「帶我去調」、氣泡點得到（點一下關掉）但
    控制照樣點得到、不造成水平捲軸。"""
    from ui.tutorial_content import HINT_INSIDE, HINTS
    hints = win.hints()
    layer = hints.layer()
    bubbles = hints.bubbles()
    problems = []
    if bubbles and layer.geometry() != win.rect():
        problems.append("圖層沒有蓋滿主視窗")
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
        if any(b.box.intersects(c) for c in controls):
            problems.append(f"{b.hint_id} 蓋到控制")
        if any(b.box.intersects(o) for o in occluders):
            problems.append(f"{b.hint_id} 蓋到 AI 對話視窗／帶我去調")
        for hid, ring in solid:
            if b.box.intersects(ring):
                problems.append(f"{b.hint_id} 蓋到 {hid} 指著的東西")
        if win.childAt(b.box.center()) is not layer:
            problems.append(f"{b.hint_id} 點不到（不能點一下關掉）")
    # 圖層只在氣泡上收滑鼠：這一頁看得到的每個控制都照樣點得到
    blocked = [c.getRect() for c in controls if win.childAt(c.center()) is layer]
    if blocked:
        problems.append(f"控制被氣泡圖層擋住 {blocked[:2]}")
    hs = tutorial_hscroll_problem(win, label)
    if hs:
        problems.append(hs)
    return problems


def mix_scroll(win) -> QScrollArea:
    return win.page("mix").findChild(QScrollArea, "mixScroll")


def scroll_positions(win, count: int = 4) -> list[int]:
    bar = mix_scroll(win).verticalScrollBar()
    if bar.maximum() <= 0:
        return [0]
    return sorted({round(bar.maximum() * i / (count - 1)) for i in range(count)})


def reset_mix_view(win) -> None:
    """收起 AI 對話視窗、「帶我去調」、所有面板，回到 Step1（音訊留著）、捲回最上面。"""
    mix = win.page("mix")
    mix._stop_guide()
    mix.hide_ai_panel()
    for btn in mix._stage_tabs._panel_btns.values():
        if btn.isChecked():
            btn.click()
    if mix.current_step() == 1:
        mix._go_to_step(0)
    mix_scroll(win).verticalScrollBar().setValue(0)


# ── A. 一種視窗大小：導覽從頭走到尾＋氣泡＋教學頁 ─────────

def walk_tour(win, label: str, shots: bool) -> None:
    from ui.tutorial_content import ONBOARDING_STEPS
    from ui.tutorial_overlay import visible_rect
    tour = win.onboarding()
    ctrl, overlay = tour.controller, tour.overlay
    card = overlay.card()
    mix = win.page("mix")
    reset_mix_view(win)
    win.go_to("home")
    check(win.start_onboarding() and overlay.is_showing(), f"{label}：開始新手導覽")
    seen, step_problems = [], {}

    def look(tag: str) -> None:
        settle(win)
        problems = card_problems(win, label, tag)
        if problems:
            step_problems[tag] = problems

    guard = 0
    while ctrl.is_running() and guard < 30:
        guard += 1
        step = ctrl.current_step()
        seen.append(step.id)
        look(step.id)
        if shots:
            win.grab().save(str(SHOTS / f"f{OFFSET}_{label}_{len(seen)}_{step.id}.png"))
        if step.id == "start_mixing":
            QTest.mouseClick(mix._start_button, Qt.MouseButton.LeftButton)  # 使用者自己按
            wait_until(lambda: ctrl.current_step() is not None and ctrl.current_step().id != "start_mixing", 15000)
            continue
        if step.id == "tracks":
            # 效果器面板一個一個打開（人聲軌變很高），頁面捲到最上／中間／最下：目標在畫面邊緣、被切掉一半
            for key in EFFECT_KEYS:
                mix.open_effect(key)
                settle(win, 350)
                for value in scroll_positions(win):
                    mix_scroll(win).verticalScrollBar().setValue(value)
                    look(f"tracks+{key}@{value}")
                if shots and key in ("eq", "la2a"):
                    win.grab().save(str(SHOTS / f"f{OFFSET}_{label}_tracks_{key}.png"))
            mix._stage_tabs._panel_btns["saturation"].click()  # 收起來
            mix_scroll(win).verticalScrollBar().setValue(0)
        elif step.id == "effects":
            QTest.mouseClick(mix._stage_tabs._panel_btns["eq"], Qt.MouseButton.LeftButton)  # 使用者自己點開
            look("effects+eq_open")
            QTest.mouseClick(mix._stage_tabs._panel_btns["eq"], Qt.MouseButton.LeftButton)
        elif step.id == "ai":
            QTest.mouseClick(mix._ai_button, Qt.MouseButton.LeftButton)
            look("ai+panel_open")
            if shots:
                win.grab().save(str(SHOTS / f"f{OFFSET}_{label}_ai_panel.png"))
            QTest.mouseClick(mix._ai_panel.close_button, Qt.MouseButton.LeftButton)
        elif step.id == "done":
            # 最後一步：側邊欄「引導教學模式」旁的提示氣泡（側邊欄收合時核取方塊藏起來＝不畫）
            toggle = win.sidebar._guided_tutorial_checkbox
            placed = tour.bubbles.bubbles()
            want_bubble = toggle.isVisible()
            if (len(placed) == 1) != want_bubble or (placed and placed[0].ring != visible_rect(toggle, win)):
                step_problems["done_bubble"] = [f"引導教學模式旁的氣泡不對 {[b.box.getRect() for b in placed]}"]
        QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)  # 最後一步是「先不用」
        wait_ms(150)
    if tour.bubbles.bubbles():
        step_problems["after_done"] = ["按完成之後導覽的提示氣泡還在"]
    want = [s.id for s in ONBOARDING_STEPS]
    check(seen == want and not ctrl.is_running() and not overlay.is_showing(),
          f"{label}：八步都走到、按「先不用」收起來 {seen if seen != want else ''}")
    check(not step_problems, f"{label}：每一步（含七個面板打開、捲到各種位置）卡片都在視窗裡、按鈕和文字沒被擠／切、"
                             f"有空位就不壓到框、不造成水平捲軸 {dict(list(step_problems.items())[:3])}")
    stuck = UNAVOIDABLE.get(label, [])
    if stuck:
        info(f"+{OFFSET} {label}：{len(stuck)} 個畫面整個視窗都放不下卡片（框佔滿了），只好壓到框（壓到最少的位置）："
             f"{'、'.join(stuck[:4])}{' …' if len(stuck) > 4 else ''}")


def survey_hints(win, label: str, shots: bool) -> None:
    from ui.tutorial import tutorial_mode
    mix = win.page("mix")
    hints = win.hints()
    tutorial_mode().set_enabled(True, persist=False)
    win.go_to("mix")
    problems: dict[str, list[str]] = {}
    shown: set[str] = set()

    def look(tag: str) -> None:
        settle(win, 250)
        shown.update(hints.shown_ids())
        p = bubble_problems(win, label)
        if p:
            problems[tag] = p

    reset_mix_view(win)
    look("step1")
    if shots:
        win.grab().save(str(SHOTS / f"f{OFFSET}_{label}_hints_step1.png"))
    QTest.mouseClick(mix._start_button, Qt.MouseButton.LeftButton)
    wait_until(lambda: mix.current_step() == 1)
    look("step2")
    for key in EFFECT_KEYS:
        mix.open_effect(key)
        settle(win, 300)
        for value in scroll_positions(win):
            mix_scroll(win).verticalScrollBar().setValue(value)
            look(f"{key}@{value}")
    mix._stage_tabs._panel_btns["saturation"].click()
    mix_scroll(win).verticalScrollBar().setValue(0)
    mix.show_ai_panel()
    look("ai_panel")
    if shots:
        win.grab().save(str(SHOTS / f"f{OFFSET}_{label}_hints_ai.png"))
    mix.hide_ai_panel()
    look("step2_again")
    check(not problems, f"{label}：氣泡（Step1／Step2／七個面板×捲動位置／AI 對話視窗）都在頁面裡、不重疊、"
                        f"不蓋到控制、不造成水平捲軸 {dict(list(problems.items())[:3])}")
    check(len(shown) >= 8, f"{label}：畫得出來的提示 {len(shown)} 種 {sorted(shown)}")
    tutorial_mode().set_enabled(False, persist=False)
    settle(win)
    check(hints.bubbles() == [] and not hints._timer.isActive(), f"{label}：關掉引導教學模式 → 氣泡收起來、計時器停了")


def survey_pages(win, label: str) -> None:
    """「混音教學」頁、首頁：沒有水平捲軸、文字沒被切。"""
    page = win.page("tutorial")
    win.go_to("tutorial")
    tscroll = page.findChild(QScrollArea, "tutorialScroll")
    bad = []
    for topic_id in ("mix_basics", "ai", "vst", "save_export"):
        page.show_topic(topic_id)
        wait_ms(80)
        cut = [lab.text()[:8] for lab in page.findChildren(type(page.topic_title))
               if lab.isVisible() and lab.height() < lab.heightForWidth(lab.width()) - 1]
        if tscroll.widget().minimumSizeHint().width() > tscroll.viewport().width() or cut:
            bad.append((topic_id, cut))
    check(not bad, f"{label}：「混音教學」頁沒有水平捲軸、文字沒被切 {bad}")
    win.go_to("home")
    wait_ms(120)
    home = win.page("home")
    clipped = [b.text() for b in home.tag_buttons.values() if b.isVisible() and b.width() < b.sizeHint().width() - 1]
    check(not tutorial_hscroll_problem(win, label) and not clipped, f"{label}：首頁四個教學標籤沒被切 {clipped}")


def run_sizes(win, scenarios, shots_for=()) -> None:
    from ui.sidebar import COLLAPSED_WIDTH, EXPANDED_WIDTH
    for (w, h), collapsed in scenarios:
        label = f"{w}x{h}{'_收合' if collapsed else ''}"
        print(f"── {label}（字體 +{OFFSET}） ──")
        win.sidebar.set_collapsed(collapsed, animate=False)
        win.resize(w, h)
        wait_ms(300)
        check(win.sidebar.width() == (COLLAPSED_WIDTH if collapsed else EXPANDED_WIDTH) and win.width() == w,
              f"{label}：視窗 {win.width()}×{win.height()}、側邊欄 {win.sidebar.width()}")
        shots = label in shots_for
        walk_tour(win, label, shots)
        survey_hints(win, label, shots)
        survey_pages(win, label)
    win.sidebar.set_collapsed(False, animate=False)


def load_example(win) -> None:
    mix = win.page("mix")
    win.go_to("mix")
    QTest.mouseClick(mix._example_button, Qt.MouseButton.LeftButton)  # 使用者自己選範例
    check(wait_until(mix.is_audio_ready, 30000), "真的點「選擇範例」載入兩軌")


# ── 子行程：字體 +4 ───────────────────────────────────

def run_font_scale() -> None:
    make_app()
    seed_settings()
    win = open_window((1280, 720))
    load_example(win)
    run_sizes(win, (((1280, 720), False), ((1060, 768), False), ((1060, 768), True), ((1440, 900), True)),
              shots_for=("1280x720", "1060x768_收合"))
    win.page("mix").shutdown()
    win.hide()


# ── 主要測試 ─────────────────────────────────────────

def run() -> None:
    make_app()
    from ui import project_store
    from ui.sidebar import COLLAPSED_WIDTH, EXPANDED_WIDTH
    from ui.tutorial import SETTINGS_KEY as GUIDED_KEY
    from ui.tutorial import tutorial_mode
    from ui.tutorial_content import (
        ONBOARDING_STEPS, OTHER_PAGE_NOTE, SETTINGS_AUTO_PROMPT_DISABLED, SETTINGS_COMPLETED_VERSION,
    )
    from ui.tutorial_hints import _HintLayer
    from ui.tutorial_overlay import _TourCard, _TourHighlight, visible_rect
    from ui.tutorial_tour import WelcomeDialog

    settings = seed_settings()
    before = {k: settings.value(k) for k in settings.allKeys()}
    mode = tutorial_mode()
    mode_signal = SIGNAL("changed(bool)")
    receivers_base = mode.receivers(mode_signal)

    win = open_window((1440, 900))
    tour = win.onboarding()
    ctrl, overlay = tour.controller, tour.overlay
    card = overlay.card()
    mix = win.page("mix")
    hints = win.hints()
    checkbox = win.sidebar._guided_tutorial_checkbox
    load_example(win)

    print("── 側邊欄收合（真的點箭頭） ──")
    sidebar = win.sidebar
    mode.set_enabled(True, persist=False)
    win.go_to("mix")
    settle(win)
    QTest.mouseClick(sidebar._collapse_btn, Qt.MouseButton.LeftButton)
    check(wait_until(lambda: sidebar.width() == COLLAPSED_WIDTH, 3000) and not checkbox.isVisible(),
          f"點「‹」：側邊欄收成 {sidebar.width()}px、引導教學模式核取方塊跟著藏起來")
    settle(win)
    check(mode.is_enabled() and hints.bubbles() and not bubble_problems(win, "收合中"),
          f"收合時引導教學模式照樣開著、氣泡跟著移到新位置 {bubble_problems(win, '收合中')[:2]}")
    QTest.mouseClick(sidebar._collapse_btn, Qt.MouseButton.LeftButton)
    check(wait_until(lambda: sidebar.width() == EXPANDED_WIDTH, 3000) and wait_until(checkbox.isVisible, 2000),
          f"點「›」：展開回 {sidebar.width()}px、核取方塊回來")
    mode.set_enabled(False, persist=False)

    print("\n══ A. 視窗尺寸（字體 +0） ══")
    run_sizes(win, (((1440, 900), False), ((1280, 720), False), ((1060, 768), False), ((1060, 768), True)),
              shots_for=("1440x900", "1060x768"))
    win.resize(1440, 900)
    wait_ms(300)

    print("\n══ B. 生命週期 ══")
    # 1. 切頁時卡片跟著更新
    reset_mix_view(win)
    QTest.mouseClick(mix._start_button, Qt.MouseButton.LeftButton)
    wait_until(lambda: mix.current_step() == 1)
    tracks_index = [s.id for s in ONBOARDING_STEPS].index("tracks")
    ctrl.start(tracks_index)
    settle(win)
    rects_mix = overlay.highlight_rects()
    QTest.mouseClick(sidebar._items["home"], Qt.MouseButton.LeftButton)  # 使用者自己切到首頁
    settle(win)
    note = OTHER_PAGE_NOTE.format(page="開始混音")
    check(win.current_page() == "home" and ctrl.current_step().id == "tracks" and overlay.highlight_rects() == []
          and note in card.body_label.text() and not card_problems(win, "切頁"),
          "導覽中切到首頁：留在同一步、框收起來、卡片說明「回到開始混音頁就看得到」、卡片還在視窗裡")
    QTest.mouseClick(sidebar._items["mix"], Qt.MouseButton.LeftButton)
    settle(win)
    check(overlay.highlight_rects() == rects_mix and note not in card.body_label.text(),
          "切回開始混音：框回到原本的位置、說明拿掉")
    QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
    settle(win)
    tab = win.tutorial_target("mix.tab_eq")
    check(ctrl.current_step().id == "effects" and overlay.highlight_rects() == [visible_rect(tab, win)],
          "下一步：框換到「刪減EQ」分頁")

    # 2. 四種結束方式：卡片／框收起來、計時器停掉
    def ended(how: str) -> None:
        flush_deletes()
        check(not ctrl.is_running() and not overlay.is_showing() and not overlay._highlight.isVisible()
              and overlay.highlight_rects() == [] and not overlay._timer.isActive()
              and not tour.bubbles.layer().isVisible() and not tour.bubbles._timer.isActive(),
              f"{how}：卡片、框、提示氣泡都收起來、計時器停了")

    QTest.mouseClick(card.close_button, Qt.MouseButton.LeftButton)
    ended("卡片的 ✕")
    win.start_onboarding()
    ctrl.start(len(ONBOARDING_STEPS) - 1)
    settle(win)
    QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
    ended("最後一步按「先不用」")
    win.start_onboarding()
    ctrl.start(len(ONBOARDING_STEPS) - 1)
    settle(win)
    QTest.mouseClick(card.action_buttons["start_practice"], Qt.MouseButton.LeftButton)
    ended("「開始混音實戰教學」")
    check(win.current_page() == "mix" and win.practice().is_running(),
          "（「開始混音實戰教學」接著開始混音實戰教學，2026-11-30 起）")
    win.go_to("mix")
    win.start_onboarding()
    check(not win.practice().is_running() and not win.practice().overlay.is_showing(),
          "開始新手導覽：實戰教學收起來（同一時間只有一個）")
    settle(win)
    check(tour.reset() and tour.welcome_dialog() is not None, "開發者視窗的「重置新手教學」（導覽進行中）：跳出歡迎提示")
    ended("重置新手教學")
    QTest.mouseClick(tour.welcome_dialog().later_button, Qt.MouseButton.LeftButton)
    flush_deletes()

    # 3. 連續開始／重置 20 次：不多出元件、不多接訊號
    def counts() -> dict:
        flush_deletes()
        return {
            "卡片": len(win.findChildren(_TourCard)), "框": len(win.findChildren(_TourHighlight)),
            "常駐提示圖層": len([w for w in win.findChildren(_HintLayer) if w.objectName() == "tutorialHintLayer"]),
            "導覽氣泡圖層": len([w for w in win.findChildren(_HintLayer) if w.objectName() == "tourBubbleLayer"]),
            "歡迎提示": len(win.findChildren(WelcomeDialog)),
            "卡片上的按鈕": len(card.findChildren(type(card.next_button))),
            "page_changed": win.receivers(SIGNAL("page_changed(QString)")),
            "audio_state_changed": mix.receivers(SIGNAL("audio_state_changed()")),
            "step_changed": mix.receivers(SIGNAL("step_changed(int)")),
            "引導教學模式": mode.receivers(mode_signal),
        }

    win.start_onboarding()
    ctrl.start(len(ONBOARDING_STEPS) - 1)  # 最後一步多一顆「開始混音實戰教學」
    settle(win)
    ctrl.abort()
    base = counts()
    for i in range(20):
        win.start_onboarding()
        QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
        win.start_onboarding()                  # 進行中再開始一次（重新開始）
        ctrl.start(len(ONBOARDING_STEPS) - 1)
        wait_ms(20)
        if i % 2:
            ctrl.abort()
        else:
            tour.reset()                        # 重置 → 歡迎提示 → 稍後再說
            tour.welcome_dialog().later_button.click()
        win.maybe_prompt_onboarding()           # 歡迎提示開著時再叫：不會多跳一個
        win.maybe_prompt_onboarding()
        dlg = tour.welcome_dialog()
        if dlg is not None:
            dlg.later_button.click()
    after = counts()
    check(after == base, f"連續開始／重新開始／重置導覽 20 次：元件和訊號的數量都沒變 {after if after != base else base}")
    # 2026-11-30 起混音實戰教學有自己的一套（卡片、框、氣泡圖層），所以是新手導覽＋實戰教學各一份
    check(base["卡片"] == base["框"] == base["導覽氣泡圖層"] == 2 and base["常駐提示圖層"] == 1 and base["歡迎提示"] == 0,
          "主視窗上新手導覽、實戰教學各一張卡片／一個框／一層氣泡，一層常駐提示，歡迎提示關掉之後就刪掉")

    # 4. AI「帶我去調」跟導覽同時出現
    settings.setValue(SETTINGS_COMPLETED_VERSION, 1)
    win.go_to("mix")
    for size in ((1440, 900), (1060, 768)):
        win.resize(*size)
        wait_ms(250)
        ctrl.start(tracks_index)
        settle(win)
        tour_rects = overlay.highlight_rects()
        check(mix.guide_to("mixer", "vocal_volume_db", "人聲音量：建議 -2 dB"), f"{size}：導覽中按「帶我去調」（人聲推桿）")
        settle(win, 450)
        guide = mix._guide
        slider = win.tutorial_target("mix.vocal_fader")
        center = slider.mapTo(win, slider.rect().center())
        check(guide is not None and guide.isVisible() and ctrl.is_running() and ctrl.current_step().id == "tracks"
              and overlay.highlight_rects() == tour_rects, f"{size}：兩個框同時都在、導覽留在同一步、導覽的框沒被改")
        check(not card_problems(win, "帶我去調"), f"{size}：導覽卡片不蓋到「帶我去調」的框和提示 {card_problems(win, '帶我去調')}")
        check(win.childAt(center) is slider, "被兩個框框住的推桿照樣點得到（兩個框都不擋滑鼠）")
        win.grab().save(str(SHOTS / f"f{OFFSET}_guide_{size[0]}x{size[1]}.png"))
        QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
        settle(win)
        check(ctrl.current_step().id == "effects" and mix._guide is guide and guide.isVisible(),
              "導覽到下一步：「帶我去調」的框照樣在（不被導覽關掉）")
        check(mix.guide_to("la2a", "peak_reduction", "Peak Reduction：建議 55"), "導覽中「帶我去調」LA-2A（打開面板）")
        settle(win, 450)
        check(mix._guide is not None and ctrl.is_running() and not card_problems(win, "帶我去調 LA-2A"),
              f"打開面板的「帶我去調」：導覽照常、卡片不蓋到 {card_problems(win, '帶我去調 LA-2A')}")
        mix._stop_guide()
        settle(win)
        check(ctrl.is_running() and overlay.is_showing() and not card_problems(win, "帶我去調結束"),
              "「帶我去調」結束：導覽卡片、框照舊")
        ctrl.abort()
        mix._stage_tabs._panel_btns["la2a"].click()
    win.resize(1440, 900)
    settings.remove(SETTINGS_COMPLETED_VERSION)

    print("\n══ C. 設定與資料 ══")
    guided_before = settings.value(GUIDED_KEY, False, type=bool)
    QTest.mouseClick(checkbox, Qt.MouseButton.LeftButton, pos=QPoint(8, checkbox.height() // 2))  # 使用者自己勾
    win.start_onboarding()
    ctrl.start(tracks_index)
    settle(win)
    check(settings.value(GUIDED_KEY, type=bool) is True and mode.is_enabled(), "勾引導教學模式：照舊存在 guided_tutorial")
    QTest.mouseClick(mix._save_button, Qt.MouseButton.LeftButton)  # 導覽進行中、教學模式開著時存專案
    wait_ms(200)
    files = list((TMP / "projects").glob("*.json"))
    words = ("tutorial", "onboarding", "hint", "guided", "tour", "導覽", "教學")

    def leaks(obj, path="") -> list[str]:
        found = []
        if isinstance(obj, dict):
            for k, v in obj.items():
                if any(w in str(k).lower() for w in words):
                    found.append(f"{path}/{k}")
                found += leaks(v, f"{path}/{k}")
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                found += leaks(v, f"{path}[{i}]")
        elif isinstance(obj, str) and any(w in obj.lower() for w in words):
            found.append(f"{path}={obj[:20]}")
        return found

    data = json.loads(files[0].read_text(encoding="utf-8")) if files else {}
    check(files and not leaks(data), f"導覽進行中＋教學模式開著時存專案：專案檔裡沒有任何教學狀態 {leaks(data)[:3]}")
    loaded = project_store.load_project(data.get("id", "")) if data.get("id") else None
    check(loaded is not None and not leaks(loaded), "讀回來的專案也沒有")
    QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
    for _ in range(len(ONBOARDING_STEPS)):
        if ctrl.is_running():
            QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
            wait_ms(60)
    check(not ctrl.is_running() and settings.value(SETTINGS_COMPLETED_VERSION, 0, type=int) == 1
          and settings.value(GUIDED_KEY, type=bool) is True and mode.is_enabled(),
          "導覽走完：記成完成；引導教學模式維持使用者勾的狀態（導覽不改它）")
    QTest.mouseClick(checkbox, Qt.MouseButton.LeftButton, pos=QPoint(8, checkbox.height() // 2))  # 取消勾選
    check(settings.value(GUIDED_KEY, type=bool) == guided_before and not mode.is_enabled(), "取消勾選：回到原本的值")
    settle(win)

    print("\n══ 關 App ══")
    open_count = mode.receivers(mode_signal)
    tour_timer, hint_timer, bubble_timer = overlay._timer, hints._timer, tour.bubbles._timer
    win.start_onboarding()
    ctrl.start(len(ONBOARDING_STEPS) - 1)  # 最後一步（有提示氣泡）
    mode.set_enabled(True, persist=False)
    settle(win)
    check(tour_timer.isActive() and hint_timer.isActive() and bubble_timer.isActive() and hints.bubbles() == [],
          "（導覽最後一步＋引導教學模式開著：三個計時器都在跑，常駐提示導覽中不畫）")
    win.close()
    wait_ms(200)
    check(not tour_timer.isActive() and not hint_timer.isActive() and not bubble_timer.isActive()
          and not ctrl.is_running() and settings.value(SETTINGS_COMPLETED_VERSION, 0, type=int) == 1,
          "關 App：導覽、常駐提示、導覽氣泡的計時器都停了（導覽中途結束不改紀錄）")
    check(mode.receivers(mode_signal) < open_count, "關 App：氣泡不再接「引導教學模式」的切換")
    win.deleteLater()
    flush_deletes()
    mode.set_enabled(False, persist=False)
    mode.set_enabled(True, persist=False)   # 主視窗刪掉之後再切換：不能呼叫到已經刪掉的元件
    mode.set_enabled(False, persist=False)
    check(mode.receivers(mode_signal) == receivers_base,
          f"主視窗刪掉之後，全域「引導教學模式」沒有留下任何連線（{mode.receivers(mode_signal)} = {receivers_base}）")
    leftovers = [type(w).__name__ for w in QApplication.topLevelWidgets()
                 if w.isVisible() and type(w).__name__ in ("WelcomeDialog", "_TourCard", "_HintLayer")]
    check(not leftovers, f"沒有留下任何教學視窗 {leftovers}")

    print("\n── 設定 ──")
    after = {k: settings.value(k) for k in settings.allKeys()}
    allowed = {SETTINGS_COMPLETED_VERSION, SETTINGS_AUTO_PROMPT_DISABLED, "last_page"}
    changed = sorted(k for k in set(before) | set(after) if k not in allowed and before.get(k) != after.get(k))
    check(not CLEAR_CALLS, f"沒有任何地方呼叫 QSettings.clear() {CLEAR_CALLS}")
    removed = sorted(set(REMOVED_KEYS))
    check(set(removed) <= {SETTINGS_COMPLETED_VERSION, SETTINGS_AUTO_PROMPT_DISABLED},
          f"只刪過導覽自己的 key {removed}")
    check(after.get("openrouter_api_key") == FAKE_KEY, "API 金鑰沒被動到")
    check(not changed, f"其他設定（guided_tutorial、主音量、字體大小、VST 資料夾…）都沒變 {changed}")
    added = sorted(set(after) - set(before))
    check(set(added) <= allowed, f"只多了導覽紀錄和原本就有的 last_page {added}")


def main() -> None:
    if "--offset" in sys.argv:
        print(f"══ 字體 +{OFFSET}（子行程） ══")
        run_font_scale()
    else:
        run()
        print("\n══ 字體 +4（子行程） ══")
        proc = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--offset", "4"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        print("\n".join(line for line in proc.stdout.splitlines() if line.startswith(("  [", "──"))))
        if proc.returncode != 0:
            _fails.append(f"字體 +4 子行程失敗（{proc.returncode}）")
            print(proc.stderr[-3000:])
    print(f"\n截圖：{SHOTS}")
    if _fails:
        print(f"\n❌ {len(_fails)} 項失敗")
        for f in _fails:
            print("   -", f)
        sys.exit(1)
    print("\n✅ 全部通過")


if __name__ == "__main__":
    main()
