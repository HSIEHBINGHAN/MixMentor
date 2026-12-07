"""「混音分析」按鈕＋「混音分析」頁（2026-10-30）的測試。在專案根目錄執行：
    python tools/analysis_page_test.py          (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

**不打真的 API**：借 `tools/ai_chat_test.py` 的本機假 OpenRouter。設定用暫存 ini、專案存在暫存資料夾。
主視窗那段只建不關（`MainWindow` 關掉時才會寫 `last_page`），最後確認使用者的 QSettings 沒被改。

A. 純函式：數值格式、時間、各狀態幾項、卡片細節文字（齒音位置、動態、破音位置）
B. 「混音分析」頁（真實視窗，假資料）：還沒分析（說明＋前往開始混音）、整首數字、狀態統計、AI 報告、七張卡片、
   量尺位置（剛好在範圍裡、偏低在左邊、偏高在右邊、熱門中位數）、遮蔽長條方向、音色斜率、滑鼠提示、錄音檢查、
   按鈕停用／訊號、1060／1460 寬文字沒被切、字級 ≥14、沒有橫向捲軸
C. 混音頁：「混音分析」在「匯出音訊」右邊、Step1 不能按；真的點 → AI 助理打開 → 第一次要先按「了解」，按了自動開始 →
   背景分析 → AI 報告＋建議 → 「混音分析」頁跟著更新；「查看詳細分析」→ 導覽；分析中按鈕停用；開專案還原／新混音清空
D. 主視窗接線：側邊欄的「混音分析」是真的頁面、「重新分析」「AI 建議」回到混音頁
截圖存在 %TEMP%\\mixmentor_analysis_page。
"""
import json
import math
import os
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QEvent, QPointF, QSettings, Qt  # noqa: E402
from PySide6.QtGui import QFont, QMouseEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QScrollArea  # noqa: E402

import ai_chat_test as base  # noqa: E402 - 同一個資料夾：假的 OpenRouter、合成音軌、等待工具
from ui import ai_client, project_store, theme  # noqa: E402
from ui.ai_advisor import AdviceRecord, parse_advice  # noqa: E402
from ui.mix_analysis import STATUS_HIGH, STATUS_LOW, STATUS_NA, STATUS_OK, STATUS_WARN, Finding, MixAnalysis  # noqa: E402

SHOTS = Path(tempfile.gettempdir()) / "mixmentor_analysis_page"
TMP = Path(tempfile.mkdtemp(prefix="mixmentor_analysis_page_"))
check, pump, wait_until = base.check, base.pump, base.wait_until


def detailed_analysis() -> MixAnalysis:
    """有細節的假分析：遮蔽五個頻段、音色頻帶（剛好 -4 dB／八度＋1 kHz 共鳴）、齒音位置、破音位置。"""
    a = base.fake_analysis()
    tone_bands = {f"{c:.0f}": round(-4.0 * math.log2(c / 1000.0), 2)
                  for c in (125, 160, 200, 250, 315, 400, 500, 630, 800, 1000, 1250, 1600, 2000, 2500, 3150, 4000,
                            5000, 6300, 8000, 10000)}
    tone_bands["1000"] = 7.0
    by_key = {f.key: f for f in a.findings}
    by_key["masking"].details = {"bands": [
        {"band": "200–500 Hz", "role": "厚度", "judged": False, "vocal_minus_backing_db": 5.2},
        {"band": "500 Hz–1 kHz", "role": "母音", "judged": False, "vocal_minus_backing_db": 8.9},
        {"band": "1–2.5 kHz", "role": "清晰度", "judged": True, "vocal_minus_backing_db": -9.5},
        {"band": "2.5–5 kHz", "role": "咬字", "judged": True, "vocal_minus_backing_db": 1.7},
        {"band": "5–10 kHz", "role": "空氣感", "judged": False, "vocal_minus_backing_db": -10.4},
    ], "warn_below_db": -8.0}
    by_key["masking"].status, by_key["masking"].value = STATUS_WARN, -9.5
    by_key["tone"].details = {"slope_db_per_oct": -4.0, "bands": tone_bands, "resonance_hz": 1000.0, "resonance_db": 7.0}
    by_key["tone"].status, by_key["tone"].value = STATUS_WARN, -4.0
    by_key["dynamics"].details = {"peak_over_body_db": 12.3, "body_db": -28.6, "peak_db": -16.3}
    by_key["esses"].details = {"sibilant_frames": 58, "loudest": [{"time_sec": 17.4, "db_over_body": -5.2},
                                                                   {"time_sec": 75.0, "db_over_body": -5.9}]}
    a.recording[0].details = {"times_sec": [float(t) for t in range(5, 65, 5)]}
    a.mix["clipped_samples"] = 1234
    a.processing = {
        "compressor": {"label": "1176 壓縮", "avg_db": 1.9, "p95_db": 5.4, "active_pct": 55.0},
        "la2a": {"label": "LA-2A", "avg_db": 0.1, "p95_db": 0.4, "active_pct": 0.0, "input_peak_db": -23.6,
                 "start_at": 53, "at_3db": 65},
        "deesser": {"label": "去齒音", "avg_db": 0.8, "p95_db": 6.0, "active_pct": 19.0},
    }
    return a


