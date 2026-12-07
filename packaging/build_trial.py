"""打包「給使用者下載的試做版」（2026-11-04）。在專案根目錄執行：
    python packaging/build_trial.py              打包 → 自我檢查 → 壓成 ZIP
    python packaging/build_trial.py --skip-smoke 不跑自我檢查（只打包、壓縮）
    python packaging/build_trial.py --bundle-key 把這台電腦 MixMentor 設定頁存的 OpenRouter 金鑰放進下載包

--bundle-key（2026-11-04 使用者要求：試做版直接帶開發者的金鑰，測試的人不用申請）：從登錄檔讀設定頁存的金鑰、
混淆後放進 `assets/config/trial.key`（見 `ai_client.bundled_api_key()`），金鑰本身不印出來。要在使用者自己的
終端機跑（Claude 這邊的 shell 讀不到使用者的登錄檔）。只是混淆、不是加密：拿到下載包的人有心挖得出來，
所以只給信任的內測者，測完到 openrouter.ai/keys 刪掉換新的；所有測試者共用這個帳號每天的免費次數。

使用者的決定（2026-11-04）：
- ZIP 資料夾（PyInstaller one-folder）：解壓縮後雙擊 MixMentor.exe，不用安裝；
- 包含 VST 功能（pedalboard，GPLv3）→ 下載包附 GPLv3 授權全文＋原始碼取得方式（目前僅供內測）；
- 附上範例音檔「夜空中最亮的星」（有版權的商業歌曲，只給少數人測試，不公開散布）。

產出（`release/`，不進專案的程式碼）：
    release/MixMentor_<版號>_試做版/        解壓縮後的樣子（MixMentor.exe、_internal/、說明、授權）
    release/MixMentor_<版號>_試做版.zip
PyInstaller 的暫存（build／dist／spec）放系統暫存資料夾，不弄髒專案。

自我檢查：打包好的 exe 用 `--smoke-test` 跑一遍主要功能（見 `ui/smoke_test.py`；設定、專案都寫在暫存資料夾，
不碰使用者的設定／金鑰），VST 用 `tools/test_plugins` 的 Dragonfly Plate Reverb。
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ui.changelog import CHANGELOG  # noqa: E402

VERSION = CHANGELOG[0].version
EDITION = "試做版"
RELEASE_NAME = f"MixMentor_{VERSION}_{EDITION}"
RELEASE_DIR = ROOT / "release"
WORK_DIR = Path(tempfile.gettempdir()) / "mixmentor_pyinstaller"
ICON = ROOT / "assets" / "icon" / "mixmentor.ico"
LOGO = ROOT / "assets" / "icon" / "mixmentor.png"  # 程式裡的標誌（`widgets.logo_mark()`）
HERO = ROOT / "assets" / "icon" / "mixmentor_hero.png"  # 首頁右上角的橫幅（`widgets.HeroBanner`）
EXAMPLES = ROOT / "assets" / "examples"
SMOKE_VST = ROOT / "tools" / "test_plugins" / "DragonflyPlateReverb.vst3"
SMOKE_TIMEOUT_SEC = 600

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def make_icon() -> None:
    """App 圖示：從使用者給的原圖重新產生母檔 PNG＋多尺寸 .ico（2026-11-30 起是「MXM」圖示，見 `packaging/make_icon.py`；
    以前這裡自己畫「漸層方塊＋三條音量條」）。"""
    sys.path.insert(0, str(ROOT / "packaging"))
    import make_icon as icon_maker

    icon_maker.write_icons(icon_maker.build_master())
    icon_maker.build_hero().save(HERO, optimize=True)
    print(f"圖示：{ICON}、{LOGO}、{HERO}")


def example_files() -> list[Path]:
    """要打包的範例：examples.json＋它列到的音檔（`deesser_detect/` 那些開發用的分析檔不打包）。"""
    registry = EXAMPLES / "examples.json"
    files = [registry]
    for entry in json.loads(registry.read_text(encoding="utf-8")):
        for key in ("vocal", "instrumental"):
            path = EXAMPLES / entry[key]
            if not path.is_file():
                raise SystemExit(f"找不到範例音檔：{path}")
            files.append(path)
    return files


def bundled_key_file() -> Path:
    """設定頁存的金鑰 → 混淆後的暫存檔（打包完就刪）。金鑰本身不印。"""
    from PySide6.QtCore import QSettings

    from ui import ai_client

    key = ai_client.stored_api_key(QSettings("MixMentor", "MixMentor"))
    if not key.startswith(ai_client.KEY_PREFIX):
        raise SystemExit("這台電腦的 MixMentor 設定頁沒有存 OpenRouter 金鑰（或格式不對）：先在設定頁貼上、按「儲存金鑰」再打包。")
    path = WORK_DIR / "config" / "trial.key"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ai_client.encode_bundled_key(key))
    print("內建金鑰：已放入設定頁存的那一把（不顯示內容）")
    return path


def run_pyinstaller(key_file: Path | None) -> Path:
    import PyInstaller.__main__

    args = [
        str(ROOT / "main.py"),
        "--name", "MixMentor",
        "--onedir", "--windowed", "--noconfirm", "--clean",
        "--icon", str(ICON),
        "--distpath", str(WORK_DIR / "dist"),
        "--workpath", str(WORK_DIR / "build"),
        "--specpath", str(WORK_DIR),
        "--add-data", f"{ICON};assets/icon",
        "--add-data", f"{LOGO};assets/icon",
        "--add-data", f"{HERO};assets/icon",
        "--copy-metadata", "pedalboard",  # 「關於我們」讀 pedalboard 的版本
        "--collect-submodules", "pedalboard",
    ]
    for path in example_files():
        args += ["--add-data", f"{path};assets/examples"]
    if key_file is not None:
        args += ["--add-data", f"{key_file};assets/config"]
    for module in ("tkinter", "matplotlib", "PyQt5", "PyQt6", "IPython", "pytest", "PIL"):
        args += ["--exclude-module", module]
    print("PyInstaller 打包中（幾分鐘）……")
    PyInstaller.__main__.run(args)
    return WORK_DIR / "dist" / "MixMentor"


README = """MixMentor {version}（{edition}）— 互動式 AI 混音教學 App
======================================================

