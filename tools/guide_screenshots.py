"""新手引導素材的截圖（2026-11-17，給 `docs/onboarding_for_gpt/` 的說明文件用）。在專案根目錄執行：
    python tools/guide_screenshots.py          (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

開真的主視窗（跟 main.py 一樣的字型、預設字級「特大」+4、1440×900），照使用者會走的流程一路截圖：首頁 → 開始混音
（選範例）→ 調整參數（播放中，主音量 0 不出聲，錶和頻譜才會動）→ 七個效果器 → VST → 存專案／匯出 → AI 助理（分析、
建議、帶我去調、追問、未讀紅點）→ 混音分析頁 → 設定／關於我們。只截 App 自己的視窗（`grab()`），不截桌面。

不碰使用者的東西：設定改成暫存 ini（不會讀到使用者的 OpenRouter 金鑰）、APPDATA／專案資料夾指到暫存資料夾。
AI 用 `ai_chat_test.py` 的假 OpenRouter：分析是真的（範例歌曲），AI 的分析報告是照分析結果編的「示意」，追問的回答是
2026-11-13 用真金鑰問 Nemotron 3.5 Super VL 得到的原文。截圖存到 `docs/onboarding_for_gpt/screenshots/`。
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
OUT = ROOT / "docs" / "onboarding_for_gpt" / "screenshots"
OUT.mkdir(parents=True, exist_ok=True)
for _old in OUT.glob("*.png"):
    _old.unlink()
TMP = Path(tempfile.mkdtemp(prefix="mixmentor_guide_"))
os.environ["APPDATA"] = str(TMP / "appdata")  # VST 掃描快取等使用者資料 → 暫存
os.environ["LOCALAPPDATA"] = r"C:\Users\User\AppData\Local"  # VST 頁的掃描位置不要出現使用者的 Windows 帳號名稱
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

from PySide6.QtCore import QEvent, QEventLoop, QPoint, QPointF, QRect, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QFont, QMouseEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ui import theme  # noqa: E402

WINDOW_SIZE = (1440, 900)
MODEL_NAME = "NVIDIA: Nemotron 3.5 Super VL (free)"
# 2026-11-13 真金鑰實測的原文（scratchpad 的 live_followup_check.py）
REAL_ANSWERS = {
    "LA2A是甚麼": "LA-2A 是一種人聲常用的壓縮器，聽起來溫暖、平滑，不會讓人聲聽起來被硬生生壓扁。它像個溫柔的自動音量檯，"
                 "把唱得太大聲或太小聲的地方自然拉近，讓整段人聲聽起來更均勻、更貼在伴奏上面。很適合用來讓人聲穩住、"
                 "增加溫暖感，不會顯得過於兇猛。在 MixMentor 裡，它在右上角的「LA-2A」分頁。",
    "1176 跟 LA-2A 差在哪？": "兩者都是壓縮器，自動把人聲的大聲跟小聲拉近，讓聲音比較穩定。1176 反應快、有力道，適合壓住突然的"
                           "大聲音，讓咬字比較清楚；LA-2A 反應慢、柔和，聽起來比較平滑溫暖，能讓人聲整體黏在一起。簡單來說，"
                           "1176 像靈敏的守門員，LA-2A 像溫柔的管家。它們都在 MixMentor 右上角的效果器分頁裡。",
}
_shots: list[str] = []


def wait_ms(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def wait_until(cond, timeout_ms: int = 30000) -> bool:
    waited = 0
    while waited < timeout_ms and not cond():
        wait_ms(100)
        waited += 100
    return cond()


def shot(widget, name: str, rect: QRect | None = None) -> None:
    pix = widget.grab(rect) if rect is not None else widget.grab()
    pix.save(str(OUT / f"{name}.png"))
    _shots.append(name)
    print(f"  📷 {name}.png（{pix.width()}×{pix.height()}）")


def hover(curve, key: str) -> None:
    """滑鼠停在 EQ 節點上（資訊列顯示名稱／頻率／增益／Q）。"""
    rect = curve.node_rect(key)
    if rect is None:
        return
    pos = QPointF(rect.center())
    event = QMouseEvent(QEvent.Type.MouseMove, pos, QPointF(curve.mapToGlobal(pos.toPoint())),
                        Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(curve, event)


def craft_advice(analysis) -> str:
    """照真的分析結果編一份「示意」的 AI 建議（偏離參考範圍的項目 → 對應的控制，最多 3 個）。"""
    from ui.mix_analysis import STATUS_HIGH, STATUS_LOW, STATUS_NA, STATUS_OK, STATUS_WARN

    def f(key):
        return analysis.finding(key)

    rules = [
        ("level", STATUS_LOW, ("mixer", "vocal_volume_db", "+2 dB", "人聲比伴奏小一點，副歌時容易被伴奏蓋住。",
                               "把人聲軌左邊的音量推桿往右推一點，大約 +2 dB。")),
        ("level", STATUS_HIGH, ("mixer", "vocal_volume_db", "-2 dB", "人聲比伴奏大太多，聽起來像浮在伴奏上面。",
                                "把人聲軌左邊的音量推桿往左拉一點，大約 -2 dB。")),
        ("masking", STATUS_WARN, ("modify_eq", "presence_gain_db", "+2 dB", "有一段頻率被伴奏蓋住，咬字不夠清楚。",
                                  "打開「修飾EQ」分頁，把「穿透力」節點往上拉一點，大約 +2 dB。")),
        ("dynamics", STATUS_HIGH, ("la2a", "peak_reduction", "70", "句子之間忽大忽小，有些字會突然冒出來。",
                                   "打開「LA-2A」分頁，把 Peak Reduction 轉大一點，到 70 左右。")),
        ("esses", STATUS_HIGH, ("deesser", "amount", "65", "「ㄙ、ㄕ」的聲音有點刺耳。",
                                "打開「去齒音」分頁，把去齒強度轉到 65 左右。")),
        ("tone", STATUS_LOW, ("modify_eq", "air_gain_db", "+2 dB", "高頻比較少，人聲聽起來有點悶。",
                              "打開「修飾EQ」分頁，把「空氣感」節點往上拉，大約 +2 dB。")),
        ("tone", STATUS_HIGH, ("modify_eq", "brightness_gain_db", "-2 dB", "高頻有點多，聽久了會刺耳。",
                               "打開「修飾EQ」分頁，把「明亮度」節點往下拉一點，大約 -2 dB。")),
        ("space", STATUS_LOW, ("reverb", "amount", "20", "人聲很乾，跟伴奏有點分開。",
                               "打開「Reverb」分頁，把混響量轉到 20 左右。")),
        ("space", STATUS_NA, ("reverb", "amount", "20", "人聲很乾，跟伴奏有點分開。",
                              "打開「Reverb」分頁，把混響量轉到 20 左右。")),
    ]
    suggestions, used = [], set()
    for key, status, (effect, param, value, why, how) in rules:
        finding = f(key)
        if finding is None or finding.status != status or key in used or len(suggestions) >= 3:
            continue
        used.add(key)
        suggestions.append({"effect": effect, "param": param, "value": value, "why": why, "how": how})
    good = [x.label.split("（")[0] for x in analysis.findings if x.status == STATUS_OK]
    summary = (f"整體聽起來不錯，{'、'.join(good[:3])}都在參考範圍內。" if good else "整體方向是對的。")
    if not suggestions:
        summary += "目前不需要特別調整，做得很好！"
    else:
        summary += f"下面{'這個地方' if len(suggestions) == 1 else '幾個地方'}調一點點，人聲會更融入伴奏。"
    return json.dumps({"summary": summary, "suggestions": suggestions}, ensure_ascii=False)


def run() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    theme.set_font_offset(theme.DEFAULT_FONT_OFFSET)  # 跟 main.py 一樣：在 import 畫面之前（預設「特大」）
    font = QFont(theme.FONT_FAMILY)
    font.setPixelSize(theme.fs(14))
    app.setFont(font)

    import ai_chat_test as fake_ai  # 假的 OpenRouter（在換掉 QSettings 之後才 import）

    from PySide6.QtWidgets import QScrollArea

    from ui import ai_client, project_store
    from ui.audio_export import ExportResult, format_by_key
    from ui.main_window import MainWindow
    from ui.mix_analysis import analyze_engine
    from ui.pages.changelog_dialog import ChangelogDialog
    from ui.pages.export_dialog import ExportResultDialog
    from ui.tutorial import tutorial_mode

    project_store.PROJECTS_DIR = TMP / "projects"
    project_store.PROJECTS_DIR.mkdir(exist_ok=True)
    settings = QtCore.QSettings("MixMentor", "MixMentor")
    settings.setValue("vst/custom_folders", [str(ROOT / "tools" / "test_plugins")])
    settings.sync()
    fake = fake_ai.FakeOpenRouter()
    ai_client._shared = ai_client.OpenRouterClient(base_url=fake.base_url, chat_timeout_ms=20000, meta_timeout_ms=8000)

    win = MainWindow()
    win.resize(*WINDOW_SIZE)
    win.show()
    QTest.qWaitForWindowExposed(win)
    wait_ms(400)

    print("\n== 1. 設定、側邊欄 ==")
    win.go_to("settings")
    wait_ms(300)
    settings_page = win._pages["settings"]
    box = settings_page._input_box  # 輸入裝置：不要顯示遠端桌面軟體的虛擬裝置名稱
    for i in range(box.count()):
        if "deskin" not in box.itemText(i).lower():
            box.setCurrentIndex(i)
            break
    shot(settings_page.findChild(QScrollArea).widget(), "50_settings_full")
    ai_client.save_api_key(fake_ai.KEY, settings)  # 之後 AI 助理用（假的金鑰，只有假伺服器認得）

    print("\n== 2. 開始混音：選擇音訊 ==")
    mix = win._pages["mix"]
    win.go_to("mix")
    wait_ms(300)
    shot(win, "03_step1_empty")
    mix._on_pick_example()
    wait_until(lambda: all(mix._audio[s] is not None for s in ("instrumental", "vocal")), 30000)
    wait_ms(400)
    shot(win, "04_step1_loaded")

    print("\n== 3. 調整參數（播放中） ==")
    mix._on_start_mixing()
    wait_ms(600)
    ws, tabs = mix._workspace, mix._stage_tabs
    ws._engine.master_volume = 0.0  # 截圖時播放不出聲（錶、頻譜照樣動）；設定頁照樣顯示預設 80%
    ws._on_play_toggle(True)
    wait_ms(300)
    ws._on_seek_requested(20.0)
    wait_ms(1500)
    shot(win, "05_step2_overview")
    tabs_bottom = tabs.mapTo(mix, QPoint(0, tabs.height())).y() + 8
    shot(mix, "06_top_bar_and_tabs", QRect(0, 0, mix.width(), tabs_bottom))
    shot(ws._summary, "07_mixer_summary")

    print("\n== 4. 七個效果器 ==")
    tutorial_mode().set_enabled(True, persist=False)
    tabs._panel_btns["eq"].setChecked(True)
    wait_ms(1200)
    hover(ws._eq_panel._curve, "nasal")
    wait_ms(200)
    shot(ws._eq_panel, "10_panel_surgical_eq")
    shot(win, "11_step2_with_eq_open")
    tutorial_mode().set_enabled(False, persist=False)
    for key, name in (("compressor", "12_panel_1176"), ("deesser", "13_panel_deesser")):
        tabs._panel_btns[key].setChecked(True)
        wait_ms(1200)
        shot(ws._panel_for(key), name)
    tabs._panel_btns["modify_eq"].setChecked(True)
    wait_ms(1200)
    hover(ws._modify_eq_panel._curve, "air")
    wait_ms(200)
    shot(ws._modify_eq_panel, "14_panel_modify_eq")
    for key, name in (("la2a", "15_panel_la2a"), ("reverb", "16_panel_reverb")):
        tabs._panel_btns[key].setChecked(True)
        wait_ms(1200)
        shot(ws._panel_for(key), name)
    tabs._panel_btns["saturation"].setChecked(True)
    sat = ws._saturation_panel
    sat._low_knob.set_value(40.0)
    sat._tube_knob.set_value(30.0)
    wait_ms(800)
    shot(sat, "17_panel_saturation")
    sat.reset()
    sat._set_enabled_silent(False)  # 旁通的樣子
    sat._emit_params()
    wait_ms(200)
    shot(sat, "18_panel_bypassed_example")
    sat.reset()
    tabs._panel_btns["saturation"].setChecked(False)
    ws._on_play_toggle(False)
    wait_ms(300)

    print("\n== 5. VST ==")
    vst = win._pages["vst"]
    win.go_to("vst")
    wait_until(lambda: not vst.is_scanning(), 90000)
    wait_ms(400)
    plate = next((i for i in vst.infos() if "Plate" in (i.name or i.plugin_name or "")), None)
    if plate is not None:
        error = mix.add_vst(plate)
        wait_ms(500)
        if error:
            print("  加 VST 失敗：", error)
    shot(vst.findChild(QScrollArea).widget(), "20_vst_page")
    win.go_to("mix")
    wait_ms(300)
    vst_keys = [k for k in tabs._order if k.startswith("vst:")]
    if vst_keys:
        tabs._panel_btns[vst_keys[0]].setChecked(True)
        wait_ms(600)
        shot(ws._panel_for(vst_keys[0]), "21_panel_vst")
        tabs._panel_btns[vst_keys[0]].setChecked(False)
        ws.remove_vst(vst_keys[0])  # 拿掉：後面的分析不要有這個 VST 的殘響
        wait_ms(1300)

    print("\n== 6. 存專案、匯出 ==")
    QTest.mouseClick(mix._save_button, Qt.MouseButton.LeftButton)
    wait_ms(300)
    result = ExportResult(path="D:\\混音作品\\夜空中最亮的星.wav", fmt=format_by_key("wav24"), sample_rate=48000,
                          frames=48000 * 83, peak=0.89, clipped_frames=0, elapsed_sec=6.2)
    dlg = ExportResultDialog(win, result)
    dlg.show()
    wait_ms(300)
    shot(dlg, "23_export_done")
    dlg.close()

    print("\n== 7. AI 助理 ==")
    analysis = analyze_engine(ws.build_export_engine())  # 先算一次，照結果編示意的建議
    advice_json = craft_advice(analysis)
    print("  示意建議：", advice_json)
    panel, button = mix._ai_panel, mix._ai_button
    shot(mix, "30_ai_button", button.geometry().adjusted(-90, -60, 20, 16))
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    wait_ms(400)
    shot(panel, "31_ai_first_use_privacy")
    QTest.mouseClick(panel.privacy_button, Qt.MouseButton.LeftButton)
    wait_ms(200)
    fake.queue = [(200, fake_ai.chat_payload(advice_json), 4.0)]
    mix.start_mix_analysis()
    wait_ms(1500)
    if mix._analysis_dialog is not None:
        shot(mix._analysis_dialog, "32_ai_analysis_progress")
    wait_until(lambda: mix._analysis_thread is None, 120000)
    wait_until(lambda: panel._thinking is not None, 5000)
    wait_ms(400)
    shot(panel, "33_ai_analysis_card_and_waiting")
    wait_until(lambda: panel.suggestion_cards(), 20000)
    wait_ms(600)
    shot(panel, "34_ai_report_and_suggestions")
    bar = panel.scroll.verticalScrollBar()
    bar.setValue(bar.maximum())
    wait_ms(300)
    shot(panel, "35_ai_suggestion_cards_bottom")
    cards = panel.suggestion_cards()
    if cards:
        QTest.mouseClick(cards[0].guide_button, Qt.MouseButton.LeftButton)
        wait_ms(700)
        shot(win, "36_ai_guide_me_highlight")
    mix.show_ai_panel()
    wait_ms(300)
    question = "LA2A是甚麼"
    fake.queue = [(200, fake_ai.chat_payload(REAL_ANSWERS[question]), 0)]
    panel.input.setText(question)
    QTest.keyClick(panel.input, Qt.Key.Key_Return)
    wait_until(lambda: not panel.is_busy() and panel._pending is None, 10000)
    wait_ms(600)
    shot(panel, "37_ai_followup_concept_question")
    QTest.mouseClick(panel.close_button, Qt.MouseButton.LeftButton)
    question = "1176 跟 LA-2A 差在哪？"
    fake.queue = [(200, fake_ai.chat_payload(REAL_ANSWERS[question]), 0)]
    panel._ask(question)
    wait_until(lambda: panel._pending is None, 10000)
    wait_ms(300)
    shot(mix, "38_ai_unread_badge", button.geometry().adjusted(-90, -60, 24, 16))
    mix.show_ai_panel()
    wait_ms(300)
    mix.hide_ai_panel()

    print("\n== 8. 混音分析頁 ==")
    page = win._pages["analysis"]
    win.go_to("analysis")
    wait_ms(400)
    titles = page.page_titles()
    print("  頁面：", titles)
    for i, title in enumerate(titles):
        page.go_to_page(i)
        wait_ms(250)
        shot(win, f"40_analysis_page_{i:02d}")

    print("\n== 9. 其他頁面 ==")
    for key, name in (("home", "01_home"), ("projects", "22_my_projects"), ("about", "51_about")):
        win.go_to(key)
        wait_ms(400)
        shot(win, name)
    shot(win.sidebar, "02_sidebar")
    dlg = ChangelogDialog(win)
    dlg.show()
    wait_ms(400)
    shot(dlg, "52_changelog")
    dlg.close()

    vst.shutdown()
    ws.shutdown()
    win.hide()
    win.deleteLater()
    wait_ms(200)
    print(f"\n{len(_shots)} 張截圖：{OUT}")


if __name__ == "__main__":
    run()
