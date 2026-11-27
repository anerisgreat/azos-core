Talk through daily/weekly task planning across all projects and keep the plan in a dedicated cross-project `workplate` node in org-roam, and dispatch coding agents for the items they can do.

## When to use
Invoke on `/workplate`, or whenever the user wants to plan today's tasks, think through a weekly schedule, or mentions "workplate".

This skill does not own task tracking — that's `todo` (per-project, in `<project>/todos`). Workplate references those tasks rather than duplicating them, and is the place for deciding what to actually work on and roughly when. It also doesn't log what was done — that's `work-history`.

## Convention
- Single cross-project node, title `workplate`, tags `["workplate", "planning"]` — not scoped to the current directory, since a plan spans projects
- Effort estimates are loose, one of: `quick`, `few-hours`, `half-day`, `whole-day` — never clock-time estimates
- Body structure (org headings, so TODO/DONE keywords behave normally):
  ```
  * Today (YYYY-MM-DD Ddd)
  ** TODO [effort] (project) task description
  ** DONE [effort] (project) task description

  * This Week (YYYY-MM-DD to YYYY-MM-DD)
  ** TODO [effort] (project) task description
  ```
- Keep task wording close to the source TODO so it's recognizable, and always note the source project in parens — for DAV todos (see the `todo` skill), use `(dav:<list>)`
- Items under `* Today` that a coding agent can do on its own carry an org tag and the repository to do it in (its main checkout), so they can be dispatched (see "Dispatch today's agents"):
  ```
  ** TODO [half-day] (project) task description                 :agent:
  :PROPERTIES:
  :REPO: ~/projects/project
  :END:
  ```
  - `:agent:` — one session in a worktree of its own
  - `:team:` — a larger feature: one session that forms and leads an agent team
  - no tag — the user does it (reviews, conversations, decisions, anything outside a repository)

  Optional notes for the agent go in the item's body, under the property drawer. Dispatching adds a `:DISPATCHED: <worktree>` property; keep it when carrying an item over.
- An item that continues work already on a git branch has `:BRANCH: <branch>` in its property drawer — any item, tagged or not, so "continue the X feature" says where X lives. Copy it from the source TODO when that has one (see the `todo` skill). A dispatched agent then continues that branch instead of starting a new one.
- The node links to each referenced project's `<project>/todos` node once (via `mcp__org-roam__add_link`), not per task

## Resolving a node's file
Call `mcp__org-roam__search_nodes` with the title (`workplate`, or `/todos` to find candidate
todo nodes — substring search, pick exact-title matches). Each result already carries
`{id, title, file, tags, aliases}` — `Read` the returned `file` path directly. Never follow up
with `mcp__org-roam__get_node` or `get_node_by_title`: both re-fetch content you already have the
path for, and you need `Read` before any `Edit` regardless. If no exact-title match for
`workplate`, the node doesn't exist yet.

## Steps

### Plan today
1. Resolve `workplate` (see above). If not found, create via `mcp__org-roam__create_node` (title `workplate`, tags `["workplate", "planning"]`) with an initial body containing empty `* Today` and `* This Week` headings.
2. Find candidate tasks: `mcp__org-roam__search_nodes` for todo nodes (title pattern `/todos`). `Read` each hit's `file` and collect its `* TODO` headings, noting the project name from the node title. If DAV todos are available (`command -v azos-dav-sync`), also run `azos-dav-sync` and collect `todo --porcelain list` — following the `todo` skill's DAV section, including its staleness note if the sync is skipped. Use their dates: overdue or due-today items should be surfaced first, and items whose `start` is still in the future are not yet relevant unless the user asks.
3. Talk it through with the user conversationally: carry over any unfinished `** TODO` items under today's existing heading if replanning, surface newly-relevant items from each project's todo list, and gauge roughly how much is realistic for today. Keep it to a handful of items with loose effort tags — this is a realistic plate, not a packed schedule.
4. Agree on today's list with the user, each tagged with a loose effort estimate.
5. Propose how each item gets done: `:agent:`, `:team:` or by the user (see Convention), and the repository for each agent or team item. Find the repository from the project's org-roam node, or ask; don't guess. Look for overlap: items that would change the same part of the same repository conflict when merged, so propose folding them into one `:team:` item, or dispatching one now and the other after it's merged. The user has the final say; agree on the split along with the list.
   For each agent or team item without a `:BRANCH:`, check whether the work already has one: `git -C <repo> branch -a`, matching the item's issue key if it has one, or its feature's words, and the wording itself ("continue", "finish", "address the review"). If one turns up, ask whether to continue it, and record `:BRANCH:` if so — on the source TODO too, so it's there next time. A branch checked out in the main checkout can't be dispatched to (the item is skipped); say so, so the user can switch that checkout off it first.
6. `Edit` the `workplate` file: replace the `* Today (...)` heading and its `**` items wholesale with the new date and list (don't append onto a stale day).
7. For each referenced project not already linked from the node, add a link to its `<project>/todos` node via `mcp__org-roam__add_link`.
8. If any items are tagged `:agent:` or `:team:`, offer to dispatch them now (see below).

### Plan the week
Same as "Plan today" but targets the `* This Week (...)` heading, using the Monday–Sunday date range of the current week. Keep it higher-level than the daily plan — a handful of themes/goals per project, not a granular task list.

### Dispatch today's agents
Starts a Claude Code session for each `:agent:` / `:team:` TODO under `* Today` that has a `:REPO:` and hasn't been dispatched yet, each in a worktree of its own, in auto mode, with the item and its notes as its first prompt.
1. Check it's available: `emacsclient -e "(fboundp 'azos/claude/dispatch-workplate)"` must print `t`. If not (no Emacs, or no Claude Code in it), say so, and that the items can be started by hand.
2. Name the items about to start and confirm with the user — they start working right away.
3. Run `emacsclient -e '(azos/claude/dispatch-workplate "<workplate file>")'`. It prints `(:started (<worktree> ...) :skipped ((<item> . <reason>) ...))`, and records each started one in its item's `:DISPATCHED:` property, so `Read` the file again before any later `Edit`. Skipped items are left undispatched; running it again retries them.
4. Report what started, and what was skipped and why (most likely its `:BRANCH:` is checked out in the main checkout, or already has a session). The user follows them in Emacs: the tab-bar squares, and `M-o a l` to list, diff and merge their branches.

An item with `:BRANCH:` continues that branch (checked out from the remote if it's only there), and its agent is told to look at what's on it first. Otherwise a new branch is named from the item: when its source names an issue (a tracker addendum may define a format such as `(<tracker>:<KEY>)`), `<KEY>-<slug>`; otherwise `claude/<slug>`. Cleaning up a finished worktree never deletes a branch that existed before it.

### Mark a workplate item done
1. Resolve and `Read` the `workplate` node, unless already read earlier this session.
2. `Edit` the file, replacing the matching `** TODO ...` heading (today or this week) with `** DONE ...`.
3. If the item also exists as a `* TODO` in its source project's `<project>/todos` node, ask whether to mark it done there too via the `todo` skill — don't do it silently, since "done for today's push" and "fully done" aren't always the same thing. Same for a `(dav:<list>)` item: ask, then complete it via the `todo` skill's DAV section (recurring items get ticked off on the phone instead).

### Review the plate
1. Resolve and `Read` the `workplate` node, unless already read earlier this session.
2. Display the `* Today` and `* This Week` sections as-is.
