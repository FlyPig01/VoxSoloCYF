"""Shared PC PTT key names, combinations, and virtual-key codes."""

DEFAULT_KEY = "F8"

VK = {
    **{f"F{i}": 0x6F + i for i in range(1, 13)},
    **{chr(65 + i): 0x41 + i for i in range(26)},
    **{str(i): 0x30 + i for i in range(10)},
    "SPACE": 0x20,
    "TAB": 0x09,
    "CAPSLOCK": 0x14,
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

MODIFIER_VK = {
    "CTRL": (0x11,),
    "SHIFT": (0x10,),
    "ALT": (0x12,),
    "WIN": (0x5B, 0x5C),
}
_MODIFIER_ORDER = ("CTRL", "SHIFT", "ALT", "WIN")
_ALIASES = {
    "CONTROL": "CTRL", "CTRL": "CTRL",
    "SHIFT": "SHIFT",
    "ALT": "ALT",
    "WIN": "WIN", "WINDOWS": "WIN", "META": "WIN", "SUPER": "WIN",
    "CAPS": "CAPSLOCK", "CAPSLOCK": "CAPSLOCK",
}


def _token(value):
    return _ALIASES.get(str(value).strip().upper().replace(" ", ""), str(value).strip().upper().replace(" ", ""))


def parse_key(value):
    raw = str(value or "").strip()
    if not raw:
        raise ValueError("发言键不能为空。")
    parts = [_token(part) for part in raw.split("+") if part.strip()]
    if not parts:
        raise ValueError("发言键不能为空。")
    modifiers = []
    key = None
    for part in parts:
        if part in MODIFIER_VK:
            if part in modifiers:
                raise ValueError("发言键里有重复的修饰键。")
            modifiers.append(part)
        elif key is None:
            if part not in VK:
                raise ValueError("不支持的发言键；可用 F1–F12、A–Z、0–9、Space、Tab 等，可加 Ctrl/Shift/Alt/Win。")
            key = part
        else:
            raise ValueError("一个发言键只能有一个主键，例如 Ctrl+Shift+F8。")
    if key is None:
        raise ValueError("组合键还需要一个主键，例如 Ctrl+F8。")
    ordered = [name for name in _MODIFIER_ORDER if name in modifiers]
    return "+".join(ordered + [key]), tuple(ordered), VK[key]


def normalize_key(value):
    return parse_key(value)[0]
