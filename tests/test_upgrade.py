import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deploy import upgrade


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.rev = "a" * 40
        self.digest = hashlib.sha256(b"installer").hexdigest()
        self.answers = []

    def git(self, src, cmd, *args):
        self.answers.append(cmd)
        if cmd == "show":
            return f"rev={self.rev}\nchecksum={self.digest}"
        if cmd == "checkout":
            (src / "install.sh").write_bytes(b"installer")
        if cmd == "log":
            return "test release"
        return self.rev

    def test_no_change_needs_no_input(self):
        (self.root / "REVISION").write_text(self.rev)
        with patch.object(upgrade, "git", self.git), patch("builtins.input") as prompt:
            upgrade.update(self.root, lambda *_: self.fail())
            prompt.assert_not_called()
        self.assertNotIn("checkout", self.answers)

    def test_numeric_confirmation_only(self):
        for answer in ("", "0", "2", "1"):
            called = []
            with patch.object(upgrade, "git", self.git), patch("builtins.input", return_value=answer):
                upgrade.update(self.root, lambda src, rev: called.append(rev))
            self.assertEqual(called, [self.rev] if answer == "1" else [])

    def test_checksum_rejected_before_prompt(self):
        self.digest = "0" * 64
        with patch.object(upgrade, "git", self.git), patch("builtins.input") as prompt:
            with self.assertRaises(RuntimeError):
                upgrade.update(self.root, lambda *_: self.fail())
            prompt.assert_not_called()
