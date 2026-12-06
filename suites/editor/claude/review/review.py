"""azos-review: briefs for reviewing generated code before submitting it.

  azos-review brief [RANGE] [--worktree] [--fixes [PR]] [--model M]
      Write a new round of the branch's brief and print its path.
  azos-review file
      Print the path of this branch's brief.
  azos-review comments [PR]
      Print the pull request's review threads as JSON, whatever the forge.
  azos-review ask --round N --file F --line L --code C QUESTION
      Answer a question about code in a round, briefly.
  azos-review repos TRANSCRIPT
      Print the repositories a Claude Code session edited, most edited first.

RANGE is since-last (after the last round marked reviewed), pushed (not
pushed yet), branch (since the default branch), wip (uncommitted changes
only), a git range (A..B, A...B) or a revision (from it to HEAD). With
none: since-last if a round was marked reviewed, else pushed if there is
anything unpushed, else branch, and up to the working tree when there are
uncommitted changes. --worktree takes any range up to the working tree
instead of HEAD.

Briefs live in the repository's git directory, under azos-review/, one
org file per branch, so they are never committed and worktrees share them.
"""

import argparse
import datetime
import glob
import json
import os
import re
import subprocess
import sys
import tempfile

PROMPT_FILE = "@promptFile@"
EDIT_TOOLS = {"Edit", "MultiEdit", "Write", "NotebookEdit"}
READ_TOOLS = ["Read", "Grep", "Glob",
              "Bash(git diff:*)", "Bash(git log:*)", "Bash(git show:*)",
              "Bash(git blame:*)", "Bash(git range-diff:*)"]
SESSION_BUDGET = 40000
TOTAL_BUDGET = 150000


def die(message):
    sys.exit(f"azos-review: {message}")


def run(*args, cwd=None, check=True, stdin=None):
    r = subprocess.run(args, cwd=cwd, capture_output=True, text=True,
                       input=stdin)
    if r.returncode:
        if check:
            die(f"{' '.join(args[:3])}: {r.stderr.strip() or r.stdout.strip()}")
        return None
    return r.stdout.strip()


def git(*args, check=True):
    return run("git", *args, check=check)


# The brief file

def repo():
    root = git("rev-parse", "--show-toplevel")
    common = os.path.abspath(git("rev-parse", "--git-common-dir"))
    branch = (git("branch", "--show-current")
              or "detached-" + git("rev-parse", "--short", "HEAD"))
    directory = os.path.join(common, "azos-review")
    return root, branch, os.path.join(directory, branch.replace("/", "_") + ".org")


def rounds(org):
    """The rounds in ORG, oldest first, as dicts of their properties."""
    if not os.path.exists(org):
        return []
    found = []
    for line in open(org, encoding="utf-8"):
        heading = re.match(r"\* Round (\d+)", line)
        prop = re.match(r":([A-Z]+): *(.*)", line)
        if heading:
            found.append({"ROUND": heading.group(1)})
        elif prop and found and prop.group(1) != "END":
            found[-1].setdefault(prop.group(1), prop.group(2).strip())
    return found


# Ranges

def rev(name):
    return git("rev-parse", "--verify", "--quiet", name + "^{commit}", check=False)


def default_branch():
    ref = git("symbolic-ref", "--quiet", "refs/remotes/origin/HEAD", check=False)
    for name in [ref, "origin/main", "origin/master", "main", "master"]:
        if name and rev(name):
            return name
    die("can't find the default branch; give a range")


def since_last(org):
    reviewed = [r for r in rounds(org) if r.get("REVIEWED") == "t"]
    if not reviewed:
        return None
    head = reviewed[-1]["HEAD"]
    if git("merge-base", "--is-ancestor", head, "HEAD", check=False) is None:
        print(f"azos-review: the last reviewed round's {head[:9]} is no longer "
              "in this branch (rebased?)", file=sys.stderr)
        return None
    return head


def dirty():
    """Whether tracked files have uncommitted changes."""
    return bool(git("status", "--porcelain", "--untracked-files=no"))


