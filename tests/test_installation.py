"""Exercise the installed skill in isolation using the local README example."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import unquote, urlsplit

SOURCE = Path(__file__).resolve().parents[1]
# Catch even a launch attempt whose failure the runner might otherwise handle.
OFFLINE = """
import os, runpy, sys
def guard(event, args):
    if event in ("subprocess.Popen", "os.exec", "os.posix_spawn", "os.system", "socket.connect"):
        os._exit(77)
sys.addaudithook(guard)
sys.argv = sys.argv[1:]
sys.path.insert(0, os.path.dirname(sys.argv[0]))
runpy.run_path(sys.argv[0], run_name="__main__")
"""


class InstallationTest(unittest.TestCase):
    def test_skill_only_installation_and_offline_example(self):
        temp = tempfile.TemporaryDirectory(prefix="skill installation ")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        project, home, scratch = root / "project", root / "home", root / "temporary"
        (project / ".git").mkdir(parents=True)
        home.mkdir()
        scratch.mkdir()
        skill = project / ".claude/skills/council-with-docs"
        (skill / "scripts").mkdir(parents=True)
        for name in ("SKILL.md", "LICENSE"):
            shutil.copy(SOURCE / name, skill)
        for folder in ("examples", "references"):
            shutil.copytree(SOURCE / folder, skill / folder)
        for script in (SOURCE / "scripts").glob("*.py"):
            shutil.copy(script, skill / "scripts")

        for doc in skill.rglob("*.md"):
            for link in re.findall(r"\[[^\]]*\]\(([^)\s]+)\)", doc.read_text(encoding="utf-8")):
                url = urlsplit(link)
                if url.scheme in ("https", "http"):
                    continue
                target = (doc.parent / unquote(url.path)).resolve() if url.path else doc
                self.assertTrue(target.is_relative_to(skill) and target.is_file(), (doc, link))

        def snapshot():
            return {path: path.read_bytes() if path.is_file() else None for path in project.rglob("*")}

        def runner(*args):
            env = {k: os.environ[k] for k in ("SYSTEMROOT", "LOCALAPPDATA") if k in os.environ}
            env.update(PATH=str(home), HOME=str(home), USERPROFILE=str(home), TMPDIR=str(scratch))
            result = subprocess.run(
                # Keep bytecode writes enabled as in the documented direct invocation.
                [sys.executable, "-I", "-S", "-c", OFFLINE, "scripts/runner.py", *args],
                cwd=skill, env=env, capture_output=True, timeout=10, stdin=subprocess.DEVNULL)
            self.assertEqual(result.returncode, 0, (args, result.stderr))
            return result.stdout.decode().strip()

        before = snapshot()
        run = Path(runner("init", "--config", "examples/panel.json", "--brief", "examples/brief.md"))
        self.assertEqual(run.parent, scratch)
        self.assertEqual((run / "brief.md").read_bytes(), (skill / "examples/brief.md").read_bytes())
        status = json.loads(runner("status", run))
        self.assertEqual(set(status["seats"]), set("ABC"))
        self.assertEqual(status["usage"]["attempts"], 0)
        runner("abandon", run, "--confirm")
        runner("close", run)
        self.assertFalse(list(scratch.iterdir()))
        self.assertFalse(list(home.iterdir()))
        self.assertEqual(snapshot(), before)
