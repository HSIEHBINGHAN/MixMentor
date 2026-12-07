"""新手引導第 2 階段（2026-11-17）：第一次使用的完整導覽（真實主視窗）。在專案根目錄執行：
    python tools/onboarding_tour_test.py     (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

1. 建 MainWindow 不會自己跳歡迎提示（只有 main.py 會叫）；`maybe_prompt_onboarding()` → 歡迎提示
2. 稍後再說：什麼都不記、下次照樣問
3. 不再自動顯示：不再問，但手動照樣能開始
4. 卡片的 ✕：先關掉、不算完成（2026-11-17 使用者改的），下次啟動照樣問
5. 完成導覽：一步一步走完（使用者自己用真的滑鼠載入範例、按「開始混音」、點分頁、開 AI），記成完成；「開始混音實戰教學」
   接著開始混音實戰教學（2026-11-30 起；實戰教學本身在 tools/practice_tutorial_test.py）
6. Step1 沒載入音訊時：「下一步」不能按、跳過也不會替使用者進到 Step2
7. 兩軌載入成功 → 自動到「開始混音」；按下去進到 Step2 → 自動到下一步
8. Step2 的框都框在對的元件上、卡片在視窗裡、不壓到框
9. 中途結束導覽不影響播放和混音（參數完全一樣）；導覽本身不改任何混音參數
＋ 導覽開始時已經在混音工作區：不拉回 Step1；關 App 時導覽中途結束不記成完成；引導教學模式不受影響
用暫存 ini（不碰使用者的設定、金鑰）、暫存專案資料夾；截圖存到 %TEMP%\\mixmentor_onboarding_tour。
"""
import os
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
SHOTS = Path(tempfile.gettempdir()) / "mixmentor_onboarding_tour"
SHOTS.mkdir(exist_ok=True)
TMP = Path(tempfile.mkdtemp(prefix="mixmentor_onboarding_tour_"))
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ.pop("OPENROUTER_API_KEY", None)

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

from PySide6.QtCore import QEventLoop, QRect, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ui import theme  # noqa: E402

FAKE_KEY = "sk-or-v1-0123456789abcdef0123456789abcdef"  # 假的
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


