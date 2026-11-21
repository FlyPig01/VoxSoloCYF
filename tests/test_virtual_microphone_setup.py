"""Regression tests for cable discovery and the explicit driver install path."""

from pathlib import Path
from threading import Event
from unittest import TestCase, mock

from voxsolo.backend.audio import vendor_cable, windows_endpoints


class VirtualMicrophoneSetupTests(TestCase):
    def test_uninstaller_detects_renamed_default_communications_cable(self):
        roles = {
            "console": {"name": "USB Headset", "adapter_name": "USB"},
            "multimedia": None,
            "communications": {"name": "My voice feed", "adapter_name": "VB-Audio Virtual Cable"},
        }
        with mock.patch.object(windows_endpoints, "default_capture_endpoints", return_value=roles):
            self.assertEqual(windows_endpoints.default_input_check(), 12)
            roles["communications"] = None
            self.assertEqual(windows_endpoints.default_input_check(), 0)
        with mock.patch.object(windows_endpoints, "default_capture_endpoints", side_effect=OSError):
            self.assertEqual(windows_endpoints.default_input_check(), 13)

    def test_install_does_not_launch_when_driver_is_registered(self):
        with mock.patch.object(vendor_cable, "_driver_present", return_value=True), \
                mock.patch.object(vendor_cable, "_download") as download, \
                mock.patch.object(vendor_cable, "_run_vendor_setup") as launch:
            self.assertEqual(vendor_cable.install_cable(Event()), {"status": "already_installed"})
        download.assert_not_called()
        launch.assert_not_called()

    def test_modified_package_stops_before_elevation(self):
        response = mock.MagicMock()
        with mock.patch.object(vendor_cable, "_driver_present", return_value=False), \
                mock.patch.object(vendor_cable, "default_capture_endpoints", return_value={}), \
                mock.patch.object(vendor_cable, "urlopen", return_value=response), \
                mock.patch.object(vendor_cable, "_run_vendor_setup") as launch:
            stream = response.__enter__.return_value
            stream.geturl.return_value = vendor_cable._PACKAGE_URL
            stream.read.return_value = b"unexpected package"
            with self.assertRaisesRegex(ValueError, "已验证版本不一致"):
                vendor_cable.install_cable(Event())
        launch.assert_not_called()

    def test_signed_but_different_publisher_is_rejected(self):
        result = mock.Mock(returncode=0, stdout="A" * 40)
        with mock.patch.object(vendor_cable, "_system_powershell", return_value=Path("powershell.exe")), \
                mock.patch.object(vendor_cable.subprocess, "CREATE_NO_WINDOW", 0, create=True), \
                mock.patch.object(vendor_cable.subprocess, "run", return_value=result):
            with self.assertRaisesRegex(ValueError, "无法验证"):
                vendor_cable._verify_signature(Path("vendor.exe"))
