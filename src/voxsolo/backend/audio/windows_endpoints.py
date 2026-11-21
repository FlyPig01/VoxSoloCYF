"""Read-only Windows Core Audio endpoint identity and default-role queries."""

from contextlib import contextmanager
import ctypes
import os
import re
from uuid import UUID


_HRESULT = ctypes.c_long
_REF = ctypes.c_void_p
_DEVICE_ENUMERATOR = "BCDE0395-E52F-467C-8E3D-C4579291692E"
_IID_DEVICE_ENUMERATOR = "A95664D2-9614-4F35-A746-DE8DB63617E6"
_FRIENDLY_NAME = ("A45C254E-DF1C-4EFD-8020-67D146A850E0", 14)
_DESCRIPTION = ("A45C254E-DF1C-4EFD-8020-67D146A850E0", 2)
_ADAPTER_NAME = ("026E516E-B814-414B-83CD-856D6FEF4822", 2)
_NO_DEVICE = 0x80070490
_CAPTURE_ROLES = ("console", "multimedia", "communications")
_PRODUCT_NAME = re.compile(r"\bvb-audio (?:virtual cable|cable)(?:\b|$)", re.IGNORECASE)
_STANDARD_CABLE = re.compile(r"(?:\d+[- ]+)?vb-audio virtual cable", re.IGNORECASE)


class _PropertyKey(ctypes.Structure):
    _fields_ = [("fmtid", ctypes.c_ubyte * 16), ("pid", ctypes.c_uint32)]


class _PropertyValue(ctypes.Structure):
    # PROPVARIANT includes variants larger than a single pointer.
    _fields_ = [("kind", ctypes.c_uint16), ("reserved", ctypes.c_uint16 * 3),
                ("data", _REF * 2)]


def _guid(value):
    return (ctypes.c_ubyte * 16).from_buffer_copy(UUID(value).bytes_le)


def _method(obj, index, result_type, *parameter_types):
    vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(_REF))).contents
    return ctypes.WINFUNCTYPE(result_type, _REF, *parameter_types)(vtable[index])


def _check(result):
    if result < 0:
        raise OSError(f"Windows Core Audio HRESULT 0x{result & 0xffffffff:08X}")


@contextmanager
def com_apartment():
    """Initialize COM for the current thread if it has no apartment yet."""
    if os.name != "nt":
        yield
        return
    ole = ctypes.WinDLL("ole32")
    ole.CoInitializeEx.argtypes = (_REF, ctypes.c_ulong)
    ole.CoInitializeEx.restype = _HRESULT
    ole.CoUninitialize.argtypes = ()
    ole.CoUninitialize.restype = None
    result = ole.CoInitializeEx(None, 0)
    if result & 0xffffffff != 0x80010106:  # RPC_E_CHANGED_MODE
        _check(result)
    try:
        yield
    finally:
        if result in (0, 1):
            ole.CoUninitialize()


@contextmanager
def _release(obj):
    try:
        yield obj
    finally:
        _method(obj, 2, ctypes.c_ulong)(obj)


def _property(store, key_spec):
    guid, pid = key_spec
    key = _PropertyKey(_guid(guid), pid)
    value = _PropertyValue()
    get_value = _method(store, 5, _HRESULT, ctypes.POINTER(_PropertyKey), ctypes.POINTER(_PropertyValue))
    _check(get_value(store, ctypes.byref(key), ctypes.byref(value)))
    try:
        return ctypes.wstring_at(value.data[0]) if value.kind == 31 and value.data[0] else ""
    finally:
        clear = ctypes.WinDLL("ole32").PropVariantClear
        clear.argtypes = (ctypes.POINTER(_PropertyValue),)
        clear.restype = _HRESULT
        clear(ctypes.byref(value))


