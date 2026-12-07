"""
VST 插件：偵測電腦上的插件、載入、給播放引擎用的處理器包裝（不碰 Qt）。

**只支援 VST3**（2026-10-20 跟使用者確認）。載入／處理靠 `pedalboard`（Spotify，GPLv3）；
VST2（.dll）只偵測、列在清單上標「不支援」，不能加進混音。

- 偵測：`default_vst3_folders()`／`default_vst2_folders()`（Windows 標準位置＋登錄檔的 VST2 路徑）
  ＋使用者自己加的資料夾，`find_plugin_files()` 列出檔案（不載入），`scan_plugins()` 在**子行程**
  （`vst_scan_worker.py`）裡把每個 VST3 載入一次取名稱／廠商／類別，壞插件當掉的只是子行程。
  結果依檔案修改時間快取（`load_scan_cache()`／`save_scan_cache()`），沒變的插件不重掃。
- 使用：`load_plugin()` 在主程式載入一個實體；`VstProcessor` 把它包成播放引擎的處理器
  （`process(segment)`，segment 是 (frames, 2) float32），處理：開關淡入淡出、插件回傳樣本數
  不足（內部緩衝／延遲）、殘響尾巴偵測（`tail_active()`）、插件丟例外時自動旁通不讓 callback 掛掉。
- 存檔：`capture_state()`／`restore_state()`＝插件自己的 state（base64）＋每個參數的 raw 值。
  有些插件（例如 DPF 做的 Dragonfly）要處理過至少一個 block 之後 state 才會更新，所以兩種都存，
  還原時先套 state、再套參數。
- 原廠介面視窗（Windows）：`editor_windows()`／`arrange_editor_window()` 修正 pedalboard 開出來的視窗
  （標題列在螢幕外面、沒有擁有者，2026-10-29），見那一段的說明。
"""

from __future__ import annotations

import base64
import json
import os
import queue
import struct
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

import numpy as np

from .effects import _bypass_crossfade
from .app_paths import FROZEN
from .vst_scan_worker import VST3_ARCH_DIR, WORKER_ARG, vst3_load_candidates

try:  # pedalboard 是選用依賴：沒裝也要能開 App（只是不能載入 VST）
    import pedalboard as _pedalboard  # noqa: F401

    VST_HOST_AVAILABLE = True
    VST_HOST_ERROR = ""
except Exception as _exc:  # noqa: BLE001
    VST_HOST_AVAILABLE = False
    VST_HOST_ERROR = str(_exc)

# 掃描結果狀態
STATUS_OK = "ok"                    # 可以加進混音
STATUS_INSTRUMENT = "instrument"    # 樂器（合成器／取樣器）：不是效果器，不能掛在人聲上
STATUS_VST2 = "vst2"                # VST2：只偵測、不支援
STATUS_X86 = "x86"                  # 32 位元：64 位元的 Python 載入不了
STATUS_FAILED = "failed"            # 載入失敗（插件回報錯誤）
STATUS_CRASHED = "crashed"          # 掃描時讓掃描程式當掉
STATUS_TIMEOUT = "timeout"          # 載入太久
STATUS_UNAVAILABLE = "unavailable"  # 沒裝 pedalboard

SCAN_TIMEOUT_SEC = 30.0             # 單一插件最多等多久（大型取樣器第一次載入可能要十幾秒）
_SCAN_WORKER = Path(__file__).with_name("vst_scan_worker.py")

# 插件輸出低於這個值、持續這麼久，就當作尾巴（殘響／延遲）結束了
_TAIL_SILENCE_LEVEL = 1e-5          # -100 dBFS
_TAIL_SILENCE_SEC = 0.5


class VstLoadError(Exception):
    """載入 VST 失敗（檔案不見、插件拒絕載入、沒裝 pedalboard…），訊息面向使用者。"""


@dataclass
class VstInfo:
    """偵測到的一個插件（一個檔案可能有好幾個插件，各一筆）。"""

    path: str                       # 使用者看到的路徑（VST3 bundle 資料夾或檔案、VST2 的 .dll）
    plugin_name: str = ""           # 檔案裡的插件名稱（shell plugin 一個檔案有好幾個）
    name: str = ""
    vendor: str = ""
    category: str = ""
    version: str = ""
    fmt: str = "VST3"               # "VST3"／"VST2"
    status: str = STATUS_OK
    error: str = ""
    load_path: str = ""             # 掃描時實際載入成功的路徑（見 `vst3_load_candidates()`）
    is_instrument: bool = False
    num_params: int = 0
    latency_samples: int = 0
    identifier: str = ""

    @property
    def key(self) -> str:
        """同一個插件的穩定識別（VST 頁面的勾選、混音裡的實體都用這個對應）。"""
        return plugin_key(self.path, self.plugin_name)

    @property
    def usable(self) -> bool:
        return self.status == STATUS_OK

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "VstInfo":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in names})


