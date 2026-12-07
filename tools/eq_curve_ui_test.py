"""兩種 EQ 的曲線編輯器（2026-10-26：拉桿取消、直接在曲線上操作）UI 測試。在專案根目錄執行：
    python tools/eq_curve_ui_test.py     (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

滑鼠事件直接送給曲線圖（QApplication.sendEvent，位置用 QPointF，不會有整數像素的捨入）：
1. 兩個 EQ 面板都沒有任何 QSlider；增益軸 ±12dB；刪減EQ（4 段）、修飾EQ（7 段，2026-12-06）的建議範圍色塊＋文字
   只在「引導教學模式」開著時顯示（側邊欄核取方塊 ↔ `ui.tutorial`，設定寫進暫存 ini，不碰使用者的 QSettings）
2. 滑鼠停在節點上 → 圖下方資訊列顯示名稱／Hz／±dB／Q；移開 → 操作提示
3. 拖曳：可以拖出原本的頻率範圍（鼻音拖到 2kHz）；拖向鄰居會停在「鄰居 ÷/× 1/6 八度」不會撞上；
   高通只能左右拖；最高 20kHz（44.1kHz 取樣率）；拖的時候引擎同步、資訊列顯示拖的那個
4. 滾輪（滑鼠停在節點上）：一格 Q ×1.05（敏感度偏低）、半格 ×√1.05、夾在 0.3~5.0；
   沒有「真的移到節點上」（捲頁時節點捲到游標底下）→ 不吃滾輪、Q 不變；高通沒有 Q → 不吃
5. 雙擊節點：增益歸零、Q 回預設、頻率不動
6. 存檔值清洗：順序錯／超出 20Hz~20kHz／NaN → 由低到高、不撞鄰居、回預設
7. 存專案（頻段在原本範圍外、Q 用滾輪調過）→ 重新開啟 → 還原
截圖存到 %TEMP%\\mixmentor_eq_curve。
"""
import json
import math
import shutil
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from PySide6.QtCore import QEvent, QPoint, QPointF, QSettings, Qt  # noqa: E402
from PySide6.QtGui import QFont, QFontMetrics, QMouseEvent, QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QSlider  # noqa: E402

from ui import project_store, theme  # noqa: E402
from ui.effects import ModifyEQParams, SurgicalEQParams  # noqa: E402
from ui.pages.mix_page import MixPage  # noqa: E402
from ui.sidebar import Sidebar  # noqa: E402
from ui.tutorial import tutorial_mode  # noqa: E402

SHOTS = Path(tempfile.gettempdir()) / "mixmentor_eq_curve"
R = 2.0 ** (1.0 / 6.0)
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


def _mouse(curve, etype, pos: QPointF, button=Qt.MouseButton.NoButton, buttons=Qt.MouseButton.NoButton) -> None:
    g = QPointF(curve.mapToGlobal(pos.toPoint()))
    QApplication.sendEvent(curve, QMouseEvent(etype, pos, g, button, buttons, Qt.KeyboardModifier.NoModifier))


def hover(curve, pos: QPointF) -> None:
    _mouse(curve, QEvent.Type.MouseMove, pos)


def node_pos(curve, key: str) -> QPointF:
    return curve._node_position(key, curve._plot_rect())


def point(curve, freq: float, gain: float) -> QPointF:
    rect = curve._plot_rect()
    return QPointF(curve._freq_to_x(freq, rect), curve._gain_to_y(gain, rect))


def drag(curve, key: str, freq: float, gain: float, steps: int = 8) -> None:
    left = Qt.MouseButton.LeftButton
    start = node_pos(curve, key)
    end = point(curve, freq, gain)
    _mouse(curve, QEvent.Type.MouseButtonPress, start, left, left)
    for i in range(1, steps + 1):
        p = QPointF(start.x() + (end.x() - start.x()) * i / steps, start.y() + (end.y() - start.y()) * i / steps)
        _mouse(curve, QEvent.Type.MouseMove, p, Qt.MouseButton.NoButton, left)
    _mouse(curve, QEvent.Type.MouseButtonRelease, end, left, Qt.MouseButton.NoButton)


