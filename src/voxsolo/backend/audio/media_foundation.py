"""Decode the first audio track through the Windows Media Foundation Source Reader."""

import ctypes as ct
import os

import numpy as np

from .windows_endpoints import _guid, _HRESULT, _method, _REF, _release, com_apartment


_DWORD = ct.c_uint32
_SOURCE_AUDIO = 0xFFFFFFFD
_SOURCE_ALL = 0xFFFFFFFE
_END_OF_STREAM = 2
_FORMAT_CHANGED = 0x20
_MAJOR_TYPE = _guid("48EBA18E-F8C9-4687-BF11-0A74C9F96A8F")
_SUBTYPE = _guid("F7E34C9A-42E8-4714-B74B-CB29D72C35E5")
_AUDIO = _guid("73647561-0000-0010-8000-00AA00389B71")
_PCM = _guid("00000001-0000-0010-8000-00AA00389B71")
_CHANNELS = _guid("37E48BF5-645E-4C5B-89DE-ADA9E29B696A")
_SAMPLE_RATE = _guid("5FAEEAE7-0290-4C31-9E8A-C534F68D9DBA")
_BITS_PER_SAMPLE = _guid("F2DEB57F-40FA-4764-AA33-ED4F2D1FF669")


def _checked(status):
    if status >= 0:
        return
    error = status & 0xFFFFFFFF
    if error == 0xC00D36B3:  # MF_E_INVALIDSTREAMNUMBER
        raise ValueError("该文件没有音轨。")
    if error == 0xC00D5212:  # MF_E_TOPO_CODEC_NOT_FOUND
        raise ValueError("Windows 缺少读取此音轨所需的解码组件。")
    raise ValueError("无法读取此音轨。请检查文件是否损坏，或音频编码是否受支持。")


def _function(library, name, *arguments):
    call = getattr(library, name)
    call.argtypes = arguments
    call.restype = _HRESULT
    return call


def _pcm_format(reader):
    media_type = _REF()
    current = _method(reader, 6, _HRESULT, _DWORD, ct.POINTER(_REF))  # GetCurrentMediaType
    _checked(current(reader, _SOURCE_AUDIO, ct.byref(media_type)))
    with _release(media_type):
        get = _method(media_type, 7, _HRESULT, _REF, ct.POINTER(_DWORD))  # GetUINT32
        values = []
        for key in (_SAMPLE_RATE, _CHANNELS, _BITS_PER_SAMPLE):
            output = _DWORD()
            _checked(get(media_type, key, ct.byref(output)))
            values.append(output.value)
    rate, channels, bits = values
    if not rate or not channels or bits not in (16, 32):
        raise ValueError("此音轨的 PCM 采样格式暂不支持。")
    return rate, channels, bits


def _read_mono(sample, channels, bits):
    pointer = _REF()
    convert = _method(sample, 41, _HRESULT, ct.POINTER(_REF))  # ConvertToContiguousBuffer
    _checked(convert(sample, ct.byref(pointer)))
    with _release(pointer):
        start = _REF()
        size = _DWORD()
        lock = _method(pointer, 3, _HRESULT, ct.POINTER(_REF), _REF, ct.POINTER(_DWORD))
        _checked(lock(pointer, ct.byref(start), None, ct.byref(size)))
        try:
            frame_size = channels * (bits // 8)
            if size.value % frame_size:
                raise ValueError("此音轨包含不完整的采样数据。")
            if not size.value:
                return np.empty(0, dtype=np.float32)
            raw = (ct.c_char * size.value).from_address(start.value)
            pcm = np.frombuffer(raw, dtype=f"<i{bits // 8}").reshape(-1, channels)
            mono = pcm.mean(axis=1, dtype=np.float64) if channels > 1 else pcm[:, 0].astype(np.float64)
            return (mono / (1 << (bits - 1))).astype(np.float32)
        finally:
            _method(pointer, 4, _HRESULT)(pointer)  # Unlock


def _decode(reader, platform, cancel):
    select = _method(reader, 4, _HRESULT, _DWORD, ct.c_int)  # SetStreamSelection
    _checked(select(reader, _SOURCE_ALL, False))
    _checked(select(reader, _SOURCE_AUDIO, True))
    media_type = _REF()
    create_type = _function(platform, "MFCreateMediaType", ct.POINTER(_REF))
    _checked(create_type(ct.byref(media_type)))
    with _release(media_type):
        set_guid = _method(media_type, 24, _HRESULT, _REF, _REF)  # SetGUID
        _checked(set_guid(media_type, _MAJOR_TYPE, _AUDIO))
        _checked(set_guid(media_type, _SUBTYPE, _PCM))
        set_type = _method(reader, 7, _HRESULT, _DWORD, _REF, _REF)  # SetCurrentMediaType
        _checked(set_type(reader, _SOURCE_AUDIO, None, media_type))
    rate, channels, bits = _pcm_format(reader)
    read = _method(reader, 9, _HRESULT, _DWORD, _DWORD, _REF,
                   ct.POINTER(_DWORD), _REF, ct.POINTER(_REF))  # ReadSample
    chunks = []
    while not cancel.is_set():
        flags, sample = _DWORD(), _REF()
        _checked(read(reader, _SOURCE_AUDIO, 0, None, ct.byref(flags), None, ct.byref(sample)))
        if sample:
            with _release(sample):
                if flags.value & _FORMAT_CHANGED and _pcm_format(reader) != (rate, channels, bits):
                    raise ValueError("此音轨中途改变了采样格式，无法转换。")
                chunks.append(_read_mono(sample, channels, bits))
        if flags.value & 1:  # MF_SOURCE_READERF_ERROR
            raise ValueError("读取音轨时解码中断。")
        if flags.value & _END_OF_STREAM:
            return (np.concatenate(chunks) if chunks else np.empty(0, dtype=np.float32)), rate
    return None


def decode_mpeg_audio(path, cancel):
    if os.name != "nt":
        raise ValueError("读取 M4A、AAC 和 MP4 音轨需要 Windows 媒体组件。")
    try:
        platform = ct.WinDLL("mfplat.dll")
        source_reader = ct.WinDLL("mfreadwrite.dll")
    except OSError as error:
        raise ValueError("Windows 缺少媒体组件，暂时无法读取此音轨。") from error
    with com_apartment():
        startup = _function(platform, "MFStartup", _DWORD, _DWORD)
        _checked(startup(0x00020070, 1))  # MF_VERSION, MFSTARTUP_LITE
        try:
            pointer = _REF()
            create = _function(source_reader, "MFCreateSourceReaderFromURL", ct.c_wchar_p, _REF, ct.POINTER(_REF))
            _checked(create(str(path), None, ct.byref(pointer)))
            with _release(pointer):
                return _decode(pointer, platform, cancel)
        finally:
            _function(platform, "MFShutdown")()
