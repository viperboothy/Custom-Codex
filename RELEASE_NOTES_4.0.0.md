# Custom Codex 4.0.0 · Development preview

January 2027 · Prerelease 2 · Changes since 3.0.6

Open a saved chat, follow a live reply, and send a correction without starting another task. Review a plan, make a project goal and track what still needs approval or testing. This guide covers the changes in the local preview.

**Before you try it** — Extract the whole archive into a fresh directory in a disposable OS account. Use a sample project. Keep your installed copy and its data intact. Two folders under one OS user can share settings, queued work, local history and account credentials. Check **Settings → About** for the application version. The full preview archives are unsigned. Use a full download to test this version. The stable update channel stays on 3.0.6.

**What stays local** — Boards, skill copies, drafts, reports, notifications and previews use this computer. Nothing in Help & Support uploads reports. The app still sends the messages and context you choose through the existing Codex and approved API connections. A side question, compaction, a follow-up or a team can consume additional allowance. Existing optional update checks, local sync, billing, browser and project permissions retain their own controls. Keep sensitive data out of shared exports.

## Open a status

Click the **Status** cell in Queue or the **Progress** cell in Projects. With the cell focused, **Enter** and **Space** also work. Selecting multiple tasks keeps the cells in selection mode.

- **Review** opens that task’s saved reply for the current run and highlights a decision heading when it finds one. Scroll up for earlier context. When the reply is unavailable, the window shows the available outcome, checks and open steps. It never substitutes a different task’s answer.
- A pending question or approval opens the matching request. A running task opens its output. A team awaiting review opens the team or roadmap. Checks and failed prerequisites have separate links when available. Opening a status grants no permission and starts no task.
- In Projects, a file hold leads to the matching folder checks. If several tasks need review, choose one by name. You can also click the status in Monitor or use the **↗** arrow on a linked chat. Press the right arrow key on a linked chat to open its task without switching conversations.

## Start a new project cycle

1. Select the project and choose **Archive tasks…**. With older work already archived, choose **Task archive** and select **Completed**. You can also right-click a completed task or project block in Queue.
2. Choose the completed tasks to put away. Search by title or folder and use **Select visible** to select matches. Filtering clears hidden selections. Check the percentage, then choose **Archive selected**.
3. The project now counts only current tasks. With none remaining it reads **0%**. Add four new tasks and finish one for **25%**. Project file checks, goals and manual checklists keep their own evidence.
4. To bring work back, choose **Task archive → Archived**, select the tasks and choose **Restore selected**. The Queue view menu also has **Archived tasks…**, even if the project is now hidden or gone. Restored tasks stay completed and count toward progress again.

Archiving keeps tasks, available results, usage, prerequisite links and chats on this computer. It does not free disk space or erase activity. Running, paused, unconfirmed and review tasks stay visible. For an eligible **Turn finished** reply, review the work first. If it is complete, choose **Queue → More → Mark task complete…**. Switch to the task’s profile to archive or restore it.

## Right-click shortcuts

Right-click a row or focus it and press **Shift+F10**. Choosing an action uses the same permissions and confirmation steps as the corresponding button. Right-click an empty part of the main window to find page actions, **Go to**, **Refresh** and **Settings**.

- **Queue** offers task controls, **Split into agents…**, **Move task to…**, settings, output and **More**. Right-click a project heading to expand, collapse, select or review the whole block. **Start block…** opens a review. Checkboxes change only when you choose a selection action. Bulk actions apply to the checked tasks.
- **Projects** offers the project queue, roadmap, new work, checks, builds and project tools. **Delete project…** still requires review. **Hide** keeps the project available in Hidden projects.
- **Chat** offers actions for conversations, drafts, project groups and individual messages. Right-clicking an unopened draft or a chat from another profile gives you a choice before opening it.
- **Activity** keeps text selection and adds search and navigation to its menu. **Settings** offers category shortcuts. Right-click items in a roadmap, the team activity list, notifications, approvals, reports and other dialogs for their available actions. Text editors retain their usual editing menus.

