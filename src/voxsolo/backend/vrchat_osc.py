"""Submit local OSC Push-to-Talk controls to VRChat."""

from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
import re
import socket
from struct import pack
from time import sleep


_LOCALHOST = "127.0.0.1"
_VOICE = "/input/Voice"
_VOICE_COMMAND = b"/input/Voice\0\0\0\0,i\0\0"
_ADVERTISED_QUERY = re.compile(r"Advertising Service (VRChat-Client[\w-]*) of type OSCQuery on (\d+)\b")
_MICROPHONE = re.compile(r"Microphone device changing to '(.+)'\s*$")
_CABLE_OUTPUT = re.compile(r"CABLE Output\s*\(VB-Audio Virtual Cable\)", re.IGNORECASE)
_PTT_VALUES = re.compile(r"Push-To-Talk Mode,\s*0\s*=\s*Muted\s+and\s+1\s*=\s*Unmuted\b", re.IGNORECASE)
_MIC_MODE = re.compile(r"VRC_INPUT_MIC_MODE(?:_h\d+)?\Z")
_QUERY_SECONDS = 0.25
_RETRY_SECONDS = 0.02
_SEND_COUNT = 3


def _push_to_talk_enabled():
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\VRChat\VRChat") as settings:
            for index in range(winreg.QueryInfoKey(settings)[1]):
                name, value, kind = winreg.EnumValue(settings, index)
                if _MIC_MODE.fullmatch(name) and kind == winreg.REG_DWORD:
                    return value == 0
    except OSError:
        return False
    return False


class VrchatOsc:
    """Validate the game connection and send the tested integer PTT commands."""

    def __init__(self, *, log_dir=None):
        self._log_dir = Path(log_dir) if log_dir is not None else Path.home() / "AppData/LocalLow/VRChat/VRChat"
        self._sender = None
        self._remote = None
        self._service = None

    def _discover(self):
        latest = max(self._log_dir.glob("output_log*.txt"), default=None)
        advertisement = None
        microphone = None
        if latest is not None:
            with latest.open(encoding="utf-8", errors="replace") as log:
                for line in log:
                    match = _ADVERTISED_QUERY.search(line)
                    if match is not None:
                        advertisement = match
                    match = _MICROPHONE.search(line)
                    if match is not None:
                        microphone = match[1]
        if advertisement is None:
            raise RuntimeError("找不到 VRChat OSCQuery 服务。请先开启游戏内 OSC 后再启动变声。")
        if microphone is None or _CABLE_OUTPUT.fullmatch(microphone) is None:
            raise RuntimeError("请在 VRChat 内把麦克风设为 CABLE Output，再启动游戏发言。")
        name, port = advertisement.groups()
        query_port = int(port)
        if not 0 < query_port <= 65535:
            raise RuntimeError("VRChat OSCQuery 端口无效，请重启游戏后重试。")
        return name, query_port

    @staticmethod
    def _query(port, path):
        connection = HTTPConnection(_LOCALHOST, port, timeout=_QUERY_SECONDS)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            if response.status != 200:
                raise RuntimeError(f"VRChat OSCQuery 无法读取 {path}。")
            body = json.loads(response.read(16384))
        finally:
            connection.close()
        if not isinstance(body, dict):
            raise RuntimeError(f"VRChat OSCQuery 的 {path} 返回格式异常。")
        return body

    def __enter__(self):
        if self._sender is not None:
            raise RuntimeError("VRChat OSC 已打开。")
        if not _push_to_talk_enabled():
            raise RuntimeError("请在 VRChat 内把麦克风模式设为按住发言，再启动游戏发言。")
        try:
            name, query_port = self._discover()
            host = self._query(query_port, "/?HOST_INFO")
            port = host.get("OSC_PORT")
            if (host.get("NAME") != name or host.get("OSC_IP") != _LOCALHOST or host.get("OSC_TRANSPORT") != "UDP"
                    or type(port) is not int or not 0 < port <= 65535):
                raise RuntimeError("VRChat OSCQuery 返回的服务信息无效，请检查游戏 OSC 设置。")
            voice = self._query(query_port, _VOICE)
            description = voice.get("DESCRIPTION")
            if (voice.get("FULL_PATH") != _VOICE or voice.get("ACCESS") not in (2, 3)
                    or not isinstance(description, str) or _PTT_VALUES.search(description) is None):
                raise RuntimeError("VRChat OSCQuery 没有提供可识别的按住发言控制。")
            self._remote = (_LOCALHOST, port)
            self._sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self._service = (name, query_port)
        except (OSError, HTTPException, ValueError) as error:
            raise RuntimeError("无法连接 VRChat OSCQuery，请确认游戏已开启 OSC。") from error
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.mute_now()
        if self._sender is not None:
            self._sender.close()
        self._sender = None

    def set_muted(self, muted: bool, cancel):
        if self._sender is None:
            raise RuntimeError("VRChat OSC 尚未打开。")
        if not muted:
            if not _push_to_talk_enabled():
                raise RuntimeError("VRChat 麦克风模式已改变，请设回按住发言后重试。")
            try:
                if self._discover() != self._service:
                    raise RuntimeError("VRChat OSCQuery 服务已改变，请重新启动游戏发言。")
            except OSError as error:
                raise RuntimeError("无法核对 VRChat 的当前麦克风，请重新启动游戏发言。") from error
        packet = _VOICE_COMMAND + pack(">i", int(not muted))
        try:
            for index in range(_SEND_COUNT):
                if cancel.is_set() or (index > 0 and cancel.wait(_RETRY_SECONDS)):
                    raise InterruptedError("已取消 VRChat 语音操作。")
                self._sender.sendto(packet, self._remote)
        except InterruptedError:
            raise
        except OSError as error:
            raise RuntimeError("无法发送 VRChat 开麦或静音指令，请检查游戏内 OSC。") from error

    def mute_now(self):
        if self._sender is None:
            return
        packet = _VOICE_COMMAND + pack(">i", 0)
        for index in range(_SEND_COUNT):
            if index > 0:
                sleep(_RETRY_SECONDS)
            try:
                self._sender.sendto(packet, self._remote)
            except OSError:
                continue
