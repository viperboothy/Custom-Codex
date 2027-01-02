"""Write a self-contained static download index with relative links and no telemetry."""
import base64

from release import OUTPUT, PREFIX, VERSION, filename, HERE, ROOT

DESKTOP = [
    ("Windows", "Extract all files and open <b>Custom Codex.exe</b>.", [
        ("windows-x64", "Intel or AMD · x64"), ("windows-arm64", "Windows on ARM")]),
    ("macOS", "Move <b>Custom Codex.app</b> to Applications. Requires macOS 13 or later.", [
        ("macos-arm64", "Apple silicon · M series"), ("macos-x64", "Intel · x64")]),
    ("Linux", "Extract the archive and open <b>Custom Codex</b>. A graphical desktop is required.", [
        ("linux-x64", "Intel or AMD · x64"), ("linux-arm64", "ARM64 · aarch64")])
]
STYLES = """
:root{color-scheme:dark;font-family:Inter,-apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif;background:#0c131b;color:#f1f6ff}
*{box-sizing:border-box}body{margin:0}main{width:min(1150px,92%);margin:auto}
header,footer,nav,.file,.two,.app{display:flex;align-items:center;justify-content:space-between;gap:1rem}
header{padding:26px 0 18px;border-bottom:1px solid #253241}.app{font-size:18px;font-weight:700;gap:11px}
.app img{width:40px}nav a,summary{color:#a8bdd4;font-size:14px;font-weight:520}a{color:#86ebc7;text-decoration:none}a:hover,summary:hover{text-decoration:underline}
.two{padding:48px 0;gap:46px}.intro{flex:1}.tag{display:inline-flex;border-radius:20px;color:#83eacc;background:#16342f;font-weight:600;font-size:13px;padding:6px 12px}
h1{font-size:clamp(36px,4.2vw,58px);line-height:1.02;letter-spacing:-.045em;margin:21px 0 16px}h2{font-size:23px;letter-spacing:-.02em;margin:0 0 14px}
p,li{color:#acbed3;line-height:1.6;margin:.5rem 0}figure{margin:0;width:54%;flex-shrink:0}figure img{width:100%;display:block;border-radius:12px;border:1px solid #364454;box-shadow:0 20px 50px #06091078}figcaption{text-align:center;font-size:12px;color:#8298ad;margin-top:10px}
.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:16px}article,details{background:#151f2b;border:1px solid #2c394b;border-radius:14px;padding:21px}
article{display:flex;flex-direction:column}article p{font-size:14px;min-height:65px;margin:0 0 10px}b{color:#e0eaf5;font-weight:570}
.file{font-weight:620;font-size:14px;background:#233246;border:1px solid #36495f;color:#ddeafb;border-radius:9px;margin-top:10px;padding:13px 12px;gap:4px}
.file small{white-space:nowrap;font-size:12px;font-weight:550;opacity:.8}.file:first-of-type{background:#75e4be;color:#092520;border-color:#88ebcc}
.file:hover{filter:brightness(1.08);text-decoration:none}.file:focus-visible{outline:3px solid #b2dbff}
.notice{margin:18px 0 20px;font-size:14px}details{margin:10px 0;padding:14px 20px}summary{cursor:pointer;color:#d4e1ef}
details p,details li{font-size:14px}footer{border-top:1px solid #283342;margin-top:25px;padding:18px 0 32px;flex-wrap:wrap;color:#96acc0;font-size:13px}
details figure{margin:18px auto 8px;width:100%;max-width:940px}details figure img{margin:auto;width:auto;max-width:100%;box-shadow:none}
code{font-size:13px;color:#d3e4fc} @media(max-width:870px){.grid{grid-template-columns:1fr}.two{flex-direction:column;align-items:flex-start;gap:24px;padding:27px 0}figure{width:100%}article p{min-height:0}.file{font-size:15px}nav a:first-child{display:none}}
@media(max-width:430px){nav{display:none}.file{font-size:13px}.file small{font-size:11px}}
@media(prefers-color-scheme:light){
 :root{color-scheme:light;background:#edf2f6;color:#102638}
 article,details{background:white;border-color:#cbd7e2}header,footer{border-color:#cbd7e2}
 p,li,nav a,summary,details summary,figcaption,footer{color:#425c72}
 b,code,h1,h2{color:#102638}a,a:hover,summary:hover{color:#005d50}
 .file{background:#f3f6fa;color:#102638;border-color:#afbfce}
 .file:first-of-type{background:#087864;color:white;border-color:#087864}
 .file:focus-visible{outline-color:#245d9b}.tag{background:#d7f3ec;color:#005d50}
 figure img{border-color:#afbfce;box-shadow:0 16px 38px #25334212}
}
"""


