"""App 圖示（2026-11-30 使用者給的「MXM」霓虹圓角方塊）：從原圖產生程式用的母檔＋Windows 圖示。在專案根目錄執行：
    python packaging/make_icon.py

同一天另外給了首頁右上角的橫幅圖（黑底上發光的「MXM」＋兩側音量條）：`assets/icon/mixmentor_hero_source.webp` →
`assets/icon/mixmentor_hero.png`（`build_hero()`：裁到發光的範圍、外光暈留著；黑底再減掉一點點，外面變成真正的 0，
首頁用「加亮」疊在卡片上時黑色＝透明、看不到方框）。

輸入 `assets/icon/mixmentor_source.webp`（使用者給的原圖，1254×1254 RGBA：圓角方塊在中間、外面透明）。輸出：
- `assets/icon/mixmentor.png`：1024×1024 透明背景的母檔。程式裡的標誌（側邊欄、關於我們，`widgets.logo_mark()`）照實際
  大小×螢幕縮放從它縮小。
- `assets/icon/mixmentor.ico`：16～256 七種大小。視窗／工作列（`main.py`）、打包的 exe、桌面捷徑都用它。

處理：原圖的圓角方塊是 1048×981（略寬），裁下來置中放進正方形透明畫布（不變形）；裡面的不透明度原本是 252～253
（有一點點透），改成完全不透明；外圍不透明度 < 16 的零星雜點清掉。縮小時用預乘 alpha（`RGBa`），邊緣不會有黑邊。
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
ICON_DIR = ROOT / "assets" / "icon"
SOURCE = ICON_DIR / "mixmentor_source.webp"
MASTER = ICON_DIR / "mixmentor.png"
ICO = ICON_DIR / "mixmentor.ico"
HERO_SOURCE = ICON_DIR / "mixmentor_hero_source.webp"
HERO = ICON_DIR / "mixmentor_hero.png"
HERO_BLACK_FLOOR = 6   # 原圖的黑底不是純黑（RGB 0,0,2～4）：每個顏色減掉這麼多，外面變成真正的 0
HERO_MARGIN = 12       # 發光範圍外面多留幾個像素
MASTER_SIZE = 1024
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)
ALPHA_NOISE = 16    # 低於這個當成透明（原圖外圍的零星雜點）
ALPHA_SOLID = 240   # 高於這個當成完全不透明（原圖裡面是 252～253）


def _resize(image: Image.Image, size: int) -> Image.Image:
    """預乘 alpha 再縮放：透明像素的顏色（黑）不會混進邊緣。"""
    return image.convert("RGBa").resize((size, size), Image.Resampling.LANCZOS).convert("RGBA")


def build_master(source: Path = SOURCE) -> Image.Image:
    rgba = np.asarray(Image.open(source).convert("RGBA")).copy()
    alpha = rgba[:, :, 3]
    alpha[alpha < ALPHA_NOISE] = 0
    alpha[alpha >= ALPHA_SOLID] = 255
    ys, xs = np.nonzero(alpha)
    crop = rgba[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    h, w = crop.shape[:2]
    side = max(h, w)
    square = np.zeros((side, side, 4), dtype=np.uint8)
    top, left = (side - h) // 2, (side - w) // 2
    square[top:top + h, left:left + w] = crop
    return _resize(Image.fromarray(square, "RGBA"), MASTER_SIZE)


def write_icons(master: Image.Image) -> None:
    ICON_DIR.mkdir(parents=True, exist_ok=True)
    master.save(MASTER, optimize=True)
    frames = [_resize(master, s) for s in ICO_SIZES]
    frames[-1].save(ICO, format="ICO", sizes=[(s, s) for s in ICO_SIZES], append_images=frames[:-1])


def build_hero(source: Path = HERO_SOURCE) -> Image.Image:
    """首頁橫幅：黑底減掉一點（外面變真正的 0）→ 裁到還有亮光的範圍（外光暈完整留著）。"""
    rgb = np.asarray(Image.open(source).convert("RGB")).astype(np.int16)
    rgb = np.clip(rgb - HERO_BLACK_FLOOR, 0, 255).astype(np.uint8)
    ys, xs = np.nonzero(rgb.max(axis=2) > 0)
    h, w = rgb.shape[:2]
    top, bottom = max(0, ys.min() - HERO_MARGIN), min(h, ys.max() + 1 + HERO_MARGIN)
    left, right = max(0, xs.min() - HERO_MARGIN), min(w, xs.max() + 1 + HERO_MARGIN)
    return Image.fromarray(rgb[top:bottom, left:right], "RGB")


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    master = build_master()
    write_icons(master)
    print(f"母檔：{MASTER}（{MASTER_SIZE}×{MASTER_SIZE}）")
    print(f"圖示：{ICO}（{', '.join(str(s) for s in ICO_SIZES)}）")
    if HERO_SOURCE.is_file():
        hero = build_hero()
        hero.save(HERO, optimize=True)
        print(f"首頁橫幅：{HERO}（{hero.width}×{hero.height}）")


if __name__ == "__main__":
    main()