def endpoint_info(endpoint):
    """Read the public IMMDevice interface without taking ownership of the pointer."""
    identifier = _REF()
    _check(_method(endpoint, 5, _HRESULT, ctypes.POINTER(_REF))(endpoint, ctypes.byref(identifier)))
    try:
        endpoint_id = ctypes.wstring_at(identifier)
    finally:
        free = ctypes.WinDLL("ole32").CoTaskMemFree
        free.argtypes = (_REF,)
        free.restype = None
        free(identifier)

    properties = _REF()
    _check(_method(endpoint, 4, _HRESULT, ctypes.c_ulong, ctypes.POINTER(_REF))(
        endpoint, 0, ctypes.byref(properties)))
    with _release(properties):
        return {"endpoint_id": endpoint_id, "name": _property(properties, _FRIENDLY_NAME),
                "adapter_name": _property(properties, _ADAPTER_NAME),
                "description": _property(properties, _DESCRIPTION)}


def endpoint_active(endpoint):
    state = ctypes.c_ulong()
    _check(_method(endpoint, 6, _HRESULT, ctypes.POINTER(ctypes.c_ulong))(endpoint, ctypes.byref(state)))
    return state.value == 1  # DEVICE_STATE_ACTIVE


@contextmanager
def _enumerator():
    with com_apartment():
        pointer = _REF()
        ole = ctypes.WinDLL("ole32")
        ole.CoCreateInstance.argtypes = (_REF, _REF, ctypes.c_ulong, _REF, ctypes.POINTER(_REF))
        ole.CoCreateInstance.restype = _HRESULT
        _check(ole.CoCreateInstance(_guid(_DEVICE_ENUMERATOR), None, 1,
                                    _guid(_IID_DEVICE_ENUMERATOR), ctypes.byref(pointer)))
        with _release(pointer):
            yield pointer


def default_capture_endpoints():
    """Return endpoint details for each default recording role without opening any stream."""
    with _enumerator() as enumerator:
        get_default = _method(enumerator, 4, _HRESULT, ctypes.c_int, ctypes.c_int, ctypes.POINTER(_REF))
        result = {}
        for role, label in enumerate(_CAPTURE_ROLES):
            pointer = _REF()
            status = get_default(enumerator, 1, role, ctypes.byref(pointer))
            if status & 0xffffffff == _NO_DEVICE:
                result[label] = None
                continue
            _check(status)
            with _release(pointer):
                result[label] = endpoint_info(pointer)
        return result


def is_cable_endpoint(info):
    """Recognize an endpoint by VB-Audio adapter metadata, including renamed endpoints."""
    return any(_PRODUCT_NAME.search(info.get(field, "")) for field in ("adapter_name", "name"))


def is_standard_cable(info):
    return bool(_STANDARD_CABLE.fullmatch(info.get("adapter_name", "")))


def is_cable_present():
    """Detect the installed standard cable even when its devices are disabled."""
    with _enumerator() as enumerator:
        devices = _REF()
        enumerate_endpoints = _method(enumerator, 3, _HRESULT, ctypes.c_int, ctypes.c_ulong, ctypes.POINTER(_REF))
        # eAll, active | disabled | unplugged. Ignore obsolete non-present devices.
        _check(enumerate_endpoints(enumerator, 2, 0xb, ctypes.byref(devices)))
        with _release(devices):
            count = ctypes.c_uint()
            _check(_method(devices, 3, _HRESULT, ctypes.POINTER(ctypes.c_uint))(devices, ctypes.byref(count)))
            item = _method(devices, 4, _HRESULT, ctypes.c_uint, ctypes.POINTER(_REF))
            for index in range(count.value):
                endpoint = _REF()
                _check(item(devices, index, ctypes.byref(endpoint)))
                with _release(endpoint):
                    info = endpoint_info(endpoint)
                    if is_standard_cable(info):
                        return True
    return False


def default_input_check():
    try:
        captures = default_capture_endpoints()
    except (OSError, AttributeError):
        return 13
    return 12 if any(info and is_cable_endpoint(info) for info in captures.values()) else 0
