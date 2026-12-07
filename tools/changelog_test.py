"""更新日誌＋版號規則（V1.5.0，2026-10-27）的測試。在專案根目錄執行：
    python tools/changelog_test.py     (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

1. 資料：APP_VERSION＝更新日誌最新一筆；版號不重複、新的在前面、每筆都有標題／項目；更新類型只能是小／中／大型
2. 版號規則：小型 → 最後一碼 +1；中型 → 中間碼 +1、最後歸零；大型 → 第一碼 +1、後面歸零；
   有填更新類型的每一筆，版號都要等於「前一個版本照規則升級」（以後忘了照規則升版，這裡會抓到）
3. 「關於我們」（真實視窗，三種大小含使用者的 1060×642）：按鈕在版本資訊那張卡片上、點了開出更新日誌視窗；
   視窗整個在主視窗裡面、每一版一張卡、最新那張標「目前版本」、文字沒被切、可以捲到最後一版、關閉／Esc
截圖存在 %TEMP%\\mixmentor_changelog。
"""
import re
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QRect, Qt  # noqa: E402
from PySide6.QtGui import QFont, QFontMetrics  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget  # noqa: E402

from ui import APP_VERSION, theme  # noqa: E402
from ui.changelog import (  # noqa: E402
    CHANGELOG, KIND_MAJOR, KIND_MEDIUM, KIND_MINOR, next_version, parse_version,
)

SHOTS = Path(tempfile.gettempdir()) / "mixmentor_changelog"
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def part_data() -> None:
    print("\n[1] 資料")
    check(APP_VERSION == CHANGELOG[0].version, f"APP_VERSION＝更新日誌最新一筆（{APP_VERSION}）")
    versions = [r.version for r in CHANGELOG]
    check(len(set(versions)) == len(versions), f"版號不重複（{len(versions)} 筆）")
    dates = [re.search(r"\d{4}-\d{2}-\d{2}", r.date).group(0) for r in CHANGELOG]
    check(dates == sorted(dates, reverse=True), f"新的在前面（{dates[0]} … {dates[-1]}）")
    check(all(r.title and r.changes and all(c.strip() for c in r.changes) for r in CHANGELOG), "每一筆都有標題、項目")
    check(all(r.kind in ("", KIND_MINOR, KIND_MEDIUM, KIND_MAJOR) for r in CHANGELOG), "更新類型只有小型／中型／大型（舊版空白）")
    check(CHANGELOG[0].kind != "", "最新一筆有填更新類型（規則訂下來之後的每一版都要填）")
    from ui import sidebar
    check(sidebar.APP_VERSION == APP_VERSION, "側邊欄頁尾讀同一個版號")

    print("\n[2] 版號規則")
    cases = [
        (("V1.4.3", KIND_MINOR), "V1.4.4"), (("V1.4.3", KIND_MEDIUM), "V1.5.0"), (("V1.4.3", KIND_MAJOR), "V2.0.0"),
        (("V1.5.0", KIND_MINOR), "V1.5.1"), (("V1.5.9", KIND_MINOR), "V1.5.10"), (("V2.0.0", KIND_MEDIUM), "V2.1.0"),
    ]
    bad = [(a, want, next_version(*a)) for a, want in cases if next_version(*a) != want]
    check(not bad, f"next_version：{len(cases)} 種情況都對{'' if not bad else f'（錯：{bad}）'}")
    for args in (("V1.4", KIND_MINOR), ("v0.4.1～v0.4.5", KIND_MINOR), ("V1.4.3", "特大型")):
        try:
            next_version(*args)
            check(False, f"{args} 應該丟 ValueError")
        except ValueError:
            pass
    check(parse_version("v0.8.0") == (0, 8, 0) and parse_version("v0.4.1～v0.4.5") is None, "parse_version")
    for i, release in enumerate(CHANGELOG[:-1]):
        if not release.kind:
            continue
        prev = CHANGELOG[i + 1].version
        want = next_version(prev, release.kind)
        check(release.version == want, f"{release.version}（{release.kind}更新）＝{prev} 照規則升級（{want}）")


