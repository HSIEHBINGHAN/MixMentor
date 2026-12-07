"""下載版的自我檢查（2026-11-04）：`MixMentor.exe --smoke-test <資料夾> [--smoke-vst <VST3 路徑>]`。

打包之後才會出現的問題（缺 DLL、範例音檔沒打包進去、VST 掃描的子行程開不起來、套件版本資訊不見……）在開發環境
都看不出來，所以 exe 自己帶一個檢查模式：照順序走過主要功能、截圖（只截 App 自己的視窗）、寫
`<資料夾>/report.json`，然後結束，exit code＝失敗的項目數。打包腳本（`packaging/build_trial.py`）打包完會跑一次。

**隔離**：一般使用者不會帶這個參數。`prepare()` 要在 import 任何畫面**之前**呼叫：
- 設定改讀寫 `<資料夾>/settings.ini`（`QSettings("MixMentor","MixMentor")` 一律讀登錄檔，所以換成子類別），
  不碰使用者登錄檔裡的設定和 OpenRouter 金鑰；
- `APPDATA` 指到 `<資料夾>/appdata`：存的專案（`app_paths.user_data_dir()`）、VST 掃描快取都寫在那裡。
"""

from __future__ import annotations

import json
import os
import platform
import sys
import time
import traceback
from pathlib import Path

SMOKE_ARG = "--smoke-test"
SMOKE_VST_ARG = "--smoke-vst"


def _arg_value(argv: list[str], flag: str) -> str | None:
    if flag in argv:
        i = argv.index(flag)
        if i + 1 < len(argv):
            return argv[i + 1]
    return None


def requested(argv: list[str]) -> Path | None:
    """有帶 `--smoke-test <資料夾>` 就回傳那個資料夾。"""
    value = _arg_value(argv, SMOKE_ARG)
    return Path(value).resolve() if value else None


