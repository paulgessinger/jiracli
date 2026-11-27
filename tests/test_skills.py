"""Skill installation regressions, confined to temporary directories."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from typer.testing import CliRunner

from jiracli.cli import cli
from jiracli.skillinstall import bundled_skill, install_skill, project_root


class SkillTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.destination = self.root / ".agents" / "skills" / "jiracli"

    def test_reinstall_removes_obsolete_files_and_links_existing_claude(self):
        (self.root / ".claude").mkdir()
        installed = install_skill(self.root)
        (self.destination / "old.txt").write_text("old")
        install_skill(self.root)
        self.assertFalse((self.destination / "old.txt").exists())
        self.assertEqual((self.destination / "SKILL.md").read_text(), (bundled_skill() / "SKILL.md").read_text())
        self.assertEqual(len(installed), 2)
        self.assertTrue(installed[1].is_symlink())
        self.assertEqual(installed[1].resolve(), self.destination.resolve())

    def test_direct_and_no_claude_creation(self):
        install_skill(self.root)
        self.assertFalse((self.root / ".claude").exists())
        target = self.root / "direct"
        result = CliRunner().invoke(cli, ["skills", "install", "--dir", str(target)])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertTrue((target / "SKILL.md").is_file())
        self.assertFalse((target / ".agents").exists())

    def test_foreign_symlink_requires_force_and_never_changes_target(self):
        foreign = self.root / "foreign"
        foreign.mkdir()
        (foreign / "keep").write_text("mine")
        self.destination.parent.mkdir(parents=True)
        self.destination.symlink_to(foreign, target_is_directory=True)
        with self.assertRaises(ValueError):
            install_skill(self.root)
        install_skill(self.root, force=True)
        self.assertFalse(self.destination.is_symlink())
        self.assertEqual((foreign / "keep").read_text(), "mine")

    def test_non_skill_directory_and_file_rules(self):
        self.destination.mkdir(parents=True)
        with self.assertRaises(ValueError):
            install_skill(self.root)
        install_skill(self.root, force=True)
        target = self.root / "file"
        target.write_text("mine")
        for force in (False, True):
            with self.assertRaises(ValueError):
                install_skill(target, direct=True, force=force)
        self.assertEqual(target.read_text(), "mine")

    def test_foreign_claude_link_preflight(self):
        alias = self.root / ".claude" / "skills" / "jiracli"
        alias.parent.mkdir(parents=True)
        alias.symlink_to(self.root / "missing")
        with self.assertRaises(ValueError):
            install_skill(self.root)
        self.assertFalse(self.destination.exists())
        install_skill(self.root, force=True)
        self.assertEqual(alias.resolve(), self.destination.resolve())

    def test_symlink_failure_falls_back_to_copy(self):
        (self.root / ".claude").mkdir()
        with patch.object(Path, "symlink_to", side_effect=OSError("not supported")):
            installed = install_skill(self.root)
        self.assertFalse(installed[1].is_symlink())
        self.assertTrue((installed[1] / "SKILL.md").is_file())

    def test_project_root_git_file_jj_and_fallback(self):
        nested = self.root / "nested"
        nested.mkdir()
        self.assertEqual(project_root(nested), nested.resolve())
        (self.root / ".git").write_text("gitdir: somewhere")
        self.assertEqual(project_root(nested), self.root.resolve())
        (self.root / ".git").unlink()
        (self.root / ".jj").mkdir()
        self.assertEqual(project_root(nested), self.root.resolve())
