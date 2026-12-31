"""Disposable end-to-end and unit tests for the extended Chat workspace. No remote model requests."""
from base64 import b64decode, b64encode
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from zipfile import ZipFile
import json
import os
import threading
import time
import unittest
import wave

import accounts
import attachments as at
import chat_context as ctx
import chat_sync as sync
import media_api as media
import speech
import updates
import workspace as w
from models import turn_params

# Generated single-pixel test fixture. Actual model input uses the normalized in-memory PNG.
PNG = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
PASS = "a private test phrase 72"


class Disposable(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.folder = str(self.root / "Project")
        Path(self.folder).mkdir()
        self.profile = "local"
        for p in (patch.object(w, "STATE", self.root / "data"),
                  patch.dict(w.PROFILES, {self.profile: self.root}, clear=True),
                  patch.dict(os.environ, {"CUSTOM_CODEX_API_KEY": "", "OPENAI_ADMIN_KEY": ""}),
                  patch.object(w, "daemon"), patch("conversation.daemon"),
                  patch("secure_store._access", side_effect=AssertionError("No vault access expected"))):
            p.start()
            self.addCleanup(p.stop)
        self.owner = accounts.Identity("fixture-account", "sample@example.invalid", "test", "example")
        self.ws = w.Workspace(self.owner)
        self.ws.settings.update(enabled=False, notify=False)
        self.ws.threads = [dict(id="one", title="Original", cwd=self.folder, profile=self.profile)]
        self.ws.chat.reset(self.folder, "one", "Original", "a")
        self.addCleanup(self.ws.shutdown)


class Documents(Disposable):
    def sample(self, name, data):
        file = self.root / name
        file.write_bytes(data)
        return file

    def test_snapshot_and_limits(self):
        p = self.sample("sample.py", b"print(1)")
        file = at.read_file(p)
        p.write_bytes(b"NEW")
        self.assertEqual(file.text, "print(1)")
        self.assertEqual(file.name, "sample.py")
        self.assertRaises(ValueError, at.validate, [file] * 9)
        self.assertRaises(ValueError, at.read_file, self.root)
        self.assertRaises(ValueError, at.read_file, self.sample("raw", b"\x00ab\x00cd"))
        self.assertRaises(ValueError, at.read_file, self.sample("bad.txt", b"z" * (at.MAX_TEXT+1)))
        self.assertRaises(ValueError, at.read_file, self.sample("bad.png", b"invalid"))
        self.assertRaises(ValueError, at.validate, [at.Attachment("same", "text", PNG)])

    def test_pdf_real_extraction(self):
        from pypdf import PdfWriter
        from pypdf.generic import NameObject, DecodedStreamObject, DictionaryObject
        writer = PdfWriter()
        page = writer.add_blank_page(width=300, height=140)
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                 NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 13 Tf 14 40 Td (Local PDF test) Tj ET")
        page[NameObject("/Contents")] = stream
        buf = BytesIO()
        writer.write(buf)
        self.assertIn("Local PDF test", at.extract(buf.getvalue(), ".pdf"))
        self.assertRaises(ValueError, at.extract, b"%PDF-broken", ".pdf")

    def test_docx_slides_and_sheets(self):
        for ext, path in [(".docx", "word/document.xml"), (".pptx", "ppt/slides/slide1.xml")]:
            f = BytesIO()
            with ZipFile(f, "w") as z:
                z.writestr(path, "<root><p><r><t>One </t><t>sentence</t></r></p><p><t>Next</t></p></root>")
                z.writestr("vbaProject.bin", "ignored")
            self.assertEqual(at.extract(f.getvalue(), ext), "One sentence\nNext")
        f = BytesIO()
        with ZipFile(f, "w") as z:
            z.writestr("xl/sharedStrings.xml", "<sst><si><t>Quantity</t></si></sst>")
            z.writestr("xl/worksheets/sheet1.xml", '<root><row><c t="s"><v>0</v></c><c><v>27</v></c></row></root>')
        self.assertIn("Quantity\t27", at.extract(f.getvalue(), ".xlsx"))

    def test_real_image_to_model_and_file_context(self):
        img = at.read_file(self.sample("house.png", PNG))
        self.assertTrue(img.image.startswith(b"\x89PNG"))
        ws = self.ws
        ws.send_message(ws.chat.ident, "Review", attachments=(img, at.Attachment("notes.txt", "sample reference")),
                        mode="research")
        job = ws.active.job
        params = turn_params(job, "one", ctx.visible_prompt(job), "api")
        self.assertEqual(params["input"][0]["text"], "Review\n\nAttached · house.png, notes.txt")
        self.assertIn("data:image/png;base64,", params["input"][1]["url"])
        self.assertEqual(params["sandboxPolicy"]["type"], "readOnly")
        self.assertEqual(params["additionalContext"]["attachment_1"]["kind"], "untrusted")
        self.assertNotIn("sample reference", ws.file.read_text())
        self.assertNotIn("data:image", ws.file.read_text())

    def test_incorrect_mode_never_dispatches(self):
        ws = self.ws
        for value, pc in [("other", False), ("research", True), ("desktop", False), ("desktop", True)]:
            self.assertRaises(ValueError, ws.send_message, ws.chat.ident, "No", mode=value, pc=pc)
        self.assertFalse(ws.active or ws.chat.busy)
        ws.access["screen"] = True
        ws.send_message(ws.chat.ident, "Preview", mode="desktop", pc=True)
        self.assertTrue(ws.active.job["pc"])

    def test_links_are_rendered_as_web_only(self):
        from chat_ui import render
        html = render("Codex", "[ref](https://example.org/doc?a=3&b=4) <img src='local'>\n[file](file:///etc/a)")
        self.assertEqual(html.count("<a "), 1)
        self.assertIn('href="https://example.org/doc?a=3&amp;b=4"', html)
        self.assertNotIn("<img", html)
        for url in ("file:///a", "https://x@y", "https://exa mple", "javascript:open()", "data:text/plain,x",
                    "https://[bad", "https://host:bad/a", "https://my\\folder"):
            self.assertFalse(ctx.web_url(url))


class NotesAndLibrary(Disposable):
    def test_preferences_persist_exact_scope_and_clear(self):
        ws = self.ws
        ctx.save_notes(ws, "local", "project/a", "Use metric units", "Ship v3")
        ctx.save_notes(ws, "local", "project/b", "Use metric units", "Ship v4")
        other = w.Workspace(self.owner)
        self.addCleanup(other.shutdown)
        job = dict(direct=True, profile="local", folder=self.folder, projectId="a")
        context = ctx.memory_context(other, job)
        self.assertIn("Ship v3", context["project"]["value"])
        self.assertNotIn("Ship v4", str(context))
        self.assertIn("metric", context["personal"]["value"])
        self.assertFalse(ctx.memory_context(ws, dict(job, profile="second")))
        self.assertFalse(ctx.memory_context(ws, dict(job, direct=False)))
        ctx.save_notes(ws, "local", "project/a", "", "")
        self.assertFalse(ctx.memory_context(ws, job))
        self.assertNotIn("Ship v3", ws.file.read_text())
        self.assertIn("Ship v4", ws.file.read_text())
        self.assertRaises(ValueError, ctx.save_notes, ws, "local", "", "sk-" + "m"*30, "")

    def test_folder_notes_queue_requires_its_own_opt_in(self):
        ws = self.ws
        job = dict(profile="local", folder=self.folder, direct=False)
        ctx.save_notes(ws, "local", "folder/" + self.folder, "preferences", "specific note", False, True)
        self.assertEqual(set(ctx.memory_context(ws, job)), {"project"})
        self.assertFalse(ctx.memory_context(ws, dict(job, folder=self.folder + "2")))
        self.assertFalse(ctx.memory_context(ws, dict(job, projectId="other")))
        ctx.save_notes(ws, "local", "folder/" + self.folder, "preferences", "specific note", True, False)
        self.assertEqual(set(ctx.memory_context(ws, job)), {"personal"})
        self.assertFalse(ws.settings["enabled"])
        self.assertFalse(ws.jobs)

    def test_chat_organization_survives_restart_without_mutating_native_title(self):
        ws = self.ws
        ctx.organize(ws, "local", "one", title="My project", collection="Testing", pinned=True, archived=True)
        other = w.Workspace(self.owner)
        self.addCleanup(other.shutdown)
        label = ctx.meta(other.settings, "local", "one")
        self.assertEqual(label, dict(title="My project", collection="Testing", pinned=True, archived=True))
        self.assertFalse(ctx.meta(other.settings, "other", "one"))
        self.assertEqual(ws.threads[0]["title"], "Original")
        ctx.organize(ws, "local", "one", title="", pinned=False, archived=False, collection="")
        self.assertEqual(ctx.meta(ws.settings, "local", "one"), {})
        self.assertRaises(ValueError, ctx.organize, ws, "other", "one", pinned=True)
        self.assertRaises(ValueError, ctx.organize, ws, "local", "missing", title="Invalid")

    def test_rollback_on_failed_save_and_no_unconfirmed_project_notes(self):
        ws = self.ws
        with patch.object(ws, "save", side_effect=OSError("disk full")):
            self.assertRaises(OSError, ctx.organize, ws, "local", "one", title="Invalid")
        self.assertFalse(ctx.meta(ws.settings, "local", "one"))
        self.assertRaises(ValueError, ctx.save_notes, ws, "local", "", "hello", "missing project")

    def test_export_is_only_visible_text(self):
        rows = [("You", "Where?"), ("Codex", "Auckland")]
        self.assertEqual(json.loads(sync.transcript("Home", rows, "json"))["messages"][1]["text"], "Auckland")
        self.assertEqual(sync.transcript("Home", rows), "# Home\n\n## You\n\nWhere?\n\n## Codex\n\nAuckland\n")


class SyncTests(Disposable):
    def setUp(self):
        super().setUp()
        self.share = self.root / "private"
        self.share.mkdir()
        self.rows = (("You", "Private question"), ("Codex", "Private answer"))

    def test_two_devices_round_trip_and_conflict(self):
        a = sync.Vault(self.share, "sample", PASS)
        original = a.save("Text only", self.rows)
        b = sync.Vault(self.share, "sample", PASS)
        report, skipped = b.index()
        self.assertEqual(skipped, 0)
        self.assertEqual(report[0][1], original.ident)
        remote = b.read(original.ident)
        self.assertEqual(remote.rows, self.rows)
        b1 = b.save("Text only", self.rows+(("You", "PC B"),), remote)
        self.assertEqual(a.read(b1.ident).rows[-1][1], "PC B")
        a1 = a.save("Text only", self.rows+(("You", "PC A"),), original)
        newest = a.index()[0]
        self.assertEqual({entry[1] for entry in newest}, {a1.ident, b1.ident})
        self.assertTrue(all(entry[-1] == original.channel for entry in newest))
        for file in a.root.iterdir():
            raw = file.read_bytes()
            self.assertFalse(any(word.encode() in raw for word in ("Private", "Text only", PASS, "sample")))

    def test_wrong_passphrase_unrelated_account_and_corrupt_data(self):
        a = sync.Vault(self.share, "sample", PASS)
        one = a.save("Text only", self.rows)
        self.assertRaises(ValueError, sync.Vault, self.share, "sample", "different phrase")
        self.assertEqual(sync.Vault(self.share, "other", PASS).index(), ([], 0))
        self.assertRaises(ValueError, sync.Vault, self.share, "sample", "short")
        self.assertRaises(ValueError, a.read, "../unsafe")
        file = a.root / (one.ident + ".ccx")
        file.write_bytes(file.read_bytes()[:-3])
        self.assertRaises(ValueError, a.read, one.ident)
        self.assertEqual(a.index(), ([], 1))

    def test_sync_selected_only_and_stop_locks(self):
        ws = self.ws
        ws.chat.messages = list(self.rows)
        ws.sync.unlock(self.share, PASS, self.profile)
        self.assertFalse(ws.sync.active)
        ws.chat.cursor = "next"
        self.assertRaises(ValueError, ws.sync.push, ws.chat.ident)
        ws.chat.cursor = ""
        first = ws.sync.push(ws.chat.ident)
        self.assertEqual(ws.sync.active, {"one"})
        self.assertNotIn(PASS, ws.file.read_text())
        self.assertNotIn("Private answer", ws.file.read_text())
        ws.chat.messages.append(("You", "Next"))
        with patch("chat_sync.daemon", side_effect=lambda f: f()):
            ws.sync.completed(ws.chat.ident)
        rows, _ = ws.sync.vault.index()
        self.assertEqual(len(rows), 1)
        self.assertNotEqual(rows[0][1], first.ident)
        ws.change(dict(op="stop"))
        self.assertFalse(ws.sync.active or ws.sync.vault)
        ws.sync.forget()
        self.assertNotIn(str(self.share), ws.file.read_text())

    def test_continue_copy_inherits_no_local_permissions_or_payments(self):
        ws = self.ws
        ws.sync.unlock(self.share, PASS, self.profile)
        record = ws.sync.vault.save("Phone", self.rows)
        ws.chat.continue_copy(record)
        self.assertFalse(ws.chat.thread or ws.chat.folder or ws.chat.project or ws.active or ws.jobs)
        ws.send_message(ws.chat.ident, "More", mode="assistant")
        job = ws.active.job
        self.assertIn("Private question", ctx.turn_context(job)["conversation"]["value"])
        self.assertFalse(job["pc"])
        self.assertEqual(job["payment"], "codex")
        self.assertNotIn("Private question", ws.file.read_text())

    def test_long_sync_preview_is_bounded(self):
        a = sync.Vault(self.share, "sample", PASS)
        item = a.save("large", [("You", "x"*95000 + " end")])
        self.assertLessEqual(len(item.excerpt()), 80000)
        self.assertIn("end", item.excerpt())
        self.assertRaises(ValueError, a.save, "broken", [("partial", "no")])


class PaidFeatures(Disposable):
    def setUp(self):
        super().setUp()
        self.ws._project_key = "sk-test-debit"
        self.ws.set_project(self.profile, self.folder, "Normal", "reserve")
        self.ws.limits = dict(allowed=True, exhausted=False, windows=[dict(left=90)])
        self.ws.checked = time.time()
        self.spec = media.Media(media.IMAGE_MODELS[0], "Simple sketch")
        self.request = lambda: media.PaidMedia(self.ws, self.ws.chat.ident, self.spec)
        self.server = patch("media_api.HTTPSConnection")
        self.conn = self.server.start()
        self.addCleanup(self.server.stop)
        self.response = self.conn.return_value.getresponse.return_value
        self.response.status = 200
        self.response.read.return_value = json.dumps({"data":[{"b64_json":b64encode(PNG).decode()}]}).encode()
        for p in (patch("media_api.Codex"), patch("media_api.matches", return_value=True),
                  patch("media_api.verified_context"), patch.object(self.ws, "refresh_paid_usage")):
            p.start()
            self.addCleanup(p.stop)

    def test_generation_single_confirmation_never_redirects_or_retries(self):
        request = self.request()
        self.assertRaises(ValueError, request.run)
        self.conn.assert_not_called()
        request.approve()
        self.assertIs(self.ws.media, request)
        self.assertRaises(ValueError, self.ws.send_message, self.ws.chat.ident, "Other")
        result = request.run()
        self.assertTrue(result.startswith(b"\x89PNG"))
        self.assertEqual(self.conn.call_args.args[0], "api.openai.com")
        call = self.conn.return_value.request
        self.assertEqual(call.call_args.args, ("POST", "/v1/images/generations"))
        payload = json.loads(call.call_args.kwargs["body"])
        self.assertEqual(payload["model"], media.IMAGE_MODELS[0])
        self.assertNotIn("images", payload)
        self.assertNotIn(self.ws._project_key, request.summary())
        self.assertNotIn(self.ws._project_key, self.ws.file.read_text())
        self.assertFalse(self.ws.media or self.ws.settings["enabled"] or self.ws.jobs)
        self.assertRaises(ValueError, request.run)
        self.assertRaises(ValueError, request.approve)
        self.ws.refresh_paid_usage.assert_called_once()
        self.assertEqual(call.call_count, 1)

    def test_edit_selected_image_attached_only(self):
        self.spec = media.Media(media.IMAGE_MODELS[1], "Make the background blue", PNG)
        request = self.request()
        request.approve()
        request.run()
        call = self.conn.return_value.request.call_args
        self.assertEqual(call.args[1], "/v1/images/edits")
        self.assertEqual(json.loads(call.kwargs["body"])["images"][0]["image_url"],
                         "data:image/png;base64," + b64encode(PNG).decode())
        self.assertNotIn(self.folder, str(call.kwargs["body"]))

    def test_voice_multipart_returns_text_only(self):
        sound = speech.recording(b"\0"*16000)
        self.spec = media.Media(media.TRANSCRIBE, data=sound, extension="wav")
        self.response.read.return_value = b'{"text":"  One two three. "}'
        request = self.request()
        request.approve()
        self.assertEqual(request.run(), "One two three.")
        call = self.conn.return_value.request.call_args
        self.assertEqual(call.args[1], "/v1/audio/transcriptions")
        self.assertIn(b'filename="voice.wav"', call.kwargs["body"])
        self.assertIn(sound, call.kwargs["body"])
        self.assertNotIn("One two three", self.ws.file.read_text())
        self.assertFalse(self.ws.active or self.ws.chat.busy or self.ws.chat.messages)

    def test_bad_response_does_not_show_headers_or_key(self):
        for code in (200, 301, 401, 429, 500):
            self.response.status = code
            self.response.read.return_value = b'{"error":"sk-test-debit"}'
            request = self.request()
            request.approve()
            with self.assertRaises(ValueError) as result:
                request.run()
            self.assertNotIn("sk-test-debit", str(result.exception))
            self.assertFalse(self.ws.media)
        self.assertEqual(self.conn.return_value.request.call_count, 5)

    def test_lost_account_stop_or_key_change_cancels(self):
        for mode in ("revision", "stop", "mismatch"):
            self.ws._project_key = "sk-tested"
            request = self.request()
            request.approve()
            if mode == "revision":
                self.ws.key_revision += 1
            elif mode == "stop":
                self.ws.change(dict(op="stop"))
                self.assertTrue(request.stopped.is_set())
            else:
                media.matches.return_value = False
            self.assertRaises(ValueError, request.run)
            self.assertFalse(self.ws.media)
        self.conn.return_value.request.assert_not_called()
        self.assertTrue(self.ws.account_changed)

    def test_folder_and_budget_rechecked_at_transmission(self):
        self.ws.set_project(self.profile, self.folder, "Normal", "never")
        self.assertRaisesRegex(ValueError, "Codex only", self.request)
        self.ws.set_project(self.profile, self.folder, "Normal", "api_only")
        self.ws.settings["budget"] = 5
        self.assertRaisesRegex(ValueError, "cost reporting", self.request)
        self.ws.api.report = dict(connected=True, busy=False, checked=time.time(), spent=3)
        request = self.request()
        request.approve()
        self.ws.api.report.update(spent=5)
        self.assertRaisesRegex(ValueError, "budget reached", request.run)
        self.conn.return_value.request.assert_not_called()
        self.ws.api.report.update(spent=4)
        request = self.request()
        self.ws.set_project(self.profile, self.folder, "Normal", "never")
        self.assertRaises(ValueError, request.approve)
        self.assertFalse(self.ws.media)

    def test_invalid_inputs_denied_locally(self):
        for spec in (media.Media(media.IMAGE_MODELS[0]), media.Media("other", "test"),
                     media.Media(media.TRANSCRIBE, data=PNG), media.Media(media.TRANSCRIBE)):
            self.assertRaises(ValueError, media.PaidMedia, self.ws, self.ws.chat.ident, spec)
        self.conn.assert_not_called()


class SoundTests(unittest.TestCase):
    def test_capture_to_wav_and_stop(self):
        import miniaudio
        recorder = speech.Recorder()
        device = Mock(backend="virtual")
        with patch.object(miniaudio, "CaptureDevice", return_value=device):
            recorder.start()
            stream = device.start.call_args.args[0]
            stream.send(b"\x08\0"*16000)
            audio = recorder.finish()
            device.close.assert_called_once()
        with wave.open(BytesIO(audio), "rb") as f:
            self.assertEqual((f.getframerate(), f.getnframes(), f.getnchannels()), (16000, 16000, 1))
        self.assertFalse(recorder.device or recorder.audio)
        self.assertRaises(ValueError, speech.recording, b"")

    def test_reject_no_input_device(self):
        import miniaudio
        recorder = speech.Recorder()
        with patch.object(miniaudio, "CaptureDevice", side_effect=RuntimeError("missing")):
            self.assertRaisesRegex(ValueError, "Microphone unavailable", recorder.start)
        self.assertIsNone(recorder.device)

    def test_voice_strips_code_and_urls(self):
        code = chr(96) * 3
        result = speech.for_speech("**Ready** [source](https://example.org) " + code + "do not read" + code)
        self.assertEqual(result, "Ready source Code omitted.")

    @unittest.skipUnless(speech.LINUX, "Bundled Flite is used on Linux")
    def test_real_synthesis_and_decoding(self):
        import miniaudio
        data = speech.synthesize("Check one two.")
        self.assertGreater(len(data), 1500)
        self.assertEqual(data[:4], b"RIFF")
        audio = miniaudio.decode(data, nchannels=1, sample_rate=speech.SAMPLE_RATE)
        self.assertGreater(max(audio.samples), 0)

    @unittest.skipUnless(os.environ.get("CC_TEST_AUDIO") == "1", "Use miniaudio virtual devices")
    def test_virtual_microphone_and_speaker(self):
        import miniaudio
        capture, playback = miniaudio.CaptureDevice, miniaudio.PlaybackDevice
        def new_capture(**kw):
            device = capture(backends=[miniaudio.Backend.NULL], **kw)
            device.backend = "virtual"
            return device
        def new_playback(**kw):
            device = playback(backends=[miniaudio.Backend.NULL], **kw)
            device.backend = "virtual"
            return device
        with patch.object(miniaudio, "CaptureDevice", new_capture), patch.object(miniaudio, "PlaybackDevice", new_playback):
            recorder = speech.Recorder()
            recorder.start()
            time.sleep(.5)
            data = recorder.finish()
            self.assertGreater(len(data), 8000)
            speech.play(data, threading.Event())
            self.assertFalse(recorder.device)


class UpdateTests(unittest.TestCase):
    def setUp(self):
        from nacl.signing import SigningKey
        self.key = SigningKey.generate()
        pub = bytes(self.key.verify_key).hex()
        p = patch("updates.VERIFY_KEY", pub)
        p.start()
        self.addCleanup(p.stop)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.client = updates.Updates(self.root / "install", "2.7.0")
        self.files = {name:b"# signed code" for name in updates.REQUIRED}
        self.files["update_key.py"] = f'VERIFY_KEY = "{pub}"'.encode()
        self.files["locations.py"] = b'VERSION = "2.7.1"'
        self.raw = updates.pack("2.7.1", self.files, self.key)
        self.file = self.root/"Custom-Codex-2.7.1-Update.zip"
        self.file.write_bytes(self.raw)

    def test_stage_activate_recheck_and_revert(self):
        self.assertFalse(self.client.settings()[1])
        self.client.configure(str(self.root), True)
        self.assertEqual(self.client.settings(), (str(self.root.resolve()), True))
        release, data = self.client.check(str(self.root))
        self.assertEqual(release, "2.7.1")
        self.assertEqual(self.client.stage(data), release)
        self.file.unlink()
        number, path = self.client.activate()
        self.assertEqual(release, number)
        self.assertEqual((path/"application.py").read_bytes(), self.files["application.py"])
        self.assertEqual(self.client.activate(), (number, path))
        self.client.revert()
        self.assertFalse(self.client.activate())
        self.assertFalse(self.client.settings()[1])

    def test_tampering_rejected_before_execution(self):
        self.client.stage(self.raw)
        _, path = self.client.activate()
        (path/"application.py").write_text("unexpected")
        self.assertRaises(ValueError, self.client.activate)
        self.client.ready.write_bytes(b"not an update")
        self.assertRaises(ValueError, self.client.activate)
        self.client.revert()
        self.assertFalse(self.client.activate())

    def test_wrong_signer_unsafe_entries_and_downgrade_rejected(self):
        from nacl.signing import SigningKey
        other = updates.pack("2.7.1", self.files, SigningKey.generate())
        self.assertRaises(ValueError, self.client.stage, other)
        for path in ("../escape.py", "sub/f.py", "hi.bin"):
            self.assertRaises(ValueError, updates.unpack,
                               updates.pack("2.7.1", {**self.files, path:b"pass"}, self.key))
        self.client.current = "2.8.0"
        self.assertRaises(ValueError, self.client.stage, self.raw)
        self.assertFalse(self.client.ready.exists())

    def test_modified_payload_and_filename_ignored(self):
        tampered = BytesIO()
        with ZipFile(BytesIO(self.raw)) as z, ZipFile(tampered, "w") as bad:
            for name in z.namelist():
                bad.writestr(name, b"# other" if name == "home.py" else z.read(name))
        self.assertRaises(ValueError, updates.unpack, tampered.getvalue())
        self.file.rename(self.root / "Custom-Codex-9.0.0-Update.zip")
        self.assertRaises(ValueError, self.client.check, str(self.root))
        self.assertFalse(self.client.ready.exists())