## Split a task into agents

1. In **Queue → All tasks**, select one unfinished task and choose **Split into agents…** below the list. With **Select tasks** on, tick exactly one task. From **Projects → Select queue tasks** or **Start block**, tick one row and use the same button. Pause scheduled work first.
2. Choose 2–8 **Workers** and set **Concurrent**. Under **Combined Codex tokens**, enter a total or tick **No limit**. The total covers one planning turn, a turn per worker and one combined report. A fresh task’s original token cap remains the upper bound. Actual usage arrives after turns and can exceed estimates.
3. Open **Assignments**. Give each worker a distinct job, for example checking keyboard navigation and reviewing tests. Workers start read-only. Tick **Allow edits** individually and describe the change each editor should make.
4. Create the team. By default the app selects the new lead for a manual start. Enable the queue and choose **Run once** on the lead when ready. With the queue enabled you can instead tick **Start the lead now and continue automatically after my review** before creating the team.
5. Choose **Review team… → Manage work…** on a team row or open **Projects → Roadmap and goals**. Read the lead’s plan and approve or revise the assignments. In manual mode, request the worker turns and then the combined report separately. In automatic mode, eligible workers and the report follow the approved plan.

**Changing a team limit**

**No limit** removes the optional combined cap and its automatic per-role shares. It is off by default. It gives no extra Codex allowance. Daily limits, reserve, individual caps, concurrency, approvals and usage tracking still apply. A team can use more tokens than a single task. If the original task has a token cap, or an older split has no record of its original cap, the option is unavailable.

For an existing team, open **Projects → Roadmap and goals**, select the item, open **Activity** and choose **Team limit…** when the team is idle. You can raise a cap, select **No limit** on an eligible team, or clear it and enter a new total above the usage already recorded. A restored cap includes previous usage. Resolve missing usage first. Manual holds and smaller role limits are preserved.

**What happens to the original task**

- A new, independent request becomes a team. The combined report keeps the original task ID.
- For paused or staged work that already has a chat or prior turns, the team gets the request and its additional instructions. Previous messages stay in the original conversation. Include essential context in the assignments. For a checklist, only the next unfinished item goes to the team. The team cannot advance the checklist.
- The existing task stays on hold throughout. Review the combined report in **Activity** and choose **Accept work…**, or choose **Close batch** in Activity to stop using the team. The original task keeps its earlier state, history, limits and Auto setting. Start it manually when ready. It checks the work before continuing. Closing a batch does not undo file changes.
- A partial task with a lifetime token cap stays under that cap as a single task. Existing dependencies, pending approvals, shared chats, automatic checks and manual locks still apply. The dialog explains any hold.

For parallel work, set **Queue → Max running** to at least two. Both the team and queue limits apply. Read-only workers on the same team can inspect one folder together. If a worker can change files, overlapping folders take turns. Choose separate project folders for parallel edits. Teams use included Codex allowance with individual approvals, desktop access off and no paid fallback. They can use more tokens and take longer than one agent on small or sequential tasks.

## Move a task between profiles

Connect both local profiles to the same account. In **Queue**, select an independent task and choose **More → Move task to…**. Check the destination profile and project. Moving preserves the working folder, request, usage and task history. Unfinished work becomes paused. Completed work stays finished. Review the settings before starting another turn.

The original conversation remains available under **More → Previous chats**. A new turn uses a fresh conversation. Include any essential context from the old chat in your instructions. Desktop access, paid fallback and automatic starts are off after a move. Running turns, shared conversations, dependencies, checklists, roadmap batches and pending repairs must stay together. Choose **Assign project…** to change only where a task appears.

## Choose which tasks to run

To build up a list, turn off **Run and auto-resume** when saving each new manual task. Then use any of these entry points.

