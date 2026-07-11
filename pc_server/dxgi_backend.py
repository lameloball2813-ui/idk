"""Real DXGI Desktop Duplication implementation via pure-ctypes COM.

This module implements the Windows Desktop Duplication API without any
third-party binaries or a compiled C extension. It talks to Direct3D 11 and
DXGI COM interfaces directly by walking their vtables with ctypes function
pointers.

Pipeline
--------
    D3D11CreateDevice
        -> ID3D11Device / ID3D11DeviceContext
    device.QueryInterface(IDXGIDevice)
        -> adapter.EnumOutputs(index)
        -> output.QueryInterface(IDXGIOutput1)
        -> output1.DuplicateOutput(device)  -> IDXGIOutputDuplication
    loop:
        dup.AcquireNextFrame()               -> IDXGIResource (a texture)
        resource.QueryInterface(ID3D11Texture2D)
        context.CopyResource(staging, frame) -> CPU-readable BGRA copy
        context.Map(staging) / read rows / Unmap
        dup.ReleaseFrame()

Only the vtable slots we actually use are declared, which keeps this
manageable while remaining faithful to the real ABI (slot ordering matters —
COM methods are indexed by their position in the interface, including all
inherited methods, starting with IUnknown's QueryInterface/AddRef/Release).

Windows-only. Import-safe elsewhere (guards on ctypes.windll).
"""
from __future__ import annotations

import ctypes
import struct
import time
from ctypes import (
    POINTER, byref, cast, c_void_p, c_uint, c_uint32, c_int, c_ubyte,
    c_float, c_longlong, Structure, c_size_t, c_wchar,
)
from typing import Optional

IS_WINDOWS = hasattr(ctypes, "windll")

# ---------------------------------------------------------------------------
# COM plumbing helpers
# ---------------------------------------------------------------------------
if IS_WINDOWS:
    from ctypes import HRESULT, WINFUNCTYPE
    S_OK = 0
    DXGI_ERROR_WAIT_TIMEOUT = 0x887A0027 - 0x100000000  # signed form
    DXGI_ERROR_ACCESS_LOST  = 0x887A0026 - 0x100000000
else:  # pragma: no cover - non-Windows import safety
    HRESULT = c_int
    def WINFUNCTYPE(restype, *argtypes):  # type: ignore
        return ctypes.CFUNCTYPE(restype, *argtypes)
    S_OK = 0
    DXGI_ERROR_WAIT_TIMEOUT = -0x100000000
    DXGI_ERROR_ACCESS_LOST = -0x100000000


