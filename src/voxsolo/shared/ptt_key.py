"""Shared PC PTT key names and virtual-key codes."""

DEFAULT_KEY = "F8"

VK = {
    **{f"F{i}": 0x6F + i for i in range(1, 13)},
    **{chr(65 + i): 0x41 + i for i in range(26)},
    **{str(i): 0x30 + i for i in range(10)},
    "SPACE": 0x20,
    "TAB": 0x09,
    "CAPSLOCK": 0x14,
    "LEFTALT": 0xA4,
    "RIGHTALT": 0xA5,
    "LEFTCTRL": 0xA2,
    "RIGHTCTRL": 0xA3,
    "LEFTSHIFT": 0xA0,
    "RIGHTSHIFT": 0xA1,
    "NUMPAD0": 0x60,
    "NUMPAD1": 0x61,
    "NUMPAD2": 0x62,
    "NUMPAD3": 0x63,
    "NUMPAD4": 0x64,
    "NUMPAD5": 0x65,
    "NUMPAD6": 0x66,
    "NUMPAD7": 0x67,
    "NUMPAD8": 0x68,
    "NUMPAD9": 0x69,
}


def normalize_key(value):
    text = str(value or "").strip().upper().replace(" ", "")
    aliases = {
        "RIGHTALT": "RIGHTALT", "ALTGR": "RIGHTALT",
        "RIGHTCTRL": "RIGHTCTRL", "CONTROL": "LEFTCTRL", "CTRL": "LEFTCTRL",
        "ALT": "LEFTALT", "SHIFT": "LEFTSHIFT", "SPACE": "SPACE",
        "CAPS": "CAPSLOCK", "CAPSLOCK": "CAPSLOCK",
    }
    text = aliases.get(text, text)
    if text not in VK:
        raise ValueError("不支持的发言键；可用 F1–F12、A–Z、0–9、Right Alt、Right Ctrl、Space 等")
    return text
