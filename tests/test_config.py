"""Token resolution when no OS keyring is available (e.g. headless Linux)."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from keyring.errors import NoKeyringError

from jiracli import config


def _no_keyring(*args, **kwargs):
    raise NoKeyringError("no backend")


class TokenWithoutKeyringTests(unittest.TestCase):
    def test_get_token_falls_back_to_env(self) -> None:
        with patch("jiracli.config.keyring.get_password", side_effect=_no_keyring), \
                patch.dict(os.environ, {config.PAT_ENV_VAR: "env-token"}):
            self.assertEqual(config.get_token(), "env-token")

    def test_get_token_none_without_env(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != config.PAT_ENV_VAR}
        with patch("jiracli.config.keyring.get_password", side_effect=_no_keyring), \
                patch.dict(os.environ, env, clear=True):
            self.assertIsNone(config.get_token())

    def test_keyring_token_wins_over_env(self) -> None:
        with patch("jiracli.config.keyring.get_password", return_value="kr-token"), \
                patch.dict(os.environ, {config.PAT_ENV_VAR: "env-token"}):
            self.assertEqual(config.get_token(), "kr-token")

    def test_save_token_reports_missing_keyring(self) -> None:
        with patch("jiracli.config.keyring.set_password", side_effect=_no_keyring):
            self.assertFalse(config.save_token("t"))
        with patch("jiracli.config.keyring.set_password"):
            self.assertTrue(config.save_token("t"))


if __name__ == "__main__":
    unittest.main()