ADVICE = parse_advice(json.dumps(base.ADVICE, ensure_ascii=False))


class Source:
    """假的 `MixPage`（給「混音分析」頁拿資料）。"""

    def __init__(self, record=None, ready=True, name="測試專案") -> None:
        self.record, self.ready, self.name = record, ready, name

    def analysis_record(self):
        return self.record

    def project_name(self):
        return self.name

    def can_analyze(self):
        return self.ready


def labels_ok(widget) -> tuple[list, list]:
    return base.labels_ok(widget)


# ── A. 純函式 ─────────────────────────────────────────

def part_a() -> None:
    from ui.pages.analysis_page import (
        finding_detail_text, format_time, recording_detail_text, status_counts, value_text,
    )
    print("── A. 純函式 ──")
    f = lambda key, value, unit: Finding(key, key, STATUS_OK, value, unit)  # noqa: E731
    cases = [(f("level", -0.84, "dB"), "-0.8 dB"), (f("level", 2.0, "dB"), "+2.0 dB"),
             (f("dynamics", 8.61, "dB"), "8.6 dB"), (f("tone", -4.36, "dB/oct"), "-4.4 dB/oct"),
             (f("width", 0.15, "%"), "0.1%"), (f("clipping", 2.0, "處"), "2 處"),
             (f("bandwidth", 16.8, "kHz"), "16.8 kHz"), (f("space", None, "dB"), ""),
             (f("space", float("nan"), "dB"), "")]
    bad = [(c.key, c.value, value_text(c), want) for c, want in cases if value_text(c) != want]
    check(not bad, f"數值格式：差值帶正負號、一位小數、處是整數、量不到是空的（不對的：{bad or '無'}）")
    check(format_time(75.4) == "01:15" and format_time(0) == "00:00" and format_time(3725) == "62:05", "時間 mm:ss")
    a = detailed_analysis()
    counts = status_counts(a.findings)
    check(counts == [(STATUS_OK, 1), (STATUS_LOW, 2), (STATUS_HIGH, 1), (STATUS_WARN, 2), (STATUS_NA, 1)],
          f"各狀態幾項、照固定順序、0 項不列（{counts}）")
    by_key = {x.key: x for x in a.findings}
    check("00:17（比主體大 -5.2 dB）" in finding_detail_text(by_key["esses"])
          and "齒音音框 58 個" in finding_detail_text(by_key["esses"]), "齒音：最刺耳的位置（mm:ss）")
    check("峰值比主體高 12.3 dB" in finding_detail_text(by_key["dynamics"]), "動態：峰值比主體、主體、峰值")
    check("熱門人聲中位數約 -0.4 dB" in finding_detail_text(by_key["level"]), "人聲比伴奏：熱門中位數（虛線）的說明")
    rec = recording_detail_text(a.recording[0])
    check(rec.startswith("位置：00:05、00:10") and rec.endswith("…"), f"破音位置最多列 10 個，多的用…（{rec[-12:]}）")