這是內部測試用的試做版，請不要轉傳或公開散布。

【系統需求】
- Windows 10／11（64 位元）
- 有音效輸出裝置（喇叭或耳機）

【開始使用】
1. 先把整個 ZIP「解壓縮」到一個資料夾（例如桌面或「文件」），不要直接在 ZIP 裡面執行。
2. 雙擊資料夾裡的 MixMentor.exe。
3. 第一次開啟時，Windows 可能出現藍色的「Windows 已保護您的電腦」：
   試做版沒有數位簽章，按「其他資訊」→「仍要執行」即可。
4. 進「開始混音」，可以匯入自己的人聲／伴奏（WAV 或 MP3），或按「選擇範例」用內附的範例。

【AI 助理】
{ai_note}

【檔案存在哪裡】
- 存的專案：%APPDATA%\\MixMentor\\projects
  （在檔案總管的網址列貼上 %APPDATA%\\MixMentor 就能打開）
- 設定（含 API 金鑰）：Windows 登錄檔 HKEY_CURRENT_USER\\Software\\MixMentor\\MixMentor
- 移除：刪掉 MixMentor 資料夾即可；要連專案一起刪，再刪 %APPDATA%\\MixMentor。

【內附的範例音檔】
- 「夜空中最亮的星」副歌的人聲與伴奏只供這次內部測試使用，版權屬於原權利人，請勿另外散布或使用。

【回報問題】
- 請告訴開發者：版本號（{version}）、你做了什麼、看到什麼（能附截圖最好）。
- 「關於我們」→「查看更新日誌」可以看到每一版改了什麼。
"""

AI_NOTE_OWN_KEY = """- 要用 AI 混音建議，需要自己的 OpenRouter 免費金鑰：到「設定」頁貼上金鑰、按「儲存金鑰」。
- 不設定金鑰也能用其他所有功能（效果器、混音分析、匯出）。"""
AI_NOTE_BUNDLED = """- 這個試做版內建了開發者的 OpenRouter 金鑰，不用申請就能直接用 AI 助理（只用免費模型）。
- 所有測試者共用同一個帳號每天的免費次數，用完了隔天會恢復；想要自己的次數，可以到「設定」頁貼上自己的金鑰（自己的優先）。
- 因為裡面有開發者的金鑰，請絕對不要把這個下載包轉傳給其他人。"""

LICENSE_NOTE = """MixMentor {version}（{edition}）— 授權說明
=================================

MixMentor 的 VST 插件功能使用 pedalboard（Spotify AB，GPLv3 授權）。依 GPLv3 規定，
散布含有 pedalboard 的 MixMentor 時，整個程式也以 GNU General Public License v3.0 釋出：
- 授權全文：同資料夾的 LICENSE-GPLv3.txt
- pedalboard 的著作權聲明：同資料夾的 NOTICE-pedalboard.txt
- 原始碼：如需這個版本的完整原始碼，請向開發者索取。

