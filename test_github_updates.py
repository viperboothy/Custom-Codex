"""GitHub release contracts with synthetic packages and no external requests."""
from copy import deepcopy
from dataclasses import replace
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import github_updates as gh
import updates

REPO = "example/Custom-Codex"
URL = "https://github.com/" + REPO
SOURCE = gh.Source(mode="github", repo=REPO)


def release(name, data, pre=False):
    return dict(tag_name="v" + name, draft=False, prerelease=pre, body="New features\nUI fixes",
                assets=[dict(name=f"Custom-Codex-{name}-Update.zip", size=len(data), state="uploaded",
                             digest="sha256:" + hashlib.sha256(data).hexdigest())])


def encoded(*rows):
    return json.dumps(rows).encode()


class Signed:
    def signed_setup(self, root):
        from nacl.signing import SigningKey
        self.client = updates.Updates(root / "install", "3.0.2")
        key = SigningKey.generate()
        pub = bytes(key.verify_key).hex()
        self.keypatch = patch("updates.VERIFY_KEY", pub)
        self.keypatch.start()
        self.addCleanup(self.keypatch.stop)

        def sign(number):
            files = {f: b"# test fixture" for f in updates.REQUIRED}
            files["locations.py"] = f'VERSION = "{number}"'.encode()
            files["update_key.py"] = f'VERIFY_KEY = "{pub}"'.encode()
            return updates.pack(number, files, key)
        self.zip = sign("3.0.3")
        self.preview = sign("3.0.10")
        self.stable = release("3.0.3", self.zip)
        self.beta = release("3.0.10", self.preview, True)
        self.index = encoded(self.stable, self.beta)