def plugin_key(path: str, plugin_name: str) -> str:
    return f"{os.path.normcase(os.path.normpath(path))}|{plugin_name}"


# ── 去哪裡找 ─────────────────────────────────────────────

def _env_path(name: str, fallback: str) -> Path:
    return Path(os.environ.get(name) or fallback)


def default_vst3_folders() -> list[Path]:
    """Windows 的 VST3 標準位置（Steinberg 規範）：Common Files\\VST3（64 位元）、
    Common Files (x86)\\VST3（32 位元，會標成不支援）、使用者自己的 LocalAppData\\Programs\\Common\\VST3。"""
    folders = [
        _env_path("CommonProgramFiles", r"C:\Program Files\Common Files") / "VST3",
        _env_path("CommonProgramFiles(x86)", r"C:\Program Files (x86)\Common Files") / "VST3",
    ]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        folders.append(Path(local) / "Programs" / "Common" / "VST3")
    return folders


def default_vst2_folders() -> list[Path]:
    """VST2 沒有官方標準位置：常見的幾個資料夾＋登錄檔 `HKLM\\SOFTWARE\\VST` 的 `VSTPluginsPath`
    （各家安裝程式大多照這個值裝）。"""
    pf = _env_path("ProgramFiles", r"C:\Program Files")
    pf86 = _env_path("ProgramFiles(x86)", r"C:\Program Files (x86)")
    cpf = _env_path("CommonProgramFiles", r"C:\Program Files\Common Files")
    folders = [
        pf / "VSTPlugins", pf / "Steinberg" / "VSTPlugins", pf / "Common Files" / "VST2",
        cpf / "Steinberg" / "VST2", pf / "VST", pf86 / "VSTPlugins", pf86 / "Steinberg" / "VSTPlugins",
    ]
    if sys.platform == "win32":
        try:
            import winreg

            for hive, sub in (
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\VST"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\VST"),
                (winreg.HKEY_CURRENT_USER, r"Software\VST"),
            ):
                try:
                    with winreg.OpenKey(hive, sub) as key:
                        value, _ = winreg.QueryValueEx(key, "VSTPluginsPath")
                        if value:
                            folders.append(Path(str(value)))
                except OSError:
                    pass
        except Exception:  # noqa: BLE001
            pass
    unique: list[Path] = []
    seen: set[str] = set()
    for f in folders:
        k = os.path.normcase(str(f))
        if k not in seen:
            seen.add(k)
            unique.append(f)
    return unique


def _is_x86_folder(path: Path) -> bool:
    pf86 = os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)"
    return os.path.normcase(str(path)).startswith(os.path.normcase(pf86))


@dataclass
class FoundFile:
    path: str
    fmt: str            # "VST3"／"VST2"
    x86: bool = False   # 只有 32 位元版本


def _vst3_bundle_is_x86_only(bundle: Path) -> bool:
    contents = bundle / "Contents"
    return contents.is_dir() and not (contents / VST3_ARCH_DIR).is_dir() and (contents / "x86-win").is_dir()


def find_plugin_files(vst3_folders: list[Path], vst2_folders: list[Path], max_depth: int = 6) -> list[FoundFile]:
    """列出資料夾裡的插件檔案（不載入）。VST3：名稱是 `.vst3` 的資料夾（bundle，不往裡面找）
    或檔案；VST2：有匯出 `VSTPluginMain`／`main` 的 .dll（讀 PE 匯出表判斷，順便看是不是 32 位元）。"""
    found: list[FoundFile] = []
    seen: set[str] = set()

    def add(path: Path, fmt: str, x86: bool) -> None:
        k = os.path.normcase(str(path))
        if k not in seen:
            seen.add(k)
            found.append(FoundFile(str(path), fmt, x86))

    for folder in vst3_folders:
        if not folder.is_dir():
            continue
        folder_x86 = _is_x86_folder(folder)
        for root, dirs, files in _walk(folder, max_depth):
            for d in list(dirs):
                if d.lower().endswith(".vst3"):
                    bundle = Path(root) / d
                    add(bundle, "VST3", folder_x86 or _vst3_bundle_is_x86_only(bundle))
                    dirs.remove(d)
            for f in files:
                if f.lower().endswith(".vst3"):
                    add(Path(root) / f, "VST3", folder_x86)

    for folder in vst2_folders:
        if not folder.is_dir():
            continue
        for root, dirs, files in _walk(folder, max_depth):
            for d in list(dirs):
                if d.lower().endswith(".vst3"):
                    dirs.remove(d)  # VST2 資料夾裡混著 VST3 bundle：VST3 那邊會處理
            for f in files:
                if not f.lower().endswith(".dll"):
                    continue
                path = Path(root) / f
                machine, exports = _pe_info(path)
                if exports & {"VSTPluginMain", "main", "main_plugin"}:
                    add(path, "VST2", machine == 0x14C)
    return found


