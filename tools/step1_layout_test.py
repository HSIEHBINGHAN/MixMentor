"""Step1「選擇音訊」的版面測試（真實視窗，字型／樣式跟 main.py 一樣）。在專案根目錄執行：
    python tools/step1_layout_test.py      (Windows 中文輸出：set PYTHONIOENCODING=utf-8)

2026-10-20：載入範例（「夜空中最亮的星-副歌伴奏.wav」）之後，Step1 最小寬度變成 1138，使用者 1060 寬的螢幕
出現橫向捲軸。撐寬的是匯入卡片裡「01:23   |   48kHz   |   Stereo」那行（不換行），檔名本身已經會換行，不是
主因。改成 `mix_page._FitLabel`（放得下時跟原本的 QLabel 一樣，放不下才換緊湊寫法或省略，完整文字放 tooltip）。
檢查：
- 真的範例音檔：1060×720／1060×642／1460×960 沒有橫向捲軸、文字沒有被切；
- 1460×960 每個檔名／資訊行都完整顯示、沒有 tooltip（跟以前一樣）；1060 寬卡片裡的範例檔名也是完整的（最多三行）；
  被省略的標籤 tooltip＝完整文字；
- 沒有空格的英文長檔名、超長中文檔名、帶長路徑的錯誤訊息：1060 寬也不會撐出橫向捲軸，錯誤訊息不會被切；
- 進 Step2 再回 Step1，兩邊都沒有橫向捲軸。
截圖存到系統暫存資料夾給人眼確認。
"""
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
from PySide6.QtCore import QPoint, QRect  # noqa: E402
from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QScrollArea, QWidget  # noqa: E402

from ui import theme  # noqa: E402
from ui.audio_io import LoadedAudio, _build_envelope  # noqa: E402
from ui.pages import mix_page as mp  # noqa: E402

OUT = Path(tempfile.gettempdir()) / "mixmentor_step1_layout"
_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(msg)


def make_audio(name: str, seconds: float, sr: int = 44100) -> LoadedAudio:
    rng = np.random.default_rng(len(name))
    x = (0.2 * rng.standard_normal(int(sr * 5))).astype(np.float32)  # 波形只是給迷你波形畫，長度不影響版面
    samples = np.stack([x, x], axis=1)
    return LoadedAudio(path=f"C:/fake/{name}", filename=name, sample_rate=sr, channels=2,
                       duration_sec=seconds, envelope=_build_envelope(samples, 400), samples=samples)


def settle(page: mp.MixPage, w: int, h: int) -> None:
    page.resize(w, h)
    QTest.qWait(250)


def hbar_max(page: mp.MixPage) -> int:
    return page.findChild(QScrollArea, "mixScroll").horizontalScrollBar().maximum()


def fit_labels(page: mp.MixPage) -> list:
    step1 = page._stack.widget(0)
    return [lab for lab in step1.findChildren(mp._FitLabel) if lab.isVisibleTo(step1)]


def clipped(page: mp.MixPage) -> list[str]:
    """看得到、但高度不夠畫完自己的文字，或跑出父元件／Step1 範圍的 `_FitLabel`。"""
    step1 = page._stack.widget(0)
    srect = QRect(QPoint(0, 0), step1.size())
    bad = []
    for lab in fit_labels(page):
        need = lab.heightForWidth(lab.width()) if lab.hasHeightForWidth() else lab.sizeHint().height()
        if lab.height() < need:
            bad.append(f"「{lab.text()[:20]}」高 {lab.height()} < 需要 {need}")
        parent = lab.parentWidget()
        if not QRect(QPoint(0, 0), parent.size()).contains(lab.geometry()):
            bad.append(f"「{lab.text()[:20]}」超出父元件 {lab.geometry().getRect()}")
        if not srect.contains(QRect(lab.mapTo(step1, QPoint(0, 0)), lab.size())):
            bad.append(f"「{lab.text()[:20]}」超出 Step1")
    return bad


def tooltip_problems(page: mp.MixPage) -> list[str]:
    bad = []
    for lab in fit_labels(page):
        if lab._display is None and lab.toolTip():
            bad.append(f"「{lab.text()[:20]}」完整顯示卻有 tooltip")
        if lab._display is not None and lab.toolTip() != lab.text():
            bad.append(f"「{lab.text()[:20]}」省略了但 tooltip 不是完整文字")
    return bad


def shot(page: mp.MixPage, name: str) -> None:
    OUT.mkdir(exist_ok=True)
    page.grab().save(str(OUT / f"{name}.png"))


def chip_name_labels(page: mp.MixPage) -> list:
    """卡片裡的檔名＋「目前選擇」裡的「伴奏 - 檔名」。"""
    names = set()
    for slot, audio in page._audio.items():
        if audio is not None:
            names |= {audio.filename, f"{mp.SLOT_LABELS[slot]} - {audio.filename}"}
    return [lab for lab in fit_labels(page) if lab.text() in names]


