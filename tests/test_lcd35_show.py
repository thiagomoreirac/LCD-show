import os
from pathlib import Path
import subprocess
import tempfile
import unittest


INSTALLER = Path(__file__).resolve().parents[1] / "LCD35-show"
DEFAULT_OVERLAY = b"dtoverlay=piscreen,drm,rotate=90\n"
LEGACY = b"""hdmi_force_hotplug=1
dtparam=i2c_arm=on
dtparam=spi=on
enable_uart=1
dtoverlay=tft35a:rotate=180
hdmi_group=2
hdmi_mode=1
hdmi_mode=87
hdmi_cvt 320 480 60 6 0 0 0
hdmi_drive=2
"""


class LCD35ShowTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="lcd35-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.firmware = self.root / "boot fixture"
        self.overlay = self.firmware / "overlays/piscreen.dtbo"
        self.overlay.parent.mkdir(parents=True)
        self.overlay.write_bytes(b"fixture")
        self.config = self.firmware / "config.txt"
        self.original = b"# User's config\n[all]\ndtoverlay=vc4-kms-v3d\n"
        self.config.write_bytes(self.original)
        self.state = self.firmware / ".lcd35-show"
        self.model = self.root / "model"
        self.model.write_bytes(b"Raspberry Pi 3 Model B+ Rev 1.3\0")
        self.os_release = self.root / "os-release"
        self.os_release.write_text('ID=debian\nVERSION_CODENAME="trixie"\n')
        self.issue = self.root / "rpi-issue"
        self.issue.write_text("Raspberry Pi reference 2025-12-01\n")

    def run_installer(self, *args, error=None, env=None):
        result = subprocess.run(
            [
                "bash", "-c", 'source "$1"; shift; main "$@"', "test", INSTALLER,
                self.firmware, self.os_release, self.issue, self.model, "0", *args,
            ],
            env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
        )
        if error is None:
            self.assertEqual(result.returncode, 0, result.stderr.decode())
        else:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error.encode(), result.stderr)
        return result.stdout

    def assert_untouched(self):
        self.assertEqual(self.config.read_bytes(), self.original)
        self.assertEqual(sorted(p.name for p in self.firmware.iterdir()), ["config.txt", "overlays"])

    def test_validate_args_before_platform_checks(self):
        self.model.unlink()
        self.assertIn(b"Usage:", self.run_installer("--help"))
        for args, error in (
            (("--rotate",), "Specify --rotate"),
            (("--rotate", "45"), "Rotation must be"),
            (("--rotate", "90", "--rotate", "0"), "Specify --rotate"),
            (("--restore", "--dry-run"), "--restore must be used on its own"),
            (("--restore", "--invx"), "--restore must be used on its own"),
            (("--help", "--nope"), "Unknown argument"),
        ):
            with self.subTest(args=args):
                self.run_installer(*args, error=error)
        self.assert_untouched()

    def test_platform_and_firmware_checks(self):
        self.model.write_bytes(b"Raspberry Pi 4 Model B Rev 1.1\0")
        self.run_installer(error="Raspberry Pi 3 required")
        self.model.write_bytes(b"Raspberry Pi 3 Model A+ Rev 1.0\0")
        self.issue.unlink()
        self.run_installer(error="Raspberry Pi OS Trixie")
        self.issue.write_text("Raspberry Pi reference 2025-12-01\n")
        self.os_release.write_text("ID=raspbian\nVERSION_CODENAME=bookworm\n")
        self.run_installer(error="Raspberry Pi OS Trixie")
        self.os_release.write_text("ID=raspbian\nVERSION_CODENAME=trixie\n")
        self.assertIn(DEFAULT_OVERLAY, self.run_installer("--dry-run"))
        self.overlay.unlink()
        self.run_installer(error="Stock piscreen overlay not found")
        self.assert_untouched()

    def test_dry_run_all_rotations_and_touch_options(self):
        for angle in ("0", "90", "180", "270"):
            with self.subTest(angle=angle):
                preview = self.run_installer("--rotate", angle, "--invy", "--swapxy", "--invx", "--dry-run")
                self.assertEqual(
                    preview,
                    self.original + b"# BEGIN LCD35-show\ndtparam=spi=on\n"
                    + f"dtoverlay=piscreen,drm,rotate={angle},swapxy,invx,invy\n".encode()
                    + b"# END LCD35-show\n",
                )
                self.assert_untouched()

    def test_migration_preserves_unrelated_config_and_is_idempotent(self):
        before = (
            b"# dtoverlay=tft35a:rotate=90 (example)\n"
            b"dtparam=i2c_arm=on,spi=on # user enabled SPI\n"
            b"dtoverlay=vc4-kms-v3d\n"
            b"hdmi_force_hotplug=1 # user setting\n"
            b"[pi4]\narm_boost=1\n"
        )
        after = (
            b"  dtoverlay = piscreen,rotate=0 # duplicate\n"
            b"dtparam=drm, swapxy=on\n"
            b"dtoverlay=piscreen2r # different overlay\n"
            b"dtparam=speed=16000000\n"
            b"dtoverlay=tft35a:rotate=90\n"
            b"# Keep this comment\r\n"
        )
        self.config.write_bytes(before + LEGACY + after)
        expected = (
            before + b"dtoverlay=piscreen2r # different overlay\n"
            b"dtparam=speed=16000000\n# Keep this comment\r\n"
            b"[all]\n# BEGIN LCD35-show\n" + DEFAULT_OVERLAY + b"# END LCD35-show\n"
        )
        self.assertEqual(self.run_installer("--dry-run"), expected)
        self.assertIn(DEFAULT_OVERLAY, self.run_installer())
        self.assertEqual(self.config.read_bytes(), expected)
        self.run_installer()
        self.assertEqual(self.config.read_bytes(), expected)
        self.assertEqual((self.state / "config.txt").read_bytes(), before + LEGACY + after)

    def test_install_update_and_restore_exact_original(self):
        self.original = b"# Original config, no final newline\r\n[pi3]\r\narm_freq=1200"
        self.config.write_bytes(self.original)
        self.run_installer("--restore", error="No LCD35-show backup")
        self.run_installer()
        first = self.config.read_bytes()
        self.run_installer()
        self.assertEqual(self.config.read_bytes(), first)
        self.run_installer("--rotate", "180", "--invx")
        updated = self.config.read_bytes()
        self.assertEqual(updated.count(b"dtparam=spi=on\n"), 1)
        self.assertEqual(updated.count(b"dtoverlay=piscreen,"), 1)
        self.assertIn(b"dtoverlay=piscreen,drm,rotate=180,invx\n", updated)
        self.assertEqual((self.state / "config.txt").read_bytes(), self.original)
        self.assertEqual(
            (self.state / "parameters").read_bytes(), b"format=1\ndtoverlay=piscreen,drm,rotate=180,invx\n"
        )
        self.config.write_bytes(updated + b"# later user edit\n")
        self.run_installer("--restore")
        self.assert_untouched()

    def test_include_preserved_and_conflicting_include_rejected(self):
        include = self.firmware / "usercfg.txt"
        include.write_text("dtparam=spi=off\n")
        self.config.write_bytes(self.original + b"include usercfg.txt\n")
        preview = self.run_installer("--dry-run")
        self.assertIn(b"include usercfg.txt\n[all]\n", preview)
        self.assertIn(b"dtparam=spi=on\n" + DEFAULT_OVERLAY, preview)
        self.assertEqual(include.read_text(), "dtparam=spi=off\n")
        for contents, error in (
            ("dtoverlay=piscreen\n", "move the LCD35 overlay out of"),
            ("include usercfg.txt\n", "recursive firmware include"),
        ):
            include.write_text(contents)
            self.run_installer(error=error)
            self.assertEqual(self.config.read_bytes(), self.original + b"include usercfg.txt\n")
            self.assertEqual(include.read_text(), contents)
            self.assertFalse(self.state.exists())

    def test_refuse_unrelated_content_in_managed_block(self):
        self.original += b"# BEGIN LCD35-show\narm_freq=1200\n# END LCD35-show\n"
        self.config.write_bytes(self.original)
        self.run_installer(error="unexpected content in LCD35-show block")
        self.assert_untouched()

    def test_failed_config_install_rolls_back_state_changes(self):
        mock_bin = self.root / "bin"
        mock_bin.mkdir()
        mock_mv = mock_bin / "mv"
        mock_mv.write_text(
            '#!/bin/bash\n'
            'if [[ ${@: -1} == "$LCD35_TEST_CONFIG" ]]; then\n'
            '    printf "simulated config rename failure\\n" >&2\n'
            '    exit 1\n'
            'fi\n'
            'exec /bin/mv "$@"\n'
        )
        mock_mv.chmod(0o755)
        env = dict(os.environ, PATH=f"{mock_bin}:{os.environ['PATH']}", LCD35_TEST_CONFIG=str(self.config))
        self.run_installer(error="simulated config rename failure", env=env)
        self.assert_untouched()

        self.run_installer()
        installed = self.config.read_bytes()
        metadata = (self.state / "parameters").read_bytes()
        for args in (("--rotate", "0"), ("--restore",)):
            self.run_installer(*args, error="simulated config rename failure", env=env)
            self.assertEqual(self.config.read_bytes(), installed)
            self.assertEqual((self.state / "config.txt").read_bytes(), self.original)
            self.assertEqual((self.state / "parameters").read_bytes(), metadata)
            self.assertFalse(list(self.firmware.glob(".lcd35-show.*")))


if __name__ == "__main__":
    unittest.main()