這個下載包裡其他的第三方元件（各自依其授權使用）：
- Python（PSF License）
- Qt／PySide6（LGPLv3）
- NumPy、SciPy（BSD 授權）
- sounddevice（MIT）、PortAudio（MIT 類授權）
- soundfile（BSD）、libsndfile（LGPL-2.1，含 LAME MP3 編碼器，LGPL）
- pyminiaudio（MIT）
Qt 與 libsndfile 是獨立的 DLL（_internal 資料夾），可以自行替換。

內附的範例音檔「夜空中最亮的星」不在上述授權範圍內，版權屬於原權利人，僅供內部測試。
"""


def assemble(dist: Path, bundled_key: bool) -> Path:
    target = RELEASE_DIR / RELEASE_NAME
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(dist, target)
    fmt = {"version": VERSION, "edition": EDITION}
    ai_note = AI_NOTE_BUNDLED if bundled_key else AI_NOTE_OWN_KEY
    (target / "使用說明.txt").write_text(README.format(ai_note=ai_note, **fmt), encoding="utf-8-sig")
    (target / "授權說明.txt").write_text(LICENSE_NOTE.format(**fmt), encoding="utf-8-sig")
    import pedalboard

    dist_info = next(Path(pedalboard.__file__).resolve().parent.parent.glob("pedalboard-*.dist-info"))
    shutil.copyfile(dist_info / "licenses" / "LICENSE", target / "LICENSE-GPLv3.txt")
    shutil.copyfile(dist_info / "licenses" / "NOTICE", target / "NOTICE-pedalboard.txt")
    print(f"資料夾：{target}")
    return target


def smoke(target: Path) -> bool:
    out = WORK_DIR / "smoke"
    if out.exists():
        shutil.rmtree(out)
    cmd = [str(target / "MixMentor.exe"), "--smoke-test", str(out)]
    if SMOKE_VST.exists():
        cmd += ["--smoke-vst", str(SMOKE_VST)]
    print("自我檢查中（會開一個 MixMentor 視窗跑一遍，約 1 分鐘）……")
    t0 = time.perf_counter()
    try:
        code = subprocess.run(cmd, timeout=SMOKE_TIMEOUT_SEC).returncode
    except subprocess.TimeoutExpired:
        print(f"❌ 自我檢查超過 {SMOKE_TIMEOUT_SEC} 秒沒結束")
        return False
    report_path = out / "report.json"
    if not report_path.is_file():
        print(f"❌ 沒有產生報告（exit code {code}）")
        return False
    report = json.loads(report_path.read_text(encoding="utf-8"))
    for key, value in report.get("info", {}).items():
        print(f"     {key}: {value}")
    for c in report["checks"]:
        detail = c["detail"].splitlines()[0] if c["detail"] else ""
        print(f"  [{'OK  ' if c['ok'] else 'FAIL'}] {c['name']}" + (f"（{detail}）" if detail else ""))
        if not c["ok"] and "\n" in c["detail"]:
            print("        " + c["detail"].replace("\n", "\n        "))
    print(f"  耗時 {time.perf_counter() - t0:.0f} 秒；截圖與報告：{out}")
    return code == 0 and not report["failed"]


def make_zip(target: Path) -> Path:
    zip_path = RELEASE_DIR / f"{RELEASE_NAME}.zip"
    zip_path.unlink(missing_ok=True)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in sorted(target.rglob("*")):
            if path.is_file():
                zf.write(path, Path(RELEASE_NAME) / path.relative_to(target))
    print(f"ZIP：{zip_path}（{zip_path.stat().st_size / 1e6:.0f} MB）")
    return zip_path


def main() -> int:
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    make_icon()
    key_file = bundled_key_file() if "--bundle-key" in sys.argv else None
    try:
        dist = run_pyinstaller(key_file)
    finally:
        if key_file is not None:
            key_file.unlink(missing_ok=True)  # 暫存的金鑰檔打包完就刪（下載包裡那份是要的）
    target = assemble(dist, key_file is not None)
    shutil.rmtree(dist, ignore_errors=True)  # 暫存的 dist 也有一份，刪掉（只留 release/ 那份）
    size = sum(p.stat().st_size for p in target.rglob("*") if p.is_file())
    print(f"解壓縮後大小：{size / 1e6:.0f} MB")
    ok = True
    if "--skip-smoke" not in sys.argv:
        ok = smoke(target)
        print("✅ 自我檢查全部通過" if ok else "❌ 自我檢查有失敗（ZIP 照樣產生，修好再重打包）")
    make_zip(target)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