| Where | How to choose |
| --- | --- |
| **Queue → All tasks → Select tasks** | Tap rows, tick a project with **Select block** or choose **Select all** for eligible tasks in the expanded, filtered list. Changing views keeps the same checked tasks while they remain visible and eligible. Folding a block removes its ticks. **Clear** resets the choices. **Done selecting** exits. |
| **Queue → Project blocks → Start block** | Open the whole project, even when folded. Eligible tasks start out ticked. Review tasks marked **Outside filter** and untick anything to leave out. The heading itself still folds the block. |
| **Projects → Select queue tasks** | Select a project with several tasks. Tick the jobs you want, or highlight one and choose **Open in queue**. A project with only one job keeps that shortcut. These choices leave checklist completion alone. |
| **Projects → Roadmap and goals → Select approved** | Choose from approved items in the current search, milestone and filter. Review each scope and select one working folder and model. An optional cap applies separately to each item and splits equally across its steps. Each item keeps its prerequisites and checkpoints. Use the single-item **Queue** action to configure a team or Auto. |

**Queue selected** saves work for a manual start, even if you close the app or enable a paused queue. Find it in **In queue** or **Needs me**. **Start selected** opens a review where you can adjust the list. Confirm **Start** to request one run per checked task. You can go straight to **Start selected**. A paused queue must be enabled separately. Enabling it can release other previously scheduled work.

The scheduler uses global priority, queue order within a priority, **Max running**, dependencies and folder conflicts. Shared folders take turns. Quiet hours, reserve, daily and task limits, permissions and approval prompts still apply. Existing Auto preferences resume after the first start. Check paid API settings in the review before confirming. The picker grants no new paid access. Roadmap selections use Codex only, with Auto and desktop tools off.

Running, completed and already scheduled tasks are skipped. Other profiles, locked items and tasks needing individual review, repairs or approval stay out of group starts. If an included task changes during review, reopen the selection and check it again. The app saves the reviewed set together.

With the queue table focused, **Ctrl+click** adds or removes a row, **Shift+click** selects a range and **Ctrl+A** selects eligible rows in view. In selection mode use **Space** to toggle a task and **Esc** to leave. On a project heading, **Ctrl+Enter** reviews the block or selects it in selection mode. On macOS use Command in place of Ctrl.

## Set batch defaults

1. In **Queue**, right-click a project heading, even a collapsed one, and choose **Set batch defaults…**. You can also right-click in **Projects** or open the same controls from **New task**, a task selection, **Schedule and limits** or **Roadmap and goals**.
2. Choose a model, reasoning effort, speed and agent count. Available speeds depend on the model. **Fast** and **Ultrafast** can use more allowance. **Single agent** keeps the usual start settings. **2–8 workers** adds a separate lead and holds each eligible task for review, even with automatic start on.
3. Check the current tasks to update. The list calls out tasks outside the filter and explains skips. Leave **Use for future tasks in this project** on for new work in the same profile. Clear the task selection to change future work only. Untick the future option to change current tasks only. **Reset defaults** followed by **Save defaults** clears the future preference and leaves existing tasks alone.
4. Use **Review team** on a task or **Review teams** in a selection. Confirm assignments, the budget and any edit access separately for each team. Cancelling stops the remaining reviews. A lead's plan needs approval before workers start. **Max running**, spending limits and folder rules still apply.

**One-task changes.** Use the agent picker in **New task** or **Task settings**. **More → Use one agent for this task** releases the review hold and leaves the task waiting for manual start. A task already started, a shared chat, paid-only work and a team already created keep their settings. Checklists, existing conversations and tasks with dependencies or automatic checks need individual review before any split.

**Roadmap work.** Approved items keep their reviewed steps. A team uses one worker per independent step, with 2–8 steps. A matching worker count preselects the team option. Review the assignments and budget before creating it. For several approved items choose **Review teams…** to go through them in order, or explicitly queue the steps without teams.

