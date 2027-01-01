"""Make screenshots of the real widgets with synthetic records only. Run in a test display."""
from pathlib import Path
import os
import sys
import tempfile
import time
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from PySide6.QtWidgets import QApplication
from application import MainWindow, style
from models import visible_models
import accounts
import appearance
import workspace as w


def capture(name):
    for _ in range(8):
        app.processEvents()
    assert win.grab().save(str(HERE / (name + ".png")))


app = QApplication([])
style(app)
def shot(box,name):
    box.show()
    for _ in range(9):
        app.processEvents()
    assert box.grab().save(str(HERE/(name+".png")))
    box.reject()
    box.deleteLater()
with tempfile.TemporaryDirectory() as temp, patch.object(w, "daemon", return_value=None), patch("review_ui.daemon",return_value=None), \
     patch.object(w, "STATE", Path(temp)), patch.object(accounts, "STATE", Path(temp)), \
     patch.dict(os.environ, {"CUSTOM_CODEX_API_KEY":"", "OPENAI_ADMIN_KEY":""}), \
     patch.dict(w.PROFILES, {"Codex CLI":Path(temp)}, clear=True):
    appearance.apply(app, "dark")
    win = MainWindow()
    win.resize(1272, 780)
    win.show()
    win.welcome.display("new")
    win.welcome.status.setText("Use your own ChatGPT account for the Codex allowance and projects on this computer.")
    capture("welcome")
    owner = accounts.Identity("preview", "demo@example.invalid", "plus", "")
    profile = "Codex CLI"
    win.connect_account(profile, owner, False)
    ws = win.ws
    now = int(time.time())
    ws.scanning = False
    ws.settings.update(reserve=20, notify=False, budget=25, enabled=False)
    ws.limits = dict(allowed=True, exhausted=False, windows=[
        dict(left=76, minutes=300, reset=now+2113), dict(left=52, minutes=10080, reset=now+623421)])
    ws.checked = now
    ws.settings["credits"] = {profile: dict(cents=1234, saved=now, source="billing")}
    ws.credit_link.snapshot = lambda: dict(paired=True, setup=False, live=True, message="Connected to OpenAI Billing.")
    ws.api.report = dict(connected=True, busy=False, checked=now, spent=6.25, orgLimit=50,
                         enforcing=False)
    ws._project_key = "sk-preview"
    ws.model_check = "untested"
    ws.saved_keys = {"project"}
    names = ["Orchard Studio", "Field Notes", "Inventory", "Garden Planner", "Travel Log", "Proofreader", "Weather Station"]
    topics = ["Review the new export dialog", "Check tablet layout", "Add search", "Calendar view",
              "Save drafts", "Rewrite help", "Daily data"]
    projects, threads = [], []
    for i, name in enumerate(names):
        path = str(Path("/Projects") / name)
        updated = now - (250, 2500, 5900, 9600, 25340, 89000, 184000)[i]
        projects.append(dict(id=str(i), name=name, updatedAt=updated, roots=[dict(path=path)]))
        threads.append(dict(title=topics[i], id="chat"+str(i), cwd=path, updated=updated, active=False, profile=profile,
                            project=str(i), turn="interrupted" if i == 3 else "completed", reply="Updates saved."))
        ws.set_project(profile, path, ("High", "High", "Normal", "Normal", "Low", "Low", "Low")[i],
                       ("never", "empty", "reserve", "never", "never", "api_only", "never")[i])
    models = visible_models([dict(model="gpt-6.2-sol", displayName="GPT-6.2-Sol", isDefault=True, defaultReasoningEffort="medium",
                                  serviceTiers=[dict(id="priority"), dict(id="ultrafast")],
                                  supportedReasoningEfforts=[dict(reasoningEffort=e) for e in ("low","medium","high")])])
    ws.catalog[profile].update(projects=projects, threads=threads, loading=False, models=models)
    ws.threads = threads
    ws.catalog_revision += 1
    for i, total, count in [(0, 5, 2), (1, 4, 3), (2, 8, 5), (4, 4, 4), (5, 3, 1)]:
        steps = ["Build the export dialog", "Add a preview", "Test large files",
                 "Check keyboard navigation", "Update the installation guide"]
        ws.settings["checklists"][profile + "/project/" + str(i)] = [
            dict(step=steps[j] if i == 0 else "Step " + str(j+1),
                 status="completed" if j < count else "pending") for j in range(total)]
    # The scheduler is inert in this disposable profile. Exercise real task rendering.
    queue = []
    for i in (0, 1, 3):
        thread = threads[i]
        queue.append(dict(id="sample-" + str(i), folder=thread["cwd"], profile=profile, title=topics[i],
                          thread=thread["id"], projectId=thread["project"], state="Paused", prompt=topics[i],
                          auto=False, pc=False, once=False, runs=1, sent=True, payment="project", after=0,
                          stalls=0, modified=thread["updated"], checkpoint=True, webCheck=""))
    ws.jobs = queue
    ws.settings["enabled"] = True
    current = queue[0]
    current.update(state="Running", auto=True, source="codex", startedAt=now-324, heartbeat=now-4,
                   limitPercent=10, limitTokens=200000, limitUSD=4.25, codexDrops={"300":3, "10080":1},
                   codexTokens=72314, queueProject=profile+"/project/0",
                   startAllowance=54, milestone="2.0 RC1", actionCount=7, testCommand="python3 -m unittest",
                   turnFiles={"export_dialog.py": "Edited", "tests/test_export.py": "Added"},
                   continuous=profile+"/project/0", approved=ws.settings["checklists"][profile+"/project/0"],
                   selectedModel="gpt-6.2-sol", effort="medium", speed="priority")
    ws.active = w.Run(ws, current)
    ws.active.turn = "demo-turn"
    ws.active.chat_rows = [("You", "Check the export dialog with large files. Keep the keyboard controls working."),
                           ("Codex", "The first eight checks passed, including keyboard navigation.")]
    ws.live = "I’m now checking how the preview handles a file with 20,000 rows…"
    ws.events = [dict(job=current["id"], title=current["title"], time=now-offset, kind=kind, text=text,run=1)
                 for offset,kind,text in [(324,"Starting","Codex  ·  Orchard Studio"),
                    (218,"Checkpoint","Saved 29 project files."),
                    (42,"Progress","Checking the export preview with a large file."),
                    (4,"Project test","Running the export tests.")]]
    queue[1].update(auto=True, state="Ready", runs=0, sent=False)
    queue[2].update(title="Check the interface on a tablet", ownerHold=True, thread="", runs=0, sent=False,
                    prompt="Check the calendar on a physical tablet. Record any clipping or focus problems.")
    import queue_policy
    queue_policy.ledger(ws.settings).update(codexTokens=72314, codexDrops={"300":3}, spentMicros=180000)
    win.tick()
    capture("dashboard")
    from settings_ui import Preferences
    from PySide6.QtWidgets import QMenu
    with patch.object(ws, "file", Path("Example user/Custom Codex/queue.json")):
        shot(Preferences(win.hosted), "settings")
    win.hosted.account_menu()
    for _ in range(8):
        app.processEvents()
    account = next(box for box in win.hosted.findChildren(QMenu) if box.isVisible())
    assert account.grab().save(str(HERE / "account.png"))
    account.hide()
    appearance.apply(app, "light")
    win.tick()
    capture("dashboard-light")
    appearance.apply(app, "dark")
    win.hosted.go(1)
    win.tick()
    win.hosted.queue.select_job(current["id"])
    capture("queue")
    q = win.hosted.queue
    extra = [
        dict(queue[1], id="extra-1", title="Check import validation", thread="", queueProject=profile+"/project/1"),
        dict(queue[1], id="extra-2", title="Review keyboard shortcuts", thread="", queueProject=profile+"/project/1"),
        dict(queue[2], id="extra-3", title="Verify the printed calendar", prompt="Check a sample printout.")]
    ws.jobs.extend(extra)
    ws.catalog_revision += 1
    win.tick()
    q.filter_by["all"].click()
    q.fold_output.click()
    # Extra examples show the same fixture in both layouts and themes.
    q.table.toggle(list(q.table.records.headings)[1])
    q.select_job(current["id"])
    capture("blocks")
    appearance.apply(app, "light")
    capture("queue-light")
    q.table.set_grouped(False)
    capture("priority-list")
    appearance.apply(app, "dark")
    q.table.set_grouped(True)
    q.table.fold_all(False)
    q.fold_output.click()
    del ws.jobs[-len(extra):]
    ws.catalog_revision += 1
    win.tick()
    q.filter_by["needs"].click()
    capture("needs-me")
    q.filter_by["work"].click()
    win.hosted.compose(next(p for p in win.hosted.dashboard.projects if p["name"] == "Inventory"))
    q.composer.title.setText("Test inventory search")
    q.composer.prompt.setPlainText("Check that product search works with a partial name and a stock number. "
                                   "Add tests for both cases and for an empty result.")
    for _ in range(8):
        app.processEvents()
    assert q.editor.grab().save(str(HERE / "new-task.png"))
    q.editor.reject()
    q.composer.title.clear()
    q.composer.prompt.clear()
    q.draft_status()
    from queue_settings import Schedule
    example = Schedule(win.hosted)
    example.quiet.setChecked(True)
    example.tokens.setValue(250000)
    example.percent.setValue(15)
    example.cost.setValue(3.00)
    shot(example, "schedule")
    from task_panel import TaskLimits
    dialog = TaskLimits(win.hosted, current)
    dialog.show()
    for _ in range(8):
        app.processEvents()
    assert dialog.grab().save(str(HERE / "limits.png"))
    dialog.close()
    thread = threads[0]
    ws.chat.reset(thread["cwd"], thread["id"], thread["title"], thread["project"])
    win.hosted.go(3)
    win.tick()
    win.hosted.chat.prompt.setPlainText("When this finishes, check the print layout too.")
    capture("live-chat")
    win.hosted.go(1)
    from monitor_ui import Monitor
    dialog = Monitor(win.hosted,current["id"])
    dialog.show()
    for _ in range(8):
        app.processEvents()
    assert dialog.grab().save(str(HERE / "monitor.png"))
    dialog.close()
    ws.active = None
    ws.live = ""
    ws.settings["enabled"] = False
    ws.jobs = []
    ws.events = []
    threads[1]["active"] = True
    ws.catalog_revision += 1
    thread = threads[0]
    ws.chat.reset(thread["cwd"], thread["id"], thread["title"], thread["project"])
    ws.chat.messages = [
        ("You", "Can you check the export dialog before I send it to the team?"),
        ("Codex", "The preview works. I found one issue with keyboard navigation. Pressing **Tab** skips the file name field."),
        ("You", "Fix that and add a test for it."),
        ("Codex", "I changed the focus order in `export_dialog.py`. The cursor now moves from the format picker to the file name, then to Export.\n\n**8 tests passed**, including the new keyboard test."),
    ]
    win.resize(1272, 846)
    win.tick()
    win.hosted.go(3)
    win.hosted.chat.picker.model.select("gpt-6.2-sol")
    win.hosted.chat.picker.speed.select("priority")
    win.hosted.chat.prompt.setPlainText("Can you also check what happens with a large file?")
    capture("chat")
    import updates
    import updates_ui
    example = updates.Updates(Path(temp)/"updates", updates_ui.VERSION)
    with patch.object(updates_ui, "updater", return_value=example):
        dialog = updates_ui.UpdateDialog(win.hosted)
        dialog.source.select("github")
        dialog.repository.setText("viperboothy/Custom-Codex")
        dialog.show()
        for _ in range(8):
            app.processEvents()
        assert dialog.grab().save(str(HERE / "github.png"))
        dialog.close()
    import project_review as evidence
    import software_updates as programs
    from review_ui import Completion
    from software_ui import SoftwareUpdates
    from builds_ui import Builds
    from PySide6.QtCore import Qt
    project=next(p for p in win.hosted.dashboard.projects if p["name"]=="Weather Station")
    folder=project["folders"][0]
    progress=evidence.read_list("PROGRESS.md",b"""- [x] Add daily forecasts
- [x] Cache the last reading
- [x] Implement offline mode
- [x] Update labels
- [x] Save preferences
- [ ] Add a 7-day chart
- [ ] Check the unit selector with the keyboard
- [ ] Manual test on a tablet
- [ ] Owner approval for publishing""")
    verified=evidence.Verification("58 source files read  ·  4 files or folders excluded\n"
                "37 Python, JSON or TOML files parsed  ·  0 errors\n"
                "8 possible test files  ·  Tests have not run in this check.\n"
                "These checks cannot prove project completion or replace manual testing.",False,"sample")
    with patch("project_review.inspect_folder",return_value=progress),patch(
            "project_review.verify_files",return_value=verified),patch("chat_tools_ui.daemon",side_effect=lambda f:f()):
        dialog=Completion(win.hosted,folder,project)
        dialog.items.item(0).setCheckState(Qt.CheckState.Checked)
        dialog.items.item(1).setCheckState(Qt.CheckState.Checked)
        shot(dialog,"completion")
    state={"prepared":"ab53ca7b1ecd","current":"3db71293c808","previous":"684ad5acc3d1"}
    records={k:dict(name="Weather Station",entry="weather-station",hashes=list(range(17)),size=1532960)
             for k in state}
    with patch("project_builds.describe_versions",return_value=(state,records)):
        shot(Builds(win.hosted,folder),"builds")
    with patch("software_updates.available",return_value=(programs.FLATPAK,Path("/usr/bin/flatpak"))):
        dialog=SoftwareUpdates(win.hosted)
        catalog=tuple(programs.Package(programs.FLATPAK,scope,"org.example."+name.replace(" ","")+"/x86_64/stable",
                       name,v1,v2,"Example repository") for name,scope,v1,v2 in [
                       ("Audio Studio","user","2.3.1","2.4.0"),("Field Notes","system","1.4.2","1.4.3"),
                       ("Garden Planner","user","4.1.1","4.2.0")])
        dialog.show_report(programs.Report(catalog))
        dialog.apps.setCurrentRow(1)
        shot(dialog,"programs")
    win.shutdown()