def inline(file):
    mime = "image/svg+xml" if file.suffix == ".svg" else "image/png"
    return "data:" + mime + ";base64," + base64.b64encode(file.read_bytes()).decode("ascii")


def make_page():
    cards = []
    patch = PREFIX + "Update.zip"
    update_link = (f'<p class="notice"><b>Already using Custom Codex?</b> <a download href="{patch}">'
                   'Download the signed update ZIP</a>. Leave the ZIP intact, then select its folder in '
                   '<b>Settings → Updates → Application updates</b>. Earlier builds may show Updates in the footer.</p>'
                   if (OUTPUT / patch).is_file() else "")
    for title, instructions, choices in DESKTOP:
        html = "<article><h2>" + title + "</h2><p>" + instructions + "</p>"
        for target, cpu in choices:
            name = filename(target)
            size = round((OUTPUT / name).stat().st_size / 1e6)
            kind = "ZIP" if name.endswith(".zip") else "TAR.GZ"
            html += (f'<a download class="file" href="{name}" aria-label="Download {title}, {cpu}, {size} MB">'
                     f'<span>↓ &nbsp;{cpu}</span><small>{kind} · {size} MB</small></a>')
        cards.append(html + "</article>")
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'">
<title>Custom Codex · Desktop downloads</title><style>{STYLES}</style></head>
<body><main><header><div class="app"><img src="{inline(ROOT/'icon.svg')}" alt="">Custom Codex</div>
<nav><a href="#downloads">Downloads</a><a href="#setup">Getting started</a></nav></header>
<div class="two"><div class="intro"><span class="tag">Desktop preview &nbsp; {VERSION}</span>
<h1>Pick up where Codex paused.</h1>
<p>Set up a project, chat and queue together. Reserve allowance for yourself and resume work when usage returns.</p>
<p>Check progress against your project files, test a separate build and review software updates.</p></div>
<figure><picture><source media="(prefers-color-scheme:light)" srcset="{inline(HERE/'dashboard-light.png')}">
<img alt="Custom Codex dashboard with example checklists, priorities and API choices" src="{inline(HERE/'dashboard.png')}"></picture>
<figcaption>Example dashboard with fictional projects and balances</figcaption></figure></div>
<section aria-label="Downloads" class="grid" id="downloads">{"".join(cards)}</section>
{update_link}
<p class="notice">The full desktop downloads are unsigned. Your computer may restrict them. The downloads include Python, Qt and Codex. Keep the extracted files together.</p>
<details id="setup" open><summary>Getting started</summary><ol>
<li>Launch the app, then sign in using the OpenAI page in your browser or continue with your existing Codex profile.</li>
<li>Use <b>Theme</b> at sign-in or <b>Settings → Appearance</b> for Dark, Light or Follow system. The choice stays on this computer.</li>
<li>Choose <b>Projects → New project</b> to set up a folder, chat draft, checklist and priority. Review folder billing and choose no task, a manual task, automatic resume or continuous development. Automatic work can start immediately if the queue is enabled.</li>
<li>Choose <b>+ New chat</b> on a project, or use the <b>Project</b> picker in Chat. <b>Open in Chat</b> continues a selected conversation. Direct messages work with the queue off.</li>
<li>For background work, select an existing project or add a folder. Choose <b>Continue in queue</b> or <b>New task here</b> and review the instructions.</li>
<li>Choose manual start or <b>Run and auto-resume</b>, then click <b>Queue task</b>. For an active chat, use <b>Queue for later</b> and start it manually after the current turn ends.</li>
<li>Keep the computer awake and the app running. You can enable background launch in Settings.</li></ol></details>
<details open><summary>New in {VERSION} · Prerelease 2</summary>
<p>Select a task status or project progress to see the request, review, check or live output. Use the arrow on a linked chat to see its task.</p>
<p>In Projects, choose <b>Archive tasks</b> to put away completed work. Check the new percentage before confirming. Restore tasks from the archive whenever you need them.</p>
<p>Right-click a project heading in Queue and choose <b>Set batch defaults</b>. Apply a model, effort, speed and worker count to checked tasks and future work in the project. Review each team and budget before starting.</p>
<p>In Queue or the project picker, select one task and choose <b>Split into agents</b>. A paused checklist can use a team for the next unfinished item. Choose 2–8 workers and enter a combined token limit or tick <b>No limit</b>. Your Codex allowance, reserve, daily limits and individual caps still apply. Review the lead’s plan. Readers can share a folder. Overlapping edits take turns.</p>
<p>Right-click a task, block, chat, project or roadmap item for its actions. Use <b>Shift+F10</b> on a focused row. Right-click an empty area of the main window to navigate or open Settings.</p>
<p>Choose <b>Move task to</b> for independent tasks in connected ChatGPT and Codex profiles. The original chat stays accessible under <b>Previous chats</b>.</p>
<p>Reopen a chat at the latest message, search earlier history and guide a supported active turn. Review plans,
questions and activity, or use a separate read-only side conversation. Find updates and local support under Settings.</p>
<p>Projects now includes a roadmap with approval, evidence and verification. Keep jobs within a combined budget
and review assignments before independent workers start. Preview local files, skills and reports beside your work.</p>
</details>
<details><summary>Earlier in 3.0.6 · Speed and linked chats</summary>
<p>Choose <b>Speed</b> beside Model and Effort in Chat, New task, Task settings or the project wizard. Auto can keep a chat’s last speed. Select Standard to turn off faster modes. Fast and Ultrafast appear for supporting profiles and models and can use more allowance.</p>
<figure><img loading="lazy" src="{inline(HERE/'speed.png')}" alt="Speed choices in a sample chat"><figcaption>Speed changes how quickly a reply is generated. Effort changes how much reasoning the model uses.</figcaption></figure>
<p>Opening a linked chat from Projects, the sidebar or Queue now shows the task’s choices. Draft changes stay separate. Use <b>Queue settings</b> to compare or copy the task’s choices.</p>
<p>In <b>Queue → Task settings</b>, use <b>Save for next turn</b> for active work. Existing turns keep their settings. Paid API permissions are unchanged. The credit reader stays at version 3.0.5.</p></details>
<details><summary>Project blocks in 3.0.5</summary>
<p>Group tasks by project in <b>Queue</b>. Click a heading or use Space, Left or Right to fold or expand it. Use <b>Hide output</b> to make room. The <b>Project blocks</b> menu also offers a single <b>Priority list</b>.</p>
<figure><img loading="lazy" src="{inline(HERE/'blocks.png')}" alt="Three projects in one queue with the second block collapsed"><figcaption>Running work, the next task and manual checks stay visible on the block headings.</figcaption></figure>
<p>All projects still share one priority order. Collapsing a block never pauses its tasks. Select <b>Up next</b> or the running count to reveal a task. The queue remembers your view for this account on this computer.</p>
<p>Choose <b>Assign project…</b> to group a task and its chat without changing its folder, permissions or allowance rules. Unassigned tasks stay together in <b>No project</b>.</p>
</details>
<details><summary>Queue and settings in 3.0.4</summary>
<p><b>Queue → New task</b> opens the editor. Close it to keep a draft in this window. Use <b>Max running</b> to choose 1–8 independent tasks. The default is 1. The highest-priority eligible task gets the next free slot. Choose <b>Up next</b> to inspect the task and see why it waits.</p>
<figure><img loading="lazy" src="{inline(HERE/'queue.png')}" alt="Task queue with a running task, upcoming work and one manual check"><figcaption>The editor opens separately so you can see the queue and output together.</figcaption></figure>
<p>Click a task’s <b>Priority</b> to move it ahead or choose <b>Follow folder</b> to use the folder default. Tasks sharing a chat, checklist or overlapping folders take turns. Desktop tool tasks, individual Codex percentage caps and shared API budgets also restrict parallel use. Reducing the maximum lets active work finish.</p>
<p><b>Pause after current tasks</b> stops new starts and lets current turns finish. <b>Needs me</b> collects approvals, manual starts and reviews. Select a paused task and choose <b>More → Lock for manual review</b> to block Auto and Run once. Releasing it leaves it paused.</p>
<p><b>Schedule and limits</b> sets optional quiet hours and shared daily queue limits for Codex tokens, percentage points and estimated API costs. These start off. Quiet hours delay new starts. Daily limits request a stop at the first reported threshold. Usage may be delayed or include other account activity. A turn can exceed a limit. Daily queue limits reset at local midnight. Direct Chat and media are separate.</p>
<figure><img loading="lazy" src="{inline(HERE/'schedule.png')}" alt="Optional overnight schedule and daily queue limits"><figcaption>Example settings with all three optional limits enabled.</figcaption></figure>
</details>
<details><summary>Settings and account</summary>
<p>Choose <b>Settings</b> for appearance, notifications, archived chats and startup. <b>Account → Profile</b> opens the shared profile picker in Sync. Find Custom Codex and installed-program updates together under <b>Settings → Updates</b>.</p>
<figure><img loading="lazy" src="{inline(HERE/'settings.png')}" alt="Settings with one theme picker and startup controls"><figcaption>App preferences and the local data location.</figcaption></figure>
<figure><img loading="lazy" src="{inline(HERE/'account.png')}" alt="Account menu showing a sample account, profile and session controls"><figcaption>Disconnect just this app or sign out of the Codex profile on this computer.</figcaption></figure></details>
<details><summary>Earlier in 3.0.3 · Check progress and update software</summary>
<p>Choose <b>Projects → Verify completion</b> to see open items, check source files or run a trusted local test. Review the selected work before enabling Continuous development. A finished turn can still leave testing, approval or blocked items.</p>
<p><b>Projects → Testing builds</b> prepares, updates and rolls back a local copy. Start with a self-contained program you built in a project subfolder or a preview manifest. Local tests and builds run as your OS user. Only run trusted projects.</p>
<p><b>Updates</b> checks Custom Codex releases. New installations offer <code>viperboothy/Custom-Codex</code> on the stable channel. Automatic checks are off by default. Save drafts before choosing <b>Update and restart</b>. Review the queue after restarting.</p>
<p><b>Installed programs</b> offers one reviewed upgrade at a time through Flatpak, WinGet or Homebrew if present. Your OS handles dependencies and permission prompts.</p></details>
<details><summary>Earlier in 3.0.2 · Task limits, live replies and GitHub updates</summary>
<p>Choose <b>Task limits</b> beside Queue task or in the new project wizard. For a saved task use <b>Queue → Limits</b>. Combine Codex percentage points, Codex tokens and paid API dollars. A zero leaves that limit off. Totals carry across turns and restarts.</p>
<p>Reaching a task limit pauses it for your review, including ongoing checklists. It never triggers paid fallback. Review the cap, save it and choose <b>Run once</b> when ready. Folder rules and your personal reserve still apply.</p>
<figure><img loading="lazy" src="{inline(HERE/'limits.png')}" alt="Task limits showing separate Codex allowance, token and API dollar fields"><figcaption>Example task usage and remaining amounts</figcaption></figure>
<p>A drop from 80% to 75% uses 5 points. Other activity on your account can count during the run. API costs use estimated text prices. A request can exceed a limit before usage is reported.</p>
<p>Choose <b>Queue → Assign project</b> to put the task and its chat in the same project. Links across connected profiles stay local and keep the original working folder, profile and permissions. New chats are linked as soon as Codex creates them.</p>
<p>Use <b>Queue → Open chat</b> to watch replies as they arrive. The draft and older messages stay in place. With local sync enabled the visible conversation checks for new replies from another local window every 1–3 seconds.</p>
<p>Active conversations stay blue in <b>Chat</b>. Click the count beside Chats or choose <b>In progress</b> in the list filter. Use <b>Open in queue</b> on a project to find its tasks.</p>
<p>Click <b>Running</b> to jump to active work. In <b>Queue → Task settings</b>, save the model, priority, allowance, test requirements or new instructions for the next turn. Choose <b>More → Pause after this turn</b> to finish the current turn. <b>Pause now</b> interrupts it.</p>
<p>Use <b>Queue → Open chat</b> to carry over compatible choices. Compare them in <b>Chat → Queue settings</b>. A new message still needs Send. Assigning a saved chat to a project leaves the working folder and billing rule intact.</p>
<p>Review eligible commands outside the sandbox. Choose <b>Allow once</b> or remember that exact command and location for this run or project. Only remember trusted commands. Scripts can change. Use <b>Approvals</b> to revoke permissions, set a timeout or choose <b>Wait for me</b>. Stop all disables remembered commands. Payments and desktop controls keep separate checks.</p>
<p><b>Monitor</b> shows active and waiting time, tasks needing attention, reports, CPU and memory use. The reserve forecast depends on recent allowance readings. Diagnostics omit paths and chat content. Review task reports before sharing them.</p>
<figure><img loading="lazy" src="{inline(HERE/'monitor.png')}" alt="Monitor showing checklist progress, recent work and tasks that need attention"><figcaption>Example live monitor with fictional records</figcaption></figure>
<p>Use <b>Task settings → Checks</b> to require a successful test command in the task folder. <b>Dependencies</b> can wait for other tasks. <b>Unattended</b> enables automatic resume, source checkpoints and reports. Set limits for failures and repairs. Automatic test repairs use included Codex only. A paid turn can exceed an estimated spending limit.</p>
<p>Start with an editable template for a website, desktop app, game or existing repository. Save shared instructions and review builds, tests, documentation and open issues under <b>Project health → Milestones</b>.</p></details>
<details><summary>Website preview, tests and project health</summary>
<p>Select a project and choose <b>Browser preview → Verify all sizes</b>. Inspect the desktop, tablet and phone images. Edit test lets you save a sequence of clicks, text input and keyboard checks. Use sample data only. Compare opens earlier screenshots beside the latest results.</p>
<p>Use <b>Website</b> in Chat for one message. In Queue, task settings or project setup, enable <b>Browser check</b> to require verification after each turn. A failure pauses the task before a checklist item can advance. Choose <b>Fix and retest</b> to request one more attempt. Each paid repair needs approval.</p>
<p>Open <b>Project health</b> for a release checklist, remaining work, report export, the folder budget and local server setup. Preview any local HTML project or connect to your own loopback server. Only approve starting a development server in a trusted folder. Its code runs with your permissions.</p>
<p><b>Checkpoint</b> saves supported source files before work. Review changes and explicitly select files under <b>Project health → Checkpoints</b>. Restoring an added file removes it. Hidden files, large files, common secrets and build outputs are excluded. Keep separate backups.</p>
<p>The last 12 checkpoints and 12 browser checks are local to each profile and folder. They can contain private data. Use <b>Clear history</b> to remove them before forgetting a project.</p></details>
<details><summary>Direct chat</summary>
<p>Choose <b>Assistant</b> for conversation, <b>Development</b> to edit and test, <b>Research</b> for live search and linked sources or <b>Desktop</b> to work with approved apps for one message. <b>Focus</b> expands the conversation.</p>
<p>Drop an image, PDF, Office document or text file into a draft. Review it with <b>Files</b>. Use <b>Memory</b> for personal preferences or notes for one project. <b>Manage</b> lets you rename, group, pin, archive and export a conversation.</p>
<p>New chats can use named projects or folders you added. Review the switch if the project belongs to another profile. On a saved chat, change the picker or right-click to assign or unlink it. Its folder and billing rule stay the same. Click the project name in the header to open the dashboard.</p>
<p>Use <b>No project · General chat</b> for everyday questions. Choose <b>Paid API</b> for one message or <b>Paid API only</b> to stay on the API for this conversation. Press Enter to send and Shift + Enter for a new line.</p>
<p>By default, review each paid send. With <b>Paid API only</b>, you can tick the box to remember approval for this chat. After the first successful reply, each send can charge your key. <b>Ask each time</b> revokes approval. Changing chats or billing settings, Stop all and quitting also reset it. Auto fallback and paid media keep separate approvals.</p>
<p>For project work, choose a folder and review <b>Folder rules</b>. <b>Codex</b> can use your reserve. <b>Auto</b> protects it and offers the API at the folder’s threshold, or at confirmed 0% in general chat. An API-only folder limits Chat to paid turns. Chat never retries automatically.</p>
<p>Send direct messages when queue tasks are idle. You can read conversations already in the queue. Open a separate chat to send a new message. <b>Stop reply</b> interrupts only the current direct reply.</p>
<figure><img loading="lazy" src="{inline(HERE/'chat.png')}" alt="Chat with a list of local conversations, a sample exchange and a draft"><figcaption>An active conversation stays highlighted while you read a different chat</figcaption></figure></details>
<details><summary>Images and voice</summary>
<p>Open <b>Images</b> to generate a PNG or edit a supplied picture. Use <b>Voice</b> to record a message, import audio or hear a reply. Generating, editing and transcribing each require a paid API confirmation and an eligible folder. Transcription fills a draft for review. Reading replies aloud uses local synthetic speech.</p></details>
<details><summary>Optional sync and application updates</summary>
<p>In <b>Sync → Local apps</b>, choose the same Codex profile as your other window. Projects refresh about every 25 seconds. The visible chat updates faster. Use <b>Link folder to Codex</b> for an added folder and <b>Update in Codex</b> to publish a chat rename or assignment after review. You can opt in to sharing future renames and project moves automatically.</p>
<p><b>ChatGPT files</b> opens a ChatGPT export ZIP, conversation JSON file or pasted reply for review. Attach the preview to the open chat or continue in a new chat. Remember the file location if you want to reopen it later. Copy a chat back into ChatGPT or attach a project brief. Online history remains separate.</p>
<p><b>Project brief</b> can save a Markdown summary or update a plain-text file in your project folder. Check the preview and who can see the folder first. External edits need your review before notes and checklist items change.</p>
<p>For <b>Sync → Other computers</b>, choose your own private synced folder and set a separate passphrase. Sync only the chats you want. On your other computer use the same ChatGPT workspace, folder and passphrase. Preview a conversation and choose <b>Continue in Chat</b>. Project files, queue permissions and keys stay on the original computer.</p>
<p><b>Upgrading to 3.0?</b> The full desktop download includes the browser engine. The smaller signed code update needs a compatible installation and cannot install a new runtime. Save drafts and pause active work before replacing an older download.</p>
<p>In 3.0.2, choose <b>Settings → Application updates → GitHub Releases</b>. Paste a public repository URL or enter <code>owner/repository</code>. Choose <b>Stable only</b> or include prereleases. Save the source to remember it. Use <b>Check now</b> to verify the matching signed update ZIP. Automatic notifications and preparing updates while idle are optional. The example below uses a fictional repository.</p>
<figure style="max-width:580px"><img loading="lazy" src="{inline(HERE/'github.png')}" alt="GitHub Releases selected in Application updates"><figcaption>Use a repository that publishes signed Custom Codex updates</figcaption></figure>
<p>Use <b>Settings → Updates → Application updates</b> to select a folder for intact signed update ZIPs. In version 3.0, select <b>Check now → Update safely</b> to prepare a verified queue copy before restarting. Review saved work before enabling the queue. Use <b>Run once</b> to continue a paused task.</p>
<p><b>Queue recovery</b> saves local copies of prompts, events, project settings and links. Restore holds unfinished tasks for review. Back up your source files and Codex conversations separately.</p></details>
<details><summary>Folder allowance and continuous development</summary>
<p><b>Project health → API budget</b> sets optional per-folder daily and monthly limits in USD. They use estimated text costs in this app and reset on UTC boundaries. A turn can run past a limit. Review model prices first. Missing prices pause paid work. These limits also block paid media and Research in this folder. A limit never grants paid permission.</p>
<p>In <b>Queue → Folder allowance</b>, choose <b>Codex only</b>, <b>Paid API at 0%</b>, <b>Paid API at my reserve</b> or <b>Paid API only</b>. The last choice uses the API from the start for all eligible turns in that folder. It waits when paid access is unavailable. You can also change the rule on the Projects dashboard.</p>
<p>For a single task in a folder that permits fallback, tick <b>Use API from the start for this task only</b>. Use <b>Task settings</b> for an existing task. The folder must keep paid permission.</p>
<p>For a checklist, choose <b>Continuous development</b> and review the items and billing rule. With a 20% reserve, <b>Paid API at my reserve</b> switches at 20% or below. <b>Paid API at 0%</b> waits for confirmed exhaustion. Both fallback rules return to Codex above reserve. With a 0% reserve both require confirmed exhaustion. API-only checklists can charge from the first item. Checklists from before 2.5 require review in Task settings to use paid access. Check your budget before authorizing automatic turns.</p></details>
<details><summary>Models and reasoning</summary>
<p>Open <b>Model</b> in Chat or Queue to see choices for your Codex profile. Choose <b>Effort</b> for the selected model. Each queue task remembers its choice. Select a waiting task to change its model above the list.</p>
<p>For paid work, use <b>Manage → Project key → Browse models</b> or enter an API model ID. Access, compatibility and prices can vary. Chat and Queue share the paid model. The Codex picker applies to included turns.</p></details>
<details><summary>Removing projects and chats</summary>
<p><b>Delete project</b> removes the project entry, checklist and exclusive rules. Your files, folders and chats stay on disk. Use <b>Hide</b> for a reversible option.</p>
<p><b>Delete chat</b> permanently removes a Codex conversation and any child chats it spawned. Review the confirmation for linked finished tasks and activity. Finish or remove pending work first.</p></details>
<details><summary>Automatic prepaid credit updates</summary>
<p>Open <b>API Credit → Set</b> or <b>Update</b>, then <b>Set up reader</b>. The private setup page detects your browser. In Firefox choose <b>Install reader</b> and confirm in Violentmonkey. This third-party extension asks for access to all sites. Only install it if you trust it. For Chrome and Edge, copy the extensions address and reader folder path from the guide and use <b>Load unpacked</b>.</p>
<p>Return to the setup page and let it check for the reader. Match the code and connect. Sign in to OpenAI, check the billing organization and select <b>Use this balance</b>. After a reading, choose <b>API Credit → Reader</b>. Temporary checks can read Billing about every 15 minutes and close their own tab. No Admin key is needed. Leave Chrome or Edge running, or make Firefox the default browser. Firefox may briefly come to the front. A sign-in screen, changed organization or interrupted check may leave a tab open and pause further visits.</p>
<p>Prefer to keep the browser closed? Enable <b>Estimate from costs</b> with cost reporting for the same organization and a fresh balance. Estimates show ≈ and can miss top-ups, refunds or expiry. You can toggle temporary checks independently. If checks say <b>pending</b>, your choice is saved. Update an older reader and choose <b>Open sync tab</b> once. Untick the box to cancel.</p></details>
<details><summary>Compatibility and testing</summary>
<p>Windows builds target recent 64-bit Windows. The Windows ARM64 build uses an x64 helper for browser features and requires Windows 11 with x64 emulation for those features. The macOS downloads cover Apple silicon and Intel. Linux x64 requires glibc 2.34 or later and ARM64 requires 2.39 or later. Linux desktop interaction also needs system Python with AT-SPI, GI and D-Bus bindings.</p>
<p>Website rendering was verified on Linux x64. Native Windows, macOS and ARM browser rendering still need hardware tests. Preview requires working Chromium sandbox support.</p>
<p>Linux x64 was tested directly. Windows x64 was exercised through Wine and Linux ARM64 through QEMU. Windows ARM64 and both Mac packages were checked structurally. Native Windows and macOS sign-in and desktop controls still need hardware testing.</p></details>
<details><summary>Privacy and costs</summary><p>Tasks, project preferences and recent activity are stored locally in your OS account. Codex receives the work you submit and any approved desktop content. The app asks before sending a screenshot or interacting with a control.</p>
<p>Every new folder starts on <b>Codex only</b>. Paid fallback needs a folder permission and a project key. Use <b>Manage</b> on the API card to save a key in Windows Credential Manager, macOS Keychain or a Linux Secret Service. <b>Stop all</b> keeps saved keys. Use <b>Forget</b> and save to remove one.</p>
<p>Prepaid credit is for display only. The optional browser reader sends the amount and connection status to the desktop on this computer. You can enter a balance manually if you prefer. Later cost reports can estimate the remaining credit from a manual entry.</p>
<p>Under <b>Allowance</b>, an optional organization Admin key enables monthly cost reporting. The amount left is an estimate based on the lower of your app budget and the reported organization spending limit. Costs may lag. Open <b>OpenAI billing</b> for prepaid credit.</p></details>
<footer><span>Independent desktop client · {VERSION}</span>
<a href="SHA256SUMS.txt">Verify downloads</a>
<a download href="{PREFIX}Source.zip">App source</a>
<a download href="{PREFIX}Qt-sources.zip">Qt, Chromium &amp; library sources</a></footer>
</main></body></html>"""
    (OUTPUT/"index.html").write_text(page, encoding="utf8")


if __name__ == "__main__":
    make_page()
