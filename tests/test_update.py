import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
KEY = "ssh-ed25519 AAAAC3Nza-invented trmnl-update"

# The stubs stand in for Docker and the network. "docker" writes down each call.
DOCKER = r"""#!/bin/bash
echo "$*" >> "$STUBS/calls"
case "$*" in
  "compose ps -aq trmnl") echo id ;;
  inspect*) grep -q other-volume compose.yaml && echo other || echo trmnl_data ;;
  "compose build"*) ! grep -q unbuildable server.py ;;
  "compose up"*) ! grep -q broken server.py ;;
esac
"""
CURL = r"""#!/bin/bash
[[ "$*" == *codeload* ]] || {
  [[ "$*" == */state* ]] && ! grep -q silent server.py; exit; }
while [ "$1" != -o ]; do shift; done
cp "$STUBS/new.tar.gz" "$2"
"""


class UpdateTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.app = self.home / "trmnl"
        shutil.copytree(ROOT / "server", self.app, ignore=shutil.ignore_patterns("__pycache__"))
        (self.app / "server.py").write_text("old")
        self.stubs = self.home / "stubs"
        self.stubs.mkdir()
        for name, text in (("docker", DOCKER), ("curl", CURL), ("sleep", "#!/bin/sh\n")):
            (self.stubs / name).write_text(text)
            (self.stubs / name).chmod(0o755)

    def run_script(self, *args, stdin=""):
        env = os.environ | {"HOME": str(self.home), "STUBS": str(self.stubs),
                            "PATH": f"{self.stubs}:{os.environ['PATH']}"}
        return subprocess.run(["bash", str(self.app / "update.sh"), *args], input=stdin, env=env,
                              cwd="/", capture_output=True, text=True)

    def publish(self, server="new", **files):
        new = self.home / "my-trmnl-main"
        shutil.copytree(ROOT / "server", new / "server", ignore=shutil.ignore_patterns("__pycache__"))
        (new / "server" / "server.py").write_text(server)
        for name, text in files.items():
            (new / "server" / name.replace("_", ".")).write_text(text)
        (new / "server" / "assets").mkdir()
        (new / "server" / "assets" / "style.css").write_text(server)
        (new / "README.md").write_text("not for the server")
        with tarfile.open(self.stubs / "new.tar.gz", "w:gz") as archive:
            archive.add(new, "my-trmnl-main")

    def calls(self):
        path = self.stubs / "calls"
        return path.read_text() if path.exists() else ""

    def test_installs_the_new_version_with_new_files(self):
        self.publish(extra_py="block")
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.app / "server.py").read_text(), "new")
        self.assertEqual((self.app / "extra.py").read_text(), "block")
        self.assertEqual((self.app / "assets" / "style.css").read_text(), "new")
        self.assertFalse((self.app / "README.md").exists())
        self.assertIn("compose build --quiet\ncompose up -d\n", self.calls())
        self.assertNotIn("down", self.calls())

    def test_goes_back_when_the_new_version_fails(self):
        cases = {"start": {"server": "broken"}, "no answer": {"server": "silent"},
                 "other volume": {"compose_yaml": "other-volume"}}
        (self.app / "mine.txt").write_text("keep")
        for name, files in cases.items():
            with self.subTest(name):
                shutil.rmtree(self.home / "my-trmnl-main", ignore_errors=True)
                self.publish(**files)
                done = self.run_script()
                self.assertEqual(done.returncode, 1)
                self.assertIn("before is running again", done.stderr)
                self.assertEqual((self.app / "server.py").read_text(), "old")
                self.assertFalse((self.app / "assets").exists())  # the new version added it
                self.assertEqual((self.app / "mine.txt").read_text(), "keep")
                self.assertEqual((self.app / "compose.yaml").read_text(),
                                 (ROOT / "server" / "compose.yaml").read_text())

    def test_leaves_the_running_version_alone_when_the_build_fails(self):
        self.publish("unbuildable")
        done = self.run_script()
        self.assertEqual(done.returncode, 1)
        self.assertIn("nothing changed on the running server", done.stderr)
        self.assertEqual((self.app / "server.py").read_text(), "old")
        self.assertNotIn("compose up", self.calls())

    def test_puts_the_files_back_when_the_copy_fails(self):
        self.publish()
        (self.app / "assets").write_text("a file where the new version has a folder")
        done = self.run_script()
        self.assertEqual(done.returncode, 1)
        self.assertIn("could not be copied", done.stderr)
        self.assertEqual((self.app / "server.py").read_text(), "old")
        self.assertNotIn("compose build", self.calls())

    def test_changes_nothing_when_the_download_is_not_complete(self):
        self.publish(compose_yaml="")
        done = self.run_script()
        self.assertEqual(done.returncode, 1)
        self.assertEqual((self.app / "server.py").read_text(), "old")
        self.assertEqual(self.calls(), "")

    def test_key_can_only_start_an_update_and_is_added_once(self):
        keys = self.home / ".ssh" / "authorized_keys"
        keys.parent.mkdir()
        keys.write_text("ssh-rsa AAAA someone")  # no line end
        for _ in range(2):
            done = self.run_script("--allow-key", stdin=KEY + "\r\n")
            self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(keys.read_text().splitlines(), [
            "ssh-rsa AAAA someone",
            f"command=\"bash '{self.app.resolve()}/update.sh'\",restrict {KEY}"])

    def test_refuses_text_that_is_not_a_key(self):
        self.assertEqual(self.run_script("--allow-key", stdin="hello\n").returncode, 1)
        self.assertFalse((self.home / ".ssh" / "authorized_keys").exists())


if __name__ == "__main__":
    unittest.main()