def main() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")  # 跟 main.py 一樣
    font = QFont(theme.FONT_FAMILY)
    font.setPixelSize(14)
    app.setFont(font)

    page = mp.MixPage()
    page.resize(1060, 720)
    page.show()
    QTest.qWaitForWindowExposed(page)
    QTest.qWait(200)

    # ── 1. 真的範例音檔 ─────────────────────────────────
    print("\n== 範例音檔 ==")
    page._on_pick_example()
    for _ in range(300):
        QTest.qWait(50)
        if page._audio["instrumental"] is not None and page._audio["vocal"] is not None:
            break
    check(page._audio["instrumental"] is not None and page._audio["vocal"] is not None,
          f"範例音檔載入完成（{[a.filename for a in page._audio.values() if a]}）")
    for w, h in [(1060, 720), (1060, 642), (1460, 960)]:
        settle(page, w, h)
        step1_min = page._stack.widget(0).minimumSizeHint().width()
        check(hbar_max(page) == 0, f"{w}×{h}：沒有橫向捲軸（溢出 {hbar_max(page)}px，Step1 最小寬 {step1_min}）")
        bad = clipped(page)
        check(not bad, f"{w}×{h}：文字沒有被切" + ("" if not bad else "：" + "；".join(bad[:4])))
        bad = tooltip_problems(page)
        check(not bad, f"{w}×{h}：省略的標籤 tooltip＝完整文字、完整顯示的沒有 tooltip"
              + ("" if not bad else "：" + "；".join(bad[:4])))
        if w >= 1460:
            elided = [lab.text() for lab in fit_labels(page) if lab._display is not None]
            check(not elided, f"{w}×{h}：檔名／資訊行全部完整顯示（跟修改前一樣）" + ("" if not elided else f"：{elided}"))
        else:
            names = chip_name_labels(page)
            check(len(names) == 4 and all(lab._display is None for lab in names),
                  f"{w}×{h}：卡片和「目前選擇」裡的範例檔名都完整顯示（沒有省略）")
        shot(page, f"example_{w}x{h}")

    # ── 2. Step2 來回 ──────────────────────────────────
    print("\n== Step2 來回（1060×720） ==")
    settle(page, 1060, 720)
    page._on_start_mixing()
    QTest.qWait(300)
    check(page._stack.currentIndex() == 1 and hbar_max(page) == 0, f"Step2：沒有橫向捲軸（溢出 {hbar_max(page)}px）")
    page._go_to_step(0)
    QTest.qWait(300)
    check(page._stack.currentIndex() == 0 and hbar_max(page) == 0, f"回到 Step1：沒有橫向捲軸（溢出 {hbar_max(page)}px）")

    # ── 3. 很長的檔名 ──────────────────────────────────
    print("\n== 長檔名（沒有空格的英文、超長中文） ==")
    page._audio = {
        "instrumental": make_audio("Instrumental_Take_Final_Master_Version_03_Remastered_48k.wav", 754.0),
        "vocal": make_audio("夜空中最亮的星-副歌人聲-完整版-最終混音-第三版-確定版本-不要再改了.wav", 83.0, 48000),
    }
    page._errors = {"instrumental": None, "vocal": None}
    page._refresh_all()
    for w, h in [(1060, 720), (1460, 960)]:
        settle(page, w, h)
        check(hbar_max(page) == 0, f"{w}×{h}：沒有橫向捲軸（溢出 {hbar_max(page)}px）")
        bad = clipped(page)
        check(not bad, f"{w}×{h}：文字沒有被切" + ("" if not bad else "：" + "；".join(bad[:4])))
        bad = tooltip_problems(page)
        check(not bad, f"{w}×{h}：省略的標籤 tooltip＝完整文字" + ("" if not bad else "：" + "；".join(bad[:4])))
        shown = [lab._display or lab.text() for lab in chip_name_labels(page)]
        print("     卡片檔名顯示：", [s.replace("\n", "⏎") for s in shown])
        shot(page, f"longnames_{w}x{h}")

    # ── 4. 帶長路徑的錯誤訊息 ──────────────────────────
    print("\n== 錯誤訊息（帶長路徑） ==")
    page._audio["vocal"] = None
    page._errors["vocal"] = ("無法讀取此音訊檔案（Error opening 'C:\\Users\\AlanLab\\Music\\MixMentorProjects\\"
                             "VeryLongFolderNameWithoutSpaces\\vocal_take_final_master_v3.wav': Format not recognised.）")
    page._refresh_all()
    settle(page, 1060, 720)
    check(hbar_max(page) == 0, f"1060×720：沒有橫向捲軸（溢出 {hbar_max(page)}px）")
    err = [lab for lab in fit_labels(page) if lab.text() == page._errors["vocal"]]
    check(len(err) == 1, "錯誤訊息用 _FitLabel 顯示")
    bad = clipped(page)
    check(not bad, "錯誤訊息沒有被切" + ("" if not bad else "：" + "；".join(bad[:4])))
    if err:
        print("     錯誤訊息顯示：", (err[0]._display or err[0].text()).replace("\n", "⏎"))
    shot(page, "error_1060x720")

    page.shutdown()
    page.close()
    print(f"\n截圖：{OUT}")
    print()
    if _fails:
        print(f"❌ {len(_fails)} 項失敗")
        for m in _fails:
            print("   -", m)
        sys.exit(1)
    print("✅ 全部通過")


if __name__ == "__main__":
    main()
