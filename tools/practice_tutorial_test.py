"""混音實戰教學（2026-11-30，規格 PRACTICE_TUTORIAL_SPEC.md）＋音軌偏移 ← → 細調。真實主視窗。在專案根目錄執行：
    python tools/practice_tutorial_test.py     (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

A. 步驟表：9 步、順序、效果器分頁的名字對得上、第 1 步「對好了」、最後一步「完成」
B. 偏移細調：點一下人聲波形選取（外框）、← → 10 毫秒、Shift 0.1 秒、夾在範圍裡、引擎跟著、Esc 取消、↑↓ 不動、拖曳照舊
C. 從「混音教學」頁開始：準備（框匯入卡片＋「用範例」→ 框「開始混音」，不替使用者按）→ 第 1 步（框人聲波形、播放鈕、
   氣泡）→ 第 2～8 步（先框分頁、使用者自己點開 → 框面板、捲進畫面；收起來又回到「請點開」；刪減EQ 的氣泡只在
   引導教學模式關著時畫）→ 第 9 步「完成」記成做過了；「混音教學」頁顯示做過了
D. 中途：回到 Step1 → 先準備、回來接著；切到別的頁面多一句；跟新手導覽互斥；常駐提示不畫；
   開發者視窗的重置會清掉；關 App 不記錄、計時器停
   縮小（2026-11-30 使用者：卡片擋到上方混音區域、✕ 又直接結束）：「—」和 ✕ 都只是縮成小膠囊（教學還在、框照樣在、
   膠囊不蓋到框和按鈕），點膠囊展開；縮小中換了畫面狀態／換步自動展開、只是切頁不展開；「結束教學」才結束（不記錄）
E. 教學沒改任何混音參數、沒寫進專案、只動自己的 QSettings key（沒有 clear()）
F. 視窗 1280×720／1060×768（＋字體 +4 子行程）：每一步卡片在視窗裡、按鈕完整、文字沒被切；
   第 1 步、刪減EQ 縮小：膠囊在視窗裡、不蓋到框和按鈕、字沒被切
用暫存 ini（不碰使用者的設定、金鑰）、暫存專案資料夾；截圖存到 %TEMP%\\mixmentor_practice_tutorial。
"""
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
SHOTS = Path(tempfile.gettempdir()) / "mixmentor_practice_tutorial"
SHOTS.mkdir(exist_ok=True)
TMP = Path(tempfile.mkdtemp(prefix="mixmentor_practice_tutorial_"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ.pop("OPENROUTER_API_KEY", None)
OFFSET = int(sys.argv[sys.argv.index("--offset") + 1]) if "--offset" in sys.argv else 0

import PySide6.QtCore as QtCore  # noqa: E402

_RealSettings = QtCore.QSettings
_INI = str(TMP / "settings.ini")
CLEAR_CALLS: list[str] = []
REMOVED_KEYS: list[str] = []


class _IsolatedSettings(_RealSettings):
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

from PySide6.QtCore import QEventLoop, QPoint, QRect, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QColor, QFont  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ui import theme  # noqa: E402

theme.set_font_offset(OFFSET)  # 一定要在 import 畫面之前

FAKE_KEY = "sk-or-v1-0123456789abcdef0123456789abcdef"  # 假的
EFFECT_KEYS = ("eq", "compressor", "deesser", "modify_eq", "la2a", "reverb", "saturation")
_fails: list[str] = []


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


def setup_settings():
    from ui import project_store
    from ui.tutorial import SETTINGS_KEY as GUIDED_KEY
    from ui.tutorial_content import SETTINGS_COMPLETED_VERSION

    project_store.PROJECTS_DIR = TMP / "projects"
    project_store.PROJECTS_DIR.mkdir(exist_ok=True)
    settings = QtCore.QSettings("MixMentor", "MixMentor")
    settings.setValue("master_volume", 0)          # 播放不出聲
    settings.setValue("openrouter_api_key", FAKE_KEY)
    settings.setValue(GUIDED_KEY, False)
    settings.setValue(SETTINGS_COMPLETED_VERSION, 1)  # 新手導覽看過了（不會自己跳出來）
    settings.sync()
    return settings


def card_ok(win, card) -> bool:
    """卡片在視窗裡、按鈕完整顯示、文字沒被切。"""
    box = card.geometry()
    if not win.rect().contains(box):
        return False
    for b in (card.back_button, card.next_button, card.close_button, card.minimize_button, card.end_button,
              *card.action_buttons.values()):
        if b is None or not b.isVisible():
            continue
        r = QRect(b.mapTo(card, QPoint(0, 0)), b.size())
        if not card.rect().contains(r) or b.width() < b.sizeHint().width():
            return False
    for label in (card.title_label, card.body_label):
        if label.height() < label.heightForWidth(label.width()):
            return False
    return True


def pill_problems(win, practice) -> list[str]:
    """縮小後的膠囊：在視窗裡、字沒被切、不蓋到框（含光暈）和看得到的按鈕。"""
    from ui.tutorial_overlay import RING_PAD

    pill = practice.overlay.pill()
    box = pill.geometry()
    problems = []
    if not pill.isVisible() or not win.rect().contains(box):
        problems.append(f"膠囊不在視窗裡 {box.getRect()}")
    for lab in (pill.text_label, pill.expand_label):
        if lab.width() + 1 < lab.sizeHint().width():
            problems.append(f"膠囊的字被切「{lab.text()}」")
    for ring in practice.overlay.highlight_rects():
        if box.intersects(ring.adjusted(-RING_PAD, -RING_PAD, RING_PAD, RING_PAD)):
            problems.append(f"膠囊蓋到框 {ring.getRect()}")
    hits = [r.getRect() for r in practice._pill_obstacles() if box.intersects(r)]
    if hits:
        problems.append(f"膠囊蓋到按鈕 {hits[:3]}")
    return problems


def run() -> None:
    app = make_app()
    settings = setup_settings()
    from ui import project_store
    from ui.main_window import MainWindow
    from ui.pages.mix_page import _STAGE_TAB_LABELS
    from ui.pages.mix_workspace import NUDGE_COARSE_SEC, NUDGE_FINE_SEC
    from ui.tutorial import SETTINGS_KEY as GUIDED_KEY
    from ui.tutorial_content import (
        OTHER_PAGE_NOTE, PRACTICE_EFFECT_TABS, PRACTICE_END_TEXT, PRACTICE_OPEN_TAB_WAIT, PRACTICE_PILL_EXPAND,
        PRACTICE_PILL_LABEL, PRACTICE_PREP_LOAD, PRACTICE_PREP_START, PRACTICE_PREP_TITLE, PRACTICE_STATUS_DONE,
        PRACTICE_STATUS_TODO, PRACTICE_STEPS, PRACTICE_VERSION, SETTINGS_COMPLETED_VERSION,
        SETTINGS_PRACTICE_COMPLETED_VERSION, validate_steps,
    )
    from ui.tutorial_overlay import RING_PAD, visible_rect

    print("── A. 步驟表 ──")
    check(not validate_steps(PRACTICE_STEPS), f"步驟表沒問題 {validate_steps(PRACTICE_STEPS)}")
    ids = [s.id for s in PRACTICE_STEPS]
    check(ids == ["align", *EFFECT_KEYS, "done"], f"9 步：對齊 → 七個效果器（照分頁順序）→ 完成 {ids}")
    tab_names = dict(zip(EFFECT_KEYS, _STAGE_TAB_LABELS))
    check(PRACTICE_EFFECT_TABS == tab_names
          and all(f"「{tab_names[s.effect]}」分頁" in s.open_body for s in PRACTICE_STEPS if s.effect),
          "每個效果器步驟請使用者點的分頁名字跟右上角的分頁一樣")
    check(PRACTICE_STEPS[0].next_text == "對好了" and PRACTICE_STEPS[-1].finish_text == "完成"
          and all(s.page == "mix" for s in PRACTICE_STEPS), "第 1 步按鈕「對好了」、最後一步「完成」、都在混音頁")

    win = MainWindow()
    win.resize(1440, 900)
    win.show()
    QTest.qWaitForWindowExposed(win)
    wait_ms(300)
    practice = win.practice()
    ctrl, overlay = practice.controller, practice.overlay
    card = overlay.card()
    mix = win.page("mix")
    ws = mix._workspace
    tutorial_page = win.page("tutorial")
    tour = win.onboarding()

    def expect_rects(names) -> tuple[bool, list]:
        wait_ms(300)
        want = [visible_rect(win.tutorial_target(n), win) for n in names]
        got = overlay.highlight_rects()
        return (None not in want and sorted(map(QRect.getRect, got)) == sorted(map(QRect.getRect, want))), got

    def clear_of_rings() -> bool:
        box = card.geometry()
        return win.rect().contains(box) and all(
            not box.intersects(r.adjusted(-RING_PAD, -RING_PAD, RING_PAD, RING_PAD)) for r in overlay.highlight_rects())

    print("\n── C. 從「混音教學」頁開始：準備 ──")
    win.go_to("tutorial")
    wait_ms(100)
    check(tutorial_page.practice_status_label.text() == PRACTICE_STATUS_TODO
          and tutorial_page.start_practice_button.isVisible(), "「混音教學」頁有實戰教學的入口，顯示還沒做過")
    tutorial_page.grab().save(str(SHOTS / "00_tutorial_page.png"))
    QTest.mouseClick(tutorial_page.start_practice_button, Qt.MouseButton.LeftButton)
    wait_ms(300)
    check(practice.is_running() and ctrl.index() == 0 and win.current_page() == "mix" and mix.current_step() == 0,
          "按「▶ 開始混音實戰教學」：切到混音頁、第 1 步")
    check(card.title_label.text() == PRACTICE_PREP_TITLE and card.body_label.text() == PRACTICE_PREP_LOAD
          and card.progress_label.text() == "1 / 9" and not card.next_button.isEnabled() and card.wait_label.isVisible()
          and not card.skip_button.isVisible() and card.next_button.text() == "下一步 ›"
          and not card.next_button.isVisibleTo(card) and not card.back_button.isVisibleTo(card),
          "還沒載入音訊：卡片請使用者先準備（不能按的「上一步」「下一步」不顯示、沒有「跳過這一步」）")
    ok, got = expect_rects(["mix.import_instrumental", "mix.import_vocal", "mix.example"])
    use = card.action_buttons.get("use_example")
    check(ok and use is not None and use.text() == "用範例" and clear_of_rings(),
          f"框住匯入伴奏、匯入人聲、範例三張卡片＋「用範例」按鈕 {[r.getRect() for r in got]}")
    check(card_ok(win, card) and use.isVisible(), "準備卡片：文字沒被擠扁、「用範例」完整顯示（只有這一顆按鈕時）")
    win.grab().save(str(SHOTS / "01_prep_load.png"))
    QTest.mouseClick(use, Qt.MouseButton.LeftButton)
    check(wait_until(mix.is_audio_ready, 30000), "按「用範例」：載入範例兩軌（跟按「選擇範例」一樣）")
    wait_ms(300)
    ok, got = expect_rects(["mix.start_button"])
    check(card.body_label.text() == PRACTICE_PREP_START and ok and mix.current_step() == 0
          and not card.action_buttons and not card.next_button.isEnabled(),
          "兩軌好了：改框「開始混音」，教學不替使用者按（還在 Step1）")
    check(card_ok(win, card), "沒有任何按鈕的卡片：文字沒被切")
    win.grab().save(str(SHOTS / "02_prep_start.png"))
    QTest.mouseClick(mix._start_button, Qt.MouseButton.LeftButton)  # 使用者自己按
    wait_ms(400)
    check(mix.current_step() == 1 and ctrl.index() == 0, "使用者按「開始混音」進到混音工作區：還在第 1 步")

    print("\n── C. 第 1 步：對齊 ──")
    lane = ws._lanes["vocal"]
    state_start = ws.get_state()
    ok, got = expect_rects(["mix.vocal_lane", "mix.play_button"])
    check(card.title_label.text() == "對齊伴奏與人聲" and card.next_button.text() == "對好了"
          and card.next_button.isEnabled() and card.next_button.isVisibleTo(card)
          and not card.back_button.isVisibleTo(card) and ok and clear_of_rings(),
          f"框住人聲波形、播放鈕，按鈕「對好了」（第 1 步沒有「上一步」）{[r.getRect() for r in got]}")
    placed = practice.bubbles.bubbles()
    check(len(placed) == 1 and placed[0].ring == visible_rect(lane, win) and not placed[0].box.intersects(card.geometry()),
          "人聲波形旁邊有一個氣泡（說明 ← → 微調），卡片讓開它")
    win.grab().save(str(SHOTS / "03_align.png"))

    # 2026-12-01 使用者：「綠色的提示框在 AI 助理介面之上，讓助理視窗在最上層」
    mix.show_ai_panel()
    wait_ms(500)
    tops = win.tutorial_on_top()
    img = win.grab().toImage()
    dpr = img.devicePixelRatio()
    accent = QColor(theme.ACCENT2)

    def mint(x: int, y: int) -> bool:
        c = img.pixelColor(int(x * dpr), int(y * dpr))
        return abs(c.red() - accent.red()) + abs(c.green() - accent.green()) + abs(c.blue() - accent.blue()) < 70

    inside = outside = 0
    for r in overlay.highlight_rects():
        ring = r.adjusted(-RING_PAD, -RING_PAD, RING_PAD, RING_PAD)
        for x in range(ring.left(), ring.right() + 1):
            for y in (ring.top() - 1, ring.top(), ring.top() + 1, ring.bottom() - 1, ring.bottom(), ring.bottom() + 1):
                if mint(x, y):
                    if any(t.contains(x, y) for t in tops):
                        inside += 1
                    else:
                        outside += 1
    lane_ring = visible_rect(lane, win)
    check(len(tops) == 1 and lane_ring.intersects(tops[0]) and outside > 0 and inside == 0,
          f"打開 AI 助理（蓋到人聲波形的框）：框畫到助理視窗邊緣就停、助理視窗在最上面（外面 {outside}、裡面 {inside} 個綠色像素）")
    placed = practice.bubbles.bubbles()
    check(all(not b.box.intersects(t) for b in placed for t in tops) and not card.geometry().intersects(tops[0]),
          f"氣泡、卡片都不蓋到 AI 助理（氣泡 {[b.box.getRect() for b in placed]}）")
    win.grab().save(str(SHOTS / "03_align_ai_open.png"))
    mix.hide_ai_panel()
    wait_ms(400)
    check(win.tutorial_on_top() == [] and len(practice.bubbles.bubbles()) == 1, "關掉 AI 助理：氣泡回到原本的地方")

    print("\n── B. 偏移細調（使用者在第 1 步自己動手） ──")
    engine_track = ws._engine._tracks["vocal"]
    start = lane.get_offset()
    check(not lane.is_selected(), "還沒點：沒有選取")
    QTest.mouseClick(lane, Qt.MouseButton.LeftButton, pos=QPoint(lane.width() // 2, lane.height() // 2))
    wait_ms(100)
    check(lane.is_selected() and lane.get_offset() == start, "點一下人聲波形：選取（沒有拖就不會動）")
    # 抓螢幕上實際顯示的像素（只抓這個視窗的那一塊；坑第 33 點：grab() 會重畫，看不出該畫沒畫）
    img = win.screen().grabWindow(win.winId(), *QRect(lane.mapTo(win, QPoint(0, 0)), lane.size()).getRect()).toImage()
    accent = QColor(theme.ACCENT2)
    edge = [img.pixelColor(x, 1) for x in range(5, max(6, img.width() - 5), 7)]
    check(sum(1 for c in edge if abs(c.red() - accent.red()) + abs(c.green() - accent.green())
              + abs(c.blue() - accent.blue()) < 60) > len(edge) * 0.8, "選取中：螢幕上看得到薄荷綠外框")
    QTest.keyClick(lane, Qt.Key.Key_Right)
    check(abs(lane.get_offset() - (start + NUDGE_FINE_SEC)) < 1e-9
          and abs(engine_track.offset_sec - lane.get_offset()) < 1e-9, "→：往後 10 毫秒，引擎跟著")
    QTest.keyClick(lane, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
    check(abs(lane.get_offset() - (start + NUDGE_FINE_SEC + NUDGE_COARSE_SEC)) < 1e-9, "Shift＋→：往後 0.1 秒")
    QTest.keyClick(lane, Qt.Key.Key_Left, Qt.KeyboardModifier.ShiftModifier)
    QTest.keyClick(lane, Qt.Key.Key_Left)
    check(abs(lane.get_offset() - start) < 1e-9 and abs(engine_track.offset_sec - start) < 1e-9,
          "Shift＋←、←：回到原位（沒有累積誤差）")
    QTest.keyClick(lane, Qt.Key.Key_Left)
    check(abs(lane.get_offset() - (start - NUDGE_FINE_SEC)) < 1e-9, "←：往前 10 毫秒（可以是負的）")
    QTest.keyClick(lane, Qt.Key.Key_Up)
    QTest.keyClick(lane, Qt.Key.Key_Down)
    check(abs(lane.get_offset() - (start - NUDGE_FINE_SEC)) < 1e-9, "↑ ↓：不動偏移")
    lo = lane._timeline_start
    lane.set_offset(lo + 0.05)
    for _ in range(3):
        QTest.keyClick(lane, Qt.Key.Key_Left, Qt.KeyboardModifier.ShiftModifier)
    check(abs(lane.get_offset() - lo) < 1e-9, "範圍跟拖曳一樣（夾在時間軸最前面）")
    lane.set_offset(start)
    ws._on_offset_changed("vocal", start)
    other = ws._lanes["instrumental"]
    QTest.mouseClick(other, Qt.MouseButton.LeftButton, pos=QPoint(other.width() // 2, other.height() // 2))
    wait_ms(50)
    check(other.is_selected() and not lane.is_selected(), "點伴奏：改選伴奏（同一時間只有一軌選取）")
    QTest.keyClick(other, Qt.Key.Key_Escape)
    check(not other.is_selected(), "Esc：取消選取")
    QTest.mousePress(lane, Qt.MouseButton.LeftButton, pos=QPoint(100, lane.height() // 2))
    QTest.mouseMove(lane, QPoint(100 + 40, lane.height() // 2))
    QTest.mouseRelease(lane, Qt.MouseButton.LeftButton, pos=QPoint(140, lane.height() // 2))
    moved = lane.get_offset() - start
    check(moved > 0.5 and lane.is_selected(), f"拖曳照舊（拖 40 像素 → {moved:+.2f} 秒），拖完也是選取的")
    QTest.keyClick(lane, Qt.Key.Key_Right)
    check(abs(lane.get_offset() - (start + moved + NUDGE_FINE_SEC)) < 1e-6, "拖完再用 → 微調")
    lane.set_offset(start)
    ws._on_offset_changed("vocal", start)
    lane.clearFocus()
    check(ws.get_state() == state_start, "（測試把偏移放回原位）")
    nudged = ws._engine._tracks["vocal"].offset_sec
    check(abs(nudged - start) < 1e-9, "引擎的偏移也回到原位")

    print("\n── C. 第 2～8 步：七個效果器 ──")
    QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
    wait_ms(300)
    for i, key in enumerate(EFFECT_KEYS, start=1):
        step = PRACTICE_STEPS[i]
        tab = mix._stage_tabs._panel_btns[key]
        panel = ws._panel_for(key)
        check(ctrl.index() == i and card.progress_label.text() == f"{i + 1} / 9", f"第 {i + 1} 步：{step.title}")
        ok, got = expect_rects([f"mix.tab_{key}"])
        check(panel.isHidden() and card.body_label.text() == step.open_body and ok and clear_of_rings()
              and card.back_button.isEnabled(), f"  面板還沒打開：框「{tab.text()}」分頁、請使用者點開")
        # 2026-11-30 使用者：調完一個按「下一步」、接著下意識再按一次，就跳過了下一個效果器 → 點開分頁不能跳過
        check(not card.next_button.isEnabled() and not card.next_button.isVisibleTo(card) and card.wait_label.isVisible()
              and card.back_button.isVisibleTo(card)
              and card.wait_label.text() == PRACTICE_OPEN_TAB_WAIT.format(tab=tab.text()),
              f"  「下一步」不能按也不顯示（「上一步」還在），提示「{card.wait_label.text()}」")
        QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
        overlay.next_requested.emit()  # 就算「下一步」的訊號送到了也不會往下
        wait_ms(200)
        check(ctrl.index() == i and panel.isHidden(), "  按「下一步」沒反應（不會跳過這個效果器，也不會替使用者打開）")
        if step.bubbles:
            check(practice.bubbles.bubbles() == [], "  （請點分頁時沒有氣泡）")
        if i == 1:
            win.grab().save(str(SHOTS / "04_eq_open_tab.png"))
        QTest.mouseClick(tab, Qt.MouseButton.LeftButton)  # 使用者自己點開
        wait_ms(500)
        ok, got = expect_rects([f"mix.panel_{key}"])
        ring = visible_rect(panel, win)
        check(not panel.isHidden() and card.body_label.text() == step.body and ok and ring is not None
              and ring.height() >= panel.height() - 2 and clear_of_rings(),
              f"  使用者點開：框面板（整個捲進畫面）、顯示說明，卡片不壓到 {ring.getRect() if ring else None}")
        if i == 1:
            bubbles = practice.bubbles.bubbles()
            toggle = win.sidebar._guided_tutorial_checkbox
            check(len(bubbles) == 1 and bubbles[0].ring == visible_rect(toggle, win)
                  and not settings.value(GUIDED_KEY, False, type=bool),
                  "  刪減EQ：引導教學模式關著 → 氣泡指著側邊欄的核取方塊（教學不替使用者勾）")
            check(bool(bubbles) and not bubbles[0].box.intersects(ring.adjusted(-RING_PAD, -RING_PAD, RING_PAD, RING_PAD))
                  and not bubbles[0].box.intersects(card.geometry()),
                  f"  氣泡不蓋到框住的面板、卡片也讓開氣泡 {bubbles[0].box.getRect() if bubbles else None}")
            win.grab().save(str(SHOTS / "05_eq_panel.png"))
            QTest.mouseClick(toggle, Qt.MouseButton.LeftButton, pos=QPoint(8, toggle.height() // 2))  # 使用者照著勾
            wait_ms(400)
            check(settings.value(GUIDED_KEY, False, type=bool) and practice.bubbles.bubbles() == []
                  and win.hints().bubbles() == [], "  照著勾：氣泡收起來（常駐提示實戰教學中也不畫）")
            QTest.mouseClick(toggle, Qt.MouseButton.LeftButton, pos=QPoint(8, toggle.height() // 2))
            wait_ms(400)
            check(len(practice.bubbles.bubbles()) == 1, "  取消勾選：氣泡回來")
            QTest.mouseClick(tab, Qt.MouseButton.LeftButton)  # 收起來
            QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)  # 收起來馬上按（畫面還沒更新）
            check(ctrl.index() == i, "  把面板收起來馬上按「下一步」：擋得住")
            wait_ms(400)
            check(card.body_label.text() == step.open_body and expect_rects([f"mix.tab_{key}"])[0]
                  and practice.bubbles.bubbles() == [] and not card.next_button.isEnabled(),
                  "  使用者把面板收起來：回到「請點開分頁」、「下一步」不能按")
            QTest.mouseClick(tab, Qt.MouseButton.LeftButton)
            wait_ms(400)
            check(card.next_button.isEnabled() and card.next_button.isVisibleTo(card), "  再點開：「下一步」出現、可以按了")
        elif key == "modify_eq":  # 2026-12-07 使用者：修飾EQ 也要有建議範圍，這一步也加上同一個氣泡
            bubbles = practice.bubbles.bubbles()
            toggle = win.sidebar._guided_tutorial_checkbox
            check(len(bubbles) == 1 and bubbles[0].ring == visible_rect(toggle, win)
                  and not settings.value(GUIDED_KEY, False, type=bool) and not panel._curve.zones_visible(),
                  "  修飾EQ：引導教學模式關著 → 一樣有氣泡指著側邊欄的核取方塊、曲線上還沒有色塊")
            check(bool(bubbles) and not bubbles[0].box.intersects(ring.adjusted(-RING_PAD, -RING_PAD, RING_PAD, RING_PAD))
                  and not bubbles[0].box.intersects(card.geometry()),
                  f"  氣泡不蓋到框住的面板、卡片也讓開氣泡 {bubbles[0].box.getRect() if bubbles else None}")
            QTest.mouseClick(toggle, Qt.MouseButton.LeftButton, pos=QPoint(8, toggle.height() // 2))  # 使用者照著勾
            wait_ms(400)
            check(settings.value(GUIDED_KEY, False, type=bool) and practice.bubbles.bubbles() == []
                  and panel._curve.zones_visible() and len(panel._curve._zone_label_boxes) == 7,
                  "  照著勾：氣泡收起來、曲線上畫出七段建議範圍")
            win.grab().save(str(SHOTS / "08b_modify_eq_zones.png"))
            QTest.mouseClick(toggle, Qt.MouseButton.LeftButton, pos=QPoint(8, toggle.height() // 2))
            wait_ms(400)
            check(len(practice.bubbles.bubbles()) == 1 and not panel._curve.zones_visible(),
                  "  取消勾選：氣泡回來、色塊收起來")
        else:
            check(practice.bubbles.bubbles() == [], "  沒有氣泡")
        check(card_ok(win, card) and card.next_button.isEnabled(), "  卡片在視窗裡、按鈕完整、文字沒被切、「下一步」可以按")
        win.grab().save(str(SHOTS / f"{5 + i:02d}_{key}.png"))
        if i == 1:  # 使用者描述的情況：調完按「下一步」，下意識又連按一次
            QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
            QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
            wait_ms(300)
            check(ctrl.index() == 2 and card.body_label.text() == PRACTICE_STEPS[2].open_body,
                  "連按兩次「下一步」：停在第 3 步（壓縮）的「請點開分頁」，沒有跳過")
        else:
            QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
            wait_ms(300)

    print("\n── C. 第 9 步：完成 ──")
    ok, got = expect_rects(["mix.save_button"])
    check(ctrl.index() == 8 and card.title_label.text() == "完成！" and card.next_button.text() == "完成" and ok
          and clear_of_rings(), "最後一步：框「儲存專案」，按鈕「完成」")
    win.grab().save(str(SHOTS / "13_done.png"))
    QTest.mouseClick(card.back_button, Qt.MouseButton.LeftButton)
    wait_ms(300)
    check(ctrl.index() == 7 and card.next_button.text() == "下一步 ›", "上一步：回到飽和")
    QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
    wait_ms(200)
    check(ws.get_state() == state_start, "整個教學沒有改任何混音參數（音量、偏移、效果器、處理順序）")
    QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
    wait_ms(300)
    check(not practice.is_running() and not overlay.is_showing() and not overlay._timer.isActive()
          and not practice._timer.isActive() and not practice.bubbles.layer().isVisible()
          and settings.value(SETTINGS_PRACTICE_COMPLETED_VERSION, 0, type=int) == PRACTICE_VERSION
          and practice.is_completed() and win.current_page() == "mix",
          "按「完成」：收起來、計時器停、記成做過了（App 設定）、留在混音頁")
    check(not list((TMP / "projects").glob("*.json")) and mix._current_project_id is None,
          "沒有替使用者存專案")
    win.go_to("tutorial")
    wait_ms(100)
    check(tutorial_page.practice_status_label.text() == PRACTICE_STATUS_DONE, "「混音教學」頁顯示做過了")

    print("\n── D. 中途 ──")
    QTest.mouseClick(tutorial_page.start_practice_button, Qt.MouseButton.LeftButton)
    wait_ms(300)
    check(practice.is_running() and ctrl.index() == 0 and mix.current_step() == 1
          and card.title_label.text() == "對齊伴奏與人聲", "做過了照樣能重新開始；已經在混音工作區就直接第 1 步")
    QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
    wait_ms(200)
    win.go_to("home")
    wait_ms(300)
    note = OTHER_PAGE_NOTE.format(page="開始混音")
    check(practice.is_running() and card.body_label.text().endswith(note) and overlay.highlight_rects() == [],
          "使用者切到首頁：卡片多一句「回到開始混音頁就看得到」、不畫框")
    win.go_to("mix")
    wait_ms(300)
    check(not card.body_label.text().endswith(note) and overlay.highlight_rects() != [], "回到混音頁：照舊")
    mix._go_to_step(0)  # 使用者按「返回上一步」
    wait_ms(300)
    check(ctrl.index() == 1 and card.title_label.text() == PRACTICE_PREP_TITLE
          and card.body_label.text() == PRACTICE_PREP_START and not card.next_button.isEnabled(),
          "回到 Step1：還在第 2 步，但卡片先請使用者按「開始混音」")
    QTest.mouseClick(mix._start_button, Qt.MouseButton.LeftButton)
    wait_ms(400)
    check(ctrl.index() == 1 and card.title_label.text() == PRACTICE_STEPS[1].title, "再進到混音工作區：接著第 2 步")
    settings.remove(SETTINGS_PRACTICE_COMPLETED_VERSION)
    settings.sync()

    print("\n── D. 縮小成小膠囊（「—」、✕）、「結束教學」 ──")
    pill = overlay.pill()
    eq_tab = mix._stage_tabs._panel_btns[PRACTICE_STEPS[1].effect]
    if not ws._panel_for(PRACTICE_STEPS[1].effect).isHidden():
        QTest.mouseClick(eq_tab, Qt.MouseButton.LeftButton)  # 從「面板還沒打開」開始
        wait_ms(300)
    rings_before = overlay.highlight_rects()
    check(card.minimize_button is not None and card.minimize_button.isVisible() and card.end_button is not None
          and card.end_button.isVisible() and card.end_button.text() == PRACTICE_END_TEXT and card_ok(win, card),
          "卡片上有「結束教學」和「—」，按鈕都完整")
    minimized_events = []
    overlay.minimized_changed.connect(minimized_events.append)
    QTest.mouseClick(card.minimize_button, Qt.MouseButton.LeftButton)
    wait_ms(250)
    check(practice.is_running() and overlay.is_minimized() and overlay.is_showing() and not card.isVisible()
          and pill.isVisible() and overlay.highlight_rects() == rings_before and minimized_events == [True],
          "按「—」：卡片縮成小膠囊、教學還在、框照樣畫")
    check(pill.text_label.text().startswith(f"{PRACTICE_PILL_LABEL} 2/9・") and PRACTICE_PILL_EXPAND == pill.expand_label.text(),
          f"膠囊寫著進度和這一步：「{pill.text_label.text()}　{pill.expand_label.text()}」")
    problems = pill_problems(win, practice)
    check(not problems, f"膠囊 {pill.geometry().getRect()} 在視窗裡、不蓋到框和按鈕 {problems}")
    win.grab().save(str(SHOTS / "14_minimized.png"))
    QTest.mouseClick(pill, Qt.MouseButton.LeftButton, pos=QPoint(pill.width() // 2, pill.height() // 2))
    wait_ms(250)
    check(not overlay.is_minimized() and card.isVisible() and not pill.isVisible() and practice.is_running()
          and card.title_label.text() == PRACTICE_STEPS[1].title, "點膠囊：展開回原本的卡片")
    QTest.mouseClick(card.close_button, Qt.MouseButton.LeftButton)
    wait_ms(250)
    check(practice.is_running() and overlay.is_minimized() and pill.isVisible()
          and settings.value(SETTINGS_PRACTICE_COMPLETED_VERSION) is None,
          "按 ✕：也只是縮小（教學不會結束）")
    check("結束教學" in card.close_button.toolTip() and "不會結束" in card.close_button.toolTip(),
          "✕ 的說明：縮小、要結束請按「結束教學」")
    win.go_to("home")
    wait_ms(300)
    check(overlay.is_minimized() and pill.isVisible() and card.body_label.text().endswith(note),
          "縮小中切到首頁（只是卡片多一句）：維持縮小")
    win.go_to("mix")
    wait_ms(300)
    tab = eq_tab
    QTest.mouseClick(tab, Qt.MouseButton.LeftButton)  # 使用者點開面板＝有新的說明
    wait_ms(400)
    check(not overlay.is_minimized() and card.isVisible() and card.body_label.text() == PRACTICE_STEPS[1].body,
          "縮小中點開面板（畫面狀態變了、有新的說明）：自動展開")
    QTest.mouseClick(card.minimize_button, Qt.MouseButton.LeftButton)
    wait_ms(250)
    ctrl.back()  # 縮小中換了步（例如從「混音教學」頁重新開始；縮小時卡片上的按鈕按不到）
    wait_ms(400)
    check(ctrl.index() == 0 and not overlay.is_minimized() and card.isVisible()
          and card.title_label.text() == "對齊伴奏與人聲", "縮小中換步：自動展開（不會漏看說明）")
    QTest.mouseClick(tab, Qt.MouseButton.LeftButton)  # 收回面板（測試清場）
    wait_ms(200)
    QTest.mouseClick(card.minimize_button, Qt.MouseButton.LeftButton)
    wait_ms(200)
    QTest.mouseClick(pill, Qt.MouseButton.LeftButton, pos=QPoint(pill.width() // 2, pill.height() // 2))
    wait_ms(200)
    QTest.mouseClick(card.end_button, Qt.MouseButton.LeftButton)
    wait_ms(250)
    check(not practice.is_running() and not overlay.is_showing() and not pill.isVisible() and not overlay.is_minimized()
          and not practice._timer.isActive() and settings.value(SETTINGS_PRACTICE_COMPLETED_VERSION) is None,
          "按「結束教學」：收起來、不記成做過了")
    check("不會記成做過了" in card.end_button.toolTip(), "「結束教學」的說明：不會記成做過了")
    win.start_practice()
    wait_ms(300)
    check(practice.is_running() and card.isVisible() and not pill.isVisible() and not overlay.is_minimized(),
          "重新開始：是展開的卡片")
    practice.abort()
    wait_ms(200)

    win.start_practice()
    wait_ms(200)
    win.start_onboarding()
    wait_ms(200)
    check(tour.is_running() and not practice.is_running() and not overlay.is_showing(),
          "開始新手導覽：實戰教學收起來（不記成做過了）")
    win.start_practice()
    wait_ms(200)
    check(practice.is_running() and not tour.is_running() and not tour.overlay.is_showing(),
          "開始實戰教學：新手導覽收起來")
    settings.setValue(GUIDED_KEY, True)
    from ui.tutorial import tutorial_mode
    tutorial_mode().set_enabled(True)
    wait_ms(400)
    check(win.hints().bubbles() == [], "實戰教學中：引導教學模式的常駐提示不畫（不跟卡片搶位置）")
    practice.abort()
    wait_ms(400)
    tutorial_mode().set_enabled(False)

    settings.setValue(SETTINGS_PRACTICE_COMPLETED_VERSION, 1)
    settings.sync()
    win._open_developer_window()
    dev = win._developer_window
    dev.refresh()
    check("實戰教學：做過了" in dev._onboarding_label.text(), f"開發者視窗顯示實戰教學的狀態（{dev._onboarding_label.text()}）")
    QTest.mouseClick(dev._onboarding_btn, Qt.MouseButton.LeftButton)
    wait_ms(300)
    check(settings.value(SETTINGS_PRACTICE_COMPLETED_VERSION) is None and "實戰教學：還沒做過" in dev._onboarding_label.text(),
          "「重置新手教學」也清掉實戰教學的「做過了」")
    if tour.welcome_dialog() is not None:
        QTest.mouseClick(tour.welcome_dialog().later_button, Qt.MouseButton.LeftButton)
        wait_ms(100)
    win._close_developer_window()

    print("\n── E. 設定安全 ──")
    check(not CLEAR_CALLS, "沒有呼叫 QSettings.clear()")
    allowed = {SETTINGS_PRACTICE_COMPLETED_VERSION, SETTINGS_COMPLETED_VERSION, "onboarding_auto_prompt_disabled"}
    check(set(REMOVED_KEYS) <= allowed, f"只 remove 導覽／實戰教學自己的 key：{sorted(set(REMOVED_KEYS))}")
    check(settings.value("openrouter_api_key") == FAKE_KEY, "金鑰沒被動到")

    print("\n── D. 關 App ──")
    settings.setValue(SETTINGS_COMPLETED_VERSION, 1)
    settings.sync()
    win.start_practice()
    QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
    wait_ms(200)
    timers = (overlay._timer, practice._timer, practice.bubbles._timer)
    win.close()
    wait_ms(200)
    check(not practice.is_running() and settings.value(SETTINGS_PRACTICE_COMPLETED_VERSION) is None
          and not any(t.isActive() for t in timers), "關 App：實戰教學結束但不記成做過了、計時器都停了")
    win.deleteLater()
    wait_ms(100)
    run_sizes(app, settings, label="")


def run_sizes(app, settings, label: str) -> None:
    """F. 小視窗：每一步卡片在視窗裡、按鈕完整、文字沒被切；框得到要框的東西。"""
    from ui.main_window import MainWindow
    from ui.tutorial_content import PRACTICE_STEPS
    from ui.tutorial_overlay import visible_rect

    print(f"\n── F. 視窗大小{label} ──")
    win = MainWindow()
    win.show()
    QTest.qWaitForWindowExposed(win)
    practice = win.practice()
    card = practice.overlay.card()
    mix = win.page("mix")
    win.resize(1280, 720)
    win.start_practice()
    wait_ms(400)
    check(card_ok(win, card), f"1280×720{label}：準備卡片（只有「用範例」）文字沒被擠扁、按鈕完整")
    win.grab().save(str(SHOTS / f"size{label.strip()}_prep_load.png"))
    QTest.mouseClick(card.action_buttons["use_example"], Qt.MouseButton.LeftButton)
    wait_until(mix.is_audio_ready, 30000)
    wait_ms(400)
    check(card_ok(win, card), f"1280×720{label}：準備卡片（沒有按鈕）文字沒被切")
    QTest.mouseClick(mix._start_button, Qt.MouseButton.LeftButton)
    wait_ms(400)
    for w, h in ((1280, 720), (1060, 768)):
        if win.isMaximized():
            win.showNormal()
        win.resize(w, h)
        wait_ms(300)
        practice.controller.start()
        wait_ms(300)
        problems = []
        for i, step in enumerate(PRACTICE_STEPS):
            phases = ("open", "panel") if step.effect else ("step",)
            for phase in phases:
                if phase == "panel":
                    QTest.mouseClick(mix._stage_tabs._panel_btns[step.effect], Qt.MouseButton.LeftButton)
                wait_ms(450)
                rects = practice.overlay.highlight_rects()
                if not card_ok(win, card):
                    problems.append(f"{step.id}/{phase}：卡片 {card.geometry().getRect()}")
                if phase in ("open", "panel") and not rects:
                    problems.append(f"{step.id}/{phase}：沒有框")
                if phase == "panel":
                    ring = visible_rect(mix._workspace._panel_for(step.effect), win)
                    if ring is None:
                        problems.append(f"{step.id}：面板不在畫面裡")
                    for b in practice.bubbles.bubbles():
                        if ring is not None and (b.box.intersects(ring) or b.box.intersects(card.geometry())):
                            problems.append(f"{step.id}：氣泡 {b.box.getRect()} 蓋到面板或卡片")
                if step.id == "align" and len(practice.bubbles.bubbles()) != 1:
                    problems.append("align：人聲波形旁邊的氣泡沒畫出來")
                if phase == "panel" and step.bubbles and len(practice.bubbles.bubbles()) != 1:
                    problems.append(f"{step.id}：指著「引導教學模式」的氣泡沒畫出來")
                if i in (0, 1) or step.id in ("modify_eq", "done"):
                    win.grab().save(str(SHOTS / f"size{label.strip()}_{w}x{h}_{step.id}_{phase}.png"))
                if (step.id, phase) in (("align", "step"), ("eq", "panel")):  # 縮小：膠囊不擋東西
                    QTest.mouseClick(card.minimize_button, Qt.MouseButton.LeftButton)
                    wait_ms(300)
                    problems += [f"{step.id}/{phase} 縮小：{p}" for p in pill_problems(win, practice)]
                    win.grab().save(str(SHOTS / f"size{label.strip()}_{w}x{h}_{step.id}_{phase}_minimized.png"))
                    pill = practice.overlay.pill()
                    QTest.mouseClick(pill, Qt.MouseButton.LeftButton, pos=QPoint(pill.width() // 2, pill.height() // 2))
                    wait_ms(300)
                    if not card.isVisible():
                        problems.append(f"{step.id}/{phase}：點膠囊沒展開")
            if i < len(PRACTICE_STEPS) - 1:
                QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
                wait_ms(200)
        check(not problems, f"{w}×{h}{label}：九步（含面板打開前後）卡片都在視窗裡、按鈕完整、文字沒被切、框得到 {problems}")
        practice.abort()
    win.close()
    win.deleteLater()
    wait_ms(100)


def main() -> None:
    if "--offset" in sys.argv:
        make_app()
        settings = setup_settings()
        run_sizes(QApplication.instance(), settings, label=f"（字體 +{OFFSET}）")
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