class GUID(Structure):
    _fields_ = [
        ("Data1", c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", c_ubyte * 8),
    ]

    def __init__(self, hexstr: str):
        # hexstr like "{1234ABCD-....}"
        s = hexstr.strip("{}")
        parts = s.split("-")
        self.Data1 = int(parts[0], 16)
        self.Data2 = int(parts[1], 16)
        self.Data3 = int(parts[2], 16)
        rest = parts[3] + parts[4]
        for i in range(8):
            self.Data4[i] = int(rest[i * 2:i * 2 + 2], 16)


# Interface IIDs
IID_IDXGIDevice   = GUID("{54EC77FA-1377-44E6-8C32-88FD5F44C84C}")
IID_IDXGIAdapter  = GUID("{2411E7E1-12AC-4CCF-BD14-9798E8534DC9}")
IID_IDXGIOutput   = GUID("{AE02EEDB-C735-4690-8D52-5A8DC20213AA}")
IID_IDXGIOutput1  = GUID("{00CDDEA8-939B-4B83-A340-A685226666CC}")
IID_ID3D11Texture2D = GUID("{6F15AAF2-D208-4E89-9AB4-489535D34F9C}")
IID_IDXGIResource = GUID("{035F3AB4-482E-4E50-B41F-8A7F8BD8960B}")


def _vtbl_func(index, restype, *argtypes):
    """Build a callable for a COM method at vtable slot `index`.

    A COM interface pointer points to a pointer to the vtable (an array of
    function pointers). We read the vtable, index into it, and cast the slot
    to a callable with the given prototype.
    """
    proto = WINFUNCTYPE(restype, c_void_p, *argtypes)

    def call(this: c_void_p, *args):
        # this -> [ *vtable ] -> [ fn0, fn1, ... ]
        vtable = cast(this, POINTER(c_void_p))[0]
        fn_ptr = cast(vtable, POINTER(c_void_p))[index]
        fn = proto(fn_ptr)
        return fn(this, *args)

    return call


# IUnknown slots (present at the start of every interface)
_QueryInterface = _vtbl_func(0, HRESULT, POINTER(GUID), POINTER(c_void_p))
_AddRef         = _vtbl_func(1, c_uint)
_Release        = _vtbl_func(2, c_uint)


def _release(ptr: c_void_p):
    if ptr:
        _Release(ptr)


def _qi(ptr: c_void_p, iid: GUID) -> c_void_p:
    out = c_void_p()
    hr = _QueryInterface(ptr, byref(iid), byref(out))
    if hr != S_OK:
        raise OSError(f"QueryInterface failed hr={hr:#010x}")
    return out


# ---------------------------------------------------------------------------
# D3D11 / DXGI structs
# ---------------------------------------------------------------------------
class DXGI_OUTDUPL_FRAME_INFO(Structure):
    _fields_ = [
        ("LastPresentTime", c_longlong),
        ("LastMouseUpdateTime", c_longlong),
        ("AccumulatedFrames", c_uint32),
        ("RectsCoalesced", c_int),
        ("ProtectedContentMaskedOut", c_int),
        ("PointerPosition", c_longlong * 2),
        ("TotalMetadataBufferSize", c_uint32),
        ("PointerShapeBufferSize", c_uint32),
    ]


class D3D11_TEXTURE2D_DESC(Structure):
    _fields_ = [
        ("Width", c_uint32),
        ("Height", c_uint32),
        ("MipLevels", c_uint32),
        ("ArraySize", c_uint32),
        ("Format", c_uint32),
        ("SampleDesc_Count", c_uint32),
        ("SampleDesc_Quality", c_uint32),
        ("Usage", c_uint32),
        ("BindFlags", c_uint32),
        ("CPUAccessFlags", c_uint32),
        ("MiscFlags", c_uint32),
    ]


class D3D11_MAPPED_SUBRESOURCE(Structure):
    _fields_ = [
        ("pData", c_void_p),
        ("RowPitch", c_uint32),
        ("DepthPitch", c_uint32),
    ]


# Constants
DXGI_FORMAT_B8G8R8A8_UNORM = 87
D3D11_USAGE_STAGING = 3
D3D11_CPU_ACCESS_READ = 0x20000
D3D11_MAP_READ = 1
D3D11_SDK_VERSION = 7
D3D_DRIVER_TYPE_HARDWARE = 1
D3D_DRIVER_TYPE_UNKNOWN = 0

# vtable indices (device, context, output1, duplication, resource, texture)
# ID3D11Device:  IUnknown(0-2), then CreateBuffer(3), CreateTexture1D(4),
#                CreateTexture2D(5), ...
_Device_CreateTexture2D = _vtbl_func(
    5, HRESULT, POINTER(D3D11_TEXTURE2D_DESC), c_void_p, POINTER(c_void_p))

# ID3D11DeviceContext: IUnknown(0-2), ... CopyResource is slot 47, Map 14, Unmap 15
_Context_Map = _vtbl_func(
    14, HRESULT, c_void_p, c_uint32, c_uint32, c_uint32,
    POINTER(D3D11_MAPPED_SUBRESOURCE))
_Context_Unmap = _vtbl_func(15, None, c_void_p, c_uint32)
_Context_CopyResource = _vtbl_func(47, None, c_void_p, c_void_p)

# IDXGIOutput1: IUnknown(0-2), IDXGIObject(3-6), IDXGIOutput(7-14),
#               then GetDisplayModeList1(15)... DuplicateOutput is slot 22.
_Output1_DuplicateOutput = _vtbl_func(
    22, HRESULT, c_void_p, POINTER(c_void_p))

# IDXGIOutputDuplication: IUnknown(0-2), IDXGIObject(3-6),
#   GetDesc(7), AcquireNextFrame(8), GetFrameDirtyRects(9),
#   GetFrameMoveRects(10), GetFramePointerShape(11), MapDesktopSurface(12),
#   UnMapDesktopSurface(13), ReleaseFrame(14)
_Dup_AcquireNextFrame = _vtbl_func(
    8, HRESULT, c_uint32, POINTER(DXGI_OUTDUPL_FRAME_INFO), POINTER(c_void_p))
_Dup_ReleaseFrame = _vtbl_func(14, HRESULT)

# IDXGIDevice: IUnknown(0-2), IDXGIObject(3-6), GetAdapter(7)
_Device_GetAdapter = _vtbl_func(7, HRESULT, POINTER(c_void_p))
# IDXGIAdapter: ...IDXGIObject(3-6), EnumOutputs(7)
_Adapter_EnumOutputs = _vtbl_func(7, HRESULT, c_uint32, POINTER(c_void_p))


class DXGIDuplication:
    """Owns the D3D11 device/context, the output duplication object, and a
    reusable staging texture for CPU readback."""

    def __init__(self, monitor_index: int = 0):
        if not IS_WINDOWS:
            raise OSError("DXGI requires Windows")
        self.monitor_index = monitor_index
        self.width = 0
        self.height = 0
        self._device = c_void_p()
        self._context = c_void_p()
        self._dup = c_void_p()
        self._staging = c_void_p()
        self._staging_pitch = 0
        self._d3d11 = ctypes.windll.d3d11
        self._d3d11.D3D11CreateDevice.restype = HRESULT
        self._d3d11.D3D11CreateDevice.argtypes = [
            c_void_p, c_uint32, c_void_p, c_uint32, c_void_p, c_uint32,
            c_uint32, POINTER(c_void_p), POINTER(c_uint32), POINTER(c_void_p),
        ]
        self._init()

    # ------------------------------------------------------------------

    def _init(self) -> None:
        feature_level = c_uint32(0)
        hr = self._d3d11.D3D11CreateDevice(
            None,                       # pAdapter (use default)
            D3D_DRIVER_TYPE_HARDWARE,   # hardware GPU
            None,                       # software rasterizer
            0,                          # flags
            None, 0,                    # feature levels (default)
            D3D11_SDK_VERSION,
            byref(self._device),
            byref(feature_level),
            byref(self._context),
        )
        if hr != S_OK:
            raise OSError(f"D3D11CreateDevice failed hr={hr & 0xffffffff:#010x}")

        # device -> IDXGIDevice -> adapter -> output(index) -> IDXGIOutput1
        dxgi_device = _qi(self._device, IID_IDXGIDevice)
        try:
            adapter = c_void_p()
            hr = _Device_GetAdapter(dxgi_device, byref(adapter))
            if hr != S_OK:
                raise OSError(f"GetAdapter failed hr={hr:#010x}")
            try:
                output = c_void_p()
                hr = _Adapter_EnumOutputs(adapter, self.monitor_index, byref(output))
                if hr != S_OK:
                    raise OSError(
                        f"EnumOutputs({self.monitor_index}) failed hr={hr:#010x}")
                try:
                    output1 = _qi(output, IID_IDXGIOutput1)
                    try:
                        hr = _Output1_DuplicateOutput(
                            output1, self._device, byref(self._dup))
                        if hr != S_OK:
                            raise OSError(
                                f"DuplicateOutput failed hr={hr & 0xffffffff:#010x} "
                                "(are you in an RDP session? that blocks capture)")
                    finally:
                        _release(output1)
                finally:
                    _release(output)
            finally:
                _release(adapter)
        finally:
            _release(dxgi_device)

    # ------------------------------------------------------------------

    def _ensure_staging(self, width: int, height: int) -> None:
        if self._staging and self.width == width and self.height == height:
            return
        if self._staging:
            _release(self._staging)
            self._staging = c_void_p()
        desc = D3D11_TEXTURE2D_DESC(
            Width=width, Height=height, MipLevels=1, ArraySize=1,
            Format=DXGI_FORMAT_B8G8R8A8_UNORM,
            SampleDesc_Count=1, SampleDesc_Quality=0,
            Usage=D3D11_USAGE_STAGING, BindFlags=0,
            CPUAccessFlags=D3D11_CPU_ACCESS_READ, MiscFlags=0,
        )
        hr = _Device_CreateTexture2D(self._device, byref(desc), None,
                                     byref(self._staging))
        if hr != S_OK:
            raise OSError(f"CreateTexture2D(staging) failed hr={hr & 0xffffffff:#010x}")
        self.width = width
        self.height = height

    # ------------------------------------------------------------------

    def next_frame(self, timeout_ms: int = 100) -> Optional[tuple[bytes, int]]:
        """Acquire, copy and return one frame as tightly-packed BGRA bytes.

        Returns None on timeout (no screen update within timeout_ms), which is
        normal on a static desktop — the caller should just try again.
        """
        frame_info = DXGI_OUTDUPL_FRAME_INFO()
        resource = c_void_p()
        hr = _Dup_AcquireNextFrame(self._dup, timeout_ms, byref(frame_info),
                                   byref(resource))
        if hr == DXGI_ERROR_WAIT_TIMEOUT:
            return None
        if hr == DXGI_ERROR_ACCESS_LOST:
            # Mode change / resolution change / secure desktop — reinit.
            self._reinit()
            return None
        if hr != S_OK:
            raise OSError(f"AcquireNextFrame failed hr={hr & 0xffffffff:#010x}")

        try:
            # resource -> ID3D11Texture2D
            texture = _qi(resource, IID_ID3D11Texture2D)
            try:
                # Determine size from the desktop image; we assume it matches
                # the duplication's output dimensions. Create/reuse staging.
                # (Width/height are known from the first frame's copy.)
                # We read the texture desc by mapping the staging after copy;
                # to size the staging correctly we query the source desc.
                w, h = self._texture_size(texture)
                self._ensure_staging(w, h)
                _Context_CopyResource(self._context, self._staging, texture)
                return self._read_staging(), int(time.time() * 1_000_000)
            finally:
                _release(texture)
        finally:
            _release(resource)
            _Dup_ReleaseFrame(self._dup)

    # ------------------------------------------------------------------

    # ID3D11Texture2D::GetDesc is slot 10 (IUnknown 0-2, ID3D11DeviceChild
    # 3-6, ID3D11Resource 7-9, GetType is in resource, then GetDesc at 10).
    _Texture_GetDesc = staticmethod(
        _vtbl_func(10, None, POINTER(D3D11_TEXTURE2D_DESC)))

    def _texture_size(self, texture: c_void_p) -> tuple[int, int]:
        desc = D3D11_TEXTURE2D_DESC()
        self._Texture_GetDesc(texture, byref(desc))
        return desc.Width, desc.Height

    def _read_staging(self) -> bytes:
        mapped = D3D11_MAPPED_SUBRESOURCE()
        hr = _Context_Map(self._context, self._staging, 0, D3D11_MAP_READ, 0,
                          byref(mapped))
        if hr != S_OK:
            raise OSError(f"Map(staging) failed hr={hr & 0xffffffff:#010x}")
        try:
            row_bytes = self.width * 4
            pitch = mapped.RowPitch
            src = cast(mapped.pData, POINTER(c_ubyte))
            if pitch == row_bytes:
                # Tightly packed — one contiguous copy.
                return bytes(bytearray(
                    (c_ubyte * (row_bytes * self.height)).from_address(mapped.pData)))
            # Padded rows — copy row by row, stripping the pitch padding.
            out = bytearray(row_bytes * self.height)
            base = mapped.pData
            for y in range(self.height):
                row = (c_ubyte * row_bytes).from_address(base + y * pitch)
                out[y * row_bytes:(y + 1) * row_bytes] = bytes(row)
            return bytes(out)
        finally:
            _Context_Unmap(self._context, self._staging, 0)

    # ------------------------------------------------------------------

    def _reinit(self) -> None:
        try:
            if self._dup:
                _release(self._dup)
                self._dup = c_void_p()
        finally:
            # Re-run duplication setup against the (possibly changed) output.
            try:
                self._init_duplication_only()
            except Exception:
                pass

    def _init_duplication_only(self) -> None:
        dxgi_device = _qi(self._device, IID_IDXGIDevice)
        try:
            adapter = c_void_p()
            _Device_GetAdapter(dxgi_device, byref(adapter))
            try:
                output = c_void_p()
                _Adapter_EnumOutputs(adapter, self.monitor_index, byref(output))
                try:
                    output1 = _qi(output, IID_IDXGIOutput1)
                    try:
                        _Output1_DuplicateOutput(output1, self._device,
                                                 byref(self._dup))
                    finally:
                        _release(output1)
                finally:
                    _release(output)
            finally:
                _release(adapter)
        finally:
            _release(dxgi_device)

    # ------------------------------------------------------------------

    def close(self) -> None:
        for ptr_name in ("_staging", "_dup", "_context", "_device"):
            ptr = getattr(self, ptr_name, None)
            if ptr:
                try:
                    _release(ptr)
                except Exception:
                    pass
                setattr(self, ptr_name, c_void_p())
