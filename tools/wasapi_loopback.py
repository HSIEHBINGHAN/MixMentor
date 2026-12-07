"""純 ctypes 的 WASAPI loopback 錄音器（Windows 限定，不需要額外套件）：錄「預設輸出裝置」
實際送出的混音，每個封包附 QPC 時間戳（`IAudioCaptureClient::GetBuffer` 的 `u64QPCPosition`，
100ns 單位）。QPC 跟 Python 的 `time.perf_counter()`、PortAudio 的 `PaUtil_GetTime()`（=
`stream.time`／`time_info.currentTime`）是同一個時鐘，所以「聲音真的被 Windows 送出去的時間」
可以直接跟 callback／UI 的時間比。給 `tools/meter_av_sync_test.py` 用。

注意：預設輸出裝置閒置（沒有任何程式在播）時 loopback 不會收到封包，要有東西在播才有資料。"""
import ctypes
import threading
import time
from ctypes import (HRESULT, POINTER, WINFUNCTYPE, Structure, byref, c_int64, c_uint32,
                    c_uint64, c_ulong, c_ushort, c_void_p)

import numpy as np

ole32 = ctypes.OleDLL("ole32")


class _GUID(Structure):
    _fields_ = [("Data1", c_ulong), ("Data2", c_ushort), ("Data3", c_ushort), ("Data4", ctypes.c_ubyte * 8)]


def _guid(s: str) -> _GUID:
    g = _GUID()
    ole32.CLSIDFromString(ctypes.c_wchar_p(s), byref(g))
    return g


class _WAVEFORMATEX(Structure):
    _pack_ = 1
    _fields_ = [("wFormatTag", c_ushort), ("nChannels", c_ushort), ("nSamplesPerSec", c_uint32),
                ("nAvgBytesPerSec", c_uint32), ("nBlockAlign", c_ushort), ("wBitsPerSample", c_ushort),
                ("cbSize", c_ushort)]


_CLSID_MMDeviceEnumerator = _guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
_IID_IMMDeviceEnumerator = _guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
_IID_IAudioClient = _guid("{1CB9AD4C-DBFA-4c32-B178-C2F568A703B2}")
_IID_IAudioCaptureClient = _guid("{C8ADBD64-E71E-48a0-A4DE-185C395CD317}")
_CLSCTX_ALL = 0x17
_AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
_AUDCLNT_BUFFERFLAGS_SILENT = 0x2


def _method(obj, index, *argtypes):
    """COM 介面第 index 個 vtable 方法（IUnknown 佔 0~2）。"""
    vtbl = ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents
    fn = WINFUNCTYPE(HRESULT, c_void_p, *argtypes)(vtbl[index])
    return lambda *args: fn(obj, *args)


class LoopbackRecorder:
    def __init__(self) -> None:
        self.packets: list[tuple[float, np.ndarray]] = []  # (第一個 frame 的 QPC 秒, 資料[frames, ch])
        self.sample_rate = 0
        self.channels = 0
        self.error: Exception | None = None
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()
        if not self._ready.wait(5.0):
            raise RuntimeError("WASAPI loopback 沒有啟動")
        if self.error is not None:
            raise self.error

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(3.0)

    def _run(self) -> None:
        try:
            ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
            enum = c_void_p()
            ole32.CoCreateInstance(byref(_CLSID_MMDeviceEnumerator), None, _CLSCTX_ALL,
                                   byref(_IID_IMMDeviceEnumerator), byref(enum))
            dev = c_void_p()
            _method(enum, 4, c_uint32, c_uint32, POINTER(c_void_p))(0, 0, byref(dev))  # eRender, eConsole
            client = c_void_p()
            _method(dev, 3, POINTER(_GUID), c_uint32, c_void_p, POINTER(c_void_p))(
                byref(_IID_IAudioClient), _CLSCTX_ALL, None, byref(client))
            pfmt = POINTER(_WAVEFORMATEX)()
            _method(client, 8, POINTER(POINTER(_WAVEFORMATEX)))(byref(pfmt))  # GetMixFormat
            fmt = pfmt.contents
            self.sample_rate, self.channels = fmt.nSamplesPerSec, fmt.nChannels
            if fmt.wBitsPerSample != 32:
                raise RuntimeError(f"mix format 不是 32-bit float（{fmt.wBitsPerSample} bit）")
            block_align = fmt.nBlockAlign
            _method(client, 3, c_uint32, c_uint32, c_int64, c_int64, c_void_p, c_void_p)(  # Initialize
                0, _AUDCLNT_STREAMFLAGS_LOOPBACK, 2_000_000, 0, pfmt, None)
            cap = c_void_p()
            _method(client, 14, POINTER(_GUID), POINTER(c_void_p))(  # GetService
                byref(_IID_IAudioCaptureClient), byref(cap))
            next_size = _method(cap, 5, POINTER(c_uint32))
            get_buffer = _method(cap, 3, POINTER(c_void_p), POINTER(c_uint32), POINTER(c_uint32),
                                 POINTER(c_uint64), POINTER(c_uint64))
            release = _method(cap, 4, c_uint32)
            _method(client, 10)()  # Start
            self._ready.set()
            n, data, frames, flags = c_uint32(), c_void_p(), c_uint32(), c_uint32()
            devpos, qpc = c_uint64(), c_uint64()
            while not self._stop.is_set():
                next_size(byref(n))
                while n.value:
                    get_buffer(byref(data), byref(frames), byref(flags), byref(devpos), byref(qpc))
                    nf = frames.value
                    if flags.value & _AUDCLNT_BUFFERFLAGS_SILENT or not data.value:
                        arr = np.zeros((nf, self.channels), np.float32)
                    else:
                        raw = ctypes.string_at(data.value, nf * block_align)
                        arr = np.frombuffer(raw, np.float32).reshape(nf, self.channels).copy()
                    self.packets.append((qpc.value * 1e-7, arr))
                    release(nf)
                    next_size(byref(n))
                time.sleep(0.002)
            _method(client, 11)()  # Stop
        except Exception as exc:  # noqa: BLE001
            self.error = exc
            self._ready.set()

    def signal(self) -> tuple[np.ndarray, np.ndarray]:
        """(mono 樣本, 每個樣本被 Windows 送出的 QPC 秒)。"""
        if not self.packets:
            return np.zeros(0), np.zeros(0)
        xs = [arr.mean(axis=1) for _, arr in self.packets]
        ts = [t0 + np.arange(len(arr)) / self.sample_rate for t0, arr in self.packets]
        return np.concatenate(xs), np.concatenate(ts)