def part_ui() -> None:
    from ui.pages.about_page import AboutPage
    from ui.pages.changelog_dialog import ChangelogDialog

    SHOTS.mkdir(exist_ok=True)
    for w, h in ((1060, 642), (1060, 720), (1460, 960)):
        print(f"\n[3] 「關於我們」{w}×{h}")
        win = QWidget()
        win.resize(w, h)
        lay = QVBoxLayout(win)
        lay.setContentsMargins(0, 0, 0, 0)
        page = AboutPage()
        lay.addWidget(page)
        win.show()
        QTest.qWaitForWindowExposed(win)
        QTest.qWait(150)
        button = page._changelog_button
        check(button.isVisible() and button.text().endswith("查看更新日誌")
              and button.width() >= button.sizeHint().width(), f"「查看更新日誌」按鈕看得到、文字完整（{button.text()}）")
        g = button.mapTo(win, button.rect().topLeft())
        check(g.x() + button.width() <= w and g.y() + button.height() <= h, "按鈕在視窗裡面")
        if w == 1060 and h == 642:
            win.grab().save(str(SHOTS / "about_page.png"))
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        QTest.qWait(200)
        dlg = page._changelog_dialog
        check(isinstance(dlg, ChangelogDialog) and dlg.isVisible(), "點了 → 更新日誌視窗打開")
        check(dlg.windowModality() == Qt.WindowModality.WindowModal, "視窗是 modal（擋住後面的頁面）")
        geo, wgeo = dlg.frameGeometry(), win.frameGeometry()
        check(wgeo.contains(geo), f"整個視窗在主視窗裡面（{geo.width()}×{geo.height()} 在 {wgeo.width()}×{wgeo.height()} 內）")
        check(len(dlg.cards) == len(CHANGELOG), f"每一版一張卡（{len(dlg.cards)}）")
        first_texts = [lb.text() for lb in dlg.cards[0].findChildren(QLabel)]
        check(CHANGELOG[0].version in first_texts and "目前版本" in first_texts
              and f"{CHANGELOG[0].kind}更新" in first_texts, f"最新那張：{CHANGELOG[0].version}、「{CHANGELOG[0].kind}更新」、「目前版本」")
        check(not any("目前版本" in [lb.text() for lb in c.findChildren(QLabel)] for c in dlg.cards[1:]),
              "只有最新那張標「目前版本」")
        clipped = []
        small = []
        for lb in dlg.findChildren(QLabel):
            if not lb.isVisibleTo(dlg) or not lb.text():
                continue
            if lb.font().pixelSize() not in (-1,) and 0 < lb.font().pixelSize() < 14:
                small.append(lb.text()[:12])
            if lb.wordWrap():
                need = QFontMetrics(lb.font()).boundingRect(QRect(0, 0, lb.width(), 100000),
                                                            int(Qt.TextFlag.TextWordWrap), lb.text())
                if need.width() > lb.width() + 1 or need.height() > lb.height() + 2:
                    clipped.append(lb.text()[:16])
            elif lb.sizeHint().width() > lb.width() + 1:
                clipped.append(lb.text()[:16])
        check(not clipped, f"文字都沒被切{'' if not clipped else f'（被切：{clipped}）'}")
        check(not small, f"字級都 ≥ 14px{'' if not small else f'（太小：{small}）'}")
        bar = dlg.scroll.verticalScrollBar()
        check(bar.maximum() > 0, f"版本多 → 框裡可以捲（清單高 {dlg.scroll.height()}）")
        if w == 1060 and h == 642:
            dlg.grab().save(str(SHOTS / "changelog_top.png"))
        bar.setValue(bar.maximum())
        QTest.qWait(80)
        last = dlg.cards[-1]
        bottom = last.mapTo(dlg.scroll.viewport(), last.rect().bottomLeft()).y()
        check(bottom <= dlg.scroll.viewport().height(), "捲到底看得到最早那一版的最後一行")
        if w == 1060 and h == 642:
            dlg.grab().save(str(SHOTS / "changelog_bottom.png"))
        QTest.mouseClick(dlg.close_button, Qt.MouseButton.LeftButton)
        QTest.qWait(80)
        check(not dlg.isVisible(), "按「關閉」→ 關掉")
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        QTest.qWait(150)
        dlg2 = page._changelog_dialog
        QTest.keyClick(dlg2, Qt.Key.Key_Escape)
        QTest.qWait(80)
        check(dlg2 is not dlg and not dlg2.isVisible(), "再開一次、按 Esc → 關掉")
        win.close()


if __name__ == "__main__":
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    font = QFont(theme.FONT_FAMILY)
    font.setPixelSize(14)
    app.setFont(font)
    part_data()
    part_ui()
    print(f"\n截圖：{SHOTS}")
    if _fails:
        print(f"❌ {len(_fails)} 項失敗")
        for f in _fails:
            print("   -", f)
        sys.exit(1)
    print("✅ 全部通過")