def run() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    font = QFont(theme.FONT_FAMILY)
    font.setPixelSize(theme.fs(14))
    app.setFont(font)

    from ui import project_store
    from ui.main_window import MainWindow
    from ui.tutorial import SETTINGS_KEY as GUIDED_KEY
    from ui.tutorial_content import (
        ALREADY_IN_STEP2_NOTE, ONBOARDING_STEPS, REQUIRES_NOTES, SETTINGS_AUTO_PROMPT_DISABLED,
        SETTINGS_COMPLETED_VERSION, CONDITION_IN_STEP2, WELCOME_BODY, WELCOME_TITLE, validate_steps,
    )
    from ui.tutorial_overlay import RING_PAD, visible_rect

    project_store.PROJECTS_DIR = TMP / "projects"
    project_store.PROJECTS_DIR.mkdir(exist_ok=True)
    settings = QtCore.QSettings("MixMentor", "MixMentor")
    settings.setValue("master_volume", 0)          # 播放不出聲
    settings.setValue("openrouter_api_key", FAKE_KEY)
    settings.setValue(GUIDED_KEY, False)
    settings.sync()

    def reset_onboarding() -> None:
        settings.remove(SETTINGS_COMPLETED_VERSION)
        settings.remove(SETTINGS_AUTO_PROMPT_DISABLED)
        settings.sync()

    check(not validate_steps(ONBOARDING_STEPS) and len(ONBOARDING_STEPS) == 8, f"導覽 {len(ONBOARDING_STEPS)} 步、步驟表沒問題")

    win = MainWindow()
    win.resize(1440, 900)
    win.show()
    QTest.qWaitForWindowExposed(win)
    wait_ms(400)
    tour = win.onboarding()
    ctrl, overlay = tour.controller, tour.overlay
    card = overlay.card()
    mix = win.page("mix")

    def card_clear_of_rings() -> bool:
        box = card.geometry()
        inside = win.rect().contains(box)
        clear = all(not box.intersects(r.adjusted(-RING_PAD, -RING_PAD, RING_PAD, RING_PAD))
                    for r in overlay.highlight_rects())
        return inside and clear

    def expect_rects(names: list[str]) -> tuple[bool, list]:
        wait_ms(250)
        want = [visible_rect(win.tutorial_target(n), win) for n in names]
        got = overlay.highlight_rects()
        return (None not in want and sorted(map(QRect.getRect, got)) == sorted(map(QRect.getRect, want))), got

    print("── 1～3. 歡迎提示 ──")
    check(tour.welcome_dialog() is None and not tour.is_running(), "建 MainWindow 不會自己跳歡迎提示（測試、自我檢查不會被擋住）")
    check(win.maybe_prompt_onboarding(), "第一次啟動（main.py 呼叫）：跳出歡迎提示")
    dlg = tour.welcome_dialog()
    wait_ms(200)
    texts =[w.text() for w in (dlg.start_button, dlg.later_button, dlg.never_button)]
    from PySide6.QtWidgets import QLabel
    label_texts = " ".join(lab.text() for lab in dlg.findChildren(QLabel))
    check(dlg.isVisible() and WELCOME_TITLE in label_texts and WELCOME_BODY in label_texts
          and texts == ["開始導覽", "稍後再說", "不再自動顯示"], f"標題、內容、三個按鈕 {texts}")
    dlg.grab().save(str(SHOTS / "01_welcome.png"))
    check(not win.maybe_prompt_onboarding(), "提示開著時再叫一次：不會多跳一個")
    QTest.mouseClick(dlg.later_button, Qt.MouseButton.LeftButton)
    wait_ms(150)
    check(tour.welcome_dialog() is None and not tour.is_running() and settings.value(SETTINGS_COMPLETED_VERSION) is None
          and settings.value(SETTINGS_AUTO_PROMPT_DISABLED) is None, "稍後再說：關掉、什麼都不記")
    check(win.maybe_prompt_onboarding(), "下次啟動照樣問")
    QTest.mouseClick(tour.welcome_dialog().never_button, Qt.MouseButton.LeftButton)
    wait_ms(150)
    check(settings.value(SETTINGS_AUTO_PROMPT_DISABLED, False, type=bool) and not win.maybe_prompt_onboarding()
          and not tour.is_running(), "不再自動顯示：記下來、之後不會自動問")
    check(win.start_onboarding() and tour.is_running() and overlay.is_showing(), "按過「不再自動顯示」照樣可以手動開始導覽")
    ctrl.abort()
    reset_onboarding()

    print("\n── 4. ✕ 先關掉（不算完成；2026-11-17 使用者改的） ──")
    win.maybe_prompt_onboarding()
    QTest.mouseClick(tour.welcome_dialog().start_button, Qt.MouseButton.LeftButton)
    wait_ms(300)
    check(tour.is_running() and ctrl.index() == 0 and overlay.is_showing() and overlay.highlight_rects() == []
          and card.title_label.text() == "認識 MixMentor" and card.progress_label.text() == "1 / 8",
          "開始導覽 → 第 1 步「認識 MixMentor」（1 / 8，純文字卡片）")
    win.grab().save(str(SHOTS / "02_step1_intro.png"))
    QTest.mouseClick(card.close_button, Qt.MouseButton.LeftButton)
    wait_ms(100)
    check(not tour.is_running() and not overlay.is_showing() and settings.value(SETTINGS_COMPLETED_VERSION) is None,
          "✕：先關掉、不記成完成")
    check(win.maybe_prompt_onboarding(), "下次啟動照樣問")
    QTest.mouseClick(tour.welcome_dialog().later_button, Qt.MouseButton.LeftButton)
    wait_ms(100)
    reset_onboarding()

    print("\n── 5～8. 完整走一次 ──")
    guided_before = settings.value(GUIDED_KEY, False, type=bool)
    win.maybe_prompt_onboarding()
    QTest.mouseClick(tour.welcome_dialog().start_button, Qt.MouseButton.LeftButton)
    wait_ms(200)
    QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
    wait_ms(300)
    check(ctrl.current_step().id == "choose_audio" and win.current_page() == "mix" and mix.current_step() == 0,
          "第 2 步「選擇音訊」：切到開始混音頁的 Step1")
    ok, got = expect_rects(["mix.import_instrumental", "mix.import_vocal", "mix.example"])
    check(ok and card_clear_of_rings(), f"框住三張卡片（匯入伴奏、匯入人聲、使用範例）：{[r.getRect() for r in got]}")
    check(not card.next_button.isEnabled() and not card.next_button.isVisibleTo(card) and card.wait_label.isVisible()
          and not ctrl.next(), "還沒載入音訊：「下一步」不能按、不顯示（有提示）")
    win.grab().save(str(SHOTS / "03_choose_audio.png"))
    QTest.mouseClick(card.skip_button, Qt.MouseButton.LeftButton)
    wait_ms(300)
    check(ctrl.current_step().id == "start_mixing" and not mix._start_button.isEnabled()
          and not card.next_button.isEnabled() and mix.current_step() == 0,
          "跳過「選擇音訊」→「開始混音」：按鈕是灰的、「下一步」不能按、沒有替使用者進 Step2")
    QTest.mouseClick(mix._start_button, Qt.MouseButton.LeftButton)
    wait_ms(200)
    check(mix.current_step() == 0 and ctrl.current_step().id == "start_mixing", "沒有音訊時按「開始混音」：還在 Step1")
    QTest.mouseClick(card.skip_button, Qt.MouseButton.LeftButton)
    wait_ms(300)
    check(ctrl.current_step().id == "tracks" and mix.current_step() == 0 and overlay.highlight_rects() == []
          and REQUIRES_NOTES[CONDITION_IN_STEP2] in card.body_label.text(),
          "再跳過 →「音軌與播放」：還在 Step1、不畫框、卡片說明要先進混音工作區")
    QTest.mouseClick(card.back_button, Qt.MouseButton.LeftButton)
    QTest.mouseClick(card.back_button, Qt.MouseButton.LeftButton)
    wait_ms(300)
    check(ctrl.current_step().id == "choose_audio", "上一步兩次 → 回到「選擇音訊」")

    QTest.mouseClick(mix._example_button, Qt.MouseButton.LeftButton)  # 使用者自己選範例
    check(wait_until(lambda: ctrl.current_step() is not None and ctrl.current_step().id == "start_mixing", 30000)
          and mix.is_audio_ready(), "兩軌載入成功 → 自動到「開始混音」")
    ok, got = expect_rects(["mix.start_button"])
    check(ok and card_clear_of_rings() and card.next_button.isEnabled() is False and mix._start_button.isEnabled(),
          "框住「開始混音」按鈕（可以按了）、卡片不壓到")
    win.grab().save(str(SHOTS / "04_start_mixing.png"))
    QTest.mouseClick(mix._start_button, Qt.MouseButton.LeftButton)  # 使用者自己按
    check(wait_until(lambda: ctrl.current_step() is not None and ctrl.current_step().id == "tracks", 10000)
          and mix.current_step() == 1, "按「開始混音」進到 Step2 → 自動到「音軌與播放」")
    ws = mix._workspace
    state_before = ws.get_state()
    ok, got = expect_rects(["mix.instrumental_track", "mix.vocal_track", "mix.transport"])
    check(ok and card_clear_of_rings() and REQUIRES_NOTES[CONDITION_IN_STEP2] not in card.body_label.text(),
          f"框住伴奏、人聲兩軌和播放列：{[r.getRect() for r in got]}")
    win.grab().save(str(SHOTS / "05_tracks.png"))
    QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
    wait_ms(200)
    ok, got = expect_rects(["mix.tab_eq"])
    check(ctrl.current_step().id == "effects" and ok and card_clear_of_rings(), "「認識效果器」：框住「刪減EQ」分頁")
    win.grab().save(str(SHOTS / "06_effects.png"))
    QTest.mouseClick(mix._stage_tabs._panel_btns["eq"], Qt.MouseButton.LeftButton)  # 使用者自己點開
    wait_ms(300)
    check(ws._eq_panel.isVisible() and ctrl.current_step().id == "effects" and card_clear_of_rings(),
          "使用者點開刪減EQ：面板打開、導覽留在這一步、卡片還是不壓到框")
    QTest.mouseClick(mix._stage_tabs._panel_btns["eq"], Qt.MouseButton.LeftButton)
    QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
    wait_ms(200)
    ok, got = expect_rects(["mix.ai_button"])
    check(ctrl.current_step().id == "ai" and ok, "「認識 AI 助理」：框住右下角「AI」按鈕")
    win.grab().save(str(SHOTS / "07_ai.png"))
    QTest.mouseClick(mix._ai_button, Qt.MouseButton.LeftButton)  # 使用者自己打開
    wait_ms(300)
    panel_rect = visible_rect(mix._ai_panel, win)
    check(overlay.highlight_rects() == [panel_rect] and not settings.value("ai_privacy_ack", False, type=bool),
          "打開 AI 助理（按鈕收起來）→ 改框對話視窗；導覽沒有替使用者按「了解」")
    QTest.mouseClick(mix._ai_panel.close_button, Qt.MouseButton.LeftButton)
    QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
    wait_ms(200)
    ok, got = expect_rects(["mix.save_button", "mix.export_button"])
    check(ctrl.current_step().id == "save_export" and ok and card_clear_of_rings(), "「儲存與匯出」：框住 💾、📤 兩個按鈕")
    win.grab().save(str(SHOTS / "08_save_export.png"))
    win.resize(1060, 768)
    wait_ms(300)
    ok, got = expect_rects(["mix.save_button", "mix.export_button"])
    check(ok and card_clear_of_rings(), "視窗縮到 1060×768：框跟著移、卡片還在視窗裡")
    win.resize(1440, 900)
    wait_ms(300)
    QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
    wait_ms(200)
    # 2026-11-25 使用者要求：最後一步的「完成」「前往混音教學」改成「先不用」「開始混音實戰教學」
    go = card.action_buttons.get("start_practice")
    check(ctrl.current_step().id == "done" and card.next_button.text() == "先不用" and go is not None
          and go.text() == "開始混音實戰教學" and overlay.highlight_rects() == [],
          "最後一步：「先不用」＋「開始混音實戰教學」")
    later = card.next_button
    check(go is not None and later.geometry().right() < go.geometry().left()
          and "qlineargradient" in go.styleSheet()
          and "qlineargradient" not in later.styleSheet(),
          "「開始混音實戰教學」是主要按鈕（紫色漸層、最右邊），「先不用」是外框、在它左邊")
    check(all(b.isVisible() and b.width() >= b.sizeHint().width() and card.rect().contains(b.geometry().translated(
              b.parentWidget().mapTo(card, QtCore.QPoint(0, 0))))
              for b in (card.back_button, later, go) if b is not None),
          "三顆按鈕都完整顯示、在卡片裡")
    # 2026-11-19 使用者要求：最後一步在側邊欄「引導教學模式」旁邊加同款提示氣泡「可以在此開關提示」
    wait_ms(200)
    bubbles = tour.bubbles
    toggle = win.sidebar._guided_tutorial_checkbox
    placed = bubbles.bubbles()
    toggle_rect = visible_rect(toggle, win)
    b = placed[0] if placed else None
    check(len(placed) == 1 and b.ring == toggle_rect and not settings.value(GUIDED_KEY, False, type=bool),
          "最後一步：側邊欄「引導教學模式」旁邊有一個提示氣泡、指著核取方塊（引導教學模式關著也畫）")
    from ui.tutorial_content import ONBOARDING_STEPS as _steps
    check(_steps[-1].bubbles == (("sidebar.guided_tutorial", "可以在此開關提示"),), "氣泡的文字：「可以在此開關提示」")
    layer = bubbles.layer()
    check(b is not None and win.rect().contains(b.box) and not b.box.intersects(card.geometry())
          and not b.box.intersects(toggle_rect) and win.childAt(toggle_rect.center()) is toggle,
          f"氣泡在視窗裡、不蓋到核取方塊（點得到）、導覽卡片讓開它 {b.box.getRect() if b else None}")
    from ui.tutorial_hints import BUBBLE_ALPHA, _HintLayer
    check(isinstance(layer, _HintLayer) and 0 < BUBBLE_ALPHA < 1, "跟引導教學模式的提示同款（同一種圖層、半透明）")
    win.grab().save(str(SHOTS / "09_done.png"))
    QTest.mouseClick(toggle, Qt.MouseButton.LeftButton, pos=QtCore.QPoint(8, toggle.height() // 2))  # 照著氣泡勾一下
    wait_ms(250)
    check(settings.value(GUIDED_KEY, False, type=bool) and tour.is_running() and len(bubbles.bubbles()) == 1
          and win.hints().bubbles() == [], "照著氣泡勾「引導教學模式」：勾得到、導覽留在最後一步、氣泡還在（常駐提示導覽中不畫）")
    QTest.mouseClick(toggle, Qt.MouseButton.LeftButton, pos=QtCore.QPoint(8, toggle.height() // 2))
    wait_ms(150)
    win.sidebar.set_collapsed(True, animate=False)
    wait_ms(250)
    check(bubbles.bubbles() == [] and overlay.is_showing(), "側邊欄收合（核取方塊藏起來）：氣泡不畫，卡片照舊")
    win.sidebar.set_collapsed(False, animate=False)
    wait_ms(250)
    check(len(bubbles.bubbles()) == 1, "展開：氣泡回來")
    # 點一下氣泡＝關掉（2026-11-19 使用者要求，跟常駐提示一樣）
    b = bubbles.bubbles()[0]
    check(win.childAt(b.box.center()) is layer, "氣泡點得到")
    QTest.mouseClick(layer, Qt.MouseButton.LeftButton, pos=b.box.center())
    wait_ms(200)
    check(bubbles.bubbles() == [] and tour.is_running() and ctrl.current_step().id == "done" and overlay.is_showing()
          and win.childAt(b.box.center()) is not layer, "點氣泡：氣泡關掉、導覽留在最後一步、那裡不再擋滑鼠")
    QTest.mouseClick(card.back_button, Qt.MouseButton.LeftButton)
    wait_ms(200)
    check(ctrl.current_step().id == "save_export" and bubbles.bubbles() == [] and not layer.isVisible(),
          "上一步（儲存與匯出）：沒有這個氣泡")
    check(card.next_button.text() == "下一步 ›" and card.action_buttons == {}
          and "qlineargradient" in card.next_button.styleSheet()
          and card.next_button.geometry().left() > card.back_button.geometry().right(),
          "上一步：按鈕回到「下一步 ›」（紫色漸層、最右邊）")
    QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
    wait_ms(200)
    check(len(bubbles.bubbles()) == 1, "再回到最後一步：氣泡又出現")
    QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
    wait_ms(100)
    check(not tour.is_running() and not overlay.is_showing() and settings.value(SETTINGS_COMPLETED_VERSION, 0, type=int) == 1
          and not win.maybe_prompt_onboarding() and win.current_page() == "mix",
          "按「先不用」：收起來、記成完成、不再自動問、留在原本的頁面")
    check(bubbles.bubbles() == [] and not bubbles.layer().isVisible() and not bubbles._timer.isActive(),
          "按「先不用」：提示氣泡也收起來、計時器停了")
    check(ws.get_state() == state_before, "整個導覽沒有改任何混音參數（音量、效果器、處理順序…）")
    check(settings.value(GUIDED_KEY, False, type=bool) == guided_before and settings.value("openrouter_api_key") == FAKE_KEY,
          "引導教學模式、金鑰都沒被動到")

    print("\n── 開始混音實戰教學 ──")
    win.start_onboarding()
    ctrl.start(len(ONBOARDING_STEPS) - 1)
    wait_ms(200)
    win.go_to("tutorial")
    wait_ms(100)
    QTest.mouseClick(card.action_buttons["start_practice"], Qt.MouseButton.LeftButton)
    wait_ms(300)
    practice = win.practice()
    check(not tour.is_running() and practice.is_running() and practice.controller.index() == 0
          and win.current_page() == "mix" and settings.value(SETTINGS_COMPLETED_VERSION, 0, type=int) == 1
          and not overlay.is_showing() and practice.overlay.is_showing(),
          "「開始混音實戰教學」（2026-11-30 起）：結束導覽（記成完成）、切到混音頁、開始實戰教學第 1 步")
    check(ws.get_state() == state_before, "開始實戰教學沒有改任何混音參數")

    print("\n── 已經在混音工作區時開始導覽 ──")
    win.go_to("mix")
    win.start_onboarding()
    QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
    wait_ms(300)
    check(ctrl.current_step().id == "choose_audio" and mix.current_step() == 1 and card.body_label.text() == ALREADY_IN_STEP2_NOTE
          and card.next_button.isEnabled() and overlay.highlight_rects() == [],
          "「選擇音訊」：不拉回 Step1，顯示「你已經在混音工作區了」，可以直接下一步")
    win.grab().save(str(SHOTS / "10_already_in_step2.png"))
    QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
    wait_ms(300)
    check(ctrl.current_step().id == "start_mixing" and mix.current_step() == 1 and card.next_button.isEnabled(),
          "「開始混音」也一樣（沒有被自動跳過，使用者看得到說明）")

    print("\n── 9. 中途結束不影響播放和混音 ──")
    ws._engine.master_volume = 0.0
    ws._on_play_toggle(True)
    wait_ms(400)
    playing = ws._engine.is_playing()
    if not playing:
        print("  [SKIP] 開不了輸出裝置，略過「播放中」的檢查")
    state = ws.get_state()
    QTest.mouseClick(card.close_button, Qt.MouseButton.LeftButton)
    wait_ms(300)
    check(not tour.is_running() and (not playing or ws._engine.is_playing()) and ws.get_state() == state
          and mix.current_step() == 1, "✕ 結束導覽：播放照樣在播、混音參數完全一樣、還在 Step2")
    ws._on_play_toggle(False)

    print("\n── 開發者視窗的「重置新手教學」 ──")
    settings.setValue(SETTINGS_COMPLETED_VERSION, 1)
    settings.sync()
    win._open_developer_window()
    dev = win._developer_window
    wait_ms(200)
    dev.refresh()
    check(dev._onboarding_btn.isEnabled() and "已完成" in dev._onboarding_label.text(),
          f"開發者視窗有「重置新手教學」，顯示目前的紀錄（{dev._onboarding_label.text()}）")
    others = {k: settings.value(k) for k in settings.allKeys() if not k.startswith("onboarding_")}
    QTest.mouseClick(dev._onboarding_btn, Qt.MouseButton.LeftButton)
    wait_ms(300)
    reset_dlg = tour.welcome_dialog()
    check(settings.value(SETTINGS_COMPLETED_VERSION) is None and reset_dlg is not None and reset_dlg.isVisible()
          and "還沒完成" in dev._onboarding_label.text(), "按下去：紀錄清掉、馬上跳出歡迎提示（不用重開 App）")
    check({k: settings.value(k) for k in settings.allKeys() if not k.startswith("onboarding_")} == others,
          "其他設定（引導教學模式、金鑰、主音量…）都沒變")
    QTest.mouseClick(reset_dlg.start_button, Qt.MouseButton.LeftButton)
    wait_ms(200)
    QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
    wait_ms(200)
    dev.refresh()
    check(tour.is_running() and "進行中" in dev._onboarding_label.text(), f"導覽進行中：{dev._onboarding_label.text()}")
    QTest.mouseClick(dev._onboarding_btn, Qt.MouseButton.LeftButton)
    wait_ms(300)
    check(not tour.is_running() and settings.value(SETTINGS_COMPLETED_VERSION) is None
          and tour.welcome_dialog() is not None and not overlay.is_showing(),
          "導覽進行中按：中途的導覽收起來（不記成完成）、重新跳出歡迎提示")
    QTest.mouseClick(tour.welcome_dialog().later_button, Qt.MouseButton.LeftButton)
    wait_ms(100)
    win._close_developer_window()

    print("\n── 關 App 時導覽中途結束 ──")
    reset_onboarding()
    win.start_onboarding()
    QTest.mouseClick(card.next_button, Qt.MouseButton.LeftButton)
    wait_ms(100)
    timer = overlay._timer
    win.close()
    wait_ms(200)
    check(not tour.is_running() and settings.value(SETTINGS_COMPLETED_VERSION) is None and not timer.isActive(),
          "關 App：導覽結束但不記成完成、定位計時器停了")
    win.deleteLater()
    wait_ms(100)


def main() -> None:
    run()
    print(f"\n截圖：{SHOTS}")
    if _fails:
        print(f"\n❌ {len(_fails)} 項失敗")
        for f in _fails:
            print("   -", f)
        sys.exit(1)
    print("\n✅ 全部通過")


if __name__ == "__main__":
    main()