## What Blocked means

**Queue** uses each task’s own evidence. Select a row for details. A failed required test or browser check shows **Blocked** and names the check. A missing or failed prerequisite can block the task that needs it. Waiting for a running task, an allowance reset or an open slot is ordinary waiting. Paused jobs stay paused.

**Awaiting testing** means a required result is missing or could not be verified. **Partially completed** shows unfinished plan or checklist steps. **Completed** shows when the recorded steps or checks passed, or when you explicitly confirm a finished reply.

For **Turn finished**, read the reply and use **More → Mark task complete…** if it meets your request. You can undo this mark from the same menu. When a project has both queue tasks and a checklist file, **Projects** shows the task percentage on its row and progress bar. **File checks** shows how many checks remain open. Choose **Verify completion** for the file percentage. Open manual checklists keep their own progress bar. Your mark applies only to that task and run. It cannot approve a release or override a required check.

**Projects** keeps the overall checklist and release status. Open a project to see the file and available explanation, even while another task runs. For example, a pending hardware check can hold a release while a documentation task in the same folder is complete.

## Find an existing project chat

The chat list groups two or more ordinary conversations from the same project and profile. Tap the heading to expand or collapse it. With the heading focused, use Space or Enter to toggle, Right to expand and Left to collapse. Headings show unread and active counts. The current session remembers which groups you opened.

Messages, drafts and task links stay in their original chats. Pinned conversations and drafts remain individually accessible. Search and filters show individual results. Opening an individual chat reveals it in its group. Collapsing the heading keeps the conversation open.

## Use one chat for new tasks

1. In **Queue → All tasks → Select tasks**, choose at least two new manual tasks and open **Start selected**. When starts are paused, use **Review selected…**. You can also open **Start block** or **Projects → Select queue tasks**.
2. Review the order and tick **Use one shared chat**. This is off by default. Changing the selection clears the tick. Each later task can see earlier messages in this new chat. Only share history that belongs together.
3. Choose **Start** to request one run each, or **Queue selected** in the review to save the group for later. The quick **Queue selected** action outside the review preserves the current chat choices. A paused queue stays paused.

Use the same visible project, profile, working folder, model, effort and speed with the **Codex only** folder rule. Finish outside prerequisites first. Tasks with previous runs, existing chats, desktop or browser tools, roadmap assignments or continuous checklists keep separate conversations. The review explains an unavailable choice.

Shared tasks run in the reviewed order. Each keeps its own approvals, controls, usage limits, checks and result. A pause or failed check can hold the next task. A changed conversation or folder stops automatic continuation. Use **Queue → More → Leave shared chat…** on an unsent task to pause that task and the remaining unsent tasks for separate manual starts. Earlier messages stay linked. Restoring a queue copy cannot rewind messages already sent. If chat links have changed, choose a newer recovery copy.

## Get more room in Chat

| To do this | Use |
| --- | --- |
| Hide or reopen the conversation list | **Chats** or **Ctrl+B**. Drag the divider to resize the list. Both choices persist. |
| Hide secondary panels and restore them | **Focus** or **Ctrl+Shift+F**. **F11** switches full screen. |
| Reduce spacing in the whole app | **Settings → Appearance → Compact mode** |
| Search the open conversation | **Ctrl+F**, then choose a speaker. Use **Enter** and **Shift+Enter** or the arrows. **Esc** closes search. |
| Search project context | Type **@** at a word boundary or press **Ctrl+Space**. Choose a result to review it. |
| Search Settings or open help | **Ctrl+,** for Settings and **F1** for Help & Support |

On macOS, use Command for the Ctrl shortcuts. Some labels shorten when space is tight. Look in **More** for secondary actions, including the project link and media tools. Opening an output temporarily replaces the chat list. Close the pane to restore the previous layout.

### Find your place

