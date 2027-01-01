"""The local preview subprocess. Qt WebEngine is never imported by the queue or the app's main process."""

import json
import os
import sys
from pathlib import Path
from urllib.parse import unquote

if sys.platform.startswith("linux"):
    from linux_ui import system_keyboard
    _keyboard = system_keyboard()

from PySide6.QtCore import QBuffer, QByteArray, QEvent, QIODevice, Qt, QTimer, QUrl
from PySide6.QtGui import QKeyEvent
from PySide6.QtWebEngineCore import (
    QWebEnginePage,
    QWebEngineProfile,
    QWebEngineScript,
    QWebEngineSettings,
    QWebEngineUrlRequestInterceptor,
    QWebEngineUrlRequestJob,
    QWebEngineUrlScheme,
    QWebEngineUrlSchemeHandler,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication

from locations import ROOT
from web_preview import SIZES, STEPS, Site, safe_label, test_steps, distribution_link

SCHEME = "cc-site"
HOST = "project"
WORLD = QWebEngineScript.ScriptWorldId.ApplicationWorld.value
CSP = (
    b"default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    b"font-src 'self' data:; img-src 'self' data: blob:; media-src 'self' blob: data:; "
    b"connect-src 'self'; base-uri 'self'; form-action 'none'; object-src 'none'; "
    b"frame-src 'none'; worker-src 'none'; manifest-src 'self'"
)
PROBE = (ROOT / "browser_probe.js").read_text(encoding="utf8")
STEP = (ROOT / "browser_step.js").read_text(encoding="utf8")


def register():
    scheme = QWebEngineUrlScheme(SCHEME.encode())
    scheme.setSyntax(QWebEngineUrlScheme.Syntax.Host)
    scheme.setFlags(QWebEngineUrlScheme.Flag.CorsEnabled | QWebEngineUrlScheme.Flag.FetchApiAllowed)
    QWebEngineUrlScheme.registerScheme(scheme)


def address(site):
    if site.server:
        return QUrl(site.server + "/")
    url = QUrl(f"{SCHEME}://{HOST}")
    url.setPath("/" + site.home, QUrl.ParsingMode.DecodedMode)
    return url


def local(url, site):
    if url.userInfo():
        return False
    if site.server:
        return (
            url.scheme() == "http"
            and url.host() == "127.0.0.1"
            and url.port() == int(site.server.split(":")[-1])
        )
    return url.scheme() == SCHEME and url.host() == HOST and url.port() == -1


class Findings:
    def __init__(self):
        self.errors, self.warnings, self.files = [], [], set()
        self.live_reload_blocked = False

    def add(self, text, *, note=False):
        items = self.warnings if note else self.errors
        if len(items) < 20 and text not in items:
            items.append(text)


class Access(QWebEngineUrlRequestInterceptor):
    def __init__(self, profile, site, findings):
        super().__init__(profile)
        self.site, self.findings = site, findings

    def interceptRequest(self, info):
        url = info.requestUrl()
        kind = info.resourceType().name.removeprefix("ResourceType")
        if (bytes(info.requestMethod()) in (b"GET", b"HEAD") and not info.isDownload()) and kind not in (
            "Object",
            "PluginResource",
            "SubFrame",
            "Worker",
            "ServiceWorker",
            "SharedWorker",
            "Ping",
            "WebSocket",
            "Prefetch",
        ):
            if local(url, self.site):
                if self.site.server and len(self.findings.files) < 1000:
                    self.findings.files.add(url.path())
                return
            if url.scheme() in ("data", "blob") and kind in ("Image", "FontResource", "Media"):
                return
        info.block(True)
        if (
            self.site.server
            and kind == "WebSocket"
            and url.scheme() == "ws"
            and url.host() == "127.0.0.1"
            and url.port() == int(self.site.server.split(":")[-1])
        ):
            self.findings.live_reload_blocked = True
            self.findings.add("Server live connections are off. Select Reload to see changes.", note=True)
            return
        if kind == "Script":
            self.findings.add("A script was blocked by the local-only preview.")
        elif kind != "Favicon":
            self.findings.add("External resources or restricted requests were skipped.", note=True)


class Files(QWebEngineUrlSchemeHandler):
    def __init__(self, profile, site, findings):
        super().__init__(profile)
        self.site, self.findings = site, findings

    def requestStarted(self, job):
        url = job.requestUrl()
        if self.site.server or not local(url, self.site) or bytes(job.requestMethod()) != b"GET":
            job.fail(QWebEngineUrlRequestJob.Error.RequestDenied)
            return
        rel = url.path(QUrl.ComponentFormattingOption.FullyDecoded).removeprefix("/")
        try:
            mime, data = self.site.read(rel)
        except (ValueError, OSError):
            if rel != "favicon.ico":
                self.findings.add("Unavailable local asset  ·  " + safe_label(rel))
            job.fail(QWebEngineUrlRequestJob.Error.UrlNotFound)
            return
        self.findings.files.add(rel)
        buf = QBuffer(job)
        buf.setData(data)
        buf.open(QIODevice.OpenModeFlag.ReadOnly)
        # PySide represents QMultiMap values as lists, even for one value.
        job.setAdditionalResponseHeaders(
            {
                QByteArray(b"Content-Security-Policy"): [QByteArray(CSP)],
                QByteArray(b"Cache-Control"): [QByteArray(b"no-store")],
            }
        )
        job.reply(mime.encode(), buf)


class Page(QWebEnginePage):
    def __init__(self, profile, view, site, findings):
        super().__init__(profile, view)
        self.site, self.findings = site, findings
        self.permissionRequested.connect(lambda perm: perm.deny())
        self.fileSystemAccessRequested.connect(lambda req: req.reject())
        self.setAudioMuted(True)
        script = QWebEngineScript()
        script.setWorldId(WORLD)
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        script.setSourceCode("""
          globalThis.__ccErrors=0;
          addEventListener('error',e=>{if(e.message)globalThis.__ccErrors++});
          addEventListener('unhandledrejection',()=>globalThis.__ccErrors++);
        """)
        self.scripts().insert(script)
        settings = self.settings()
        for key in (
            "AutoLoadIconsForPage",
            "JavascriptCanOpenWindows",
            "JavascriptCanAccessClipboard",
            "LocalContentCanAccessRemoteUrls",
            "LocalContentCanAccessFileUrls",
            "ScreenCaptureEnabled",
            "HyperlinkAuditingEnabled",
            "PluginsEnabled",
            "AllowWindowActivationFromJavaScript",
            "JavascriptCanPaste",
            "DnsPrefetchEnabled",
            "PdfViewerEnabled",
            "NavigateOnDropEnabled",
            "WebGLEnabled",
            "FullScreenSupportEnabled",
            "ErrorPageEnabled",
        ):
            settings.setAttribute(getattr(QWebEngineSettings.WebAttribute, key), False)
        for key in ("WebRTCPublicInterfacesOnly", "PlaybackRequiresUserGesture"):
            settings.setAttribute(getattr(QWebEngineSettings.WebAttribute, key), True)
        settings.setUnknownUrlSchemePolicy(
            QWebEngineSettings.UnknownUrlSchemePolicy.DisallowUnknownUrlSchemes
        )

    def acceptNavigationRequest(self, url, kind, main):
        return bool(
            main and local(url, self.site) and kind != self.NavigationType.NavigationTypeFormSubmitted
        )

    def chooseFiles(self, *_):
        return []

    def javaScriptAlert(self, *_):
        self.findings.add("The page requested a dialog.", note=True)

    def javaScriptConfirm(self, *_):
        return False

    def javaScriptPrompt(self, *_):
        return False, ""

    def javaScriptConsoleMessage(self, level, message, line, source):
        # Raw console text can include secrets or page-authored instructions.
        if level != self.JavaScriptConsoleMessageLevel.ErrorMessageLevel:
            return
        if "Content Security Policy" in message and message.startswith(("Refused to ", "Connecting to ")):
            if "script" in message[:45].lower():
                self.findings.add("A script was blocked by the local-only preview.")
            else:
                self.findings.add("External resources or restricted requests were skipped.", note=True)
            return
        src = QUrl(source)
        if (
            self.findings.live_reload_blocked
            and local(src, self.site)
            and src.path() == "/@vite/client"
            and message.startswith("[vite] failed to connect to websocket")
        ):
            # Vite also logs the denied HMR connection via console.error.
            # Its optional auto-update channel is deliberately disabled in preview.
            return
        filename = safe_label(src.fileName()) if local(src, self.site) else ""
        suffix = ("  ·  " + filename if filename else "") + (" line " + str(line) if line else "")
        self.findings.add("JavaScript or console error" + suffix)


class Browser(QWebEngineView):
    def __init__(self, site, parent=None):
        super().__init__(parent)
        self.site = site
        self.findings = Findings()
        self.private = QWebEngineProfile(self)
        self.private.setHttpCacheType(QWebEngineProfile.HttpCacheType.NoCache)
        self.private.downloadRequested.connect(lambda req: req.cancel())
        self.access = Access(self.private, site, self.findings)
        self.files = Files(self.private, site, self.findings)
        self.private.setUrlRequestInterceptor(self.access)
        self.private.installUrlSchemeHandler(SCHEME.encode(), self.files)
        self.tab = Page(self.private, self, site, self.findings)
        self.setPage(self.tab)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.setAcceptDrops(False)

    def begin(self):
        self.setUrl(address(self.site))

    def dispose(self):
        self.stop()
        self.hide()
        self.tab.deleteLater()
        self.deleteLater()


class Runner:
    """Load each layout in a fresh memory-only profile and fail closed on renderer errors."""

    def __init__(self, app, site, steps, pictures):
        self.site, self.steps, self.pictures = site, steps, pictures
        self.app, self.view, self.finished = app, None, False
        self.results = []
        self.timer = QTimer()
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(lambda: self.fail("The browser timed out while checking this page."))
        self.timer.start(43000)
        QTimer.singleShot(0, self.next_layout)

    def fail(self, text):
        self.finish({"error": text})

    def finish(self, result):
        if self.finished:
            return
        self.finished = True
        self.timer.stop()
        if self.view:
            self.view.dispose()
            self.view = None
        print(json.dumps(result), flush=True)
        QTimer.singleShot(50, self.app.quit)

    def next_layout(self):
        if self.finished:
            return
        if self.site.changed():
            return self.fail("Files changed during verification. Run the checks again.")
        if len(self.results) == len(SIZES):
            return self.finish(
                dict(
                    entry=self.site.entry,
                    sizes=self.results,
                    tests=len(self.steps),
                    assets=self.site.watched if self.pictures else {},
                )
            )
        self.name, self.width, self.height = SIZES[len(self.results)]
        self.initial = True
        self.view = view = Browser(self.site)
        view.resize(self.width, self.height)
        view.loadFinished.connect(lambda ok: self.loaded(view, ok))
        view.tab.renderProcessTerminated.connect(
            lambda *_: self.fail("The page renderer closed unexpectedly.")
        )
        view.show()
        view.begin()

    def loaded(self, view, ok):
        if self.finished or view is not self.view:
            return
        if not ok:
            return self.fail(
                "The start page or a test destination could not load. Check the page and server."
            )
        if self.initial:
            self.initial = False
            QTimer.singleShot(640, self.probe)

    def probe(self):
        if self.finished:
            return
        if not local(self.view.url(), self.site):
            return self.fail("The browser left the selected website.")
        self.view.tab.runJavaScript(PROBE, WORLD, self.record)

    def record(self, raw, *, after=False):
        if self.finished:
            return
        try:
            data = json.loads(raw)
            findings = self.view.findings
            if (data["width"], data["height"]) != (self.width, self.height):
                raise ValueError
            for msg in data["errors"]:
                findings.add(msg)
            for msg in data["warnings"]:
                findings.add(msg, note=True)
            for anchor in data.get("missingTargets", ()):
                findings.add("Missing page section  ·  #" + safe_label(anchor))
            if not after:
                self.links = data["links"]
            if self.site.server and data["localLinks"]:
                findings.add("Other server routes were not followed.", note=True)
            elif not self.site.server:
                for path in data["localLinks"]:
                    rel = unquote(path.removeprefix("/"))
                    try:
                        self.site.lookup(rel, link=True)
                        if distribution_link(rel):
                            findings.add("Archives and checksum links were checked for existence only.", note=True)
                    except (ValueError, OSError):
                        findings.add("Missing or restricted local link  ·  " + safe_label(rel))
            if self.pictures and not after:
                dest = Path(self.pictures) / (self.name.lower() + ".png")
                pixmap = self.view.grab()
                if pixmap.size() != self.view.size():
                    pixmap = pixmap.scaled(
                        self.view.size(),
                        Qt.AspectRatioMode.IgnoreAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                if dest.exists() or dest.is_symlink() or not pixmap.save(str(dest), "PNG"):
                    return self.fail("Could not save the local preview image.")
        except (ValueError, KeyError, TypeError, OSError):
            return self.fail("The browser could not measure the rendered page.")
        if after:
            return self.save_size()
        self.index = 0
        self.step()

    def step(self):
        if self.finished:
            return
        if self.index == len(self.steps):
            if self.steps:
                # A final click can leave a blank page, break the layout or reject a promise.
                return self.view.tab.runJavaScript(PROBE, WORLD, lambda raw: self.record(raw, after=True))
            return self.save_size()
        item = self.steps[self.index]
        if item["action"] in ("tab", "enter"):
            key = Qt.Key.Key_Tab if item["action"] == "tab" else Qt.Key.Key_Return
            target = self.view.focusProxy() or self.view
            for event in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
                QApplication.sendEvent(target, QKeyEvent(event, key, Qt.KeyboardModifier.NoModifier))
            return self.step_result("ok")
        self.view.tab.runJavaScript(STEP + "(" + json.dumps(item) + ")", WORLD, self.step_result)

    def step_result(self, value):
        if self.finished:
            return
        if value != "ok":
            action = STEPS[self.steps[self.index]["action"]]
            self.view.findings.add(
                f"Interaction {self.index + 1} · {action} · {safe_label(value or 'test did not finish')}"
            )
            return self.save_size()
        self.index += 1
        QTimer.singleShot(240, self.step)

    def save_size(self):
        view, self.view = self.view, None
        findings = view.findings
        if view.tab.isLoading() or not local(view.url(), self.site):
            findings.add("Interaction ended before the new page was ready.")
        if not findings.files:
            findings.add("No website files were loaded.")
        self.results.append(
            dict(
                name=self.name,
                width=self.width,
                height=self.height,
                links=self.links,
                files=len(findings.files),
                errors=findings.errors,
                warnings=findings.warnings,
            )
        )
        view.dispose()
        QTimer.singleShot(30, self.next_layout)


def main():
    os.umask(0o077)
    register()
    app = QApplication([sys.argv[0]])
    app.setQuitOnLastWindowClosed(False)

    def failed(*_):
        print(json.dumps({"error": "The browser check stopped unexpectedly."}), flush=True)
        app.exit(1)

    if sys.argv[1] == "surface":
        from browser_surface import Surface
        runner = Surface(app, Browser, json.loads(sys.stdin.buffer.readline(65536)))
    elif sys.argv[1] == "check":
        sys.excepthook = failed
        folder, entry, steps, pictures = json.loads(sys.stdin.buffer.readline(65536))
        runner = Runner(app, Site(folder, entry), test_steps(steps), pictures)
    else:
        from browser_window import Preview

        runner = Preview(app, *json.loads(sys.stdin.buffer.readline(65536)))
        runner.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