def resolve(spec, org):
    """(label, base, head) for SPEC; head None means up to the working tree."""
    if spec is None:
        for candidate in ["since-last", "pushed", "branch"]:
            try:
                label, base, head = resolve(candidate, org)
            except SystemExit:
                continue
            if base != head:
                return label, base, head
        if dirty():
            return resolve("wip", org)
        die("nothing to review: no unpushed commits, no branch changes and nothing uncommitted")
    head = rev("HEAD")
    if spec == "since-last":
        base = since_last(org)
        if not base:
            die("no round of this branch was marked reviewed")
        return spec, base, head
    if spec == "pushed":
        base = rev("@{push}") or rev("@{upstream}")
        if not base:
            die("this branch was never pushed")
        return spec, base, head
    if spec == "branch":
        return spec, git("merge-base", default_branch(), "HEAD"), head
    if spec == "wip":
        return spec, head, None
    if "..." in spec:
        left, right = spec.split("...", 1)
        right = right or "HEAD"
        return spec, git("merge-base", left or "HEAD", right), rev(right)
    if ".." in spec:
        left, right = spec.split("..", 1)
        return spec, rev(left or "HEAD"), rev(right or "HEAD")
    base = rev(spec)
    if not base:
        die(f"not a revision or range: {spec}")
    return spec, base, head


# Transcripts

def worktrees():
    # In a submodule the main entry is its git directory, not the checkout.
    listed = [line.split(" ", 1)[1]
              for line in git("worktree", "list", "--porcelain").splitlines()
              if line.startswith("worktree ")]
    return sorted({git("rev-parse", "--show-toplevel")}
                  | {w for w in listed if os.path.exists(os.path.join(w, ".git"))})


def parse_time(stamp):
    try:
        return datetime.datetime.fromisoformat(stamp).timestamp()
    except (TypeError, ValueError):
        return 0


def clip(text, limit):
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + " […]"


def condense(path, since, until, targets):
    """Excerpt of the transcript at PATH from SINCE to UNTIL, if it edited TARGETS."""
    entries, edited, meta = [], False, {}
    for line in open(path, encoding="utf-8", errors="replace"):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("type") not in ("user", "assistant") or d.get("isSidechain"):
            continue
        if not since <= parse_time(d.get("timestamp")) <= until:
            continue
        meta.setdefault("start", d.get("timestamp"))
        meta["end"] = d.get("timestamp")
        meta.setdefault("branch", d.get("gitBranch"))
        content = (d.get("message") or {}).get("content")
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        for block in content or []:
            kind = block.get("type")
            if d["type"] == "user" and kind == "text":
                text = block.get("text", "")
                if not text.lstrip().startswith("<"):
                    entries.append(("prompt", "DEVELOPER: " + clip(text, 2000)))
            elif kind == "text":
                entries.append(("text", "AGENT: " + clip(block.get("text", ""), 1500)))
            elif kind == "thinking" and block.get("thinking"):
                entries.append(("thinking", "AGENT (thinking): " + clip(block["thinking"], 1200)))
            elif kind == "tool_use":
                args = block.get("input") or {}
                if block.get("name") in EDIT_TOOLS:
                    target = args.get("file_path") or args.get("notebook_path") or ""
                    edited = edited or target in targets
                    entries.append(("edit", f"EDITED: {target}"))
                elif block.get("name") == "Bash":
                    entries.append(("bash", "RAN: " + clip(args.get("command", ""), 200)))
    if not edited:
        return None
    # Over budget: drop reasoning and commands first, oldest first, then
    # anything from the start.
    for kind in ("thinking", "bash", "text"):
        while sum(len(e[1]) for e in entries) > SESSION_BUDGET:
            i = next((i for i, e in enumerate(entries) if e[0] == kind), None)
            if i is None:
                break
            del entries[i]
    while sum(len(e[1]) for e in entries) > SESSION_BUDGET:
        entries.pop(0)
    header = (f"Session {os.path.basename(path)[:-6]}, branch {meta.get('branch')}, "
              f"{meta.get('start')} to {meta.get('end')}")
    return header + "\n\n" + "\n\n".join(e[1] for e in entries)


def normal(line):
    return " ".join(line.split())


def unescape(text):
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), text)


