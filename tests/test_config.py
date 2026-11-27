"""Token storage and resolution, with and without a usable OS keyring."""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from keyring.errors import NoKeyringError

from jiracli import config


def _no_keyring(*args, **kwargs):
    raise NoKeyringError("no backend")


class TokenTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "token"
        patches = [
            patch("jiracli.config.token_file", return_value=self.path),
            patch.dict(os.environ, {k: v for k, v in os.environ.items()
                                    if k != config.PAT_ENV_VAR}, clear=True),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _no_keyring(self):
        return patch.multiple("jiracli.config.keyring",
                              get_password=_no_keyring, set_password=_no_keyring)

    def test_env_fallback_without_keyring(self) -> None:
        with self._no_keyring(), patch.dict(os.environ, {config.PAT_ENV_VAR: "env"}):
            self.assertEqual(config.get_token(), "env")

    def test_none_when_nothing_configured(self) -> None:
        with self._no_keyring():
            self.assertIsNone(config.get_token())

    def test_keyring_wins(self) -> None:
        self.path.write_text("file")
        self.path.chmod(0o600)
        with patch("jiracli.config.keyring.get_password", return_value="kr"), \
                patch.dict(os.environ, {config.PAT_ENV_VAR: "env"}):
            self.assertEqual(config.get_token(), "kr")

    def test_save_without_keyring_writes_private_file(self) -> None:
        with self._no_keyring():
            where = config.save_token("secret")
            self.assertIn(str(self.path), where)
            self.assertEqual(self.path.read_text(), "secret\n")
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
            with patch.dict(os.environ, {config.PAT_ENV_VAR: "env"}):
                self.assertEqual(config.get_token(), "secret")
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_overwrite_existing_file(self) -> None:
        with self._no_keyring():
            config.save_token("old")
            config.save_token("new")
            self.assertEqual(config.get_token(), "new")

    def test_keyring_save_removes_stale_file(self) -> None:
        self.path.write_text("stale")
        with patch("jiracli.config.keyring.set_password"):
            self.assertEqual(config.save_token("t"), "OS keyring")
        self.assertFalse(self.path.exists())

    @unittest.skipUnless(os.name == "posix", "POSIX permissions")
    def test_world_readable_file_refused(self) -> None:
        self.path.write_text("secret")
        self.path.chmod(0o644)
        with self._no_keyring(), self.assertRaises(config.TokenFileError):
            config.get_token()

    @unittest.skipUnless(os.name == "posix", "POSIX symlinks")
    def test_symlinked_file_refused(self) -> None:
        target = Path(self._tmp.name) / "elsewhere"
        target.write_text("secret")
        target.chmod(0o600)
        self.path.symlink_to(target)
        with self._no_keyring(), self.assertRaises(config.TokenFileError):
            config.get_token()


if __name__ == "__main__":
    unittest.main()