def _walk(folder: Path, max_depth: int):
    base_depth = len(folder.parts)
    for root, dirs, files in os.walk(folder, onerror=lambda _e: None):
        if len(Path(root).parts) - base_depth >= max_depth:
            dirs[:] = []
        yield root, dirs, files


def _pe_info(path: Path) -> tuple[int, set[str]]:
    """讀 Windows DLL 的 PE 標頭：回傳 (machine, 匯出函式名稱)。只讀需要的幾段，不載入 DLL。
    machine：0x8664＝64 位元、0x14C＝32 位元；讀不懂回傳 (0, set())。"""
    try:
        with open(path, "rb") as fh:
            def read(offset: int, size: int) -> bytes:
                fh.seek(offset)
                data = fh.read(size)
                if len(data) != size:
                    raise ValueError("short read")
                return data

            if read(0, 2) != b"MZ":
                return 0, set()
            pe = struct.unpack("<I", read(0x3C, 4))[0]
            if read(pe, 4) != b"PE\0\0":
                return 0, set()
            machine, n_sections = struct.unpack("<HH", read(pe + 4, 4))
            opt_size = struct.unpack("<H", read(pe + 20, 2))[0]
            opt = pe + 24
            magic = struct.unpack("<H", read(opt, 2))[0]
            dd = opt + (96 if magic == 0x10B else 112)
            export_rva, export_size = struct.unpack("<II", read(dd, 8))
            if not export_rva:
                return machine, set()
            sections = []
            sec_table = opt + opt_size
            for i in range(n_sections):
                raw = read(sec_table + 40 * i, 40)
                vsize, vaddr, rsize, rptr = struct.unpack("<IIII", raw[8:24])
                sections.append((vaddr, max(vsize, rsize), rptr))

            def rva_to_off(rva: int) -> int:
                for vaddr, size, rptr in sections:
                    if vaddr <= rva < vaddr + size:
                        return rva - vaddr + rptr
                raise ValueError("rva")

            exp = rva_to_off(export_rva)
            n_names, _, names_rva = struct.unpack("<III", read(exp + 24, 12))
            names: set[str] = set()
            if n_names > 20000:
                return machine, names
            name_ptrs = read(rva_to_off(names_rva), 4 * n_names)
            for i in range(n_names):
                off = rva_to_off(struct.unpack_from("<I", name_ptrs, 4 * i)[0])
                fh.seek(off)
                names.add(fh.read(64).split(b"\0", 1)[0].decode("ascii", "replace"))
            return machine, names
    except (OSError, ValueError, struct.error):
        return 0, set()


# ── 掃描（子行程）＋快取 ───────────────────────────────────

def default_cache_path() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "MixMentor" / "vst_scan_cache.json"


def _signature(path: str) -> list:
    """快取用的「檔案有沒有變」：實際載入的那個檔案的修改時間＋大小。"""
    target = vst3_load_candidates(path)[0]
    try:
        st = os.stat(target)
        return [int(st.st_mtime_ns), int(st.st_size)]
    except OSError:
        return [0, 0]


