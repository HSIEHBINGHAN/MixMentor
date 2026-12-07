"""側邊欄圖示對齊測試（2026-11-30 使用者：「目前文字會裁切到圖示，重新檢查並確保圖示對齊」）。在專案根目錄執行：
    python tools/sidebar_layout_test.py              (這個行程測標準字級，再開子行程測 +2、+4)
    python tools/sidebar_layout_test.py --offset 4   只跑一種

以前圖示欄寫死 18px，emoji 的字寬比字級寬（特大字 20px 要 28px），右半邊被切掉；「ℹ」用一般字型畫成細細的「i」。
抓**畫出來的像素**檢查（真實視窗、`grab()`）：
- 每個圖示（八個導覽＋結束程式）：圖示欄放得下字寬、畫出來的範圍在圖示欄裡、跟文字沒碰到；文字沒被切（一般／選中的粗體）；
- 「ℹ」用彩色 emoji 字型（字寬跟其他圖示一樣）；
- 展開：圖示的中心最多差 1.5px；「引導教學模式」的方框跟圖示同一條中線、文字跟上面的文字切齊；
- 收合：圖示、收合鈕、底部標誌都在側邊欄正中間；展開回來跟原本一模一樣。
字級要在 import 畫面之前設好（跟 main.py 一樣），所以每種字級一個行程。測試用暫存 ini（不碰使用者的設定）。
"""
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
SINGLE = "--offset" in sys.argv
OFFSET = int(sys.argv[sys.argv.index("--offset") + 1]) if SINGLE else 0
OUT = Path(tempfile.gettempdir()) / "mixmentor_sidebar_layout"
OUT.mkdir(exist_ok=True)

import PySide6.QtCore as QtCore  # noqa: E402

_RealSettings = QtCore.QSettings
_INI = str(OUT / f"settings_{OFFSET}.ini")
Path(_INI).unlink(missing_ok=True)


class _IsolatedSettings(_RealSettings):
    def __init__(self, *args, **kwargs):
        if args[:2] == ("MixMentor", "MixMentor"):
            super().__init__(_INI, _RealSettings.Format.IniFormat)
        else:
            super().__init__(*args, **kwargs)


QtCore.QSettings = _IsolatedSettings

from PySide6.QtCore import QEventLoop, QPoint, QTimer  # noqa: E402
from PySide6.QtGui import QColor, QFont, QFontMetrics  # noqa: E402
from PySide6.QtWidgets import QApplication, QHBoxLayout, QWidget  # noqa: E402

from ui import theme  # noqa: E402