# ── B. 「混音分析」頁 ─────────────────────────────────

def part_b() -> None:
    from ui.pages.analysis_page import AnalysisPage, _MaskingChart, _ToneChart

    print("\n── B. 「混音分析」頁 ──")
    SHOTS.mkdir(exist_ok=True)
    project_store.PROJECTS_DIR = TMP / "projects_b"  # 不讀使用者真的專案（裡面可能有存好的分析）
    source = Source(None, ready=False)
    page = AnalysisPage(source)
    page.resize(1060, 720)
    page.show()
    QTest.qWaitForWindowExposed(page)
    nav: list = []
    signals = {"reanalyze": 0, "advice": 0}
    page.navigate_requested.connect(nav.append)
    page.reanalyze_requested.connect(lambda: signals.__setitem__("reanalyze", signals["reanalyze"] + 1))
    page.advice_requested.connect(lambda: signals.__setitem__("advice", signals["advice"] + 1))

    print("[1] 還沒分析")
    check(not page.finding_cards and page.go_mix_button.isVisible(), "還沒分析：說明＋「前往開始混音」")
    check(not page.reanalyze_button.isEnabled() and not page.advice_button.isEnabled()
          and "開始混音" in page.reanalyze_button.toolTip(), "混音還沒載入：「重新分析」「AI 建議」停用，tooltip 說原因")
    QTest.mouseClick(page.go_mix_button, Qt.MouseButton.LeftButton)
    check(nav == ["mix"], "「前往開始混音」→ navigate_requested(mix)")
    page.grab().save(str(SHOTS / "empty.png"))

    print("\n[2] 有分析＋AI 報告")
    analysis = detailed_analysis()
    record = AdviceRecord(analysis, ADVICE, model_name="NVIDIA: Nemotron 3.5 Super VL (free)", created_at=1761806100.0)
    source.record, source.ready = record, True
    page.on_activated()
    pump(150)
    check(len(page.finding_cards) == 7 and len(page.recording_rows) == len(analysis.recording),
          f"七張卡片、錄音檢查 {len(analysis.recording)} 列")
    check("專案：測試專案" in page.subtitle.text() and "歌曲 83 秒、人聲在唱 52 秒" in page.subtitle.text(),
          f"副標題：專案、時間、長度（{page.subtitle.text()}）")
    tile_text = [" ".join(lab.text() for lab in t.findChildren(QLabel)) for t in page.stat_tiles]
    check("-14.2 LUFS" in tile_text[0] and "-0.8 dBFS" in tile_text[1] and "1,234 個取樣點超過 0 dBFS" in tile_text[1],
          "整首響度、峰值（有削波時提醒）")
    check([c.text() for c in page.count_chips] == ["✓ 剛好 1 項", "↓ 偏低 2 項", "↑ 偏高 1 項", "⚠ 要注意 2 項",
                                                   "— 量不到 1 項"], "狀態統計（符號＋文字，不只靠顏色）")
    advice_text = " ".join(lab.text() for lab in page.findChildren(QLabel))
    check(base.ADVICE["summary"] in advice_text and "2. 1176 壓縮 · Input：建議 +4 dB" in advice_text,
          "AI 助理的分析報告：總評＋建議清單")
    QTest.mouseClick(page.card_advice_button, Qt.MouseButton.LeftButton)
    QTest.mouseClick(page.reanalyze_button, Qt.MouseButton.LeftButton)
    check(signals == {"reanalyze": 1, "advice": 1}, "「打開 AI 助理」→ advice_requested、「重新分析」→ reanalyze_requested")

    bars = page.processing_rows
    page_text = " ".join(lab.text() for lab in page.findChildren(QLabel))
    check(len(bars) == 3 and bars[0].x_for(bars[0].avg_db) < bars[0].x_for(bars[0].p95_db),
          "效果器實際壓了多少：三條（實心平均比淡色的大聲時短）")
    check("幾乎沒有在壓（平均 0.1 dB）" in page_text and "Peak Reduction 低於約 53 時大聲的地方也幾乎不壓" in page_text
          and "大約要 65" in page_text, "LA-2A 幾乎沒在壓：寫出來，並說 Peak Reduction 要轉到多少才會壓")

    print("\n[3] 量尺與圖")
    cards = {c.finding.key: c for c in page.finding_cards}
    low = cards["level"].gauge  # -3.5，範圍 -3 ~ 2 → 偏低
    check(low.marker_center().x() < low.band_rect().left(), "偏低：圓點在參考範圍左邊")
    high = cards["dynamics"].gauge  # 13，範圍 5 ~ 11 → 偏高
    check(high.marker_center().x() > high.band_rect().right(), "偏高：圓點在參考範圍右邊")
    ok = cards["esses"].gauge  # -4，範圍 -9 ~ 1
    check(ok.band_rect().left() < ok.marker_center().x() < ok.band_rect().right(), "剛好：圓點在參考範圍裡")
    check(low.reference == -0.4 and low.domain[0] < -0.4 < low.domain[1], "人聲比伴奏：畫熱門中位數（虛線）")
    check(cards["space"].gauge is None and cards["space"].value_label.text() == "量不到", "量不到：沒有量尺，寫「量不到」")
    masking = cards["masking"].chart
    check(isinstance(masking, _MaskingChart) and len(masking.bands) == 5, "遮蔽：五個頻段的長條")
    zero = masking.x_for(0.0)
    r_pos, r_neg = masking.bar_rect(1), masking.bar_rect(2)
    check(r_pos.left() >= zero - 0.5 and r_pos.right() > zero and r_neg.right() <= zero + 0.5 and r_neg.left() < zero,
          "人聲比較大往右、伴奏比較大往左（從 0 開始長）")
    check(abs((r_pos.width()) / (r_neg.width()) - 8.9 / 9.5) < 0.02, "長條長度跟 dB 成正比")
    check(masking.x_for(masking.warn_below) < zero and masking.scale >= 12, "-8 dB 的注意線在 0 的左邊")
    tone = cards["tone"].chart
    check(isinstance(tone, _ToneChart) and len(tone.points) == 20 and tone.points == sorted(tone.points),
          "音色：20 個 1/3 八度頻帶、照頻率排")
    check(tone.fit is not None and abs(tone.fit[0] - (-4.0)) < 0.5,
          f"虛線斜率 ≈ -4 dB／八度（{tone.fit[0]:.2f}，1 kHz 的共鳴讓它偏一點）")
    page.go_to_page(page.page_titles().index("音色（高低頻比例）"))
    pump(100)
    pos = QPointF(tone.x_for(1000), tone.plot_rect().center().y())
    move = QMouseEvent(QEvent.Type.MouseMove, pos, QPointF(tone.mapToGlobal(pos.toPoint())), Qt.MouseButton.NoButton,
                       Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(tone, move)  # 沒按鍵的移動＝停在上面（QTest.mouseMove 在視窗上不一定發得出 hover）
    pump(50)
    check(tone.hover is not None and tone.points[tone.hover][0] == 1000.0, "滑鼠停在 1 kHz → 十字線＋那個頻帶的數字")
    check("最突出的頻率：1000 Hz" in " ".join(lab.text() for lab in cards["tone"].findChildren(QLabel)), "共鳴的頻率")
    rec_text = " ".join(lab.text() for lab in page.recording_rows[0].findChildren(QLabel))
    check("⚠ 要注意" in rec_text and "位置：00:05" in rec_text and "波形被削平" in rec_text, "錄音檢查：狀態、說明、位置")

    print("\n[4] 一個部分一頁（2026-11-02）")
    titles = page.page_titles()
    check(titles == ["總覽", "AI 助理的分析報告", "效果器實際壓了多少"] + [f.label for f in analysis.findings] + ["錄音檢查"],
          f"共 {len(titles)} 頁：總覽、AI 報告、效果器實際壓了多少、七個面向、錄音檢查")
    page.go_to_page(0)
    pump(50)
    check(page.page_index() == 0 and not page.prev_button.isEnabled() and page.next_button.isEnabled()
          and page.page_title.text() == "總覽" and f"共 {len(titles)} 頁" in page.page_counter.text(),
          "第一頁：上一頁停用、標題、頁數")
    QTest.mouseClick(page.next_button, Qt.MouseButton.LeftButton)
    check(page.page_index() == 1 and page.stack.currentIndex() == 1 and page.dots[1].isChecked()
          and not page.dots[0].isChecked(), "下一頁 → 第 2 頁（小圓點跟著）")
    QTest.mouseClick(page.dots[5], Qt.MouseButton.LeftButton)
    check(page.page_index() == 5 and page.page_title.text() == titles[5], f"點小圓點 → 跳到「{titles[5]}」")
    page.setFocus()
    QTest.keyClick(page, Qt.Key.Key_Right)
    QTest.keyClick(page, Qt.Key.Key_Left)
    QTest.keyClick(page, Qt.Key.Key_Left)
    check(page.page_index() == 4, "← → 鍵翻頁")
    page.go_to_page(len(titles) - 1)
    check(not page.next_button.isEnabled() and page.prev_button.isEnabled(), "最後一頁：下一頁停用")
    page.go_to_page(0)
    pump(50)
    jump = next(r for r in page.jump_rows if r.title_label.text() == "動態（句子之間的大小聲差）")
    QTest.mouseClick(jump, Qt.MouseButton.LeftButton)
    check(page.page_title.text() == "動態（句子之間的大小聲差）" and len(page.jump_rows) == len(titles) - 1,
          "總覽的各項清單：點一下跳到那一頁")
    page.go_to_page(0)
    pump(50)
    short = page.stack.height()
    page.go_to_page(titles.index("錄音檢查"))
    pump(50)
    check(page.stack.currentWidget().isVisible() and short != page.stack.height(),
          f"每一頁照自己的高度（不會被最高的那頁撐出空白）：{short} → {page.stack.height()}")

    print("\n[5] 版面（每一頁）")
    for size in ((1060, 720), (1460, 960)):
        page.resize(*size)
        bad = []
        for i in range(len(titles)):
            page.go_to_page(i)
            pump(60)
            cut, small = labels_ok(page.scroll.widget())
            if cut or small or page.scroll.horizontalScrollBar().maximum() != 0:
                bad.append((titles[i], cut, small))
            if size[0] == 1060 and i in (0, 3, 5):
                page.scroll.widget().grab().save(str(SHOTS / f"page_{i}_{titles[i][:4]}.png"))
        check(not bad, f"{size[0]}×{size[1]}：{len(titles)} 頁都沒有文字被切、都 ≥14px、沒有橫向捲軸（{bad or '無'}）")
    widths = [c.width() for c in page.finding_cards]
    check(len(set(widths)) == 1, "七張卡片一樣寬")

    print("\n[6] 換成沒有 AI 建議的分析／清空")
    page.set_record(AdviceRecord(analysis), "另一個專案")
    pump(50)
    check("專案：另一個專案" in page.subtitle.text() and "AI 助理的分析報告" not in page.page_titles(),
          "沒有 AI 建議：沒有報告那一頁")
    page.set_record(None)
    pump(50)
    check(not page.finding_cards and page.go_mix_button.isVisible() and not page.nav_host.isVisible(),
          "清空 → 回到「還沒分析」（沒有翻頁列）")

    print("\n[7] 不同專案分開存、切換")
    old = AdviceRecord(base.fake_analysis(), None, "", created_at=1761700000.0)
    pid_a = project_store.save_project(None, "專案甲", {}, ai_advice=record.to_dict())
    pid_b = project_store.save_project(None, "專案乙", {}, ai_advice=old.to_dict())
    project_store.save_project(None, "沒分析過的專案", {})
    source.record, source.name = AdviceRecord(analysis, ADVICE, created_at=1761900000.0), "專案甲"
    source.current_project_id = lambda: pid_a
    opened: list = []
    page.open_project_requested.connect(opened.append)
    page.on_activated()
    pump(50)
    items = [page.project_combo.itemText(i) for i in range(page.project_combo.count())]
    check(len(items) == 2 and items[0].startswith("專案甲（目前開著") and items[1].startswith("專案乙（"),
          f"下拉選單：目前開著的專案在最前面，加上其他存過分析的專案（沒分析過的不列）：{items}")
    check(page.record() is source.record and not page.open_project_button.isVisible() and page.advice_button.isEnabled(),
          "目前開著的專案用記憶體裡最新的那份；不用「開啟這個專案」")
    page.project_combo.setCurrentIndex(1)
    pump(50)
    check(page.selected_key() == pid_b and page.record().created_at == old.created_at and "專案：專案乙" in page.subtitle.text()
          and "AI 助理的分析報告" not in page.page_titles() and page.page_index() == 0,
          "切到專案乙：顯示專案乙存的那一份（沒有 AI 建議），從第一頁開始")
    check(page.open_project_button.isVisible() and not page.advice_button.isEnabled(),
          "看別的專案：有「開啟這個專案」，「AI 建議」停用（只對混音頁上這一首有用）")
    QTest.mouseClick(page.open_project_button, Qt.MouseButton.LeftButton)
    check(opened == [pid_b], "「開啟這個專案」→ open_project_requested(專案乙)")
    page.on_activated()
    check(page.selected_key() == pid_b, "再導覽進來：維持看專案乙")
    page.set_record(source.record, "專案甲")
    check(page.selected_key() == pid_a, "混音頁有新的分析（analysis_changed）→ 切回目前這一首")
    page.close()
    page.deleteLater()


# ── C. 混音頁 ─────────────────────────────────────────

def part_c(fake) -> None:
    from ui.pages.ai_chat import AnalysisProgressDialog, _AnalysisCard
    from ui.pages.analysis_page import AnalysisPage
    from ui.pages.mix_page import MixPage

    print("\n── C. 混音頁 ──")
    project_store.PROJECTS_DIR = TMP / "projects"
    settings = QSettings(str(TMP / "page.ini"), QSettings.Format.IniFormat)
    ai_client.save_api_key(base.KEY, settings)
    client = ai_client.OpenRouterClient(base_url=fake.base_url, chat_timeout_ms=8000, meta_timeout_ms=8000)
    page = MixPage(settings=settings, client=client)
    page.resize(1460, 960)
    page.show()
    QTest.qWaitForWindowExposed(page)
    analysis_page = AnalysisPage(page)
    page.analysis_changed.connect(lambda record: analysis_page.set_record(record, page.project_name()))
    changes: list = []
    page.analysis_changed.connect(changes.append)
    nav: list = []
    page.navigate_requested.connect(nav.append)
    button, export, panel = page._analyze_button, page._export_button, page._ai_panel

    print("[6] 按鈕位置")
    eg, ag = export.geometry(), button.geometry()
    check(button.parent() is export.parent() and ag.left() > eg.right() and abs(ag.center().y() - eg.center().y()) <= 1
          and button.text().endswith("混音分析") and (theme.BUTTON_ICONS or button.text() == "混音分析"),
          f"「混音分析」在「匯出音訊」右邊、同一排（{eg.right()} → {ag.left()}；「{button.text()}」）")
    check(not button.isEnabled() and "開始混音" in button.toolTip(), "Step1：不能按")
    page._audio = {"instrumental": base.loaded("伴奏", base.instrumental(9.0)), "vocal": base.loaded("人聲", base.vocal(7.0))}
    page._project_name_input.setText("分析頁測試")
    page._project_name_auto = False
    page._refresh_all()
    page._on_start_mixing()
    pump(150)
    check(button.isEnabled() and page.can_analyze(), "Step2：可以按")

    print("\n[7] 第一次按：先看說明，按了解自動開始")
    fake.requests.clear()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    pump(100)
    check(panel.isVisible() and panel.privacy_button is not None and page._analysis_thread is None,
          "AI 助理打開、顯示說明，還沒開始分析")
    QTest.mouseClick(panel.privacy_button, Qt.MouseButton.LeftButton)
    check(isinstance(page._analysis_dialog, AnalysisProgressDialog) and page._analysis_thread is not None,
          "按「了解」→ 自動開始分析（進度視窗）")
    check(not button.isEnabled() and not export.isEnabled(), "分析中：「混音分析」「匯出音訊」停用")
    check(wait_until(lambda: page._analysis_thread is None, 60000), "分析跑完")
    check(wait_until(lambda: len(panel.suggestion_cards()) == 3, 8000), "AI 助理：建議卡片")
    bubbles = [w for w in panel.messages() if isinstance(w, base_bubble()) and w.kind == "ai"]
    check(bubbles and "AI 助理的分析報告" in " ".join(lab.text() for lab in bubbles[-1].findChildren(QLabel)),
          "AI 的總評標成「AI 助理的分析報告」")
    check(changes and changes[-1] is panel.record() and changes[-1].advice is not None,
          "analysis_changed：分析完、AI 回覆後都送出最新的紀錄")
    check(len(analysis_page.finding_cards) == 7 and "專案：分析頁測試" in analysis_page.subtitle.text()
          and analysis_page.reanalyze_button.isEnabled(), "「混音分析」頁跟著更新（真的分析數字）")
    pump(300)
    page.grab().save(str(SHOTS / "mix_after_analysis.png"))
    analysis_page.resize(1060, 720)
    analysis_page.show()
    pump(200)
    analysis_page.scroll.widget().grab().save(str(SHOTS / "page_real_analysis.png"))
    cut, small = labels_ok(analysis_page.scroll.widget())
    check(not cut and not small, f"真的分析資料：文字沒被切、都 ≥14px（被切：{cut or '無'}；太小：{small or '無'}）")
    analysis_page.hide()

    print("\n[8] 查看詳細分析／再按一次")
    card = next(w for w in panel.messages() if isinstance(w, _AnalysisCard))
    QTest.mouseClick(card.details_button, Qt.MouseButton.LeftButton)
    check(nav == ["analysis"], "分析卡片的「查看詳細分析」→ navigate_requested(analysis)")
    fake.requests.clear()
    first = panel.record()
    panel.hide()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    check(panel.isVisible() and page._analysis_thread is not None, "看過說明之後：按了直接開始、AI 助理打開")
    wait_until(lambda: page._analysis_thread is None, 60000)
    wait_until(lambda: not panel.is_busy() and panel.record() is not first and panel.record().advice is not None, 8000)
    check(panel.record() is not first and analysis_page.record() is panel.record(), "重新分析 → 新的紀錄、分析頁跟著換")

    print("\n[9] 存專案 → 分析完自動存 → 開啟／新的混音（2026-11-02）")
    QTest.mouseClick(page._save_button, Qt.MouseButton.LeftButton)
    pid = page._current_project_id
    path = project_store.PROJECTS_DIR / f"{pid}.json"

    def saved_advice() -> dict:
        return json.loads(path.read_text(encoding="utf-8")).get("ai_advice") or {}

    saved_before = saved_advice()
    tracks_before = json.loads(path.read_text(encoding="utf-8"))["tracks"]
    updated_before = json.loads(path.read_text(encoding="utf-8"))["updated_at"]
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)  # 存過的專案再分析一次
    wait_until(lambda: page._analysis_thread is None, 60000)
    wait_until(lambda: not panel.is_busy() and panel.record().advice is not None, 8000)
    after = saved_advice()
    check(after.get("created_at") == panel.record().created_at != saved_before.get("created_at")
          and (after.get("advice") or {}).get("summary") == base.ADVICE["summary"],
          "存過的專案：分析完（含 AI 建議）自動寫進專案檔，不用再按「儲存專案」")
    record_now = json.loads(path.read_text(encoding="utf-8"))
    check(record_now["tracks"] == tracks_before and record_now["updated_at"] == updated_before,
          "自動存只動分析結果：音軌設定、最後編輯時間都不變")
    content_before = path.read_text(encoding="utf-8")
    page._start_load = lambda slot, path: None
    page.open_project(pid)
    page._audio = {"instrumental": base.loaded("伴奏", base.instrumental(9.0)), "vocal": base.loaded("人聲", base.vocal(7.0))}
    page._maybe_auto_advance()
    pump(150)
    check(analysis_page.record() is not None and analysis_page.record() is panel.record()
          and len(analysis_page.finding_cards) == 7, "開專案：還原的分析也送到分析頁")
    check(path.read_text(encoding="utf-8") == content_before, "開專案（還原）不會重寫專案檔")
    page._go_to_step(0)
    page._on_start_mixing()  # 回 Step1 再開始混音（效果器回預設）＝新的混音
    pump(100)
    check(changes[-1] is None and saved_advice().get("created_at") == after.get("created_at"),
          "新的混音：混音頁的分析清空，但專案檔裡存的那份還在")
    check(analysis_page.selected_key() == pid and analysis_page.record().created_at == after.get("created_at"),
          "分析頁改成顯示這個專案存著的那一份（可以切換）")
    page.shutdown()
    page.close()
    page.deleteLater()
    analysis_page.deleteLater()