def wheel(curve, pos: QPointF, delta: int) -> bool:
    ev = QWheelEvent(pos, QPointF(curve.mapToGlobal(pos.toPoint())), QPoint(0, 0), QPoint(0, delta),
                     Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(curve, ev)
    return ev.isAccepted()


def double_click(curve, pos: QPointF) -> None:
    left = Qt.MouseButton.LeftButton
    _mouse(curve, QEvent.Type.MouseButtonPress, pos, left, left)
    _mouse(curve, QEvent.Type.MouseButtonRelease, pos, left, Qt.MouseButton.NoButton)
    _mouse(curve, QEvent.Type.MouseButtonDblClick, pos, left, left)
    _mouse(curve, QEvent.Type.MouseButtonRelease, pos, left, Qt.MouseButton.NoButton)


def new_page() -> MixPage:
    page = MixPage()
    page.resize(1060, 720)
    page.show()
    QTest.qWaitForWindowExposed(page)
    return page


def run() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="mixmentor_eq_curve_"))
    SHOTS.mkdir(exist_ok=True)
    project_store.PROJECTS_DIR = tmp
    pages = []
    try:
        page = new_page()
        pages.append(page)
        page._on_pick_example()
        check(wait_until(lambda: all(page._audio[s] is not None for s in ("instrumental", "vocal"))), "範例音訊載入完成")
        page._on_start_mixing()
        QTest.qWait(150)
        ws, tabs = page._workspace, page._stage_tabs
        eq, meq = ws._eq_panel, ws._modify_eq_panel
        track = ws._engine._tracks["vocal"]
        sr = ws._engine.sample_rate

        print("\n[1] 沒有拉桿、增益軸 ±12dB")
        check(not eq.findChildren(QSlider) and not meq.findChildren(QSlider), "刪減EQ／修飾EQ 面板裡沒有任何 QSlider")
        for c in (eq._curve, meq._curve):
            r = c._plot_rect()
            check(c.GAIN_RANGE_DB == (-12.0, 12.0) and abs(c._gain_to_y(12.0, r) - r.top()) < 1e-9
                  and abs(c._gain_to_y(-12.0, r) - r.bottom()) < 1e-9 and abs(c._gain_to_y(0.0, r) - r.center().y()) < 1e-9,
                  f"{type(c).__name__}：增益軸 -12~+12dB、0dB 在正中間")

        print("\n[1b] 建議範圍色塊只在引導教學模式顯示")
        QTest.mouseClick(tabs._panel_btns["eq"], Qt.MouseButton.LeftButton)
        QTest.qWait(80)
        mode = tutorial_mode()
        mode._settings = QSettings(str(tmp / "tutorial.ini"), QSettings.Format.IniFormat)  # 不碰使用者的設定
        mode.set_enabled(False, persist=False)
        QTest.qWait(30)
        c = eq._curve
        off_top = c._plot_rect().top()
        img_off = c.grab().toImage()
        sidebar = Sidebar()
        sidebar.show()
        box = sidebar._guided_tutorial_checkbox
        check(not box.isChecked(), "教學模式關著：側邊欄核取方塊沒勾")
        QTest.mouseClick(box, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(9, box.height() // 2))
        QTest.qWait(50)
        on_top = c._plot_rect().top()
        img_on = c.grab().toImage()
        check(mode.is_enabled() and QSettings(str(tmp / "tutorial.ini"), QSettings.Format.IniFormat).value("guided_tutorial", type=bool),
              "勾側邊欄「引導教學模式」→ 教學模式開、存進設定")
        check(off_top == 12 and on_top == 44, f"關：繪圖區頂端 {off_top}（沒有標註、圖比較高）；開：{on_top}（上方留給標註）")
        y_probe = int(c._plot_rect().bottom() - 6)
        for hz, name in ((50.0, "多為無用噪音"), (120.0, "轟鳴"), (320.0, "混濁感"), (700.0, "鼻音、盒子音")):
            x = int(c._freq_to_x(hz, c._plot_rect()))
            col_on, col_off = img_on.pixelColor(x, y_probe), img_off.pixelColor(x, y_probe)
            check(col_on != col_off, f"開：{hz:g}Hz「{name}」的建議範圍色塊畫出來了（{col_off.name()} → {col_on.name()}）")
        x4k = int(c._freq_to_x(4000.0, c._plot_rect()))
        check(img_on.pixelColor(x4k, y_probe) == img_off.pixelColor(x4k, y_probe),
              "4kHz 沒有色塊（「咬字攻擊性」2026-12-01 拿掉了）")
        labels = [t for t, _r in getattr(c, "_zone_label_boxes", [])]
        boxes = [r for _t, r in getattr(c, "_zone_label_boxes", [])]
        check(labels == ["多為無用噪音", "轟鳴", "混濁感", "鼻音、盒子音"]
              and all(c.rect().contains(r.toAlignedRect()) for r in boxes)
              and all(r.bottom() <= c._plot_rect().top() for r in boxes)
              and not any(a.intersects(b) for i, a in enumerate(boxes) for b in boxes[i + 1:]),
              f"四段標註文字：在曲線圖裡、在繪圖區上方、互不重疊（{labels}）")
        c.grab().save(str(SHOTS / "surgical_tutorial_on.png"))
        mode.set_enabled(False, persist=False)
        QTest.qWait(30)
        check(not box.isChecked() and c._plot_rect().top() == 12, "從別處關掉教學模式 → 核取方塊跟著取消、色塊收起")
        c.grab().save(str(SHOTS / "surgical_tutorial_off.png"))

        # 2026-12-06 使用者：「新增修飾EQ 在引導教學模式下的介面，如同刪減EQ 一樣將區塊顯示在頻譜」
        print("\n[1b-2] 修飾EQ 的建議範圍（一樣只在引導教學模式顯示）")
        QTest.mouseClick(tabs._panel_btns["modify_eq"], Qt.MouseButton.LeftButton)
        QTest.qWait(80)
        mc = meq._curve
        check(meq.isVisible() and not eq.isVisible(), "點「修飾EQ」分頁 → 修飾EQ 面板打開、刪減EQ 收起")
        moff_top = mc._plot_rect().top()
        mimg_off = mc.grab().toImage()
        check(not mc._zone_label_boxes, "教學模式關著：修飾EQ 沒有標註文字")
        QTest.mouseClick(box, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(9, box.height() // 2))
        QTest.qWait(50)
        mon_top = mc._plot_rect().top()
        mimg_on = mc.grab().toImage()
        check(mode.is_enabled() and moff_top == 12 and mon_top == 44,
              f"勾「引導教學模式」→ 修飾EQ 繪圖區頂端 {moff_top} → {mon_top}（上方留給標註）")
        y_probe = int(mc._plot_rect().bottom() - 6)
        for hz, name in ((150.0, "厚度"), (250.0, "飽滿度"), (400.0, "溫暖感"), (1600.0, "中頻清晰度"),
                         (4000.0, "穿透力"), (7000.0, "明亮度"), (15000.0, "空氣感"), (19000.0, "空氣感（畫到最右邊）")):
            x = int(mc._freq_to_x(hz, mc._plot_rect()))
            col_on, col_off = mimg_on.pixelColor(x, y_probe), mimg_off.pixelColor(x, y_probe)
            check(col_on != col_off, f"開：{hz:g}Hz「{name}」的色塊畫出來了（{col_off.name()} → {col_on.name()}）")
        for hz, why in ((60.0, "100Hz 以下"), (700.0, "500~1000Hz（使用者沒列）")):
            x = int(mc._freq_to_x(hz, mc._plot_rect()))
            check(mimg_on.pixelColor(x, y_probe) == mimg_off.pixelColor(x, y_probe), f"{hz:g}Hz 沒有色塊（{why}）")
        mlabels = [t for t, _r in mc._zone_label_boxes]
        mboxes = [r for _t, r in mc._zone_label_boxes]
        texts = [r.adjusted(0, 0, -2, -2) for r in mboxes]  # 去掉畫字框的 2px 留白＝字實際佔的範圍
        rows = {round(r.top()) for r in mboxes}
        check(mlabels == ["厚度", "飽滿度", "溫暖感", "中頻清晰度", "穿透力", "明亮度", "空氣感"]
              and all(mc.rect().contains(r.toAlignedRect()) for r in mboxes)
              and all(r.bottom() <= mc._plot_rect().top() for r in mboxes)
              and len(rows) <= 2
              and not any(a.intersects(b) for i, a in enumerate(texts) for b in texts[i + 1:]),
              f"七段標註：在曲線圖裡、在繪圖區上方、最多兩行（{len(rows)}）、字互不重疊（{mlabels}）")
        colors = [z[3] for z in mc.ZONES]
        check(colors == [b[2] for b in mc.BANDS], "七段色塊的顏色＝由低到高七個節點的顏色")
        # 2026-12-07 使用者：「把修飾EQ 節點挪進各段，名稱也改成色塊文字」
        mp, mplot = meq.current_params(), mc._plot_rect()
        inside = []
        for (slug, bname, *_b), (lo, hi, text, _col) in zip(mc.BANDS, mc.ZONES):
            x = node_pos(mc, slug).x()
            right = mc._freq_to_x(hi, mplot) if hi else mplot.right()
            inside.append(bname == text and lo < getattr(mp, f"{slug}_hz") < (hi or 20000.0)
                          and mc._freq_to_x(lo, mplot) < x < right)
        check(all(inside), f"七個節點：名稱＝色塊文字、預設位置畫在自己那段色塊裡面（{inside}）")
        hover(mc, node_pos(mc, "proximity"))
        check(mc.active_band() == "proximity" and "飽滿度" in meq._info.text(),
              "教學模式開著：節點照樣停得到、資訊列照常")
        hover(mc, QPointF(5.0, 5.0))
        mc.grab().save(str(SHOTS / "modify_tutorial_on.png"))
        mode.set_enabled(False, persist=False)
        QTest.qWait(30)
        check(not box.isChecked() and mc._plot_rect().top() == 12 and mc.grab().toImage() == mimg_off,
              "關掉教學模式 → 修飾EQ 色塊和文字收起，畫面跟原本一樣")
        QTest.mouseClick(tabs._panel_btns["eq"], Qt.MouseButton.LeftButton)  # 回到刪減EQ（後面的段落照原本的狀態）
        QTest.qWait(80)
        sidebar.close()

        print("\n[1c] ±3dB 標示（2026-10-27）")
        font = QFont(c.font())
        font.setPixelSize(14)
        ink = QFontMetrics(font).tightBoundingRect("+3").height()
        for on in (False, True):
            mode.set_enabled(on, persist=False)
            for cv in (eq._curve, meq._curve):
                r = cv._plot_rect()
                ys = [cv._gain_to_y(db, r) for db in cv.GRID_GAINS_DB]
                gap = min(abs(a - b) for a, b in zip(ys, ys[1:]))
                check(-3 in cv.GRID_GAINS_DB and 3 in cv.GRID_GAINS_DB and gap >= ink + 3,
                      f"{type(cv).__name__}（教學模式{'開' if on else '關'}）：有 ±3dB 格線，刻度字最小間距 {gap:.1f}px ≥ 字高 {ink}+3（不會疊在一起）")
        mode.set_enabled(True, persist=False)
        eq._curve.grab().save(str(SHOTS / "surgical_pm3_tutorial_on.png"))
        mode.set_enabled(False, persist=False)
        eq._curve.grab().save(str(SHOTS / "surgical_pm3_tutorial_off.png"))
        meq._curve.grab().save(str(SHOTS / "modify_pm3.png"))

        print("\n[2] 滑鼠停在節點上 → 資訊列")
        QTest.mouseClick(tabs._panel_btns["eq"], Qt.MouseButton.LeftButton)
        QTest.qWait(80)
        curve = eq._curve
        hover(curve, node_pos(curve, "nasal"))
        text = eq._info.text()
        check(curve.active_band() == "nasal" and "Band 3" in text and "315 Hz" in text and "+0.0 dB" in text and "1.00" in text,
              f"停在 Band 3：資訊列顯示 名稱／315 Hz／+0.0 dB／Q 1.00（{text[-60:]}）")
        hover(curve, node_pos(curve, "highpass"))
        text = eq._info.text()
        check("Band 1" in text and "80 Hz" in text and "dB" not in text and "只能左右拖" in text,
              "停在 Band 1（高通）：顯示 Hz、沒有 dB、提示只能左右拖")
        names = []
        for key in ("highpass", "mud", "nasal", "attack"):
            hover(curve, node_pos(curve, key))
            names.append(next((n for n in ("Band 1", "Band 2", "Band 3", "Band 4") if n in eq._info.text()), "?"))
        check(names == ["Band 1", "Band 2", "Band 3", "Band 4"]
              and not any(old in eq._info.text() for old in ("低頻噪音清除", "混濁度", "鼻音", "咬字攻擊性")),
              f"四個節點由左到右叫 Band 1～4（沒有舊名字）：{names}")
        p0 = eq.current_params()
        zones = ((p0.highpass_hz, 0, 80), (p0.mud_hz, 80, 200), (p0.nasal_hz, 200, 500), (p0.attack_hz, 500, 1000))
        check(all(lo <= hz <= hi for hz, lo, hi in zones),
              f"預設位置：一段一個（Band 1 {p0.highpass_hz:g}≤80、Band 2 {p0.mud_hz:g}、Band 3 {p0.nasal_hz:g}、Band 4 {p0.attack_hz:g}）")
        hover(curve, QPointF(curve.width() - 20, curve.height() - 30))
        check(curve.active_band() is None and "滾輪：Q" in eq._info.text(), "移開節點 → 資訊列回到操作提示")

        print("\n[3] 拖曳")
        drag(curve, "nasal", 600.0, 3.0)
        p = eq.current_params()
        check(abs(p.nasal_hz - 600) < 1 and abs(p.nasal_gain_db - 3.0) < 0.01,
              f"Band 3 拖到 600Hz／+3dB（建議範圍 200~500Hz 之外）：{p.nasal_hz:.1f}Hz {p.nasal_gain_db:+.2f}dB")
        check(abs(track.eq._params.nasal_hz - p.nasal_hz) < 1e-9 and abs(track.eq._params.nasal_gain_db - 3.0) < 0.01,
              "引擎同步收到")
        drag(curve, "nasal", 600.0, 11.0)
        check(abs(eq.current_params().nasal_gain_db - 11.0) < 0.01, f"可以拖到 +11dB（以前上限 +6）：{eq.current_params().nasal_gain_db:+.2f}")
        _mouse(curve, QEvent.Type.MouseButtonPress, node_pos(curve, "nasal"), left := Qt.MouseButton.LeftButton, left)
        _mouse(curve, QEvent.Type.MouseMove, QPointF(node_pos(curve, "nasal").x(), -40.0), Qt.MouseButton.NoButton, left)
        _mouse(curve, QEvent.Type.MouseButtonRelease, QPointF(node_pos(curve, "nasal").x(), -40.0), left, Qt.MouseButton.NoButton)
        top_gain = eq.current_params().nasal_gain_db
        _mouse(curve, QEvent.Type.MouseButtonPress, node_pos(curve, "nasal"), left, left)
        _mouse(curve, QEvent.Type.MouseMove, QPointF(node_pos(curve, "nasal").x(), curve.height() + 40.0), Qt.MouseButton.NoButton, left)
        _mouse(curve, QEvent.Type.MouseButtonRelease, QPointF(node_pos(curve, "nasal").x(), curve.height() + 40.0), left, Qt.MouseButton.NoButton)
        bottom_gain = eq.current_params().nasal_gain_db
        check(top_gain == 12.0 and bottom_gain == -12.0 and track.eq._params.nasal_gain_db == -12.0,
              f"拖出曲線圖上下邊 → 夾在 +12／-12dB（{top_gain:+.1f}／{bottom_gain:+.1f}），引擎同步")
        hover(curve, node_pos(curve, "nasal"))
        check("-12.0 dB" in eq._info.text(), "資訊列顯示 -12.0 dB")
        drag(curve, "nasal", 600.0, 3.0)
        left = Qt.MouseButton.LeftButton
        _mouse(curve, QEvent.Type.MouseButtonPress, node_pos(curve, "attack"), left, left)
        _mouse(curve, QEvent.Type.MouseMove, point(curve, 300.0, -2.0), Qt.MouseButton.NoButton, left)
        check(curve.active_band() == "attack" and "Band 4" in eq._info.text(), "拖的時候資訊列顯示拖的那個節點")
        _mouse(curve, QEvent.Type.MouseButtonRelease, point(curve, 300.0, -2.0), left, Qt.MouseButton.NoButton)
        p = eq.current_params()
        check(abs(p.attack_hz - p.nasal_hz * R) < 0.5, f"Band 4 往左拖過 Band 3 → 停在 Band 3 ×1/6 八度（{p.attack_hz:.1f} vs {p.nasal_hz * R:.1f}）")
        drag(curve, "mud", 5000.0, 0.0)
        p = eq.current_params()
        check(abs(p.mud_hz - p.nasal_hz / R) < 0.5 and p.mud_hz < p.nasal_hz,
              f"Band 2 往右拖過 Band 3 → 停在 Band 3 ÷1/6 八度（{p.mud_hz:.1f}），不會撞上")
        before_gain = curve._node_gain("highpass")
        drag(curve, "highpass", 40.0, 5.0)
        p = eq.current_params()
        check(abs(p.highpass_hz - 40.0) < 0.5, f"Band 1（高通）拖到 40Hz（建議 60~100Hz 之外）：{p.highpass_hz:.1f}Hz")
        drag(curve, "highpass", 20000.0, 0.0)
        p = eq.current_params()
        check(abs(p.highpass_hz - p.mud_hz / R) < 0.5, f"Band 1 往右拖過 Band 2 → 停在 Band 2 ÷1/6 八度（{p.highpass_hz:.1f}）")
        drag(curve, "attack", 25000.0, 0.0)
        p = eq.current_params()
        check(abs(p.attack_hz - 20000.0) < 0.5, f"最右邊的節點最高 20kHz（{p.attack_hz:.1f}，取樣率 {sr}）")
        eq.grab().save(str(SHOTS / "surgical_dragged.png"))

        print("\n[4] 滾輪調 Q（敏感度偏低）")
        drag(curve, "nasal", 1500.0, 2.0)
        hover(curve, node_pos(curve, "nasal"))
        q0 = eq.current_params().nasal_q
        accepted = wheel(curve, node_pos(curve, "nasal"), 120)
        q1 = eq.current_params().nasal_q
        check(accepted and abs(q1 / q0 - 1.05) < 1e-9, f"停在節點上滾一格：Q {q0:.3f} → {q1:.3f}（×1.05）")
        wheel(curve, node_pos(curve, "nasal"), 60)
        q2 = eq.current_params().nasal_q
        check(abs(q2 / q1 - math.sqrt(1.05)) < 1e-9, "半格（高解析滾輪）：×√1.05")
        for _ in range(10):
            wheel(curve, node_pos(curve, "nasal"), -120)
        q3 = eq.current_params().nasal_q
        check(abs(q3 / q2 - 1.05 ** -10) < 1e-9 and abs(track.eq._params.nasal_q - q3) < 1e-9,
              f"往下滾 10 格：÷1.05¹⁰（{q2:.3f} → {q3:.3f}），引擎同步")
        check(f"{q3:.2f}" in eq._info.text(), "資訊列的 Q 跟著變")
        for _ in range(200):
            wheel(curve, node_pos(curve, "nasal"), 120)
        check(abs(eq.current_params().nasal_q - 5.0) < 1e-9, "Q 最大 5.0")
        for _ in range(200):
            wheel(curve, node_pos(curve, "nasal"), -120)
        check(abs(eq.current_params().nasal_q - 0.3) < 1e-9, "Q 最小 0.3")
        curve._hovered = None  # 游標本來不在節點上，捲頁時節點剛好捲到游標底下（沒有滑鼠移動事件）
        qq = eq.current_params().nasal_q
        accepted = wheel(curve, node_pos(curve, "nasal"), 120)
        check(not accepted and eq.current_params().nasal_q == qq, "沒有真的移到節點上 → 不吃滾輪（事件往外傳讓頁面捲動）、Q 不變")
        hover(curve, QPointF(curve.width() - 20, curve.height() - 30))
        check(not wheel(curve, QPointF(curve.width() - 20, curve.height() - 30), 120), "不在節點上 → 不吃滾輪")
        hover(curve, node_pos(curve, "highpass"))
        check(not wheel(curve, node_pos(curve, "highpass"), 120), "高通沒有 Q → 不吃滾輪")

        print("\n[5] 雙擊")
        hover(curve, node_pos(curve, "nasal"))
        f_before = eq.current_params().nasal_hz
        double_click(curve, node_pos(curve, "nasal"))
        p = eq.current_params()
        check(p.nasal_gain_db == 0.0 and p.nasal_q == 1.0 and abs(p.nasal_hz - f_before) < 1e-6,
              "雙擊 Band 3：增益歸零、Q 回 1.0、頻率不動")

        print("\n[6] 修飾EQ")
        QTest.mouseClick(tabs._panel_btns["modify_eq"], Qt.MouseButton.LeftButton)
        QTest.qWait(80)
        mc = meq._curve
        hover(mc, node_pos(mc, "air"))
        check("空氣感" in meq._info.text() and "kHz" in meq._info.text(), f"停在「空氣感」：{meq._info.text()[-60:]}")
        drag(mc, "chest", 1000.0, 4.0)
        p = meq.current_params()
        check(abs(p.chest_hz - p.proximity_hz / R) < 0.5 and abs(p.chest_gain_db - 4.0) < 0.01,
              f"厚度（low-shelf）往右拖過飽滿度 → 停在旁邊（{p.chest_hz:.1f}Hz）")
        drag(mc, "presence", 9000.0, -3.0)
        p = meq.current_params()
        check(abs(p.presence_hz - p.brightness_hz / R) < 0.5, f"穿透力拖向明亮度 → 停在旁邊（{p.presence_hz:.1f}Hz）")
        drag(mc, "effort", 800.0, 2.5)
        p = meq.current_params()
        check(abs(p.effort_hz - 800.0) < 1 and abs(track.modify_eq._params.effort_hz - 800.0) < 1,
              f"中頻清晰度拖到 800Hz（建議範圍 1k~3kHz 之外），引擎同步（{p.effort_hz:.1f}）")
        hover(mc, node_pos(mc, "effort"))
        wheel(mc, node_pos(mc, "effort"), 120)
        check(abs(meq.current_params().effort_q - 1.05) < 1e-9, "修飾EQ 一樣用滾輪調 Q")
        meq.grab().save(str(SHOTS / "modify_hover.png"))

        print("\n[7] 存檔值清洗")
        weird = SurgicalEQParams(highpass_hz=5.0, mud_hz=900.0, nasal_hz=300.0, attack_hz=float("nan"),
                                 mud_gain_db=20.0, nasal_gain_db=-30.0, nasal_q=99.0)
        eq.apply_saved_params(weird)
        p = eq.current_params()
        freqs = [p.highpass_hz, p.mud_hz, p.nasal_hz, p.attack_hz]
        check(p.highpass_hz >= 20.0 and all(b >= a * R - 1e-6 for a, b in zip(freqs, freqs[1:]))
              and p.mud_gain_db == 12.0 and p.nasal_gain_db == -12.0 and p.nasal_q == 5.0 and math.isfinite(p.attack_hz),
              f"順序錯／太低／NaN／超出範圍 → 由低到高不撞鄰居、增益夾在 ±12、Q 0.3~5（{[round(f) for f in freqs]}）")
        top = ModifyEQParams(air_hz=30000.0, brightness_hz=29000.0)
        meq.apply_saved_params(top)
        p = meq.current_params()
        check(abs(p.air_hz - 20000.0) < 1e-6 and abs(p.brightness_hz - 20000.0 / R) < 1e-6,
              f"超過 20kHz → 最右邊夾到 20kHz、左邊鄰居讓開（{p.brightness_hz:.0f}／{p.air_hz:.0f}）")
        eq.reset()
        meq.reset()

        print("\n[8] 存專案 → 重新開啟")
        eq._on_curve_dragged("attack", 2400.0, -4.5)
        eq._on_curve_q("attack", 3.3)
        eq._on_curve_dragged("highpass", 45.0, 0.0)
        meq._on_curve_dragged("effort", 1700.0, 2.0)
        QTest.mouseClick(page._save_button, Qt.MouseButton.LeftButton)
        pid = page._current_project_id
        saved = json.loads((tmp / f"{pid}.json").read_text(encoding="utf-8"))["tracks"]["vocal"]
        check(abs(saved["eq"]["attack_hz"] - 2400.0) < 1e-6 and abs(saved["eq"]["attack_q"] - 3.3) < 1e-9
              and abs(saved["eq"]["highpass_hz"] - 45.0) < 1e-6, "存檔：Band 4 2.4kHz／Q 3.3、Band 1 45Hz")
        page2 = new_page()
        pages.append(page2)
        page2.open_project(pid)
        check(wait_until(lambda: page2._stack.currentIndex() == 1), "open_project 前進到 Step2")
        QTest.qWait(100)
        p2 = page2._workspace._eq_panel.current_params()
        m2 = page2._workspace._modify_eq_panel.current_params()
        e2 = page2._workspace._engine._tracks["vocal"].eq._params
        check(abs(p2.attack_hz - 2400) < 1e-6 and abs(p2.attack_gain_db + 4.5) < 1e-9 and abs(p2.attack_q - 3.3) < 1e-9
              and abs(p2.highpass_hz - 45) < 1e-6 and abs(m2.effort_hz - 1700) < 1e-6 and abs(e2.attack_hz - 2400) < 1e-6,
              "重新開啟：原本範圍外的頻率、滾輪調的 Q 都還原（面板＋引擎）")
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
