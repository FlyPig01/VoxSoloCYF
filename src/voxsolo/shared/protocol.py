"""Versioned control messages over an authenticated local connection."""

import json
from multiprocessing.connection import Connection

VERSION = 1
MAX_MESSAGE_BYTES = 256 * 1024


def send_message(connection: Connection, message: dict) -> None:
    payload = json.dumps({**message, "v": VERSION}, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(payload) > MAX_MESSAGE_BYTES:
        raise ValueError("Control message too large")
    connection.send_bytes(payload)


def receive_message(connection: Connection) -> dict:
    message = json.loads(connection.recv_bytes(MAX_MESSAGE_BYTES))
    if not isinstance(message, dict) or message.get("v") != VERSION:
        raise ValueError("Incompatible VoxSolo control protocol")
    return message