- Reopening a saved chat goes to the latest reply when history arrives. While reading at the bottom, the view follows new text and stays there through resizing and theme changes. Scroll up to hold your place. The floating **Latest** or **New messages** button returns to the end.
- **Older messages** loads an earlier page. **Search older** adds a page to the current search. Search includes rendered code, counts all loaded matches and highlights a window around the current match in very long chats.
- **Settings → Chat** offers hidden, relative and exact timestamps. Older records can lack times. A turn time can stand in for missing message timing. Hover over a timer for available start, finish, active and waiting time. A hidden or minimised window catches up from elapsed time when restored.
- Chat rows distinguish drafts, unread replies, active work, approvals, questions, waits and completed replies. First discovery establishes a baseline. Newly completed replies remain unread until seen at the bottom.
- **Save unsent text drafts on this computer** is off by default. Enable it under **Settings → Chat** to recover plain text for a saved chat or an unsent new chat in its project and folder. Drafts save after a short delay. The latest keystrokes can be lost during an abrupt exit. Files and images must be attached again. Turning this preference off removes saved drafts.
- **More → Discard draft** removes the current draft. **Tools → Undo last action** or **Chat → More** can restore a discarded draft, an archive change, a chat assignment, a reorder or a removed pending task if the underlying state still matches. Undo remembers up to ten recent actions during the session. Restored tasks stay paused. Permanent deletion still needs confirmation and cannot be undone.

## Guide a task while it runs

Open a local running task with **Queue → Open chat** or select its active conversation. The prompt and Stop control stay available. The menu beside the timer changes its name with the turn, for example **Questions**, **Follow-up**, **Held draft** or **Turn**. The same actions are under **More**.

| Situation | Action and effect |
| --- | --- |
| Correct an active task | Enter text and choose **Send now**. Delivery targets that exact thread and turn. Wait for the acknowledgement. Paid steering requires confirmation. An acknowledgement confirms receipt, without guaranteeing the change has been applied. |
| Wait for an included direct reply to finish | **Send after this reply** saves one editable follow-up. **Edit or cancel follow-up** changes it. Successful completion, unchanged chat, available included allowance and the reserve are checked before dispatch. Prior attachments, desktop access and paid consent are never reused for this follow-up. |
| Add instructions to an eligible queued task | **Save for next queue turn** updates the pending instructions. Queue scheduling, limits and manual holds still apply. After a final checklist step, use **Run once** on the paused task to send the new instructions without replaying completed work. |
| Paid, restricted or unavailable delivery | Use **Hold draft for review** where offered. **Restore held follow-up** returns it to the prompt. Held text is scoped to this chat and session. Restore it to the composer before quitting if you want to use saved text drafts. A turn owned by a different client cannot be steered here. |
| Delivery is uncertain or the turn changes | Check the latest conversation before resending. A rejected or uncertain live send keeps the draft. Stop and a failed follow-up cannot trigger a silent retry or paid switch. |
| Codex asks a question | Select **Questions** in Chat or on the dashboard. Review the server's choices, any recommendation and a free-text option where offered. **Answer later** leaves the request pending. Unrelated eligible jobs can continue when a slot is available. |

**Plan, activity and context** shows steps supplied by Codex, the observed command, edit and test timeline and available context usage. Expand the plan or change the detail level. Completed steps measure the current turn. Project verification is tracked separately. Test counts come from recognisable output. Missing events and unsupported formats can leave details unavailable.

The context indicator uses reported token counts and the model's window. It is an estimate, separate from account allowance. A high reading warns that space is low. Review compaction events here. **Compact conversation** is available for eligible idle chats with included Codex. It consumes allowance and can omit details. Save important decisions before compacting.

**Ask in side chat** starts a separate, ephemeral, read-only request with tools disabled. Review the selection, optionally include earlier side replies, then ask. Monitor its own usage and stop it separately. It requires an eligible signed-in Codex profile with included allowance. Copy a finding into the main draft explicitly and review before sending. The side window keeps its history for this session only.

