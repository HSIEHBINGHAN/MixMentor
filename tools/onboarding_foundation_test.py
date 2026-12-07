"""新手引導第 1 階段（2026-11-17）：步驟控制、設定、教學卡片＋框。在專案根目錄執行：
    python tools/onboarding_foundation_test.py     (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

A. `TutorialController`：開始、下一步、上一步、跳過這一步（不管條件）、跳過整套、完成、中途結束、重新開始、條件擋住下一步。
B. 設定：只動 `onboarding_completed_version`／`onboarding_auto_prompt_disabled` 兩個 key；「稍後再說」不記、
   「不再自動顯示」還是能手動開始、導覽升版會再問；`guided_tutorial`、OpenRouter 金鑰（假的）、其他設定都不動。
C. 跟引導教學模式互不影響。
D. `TutorialOverlay`（真實視窗）：框住目標、卡片不壓到目標、在視窗裡、目標在四個角也一樣；框不擋滑鼠；按鈕發訊號；
   目標藏起來／捲出去／被刪掉不會壞、改成純文字卡片；視窗縮放跟著移；重複顯示不會多一份；收起來計時器停。
全部用暫存 ini，不碰使用者的設定。截圖存到 %TEMP%\\mixmentor_onboarding。
"""
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QEventLoop, QPoint, QSettings, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget  # noqa: E402

from ui import theme  # noqa: E402
from ui.tutorial import SETTINGS_KEY as GUIDED_KEY  # noqa: E402
from ui.tutorial import TutorialMode  # noqa: E402
from ui.tutorial_content import (  # noqa: E402
    CONDITION_AUDIO_READY, ONBOARDING_STEPS, SETTINGS_AUTO_PROMPT_DISABLED, SETTINGS_COMPLETED_VERSION, TourStep,
    validate_steps,
)
from ui.tutorial_controller import REASON_FINISHED, REASON_SKIPPED, TutorialController  # noqa: E402
from ui.tutorial_overlay import EDGE_MARGIN, RING_PAD, TutorialOverlay, place_box, visible_rect  # noqa: E402

SHOTS = Path(tempfile.gettempdir()) / "mixmentor_onboarding"
TMP = Path(tempfile.mkdtemp(prefix="mixmentor_onboarding_"))
FAKE_KEY = "sk-or-v1-0123456789abcdef0123456789abcdef"  # 假的
_fails: list[str] = []

