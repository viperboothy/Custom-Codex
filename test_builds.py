"""Local build history, integrity and separate launch conditions."""
from pathlib import Path
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import build_launcher as launch
import project_builds as builds


class LocalCopies(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        state=patch.object(builds,"STATE",self.root/"state")
        state.start()
        self.addCleanup(state.stop)
        self.folder=self.root/"Project"
        self.source=self.folder/"App files"
        self.source.mkdir(parents=True)
        self.app=self.source/"main.py"
        self.app.write_text("print('one')")
        self.data=self.source/"data.txt"
        self.data.write_text("First")
        self.spec=dict(format=1,kind="python-demo",name="Example demo",source="App files",
                       files=["main.py","data.txt"],entry="main.py")
        self.file=self.folder/builds.MANIFEST
        self.file.write_text(json.dumps(self.spec))
        self.path=builds.storage(self.folder)

    def prepare(self):
        return builds.prepare(self.folder,builds.describe(self.folder))[0]

    def activate(self,undo=False):
        state,_=builds.describe_versions(self.folder)
        return builds.activate(self.folder,state,undo)

    def test_release_switch_rollback_and_reinstall_do_not_modify_source(self):
        first=self.prepare()
        self.assertFalse((self.path/"launch.py").exists())
        self.assertEqual(launch.pointers(self.path),{"prepared":first})
        self.activate()
        self.assertTrue((self.path/"launch.py").exists())
        self.assertEqual(self.prepare(),first)
        self.data.write_text("Second")
        second=self.prepare()
        self.assertNotEqual(second,first)
        self.assertEqual(launch.pointers(self.path)["current"],first)
        self.activate()
        self.assertEqual(launch.pointers(self.path),{"prepared":second,"current":second,"previous":first})
        self.activate(True)
        self.assertEqual(launch.pointers(self.path)["current"],first)
        self.assertEqual(self.data.read_text(),"Second")
        self.assertEqual((self.path/first/"files/data.txt").read_text(),"First")
        self.activate()
        self.assertEqual(launch.pointers(self.path)["current"],second)
        with self.assertRaises(ValueError):
            self.activate()

    def test_launch_checks_all_files_and_drops_model_environment(self):
        v=self.prepare()
        self.activate()
        with patch.dict(os.environ,{"OPENAI_API_KEY":"test","CODEX_HOME":"test","PYTHONPATH":"test"}), \
                patch("build_launcher.subprocess.Popen") as spawn:
            launch.start(self.path)
            args=spawn.call_args.args[0]
            env=spawn.call_args.kwargs["env"]
            self.assertEqual(args[-2:],["--demo","--no-auth"])
            self.assertEqual(Path(env["HOME"]),self.path/"demo-home")
            self.assertNotIn("OPENAI_API_KEY",env)
            self.assertNotIn("CODEX_HOME",env)
            self.assertNotIn("PYTHONPATH",env)
            spawn.reset_mock()
            (self.path/v/"files/data.txt").write_text("unexpected")
            with self.assertRaises(ValueError):
                launch.start(self.path)
            spawn.assert_not_called()

    def test_changed_manifest_and_stale_version_choices_are_refused(self):
        first=self.prepare()
        state=launch.pointers(self.path)
        desc=builds.describe(self.folder)
        self.file.write_text(json.dumps({**self.spec,"name":"Changed"}))
        with self.assertRaises(ValueError):
            builds.prepare(self.folder,desc)
        self.prepare()
        with self.assertRaises(ValueError):
            builds.activate(self.folder,state)
        self.assertNotIn("current",launch.pointers(self.path))
        self.assertTrue((self.path/first).is_dir())

    def test_paths_manifest_private_files_and_incomplete_install(self):
        for bad in ("../data.txt","/outside","C:/app","a\\file","a//b",".env","a/../b",None):
            with self.assertRaises(ValueError):
                launch.safe_name(bad)
        for bad in ("auth.json","vault.ccv","project.key","settings.pfx"):
            (self.source/bad).write_text("dummy")
            self.file.write_text(json.dumps({**self.spec,"files":["main.py",bad]}))
            with self.assertRaises(ValueError):
                self.prepare()
        self.assertFalse(launch.pointers(self.path))
        self.file.write_text(json.dumps({**self.spec,"entry":"unknown.py"}))
        with self.assertRaises(ValueError):
            self.prepare()

    def test_portable_app_selects_its_dedicated_directory_only(self):
        other=self.folder/"private.txt"
        other.write_text("Private")
        self.assertRaises(ValueError,builds.describe,self.folder,other)
        target=self.source/"sample.exe"
        target.write_text("fixture")
        target.chmod(0o700)
        desc=builds.describe(self.folder,target)
        v,r=builds.prepare(self.folder,desc)
        self.assertEqual(r["kind"],"portable")
        self.assertNotIn(other.name,r["hashes"])
        self.assertEqual(launch.checked(self.path,v)[1].name,target.name)
        with patch("build_launcher.subprocess.Popen") as spawn:
            launch.start(self.path,v)
            self.assertEqual(spawn.call_args.args[0],[str(self.path/v/"files"/target.name)])

    @unittest.skipIf(os.name=="nt","Developer mode or administrator may be required to create links")
    def test_redirected_build_input_and_added_files_are_rejected(self):
        version=self.prepare()
        self.data.unlink()
        self.data.symlink_to(self.app)
        with self.assertRaises(ValueError):
            self.prepare()
        extra=self.path/version/"files/unexpected.py"
        extra.write_text("unexpected")
        with self.assertRaises(ValueError):
            self.activate()
        extra.unlink()
        extra.symlink_to(self.app)
        with self.assertRaises(ValueError):
            self.activate()

    def test_desktop_launcher_is_owned_and_tracks_the_current_build(self):
        self.prepare()
        self.activate()
        link=self.root/"Demo.desktop"
        link.write_text("Unrelated")
        with self.assertRaises(ValueError):
            builds.linux_shortcut(self.folder,link)
        self.assertEqual(link.read_text(),"Unrelated")
        link.unlink()
        builds.linux_shortcut(self.folder,link)
        self.assertIn("launch.py",link.read_text())
        self.assertIn("X-CustomCodex-Project=",link.read_text())
        self.assertNotIn("main.py",link.read_text())
        builds.linux_shortcut(self.folder,link)


if __name__=="__main__":
    unittest.main()