_fails: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(f"  [{'OK  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        _fails.append(f"(+{OFFSET}) {msg}")


def wait_ms(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def ink_box(img, x0: int, y0: int, x1: int, y1: int, bg: QColor, tol: int = 40):
    """[x0, x1)×[y0, y1) 裡跟背景色不一樣的像素範圍（左, 右, 上, 下），沒有回傳 None。"""
    xs, ys = [], []
    for y in range(max(0, y0), min(img.height(), y1)):
        for x in range(max(0, x0), min(img.width(), x1)):
            c = img.pixelColor(x, y)
            if abs(c.red() - bg.red()) + abs(c.green() - bg.green()) + abs(c.blue() - bg.blue()) > tol:
                xs.append(x)
                ys.append(y)
    return (min(xs), max(xs), min(ys), max(ys)) if xs else None


def run() -> None:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    theme.set_font_offset(OFFSET)  # 跟 main.py 一樣：在 import 畫面之前
    font = QFont(theme.FONT_FAMILY)
    font.setPixelSize(theme.fs(14))
    app.setFont(font)

    from ui import sidebar as sb_mod

    host = QWidget()
    host.setStyleSheet(f"font-family: '{theme.FONT_FAMILY}';")  # 跟 MainWindow 一樣
    lay = QHBoxLayout(host)
    lay.setContentsMargins(0, 0, 0, 0)
    sb = sb_mod.Sidebar()
    lay.addWidget(sb)
    lay.addStretch()
    host.resize(400, 760)
    host.show()
    wait_ms(300)
    bg = QColor(theme.BG_SIDEBAR)
    fm = QFontMetrics(sb_mod.icon_font())
    items = list(sb._items.values()) + [sb._exit_item]

    print(f"\n== 字級 +{OFFSET}：圖示欄 {sb._icon_box}px ==")
    advances = {it._icon.text(): fm.horizontalAdvance(it._icon.text()) for it in items}
    check(advances["ℹ"] == advances["🏠"], f"「ℹ」用彩色 emoji 字型（字寬 {advances['ℹ']} = 其他圖示 {advances['🏠']}）")

    def measure(collapsed: bool) -> tuple:
        img = sb.grab().toImage()
        state = "收合" if collapsed else "展開"
        centers = []
        for it in items:
            name = it._label.text()
            tl = it.mapTo(sb, QPoint(0, 0))
            icon_x = tl.x() + it._icon.x()
            right = tl.x() + (it._label.x() - 1 if it._label.isVisible() else it.width())
            box = ink_box(img, tl.x(), tl.y(), right, tl.y() + it.height(), bg)
            check(it._icon.width() >= advances[it._icon.text()],
                  f"{state}「{name}」圖示欄 {it._icon.width()} ≥ 字寬 {advances[it._icon.text()]}")
            if box is None:
                check(False, f"{state}「{name}」圖示有畫出來")
                continue
            check(box[0] >= icon_x and box[1] < icon_x + it._icon.width(),
                  f"{state}「{name}」圖示畫在圖示欄裡（{box[0]}～{box[1]}，欄 {icon_x}～{icon_x + it._icon.width() - 1}）")
            if it._label.isVisible():
                check(box[1] < tl.x() + it._label.x() - 2, f"{state}「{name}」圖示跟文字沒碰到")
                check(it._label.width() + 1 >= it._label.sizeHint().width(), f"{state}「{name}」文字沒被切")
            centers.append((box[0] + box[1]) / 2)
        spread = max(centers) - min(centers)
        check(spread <= 1.5, f"{state}：九個圖示的中心最多差 {spread:.1f}px")
        return img, sum(centers) / len(centers)

    img, icon_center = measure(False)
    img.save(str(OUT / f"sidebar_+{OFFSET}.png"))

    # 「引導教學模式」：方框跟圖示同一條中線、文字跟上面的文字切齊、沒被切
    cb = sb._guided_tutorial_checkbox
    tl = cb.mapTo(sb, QPoint(0, 0))
    box_end = tl.x() + sb_mod.CHECKBOX_INDICATOR_PX + 6
    ind = ink_box(img, tl.x(), tl.y(), box_end, tl.y() + cb.height(), bg)
    check(ind is not None and abs((ind[0] + ind[1]) / 2 - icon_center) <= 1.5,
          f"「引導教學模式」方框中心 {((ind[0] + ind[1]) / 2) if ind else '?'} ≈ 圖示 {icon_center:.1f}")
    text = ink_box(img, box_end, tl.y(), tl.x() + cb.width(), tl.y() + cb.height(), bg)
    home = sb._items["home"]
    label_x = home.mapTo(sb, QPoint(0, 0)).x() + home._label.x()
    check(text is not None and abs(text[0] - label_x) <= 3,
          f"「引導教學模式」文字從 {text[0] if text else '?'} 開始 ≈ 上面的文字 {label_x}")
    check(cb.width() + 1 >= cb.sizeHint().width(), "「引導教學模式」沒被切")

    # 選中（紫色底、粗體字）：文字還是放得下
    for key, item in sb._items.items():
        sb.set_active(key)
        wait_ms(10)
        check(item._label.width() + 1 >= item._label.sizeHint().width(), f"選中「{item._label.text()}」粗體字沒被切")
    sb.set_active("")
    wait_ms(50)

    # 收合：全部在正中間
    sb.set_collapsed(True, animate=False)
    wait_ms(300)
    img2, center2 = measure(True)
    img2.save(str(OUT / f"sidebar_+{OFFSET}_collapsed.png"))
    mid = sb.width() / 2
    check(abs(center2 - mid) <= 1.5, f"收合：圖示在側邊欄正中間（{center2:.1f} ≈ {mid}）")
    for name, w in (("收合鈕", sb._collapse_btn), ("底部標誌", sb._footer_logo)):
        c = w.mapTo(sb, QPoint(0, 0)).x() + w.width() / 2
        check(abs(c - mid) <= 1.0, f"收合：{name}在正中間（{c} ≈ {mid}）")
    check(all(it.toolTip() == it._label.text() for it in items), "收合：每個圖示的 tooltip 是名稱")

    sb.set_collapsed(False, animate=False)
    wait_ms(300)
    check(sb.grab().toImage() == img, "展開回來跟原本一模一樣")
    check(all(not it.toolTip() for it in items), "展開：沒有 tooltip")
    host.close()


def main() -> None:
    run()
    if not SINGLE:
        for off in (2, 4):
            print(f"\n（子行程 +{off}）", flush=True)
            proc = subprocess.run([sys.executable, __file__, "--offset", str(off)], cwd=str(ROOT))
            if proc.returncode:
                _fails.append(f"(+{off}) 子行程有 {proc.returncode} 項失敗")
    print(f"\n截圖：{OUT}")
    if _fails:
        print(f"\n失敗 {len(_fails)} 項：")
        for f in _fails:
            print("  -", f)
    else:
        print("\n全部通過")
    sys.exit(len(_fails))


if __name__ == "__main__":
    main()