def base_bubble():
    from ui.pages.ai_chat import _Bubble
    return _Bubble


# ── D. 主視窗接線 ─────────────────────────────────────

def part_d() -> None:
    from ui.main_window import MainWindow
    from ui.pages.analysis_page import AnalysisPage

    print("\n── D. 主視窗接線 ──")
    win = MainWindow()  # 不 close()：關掉時才會寫 last_page
    win.resize(1280, 720)
    mix, page = win._pages["mix"], win._pages["analysis"]
    check(isinstance(page, AnalysisPage), "側邊欄的「混音分析」換成真的頁面（不是空白頁）")
    win.go_to("analysis")
    check(win._current_page_key == "analysis" and win.stack.currentWidget() is page, "導覽到「混音分析」")
    record = AdviceRecord(detailed_analysis(), ADVICE)
    mix.analysis_changed.emit(record)
    check(page.record() is record and len(page.finding_cards) == 7, "混音頁的 analysis_changed → 分析頁更新")
    page.reanalyze_requested.emit()
    check(win._current_page_key == "mix", "「重新分析」→ 回到混音頁（混音還沒載入就不分析）")
    win.go_to("analysis")
    page.advice_requested.emit()
    check(win._current_page_key == "mix", "「AI 建議」→ 回到混音頁")
    # 跟 closeEvent 一樣把背景工作停掉（上次停在 VST 頁的話會自動掃描），但不寫 last_page
    win._pages["vst"].shutdown()
    mix.shutdown()
    win._pages["settings"].shutdown()
    win.hide()
    win.deleteLater()
    pump(50)


def main() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    font = QFont(theme.FONT_FAMILY)
    font.setPixelSize(14)
    app.setFont(font)
    os.environ.pop(ai_client.ENV_API_KEY, None)
    user = QSettings("MixMentor", "MixMentor")
    from ui.pages.ai_chat import SETTINGS_PRIVACY_ACK
    before = (user.value(SETTINGS_PRIVACY_ACK), user.value("last_page"))
    fake = base.FakeOpenRouter()

    part_a()
    part_b()
    part_c(fake)
    part_d()

    user.sync()
    check((user.value(SETTINGS_PRIVACY_ACK), user.value("last_page")) == before,
          "使用者的 QSettings 沒被改（看過說明、上次的頁面）")
    fake.server.shutdown()
    print(f"\n截圖：{SHOTS}")
    print()
    if base._fails:
        print(f"❌ {len(base._fails)} 項失敗：")
        for m in base._fails:
            print("   -", m)
        sys.exit(1)
    print("✅ 全部通過")


if __name__ == "__main__":
    main()