def load_scan_cache(cache_path: Path) -> dict:
    try:
        data = json.loads(Path(cache_path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_scan_cache(cache_path: Path, cache: dict) -> None:
    try:
        Path(cache_path).parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(str(cache_path) + ".tmp")
        tmp.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, cache_path)
    except OSError:
        pass


def _worker_command() -> list[str]:
    if FROZEN:
        return [sys.executable, WORKER_ARG]  # 下載版：MixMentor.exe 自己當子行程（見 vst_scan_worker.WORKER_ARG）
    cmd = [sys.executable]
    if sys.version_info >= (3, 11):
        cmd.append("-P")  # 不把目前資料夾／腳本資料夾加進 sys.path（worker 只用標準函式庫＋pedalboard）
    cmd.append(str(_SCAN_WORKER))
    return cmd


def run_scan_worker(paths: list[str], timeout_sec: float = SCAN_TIMEOUT_SEC, progress=None,
                    cancel: threading.Event | None = None) -> dict[str, dict]:
    """在子行程裡掃 `paths`（VST3），回傳 {path: {"plugins": [...]} 或 {"error": ..., "status": ...}}。
    子行程當掉／某個插件卡住超過 `timeout_sec`：那個插件記成當機／逾時，開新的子行程接著掃剩下的。
    `progress(done, total, path)` 每開始掃一個就呼叫一次（在呼叫端的執行緒）。"""
    results: dict[str, dict] = {}
    remaining = list(paths)
    total = len(paths)
    creationflags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
    while remaining:
        if cancel is not None and cancel.is_set():
            break
        before = len(results)
        try:
            proc = subprocess.Popen(
                _worker_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, creationflags=creationflags,
            )
        except OSError as exc:
            for p in remaining:
                results[p] = {"error": f"無法啟動掃描程式（{exc}）", "status": STATUS_FAILED}
            break
        lines: queue.Queue = queue.Queue()

        def pump(stream=proc.stdout) -> None:
            for raw in stream:
                lines.put(raw)
            lines.put(None)

        threading.Thread(target=pump, daemon=True).start()
        try:
            proc.stdin.write((json.dumps({"paths": remaining}) + "\n").encode("ascii"))
            proc.stdin.close()
        except OSError:
            pass
        current: str | None = None
        started = time.monotonic()
        finished = False
        while True:
            try:
                raw = lines.get(timeout=0.1)
            except queue.Empty:
                if cancel is not None and cancel.is_set():
                    proc.kill()
                    break
                if current is not None and time.monotonic() - started > timeout_sec:
                    proc.kill()
                    results[current] = {"error": f"載入超過 {timeout_sec:.0f} 秒", "status": STATUS_TIMEOUT}
                    break
                continue
            if raw is None:  # 子行程結束（正常或當掉）
                if current is not None and current not in results:
                    results[current] = {"error": "掃描時插件讓掃描程式當掉", "status": STATUS_CRASHED}
                break
            try:
                event = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            kind = event.get("event")
            if kind == "start":
                current = event.get("path")
                started = time.monotonic()
                if progress is not None:
                    progress(len(results), total, current)
            elif kind == "result":
                results[event.get("path")] = event
                current = None
            elif kind == "done":
                finished = True
                break
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        remaining = [p for p in remaining if p not in results]
        if finished or len(results) == before:
            # 正常結束、或一輪下來完全沒進展（子行程一啟動就死）：剩下的都記成失敗，不要無限重試
            for p in remaining:
                results[p] = {"error": "掃描程式沒有回應", "status": STATUS_FAILED}
            break
    return results


def scan_plugins(found: list[FoundFile], cache_path: Path | None = None, force: bool = False,
                 progress=None, cancel: threading.Event | None = None,
                 timeout_sec: float = SCAN_TIMEOUT_SEC) -> list[VstInfo]:
    """把 `find_plugin_files()` 找到的檔案變成 `VstInfo` 清單。VST2／32 位元直接標狀態不載入；
    VST3 沒變過的用快取，其他的丟給子行程掃。`force=True` 全部重掃。"""
    cache = {} if cache_path is None else load_scan_cache(cache_path)
    infos: list[VstInfo] = []
    to_scan: list[str] = []
    for f in found:
        if f.fmt == "VST2":
            infos.append(VstInfo(path=f.path, name=Path(f.path).stem, fmt="VST2",
                                 status=STATUS_X86 if f.x86 else STATUS_VST2))
            continue
        if f.x86:
            infos.append(VstInfo(path=f.path, name=Path(f.path).stem, status=STATUS_X86))
            continue
        if not VST_HOST_AVAILABLE:
            infos.append(VstInfo(path=f.path, name=Path(f.path).stem, status=STATUS_UNAVAILABLE,
                                 error=VST_HOST_ERROR))
            continue
        entry = cache.get(os.path.normcase(f.path))
        if not force and entry and entry.get("signature") == _signature(f.path):
            infos.extend(VstInfo.from_dict(d) for d in entry.get("infos", []))
            continue
        to_scan.append(f.path)

    if to_scan:
        results = run_scan_worker(to_scan, timeout_sec=timeout_sec, progress=progress, cancel=cancel)
        for path in to_scan:
            if path not in results:
                continue  # 取消了
            new = _infos_from_result(path, results[path])
            infos.extend(new)
            cache[os.path.normcase(path)] = {"signature": _signature(path), "infos": [i.to_dict() for i in new]}
    if cache_path is not None:
        save_scan_cache(cache_path, cache)
    order = {f.path: i for i, f in enumerate(found)}
    infos.sort(key=lambda i: (order.get(i.path, 0), i.plugin_name))
    return infos


def _infos_from_result(path: str, result: dict) -> list[VstInfo]:
    stem = Path(path).stem
    if "plugins" not in result:
        return [VstInfo(path=path, name=stem, status=result.get("status") or STATUS_FAILED,
                        error=str(result.get("error", "")))]
    infos = []
    for p in result["plugins"]:
        info = VstInfo.from_dict({**p, "path": path})
        info.name = info.name or info.plugin_name or stem
        if p.get("error"):
            info.status, info.error = STATUS_FAILED, str(p["error"])
        elif info.is_instrument:
            info.status = STATUS_INSTRUMENT
        infos.append(info)
    return infos


# ── 載入／參數／存檔 ─────────────────────────────────────

def load_plugin(path: str, plugin_name: str = "", load_path: str = ""):
    """在主程式載入一個插件實體（pedalboard 的 `VST3Plugin`）。失敗丟 `VstLoadError`。"""
    if not VST_HOST_AVAILABLE:
        raise VstLoadError(f"沒有安裝 pedalboard，無法載入 VST（{VST_HOST_ERROR}）")
    from pedalboard import VST3Plugin

    if not os.path.exists(path):
        raise VstLoadError(f"找不到插件檔案：{path}")
    candidates = ([load_path] if load_path and os.path.exists(load_path) else []) + vst3_load_candidates(path)
    tried: set[str] = set()
    last = ""
    for c in candidates:
        if c in tried:
            continue
        tried.add(c)
        try:
            return VST3Plugin(c, plugin_name=plugin_name) if plugin_name else VST3Plugin(c)
        except Exception as exc:  # noqa: BLE001
            last = str(exc)
    raise VstLoadError(f"無法載入插件（{last or '未知錯誤'}）")


def plugin_parameters(plugin) -> list[tuple[str, object]]:
    """可以給使用者調的參數（python 名稱, AudioProcessorParameter）。不可自動化的參數不列——
    那多半是插件的內部欄位（例如 DPF 插件的 Buffer Size／Sample Rate 是唯讀的回報值）。"""
    out = []
    for name, par in plugin.parameters.items():
        try:
            if not par.is_automatable:
                continue
        except Exception:  # noqa: BLE001
            pass
        out.append((name, par))
    return out


def format_param_value(par) -> str:
    """參數目前值的顯示文字：數字收斂成合理的位數（插件常給 '80.000000'）＋單位。"""
    text = str(par.string_value).strip()
    units = (getattr(par, "units", None) or getattr(par, "label", None) or "").strip()
    try:
        value = float(text)
    except ValueError:
        return f"{text} {units}".strip() if units and not text.endswith(units) else text
    mag = abs(value)
    if mag >= 100 or value == int(value):
        num = f"{value:.0f}"
    elif mag >= 10:
        num = f"{value:.1f}"
    else:
        num = f"{value:.2f}"
    return f"{num} {units}".strip()


def capture_state(plugin) -> dict:
    """插件目前狀態，給存檔用：{"identifier", "params": {名稱: raw 0~1}, "state": base64 或 None}。"""
    params = {}
    for name, par in plugin_parameters(plugin):
        try:
            params[name] = float(par.raw_value)
        except Exception:  # noqa: BLE001
            pass
    state = None
    try:
        state = base64.b64encode(bytes(plugin.raw_state)).decode("ascii")
    except Exception:  # noqa: BLE001 - 不是每個插件都給 state
        pass
    return {"identifier": str(getattr(plugin, "identifier", "") or ""), "params": params, "state": state}


def restore_state(plugin, data: dict) -> None:
    """`capture_state()` 的反向。插件自己的 state 只在「同一個插件」（identifier 一樣）時才套用——
    pedalboard 警告亂給 state 可能讓插件當掉；參數則逐一套（不認得的名稱略過）。"""
    if not isinstance(data, dict):
        return
    state = data.get("state")
    same_plugin = data.get("identifier") == str(getattr(plugin, "identifier", "") or "")
    if state and same_plugin:
        try:
            plugin.raw_state = base64.b64decode(state)
        except Exception:  # noqa: BLE001
            pass
    params = data.get("params") or {}
    if isinstance(params, dict):
        for name, raw in params.items():
            try:
                par = plugin.parameters.get(name)
                if par is not None:
                    par.raw_value = min(1.0, max(0.0, float(raw)))
            except Exception:  # noqa: BLE001
                pass


def reset_parameters(plugin) -> None:
    """所有參數回到插件自己的預設值（面板的「重置」）。"""
    for _name, par in plugin_parameters(plugin):
        try:
            par.raw_value = float(par.default_raw_value)
        except Exception:  # noqa: BLE001
            pass


# ── 原廠介面視窗（Windows） ──────────────────────────────
# pedalboard 的 `show_editor()` 開的是 JUCE 的視窗，2026-10-29 實測（Dragonfly、MAutoPitch 都一樣）：
#   - 放在主螢幕左上角、內容區在 (0,0)，**整條標題列（含 ✕）在螢幕上緣外面**（視窗 rect 從 (-8,-31) 開始）
#     → 看起來沒有外框、關不掉、也拖不動。
#   - 標題寫死「Pedalboard」；沒有擁有者，點一下 MixMentor 就被蓋到後面（全螢幕時找不回來）。
# `show_editor()` 開視窗之後就卡在自己的訊息迴圈裡，所以由 `Step2Workspace` 在呼叫之前排一個 Qt 計時器
# （介面開著時 Qt 計時器照常跑），找到新開的視窗後呼叫 `arrange_editor_window()`。不是 Windows 就什麼都不做。

EDITOR_WINDOW_CLASS_PREFIX = "JUCE_"

if sys.platform == "win32":
    import ctypes
    import ctypes.wintypes as _wt

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _ENUM_PROC = ctypes.WINFUNCTYPE(_wt.BOOL, _wt.HWND, _wt.LPARAM)
    _user32.EnumWindows.argtypes = [_ENUM_PROC, _wt.LPARAM]
    _user32.GetWindowThreadProcessId.argtypes = [_wt.HWND, ctypes.POINTER(_wt.DWORD)]
    _user32.IsWindow.argtypes = [_wt.HWND]
    _user32.IsWindowVisible.argtypes = [_wt.HWND]
    _user32.GetClassNameW.argtypes = [_wt.HWND, _wt.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.argtypes = [_wt.HWND, _wt.LPWSTR, ctypes.c_int]
    _user32.SetWindowTextW.argtypes = [_wt.HWND, _wt.LPCWSTR]
    _user32.GetWindowRect.argtypes = [_wt.HWND, ctypes.POINTER(_wt.RECT)]
    _user32.MonitorFromWindow.argtypes = [_wt.HWND, _wt.DWORD]
    _user32.MonitorFromWindow.restype = _wt.HMONITOR
    _user32.GetWindowLongPtrW.argtypes = [_wt.HWND, ctypes.c_int]
    _user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    _user32.SetWindowLongPtrW.argtypes = [_wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
    _user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    _user32.SetWindowPos.argtypes = [_wt.HWND, _wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                     _wt.UINT]

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", _wt.DWORD), ("rcMonitor", _wt.RECT), ("rcWork", _wt.RECT), ("dwFlags", _wt.DWORD)]

    _user32.GetMonitorInfoW.argtypes = [_wt.HMONITOR, ctypes.POINTER(_MONITORINFO)]

_GWLP_HWNDPARENT = -8          # 頂層視窗的「擁有者」
_MONITOR_DEFAULTTONEAREST = 2
_SWP_NOSIZE, _SWP_NOZORDER, _SWP_NOACTIVATE = 0x0001, 0x0004, 0x0010


def _window_text(hwnd: int, getter) -> str:
    buf = ctypes.create_unicode_buffer(256)
    getter(hwnd, buf, 256)
    return buf.value


def editor_windows() -> set[int]:
    """這個行程目前看得到的 JUCE 頂層視窗（原廠介面）。開介面前後各抓一次，多出來的就是新開的。"""
    if sys.platform != "win32":
        return set()
    pid = os.getpid()
    found: set[int] = set()

    def visit(hwnd, _lparam):
        owner_pid = _wt.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner_pid))
        if (owner_pid.value == pid and _user32.IsWindowVisible(hwnd)
                and _window_text(hwnd, _user32.GetClassNameW).startswith(EDITOR_WINDOW_CLASS_PREFIX)):
            found.add(int(hwnd))
        return True

    _user32.EnumWindows(_ENUM_PROC(visit), 0)
    return found


@dataclass(frozen=True)
class EditorWindowInfo:
    """`editor_window_info()` 的結果（測試／除錯用）。座標都是實體像素。"""

    title: str
    owner: int
    rect: tuple[int, int, int, int]       # left, top, right, bottom（含看不見的邊框）
    work_area: tuple[int, int, int, int]  # 所在螢幕扣掉工作列的範圍


def _rect(hwnd: int) -> tuple[int, int, int, int]:
    r = _wt.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def _work_area(hwnd: int) -> tuple[int, int, int, int]:
    info = _MONITORINFO()
    info.cbSize = ctypes.sizeof(_MONITORINFO)
    _user32.GetMonitorInfoW(_user32.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONEAREST), ctypes.byref(info))
    w = info.rcWork
    return w.left, w.top, w.right, w.bottom