def prepare(out_dir: Path) -> None:
    """在 import 任何畫面之前呼叫：設定、使用者資料都改到 `out_dir` 裡。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "appdata").mkdir(exist_ok=True)
    os.environ["APPDATA"] = str(out_dir / "appdata")
    ini = str(out_dir / "settings.ini")
    Path(ini).unlink(missing_ok=True)

    import PySide6.QtCore as QtCore

    real = QtCore.QSettings

    class _IsolatedSettings(real):
        def __init__(self, *args, **kwargs):
            if args[:2] == ("MixMentor", "MixMentor"):
                super().__init__(ini, real.Format.IniFormat)
            else:
                super().__init__(*args, **kwargs)

    QtCore.QSettings = _IsolatedSettings


def run(app, out_dir: Path, argv: list[str]) -> int:
    """走過主要功能、寫報告。回傳失敗的項目數（當 exit code）。"""
    report: dict = {"started": time.strftime("%Y-%m-%d %H:%M:%S"), "checks": [], "info": {}}
    fails: list[str] = []

    def check(ok: bool, name: str, detail: str = "") -> None:
        report["checks"].append({"ok": bool(ok), "name": name, "detail": detail})
        if not ok:
            fails.append(name)

    def step(name: str, func) -> None:
        try:
            func()
        except Exception as exc:  # noqa: BLE001 - 檢查模式：記下來繼續下一項
            check(False, name, f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}")

    try:
        _run_steps(app, out_dir, argv, report, check, step)
    except Exception as exc:  # noqa: BLE001
        check(False, "檢查流程中斷", f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}")
    report["failed"] = fails
    report["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return len(fails)


def _run_steps(app, out_dir: Path, argv: list[str], report: dict, check, step) -> None:
    from PySide6.QtCore import QEventLoop, QTimer

    from . import APP_VERSION, theme
    from .app_paths import FROZEN, resource_dir, user_data_dir

    def wait_ms(ms: int) -> None:
        loop = QEventLoop()  # 等待時放掉 GIL（背景載入音訊／音訊 callback 才跑得動）
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    def wait_until(cond, timeout_ms: int) -> bool:
        waited = 0
        while not cond() and waited < timeout_ms:
            wait_ms(50)
            waited += 50
        return bool(cond())

    def shot(widget, name: str) -> None:
        widget.grab().save(str(out_dir / f"{name}.png"))

    info = report["info"]
    info.update(version=APP_VERSION, frozen=FROZEN, executable=sys.executable, python=platform.python_version(),
                os=platform.platform(), resource_dir=str(resource_dir()), user_data_dir=str(user_data_dir()),
                font_offset=theme.FONT_OFFSET)
    check(FROZEN, "以打包好的 exe 執行", sys.executable)

    # ── 1. 原生函式庫都載入得了 ──────────────────────
    def libs() -> None:
        import miniaudio
        import numpy
        import pedalboard
        import scipy
        import sounddevice
        import soundfile
        from PySide6.QtMultimedia import QMediaDevices

        devices = sounddevice.query_devices()
        info.update(numpy=numpy.__version__, scipy=scipy.__version__, pedalboard=pedalboard.__version__,
                    soundfile=soundfile.__version__, libsndfile=soundfile.__libsndfile_version__,
                    sounddevice=sounddevice.__version__, portaudio=sounddevice.get_portaudio_version()[1],
                    miniaudio=getattr(miniaudio, "__version__", "?"), output_devices=len(QMediaDevices.audioOutputs()))
        check(len(devices) > 0, "PortAudio（sounddevice）找得到音訊裝置", f"{len(devices)} 個")
        check(bool(soundfile.__libsndfile_version__), "libsndfile（soundfile）載入", soundfile.__libsndfile_version__)

    step("原生函式庫", libs)

    # ── 2. 主視窗、範例音檔、開始混音 ─────────────────
    from .main_window import MainWindow

    win = MainWindow()
    win.resize(1280, 720)
    win.show()
    wait_ms(400)
    shot(win, "01_home")
    mix = win._pages["mix"]

    def examples() -> None:
        win.go_to("mix")
        check(bool(mix._examples), "範例清單（assets/examples/examples.json）有打包進去", str(len(mix._examples)))
        mix._on_pick_example()
        loaded = wait_until(lambda: all(mix._audio.values()), 30000)
        check(loaded, "載入範例音檔（WAV）", ", ".join(a.filename for a in mix._audio.values() if a))
        shot(win, "02_step1")
        mix._on_start_mixing()
        wait_ms(500)
        check(mix._stack.currentIndex() == 1, "進入調整參數（Step2）")
        tabs = mix._stage_tabs
        for key in list(tabs._order):
            tabs._panel_btns[key].setChecked(True)
            wait_ms(150)
            mix._workspace._panel_for(key).grab().save(str(out_dir / f"panel_{key}.png"))
        tabs._panel_btns[tabs._order[-1]].setChecked(False)
        shot(win, "03_step2")

    step("範例與混音頁", examples)
    ws = mix._workspace

    # ── 3. 播放（真的開音訊串流，主音量 0 不出聲） ─────
    def playback() -> None:
        eng = ws._engine
        eng.master_volume = 0.0
        eng.seek(0.0)
        eng.play()
        wait_ms(1200)
        pos = eng.position_seconds()
        eng.pause()
        check(pos > 0.5, "播放（PortAudio 輸出串流）", f"1.2 秒後位置 {pos:.2f}s")

    step("播放", playback)

    # ── 4. 匯出（WAV／MP3）、混音分析 ─────────────────
    def export() -> None:
        from .audio_export import format_by_key, render_to_file

        for key in ("wav24", "mp3"):
            fmt = format_by_key(key)
            path = out_dir / f"export_{key}{fmt.ext}"
            result = render_to_file(ws.build_export_engine(), str(path), fmt)
            size = path.stat().st_size if path.exists() else 0
            check(result is not None and size > 100_000, f"匯出 {fmt.label}", f"{size / 1e6:.1f} MB")

    step("匯出", export)

    def analysis() -> None:
        from .mix_analysis import analyze_engine

        t0 = time.perf_counter()
        result = analyze_engine(ws.build_export_engine())
        check(len(result.findings) >= 7, "混音分析（七個面向）", f"{len(result.findings)} 項，{time.perf_counter() - t0:.1f} 秒")

    step("混音分析", analysis)

    # ── 5. 存專案（應該存到使用者資料夾，不是程式資料夾） ──
    def save() -> None:
        from . import project_store

        mix._on_save_project()
        saved = list(project_store.PROJECTS_DIR.glob("*.json"))
        check(bool(saved) and Path(os.environ["APPDATA"]) in project_store.PROJECTS_DIR.parents,
              "儲存專案到使用者資料夾（%APPDATA%\\MixMentor\\projects）", str(project_store.PROJECTS_DIR))

    step("儲存專案", save)

    # ── 6. VST：子行程掃描（MixMentor.exe --vst-scan-worker）＋載入進混音 ──
    vst_path = _arg_value(argv, SMOKE_VST_ARG)

    def vst() -> None:
        from .vst_host import _infos_from_result, run_scan_worker

        results = run_scan_worker([vst_path], timeout_sec=60)
        result = results.get(vst_path, {})
        plugins = result.get("plugins") or []
        check(bool(plugins), "VST3 掃描子行程", json.dumps(result, ensure_ascii=False)[:300])
        infos = _infos_from_result(vst_path, result)
        if infos:
            error = mix.add_vst(infos[0])
            check(not error and any(k.startswith("vst:") for k in mix._stage_tabs._order),
                  "VST 加進人聲處理順序（pedalboard）", error or infos[0].name)
            wait_ms(300)
            shot(win, "04_vst")

    if vst_path:
        step("VST", vst)

    # ── 7. 其他頁面、關於我們（套件版本） ─────────────
    def pages() -> None:
        from .pages.about_page import _installed_version

        for key in ("analysis", "projects", "settings", "about"):
            win.go_to(key)
            wait_ms(250)
            shot(win, f"05_{key}")
        version = _installed_version("pedalboard")
        check(version[:1].isdigit(), "關於我們：pedalboard 版本資訊有打包進去", version)

    step("其他頁面", pages)

    # ── 8. 內建金鑰（打包時用 --bundle-key 才有）：只檢查讀得到、格式對，不連線、不印出來 ──
    def bundled_key() -> None:
        from PySide6 import QtCore

        from . import ai_client

        present = ai_client._bundled_key_path().is_file()
        info["bundled_key"] = present
        if present:
            settings = QtCore.QSettings("MixMentor", "MixMentor")  # 檢查模式的暫存 ini：沒存自己的金鑰
            check(ai_client.api_key_source(settings) == "bundled"
                  and ai_client.bundled_api_key().startswith(ai_client.KEY_PREFIX),
                  "內建金鑰讀得到（沒存自己的金鑰時用它）")

    step("內建金鑰", bundled_key)

    ws.shutdown()
    win._pages["vst"].shutdown()
    win.hide()
    app.processEvents()