## Plan, reuse context and hand over

1. Choose **Plan** in Chat. Ask Codex to inspect the project and outline changes, risks, decisions and tests. Plan requires a read-only workspace, disables browser checks and project checkpoints and refuses unconfirmed access settings.
2. Open **More → Review latest plan** or right-click a reply and choose **Review as plan**. Edit or **Save locally**. **Prepare development draft** changes the mode and fills the composer. Only a separate **Send** starts implementation.
3. For a fresh thread, choose **More → Continue in a new chat**. The handover draws from loaded messages and linked work. Check the goals, decisions, restrictions, files, results and outstanding tasks, especially if earlier pages were omitted. **Prepare new chat** attaches the reviewed text to an unsent Assistant draft. The old conversation stays accessible.

Right-click a message or selection to copy it, quote it in a reply, bookmark it, read it aloud or export text. The same menu can prepare a Queue draft, a proposed roadmap entry, a memory, a research finding or an output preview. Use **More → Bookmarks** to revisit or remove saved passages. Keep private text out of bookmarks and shared notes.

- A file reference such as `src/main.py:42` or a Markdown path with `#L42` opens a checked, read-only project viewer. Copy the path, confirm **Show folder** or attach the reviewed snapshot. Large supported files show an excerpt. Paths outside the selected folder, links, designated private names and unsupported files are refused.
- Type **@** or use the picker to search the local project index, permitted folders, projects, same-profile conversation excerpts, tasks, notes and skills. Press Enter or Tab to review a result, or Esc to dismiss. Folder references contain names. Preview the exact text or image before choosing **Attach reviewed context**. Check **Files** before sending.
- **More → Manage skills** finds local project skills in `.agents/skills` and `.codex/skills`. Review instructions, scripts and references individually. Create, import, edit and remove profile-local copies. The picker treats scripts as text. Attaching instructions grants no extra permissions.
- **Remember?** suggests a short preference or decision from a submitted prompt. Conflict warnings use local keyword matching and can miss nuances. Edit, choose the personal or project scope and save, or dismiss. Use **Memory** to review, edit or clear earlier notes. **Settings → Chat → Suggest memories** turns suggestions off.

## Organise and verify project work

In **Projects**, select a local project and open **Roadmap and goals**.

1. Use **+ Item** for an idea, bug or feature, or **+ Goal** for an objective. Record priority, milestone, linked chat, completion criteria, restrictions and prerequisites. Import selected Markdown rows as proposals. Review dependencies and scope before approving. Export Markdown for local review.
2. Write up to 32 steps, one per line, or start from criteria or a project checklist. Prefix a step with `[approval]` or `[hardware]` when a person must confirm its result. The required review holds dependent work. Confirm only after checking the evidence or testing the device.
3. Choose **Approve** and then, separately, **Queue**. Review the folder, model, steps, limits and automatic continuation. Leave automatic starts off for manual **Run once**. With Auto enabled, only eligible steps resume. Missing folders, unavailable profiles, limits, quiet hours, holds and unresolved prerequisites can block work.
4. Open **Activity** to inspect individual tasks, questions, reported results and evidence. Review held steps and incomplete results. Accept work or record work done outside the queue. Mark **Verified** only after checking the completion criteria and recording evidence. **Revise** returns work for changes. Previous task reports stay in Queue. **Draft release notes** separates verified changes from pending checks and can filter by milestone.

### Coordinate independent tasks

For two to eight independent steps, choose **Coordinate a team** when reviewing Queue work. Give each worker a distinct role and an approved folder. Choose concurrency, then enter a combined token limit or tick **No limit**. The lead proposes assignments in a read-only turn. Review and confirm those assignments before workers can start. A final read-only lead turn combines their reports. Use **Activity** to review, pause or stop a specific worker.

