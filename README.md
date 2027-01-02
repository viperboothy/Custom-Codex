# Custom Codex desktop 4.0.0 · Development preview

Custom Codex is an independent desktop client for local Codex projects. Send direct messages, track your allowance and continue queued work when usage returns. The Windows, macOS and Linux downloads include a native launcher, CPython, Qt and the Codex CLI.

**[4.0.0 is a prerelease for testing](https://github.com/viperboothy/Custom-Codex/releases/tag/v4.0.0-preview.2).** Read the [4.0.0 guide and release notes](RELEASE_NOTES_4.0.0.md) for the new Chat controls, task selection, Settings, project goals, coordinated work, research and previews. Test a fresh extraction in a disposable OS account. A separate extraction under the same OS user can see the existing queue, local history, preferences and credentials.

**Open the review you need.** Click **Status** in Queue or **Progress** in Projects. Review opens the current task’s saved reply and takes you to a decision heading when available. Use the **↗** arrow beside a linked chat to see its task without switching chats. [How each status works](RELEASE_NOTES_4.0.0.md#open-a-status)

**Start a fresh project cycle.** Choose **Projects → Archive tasks…**, select completed tasks, check the new percentage and confirm. With all old tasks archived, new work starts at 0%. Use **Task archive → Archived** to restore completed tasks. Chats, dependencies and file checks stay in place. [Archive and restore](RELEASE_NOTES_4.0.0.md#start-a-new-project-cycle)

**Right-click where you are working.** Right-click a task, project, chat, block heading or roadmap row to see its actions. Use **Shift+F10** on a focused row. A right-click on an empty part of the main window offers page shortcuts and **Go to**. Text fields keep their usual editing menus.

**Set defaults for a project.** In Queue, right-click a project heading and choose **Set batch defaults…**. Choose a model, effort, speed such as **Fast** when supported, and **Single agent** or **2–8 workers**. Tick the current tasks to change. Leave **Use for future tasks in this project** on to remember those choices. Tasks with workers wait for you to review each team and its budget. See [batch defaults and one-task overrides](RELEASE_NOTES_4.0.0.md#set-batch-defaults).

**Split one task into agents.** In **Queue**, select one unfinished project task and choose **Split into agents…**. Or tick one task in the project picker. For a paused or staged checklist the team works on the next unfinished item and keeps your original task on hold. Choose 2–8 workers. Enter a combined token cap or explicitly tick **No limit**, then review **Assignments**. The original task cap, individual limits, reserve and daily limits still apply. Workers start read-only. The lead proposes the plan for your approval and combines the results. See [worker access and concurrency](RELEASE_NOTES_4.0.0.md#split-a-task-into-agents).

**Move a task between ChatGPT and Codex.** Select an independent task and choose **More → Move task to…**. The next turn opens a fresh chat in the destination. See [moving work and finding previous chats](RELEASE_NOTES_4.0.0.md#move-a-task-between-profiles).

**Choose several tasks.** Open **Queue → All tasks → Select tasks**. Tap individual rows or **Select block**. **Queue selected** holds them for later, including after a restart. **Start selected** lets you review the list and request one run for each. **Start block** reviews the whole project, including tasks outside the current filter. From **Projects**, choose **Select queue tasks** to pick a subset, or **Roadmap and goals → Select approved** to add approved work. See [task selection and scheduling](RELEASE_NOTES_4.0.0.md#choose-which-tasks-to-run).

**Check a task in Queue and the whole project in Projects.** A blocked row explains which required check or prerequisite needs attention. A release hold in a project file stays with the project. See [task and project status](RELEASE_NOTES_4.0.0.md#what-blocked-means).

**Keep related chats together.** Tap a project heading to expand its saved chats. To let new tasks see earlier messages in the same conversation, select at least two compatible tasks, open **Start selected** and tick **Use one shared chat**. Each task still has its own result and limits. See [shared chat requirements](RELEASE_NOTES_4.0.0.md#use-one-chat-for-new-tasks).

Open a saved chat and press **Ctrl+B** for more room, **Ctrl+F** to search or **Ctrl+Shift+F** for focus. During work, **Send now** steers a supported active turn. The turn menu beside the timer offers follow-ups, questions, plan steps and activity. Open **Settings** with **Ctrl+,** or **Help & Support** with **F1**. Application and installed-program updates are in **Settings → Updates**.

The new tools store their data on this computer. Sending messages or context through Codex and approved API providers still uses the existing connections and may consume allowance. Review optional account, update, folder and payment settings before testing.

## [Earlier release · Custom Codex 3.0.6](https://github.com/viperboothy/Custom-Codex/releases/tag/v3.0.6)

The following download links and historical screenshots refer to the earlier release. Use the prerelease archives for 4.0.0 testing.

**[Windows x64](https://github.com/viperboothy/Custom-Codex/releases/download/v3.0.6/Custom-Codex-3.0.6-Windows-x64.zip)** is the usual choice for Intel and AMD PCs. If your PC has a Snapdragon or another ARM processor, choose **[Windows ARM64](https://github.com/viperboothy/Custom-Codex/releases/download/v3.0.6/Custom-Codex-3.0.6-Windows-arm64.zip)**.

| Operating system | Intel or AMD (x64) | ARM64 |
| --- | --- | --- |
| Windows | [Windows x64 ZIP](https://github.com/viperboothy/Custom-Codex/releases/download/v3.0.6/Custom-Codex-3.0.6-Windows-x64.zip) | [Windows ARM64 ZIP](https://github.com/viperboothy/Custom-Codex/releases/download/v3.0.6/Custom-Codex-3.0.6-Windows-arm64.zip) |
| macOS | [Intel Mac ZIP](https://github.com/viperboothy/Custom-Codex/releases/download/v3.0.6/Custom-Codex-3.0.6-macOS-x64.zip) | [Apple silicon ZIP](https://github.com/viperboothy/Custom-Codex/releases/download/v3.0.6/Custom-Codex-3.0.6-macOS-arm64.zip) |
| Linux | [Linux x64 archive](https://github.com/viperboothy/Custom-Codex/releases/download/v3.0.6/Custom-Codex-3.0.6-Linux-x64.tar.gz) | [Linux ARM64 archive](https://github.com/viperboothy/Custom-Codex/releases/download/v3.0.6/Custom-Codex-3.0.6-Linux-arm64.tar.gz) |

Extract the entire archive. On Windows, open **Custom Codex.exe**. On macOS, move **Custom Codex.app** to Applications. On Linux, open the **Custom Codex** executable. These preview builds lack operating system code signing. Your computer may warn or restrict opening them.

On 3.0.3 through 3.0.5, choose **Updates → Check now**. Already on 3.0.1? [Download the signed update ZIP](https://github.com/viperboothy/Custom-Codex/releases/download/v3.0.6/Custom-Codex-3.0.6-Update.zip) and follow the [update instructions](#application-updates). On 3.0.2, choose **GitHub Releases** and save `viperboothy/Custom-Codex` as the repository.

[Release notes](https://github.com/viperboothy/Custom-Codex/releases/tag/v3.0.6) · [Checksums](https://github.com/viperboothy/Custom-Codex/releases/download/v3.0.6/SHA256SUMS.txt) · [Third-party source archive](https://github.com/viperboothy/Custom-Codex/releases/download/v3.0.6/Custom-Codex-3.0.6-Qt-sources.zip)

![Example project dashboard with synthetic data](packaging/dashboard.png)


## What changed in 3.0.6

**Choose Speed beside Model and Effort.** Use Chat, Queue → New task, Queue → Task settings or the new project wizard. Auto lets Codex choose and can preserve the previous speed of a resumed chat. Select Standard to turn off a faster mode. Fast and Ultrafast appear when the selected model and signed-in profile support them. Faster replies can use more allowance.

**Linked chats show the task’s settings.** Opening a queued conversation from Projects, the Chat sidebar or Queue now shows the associated model, reasoning effort and speed when the task is identifiable. Draft changes stay in Chat. Use **Queue settings** to compare choices or copy a task’s options to the next message.

**Change a running task on its next turn.** In Queue, select **Task settings → Save for next turn**. Work already under way keeps its current choices. The update leaves paid API settings, reserve and permissions unchanged.

![Speed choices in Chat for a sample project and supported model](packaging/speed.png)

[How speed works](#choose-a-model-reasoning-effort-and-speed) · [Compare Chat and Queue](packaging/linked-chat.png)

## Project blocks in 3.0.5

**Queue → Project blocks** groups tasks by their dashboard project. Click the project heading or press Space to fold it. Left and Right collapse and expand it. The heading still shows running tasks, **Up next** and **Needs me** within the current filter. Choose **Hide output** for more space. **Project blocks → Priority list** switches back to a single list. The view and folded projects are saved on this computer for your account.

**All projects share one priority order.** Collapsing a block or filtering the list has no effect on execution. High goes before Normal and Low among eligible tasks. Equal priorities follow the manual order across projects. For example, if one project has a High and a Low task and another project has a Normal task, they can run High, Normal, Low. **Up next** opens the correct block. Use the running count to cycle through live work.

Use **Assign project…** to move a task and link its chat. This keeps the original working folder, permissions and allowance settings. Tasks without a project appear together in **No project**. Missing and hidden project links show **Project unavailable**. Projects with the same name remain separate.

![Project blocks with one collapsed project, a running task and an owner review](packaging/blocks.png)

## Queue and settings in 3.0.4

**Queue** now uses the full window for tasks and output. Choose **New task** to open the editor. You can also start from a project or a chat’s menu. Closing the editor keeps the draft in this window until you change profiles or quit. Sending the task clears it.

| Control | How it works |
| --- | --- |
| **Max running** | Starts at **1**. Choose up to 8 independent queue tasks. Lowering the number lets current turns finish. |
| **Up next** | Shows the highest-priority eligible task. Select it to see the job and its wait reason. Order can change as resources become available. |
| **In queue** | Running tasks and pending work with Auto or a requested Run once. Select the running count to cycle through live output. |
| **Needs me** | Find approvals, manual starts, paused tasks and review results. A running task waiting for approval appears in both views. |
| **Pause after current tasks** | Stops new starts immediately. Active turns can finish, including the current checklist step. Choose **Enable queue** to start accepting work again. |
| **Schedule and limits** | Set quiet hours and shared daily Codex and API limits. All are off by default. |
| **All tasks** | Browse every task, including completed and locked work. |

[Queue example](packaging/queue.png) · [New task](packaging/new-task.png) · [Quiet hours and daily limits](packaging/schedule.png)

### Queue order and manual checks

The scheduler fills open slots in High, Normal, Low order. Click a task’s **Priority** to override its folder or choose **Follow folder**. Use the arrows for ties. A blocked task keeps its place while eligible work can run. When a worker finishes, the app refreshes allowance and rechecks dependencies and permissions. **Enable auto** on a pending task lets it wait and run automatically. A paused task still needs a manual start.

Turns sharing a chat, a checklist or overlapping working folders wait for one another. Two desktop tool tasks also take turns. A per-task Codex percentage limit needs a separate reading. A shared daily API cap or an account spending limit schedules paid work one turn at a time. Use separate folders only for independent work. A build server, device or database shared by different folders can still cause conflicts.

For a hardware check or an owner decision, pause the task and choose **More → Lock for manual review**. This blocks both Auto and Run once, including paid runs. **Release manual hold** leaves it paused. A locked entry does not send a request, perform the test or grant approval. Use **Approvals** for pending requests. Always check the task name and details.

### A daily queue budget

**Queue → Schedule and limits** uses the computer’s local time. Quiet hours can cross midnight. They delay Auto and Run once while allowing existing turns to finish. Shared usage starts with this version and follows this account’s queue on this computer, including all its projects. Direct Chat and media have separate controls.

Set Codex percentage points, Codex tokens, estimated paid API dollars, or any combination. A zero disables that limit. The app counts each account-window drop once across concurrent tasks. The largest cumulative drop across windows is the percentage estimate. Other sessions can affect it. API estimates use the model prices in **Project health**. Unpriced work or missing readings can hold the affected source for the day.

The first reported daily limit blocks new turns on that source and requests interruption of affected work. A daily limit alone never authorizes paid fallback. Auto work is reconsidered after local midnight. Per-task limits still require review. Readings can arrive late and a turn can exceed a limit. Folder budgets use their own UTC day and month. Restoring a verified queue retains the latest readable daily totals and schedule.

### Settings and Account

Use **Settings** for appearance, notifications, archived chats, login launch and shortcuts. **Account** shows identity, profile and sign-in actions. Its profile link opens the shared **Sync → Local apps** picker. Find both application and installed-program updates in **Settings → Updates**.

## Earlier in 3.0.3

- **Projects → Verify completion** shows what is still open after a task finishes. Read the project’s own checklist, check the files and run an optional test command. Use **Continue selected…** to review the next queue task.
- **Projects → Testing builds** prepares a separate, local version of your software for testing. You can switch to an updated build and roll back to the previous copy.
- The earlier footer shortcut moved to **Settings → Updates** in 4.0.0. Choose **Application updates** to check the signed Custom Codex release, read the notes and choose **Update and restart…** when idle. GitHub is prefilled on new installations. Automatic checks remain optional.
- **Settings → Updates → Installed programs** checks supported software through your OS package manager. Each update needs your approval.

[Project verification](packaging/completion.png) · [Local builds](packaging/builds.png) · [Installed programs](packaging/programs.png)

### Check a project before continuing

**Turn finished** means the reply ended without a plan, checklist or required check to verify completion. After reviewing the reply, choose **More → Mark task complete…**. The row shows **Completed · Marked complete by you**. Use **More → Undo task completion…** to remove your mark. Both actions leave the work, chats and queue scheduling unchanged.

Tasks with tracked steps or checks show their own results. A missing check can show **Awaiting testing**. Select a **Blocked** row to see the reason. When a project has both queue tasks and a checklist file, **Projects** shows the task percentage and counts only completed tasks. **File checks** lists the separate checklist count and open items. **Verify completion** shows the file percentage and any release hold. Hardware acceptance, delivery and release approval still need their own evidence. A project file cannot replay a request or change task dependencies.

1. Select a project or add its folder. The dashboard checks visible tracked project folders for local Markdown or text checklists. It refreshes about every 22 seconds. Use **Refresh** or **Verify completion** after editing a file.
2. Put one checkbox per line in a file such as `PROGRESS.md`, `ROADMAP_2_PROGRESS.md`, `CHECKLIST.md`, `TODO.md` or `TASKS.txt` in the folder root. Progress records take precedence, followed by checklists and task lists. The reader uses the first matching checklist per folder. Fenced examples, links, common private files and unsupported inputs are excluded. The limit is 500 items and 512 KiB per file. **My checklist** stays separate. Open manual items keep their place in the progress display.
3. Open **Verify completion** from Projects or **Queue → More**. The independent file check parses supported Python, JSON and TOML files without running project code. The report distinguishes files checked, possible tests, exclusions and parse errors. It uses the checkpoint file limits. A green result cannot certify behaviour on devices.
4. To run tests, review or enter a command such as `python3 -m unittest discover`, select **Run tests…** and confirm the folder and runner. This runs a trusted local executable with a five-minute timeout, outside the Codex sandbox. Test code can read and change files, access devices or use the network. Do this only in a project you trust. The app reports the exit status locally. An exit code alone does not establish test coverage.
5. Select only work you understand and choose **Continue selected…**. Labels for approvals, testing and blockers are suggestions based on wording. A project hold prevents file imports in this view. Read each item before authorising any work. If **My checklist** already has open items, review that list first. The reader never edits the project’s source checklist itself.
6. Review the working folder, allowance, limits, model and checklist, then submit the queue task. The existing queue switch controls dispatch. Continuous development works one approved item per turn, with the same test, reserve, paid API and permission rules as other queue tasks. Missing confirmation or failed required checks send work back for review.

Example progress file

```md
- [x] Add the export dialog
- [ ] Test filenames with spaces
- [ ] Manual acceptance on a second computer
- [ ] Owner approval before publishing
```

### Prepare and update a local testing build

Use **Projects → Testing builds** or **Queue → More → Prepare testing build…**. The source folder stays untouched. Build the software first. Choose a self-contained executable in its own project subdirectory to copy that directory, or provide `custom-codex-preview.json` in the project root to specify exactly which files to package. The manifest accepts no shell commands. This example describes a local Python project that understands the demo switches.

```json
{
  "format": 1,
  "name": "Example preview",
  "kind": "python-demo",
  "source": "demo",
  "entry": "main.py",
  "files": ["main.py", "view.html"]
}
```

Use `portable` for a native executable and `python-demo` for a Python entry point that implements `--demo --no-auth`. Demo launches use the packaged Python and a separate home directory. Those options require support from the target application. They do not isolate untrusted programs or guarantee simulated hardware. Portable applications can still access their normal settings. Only run software you trust.

**Prepare testing build…** copies up to 12,000 regular files and 3 GiB to the OS user’s Custom Codex data directory under `local-builds`. It excludes links and rejects common private filenames. Check the output for private files yourself. File hashes detect changes between preparation and use. They do not authenticate the publisher. **Run preview…** opens the prepared copy. **Install locally…** or **Update copy…** switches the current version only here. **Roll back…** switches to the previous files, leaving app data as it was. Close a running copy before switching. **Open builds folder** shows the stored versions. Linux also offers a desktop shortcut. Keep the same Custom Codex runtime installed for the shortcut. No repository is published and no external installation is replaced.

### Update another installed program

Open **Updates → Installed programs… → Check for updates**. Select one entry, check its identifier, source and version, then choose **Update selected…**. Save work and close the target app first. The queue waits during installation. Custom Codex rechecks the selection, starts only the chosen package update, then refreshes the list. Dependencies may be installed by the manager. An offline, incomplete or unconfirmed result calls for another check in your OS software centre. This tool does not update the OS, drivers, firmware or a project’s live service.

| Platform | Scope |
| --- | --- |
| Linux and SteamOS | User and system applications from [Flatpak](https://docs.flatpak.org/en/latest/flatpak-command-reference.html). Review the build identifiers when version labels match. No changes to the base system. |
| Windows | Recognised applications listed by [WinGet](https://learn.microsoft.com/en-us/windows/package-manager/winget/upgrade) in the winget source. Truncated or ambiguous rows may require the package manager directly. |
| macOS | Unpinned formulae and casks listed by [Homebrew](https://docs.brew.sh/Manpage) in its local catalogue. Refresh that catalogue in Homebrew first if necessary. |

The manager must already be installed. Package updates are separate from Custom Codex releases, desktop tools and paid API access. Custom Codex never schedules other apps for automatic updates, supplies administrator credentials or automatically agrees to licence terms. Use the official manager directly if it needs additional steps.

## Set task limits and follow live chats in 3.0.2

Version 3.0.2 introduced [updates from GitHub Releases](#application-updates).

### Set a maximum for one task

Choose **Task limits…** beside **Queue task** or on the queue step of **New project**. For an existing task choose **Queue → Limits…** or **Task settings → Task limits…**. You can change limits while a task runs. A change takes effect when you save it. The dialog shows recorded usage and how much remains at the selected maximum.

| Field | What counts |
| --- | --- |
| **Codex allowance** | The estimated drop in account percentage points while this task runs on Codex. A fall from 80% to 75% uses 5 points. The app tracks each window separately and uses the largest cumulative drop. Other work on the same account can count. Pauses and window resets do not erase recorded use. |
| **Codex tokens** | Reported token usage on this task’s Codex turns. Includes input and output, including cached input when counted by Codex. Resuming an existing conversation does not charge the task for previous turns in that conversation. |
| **Paid API · USD** | The estimated total for this task’s paid text requests, using the configured model rates. Supply missing prices in **Project health → API budget**. For incomplete costs, review the task in **Monitor → Report → Confirm cost**. |

Leave fields at **0** for no limit, or combine them. The first limit reached pauses just this task for review, including continuous development. It cannot switch to paid API to get around a Codex limit. The existing personal reserve, folder permissions and account and folder budgets still apply. A task cap never grants paid access. Direct Chat messages and other tasks have separate rules.

**Review limits…** shows the reason for a pause. Increase or clear the reached limit, save, then choose **Run once** when ready. If Codex readings are incomplete, review them in the dialog before continuing. If a reply finished at the same time as an interruption, **Accept completed task** records the result without repeating the turn. A verified checklist item remains complete. Usage carries across turns, retries, restarts and edits. A manual duplicate starts with the same limits and fresh counters.

**Readings can arrive late.** The app checks before starting work and requests an interruption when it observes a limit. A request in progress can go over. Account readings can be rounded and API estimates can omit separate tool charges. The dollar limit cannot enforce a provider billing ceiling. Earlier recorded token and API totals count toward existing tasks. Percentage tracking starts with this version.

[Task limits](packaging/limits.png) · [Queue](packaging/queue.png) · [Live task monitor](packaging/monitor.png)

### Keep a task and chat together

Select a task in **Queue → Assign project…**, choose a project and press **Save assignment**. The task and its chat appear together in Projects, even if the task is already running. For a new task choose **Project** above the folder. If the chat has no ID yet, the app links it as soon as Codex creates it. You can also add the task folder as a tracked project.

A link to another connected profile is local to Custom Codex. **Open in Chat** uses the original profile. The folder, model, checklist, reserve and permissions stay in place. The first launch brings over unambiguous existing queue assignments and preserves deliberate chat assignments and unlinks. To change a link later, use the Project picker in Chat or save the queue assignment again.

**Automatic** follows the chat or the closest unambiguous tracked folder. **No project** removes the queue task from the dashboard. Both choices leave the chat’s last assignment intact. Hidden projects can be restored in Projects.

### Follow replies without reloading

Choose **Queue → Open chat** or select the blue **In progress** row. Chat displays text from the matching running task or direct message as it arrives. Type a correction and choose **Send now** for the active turn, or **Save for next queue turn** if offered. Check delivery before sending again. Use **Stop reply** to interrupt the selected turn or Queue to pause the task.

With **Sync → Local apps** enabled, the visible chat also checks for replies saved by other local Codex windows about once a second during an active turn and every three seconds when idle. Other windows may save replies only at turn boundaries. The reader never requests a new turn. Hiding Chat stops these extra checks. **Reload chat** is still available.

[Live queue conversation](packaging/live-chat.png) · [Chat highlights](packaging/chat.png)

## What changed in 3.0

| To do this | Open |
| --- | --- |
| Find active work | **● Running** in Projects or Queue, the activity view or **Monitor → Live**. The blue highlight stays with the active task while you select other rows. |
| Adjust a task while it runs | **Queue → Task settings**. Review the model, effort, allowance, task priority, tests, desktop tools and dependencies. Use **Save for next turn**. The turn in progress keeps its original settings. |
| Step away safely | **More → Pause after this turn** lets the current turn finish. **Pause now** interrupts it. Check for partial changes. Complete work stays complete. |
| Reuse a command you trust | Review a command and choose **Remember for this run** or **Remember for this project**. Manage or revoke it in **Approvals → Saved commands**. |
| Check memory or CPU | **Monitor → Resources**. Show processes by memory or CPU, or filter to this app and its children. Shared memory can be counted more than once. |
| Compare task and message settings | **Queue → Open chat** shows the task’s choices and protects unsent drafts. **Chat → Queue settings** lets you compare or reapply them. It leaves the draft unsent. |
| Prepare a release | **Project health → Milestones** stores a milestone, shared folder instructions, release notes and your review of builds, tests, documentation and issues. |
| Protect the queue | **Updates → Queue recovery** saves a verified local copy. Use **Update safely** when a signed update is available. |

[Running queue](packaging/queue.png) · [Live task monitor](packaging/monitor.png)

### Running tasks and checks

An explicit task priority overrides the folder priority for that task. Choose **Folder priority** to inherit future changes. Mark prerequisites under **Dependencies**. Each must finish successfully before the dependent task is eligible. Removing a prerequisite requires unlinking it first. Duplicating a task creates a manual copy with a new conversation and desktop tools off. Review its allowance before running.

**Next turn only** adds instructions once. If that turn would be a follow-up to a finished task, it waits for **Run once**. If the folder allowance changes while edits are pending, review them before resuming. A task can wait at the configured reserve even after you choose **Run once**.

Under **Checks**, enter an optional test command such as `python3 -m unittest`. Codex is asked to run it in the task folder. The app requires a matching completed command event and exit code zero after the last reported file change. A chat claim alone cannot pass the check. Browser verification is independent. Reports include files and actions observed through Codex. Changes made through other programs or unreported commands may be absent.

**Unattended development** is opt-in. It enables automatic resume, source checkpoints, reports and **Wait for me**. Set limits for consecutive failures, repairs per item and inactivity alerts. Optional automatic retries for a failed project test use included Codex only. A missing test result needs review. A task limit pauses further automatic work when reached. An in-flight request can exceed it. Folder limits, payment permissions and reserve settings still apply.

**Monitor** shows recent events, active and waiting time, notifications and a personal reserve forecast when there are enough recent usage readings. This is an estimate. Review the task report before exporting it. It can contain project information. The separate diagnostics export contains software versions and counts and omits paths, messages, keys, process names and account details.

### Approvals and permissions

New outside-sandbox commands require review. **Allow once** is the default. A remembered command must match the command text and access request in the same profile, project folder and working directory. A run ends at the turn boundary. A project permission can survive restarts. Code and files invoked by a remembered command can change, so only remember commands you trust. An explicit network-access request, a change outside the workspace, a required human check or a payment cannot reuse a command decision.

Use **Approvals → Folder preferences** or **Task settings → Approvals** to ask every time or use reviewed commands. Select a timeout or **Wait for me**. Expiry, denial and cancellation appear separately in the decision history. Unanswered requests stay blocked. **Stop all** disables saved commands and clears session permissions. It keeps keys saved to your OS wallet. Task settings saved while running apply to the next turn. Task limits and project assignments take effect when saved.

### Projects and Chat

The project wizard offers editable Website, Desktop application, Game and Existing repository templates. Applying a template alone starts no work. Project instructions under **Milestones** are included in future requests from that folder. Keep sensitive data out of them. Release checks are your own sign-off.

Saved chats can also be organised under tracked folders and folders used by queue tasks. A folder from another connected profile can be tracked locally after you confirm the path. Assigning a saved chat changes its grouping. The original working folder, billing rule and profile remain in place.

Chat follows the model, effort and speed for a linked task when it can identify one task in the same profile, folder and conversation. This works from the sidebar, Projects and Queue. If several waiting tasks share a conversation, choose one under **Chat → Queue settings**. Editing a choice in Chat gives that conversation its own draft settings. The queue task keeps its settings.

**Queue → Open chat** also copies the folder allowance choice, browser and checkpoint options when there is no existing draft. **Chat → Queue settings → Copy to next message** lets you compare choices and deliberately apply them to a draft without sending it. A running task keeps control of its conversation until it stops. Desktop access, approvals, dependencies, automatic work and task limits stay separate.

## Open the app

For the previous version, choose the build for your processor on the [3.0.6 release page](https://github.com/viperboothy/Custom-Codex/releases/tag/v3.0.6). Extract the whole archive before launching it. If you already have the complete download folder, open `index.html` inside it for the offline guide.

| Computer | Open | Requirements |
| --- | --- | --- |
| Windows x64 or ARM64 | **Custom Codex.exe** | A recent 64-bit Windows desktop |
| Apple silicon or Intel Mac | **Custom Codex.app** | macOS 13 or later. Move the app to Applications |
| Linux x64 or ARM64 | **Custom Codex** | A graphical Linux desktop with X11 or Wayland. The Qt wheels target glibc 2.34 on x64 and 2.39 on ARM64 |

Keep the Resources folder next to the launcher. These preview builds are unsigned. A device or organization may restrict them. The app needs no separate download of Python, Node, Qt or Codex for the main workflow. Linux desktop control requires additional OS accessibility bindings.

Use **Theme** at sign-in or **Settings → Appearance** for **Dark**, **Light** and **Follow system**. Dark is the initial default. The desktop and preview controls share a saved preference under this OS user. Website colors come from the page itself.

[Light dashboard example](packaging/dashboard-light.png) · [Dark dashboard example](packaging/dashboard.png)

**Use a full desktop archive for the browser.** The optional API credit reader remains at version 3.0.5. If it is already paired, keep it installed. The smaller signed update adds the interface and other tools to compatible installations. It cannot install the rendering engine. Windows ARM64 uses an additional x64 browser helper and requires Windows 11 with x64 emulation for preview. The rest of that client runs natively. Browser verification needs a working Chromium sandbox and the system libraries used by Qt WebEngine.

## Sign in and choose a profile

Use **Sign in with ChatGPT** to finish sign-in in your default browser. A device code option is available if permitted for the account. If Codex is already signed in, check the account and click **Continue**. The login is managed by the [OpenAI Codex app server](https://developers.openai.com/codex/app-server/). Do not type a password, one-time code or key in the task editor.

The client recognizes the current user's standard Codex directory, an explicit `CODEX_HOME` and the separate Linux ChatGPT profile if present. It reads every page of the local project list, including projects with no chats. The dashboard omits folders inferred only from chats. Use **Add folder** to track a project. **Hide** leaves files, chats and tasks intact. Choose **Hidden projects** and **Restore** to show it again. Use **Sync → ChatGPT files** for cloud conversation exports. Each computer keeps its own project folders.

- Matching profiles can appear together. **Account → Profile** opens **Sync → Local apps**. Choose **Use profile** to switch which profile runs work. Switching clears session keys and desktop permissions, then loads only keys remembered for the new profile. Accounts and workspaces use separate queue files.
- **Remember this account** allows login-time resume if Codex still confirms the same user and workspace. To launch at OS login, turn on the background option in **Settings**. Use **Add to application menu** on Linux or Windows. Recreate shortcuts if you move the app.
- **Account → Disconnect this app** closes the local workspace without changing the underlying Codex sign-in. **Sign out of Codex** also affects other clients using the same profile. Use separate OS users for privacy on a shared computer.
- Closing a connected window hides it in the system tray or minimizes it. **Account → Quit Custom Codex** exits. Quitting during work asks to pause all running tasks. The computer must be awake and the app running for automatic resume.

## Start a project

1. Choose **Projects → New project**. Check the active profile at the top. Enter a name, then choose a parent for a new folder or browse to an existing folder. To promote a folder you already added, use **Sync → Local apps → Link folder to Codex**.
2. Choose whether to open Chat. Enter an optional first message and a checklist with one item per line. A chat draft stays unsent until you click Send. A named project is saved even if you never send the draft.
3. Set priority and folder allowance. Choose **No queue task** (the default), **Queue for manual start**, **Run and auto-resume** or **Continuous development**. The last option needs unfinished checklist items. The queue uses a separate project chat with desktop tools off.
4. Review the location, draft, instructions, checklist and billing choice. You can go back or cancel before creation. A paid folder rule needs additional confirmation. Automatic tasks can begin as soon as the enabled queue and allowance permit. A stopped queue stays stopped.

## Chat directly with Codex

![Chat tab with a sample conversation and the queue stopped](packaging/chat.png)

Select **Chat** to start a conversation even when the queue is stopped. For a general question, start a new chat and leave **No project** and the personal scratch folder selected. Choose a named project or an added folder in **Project**. If it belongs to another verified profile, check the switch confirmation before moving your draft. Check **Folder** to see where Codex will work. A project without a root uses your scratch folder unless you select another folder. In **Projects**, select **+ New chat** to start fresh, or **Open in Chat** to continue a selected conversation.

- **Organize chats.** Change the **Project** picker on a saved chat or right-click a chat in the list and choose **Assign project** or **Unlink from project**. Assignments persist in this profile. Use **Sync → Local apps → Update in Codex** to review and publish a saved chat’s name or project change to other local clients. The chat keeps its original folder, files, history and allowance rule. Click the project name in the header to jump to its dashboard entry.
- **Find the linked work.** Queue rows show the linked chat and project when available. Use **Open chat** or **Open project** below the queue. Double-click a task to open its linked chat or, if there is no linked chat, its project. The queue's **Rules** button preselects the task’s exact working folder.

- Type a message and press **Enter** or **Send**. **Shift + Enter** adds a line. Replies stream into the same conversation. **Copy reply** copies the last completed response with its Markdown. **Stop reply** requests interruption of just this turn. Check for partial changes before continuing.
- Use **+ New chat** for a fresh conversation. Search local chat titles, project names and paths on the left. **Older messages** loads another page of history. **Reload chat** checks for newer turns. The list includes local conversations from matching profiles. Opening one from another profile requires a switch. Only user and assistant message text appears here.
- Choose **Allowance** for the conversation. **Codex** is the default unless you have selected **Paid API only** for the folder. Paid messages need a project API key. By default, confirm each chargeable message. A direct message is never retried automatically. If delivery is uncertain, reload the conversation before deciding whether to resend.
- Start independent direct turns while queue workers are idle. During local work, use the active chat for instructions or **More → Ask in side chat** for a separate question. A different client may hold a thread open. Review the draft after that client releases the conversation.
- Choose **Desktop → Configure** before selecting **Desktop tools** for a message. The checkbox resets after sending. Development mode can work with project files and commands while optional desktop controls are off.

### Choose how you want to work

| Mode | What happens |
| --- | --- |
| **Assistant** | Starts general conversations with read-only workspace access. Useful for explanations, writing and planning. |
| **Plan** | Requests read-only project inspection, questions, risks, affected files and tests. Use **More → Review latest plan** to revise it, save a local copy or prepare a separate development draft. |
| **Development** | Starts chats in project folders with access to edit and test in that workspace. The normal approval rules apply. |
| **Research** | Requests [live Codex web search](https://developers.openai.com/codex/config-reference/) and source links with read-only workspace access. Review a link's destination before opening it. Availability depends on the model and workspace. |
| **Desktop** | Uses the apps and permissions selected under **Desktop → Configure** for one turn. The checkbox and the mode change together. |

**Focus** hides the dashboard cards and working-folder controls to give the conversation more space. **Show details** restores them. Read-only mode limits workspace writes. It still allows reading relevant local context. Use a general chat for unrelated questions.

### Attach and review files

Drop a file into the message box, paste a screenshot or use **+ Attach**. Select **Files** to preview the extracted text or image, remove a file or add more. Type a question and send it. The app uses the snapshot you reviewed.

- You can attach eight files, up to 12 MB each, 24 MB combined, and 80,000 text characters in total. Supported inputs include source code, UTF-8 or UTF-16 text, CSV, PDF, DOCX, XLSX, PPTX, PNG, JPEG, WebP, BMP and still GIFs.
- Documents contribute extracted text. Layout, charts, embedded pictures and spreadsheet calculations may be missing. For scans and diagrams, attach a screenshot of the page. Locked PDFs and animated images need a different input.
- Images are re-encoded from their pixels, up to 36 megapixels on input and 3,072 pixels on the longest side when sent. The selected model must accept images. A long reference can use substantial model context and paid tokens.
- Attachments stay in the draft until sent or discarded. Submitted text and images may remain in Codex history. The message list, sync and exports include attachment names. Raw files are excluded. An answer may quote sensitive content.

### Remember personal preferences and project details

Open **Chat → Memory**. Save personal preferences for this account and profile, plus separate notes for a named project or a working folder. The **Memory** button on Projects opens the same notes. Record the build number, decisions or remaining work you want the assistant to know. A dot indicates that saved information will accompany the next Chat turn.

Only the notes you save are added automatically. Clear a field and save to forget it for future turns. Earlier messages can still contain the information. You can opt into sending personal notes or the current project's notes with queued work, including continuous development. Both queue choices start off. These notes live in local settings as plain text. Use the API key manager for credentials.

### Organize and export

Open a saved chat and choose **Manage**, or right-click its title. Rename, assign a collection, pin, archive or restore. Use the picker below Search to open the inbox, pinned items, an individual collection or the archive. Collections, pins and the archive belong to Custom Codex on this profile. Renames stay local unless you share them from Sync. Local archiving leaves the original Codex thread and its queue entries intact.

**Export conversation** collects older pages first, then writes the visible conversation text to Markdown or JSON. Exports are plain text. Store them where only the intended readers have access.

### Images and voice

- **Chat → Images** creates a 1024 × 1024 PNG. Select an attached picture or choose a file for editing. Pick the model and quality, review the request, then save the result, attach it to Chat or use **Edit result**. Save or attach before closing. The [OpenAI Image API](https://developers.openai.com/api/docs/guides/image-generation/) requires access to the selected model.
- **Chat → Voice** records up to two minutes or imports WAV, MP3, M4A, MP4 or WebM up to 12 MB. WAV and MP3 can be previewed. Approve [transcription](https://developers.openai.com/api/docs/guides/speech-to-text/) to add the text to your draft. Check it before sending. You can use a different allowance for the chat message.
- **Read last reply** and **Read new replies aloud** use a local synthetic voice. Windows uses system speech, macOS uses its built-in voice and Linux includes an English Flite voice. Speech skips long code blocks and reads up to 8,000 characters. Playback and recording need a working audio device. Allow microphone access when your operating system asks.

Image generation, image editing and transcription each have their own **paid API** confirmation even if the Chat picker shows Codex. The app requires an API project key, paid access for the current folder and a passing budget check. General chat permits a single approved request unless you set an explicit rule on its scratch folder. No paid request retries automatically. A submitted operation can still cost money if you close the dialog or stop waiting. Local playback uses no API credit.

## Sync with ChatGPT and Codex

Choose **Sync** on the main toolbar from any tab. The [Codex app server](https://developers.openai.com/codex/app-server/) provides local project and thread access. [ChatGPT desktop local projects](https://learn.chatgpt.com/docs/projects) and cloud ChatGPT history have different scopes.

| Where | What you can share |
| --- | --- |
| **Local apps** | Clients using the same Codex profile see the same named projects, folders and saved conversations. An open chat checks for saved replies every 1–3 seconds. Projects refresh about every 25 seconds. **Sync now** checks the open chat even with quick checks off. Routine project discovery continues every three minutes. |
| **ChatGPT files** | Open an official [ChatGPT export](https://help.openai.com/en/articles/7260999-exporting-your-chatgpt-history-and-data) as a ZIP or conversations JSON file, open a Custom Codex JSON export or paste a reply. Search the conversation list, review the visible branch, then choose **Continue in new chat**. The latest 80,000 characters of the preview can accompany the first message as reference. Pick a project before sending if desired. **Copy open chat** prepares text to paste into ChatGPT. These manual transfers leave the original online history unchanged. |
| **Project brief** | Save a Markdown summary of the folder names, project status, checklist, queue titles and progress, and chat titles. Project notes and the current project chat are optional. Attach the file in ChatGPT or share it with a local editor. **Review edits** previews a diff before replacing the checklist and any included project notes. |
| **Other computers** | Select conversations individually for encrypted sharing using your own synced folder. Instructions follow below. |

**Choose the right profile.** If you see both ChatGPT and Codex CLI, select the one your other window uses. Separate profiles can have different histories for the same account. Switching changes which queue can run and clears temporary permissions. Work on a thread in one window at a time. The open chat checks for new replies once the other window finishes. A project and its files remain in their existing location.

**Reopen an export.** After opening a ZIP or JSON file, choose **Remember file** to store its location in this profile. Custom Codex rereads the file when you next open **ChatGPT files**. Replace it with a newer export and choose **Refresh file** to see new conversations. **Forget file** removes the saved location and leaves the original file intact.

**Link a folder or publish changes.** Select an added folder in **Local apps** and choose **Link folder to Codex** to create its named project and include eligible idle conversations. Use **Update in Codex** to review a local rename, assignment or unlink for the open chat. To share new edits automatically, turn on **Automatically share future chat renames and project moves with Codex**. Earlier local labels, pins and collections stay local. Busy chats and conflicting edits need review. The working folder and billing rule stay unchanged.

**Continue the same conversation.** Choose **Attach to current chat** in ChatGPT files to add the preview as reference material to the draft already open in Chat. Review or remove it under **Files** before sending. This preserves the current local thread, folder and your typed message.

**Keep a live brief.** Review the plain-text preview before choosing **Link live brief**. This creates **CUSTOM_CODEX.md** in the primary folder. Anyone with access through Git, a shared drive or another app could read it. Updates run on successful local scans in the active profile and exclude conversation transcripts. An outside edit pauses updates. Review the changed file before applying it. You can keep the link and back up the edited file alongside it, or apply the changes and leave that file unlinked. Unlinking leaves the file on disk. Stop all pauses live briefs for this session. **Resume briefs** restores updates.

Only reviewed notes and checklist items are imported from a brief. Changed notes lose their previous queue permission. A revised checklist needs review before continuous development can continue. No transfer imports credentials, spending approvals, desktop access, tasks or automatic execution. Direct chat and queue settings remain local. Check any text, including notes and titles, for personal information before sharing.

### Continue a conversation on another computer

1. Set up a private folder already shared between your computers by your own sync provider. Choose **Sync → Other computers → Open encrypted sync** and select the folder. On first use, set a separate passphrase of at least 12 characters. Keep it privately. The app cannot recover a lost passphrase.
2. Select **Sync this chat** for each conversation you want to share. Its title and message text are encrypted with a passphrase-derived key using Argon2id and a PyNaCl SecretBox. New completed replies in each selected Chat are synced while unlocked. **Pause chat** pauses one conversation. **Lock**, **Stop all**, account changes and quitting end the session.
3. Wait for your provider to finish transferring the folder. On the other computer, use the same ChatGPT account and workspace, choose your local copy of the folder and unlock it with the same passphrase. Press **Refresh**, review the preview and choose **Continue in Chat**. This opens a new General chat. Only your next explicit Send sends anything to a model. Long histories supply a recent excerpt of up to 80,000 characters.
4. After replying, use **Sync this chat** on the second computer to share the continuation. Two computers can branch from the same revision. Both branches remain available. Sync retains encrypted revisions and accepts up to 4 MB per revision. **Forget folder** clears the local link. Removing a chat or forgetting the folder keeps encrypted copies on other devices and in your provider's storage.

The selected text can include private information. The app excludes account logins, API keys from the key manager, separate saved notes, project files, raw attachments, permissions and queue settings. It does not synchronize the ChatGPT cloud conversation list. Local Codex history on each computer follows its usual storage rules.

### Which allowance does a message use?

| Chat → Allowance | What happens when you send |
| --- | --- |
| **Codex** | Uses included allowance, including your personal reserve. No paid fallback. |
| **Auto** | Protects your reserve. General chat offers the API at confirmed 0%. A project follows its folder rule. Choose Codex to use the reserve yourself. |
| **Paid API** | Asks to use the API for one message, even when Codex is available. Returns to Codex afterwards. |
| **Paid API only** | Stays on the API for this chat. You can remember approval after the first successful paid reply. A key or budget problem leaves the message unsent. |

**General conversation** — Choose **+ New chat → No project · General chat**. Pick **Paid API** or **Paid API only**, type your message, then choose **Review API…**. This uses your private scratch folder without turning on paid work for any project or queue task. **Auto** and **Paid API only** last until you change the selection, switch chats or reload. A previously saved explicit rule for the scratch folder still applies.

**Project conversation** — Choose the project folder. **Chat → Folder rules** controls the same folder permission as Projects and Queue. The default is **Codex only**. A paid rule can make existing and future tasks in that folder eligible. The folder setting **Paid API only** restricts Chat to the API, including when you reopen the conversation. Change **Folder rules** to use Codex there again. Choose the project key and paid model under **API → Manage → Project key**.

**Optional approval for this chat.** With **Paid API only**, check **Don’t ask again for Paid API only in this chat** on the first payment prompt. After a successful reply, **Send · Paid API** can charge your key on each send. Choose **Ask each time** to turn it off. Changing chats, profiles, allowance or billing settings, receiving new turns from another window, using Stop all or quitting clears permission. One-off paid messages, Auto fallback, images, transcription and desktop actions keep their own approvals.

Check the folder, model and message, then choose **Send with paid API**. If the window was in the background, use **Review request**. **Keep draft**, closing the confirmation or waiting 110 seconds leaves the message unsent. Reported costs can lag. One turn may send prior context and include several tool calls, so the cost can exceed a displayed balance or budget. The app rechecks eligibility before the prompt and requests fresh reporting after paid work. It never automatically resubmits a partial reply to the API.

## Choose a model, reasoning effort and speed

In **Chat** or the **Queue** task editor, open **Model** to see the visible text models reported by the [signed-in Codex profile](https://developers.openai.com/codex/app-server/). Choose a model to see its supported **Effort** levels. A higher level can use more time and allowance. Leaving the automatic option selected lets Codex use its normal settings. Use **Refresh** if the list changes.

Use **Speed** beside **Effort** in Chat, New task, Task settings or the project wizard. Speed controls how quickly the model generates a reply. Effort controls how much reasoning it uses. Availability depends on the selected model and profile.

| Speed | What happens |
| --- | --- |
| Auto | Leaves the choice to Codex. New chats use the profile setting. A resumed chat can remember its previous speed. |
| Standard | Requests normal speed even if your profile uses a faster setting. |
| Fast or Ultrafast | Shown only when supported by the selected model and profile. These choices can use more [Codex allowance](https://learn.chatgpt.com/docs/agent-configuration/speed). |

Choosing a speed while the model is automatic selects the model shown in the menu and leaves reasoning effort on Auto. Selecting **Auto** for speed removes the override. To turn off a faster speed in an existing chat, choose **Standard**. Speed changes leave the profile configuration and paid API settings untouched.

A queued task keeps its choices through a restart. Use **Queue → Task settings → Save for next turn** to change a running task. The turn in progress keeps its current choices. Chat shows the running speed when Codex confirms it. If the model or selected speed is unavailable, or Codex does not confirm the choice, the app stops before sending the prompt. Refresh the list and choose an available option.

For paid Chat and Queue turns, open **API → Manage → Project key → Browse models…**. This optional [model list request](https://developers.openai.com/api/reference/resources/models/methods/list) uses the project key. Search the returned model IDs, choose **Use model**, then **Save**. The picker filters out common non-text models. You can still enter an ID by hand. A listing does not establish Codex compatibility, permission to run a model or available credit. API rates vary by model. Changing this selection affects future permitted API turns.

## Delete a chat or project

- **Chat → Delete chat…** permanently deletes the selected [Codex conversation and any child chats it spawned](https://developers.openai.com/codex/app-server/). You can also select a chat under **Projects** and click **Delete chat…** beside the list. The confirmation names the conversation and its folder. It explains when finished or failed tasks still linked to the chat and their local activity will be removed. Its unsent direct draft is cleared. Files, other independent chats and project rules remain. Older activity from previously removed queue tasks may remain.
- **Projects → Delete project…** removes the project entry from the active Codex profile. A folder added only in Custom Codex is removed from local tracking. The local checklist and the project's exclusive priority and paid rules are removed. Shared folder rules remain. **All files, folders and chats stay on disk.** Find remaining conversations in Chat. Use **Hide** if you want to restore the project later.
- Both actions require confirmation with **Cancel** as the default. Finish or remove linked pending work in Queue first. Switch to the matching profile before deleting. Refresh after a change or an uncertain result. No deletion is retried automatically.

## Manage projects and work

Search project names, folders or chat titles. Filter by remaining work, issues to review or paid permissions. Add a folder to track it without starting a job. The table shows the most recent known activity and the source of tracked progress. **Full details** lists all recorded evidence. A finished turn is only a chat status.

- **Checklist** lets you enter one task per line, tick off work, or import Markdown task boxes from a file you select. It reads the boxes into a draft and leaves the file untouched. Saving a checklist alone never starts a job.
- **Continuous development** is optional. Choose **New task here** or **Continue in queue**, enable **Run and auto-resume** and **Continuous development**, and select **Folder allowance**. Review the items, billing rule and model before confirming. Add shared constraints in the prompt. Each turn handles one item in the same chat. The app checks the completion report for this turn’s confirmation and relies on that report for verification. Missing confirmation pauses for **Review**. If you edit the list, remove the outdated task and queue the revised checklist. Imported files are unchanged.
- **Fallback for checklists** follows the exact folder's rule while the task remains within its own limits. With a 20% reserve and **Paid API at my reserve**, a checklist switches to the API as soon as the lowest confirmed window reaches 20% or less. With **Paid API at 0%**, it pauses at 20% until Codex confirms exhaustion or recovers above the reserve. Both fallback rules return to Codex on the next turn once all windows are above the reserve. At a 0% reserve both choices require confirmed exhaustion. **Paid API only** uses the API from the first item. Paid checklist turns can charge automatically. Review your budget first.
- **Upgrading from 2.5** also changes the threshold for existing checklists set to **Follow folder rule**. Choose **Paid API at 0%** for a folder if you want to keep waiting for exhaustion.
- **Checklists from before 2.5** keep their original included-only approval. Open **Queue → Task settings…** and choose **Follow folder rule** or **Paid API only** to change one. A previous checklist in a folder switched to API only waits for this review.
- The first available count comes from your checklist, a task plan, the latest reply's explicit checkboxes, queue tasks or Codex goals. A project without recorded work has no invented percentage. The details panel also shows unfinished requests for review. An archived chat is read-only. Enable archived chats in Settings and restore them in Codex to continue.
- Click the **Priority** column to select High, Normal or Low. Each open slot takes the highest-priority eligible task. Up and down arrows change order within one priority. A priority change does not interrupt the current turn.
- Click **Paid API** to change a project's routing. Review the affected paths before allowing paid work. **Folder rules** can change a subset. Each policy is for an exact folder in one profile, including current and future tasks there. Shared folders share a rule. Additional folders start on Codex only.
- Select **Continue in queue** or **New task here**. Review the prompt, then click **Queue task** or press Ctrl + Enter. With **Run and auto-resume** enabled the job may start immediately. Turn it off to wait for **Run once**. The **Start** column shows **Manual** or **Auto** for each queued task.
- For a chat still running elsewhere, choose **Queue for later**. Its continuation is manual. After the original turn ends, select **Refresh**, then **Open in queue**. Select **Enable queue** if needed and press **Run once**. Enabling the queue alone never starts a manual task. The app checks the original turn again before resuming. If another turn has taken its place, review the latest work and queue a fresh continuation.
- **Open in Codex** means the original client still holds the chat after the turn ended. Let its work finish, then close the chat in the original client. Give it time to release the chat, refresh and select **Run once** again. Custom Codex sends no prompt while the chat is held. It waits for your click before trying again.
- An unfinished chat can appear as interrupted in a different client. Custom Codex waits for an end time in that case. If the original client crashed and the turn remains open, check it there before starting more work. A previous turn or a folder change may require review. Discovering a project never starts a task.
- **Queue** shows the selected task's output. **Activity** searches the last 750 local events, including removed tasks. **Stop all** requests interruption, disables dispatch, revokes desktop access and clears session-only API keys. Remembered keys stay available and the queue stays stopped. Enable the queue when ready. Paused tasks need a separate run. Check partial work before resuming a task marked **Review**.

## Check a website

Choose a project and open **Browser preview**. Select a size or choose **Verify all sizes** to load desktop (1440 × 900), tablet (768 × 1024) and phone (390 × 844) in fresh, private browser sessions. The preview is scaled to fit the window. Verification uses the full viewport for each image. **Save view** exports the current scaled view. **Compare** shows any two saved checks side by side and can save an individual full-size image.

- The default looks for `index.html` or `index.htm`, then `index.html` under `dist`, `build`, `out` and `public`. Choose another project HTML file with **Open page**. Build a site first if it relies on a build tool. Live reload watches local assets used by the page.
- Static preview serves supported assets through a private browser scheme. It excludes hidden files, many configuration files, links and junctions. It allows up to 1,000 watched paths, 24 MiB per asset and 128 MiB of reads per check. Remote requests, embedded frames, downloads and submissions are restricted. Some web APIs, remote fonts and external scripts will be unavailable. External destinations are never followed for link checking.
- **Project health → Local server** connects to a site you run on `http://127.0.0.1` on a selected port. For a trusted project with Node.js and its dependencies already installed, review the exact command to start Vite, Next.js or Create React App. The app runs no package installation. Starting a server runs the project's code with your user permissions and can change files or access the network. Only preview a server and content you trust. Preview limits the browser to the selected origin, blocks WebSockets and does not crawl other routes. Use **Reload** after edits. Closing the preview stops a server started there. Separately launched servers stay running.
- On server-backed tasks, choose the same port under **Page**. Keep the server running for the duration of the task. The queue never starts server commands by itself. Check which app is listening before resuming a task later.
- Checks flag blank content, missing local assets and section targets, script errors, horizontal overflow and failed test actions. They also look for missing labels or alternative text, keyboard ordering issues and low contrast on measurable solid backgrounds. Accessibility notes are advisory. These are desktop browser viewports without real-device emulation. Test important flows on actual devices and with assistive technology before release.

### Save a repeatable test

Use **Edit test** in preview or Project health. Pick an action, enter a CSS selector that matches one element, and click **Add step**. For example, choose **Click** with `#menu-toggle`, then **Visible** with `#menu`. For a keyboard test try **Focus**, **Press Tab**, **Has focus**. Other actions cover text entry, matching text, expanded or checked state, absence and Enter. Press **Update** to change a selected step. Save an empty list to remove the test.

Up to 15 actions run in order at each size. Use short, fictional values only. Avoid passwords, keys and private data. A website can react to local interactions. Screenshots show the initial view before actions. The browser checks the page again after the last successful step.

### Require verification before completing work

In **Chat → Website**, select **Verify website on next send** or **Checkpoint before next send** for one project message. Use Development or Desktop mode. In **Queue**, **Task settings** or **New project**, enable **Browser check** and choose **Page** to select the start page. Choose **Checkpoint** separately. These options start off. When enabled on a task, they apply to each turn, including continuous development.

With verification enabled, the model can request a diagnostic summary for the approved start page. This tool does not grant desktop control. It sends no screenshot, raw console log, test field data or page body to the model. Diagnostics can include local file and section names. The model still has the normal project access of the selected mode. A separate local check runs after a successful turn, even if the model says it finished. Browser failures or an unavailable check stop the item in **Review**. A saved test changed mid-turn also requires review. Notes alone do not fail the item.

Choose **Fix and retest** on a failed queue task to request one repair in the same conversation. Each paid repair asks for approval. A declined approval uses no repair attempt. Up to three dispatched repairs are allowed per item. Successful verified checklist work can advance to the next approved item. For a manual check, Project health can prepare a repair draft in Chat. Review the prompt and billing selection before sending.

### Project health and recovery

Open **Project health → Overview** for the last verified result, notes, remaining checklist, queue status, stop reasons and a release checklist. Recheck after editing the site or changing a running server. A saved pass describes only the page and time checked. **Export report** saves local text. Read task titles and project details before sharing it.

Use **Checkpoints → Save now** for a manual snapshot. **Compare files** shows added, edited and deleted source files. Tick only the changes to undo and review the confirmation. **Select changes** leaves new files unticked. Explicitly restoring an added file removes it. The app saves a recovery point first, checks for changes since review and attempts to roll back a partial restore. Close other editors and stop other writers first.

Keep separate full backups. Checkpoints support up to 1,200 files, 8 MiB per file, 64 MiB total, and skip hidden paths, linked files, common secrets, dependencies and many generated folders. Filters cannot recognize every sensitive file. Keep private material out of previewed or checkpointed projects.

The latest 12 captures and 12 source checkpoints per local account, profile and folder live in the app state under `accounts/project-tools`. They are local, unencrypted copies that may contain private information. Saved test steps, browser reports, source files and images stay outside the project. A before image requires a page that can already load. **Clear history** deletes the local checkpoints and browser captures for that folder. It preserves saved tests, project files, queue records, API estimates and chats. Clear history and remove test steps before forgetting a project if you want those copies removed.

## Set a folder's API budget

Use **Projects → Project health → API budget**. Set a daily or monthly USD limit, or leave either at zero to disable it. Folders shared by multiple projects in the same profile share that budget. Folder allowance still controls whether paid work is permitted. The account budget and personal Codex reserve remain separate.

- Custom Codex checks the local estimate before a paid text turn in Chat, Queue or continuous development, including paid fallback. A turn already started can exceed a limit. Included Codex work remains eligible under the selected folder rule.
- Folder estimates start with version 2.9. Task estimates start with 3.0. They use reported input, cached input and output tokens. Review the prices per million tokens for the selected model. Initial standard prices are supplied for [GPT-5.4 mini](https://developers.openai.com/api/docs/models/gpt-5.4-mini) and [GPT-5.4](https://developers.openai.com/api/docs/models/gpt-5.4). Set your own rates for other models. Changing a price affects future turns.
- UTC dates determine daily and monthly totals. The app retains 93 days with entries. Unpriced or interrupted work can block additional paid turns for the affected budget period. Review the provider bill, enter the entire day's total for this folder and confirm. Increasing or removing a limit can let eligible queued work resume.
- This is a local stop before another turn. It cannot enforce a provider spending ceiling or reconcile other clients, account adjustments, different pricing tiers and separate tool fees. With a folder limit active, paid image requests, transcription and Research are blocked in that folder. API Credit and organization reports are separate displays.

## Allowance and paid routing

The meter uses the lowest reported Codex window. **Details** lists individual percentages and reset times. Set **Reserve** to keep a percentage of each window for personal use. The queue and Chat Auto apply this threshold before starting a turn. Reporting and interruption can lag, so an exact remaining balance cannot be guaranteed.

Automatic fallback waits during an outage, an ambiguous zero or a Codex spending restriction. Explicit API-only work requires the verified account and paid access, and can run without an included-usage reading. It polls again after reset and requires Codex to confirm that ordinary included use is available above the threshold. When interrupted at the reserve, the client waits for a terminal turn event. A turn completed during that race is never intentionally repeated. A lost stream, a changed chat or a crash during work goes to Review. Repeated limit errors back off and eventually require review.

Choose **Queue → Folder allowance** or click the project's **Paid API** column. Check the affected paths before confirming. The folder rule applies to that exact path in the selected profile.

| Folder allowance | Queue and Chat Auto behavior |
| --- | --- |
| Codex only | Default. Wait for included use above the reserve |
| Paid API at 0% | Switch after confirmed included exhaustion |
| Paid API at my reserve | Queue tasks, continuous development and Chat Auto can switch at or below your reserve |
| Paid API only | Use paid access for all eligible turns, even when Codex is available. Never use included allowance |

**For just one task** in a folder that permits fallback, tick **Use API from the start for this task only**. For an existing task choose **Queue → Task settings… → Paid API only**. This overrides the timing for that task. The folder must still allow paid work. If permission is revoked or paid access is unavailable, this task waits without using Codex. Paid turns use the model saved under API access. Individual overrides are unnecessary when the entire folder is set to **Paid API only**.

### Save a project key

1. On the API card select **Manage → Project key**. Enter your OpenAI project API key in the masked field. Keys from a previous session-only release need to be entered once.
2. **Test key** sends an optional [read-only model lookup](https://developers.openai.com/api/reference/resources/models/methods/retrieve/). It sends no project text and starts no generation. A restricted key may lack model read permission. A successful lookup does not establish prepaid credit or permission to run a task.
3. Leave **Remember project key on this device** checked and choose **Save**. Look for **Key saved** or **Saved securely**. Clear the checkbox for a session-only key. Saving a key does not change folder permissions. Previously authorized jobs in an enabled queue can use the key when their rules allow.

The app uses Windows Credential Manager, macOS Keychain or a Linux desktop Secret Service such as KDE Wallet or GNOME Keyring. The store may ask you to unlock it. The app never falls back to writing keys to its queue file. Linux requires an available Secret Service and compatible system libraries. The Linux builds include a fallback copy of libsecret.

Remembered keys are scoped to your OS user, verified Codex account and workspace, and the selected local profile. After **Stop all** or quitting, they remain in the OS credential store. **Stop all** still stops dispatch and revokes desktop access. The read-only cost monitor can continue for a remembered reporting key. A profile change, disconnect or quit drops active credentials from the workspace. Remembered values return only for the matching profile. Use separate OS accounts for separate users.

- To replace a key, enter the new value and save. To remove a saved key, tick **Forget** beside it and save. This also disconnects it from the app. To keep it for the current session only, clear **Remember** and save.
- If your keyring is locked, unlock it and select **Manage → Retry**. If an entry is missing, **Forget saved keys** clears the selection once the credential store confirms removal. Removing a local copy leaves the original OpenAI key valid.
- The optional environment variables `CUSTOM_CODEX_API_KEY` and `OPENAI_ADMIN_KEY` supply session keys. Remembered keys take precedence. Paid turns use Codex's [ephemeral credential store](https://developers.openai.com/codex/config-reference/). Never include a key in task text, logs or screenshots.

### Check the API allowance

On the API card open **Manage → Allowance**. For automatic monthly reporting, enter an organization Admin API key from the same organization as your project key and select **Save**. Only use an Admin key on a trusted device. It has broad permissions. **Remember Admin key on this device** is off by default. The app uses it only to read [organization costs](https://developers.openai.com/api/reference/python/resources/admin/subresources/organization/subresources/usage/methods/costs) and the [organization spending limit](https://developers.openai.com/api/reference/resources/admin/subresources/organization/subresources/spend_limit/methods/retrieve).

**API LEFT** shows the estimated USD and percentage remaining in the current UTC month. The lower of the reported organization limit and your optional app budget applies. For example, with a $50 organization limit, a $25 app budget and $6.25 spent, the card shows $18.75 and 75% left. If only costs are available, **API SPENT** shows month-to-date spending. Enter an app budget for a remaining amount. An unavailable report never implies a full balance.

The app checks on connection, after paid turns and as the report expires. **Refresh** requests an update. A positive app budget holds new paid starts until costs are current. A zero app budget removes that local restriction. An enforced organization limit also holds paid starts. If a refresh cannot verify a previously reported organization cap, paid starts wait for a successful refresh. The app makes no changes to OpenAI's limits. Reported costs can lag and include work from other projects. A local budget cannot stop an active request.

**OpenAI billing ↗** opens the [prepaid billing overview](https://platform.openai.com/settings/organization/billing/overview) in your browser. A project key alone cannot read organization costs. Monthly budget, [prepaid credit](https://help.openai.com/en/articles/8264644-setting-up-and-managing-prepaid-api-billing), token rate limits and individual project or API-key limits are separate. The estimate does not include all of those restrictions.

### Read prepaid API credit from Billing

**API CREDIT** shows the dated USD figure from the [OpenAI Billing overview](https://platform.openai.com/settings/organization/billing/overview). This optional connection needs a browser signed in to the organization that pays for your API usage. It works without a project key or Admin key. **API LEFT** is the separate monthly allowance estimate. Credit is informational and cannot enable, block or pay for a task.

1. In **API CREDIT**, choose **Set** or **Update**, then **Set up reader ↗**. The private setup page selects instructions for your browser. Keep the link private and complete setup in 15 minutes. If a reader is already installed, go straight to the matching code.
2. In **Firefox**, choose **Install reader** and confirm in Violentmonkey. If needed, the page links to [Violentmonkey on Mozilla](https://addons.mozilla.org/en-US/firefox/addon/violentmonkey/). This third-party extension requests access to all websites. Install it only if you trust it. Allow the local connection to `127.0.0.1` if prompted. If you see code, expand **Seeing code or a download instead?** to copy the reader into the script manager. In **Chrome or Edge**, use **Copy extensions address**, open it in a new tab and enable **Developer mode**. Choose **Copy reader folder path**, then [Load unpacked](https://developer.chrome.com/docs/extensions/get-started/tutorial/hello-world) and paste the path into the folder picker. Select the whole **Custom Codex Credit** folder and leave it in place.
3. Return to setup. It checks for the reader automatically after installation. Use **Check again** if needed. When **Reader installed** appears, check that the code matches Custom Codex and choose **Connect and open Billing**. Sign in directly at OpenAI if asked. If sign-in takes you elsewhere, choose **Open sync tab** in the desktop dialog.
4. Verify the organization and choose **Use this balance**. The reader checks the displayed English credit label and a single USD amount. It waits while a payment input, menu or dialog is open. Once the first amount arrives, you can close the sync tab.

#### Updates with Billing closed

Open **API Credit → Reader**. The two options are independent and start off. Switching cost estimates on or off always leaves the temporary-tab choice available on a paired reader. They apply only to this paired account and profile. The desktop app needs to be running. Closing its main window normally leaves it in the tray.

- **Estimate from costs with the browser closed** uses the [organization Costs API](https://developers.openai.com/api/reference/resources/admin/subresources/organization/subresources/usage/methods/costs/). Enable it only if cost reporting and Billing are for the same organization. Get one fresh balance with a current cost report. Later reports deduct the change in reported spending from that starting balance. Look for **≈** on the card. The dialog also shows the last actual reading and its date. No browser is needed for estimates. Reports can lag and a delayed charge can be counted twice. A top-up, credit expiry or refund may be missed. Check Billing for a new starting amount after these changes, when a new UTC month begins, or when a session-only reporting key is reloaded.
- **Check Billing in a temporary tab every 15 minutes** reads the displayed amount without keeping a tab open. No Admin key is required. Stay signed in to the approved organization in the paired browser. Chrome and Edge need to be running. Their extension checks for a local request about once a minute and uses an inactive tab. For Firefox, set the paired browser as your default. An automatic check can launch it or bring it to the front. The reader closes its own untouched tab following a successful check. Choosing **Keep open** or interacting with that tab can pause checks. A sign-in screen, changed layout, hidden sidebar, changed organization or missing reader may leave a tab open. Correct the problem, then choose **Retry check**.
- **Temporary checks pending** means the app saved your choice and is waiting for a compatible reader. Untick to cancel. If your reader is current, choose **Open sync tab** once. If you have an older reader, choose **Update Firefox reader** and confirm in Violentmonkey. The window-close grant lets the reader close the temporary check. In Chrome or Edge, choose **Extension folder** to update the local copy, then reload the extension in the browser's extensions page. Approve the alarms permission if requested. Choose **Open sync tab** once for a reading with the new reader. No need to re-enter API keys.
- **With both options off**, the original sync tab refreshes while open and idle about every 15 minutes. **Refresh** or **Check now** can request an earlier check. Paid turns refresh cost reporting. Temporary visits stay on their own schedule. Sleeping computers, browser throttling and billing delays can all delay a reading. **LAST CREDIT** shows a dated reading without recent confirmation.

**Pause reader** in the sync tab stops that tab and pauses temporary checks. **Disconnect** removes the pairing and its options, keeping the dated amount until you clear it. Replacing or removing an API key clears both the balance and the pairing. **Stop all** leaves read-only credit updates connected. Quitting the app closes its listener. Pairing another profile in the same browser replaces the previous connection. To uninstall, disconnect first and remove the extension or script.

The reader sends a numeric amount, status signals and short-lived check identifiers to this computer. The organization label is compared inside the browser. Identical labels cannot be distinguished and the app cannot verify an organization against the key. The desktop stores its local pairing value separately from API keys. The reader never transfers OpenAI login cookies, passwords, payment details or page contents to the app. It relies on the rendered page, so a change to Billing can interrupt readings.

### Manual credit entry

To use a manual balance, disconnect the browser first. Choose **API CREDIT → Set** or **Update**, then **OpenAI billing**. Copy the USD balance from the correct organization and choose **Save balance**. The app saves the amount and date for this profile. **Clear** removes them.

If a current cost report is available when you save, the card can show an estimate marked **≈** after a later report. It subtracts the change in organization spending since the saved report. A delayed charge may be counted twice. Credits, top-ups, expiry and refunds can also change the balance independently. The card falls back to the dated saved figure when reports expire, spending decreases or a new UTC month begins. A session-only reporting key needs a new baseline after restarting. Update from Billing to reconcile. Credit is informational and has no effect on the queue or paid permissions.

## Desktop tools

Choose **Configure** on the Desktop card, enable the permissions you need, find running apps and select the target. Check **Desktop tools** on the task as well. The control list and screenshot sharing are separate. Inspection can require approval every time. Each click, text insertion and screenshot requires explicit approval. The client rechecks the target after approval and clears cached controls after an action. Requests expire after 110 seconds. Your selected image, control names and task data can be sent to Codex. Review exactly what you share.

- Linux uses AT-SPI and the screenshot portal. Install system Python with PyGObject, D-Bus, the AT-SPI typelib and a compatible desktop portal. The app uses the system's Python for this helper.
- Windows uses UI Automation on a selected window. If the window title changes, select it again. Windows and macOS append text in supported plain text fields.
- macOS uses System Events and an interactive screenshot picker. Accessibility, Automation and Screen Recording permissions may be needed in System Settings.

Some applications expose few or no accessible controls. The desktop helper cannot grant Codex blanket OS access. Development and Desktop modes use a workspace-write sandbox with separate command and file approvals. Desktop access is off after exit or a profile switch.

## Application updates

For a first installation or a runtime change, use the matching full download. For a signed app update, open **Settings → Updates → Application updates**. New installations offer `viperboothy/Custom-Codex` on the stable channel. A saved source takes precedence. From 3.0.2, select that repository manually the first time. If you have 3.0.1 or earlier, use a compatible signed local ZIP or a full download.

- **Local folder** accepts a folder containing intact signed update ZIPs. Use **Browse…**, choose the folder and click **Check now**.
- **GitHub Releases** accepts a public repository as `owner/repository` or its HTTPS GitHub URL. Choose **Stable only** or **Stable + prereleases**. **Check now** finds the highest newer numbered release among the latest 100, downloads the small update ZIP and verifies it. Read **Release notes…** when available. Choose **Save settings** to remember the source for this installation.
- **Automatic checks** are off by default. If selected, the app checks after launch and every two hours. On GitHub, the first checkbox enables notifications. The additional checkbox allows the app to prepare a verified update while idle. Changing the update source switches automatic checks off. No GitHub login, project uploads or API key are needed. GitHub receives ordinary public release requests for the repository you choose.

[GitHub update settings](packaging/github.png)

Save drafts before restarting. **Update and restart…** verifies a queue backup, installs the signed update when idle and reopens the app. If a version is already prepared, use **Restart to update…**.

**Update safely…** can wait for the current turn to finish or pause it with confirmation. Review optional project checkpoints, select **Prepare update**, save unsent drafts and restart. The app verifies the queue and holds automatic dispatch for review on the next launch. Check other automatic work before enabling the queue. Paused tasks require **Run once**.

**For the publisher** create a public GitHub Release with a numeric tag such as `v3.0.6`. Attach the matching signed `Custom-Codex-3.0.6-Update.zip` from the release folder. Each release needs its own higher three-part version. Use GitHub’s prerelease flag for preview builds and leave drafts unpublished. Do not rename a ZIP from an older build. Only the matching signed ZIP is installed. The app checks its size, GitHub’s SHA-256 digest when provided, the publisher signature, runtime compatibility and signed version. A missing or invalid package stops the update. Keep the private signing key off GitHub. This build does not publish a release or select a public repository for you.

**Queue recovery** stores up to three rotating pre-run copies and eight other verified copies per account, plus a pending update copy. Copies can include prompts, project settings, instructions, task links and activity. They stay in the local account data directory and are not encrypted. A restore saves the current queue first. Interrupted or restored tasks require review. Project files and Codex conversations must be backed up separately. A verified recovery copy can be offered after sign-in if the current queue is damaged.

Use **Account → Quit Custom Codex** and reopen the app to activate the update. The included verification key checks the Ed25519 signature and every file on each launch. **Use original version** returns to the full version you installed and disables automatic updates. The release ZIPs are application-level updates. The platform downloads remain unsigned by OS vendors. Runtime and launcher changes require another full download.

## Local state

The queue, local checklists, queued instructions, replies, events and dated credit readings are saved as plain text under the current OS user. Codex manages the local thread history for direct messages. Unsent text stays in memory by default. **Settings → Chat** can save text drafts locally in plain text. Attachments, side replies and held live follow-ups are session-only. Local state also includes roadmap records, reports, skill copies, approved notes, bookmarks, unread markers, timers, alert and update history. Direct messages are excluded from queue Activity. The personal scratch folder is under the app's state directory. A profile choice and a derived account identifier are stored separately. These files are outside the extracted app. The same OS user may have access to multiple Codex profiles and local files. Use your operating system's access controls to separate people.

| Platform | Data location |
| --- | --- |
| Windows | `%LOCALAPPDATA%\Custom Codex` |
| macOS | `~/Library/Application Support/Custom Codex` |
| Linux | `$XDG_STATE_HOME/custom-codex` or `~/.local/state/custom-codex` |

For a full runtime upgrade, quit the previous build, extract the new one and recreate any shortcuts that point to the old location. Before uninstalling, forget saved keys in each profile. Then turn off background launch, remove any shortcuts and delete the extracted application. Only remove your state directory if you also wish to discard your queue and local history.

## Build and verify

Edit the highlights in `release_notes.json` and the full versioned Markdown guide, then run `python3 -B packaging/release.py --notes-only` to refresh the packaged plain-text notes. This command only updates the local help file.

For a local 4.0.0 test archive on Linux, run `python3 -B packaging/local_preview.py linux-x64` using Python 3.12 or newer with the packaging dependencies available. Omit the target for all six archives. The script checks the known 3.0.6 runtime digests in `dist`, assembles the current application payload, validates every archive and writes checksums in a new `output/4.0.0-preview` directory. Choose `--name` with a fresh directory name for a repeat build. This offline path reuses native launchers, so Windows executable properties can still show 3.0.6. Recompile native resources from the locked inputs before preparing a distribution. The public packaging procedure below is separate.

The source checkout uses Python 3.12, PySide6 Essentials and Addons 6.10.3, pypdf, miniaudio, PyNaCl, cffi and pycparser. Versions and hashes are in the runtime lock file. Linux speech in the unbundled checkout requires libflite1. Run `python3 -B app.py` with a compatible Codex CLI installed to develop against the live interface. The desktop downloads use pinned binaries. Project listing, starting a thread in a named project and deferred turn summaries use app-server experimental capabilities, so a different CLI version may change their availability.

The release builder runs on Linux with Python 3.12, Zig 0.14.1 and dpkg-deb. Set `ZIG` to a compiler path or put zig on PATH. An optional `CC_BUILD_CACHE` overrides the download and staging cache. The pinned runtime hashes, actual launcher sources, logos and example screenshots are included. The release builder deliberately copies only the allowlisted source files. It does not bundle local project files, settings, account state or test fixtures.

```sh
python3 -B packaging/dependencies.py
python3 -B packaging/notices.py
python3 -B packaging/compile.py
python3 -B packaging/stage.py
python3 -B packaging/release.py
python3 -B packaging/verify.py --compare
```

To produce an optional signed code update, run **packaging/sign_update.py** with the packaged Python before the release builder writes the download page. It requires the original publisher's private Ed25519 key, stored separately in the publisher's OS profile. Keep the key private and back it up separately. A new independent publisher can generate a separate key with the script's **--init** option in a checkout without an existing update_key.py. Changing keys requires a new full distribution.

The release folder contains a static download page, platform archives, source, corresponding Qt, Chromium, GCC and libsecret sources and SHA-256 checksums. Keep the files together when distributing. The page uses relative links, embedded sample images and no external requests. Local packaging never publishes files. Only the optional code update ZIP uses the in-app signature.

### Tests

Offline checks run with `python3 -B -m unittest test_workspace test_inventory test_allowance test_credit_link test_models test_deletion`. Node 22 or later enables the additional browser adapter test. It uses a synthetic page, the shipped reader and a disposable loopback listener. The Qt tests use disposable settings. The Linux desktop test enters text only in a test window. Run GUI tests in a temporary desktop with its own runtime directory to avoid changing the user's accessibility session. The transport integration uses a local Responses fixture, throwaway profiles and simulated allowance changes. It does not make paid inference requests.

```sh
XDG_RUNTIME_DIR="$(mktemp -d)" CC_TEST_QT=1 CC_TEST_AUDIO=1 CC_TEST_PC=1 CC_TEST_CLIENT=1 CC_TEST_BROWSER=1 QT_QPA_PLATFORM=xcb NO_AT_BRIDGE=0 GDK_BACKEND=x11 dbus-run-session -- xvfb-run -a -s "-screen 0 1280x800x24" python3 -B -m unittest discover -v
```

The 4.0.0 development checks run on Linux x64 with isolated local Codex responders and a virtual display. Earlier Wine, QEMU and other release checks apply to their original builds only. Test native Windows, macOS, Linux ARM64, physical Steam Deck scaling, actual sign-in and OS integrations separately before release.