def editor_window_info(hwnd: int) -> EditorWindowInfo | None:
    if sys.platform != "win32" or not _user32.IsWindow(hwnd):
        return None
    return EditorWindowInfo(
        title=_window_text(hwnd, _user32.GetWindowTextW),
        owner=int(_user32.GetWindowLongPtrW(hwnd, _GWLP_HWNDPARENT)),
        rect=_rect(hwnd),
        work_area=_work_area(hwnd),
    )


def arrange_editor_window(hwnd: int, owner_hwnd: int, title: str) -> bool:
    """把 pedalboard 開出來的原廠介面視窗變成正常的視窗：
    - 標題改成 `title`（插件名稱）。
    - 擁有者設成 MixMentor 的視窗：永遠浮在它上面（全螢幕也一樣）、跟著它最小化。
    - 移進 MixMentor 所在螢幕的工作區、對齊 MixMentor 置中；視窗比工作區還高時貼齊上緣（標題列一定看得到）。
    失敗（視窗已經關了、不是 Windows）回傳 False，不丟例外：介面照樣能用。"""
    if sys.platform != "win32" or not _user32.IsWindow(hwnd):
        return False
    try:
        _user32.SetWindowTextW(hwnd, title)
        if owner_hwnd:
            _user32.SetWindowLongPtrW(hwnd, _GWLP_HWNDPARENT, owner_hwnd)
        left, top, right, bottom = _rect(hwnd)
        width, height = right - left, bottom - top
        anchor = owner_hwnd if owner_hwnd and _user32.IsWindow(owner_hwnd) else hwnd
        o_left, o_top, o_right, o_bottom = _rect(anchor)
        w_left, w_top, w_right, w_bottom = _work_area(anchor)
        x = o_left + (o_right - o_left - width) // 2
        y = o_top + (o_bottom - o_top - height) // 2
        x = max(w_left, min(x, w_right - width))
        y = max(w_top, min(y, w_bottom - height))  # 下界最後夾：放不下時優先保住標題列
        _user32.SetWindowPos(hwnd, None, x, y, 0, 0, _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE)
        return True
    except Exception:  # noqa: BLE001 - 只是擺位置，失敗也不能讓介面打不開
        return False


