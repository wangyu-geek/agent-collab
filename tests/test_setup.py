import tempfile
import unittest
from pathlib import Path
import setup_bridge as setup

class Setup(unittest.TestCase):
    def test_matches_only_this_installation(self):
        self.assertTrue(setup.matching({"transport":{"args":[str(setup.ENTRY),"mcp"]}}))
        self.assertFalse(setup.matching({"args":["/different/adapter.py","mcp"]}))
    def test_skill_preserves_local_edits(self):
        with tempfile.TemporaryDirectory() as p:
            dest=Path(p)/"skills"/"agent-collab"/"SKILL.md"
            self.assertEqual(setup.skill_status(dest,apply=False),"missing")
            self.assertFalse(dest.exists())
            self.assertEqual(setup.skill_status(dest,apply=True),"installed")
            self.assertEqual(setup.skill_status(dest,apply=True),"installed")
            dest.write_text("local edits")
            self.assertIn("different",setup.skill_status(dest,apply=True))
            self.assertEqual(dest.read_text(),"local edits")
            self.assertEqual(setup.skill_status(dest,apply=True,update=True),"updated")
            self.assertEqual(dest.with_name("SKILL.previous.md").read_text(),"local edits")