STEPS = (
    TourStep("intro", "認識", "第一步的說明"),
    TourStep("load", "選擇音訊", "第二步", wait_for=CONDITION_AUDIO_READY, wait_hint="先載入兩軌"),
    TourStep("tracks", "音軌", "第三步"),
    TourStep("done", "完成", "最後一步", actions=(("open_tutorial", "前往混音教學"),)),
)


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def wait_ms(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def temp_settings(name: str) -> QSettings:
    path = TMP / f"{name}.ini"
    path.unlink(missing_ok=True)
    return QSettings(str(path), QSettings.Format.IniFormat)


def part_a() -> None:
    print("── A. 步驟控制 ──")
    check(not validate_steps(STEPS), "測試用步驟表沒問題")
    check(validate_steps((TourStep("a", "t", "b"), TourStep("a", "t", "b"))) != []
          and validate_steps((TourStep("x", "t", "b", wait_for="nope", wait_hint="h"),)) != []
          and validate_steps((TourStep("x", "t", "b", wait_for=CONDITION_AUDIO_READY),)) != [],
          "檢查得出：ID 重複、不認得的條件、有條件沒提示")
    check(not validate_steps(ONBOARDING_STEPS), f"App 的步驟表（目前 {len(ONBOARDING_STEPS)} 步，第 2 階段填）沒問題")

    ready = {"audio": False}
    ctrl = TutorialController(STEPS, settings=temp_settings("a"),
                              condition_checker=lambda c: ready["audio"] if c == CONDITION_AUDIO_READY else True)
    events: list = []
    ctrl.started.connect(lambda: events.append("started"))
    ctrl.step_changed.connect(lambda i, s: events.append((i, s.id)))
    ctrl.completed.connect(lambda r: events.append(("completed", r)))
    ctrl.cancelled.connect(lambda: events.append("cancelled"))

    check(not ctrl.is_running() and ctrl.index() == -1 and ctrl.current_step() is None
          and not ctrl.next() and not ctrl.back() and not ctrl.skip_step(), "還沒開始：下一步／上一步／跳過都沒反應")
    check(ctrl.start() and ctrl.is_running() and ctrl.index() == 0 and events == ["started", (0, "intro")],
          "開始 → 第 1 步，發 started＋step_changed")
    check(not ctrl.back() and ctrl.index() == 0, "第 1 步按上一步：不動")
    check(ctrl.next() and ctrl.index() == 1, "下一步 → 第 2 步")
    check(not ctrl.condition_met() and not ctrl.next() and ctrl.index() == 1, "第 2 步有條件（兩軌沒載入）：下一步擋住")
    ready["audio"] = True
    check(ctrl.condition_met() and ctrl.next() and ctrl.index() == 2, "條件達成 → 可以下一步")
    check(ctrl.back() and ctrl.index() == 1, "上一步 → 回第 2 步")
    ready["audio"] = False
    check(ctrl.skip_step() and ctrl.index() == 2 and ctrl.skipped_steps() == ["load"],
          "跳過這一步：不管條件直接到下一步，記下跳過了哪一步")
    ctrl.next()
    check(ctrl.index() == 3 and ctrl.current_step().actions, "到最後一步（有「前往混音教學」）")
    events.clear()
    check(ctrl.next() and not ctrl.is_running() and events == [("completed", REASON_FINISHED)] and ctrl.is_completed(),
          "最後一步按「完成」→ 結束、發 completed(finished)、記成完成")

    ctrl2 = TutorialController(STEPS, settings=temp_settings("a2"))
    events2: list = []
    ctrl2.completed.connect(lambda r: events2.append(r))
    ctrl2.cancelled.connect(lambda: events2.append("cancelled"))
    ctrl2.start()
    ctrl2.next()
    check(ctrl2.start(2) and ctrl2.index() == 2 and ctrl2.skipped_steps() == [], "導覽中再開始一次：從指定步驟重來，不會多一份")
    ctrl2.abort()
    check(not ctrl2.is_running() and events2 == ["cancelled"] and not ctrl2.is_completed(),
          "中途結束（關 App）：發 cancelled、不記成完成")
    ctrl2.start()
    ctrl2.skip_all()
    check(events2 == ["cancelled", REASON_SKIPPED] and ctrl2.is_completed(), "跳過整套導覽：發 completed(skipped)、記成完成")
    ctrl2.start()
    for _ in range(3):
        ctrl2.skip_step()
    check(ctrl2.index() == 3, "一路跳過到最後一步")
    ctrl2.skip_step()
    check(not ctrl2.is_running() and events2[-1] == REASON_FINISHED, "最後一步也跳過＝完成")
    check(not TutorialController((), settings=temp_settings("a3")).start(), "沒有步驟：開始不了（不會壞）")


def part_b() -> None:
    print("\n── B. 設定 ──")
    s = temp_settings("b")
    s.setValue(GUIDED_KEY, True)
    s.setValue("openrouter_api_key", FAKE_KEY)
    s.setValue("master_volume", 65)
    s.setValue("last_page", "mix")
    s.sync()
    before = {k: s.value(k) for k in s.allKeys()}
    ctrl = TutorialController(STEPS, settings=s)
    check(ctrl.should_auto_prompt() and not ctrl.is_completed() and ctrl.completed_version() == 0, "全新：要自動問")
    ctrl.postpone()
    check(ctrl.should_auto_prompt() and set(s.allKeys()) == set(before), "「稍後再說」：什麼都不記、下次照樣問")
    ctrl.set_auto_prompt_disabled(True)
    check(not ctrl.should_auto_prompt() and ctrl.auto_prompt_disabled() and not ctrl.is_completed(),
          "「不再自動顯示」：不自動問、但不算完成")
    check(ctrl.start(), "按過「不再自動顯示」照樣可以手動開始")
    ctrl.finish()
    check(s.value(SETTINGS_COMPLETED_VERSION, 0, type=int) == 1 and not ctrl.should_auto_prompt(), "完成 → 記下版本 1")
    newer = TutorialController(STEPS, settings=s, version=2)
    newer.set_auto_prompt_disabled(False)
    check(not newer.is_completed() and newer.should_auto_prompt(), "導覽內容升到第 2 版：看過第 1 版的人會再被問")
    after = {k: s.value(k) for k in s.allKeys()}
    added = set(after) - set(before)
    unchanged = all(after.get(k) == v for k, v in before.items())
    check(added == {SETTINGS_COMPLETED_VERSION, SETTINGS_AUTO_PROMPT_DISABLED} and unchanged,
          f"只多了兩個 key（{sorted(added)}），引導教學模式／金鑰／其他設定都沒變")
    s.setValue(SETTINGS_COMPLETED_VERSION, "壞掉")
    check(TutorialController(STEPS, settings=s).completed_version() == 0, "存的版本壞掉 → 當作 0（不會壞）")
    s.setValue(SETTINGS_COMPLETED_VERSION, 1)
    newer.set_auto_prompt_disabled(True)
    check(ctrl.status_text().startswith("已完成"), f"狀態文字：{ctrl.status_text()}")
    ctrl.reset_progress()
    after_reset = {k: s.value(k) for k in s.allKeys()}
    check(after_reset == before and ctrl.should_auto_prompt() and ctrl.status_text() == "還沒完成（下次啟動會問）",
          "重置新手教學：只刪導覽的兩個 key，其他設定跟一開始一模一樣、又會自動問")


def part_c() -> None:
    print("\n── C. 跟引導教學模式互不影響 ──")
    s = temp_settings("c")
    mode = TutorialMode(s)
    ctrl = TutorialController(STEPS, settings=s)
    mode.set_enabled(True)
    check(ctrl.should_auto_prompt() and not ctrl.is_running(), "打開引導教學模式：導覽狀態不變")
    ctrl.start()
    ctrl.skip_all()
    check(mode.is_enabled() and s.value(GUIDED_KEY, False, type=bool), "跳過／完成導覽：引導教學模式照樣開著")
    mode.set_enabled(False)
    check(ctrl.is_completed() and not ctrl.should_auto_prompt(), "關掉引導教學模式：導覽紀錄不變")


def make_host():
    host = QWidget()
    host.setObjectName("host")
    host.setStyleSheet(f"#host {{ background: {theme.BG_MAIN}; }}")
    host.resize(1000, 640)
    target = QPushButton("目標按鈕", host)
    target.setGeometry(440, 280, 120, 40)
    host.show()
    QTest.qWaitForWindowExposed(host)
    return host, target


def card_ok(overlay, host, target_rect=None) -> tuple[bool, str]:
    card = overlay.card().geometry()
    inside = host.rect().adjusted(EDGE_MARGIN - 1, EDGE_MARGIN - 1, 1 - EDGE_MARGIN, 1 - EDGE_MARGIN).contains(card)
    clear = target_rect is None or not card.intersects(target_rect.adjusted(-RING_PAD, -RING_PAD, RING_PAD, RING_PAD))
    return inside and clear, f"卡片 {card.getRect()}"


def part_d() -> None:
    print("\n── D. 教學卡片＋框（真實視窗） ──")
    SHOTS.mkdir(exist_ok=True)
    host, target = make_host()
    overlay = TutorialOverlay(host)
    clicks: list[str] = []
    overlay.back_requested.connect(lambda: clicks.append("back"))
    overlay.next_requested.connect(lambda: clicks.append("next"))
    overlay.skip_step_requested.connect(lambda: clicks.append("skip"))
    overlay.close_requested.connect(lambda: clicks.append("close"))
    overlay.action_requested.connect(lambda a: clicks.append(a))

    overlay.show_step(STEPS[1], 1, 4, [target], can_next=False)
    wait_ms(150)
    tr = visible_rect(target, host)
    rects = overlay.highlight_rects()
    ok, where = card_ok(overlay, host, tr)
    check(rects == [tr] and ok and overlay.is_showing(), f"框住目標 {tr.getRect()}、{where} 在視窗裡、不壓到目標")
    card = overlay.card()
    check(card.progress_label.text() == "2 / 4" and card.title_label.text() == "選擇音訊"
          and not card.next_button.isEnabled() and not card.next_button.isVisibleTo(card)
          and card.wait_label.isVisible() and card.wait_label.text() == "先載入兩軌",
          "卡片：2 / 4、標題、條件沒達成時「下一步」不能按也不顯示（2026-11-30）＋提示")
    small = [lab.text()[:8] for lab in card.findChildren(QLabel) if lab.text() and lab.font().pixelSize() not in (-1,)
             and lab.font().pixelSize() < theme.fs(14)]
    check(not small, "卡片的字 ≥ theme.fs(14)")
    hit = host.childAt(target.geometry().center())
    check(hit is target, f"框不擋滑鼠：目標中心點到的是目標本身（{type(hit).__name__ if hit else None}）")
    pressed: list = []
    target.clicked.connect(lambda: pressed.append(1))
    QTest.mouseClick(target, Qt.MouseButton.LeftButton)
    check(pressed == [1], "被框住的按鈕照樣按得到")
    host.grab().save(str(SHOTS / "overlay_center.png"))

    overlay.set_can_next(True)
    check(card.next_button.isEnabled() and card.next_button.isVisibleTo(card) and not card.wait_label.isVisible(),
          "條件達成：「下一步」出現、可以按、提示消失")
    for btn, name in ((card.next_button, "next"), (card.back_button, "back"), (card.skip_button, "skip"),
                      (card.close_button, "close")):
        QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
    check(clicks == ["next", "back", "skip", "close"], f"按鈕發訊號 {clicks}")
    overlay.show_step(STEPS[0], 0, 4, [target])
    check(not card.back_button.isEnabled() and not card.back_button.isVisibleTo(card) and card.skip_button.isVisible()
          and card.next_button.text() == "下一步 ›", "第 1 步：沒有「上一步」（不能按就不顯示）")
    overlay.show_step(STEPS[3], 3, 4, [])
    wait_ms(50)
    action = card.action_buttons.get("open_tutorial")
    check(card.next_button.text() == "完成" and not card.skip_button.isVisible() and action is not None,
          "最後一步：「完成」＋額外的「前往混音教學」、沒有「跳過這一步」")
    clicks.clear()
    QTest.mouseClick(action, Qt.MouseButton.LeftButton)
    check(clicks == ["open_tutorial"], "額外按鈕發 action_requested")
    ok, where = card_ok(overlay, host)
    check(overlay.highlight_rects() == [] and ok, f"沒有目標：不畫框、純文字卡片（{where}）")

    print("\n  目標在視窗邊緣")
    for name, geo in (("左上", (0, 0, 120, 40)), ("右上", (880, 0, 120, 40)), ("左下", (0, 600, 120, 40)),
                      ("右下", (880, 600, 120, 40)), ("很寬", (0, 250, 1000, 140))):
        target.setGeometry(*geo)
        overlay.show_step(STEPS[2], 2, 4, [target])
        wait_ms(60)
        ok, where = card_ok(overlay, host, visible_rect(target, host))
        check(ok, f"目標在{name}：{where} 在視窗裡、不壓到目標")
    target.setGeometry(440, 280, 120, 40)

    print("\n  找位置的成本（播放中也會跑，不能卡）")
    import time
    target.setGeometry(0, 0, host.width(), host.height() - 60)  # 幾乎佔滿：卡片哪裡都放不下，要掃全視窗＋試窄的寬度
    overlay.show_step(STEPS[2], 2, 4, [target])
    wait_ms(50)
    t0 = time.perf_counter()
    for _ in range(5):
        overlay._layout_key = None
        overlay.reposition()
    worst = (time.perf_counter() - t0) / 5 * 1000
    t0 = time.perf_counter()
    for _ in range(50):
        overlay.reposition()
    cached = (time.perf_counter() - t0) / 50 * 1000
    check(worst < 80 and cached < 3, f"最差（掃全視窗）{worst:.1f} ms、沒變的時候（每 100ms 那次）{cached:.2f} ms")
    ok, where = card_ok(overlay, host)
    check(ok, f"放不下也還在視窗裡（{where}）")
    target.setGeometry(440, 280, 120, 40)

    print("\n  目標不見了")
    overlay.show_step(STEPS[2], 2, 4, [target])
    target.hide()
    wait_ms(250)
    check(overlay.highlight_rects() == [] and overlay.is_showing(), "目標藏起來：框不見、卡片還在（純文字的位置）")
    target.show()
    wait_ms(250)
    check(len(overlay.highlight_rects()) == 1, "目標回來：框跟著回來")
    target.deleteLater()
    wait_ms(250)
    check(overlay.highlight_rects() == [] and overlay.is_showing(), "目標被刪掉：不會壞，框不見")

    print("\n  捲動區裡的目標、視窗縮放")
    scroll = QScrollArea(host)
    scroll.setGeometry(40, 40, 400, 300)
    content = QWidget()
    col = QVBoxLayout(content)
    inner = QPushButton("捲動區裡的按鈕")
    col.addSpacing(600)
    col.addWidget(inner)
    col.addSpacing(600)
    scroll.setWidget(content)
    scroll.show()
    overlay.show_step(STEPS[2], 2, 4, [inner])
    wait_ms(250)
    check(overlay.highlight_rects() == [], "目標捲在看不到的地方：不畫框（不會畫到捲動區外面）")
    scroll.ensureWidgetVisible(inner)
    wait_ms(250)
    rects = overlay.highlight_rects()
    vp = visible_rect(scroll.viewport(), host)
    check(len(rects) == 1 and vp.contains(rects[0]), "捲到看得到：框跟過去、在捲動區裡")
    host.resize(700, 480)
    wait_ms(250)
    ok, where = card_ok(overlay, host, overlay.highlight_rects()[0] if overlay.highlight_rects() else None)
    check(ok, f"視窗縮小：卡片跟著移、還在視窗裡（{where}）")

    print("\n  生命週期")
    for _ in range(5):
        overlay.show_step(STEPS[1], 1, 4, [inner])
    cards = [w for w in host.findChildren(QWidget) if w.objectName() == "tourCard"]
    highlights = [w for w in host.findChildren(QWidget) if w.objectName() == "tourHighlight"]
    check(len(cards) == 1 and len(highlights) == 1, "連續顯示 5 次：卡片、框各只有一個")
    overlay.hide()
    check(not overlay.is_showing() and not overlay._timer.isActive() and overlay.highlight_rects() == [],
          "收起來：卡片、框都藏起來、計時器停")
    overlay.shutdown()
    host.close()
    host.deleteLater()
    wait_ms(50)

    print("\n  位置計算（純函式）")
    from PySide6.QtCore import QRect, QSize
    bounds = QRect(0, 0, 1000, 600)
    box = place_box(QSize(300, 100), QRect(400, 100, 100, 40), bounds)
    check(box.top() > 140 and not box.intersects(QRect(400, 100, 100, 40)), "預設放在目標下面")
    box = place_box(QSize(300, 100), QRect(400, 540, 100, 40), bounds)
    check(box.bottom() < 540, "下面放不下 → 放上面")
    box = place_box(QSize(300, 100), None, bounds)
    check(box.bottom() == bounds.bottom() and abs(box.center().x() - bounds.center().x()) <= 1, "沒有目標 → 下方中間")
    huge = QRect(0, 0, 1000, 600)
    box = place_box(QSize(300, 100), huge, bounds)
    check(bounds.contains(box), "目標佔滿整個範圍：還是放在範圍裡（角落）")


def main() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    font = QFont(theme.FONT_FAMILY)
    font.setPixelSize(theme.fs(14))
    app.setFont(font)
    part_a()
    part_b()
    part_c()
    part_d()
    print(f"\n截圖：{SHOTS}")
    if _fails:
        print(f"\n❌ {len(_fails)} 項失敗")
        for f in _fails:
            print("   -", f)
        sys.exit(1)
    print("\n✅ 全部通過")


if __name__ == "__main__":
    main()