# ── 播放引擎用的處理器 ───────────────────────────────────

@dataclass
class VstProcessor:
    """把一個插件實體包成播放引擎的處理器（只在 audio callback 執行緒呼叫 `process()`）。

    - **延遲**：插件回報的延遲（`latency_samples`，例如 MAutoPitch 1024 個樣本＝23ms）就是它輸出
      晚多少（pedalboard 用 `reset=False` 串流處理時不會幫忙補償）。引擎依這個值把其他音軌延後對齊
      （`PlaybackEngine` 的延遲補償，2026-10-26）。
    - `enabled`（統一開關）：UI 執行緒寫、callback 讀，單一屬性原子寫入。**旁通時插件照樣跑**（輸出
      不用），乾訊號經過一條跟插件一樣長的延遲線——所以旁通／啟用的時間點完全一樣，切換那個 block 乾濕
      交叉淡化時兩邊是對齊的（不會一瞬間聽到兩個錯開的人聲），延遲也不會隨開關變來變去；插件一直是
      「熱」的，打開時不用重置、不會有延遲線清空造成的一段空白。代價：旁通時 CPU 照算。
    - 插件可能少回傳幾個樣本（內部緩衝）：少的部分在前面補零，之後照樣一個進一個出。
    - 插件丟例外：記在 `error`、之後輸出延遲過的乾訊號（不再呼叫插件），audio callback 不會掛掉，UI
      顯示錯誤；重新打開開關時先重置插件再試。
    - `tail_active()`：最近 `_TAIL_SILENCE_SEC` 內還有輸出＝尾巴還在（殘響／延遲類插件在人聲
      結束後要繼續餵零讓尾巴響完，跟內建 Reverb 一樣）。"""

    plugin: object
    sample_rate: int
    enabled: bool = True
    error: str = ""
    _was_on: bool = field(default=True, repr=False)
    _pending: np.ndarray | None = field(default=None, repr=False)
    _dry: np.ndarray | None = field(default=None, repr=False)  # 乾訊號延遲線（長度＝插件延遲）
    _needs_reset: bool = field(default=False, repr=False)
    _silent_frames: int = field(default=1 << 30, repr=False)

    def __post_init__(self) -> None:
        self._was_on = self.enabled

    @property
    def latency_samples(self) -> int:
        try:
            return max(0, int(self.plugin.reported_latency_samples or 0))
        except Exception:  # noqa: BLE001
            return 0

    def reset(self) -> None:
        """清掉插件內部狀態（尾巴、延遲線）跟乾訊號延遲線（引擎在位置不連續時呼叫）。"""
        try:
            self.plugin.reset()
        except Exception:  # noqa: BLE001
            pass
        self._pending = None
        self._dry = None
        self._silent_frames = 1 << 30

    def tail_active(self) -> bool:
        return (
            self.enabled and not self.error
            and self._silent_frames < int(_TAIL_SILENCE_SEC * self.sample_rate)
        )

    def _delay_dry(self, block: np.ndarray, latency: int) -> np.ndarray:
        """乾訊號延後 `latency` 個樣本（跟插件輸出對齊）。延遲改變時：變長＝補一段靜音，變短＝跳過最舊的。"""
        if latency <= 0:
            self._dry = None
            return block
        channels = block.shape[1]
        buf = self._dry
        if buf is None or buf.shape[1] != channels:
            buf = np.zeros((latency, channels), np.float32)
        elif buf.shape[0] < latency:
            buf = np.concatenate([np.zeros((latency - buf.shape[0], channels), np.float32), buf])
        elif buf.shape[0] > latency:
            buf = buf[buf.shape[0] - latency:]
        ext = np.concatenate([buf, block.astype(np.float32, copy=False)])
        self._dry = ext[block.shape[0]:]
        return ext[: block.shape[0]]

    def process(self, block: np.ndarray) -> np.ndarray:
        dry = self._delay_dry(block, self.latency_samples)
        now_on = self.enabled and not self.error
        was_on, self._was_on = self._was_on, now_on
        if self.error:
            return dry
        if self._needs_reset:  # 出錯後重新打開：先把插件清乾淨
            self._needs_reset = False
            try:
                self.plugin.reset()
            except Exception:  # noqa: BLE001
                pass
            self._pending = None
        try:
            wet = self._run(block)  # 旁通時也照跑（見類別說明）
        except Exception as exc:  # noqa: BLE001 - 插件出錯不能讓 audio callback 掛掉
            self.error = str(exc) or exc.__class__.__name__
            self._was_on = False
            self._needs_reset = True
            return dry
        out = _bypass_crossfade(dry, wet, was_on, now_on)
        peak = float(np.abs(out).max()) if out.size else 0.0
        self._silent_frames = self._silent_frames + block.shape[0] if peak < _TAIL_SILENCE_LEVEL else 0
        return out

    def _run(self, block: np.ndarray) -> np.ndarray:
        frames = block.shape[0]
        x = np.ascontiguousarray(block.T, dtype=np.float32)
        y = np.asarray(self.plugin.process(x, float(self.sample_rate), buffer_size=frames, reset=False),
                       dtype=np.float32)
        if y.ndim == 1:
            y = y[None, :]
        if y.shape[0] == 1:
            y = np.repeat(y, 2, axis=0)
        elif y.shape[0] > 2:
            y = y[:2]
        if self._pending is not None and self._pending.shape[1]:
            y = np.concatenate([self._pending, y], axis=1)
            self._pending = None
        n = y.shape[1]
        if n >= frames:
            if n > frames:
                self._pending = y[:, frames:]
            y = y[:, :frames]
        else:
            y = np.concatenate([np.zeros((2, frames - n), np.float32), y], axis=1)
        return np.ascontiguousarray(y.T)
