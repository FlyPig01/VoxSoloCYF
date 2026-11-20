"""Windows IPC policy and strict JSON regression checks; no audio devices open."""

import ctypes
from ctypes import wintypes
import json
from multiprocessing import AuthenticationError
from multiprocessing.connection import Client
import os
import secrets
import threading
import unittest
import uuid

from voxsolo.backend.secure_pipe import CurrentUserPipeListener, PIPE_REJECT_REMOTE_CLIENTS
from voxsolo.shared.protocol import MAX_MESSAGE_BYTES, receive_message, send_message


class _RawConnection:
    def __init__(self, payload):
        self.payload = payload

    def recv_bytes(self, maximum):
        if len(self.payload) > maximum:
            raise OSError("bad message length")
        return self.payload

    def send_bytes(self, payload):
        self.payload = payload


class StrictProtocolTests(unittest.TestCase):
    def test_valid_round_trip(self):
        connection = _RawConnection(b"")
        send_message(connection, {"id": 1, "op": "pitch", "args": {"pitch": 2, "ratio": .3}})
        self.assertEqual(receive_message(connection)["args"]["ratio"], .3)

    def test_version_is_integer_not_bool_or_float(self):
        for value in ("true", "1.0", '"1"', "null", "2"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                receive_message(_RawConnection(('{"v":' + value + '}').encode()))

    def test_non_finite_numbers_rejected_at_any_depth(self):
        for value in ("NaN", "Infinity", "-Infinity", "1e999", "-1e999"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                receive_message(_RawConnection(('{"v":1,"args":{"values":[' + value + ']}}').encode()))

    def test_duplicate_keys_and_non_utf8_rejected(self):
        for payload in (b'{"v":1,"v":1}', b'{"v":1,"args":{"pitch":1,"pitch":2}}',
                        '{"v":1}'.encode("utf-16")):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                receive_message(_RawConnection(payload))

    def test_oversize_and_non_finite_send_rejected(self):
        with self.assertRaises(ValueError):
            send_message(_RawConnection(b""), {"value": float("nan")})
        with self.assertRaises(ValueError):
            send_message(_RawConnection(b""), {"value": "x" * MAX_MESSAGE_BYTES})
        with self.assertRaises(OSError):
            receive_message(_RawConnection(b"x" * (MAX_MESSAGE_BYTES + 1)))


@unittest.skipUnless(os.name == "nt", "Windows kernel pipe policy")
class CurrentUserPipeTests(unittest.TestCase):
    def listener(self):
        return CurrentUserPipeListener("\\\\.\\pipe\\voxsolo-test-" + uuid.uuid4().hex,
                                       authkey=secrets.token_bytes(32))

    @staticmethod
    def actual_sddl(listener):
        security = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        security.GetSecurityInfo.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.DWORD] + [ctypes.POINTER(ctypes.c_void_p)] * 5
        security.GetSecurityInfo.restype = wintypes.DWORD
        security.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = (
            ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
            ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(wintypes.DWORD))
        security.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = wintypes.BOOL
        kernel.LocalFree.argtypes = (ctypes.c_void_p,)
        descriptor = ctypes.c_void_p()
        error = security.GetSecurityInfo(listener._handle, 1, 5, None, None, None, None,
                                          ctypes.byref(descriptor))  # SE_FILE_OBJECT, OWNER|DACL
        if error:
            raise ctypes.WinError(error)
        text = wintypes.LPWSTR()
        try:
            if not security.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                    descriptor, 1, 5, ctypes.byref(text), None):
                raise ctypes.WinError(ctypes.get_last_error())
            return text.value
        finally:
            if text:
                kernel.LocalFree(ctypes.cast(text, ctypes.c_void_p))
            kernel.LocalFree(descriptor)

    def test_kernel_dacl_only_allows_current_user_and_reject_remote_flag(self):
        with self.listener() as listener:
            descriptor = self.actual_sddl(listener)
            # Windows maps the requested generic-all right to file-all-access.
            self.assertEqual(descriptor, f"O:{listener.user_sid}D:P(A;;FA;;;{listener.user_sid})")
            self.assertTrue(listener.pipe_mode & PIPE_REJECT_REMOTE_CLIENTS)

    def test_same_user_authenticated_json(self):
        with self.listener() as listener:
            errors = []
            def server():
                try:
                    with listener.accept() as connection:
                        request = receive_message(connection)
                        send_message(connection, {"id": request["id"], "ok": True, "result": {"local": True}})
                except BaseException as error:
                    errors.append(error)
            thread = threading.Thread(target=server, daemon=True)
            thread.start()
            with Client(listener.address, family="AF_PIPE", authkey=listener._authkey) as connection:
                send_message(connection, {"id": 1, "op": "hello", "args": {}})
                self.assertTrue(receive_message(connection)["result"]["local"])
            thread.join(3)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])

    def test_wrong_key_rejected_by_both_peers(self):
        with self.listener() as listener:
            errors = []
            def server():
                try:
                    listener.accept().close()
                except AuthenticationError:
                    errors.append("authentication")
            thread = threading.Thread(target=server, daemon=True)
            thread.start()
            with self.assertRaises(AuthenticationError):
                Client(listener.address, family="AF_PIPE", authkey=secrets.token_bytes(32))
            thread.join(3)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, ["authentication"])

    def test_second_server_cannot_claim_existing_name(self):
        with self.listener() as listener:
            with self.assertRaises(OSError):
                CurrentUserPipeListener(listener.address, authkey=listener._authkey)

    def test_nonlocal_or_nested_names_rejected(self):
        for address in ("\\\\server\\pipe\\voxsolo-test", "\\\\.\\pipe\\voxsolo-test\\nested",
                        "\\\\.\\pipe\\voxsolo-"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                CurrentUserPipeListener(address, authkey=secrets.token_bytes(32))


if __name__ == "__main__":
    unittest.main()