Workers use separate local Codex sessions and included allowance. Tasks sharing or nesting folders take turns. Existing queue concurrency, permission and usage rules also apply. When set, the total token budget is divided across workers and both lead turns. Reported tokens can arrive late and usage can exceed a limit before a stop takes effect. Missing usage under a token cap holds work for review. Team execution is unsuitable for concurrent edits to shared external resources.

## Alerts, troubleshooting and updates

- **Notifications** in the footer keeps local events for work, approvals, allowance, spending, updates, sync and recovery. Reopen an event to find the affected item. A resolved question cannot answer another request. Desktop notification preferences and long-running alerts are in **Settings → Notifications**.
- **Queue** explains what is blocking a task, whether it can resume automatically and where to intervene. A countdown appears only for a known schedule, retry or fresh reset reading. It marks a recheck time. Eligibility can still depend on other work. Timers can be hidden in **Settings → Chat**.
- **Settings → Updates** contains **Application updates**, **Installed programs** and **Update history**. Use the application dialog for manual checks, preferences, version details and publisher notes. A program scan may finish while its dialog is closed. Updating a program needs explicit approval. Available checks depend on the operating system and existing sources.
- **F1 → Run diagnostics** checks the CLI, sign-in state, storage, scheduler, project folders, available allowance data, sync and updates. It uses local information, which may be stale. Review any suggested actions and the sanitised summary before exporting.
- **Report a bug** collects a title, category, observed and expected results, reproduction steps and frequency. **Suggest a feature** creates a feature request. System details, diagnostics and a screenshot are optional. Review and edit the Markdown, check the screenshot for identifying details, and save the file or bundle privately. Reports can contain sensitive details you type or include. Keep private reports on this computer. Public issue trackers can expose their contents to anyone. The app never files an issue or uploads these exports.
- After an upgrade, dismiss the highlights when ready. Read them again and open **Full release notes** under **Settings → About → What’s new**.

## Research and outputs

**Tools → Research reports** or a message’s context menu opens reports for the current account, profile and selected project or folder. Save findings with source references, dates, excerpts, conflicting evidence, compatibility notes and open questions. Select text from local documents to cite it. Links remain text. Export Markdown or PDF locally. Check findings to create an editable Queue draft. Review the task and its permissions separately.

Choose **More → Preview local file** or **Preview beside chat** on a message. For a generated output, select one fenced block such as HTML, CSV or SVG. **Open** changes the file. **Save** offers the original and relevant exports.

| Input | Review and export |
| --- | --- |
| Markdown and source | Switch rendered Markdown and source where available. Save text or a text PDF. |
| PDF, DOCX and PPTX | Read extracted text by page or slide where available. Layout, embedded objects, drawings and scanned text may be missing. |
| CSV, TSV and XLSX | Review sheet values and plot a numeric column. Export CSV with safeguards for formula-like cells or save a chart as PNG. Formulas use available cached values. |
| Images and supported static SVG diagrams | Zoom and review rendered pixels, then export PNG. External SVG resources and active content are restricted. |
| Local HTML | Source opens first. **Start preview** requires confirmation before running JavaScript in a separate restricted browser. Only permitted local assets are available. Stop the preview or close the pane to end it. |

Outputs are limited to 12 MB and extracted text to 80,000 characters. Tables are limited to 4,000 rows, 256 columns and 40,000 cells. Use a smaller excerpt for larger material. Exporting the original preserves its contents, including active code or formulas. Prefer a reviewed static export for sharing. Use sample data in prototypes. Interactive HTML needs the bundled browser engine and a supported sandbox.

## Testing boundaries

The preview uses the 3.0.6 desktop runtimes with a new application payload. The optional credit reader remains at 3.0.5. Live controls depend on events and permissions supplied by the installed Codex App Server. Local fixture results do not establish live account, billing, hardware or native cross-platform behaviour. Check those environments before release.
