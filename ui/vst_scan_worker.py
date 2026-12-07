"""
VST3 掃描子行程（獨立腳本，**只 import 標準函式庫＋pedalboard**，不 import `ui` 套件）。

為什麼要另開行程：掃描要真的把每個插件載入一次才知道名稱／廠商／是不是樂器，而第三方插件
是別人寫的原生程式碼——壞掉的插件可能直接讓整個 Python 行程當掉（不是丟例外，是整個行程
消失）。在子行程裡掃，當掉的只有子行程，主程式（可能還有沒存檔的混音）不受影響；主程式那邊
（`ui.vst_host.scan_plugins()`）看到子行程死掉，就把當時正在掃的那個插件標成「掃描時當機」，
再開一個新的子行程接著掃剩下的。DAW（Cubase／Reaper…）也是這樣做。

協定（一行一個 JSON，ASCII 編碼）：
    stdin：{"paths": ["C:/.../A.vst3", ...]}
    stdout：{"event": "start", "path": p}
            {"event": "result", "path": p, "plugins": [{...}, ...]}   或
            {"event": "result", "path": p, "error": "訊息"}
            {"event": "done"}

`vst3_load_candidates()` 也給主程式載入插件時用（`ui.vst_host` 直接 import 這個模組）。
"""

from __future__ import annotations

import json
import os
import sys

VST3_ARCH_DIR = "x86_64-win"
# 打包成下載版之後沒有 python.exe 可以跑這個腳本：主程式用 `MixMentor.exe --vst-scan-worker` 開子行程，
# main.py 看到這個參數就直接跑 `main()`（不建視窗、不載入 Qt），見 `vst_host._worker_command()`
WORKER_ARG = "--vst-scan-worker"


def vst3_load_candidates(path: str) -> list[str]:
    """一個 VST3（bundle 資料夾或單一檔案）實際要拿去載入的路徑候選，依序嘗試。

    pedalboard 0.9.26 在 Windows 上直接載入 bundle 資料夾會失敗（「unsupported plugin format or
    scan failure」），載入 bundle 裡面 `Contents/x86_64-win/<名稱>.vst3` 那個檔案才成功——所以
    資料夾先試裡面的檔案，最後才試資料夾本身（之後版本修好了也照樣能用）。"""
    if not os.path.isdir(path):
        return [path]
    arch = os.path.join(path, "Contents", VST3_ARCH_DIR)
    stem = os.path.splitext(os.path.basename(path.rstrip("\\/")))[0]
    candidates = []
    preferred = os.path.join(arch, stem + ".vst3")
    if os.path.isfile(preferred):
        candidates.append(preferred)
    if os.path.isdir(arch):
        for name in sorted(os.listdir(arch)):
            full = os.path.join(arch, name)
            if name.lower().endswith(".vst3") and os.path.isfile(full) and full not in candidates:
                candidates.append(full)
    candidates.append(path)
    return candidates


def _quiet_windows_error_dialogs() -> None:
    """插件缺 DLL 之類的錯誤，Windows 預設會跳出系統對話框等人按「確定」——子行程看不到畫面，
    會一直卡到逾時。關掉這類對話框，讓載入直接失敗、回報錯誤。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        sem_failcriticalerrors, sem_noopenfileerrorbox = 0x0001, 0x8000
        ctypes.windll.kernel32.SetErrorMode(sem_failcriticalerrors | sem_noopenfileerrorbox)
    except Exception:  # noqa: BLE001 - 只是體驗優化
        pass


def _describe(plugin, plugin_name: str, load_path: str) -> dict:
    params = getattr(plugin, "parameters", {}) or {}
    automatable = 0
    for par in params.values():
        try:
            if par.is_automatable:
                automatable += 1
        except Exception:  # noqa: BLE001
            automatable += 1
    return {
        "plugin_name": plugin_name,
        "name": str(getattr(plugin, "name", "") or plugin_name),
        "vendor": str(getattr(plugin, "manufacturer_name", "") or ""),
        "category": str(getattr(plugin, "category", "") or ""),
        "version": str(getattr(plugin, "version", "") or ""),
        "is_instrument": bool(getattr(plugin, "is_instrument", False)),
        "num_params": automatable,
        "latency_samples": int(getattr(plugin, "reported_latency_samples", 0) or 0),
        "identifier": str(getattr(plugin, "identifier", "") or ""),
        "load_path": load_path,
    }


def scan_one(path: str) -> dict:
    """掃一個 VST3：回傳 {"plugins": [...]} 或 {"error": "..."}。一個檔案可能包含好幾個插件
    （shell plugin），每個都載入一次取名稱／廠商／類別。"""
    from pedalboard import VST3Plugin

    errors = []
    for candidate in vst3_load_candidates(path):
        try:
            names = VST3Plugin.get_plugin_names_for_file(candidate)
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))
            continue
        plugins = []
        for name in names:
            try:
                plugin = VST3Plugin(candidate, plugin_name=name)
            except Exception as exc:  # noqa: BLE001
                plugins.append({"plugin_name": name, "name": name, "error": str(exc), "load_path": candidate})
                continue
            plugins.append(_describe(plugin, name, candidate))
            del plugin
        if plugins:
            return {"plugins": plugins}
        errors.append("檔案裡沒有任何插件")
    return {"error": errors[-1] if errors else "無法載入"}


def _emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=True) + "\n")
    sys.stdout.flush()


def main() -> int:
    _quiet_windows_error_dialogs()
    try:
        request = json.loads(sys.stdin.readline() or "{}")
    except ValueError:
        request = {}
    try:
        import pedalboard  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        for path in request.get("paths", []):
            _emit({"event": "result", "path": path, "error": f"沒有安裝 pedalboard（{exc}）"})
        _emit({"event": "done"})
        return 0
    for path in request.get("paths", []):
        _emit({"event": "start", "path": path})
        try:
            result = scan_one(path)
        except Exception as exc:  # noqa: BLE001
            result = {"error": str(exc)}
        _emit({"event": "result", "path": path, **result})
    _emit({"event": "done"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
