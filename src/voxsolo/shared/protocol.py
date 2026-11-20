"""Versioned control messages over an authenticated local connection."""

import json
import math
from multiprocessing.connection import Connection

VERSION = 1
MAX_MESSAGE_BYTES = 256 * 1024


def send_message(connection: Connection, message: dict) -> None:
    if not isinstance(message, dict):
        raise ValueError("Control message must be an object")
    payload = json.dumps({**message, "v": VERSION}, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(payload) > MAX_MESSAGE_BYTES:
        raise ValueError("Control message too large")
    connection.send_bytes(payload)


def receive_message(connection: Connection) -> dict:
    try:
        message = json.loads(connection.recv_bytes(MAX_MESSAGE_BYTES).decode("utf-8"),
                             parse_float=_finite_float, parse_constant=_reject_constant,
                             object_pairs_hook=_unique_keys)
    except (RecursionError, UnicodeError) as error:
        raise ValueError("Malformed UTF-8 control message") from error
    if (not isinstance(message, dict) or type(message.get("v")) is not int
            or message["v"] != VERSION):
        raise ValueError("Incompatible VoxSolo control protocol")
    return message


def _finite_float(value: str) -> float:
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Control numbers must be finite")
    return result


def _reject_constant(value: str):
    raise ValueError(f"Non-standard JSON number: {value}")


def _unique_keys(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate control message key")
        result[key] = value
    return result