class Releases(Signed, unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.signed_setup(Path(directory.name))

    def test_repository_paste_and_validation_without_storing_url_details(self):
        for name in (REPO, URL, URL + "/", URL + "/releases", URL + "/releases/latest", URL + ".git"):
            self.assertEqual(gh.repo_name("  " + name + "  "), REPO)
        self.assertEqual(gh.repo_name("https://github.com/example/releases"), "example/releases")
        for bad in ("", "a/b.git.git", "//example/repo", "https://github.com.example/repo", "a/..", "a/.", "a/b/c",
                    "https://user@github.com/a/b", "http://github.com/a/b", URL + "?extra=1", URL + "#part",
                    URL + "/tree/main", "a/with space", "owner/re%2fpo", None):
            with self.assertRaises(ValueError):
                replace(SOURCE, repo=bad).save(self.client)
        self.assertFalse(self.client.prefs.exists())

    def test_old_folder_preferences_new_github_preferences_and_rollback(self):
        folder = str(self.client.root.parent.resolve())
        self.client.configure(folder, True)
        self.assertEqual(gh.settings(self.client), gh.Source(folder=folder, auto=True))
        p = replace(SOURCE, auto=True, prepare=True, channel="prerelease")
        replace(p, repo=URL + "/releases").save(self.client)
        self.assertEqual(gh.settings(self.client), p)
        self.assertEqual(self.client.settings(), ("", False))
        self.assertNotIn("https:", self.client.prefs.read_text())
        self.client.revert()
        self.assertEqual(gh.settings(self.client), gh.Source())
        gh.Source(folder=folder, auto=True).save(self.client)
        self.assertEqual(self.client.settings(), (folder, True))
        self.client.prefs.write_text('{"source":"unsupported","auto":true}')
        self.assertFalse(gh.settings(self.client).auto)
        self.client.prefs.write_text('{"source":"github","repo":"a/..","githubAuto":true}')
        self.assertFalse(gh.settings(self.client).auto)

    def test_stable_release_notes_version_digest_activation_and_rollback(self):
        self.stable["assets"][0]["browser_download_url"] = "https://example.invalid/file.zip"
        later = dict(self.beta, tag_name="v3.0.99", draft=True)
        with patch.object(gh, "_request", side_effect=[
                encoded(later, self.beta, self.stable, dict(self.beta, tag_name="v3.0.11-beta.1")),
                self.zip]) as get:
            result = gh.check(self.client, SOURCE)
        self.assertEqual(result.release, "3.0.3")
        self.assertEqual(result.notes, self.stable["body"])
        self.assertEqual(get.call_args_list[0].args[0],
                         f"https://api.github.com/repos/{REPO}/releases?per_page=100")
        self.assertEqual(get.call_args_list[1].args,
                         (URL+"/releases/download/v3.0.3/Custom-Codex-3.0.3-Update.zip", len(self.zip)))
        self.assertFalse(self.client.ready.exists())
        self.assertEqual(self.client.stage(result.data), "3.0.3")
        self.assertEqual(self.client.activate()[0], "3.0.3")
        self.client.revert()
        self.assertIsNone(self.client.activate())

    def test_channel_numeric_sort_and_unchanged_or_older_versions(self):
        public = dict(self.beta, tag_name="3.0.10")
        smaller = release("3.0.9", self.zip)
        with patch.object(gh, "_request", side_effect=[encoded(public, smaller), self.preview]):
            got = gh.check(self.client, replace(SOURCE, channel="prerelease"))
            self.assertEqual(got.release, "3.0.10")
        with patch.object(gh, "_request", return_value=encoded(
                self.beta, dict(self.stable, tag_name="v3.0.1"), dict(self.stable, tag_name="3.0.2"),
                dict(self.stable, tag_name="future"), dict(self.stable, draft=True))) as get:
            self.assertFalse(gh.check(self.client, SOURCE).release)
            self.assertEqual(get.call_count, 1)

    def test_notify_only_uses_metadata_without_downloading(self):
        with patch.object(gh, "_request", return_value=self.index) as get:
            got = gh.check(self.client, SOURCE, notify_only=True)
            self.assertEqual(got.release, "3.0.3")
            self.assertEqual(got.data, b"")
            self.assertEqual(get.call_count, 1)
            self.assertFalse(self.client.ready.exists())

    def test_do_not_redownload_prepared_release_or_replace_newer_pending_update(self):
        for patch_file in (self.zip, self.preview):
            self.client.stage(patch_file)
            with patch.object(gh, "_request", return_value=self.index) as get:
                got = gh.check(self.client, SOURCE)
            self.assertEqual(get.call_count, 1)
            self.assertFalse(got.release or got.data)
            self.assertIn("already prepared", got.message)
            self.assertEqual(self.client.ready.read_bytes(), patch_file)

    def test_missing_ambiguous_or_oversize_release_does_not_fall_back(self):
        asset = self.stable["assets"][0]
        for items in (None, [], [asset, asset], [dict(asset, name="Source.zip")],
                      [dict(asset, size=0)], [dict(asset, size=True)], [dict(asset, size=updates.LIMIT+1)],
                      [dict(asset, state="new")], [dict(asset, digest="unknown")]):
            with patch.object(gh, "_request", return_value=encoded(dict(self.stable, assets=items))) as get:
                with self.assertRaises(ValueError):
                    gh.check(self.client, SOURCE)
                self.assertEqual(get.call_count, 1)
        for bad in (b"{", b"{}", b"[null]", encoded(self.stable, self.stable)):
            with patch.object(gh, "_request", return_value=bad), self.assertRaises(ValueError):
                gh.check(self.client, SOURCE)
        self.assertFalse(self.client.ready.exists())

    def test_size_hash_signature_and_tag_must_all_agree(self):
        real = self.zip
        for row, payload in ((self.stable, real[:-1]), (self.stable, b"0"*len(real)),
                             (release("3.0.3", b"Not a signed patch"), b"Not a signed patch"),
                             (release("3.0.3", self.preview), self.preview)):
            with patch.object(gh, "_request", side_effect=[encoded(row), payload]), self.assertRaises(ValueError):
                gh.check(self.client, SOURCE)
            self.assertFalse(self.client.ready.exists())
        older = deepcopy(self.stable)
        older["assets"][0].pop("digest")
        with patch.object(gh, "_request", side_effect=[encoded(older), real]):
            self.assertEqual(gh.check(self.client, SOURCE).data, real)

    def test_temporary_network_errors_and_quota_messages_have_no_response_text(self):
        url = "https://api.github.com/repos/example/name/releases"
        for code, phrase in ((404, "public"), (403, "limited"), (429, "limited"), (500, "500")):
            with patch.object(gh, "HTTPSConnection") as connect:
                connect.return_value.getresponse.return_value = Reply(b"example body", code)
                with self.assertRaisesRegex(ValueError, phrase) as problem:
                    gh._request(url, 100, metadata=True)
                self.assertNotIn("example body", str(problem.exception))
        with patch.object(gh, "HTTPSConnection", side_effect=TimeoutError), self.assertRaisesRegex(ValueError, "connection"):
            gh._request(url, 100, metadata=True)

    def test_github_cdn_redirect_no_auth_headers_limits_and_rejected_destinations(self):
        address = URL + "/releases/download/v3.0.3/Custom-Codex-3.0.3-Update.zip"
        target = "https://release-assets.githubusercontent.com/github-production-release-asset/test?part=1"
        with patch.object(gh, "HTTPSConnection") as connect:
            connect.return_value.getresponse.side_effect = [
                Reply(b"", 302, Location=target), Reply(self.zip, 200)]
            self.assertEqual(gh._request(address, len(self.zip)), self.zip)
            self.assertEqual([c.args[0] for c in connect.call_args_list], ["github.com", gh.CDN[0]])
            for request in connect.return_value.request.call_args_list:
                self.assertEqual(request.args[0], "GET")
                self.assertEqual(set(request.kwargs["headers"]), {"User-Agent", "Accept", "Accept-Encoding"})
        for url in (None, "http://objects.githubusercontent.com/file", "https://example.invalid/release",
                    "https://example@objects.githubusercontent.com/file", "https://github.com/other"):
            with patch.object(gh, "HTTPSConnection") as connect:
                connect.return_value.getresponse.return_value = Reply(b"", 302, Location=url)
                with self.assertRaises(ValueError):
                    gh._request(address, 30)
                self.assertEqual(connect.call_count, 1)
        with patch.object(gh, "HTTPSConnection") as connect:
            connect.return_value.getresponse.return_value = Reply(b"", 301, Location=target)
            with self.assertRaises(ValueError):
                gh._request("https://api.github.com/repos/a/b/releases", 100, metadata=True)
            self.assertEqual(connect.call_count, 1)
        for data, headers in ((b"four", {}), (b"hi", {"Content-Length":"3"}),
                              (b"", {"Content-Length":"4"}), (b"hi", {"Content-Encoding":"gzip"})):
            with patch.object(gh, "HTTPSConnection") as connect, self.assertRaises(ValueError):
                connect.return_value.getresponse.return_value = Reply(data, 200, **headers)
                gh._request(address, 3)


class Reply(BytesIO):
    def __init__(self, data, code, **headers):
        super().__init__(data)
        self.status = code
        self.getheader = headers.get


@unittest.skipUnless(os.getenv("CC_TEST_QT") == "1", "Requires isolated Qt display")
class UpdateWindow(Signed, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_chat_tools import ChatTools
        ChatTools.setUpClass()

    def setUp(self):
        from test_chat_tools import ChatTools
        from updates_ui import UpdateDialog
        case = self.case = ChatTools()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.signed_setup(case.path)
        patched = patch("updates_ui.updater", return_value=self.client)
        patched.start()
        self.addCleanup(patched.stop)
        self.ws, self.monitor = case.ws, case.win.updates
        self.case.win.timer.stop()
        self.dialog = lambda: case.box(UpdateDialog)

    def github_dialog(self):
        d = self.dialog()
        d.source.select("github")
        d.repository.setText(URL + "/releases")
        self.case.pump()
        return d

    def test_picker_remember_channel_no_automatic_checks_and_clear_on_revert(self):
        d = self.dialog()
        self.assertTrue(d.repository.isVisible())
        self.assertEqual(d.repository.text(),gh.DEFAULT_REPO)
        self.assertEqual(d.channel.currentData(),"stable")
        self.assertFalse(d.folder.isVisible() or d.auto.isChecked())
        d.source.select("folder")
        self.assertTrue(d.folder.isVisible())
        self.assertFalse(d.repository.isVisible() or d.auto.isChecked())
        d.auto.click()
        d.source.select("github")
        self.case.pump()
        self.assertFalse(d.auto.isChecked() or d.browse.isVisible() or d.folder.isVisible())
        self.assertTrue(d.repository.isVisible() and d.channel.isVisible())
        self.assertEqual(d.channel.currentData(), "stable")
        d.repository.setText(URL + "/releases/latest")
        d.channel.select("prerelease")
        with patch.object(gh, "_request", side_effect=AssertionError("Unexpected request")):
            d.save_btn.click()
            self.monitor.check()
            self.assertFalse(self.monitor.running)
        saved = self.dialog()
        self.assertEqual(saved.repository.text(), REPO)
        self.assertEqual(saved.source.currentData(), "github")
        self.assertEqual(saved.channel.currentData(), "prerelease")
        self.assertFalse(saved.auto.isChecked())
        self.client.stage(self.preview)
        saved = self.dialog()
        with patch("updates_ui.message", return_value=True):
            saved.rollback.click()
        self.assertEqual(gh.settings(self.client), gh.Source())
        self.assertEqual(saved.source.currentData(), "folder")
        self.assertFalse(self.client.ready.exists() or saved.repository.text())

    def test_check_verify_notes_and_changing_source_invalidate_offer(self):
        d = self.github_dialog()
        with patch.object(gh, "_request", side_effect=[self.index, self.zip]):
            d.check_btn.click()
            self.case.wait(lambda: not d.working)
        self.assertIn("3.0.3", d.status.text())
        self.assertEqual(d.change, self.zip)
        self.assertTrue(d.notes.isVisible())
        with patch("updates_ui.ReadDialog") as reader:
            d.notes.click()
            self.assertEqual(reader.call_args.args[2], self.stable["body"])
        self.assertFalse(self.client.ready.exists())
        self.assertFalse(d.save_btn.geometry().intersects(d.cancel_btn.geometry()))
        d.channel.select("prerelease")
        self.assertFalse(d.change or d.notes.isVisible())
        self.assertEqual(d.check_btn.text(), "Check now")
        with patch.object(gh, "_request", side_effect=[self.index, self.preview]):
            d.check_btn.click()
            self.case.wait(lambda: not d.working)
        self.assertEqual(d.change, self.preview)
        d.repository.setText("example/other")
        self.assertFalse(d.change or d.notes.isVisible())
        d.source.select("folder")
        self.assertTrue(d.browse.isVisible() and d.folder.isVisible())

    def test_bad_repository_offline_and_no_release_are_recoverable(self):
        d = self.github_dialog()
        d.repository.setText("invalid name")
        with patch.object(gh, "_request") as request:
            d.check_btn.click()
            self.case.wait(lambda: not d.working)
            self.assertTrue(d.error.isVisible())
            self.assertIn("owner/repository", d.error.text())
            request.assert_not_called()
        d.repository.setText(REPO)
        with patch.object(gh, "_request", side_effect=ValueError("Test offline")):
            d.check_btn.click()
            self.case.wait(lambda: not d.working)
        self.assertTrue(d.check_btn.isEnabled() and d.source.isEnabled())
        self.assertEqual(d.error.text(), "Test offline")
        with patch.object(gh, "_request", return_value=encoded(self.beta)):
            d.check_btn.click()
            self.case.wait(lambda: not d.working)
        self.assertIn("No newer stable", d.status.text())
        self.assertFalse(d.error.isVisible() or d.change or self.client.ready.exists())

    def test_check_only_does_not_prepare_and_active_queue_is_not_interrupted(self):
        d = self.github_dialog()
        d.auto.click()
        self.assertTrue(d.prepare.isVisible())
        self.assertFalse(d.prepare.isChecked())
        with patch.object(gh, "_request", return_value=self.index) as get:
            d.save_btn.click()
            self.case.wait(lambda: not self.monitor.running)
            self.assertEqual(get.call_count, 1)
            self.assertFalse(self.client.ready.exists())
        d = self.dialog()
        d.prepare.click()
        self.ws.active = sentinel = Mock()
        try:
            with patch.object(gh, "_request", return_value=self.index) as get, patch(
                    "updates_ui.daemon", side_effect=lambda f: f()):
                d.save_btn.click()
                self.assertEqual(get.call_count, 1)
            self.assertIs(self.ws.active, sentinel)
            sentinel.cancel.assert_not_called()
            self.assertFalse(self.client.ready.exists())
        finally:
            self.ws.active = None
        with patch.object(gh, "_request", side_effect=[self.index, self.zip]):
            self.monitor.check()
            self.case.wait(lambda: not self.monitor.running)
        self.assertEqual(self.client.staged(), "3.0.3")
        self.assertFalse(self.ws.active or self.ws.settings["enabled"])

    def test_changed_preference_or_started_task_during_fetch_prevents_staging(self):
        source = replace(SOURCE, auto=True, prepare=True)
        for action in ["disable", "running"]:
            source.save(self.client)
            def get(*args, metadata=False):
                if metadata:
                    return self.index
                if action == "disable":
                    SOURCE.save(self.client)
                else:
                    self.ws.active = Mock()
                return self.zip
            try:
                with patch.object(gh, "_request", side_effect=get) as reader, patch(
                        "updates_ui.daemon", side_effect=lambda f: f()):
                    self.monitor.check()
                    self.assertEqual(reader.call_count, 2)
                self.assertFalse(self.client.ready.exists())
                self.assertFalse(self.monitor.running)
            finally:
                self.ws.active = None

    def test_manual_github_update_uses_real_safety_dialog_and_verified_backup(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication
        from recovery_ui import UpdateSafely
        import recovery
        d = self.github_dialog()
        with patch.object(gh, "_request", side_effect=[self.index, self.zip]):
            d.check_btn.click()
            self.case.wait(lambda: not d.working)
        self.assertTrue(d.change)
        confirmed = []
        def prepare():
            box = QApplication.activeModalWidget()
            if not isinstance(box, UpdateSafely):
                if box:
                    box.reject()
                return
            box.save_btn.click()
            def close():
                if box.working or (box.waiting and not box.prepared):
                    QTimer.singleShot(25, close)
                    return
                confirmed.append((box.prepared, box.save_btn.text()))
                box.reject()
            QTimer.singleShot(25, close)
        QTimer.singleShot(10, prepare)
        d.check_btn.click()
        self.assertEqual(confirmed, [(True, "Restart now")])
        self.assertTrue(recovery.marker(self.ws.file).is_file())
        self.assertEqual(self.client.staged(), "3.0.3")
        self.assertTrue(d.rollback.isEnabled())
        self.assertFalse(d.change or self.ws.settings["enabled"])