def written(path, since, until, targets, lines):
    """Add to LINES (target path → set) the lines the agent at PATH wrote
    into TARGETS from SINCE to UNTIL, subagents included."""
    for line in open(path, encoding="utf-8", errors="replace"):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("type") != "assistant" or not since <= parse_time(d.get("timestamp")) <= until:
            continue
        content = (d.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if block.get("type") != "tool_use":
                continue
            args = block.get("input") or {}
            if block.get("name") == "Bash":
                # Heredocs, sed and scripts, which may touch any file; text
                # in a script's string literals has its escapes undone.
                command = args.get("command", "")
                lines.setdefault(None, set()).update(
                    normal(t) for text in (command, unescape(command))
                    for t in text.splitlines())
            if block.get("name") not in EDIT_TOOLS:
                continue
            target = args.get("file_path") or args.get("notebook_path") or ""
            if target not in targets:
                continue
            texts = ([e.get("new_string", "") for e in args.get("edits") or []]
                     + [args.get(k) or "" for k in ("new_string", "content", "new_source")])
            lines.setdefault(target, set()).update(
                normal(t) for text in texts for t in text.splitlines())


def trivial(line):
    # Braces, blank lines, `end`, `fi`: anyone might have written them.
    return sum(c.isalnum() for c in line) < 4


def added_lines(span):
    """{path: [(new line number, text)]} of the lines the diff adds."""
    added, path, number = {}, None, 0
    for line in git("diff", "-U0", "--no-color", "--no-ext-diff", *span).splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else None
        elif line.startswith("@@"):
            number = int(re.match(r"@@ -\S+ \+(\d+)", line).group(1))
        elif line.startswith("+") and path:
            added.setdefault(path, []).append((number, line[1:]))
            number += 1
    return added


def unwritten(span, agent):
    """Runs of added lines the agent didn't write, as "path:A-B" keys.
    AGENT maps repository paths to the normalized lines the agent wrote,
    and None to lines in its shell commands, which may be in any file."""
    runs = []
    for path, lines in added_lines(span).items():
        # Inside, not equal to, a line the agent wrote: a script's
        # replacement text often starts mid-line (`new = """def ...`).
        wrote = "\n".join(agent.get(path, set()) | agent.get(None, set()))
        start = last = previous = None
        for number, text in lines + [(None, None)]:
            line = normal(text) if text is not None else None
            mine = line is not None and line not in wrote and not trivial(line)
            # Trivial lines carry a run on but don't start one.
            carries = (line is not None and start is not None and number == previous + 1
                       and (mine or trivial(line)))
            if start is not None and not carries:
                runs.append(f"{path}:{start}" + (f"-{last}" if last != start else ""))
                start = None
            if mine and start is None:
                start = number
            if mine:
                last = number
            previous = number
    return runs


def transcripts(base, head, files, out):
    """Excerpts of the sessions that edited FILES in the range, written to
    OUT, and the lines the agent wrote into each of them."""
    since = int(git("log", "-1", "--format=%at", base))
    # Edits after the range's last commit can't be in it; a minute of
    # slack for the commit itself.
    until = int(git("log", "-1", "--format=%ct", head)) + 60 if head else float("inf")
    roots = worktrees()
    targets = {os.path.join(r, f): f for r in roots for f in files}
    found, lines = [], {}
    for path in (glob.glob(os.path.expanduser("~/.claude/projects/*/*.jsonl"))
                 + glob.glob(os.path.expanduser("~/.claude/projects/*/*/subagents/*.jsonl"))):
        if os.path.getmtime(path) < since:
            continue
        with open(path, encoding="utf-8", errors="replace") as f:
            if not any(r in f.read() for r in roots):
                continue
        written(path, since, until, targets, lines)
        if "/subagents/" in path:
            continue
        text = condense(path, since, until, targets)
        if text:
            found.append((os.path.getmtime(path), path, text))
    found.sort(reverse=True)
    names, total = [], 0
    for _, path, text in found:
        if total + len(text) > TOTAL_BUDGET:
            break
        total += len(text)
        name = os.path.join(out, os.path.basename(path)[:-6] + ".md")
        with open(name, "w", encoding="utf-8") as f:
            f.write(text)
        names.append(name)
    agent = {}
    for target, wrote in lines.items():
        agent.setdefault(targets.get(target), set()).update(wrote)
    return names, agent


# Review comments, per forge

def forge():
    if os.environ.get("AZOS_REVIEW_COMMENTS_FILE"):
        return "file"
    if os.environ.get("AZOS_REVIEW_FORGE"):
        return os.environ["AZOS_REVIEW_FORGE"]
    url = git("remote", "get-url", "origin", check=False) or ""
    return "gitlab" if "gitlab" in url else "github"


GITHUB_QUERY = """
query($owner: String!, $repo: String!, $pr: Int!) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $pr) {
      url
      comments(first: 100) { nodes { author { login } body } }
      reviews(first: 100) { nodes { author { login } body state } }
      reviewThreads(first: 100) {
        nodes {
          isResolved isOutdated path line originalLine
          comments(first: 50) { nodes { author { login } body url } }
        }
      }
    }
  }
}
"""


def github_comments(pr):
    pr = pr or run("gh", "pr", "view", "--json", "number", "-q", ".number")
    name = run("gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner")
    owner, repo_name = name.split("/", 1)
    data = json.loads(run("gh", "api", "graphql", "-f", f"query={GITHUB_QUERY}",
                          "-F", f"owner={owner}", "-F", f"repo={repo_name}",
                          "-F", f"pr={pr}"))
    pull = data["data"]["repository"]["pullRequest"]

    def comment(node):
        return {"author": (node.get("author") or {}).get("login"), "body": node["body"]}
    threads = [{"path": None, "line": None, "resolved": False, "comments": [comment(n)]}
               for n in pull["comments"]["nodes"] + pull["reviews"]["nodes"]
               if n["body"].strip()]
    for t in pull["reviewThreads"]["nodes"]:
        threads.append({"path": t["path"], "line": t["line"] or t["originalLine"],
                        "resolved": t["isResolved"], "outdated": t["isOutdated"],
                        "comments": [comment(n) for n in t["comments"]["nodes"]]})
    return {"pr": str(pr), "url": pull["url"], "threads": threads}


def gitlab_comments(mr):
    # Untested: written against glab's API passthrough and GitLab's
    # discussions endpoint.
    mr = mr or json.loads(run("glab", "mr", "view", "-F", "json"))["iid"]
    discussions = json.loads(run(
        "glab", "api", "--paginate",
        f"projects/:id/merge_requests/{mr}/discussions?per_page=100"))
    threads = []
    for d in discussions:
        notes = [n for n in d["notes"] if not n.get("system")]
        if not notes:
            continue
        position = notes[0].get("position") or {}
        threads.append({"path": position.get("new_path"), "line": position.get("new_line"),
                        "resolved": all(n.get("resolved") for n in notes if n.get("resolvable")),
                        "comments": [{"author": n["author"]["username"], "body": n["body"]}
                                     for n in notes]})
    return {"pr": str(mr), "url": None, "threads": threads}


def comments(pr):
    kind = forge()
    if kind == "file":
        with open(os.environ["AZOS_REVIEW_COMMENTS_FILE"], encoding="utf-8") as f:
            return {"pr": pr, "url": None, "text": f.read()}
    if kind == "gitlab":
        return gitlab_comments(pr)
    if kind == "github":
        return github_comments(pr)
    die(f"unknown forge {kind}; set AZOS_REVIEW_COMMENTS_FILE instead")


# Running Claude

def claude(prompt, cwd, extra_dir, model):
    args = ["claude", "-p", "--output-format", "text",
            "--tools", "Read,Grep,Glob,Bash",
            "--strict-mcp-config", "--no-session-persistence",
            "--add-dir", extra_dir]
    if model:
        args += ["--model", model]
    args += ["--allowedTools", *READ_TOOLS]
    # The prompt goes on stdin: --allowedTools would swallow it.
    return run(*args, cwd=cwd, stdin=prompt)


def section(title, body):
    return f"## {title}\n\n{body}"


UNWRITTEN = "** Not written by the agent"


def authorship_section(body, runs):
    """BODY with its section on RUNS rebuilt from the runs themselves,
    keeping what Claude said about each, so none is dropped or invented."""
    found = re.search(r"^\*\* Not written by the agent[ \t]*\n(.*?)(?=^\*\* |\Z)",
                      body, re.M | re.S)
    said = {}
    for key, text in re.findall(r"^- +[=~]?(\S+?:\d+(?:-\d+)?)[=~]?[ \t]*(?:[—:-]+[ \t]*)?(.*)$",
                                found.group(1) if found else "", re.M):
        said[key] = text.strip()
    new = (UNWRITTEN + "\n"
           + "".join(f"- {r}" + (f" — {said[r]}" if said.get(r) else "") + "\n" for r in runs))
    if found:
        return body[:found.start()] + new + body[found.end():]
    skip = re.search(r"^\*\* (Skip|Notes)\b", body, re.M)
    if skip:
        return body[:skip.start()] + new + body[skip.start():]
    return body + "\n" + new.rstrip("\n")


def brief(args):
    root, branch, org = repo()
    label, base, head = resolve(args.range, org)
    # Right after generating, the work is often not committed yet.
    if args.worktree or (args.range is None and dirty()):
        head = None
    span = [base, head] if head else [base]
    stat = git("diff", "--stat", *span)
    if not stat:
        die(f"no changes in {label}")
    files = git("diff", "--name-only", *span).splitlines()
    number = len(rounds(org)) + 1
    os.makedirs(os.path.dirname(org), exist_ok=True)
    work = tempfile.mkdtemp(prefix=f"round-{number}-", dir=os.path.dirname(org))
    diff_file = os.path.join(work, "change.diff")
    with open(diff_file, "w", encoding="utf-8") as f:
        f.write(git("diff", *span))
    # The new version of each file, for line numbers: the checkout may not
    # be at the range's end.
    new_dir = os.path.join(work, "new")
    for name in files:
        if head:
            content = run("git", "show", f"{head}:{name}", check=False)
        else:
            path = os.path.join(root, name)
            content = open(path, encoding="utf-8", errors="replace").read() if os.path.exists(path) else None
        if content is not None:
            os.makedirs(os.path.dirname(os.path.join(new_dir, name)), exist_ok=True)
            with open(os.path.join(new_dir, name), "w", encoding="utf-8") as f:
                f.write(content + "\n")

    found, agent = transcripts(base, head, files, work)
    # Without any agent edits, every line would count as not the agent's.
    runs = unwritten(span, agent) if any(k for k in agent) else []
    authorship = section("Lines not written by the agent", (
        "These runs of added lines (path:first-last, new line numbers) match no "
        "edit in the transcripts: the developer wrote them, the agent changed "
        "them through a shell command, or they were edited after the agent "
        "wrote them. Don't explain them with the transcripts' reasoning unless "
        "the transcripts clearly cover them.\n\n"
        + "\n".join(f"- {r}" for r in runs))) if runs else ""
    listing = ("\n".join(f"- `{p}`" for p in found) if found
               else "None found: no agent session edited these files in this period. "
               "Infer intent from the code and commit messages, and say so in *Intent*.")
    previous = [r for r in rounds(org)]
    previous = section("Earlier rounds", (
        f"The brief `{org}` already has rounds {', '.join(r['ROUND'] for r in previous)}. "
        "Read it for context. Don't repeat what an earlier round covered unless "
        "this range changes it.")) if previous else ""
    review = ""
    pr = None
    if args.fixes is not None:
        data = comments(args.fixes or None)
        pr = data.get("pr")
        comments_file = os.path.join(work, "comments.json")
        with open(comments_file, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        review = section("Review comments", (
            f"This range answers review comments on pull request {pr}. They are in "
            f"`{comments_file}`: threads with file, line, whether resolved, and "
            "the comments. Organize the brief around them: the *Review comments* "
            "and *Unrequested changes* sections are required."))

    values = {
        "root": root, "branch": branch, "label": label, "base_short": base[:9],
        "head_desc": f"`{head[:9]}`" if head else "the working tree (uncommitted)",
        "round": str(number),
        "commits": git("log", "--format=- %h %s", f"{base}..{head or 'HEAD'}") or "- (none)",
        "stat": stat, "diff_file": diff_file, "new_dir": new_dir,
        "transcripts": listing, "previous": previous, "comments": review,
        "authorship": authorship,
    }
    prompt = open(PROMPT_FILE, encoding="utf-8").read()
    for key, value in values.items():
        prompt = prompt.replace("{" + key + "}", value)

    print(f"azos-review: round {number} of {branch}, {label}, {len(files)} files, "
          f"{len(found)} transcripts, {len(runs)} runs not from the agent; "
          "asking Claude…", file=sys.stderr)
    output = claude(prompt, root, work, args.model)
    output = re.sub(r"^```[a-z]*\n|\n```\s*$", "", output.strip())
    title = re.match(r"TITLE: *(.*)\n", output)
    body = output[title.end():] if title else output
    if "** Tour" not in body:
        raw = os.path.join(work, "output.txt")
        with open(raw, "w", encoding="utf-8") as f:
            f.write(output)
        die(f"Claude's reply has no tour; it is in {raw}")
    body = body.strip("\n")
    # Drawers the model wrote without their opening line.
    body = re.sub(r"^(\*+ .*\n)(?!:PROPERTIES:)((?::[A-Z]+:.*\n)+:END:\n)",
                  r"\1:PROPERTIES:\n\2", body + "\n", flags=re.M).rstrip("\n")
    if runs:
        body = authorship_section(body, runs)
    if not re.search(r"^\*\* Notes", body, re.M):
        body += "\n** Notes\n"

    now = datetime.datetime.now().strftime("[%Y-%m-%d %a %H:%M]")
    props = [("ROUND", str(number)), ("RANGE", label), ("BASE", base),
             ("HEAD", head or rev("HEAD")), ("ROOT", root), ("CREATED", now)]
    if not head:
        props.append(("WORKTREE", "t"))
    if pr:
        props.append(("PR", pr))
    text = (f"* Round {number}: {title.group(1).strip() if title else label}\n"
            ":PROPERTIES:\n"
            + "".join(f":{k}: {v}\n" for k, v in props)
            + ":END:\n" + body + "\n")
    new = not os.path.exists(org)
    with open(org, "a", encoding="utf-8") as f:
        if new:
            f.write(f"#+title: Review: {branch}\n#+startup: content\n\n")
        f.write(text)
    print(org)


def ask(args):
    root, branch, org = repo()
    current = next((r for r in rounds(org) if r["ROUND"] == args.round), None)
    if not current:
        die(f"no round {args.round} in {org}")
    span = (f"`git diff {current['BASE']}`" if current.get("WORKTREE")
            else f"`git diff {current['BASE']} {current['HEAD']}`")
    prompt = f"""A developer is reviewing a change they are about to submit,
mostly written by an AI agent. Its review brief is round {args.round} of
`{org}`, and the change is {span} in {root}.

Their question is about this code, at {args.file}:{args.line}:

```
{args.code}
```

Question: {args.question}

Look at the code and whatever it touches before answering. Answer in at
most ten lines of plain text, no headings, starting with the direct
answer. Point at code as file:line. If you aren't sure, say so and say
what would settle it."""
    print(claude(prompt, current.get("ROOT") or root, os.path.dirname(org), args.model))


def session_repos(transcript):
    """The repositories the session at TRANSCRIPT (and its subagents)
    edited files in, the most edited first: a session's main work beats a
    note it saved on the side."""
    edits = {}
    paths = [transcript] + glob.glob(os.path.join(transcript[:-6], "subagents", "*.jsonl"))
    for path in paths:
        for line in open(path, encoding="utf-8", errors="replace"):
            if '"file_path"' not in line and '"notebook_path"' not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            content = (d.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                if block.get("type") == "tool_use" and block.get("name") in EDIT_TOOLS:
                    args = block.get("input") or {}
                    target = args.get("file_path") or args.get("notebook_path")
                    if target:
                        directory = os.path.dirname(target)
                        edits[directory] = edits.get(directory, 0) + 1
    roots = {}
    for directory, count in edits.items():
        # The directory may be gone, or not made yet when the file was.
        while directory and not os.path.isdir(directory):
            directory = os.path.dirname(directory)
        root = run("git", "-C", directory, "rev-parse", "--show-toplevel", check=False) if directory else None
        if root:
            roots[root] = roots.get(root, 0) + count
    return sorted(roots, key=roots.get, reverse=True)


def main():
    parser = argparse.ArgumentParser(prog="azos-review", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("brief")
    b.add_argument("range", nargs="?")
    b.add_argument("--worktree", action="store_true")
    b.add_argument("--fixes", nargs="?", const="", metavar="PR")
    b.add_argument("--model")
    sub.add_parser("file")
    c = sub.add_parser("comments")
    c.add_argument("pr", nargs="?")
    a = sub.add_parser("ask")
    a.add_argument("--round", required=True)
    a.add_argument("--file", required=True)
    a.add_argument("--line", required=True)
    a.add_argument("--code", required=True)
    a.add_argument("--model")
    a.add_argument("question")
    r = sub.add_parser("repos")
    r.add_argument("transcript")
    args = parser.parse_args()
    if args.command == "brief":
        brief(args)
    elif args.command == "file":
        print(repo()[2])
    elif args.command == "comments":
        print(json.dumps(comments(args.pr), indent=1))
    elif args.command == "repos":
        print("\n".join(session_repos(args.transcript)))
    else:
        ask(args)


if __name__ == "__main__":
    main()
