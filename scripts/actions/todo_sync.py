
import os
import re
import uuid
import requests

from pathlib import Path
from dataclasses import dataclass


# Configuration
TODO_FILE = Path("TODO.md")
API_URL = "https://api.github.com"

TOKEN = os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN")
REPOSITORY = os.getenv("GITHUB_REPOSITORY")

if not TOKEN:
    raise RuntimeError("GitHub token not configured.")

if not REPOSITORY:
    raise RuntimeError("GITHUB_REPOSITORY not configured.")


HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}

# Markdown task parser
TASK_PATTERN = re.compile(
    r"^(\s*)- \[([ xX])\] (.+?)"
    r"(?:\s*<!-- issue:\s*(\d*)\s*\|\s*uuid:\s*([a-f0-9-]+)\s*-->)?\s*$"
)

ISSUE_MARKER = re.compile(
    r"<!-- todo-sync:([a-f0-9-]+) -->"
)


@dataclass
class Task:
    line_index: int
    indentation: str
    completed: bool
    title: str
    issue_id: int | None
    task_uuid: str
    context: str


# GitHub API
def github_request(method, endpoint, **kwargs):
    url = f"{API_URL}/repos/{REPOSITORY}{endpoint}"

    response = requests.request(
        method,
        url,
        headers=HEADERS,
        timeout=30,
        **kwargs,
    )

    if not response.ok:
        raise RuntimeError(
            f"GitHub API error [{response.status_code}]: "
            f"{response.text}"
        )

    if response.status_code == 204:
        return None

    return response.json()


# Markdown parser
def parse_tasks(lines):
    tasks = []
    context = []

    for index, line in enumerate(lines):

        if line.startswith("#"):
            context = [line.lstrip("#").strip()]
            continue

        match = TASK_PATTERN.match(line)

        if not match:
            continue

        indentation, status, title, issue_id, task_uuid = (
            match.groups()
        )

        tasks.append(
            Task(
                line_index=index,
                indentation=indentation,
                completed=status.lower() == "x",
                title=title.strip(),
                issue_id=int(issue_id) if issue_id else None,
                task_uuid=task_uuid or str(uuid.uuid4()),
                context=" / ".join(context),
            )
        )

    return tasks


# Persist issue references in Markdown
def persist_task_metadata(lines, tasks):

    for task in tasks:

        status = "x" if task.completed else " "

        lines[task.line_index] = (
            f"{task.indentation}- [{status}] {task.title} "
            f"<!-- issue: {task.issue_id or ''} "
            f"| uuid: {task.task_uuid} -->"
        )

    TODO_FILE.write_text(
        "\n".join(lines) + "\n",
        encoding="utf-8",
    )


# Retrieve managed issues
def fetch_managed_issues():

    issues = []
    page = 1

    while True:

        response = github_request(
            "GET",
            "/issues",
            params={
                "state": "all",
                "per_page": 100,
                "page": page,
            },
        )

        if not response:
            break

        issues.extend(
            issue
            for issue in response
            if "pull_request" not in issue
            and ISSUE_MARKER.search(issue.get("body") or "")
        )

        if len(response) < 100:
            break

        page += 1

    return issues


# Find issue by UUID
def find_issue(task, issues):

    for issue in issues:

        marker = ISSUE_MARKER.search(
            issue.get("body") or ""
        )

        if marker and marker.group(1) == task.task_uuid:
            return issue

    return None


# Generate issue description
def build_issue_body(task):

    return f"""## Description

{task.title}

## Context

{task.context or 'General'}

---

Automatically managed by `TODO.md`.

<!-- todo-sync:{task.task_uuid} -->
"""


# Create issue
def create_issue(task):

    issue = github_request(
        "POST",
        "/issues",
        json={
            "title": task.title,
            "body": build_issue_body(task),
        },
    )

    print(f"[CREATE] #{issue['number']} - {task.title}")

    return issue


# Update issue
def update_issue(issue, task):

    body = build_issue_body(task)

    if (
        issue["title"] != task.title
        or (issue.get("body") or "") != body
    ):

        github_request(
            "PATCH",
            f"/issues/{issue['number']}",
            json={
                "title": task.title,
                "body": body,
            },
        )

        print(f"[UPDATE] #{issue['number']} - {task.title}")


# Close issue
def close_issue(issue, reason):

    if (
        issue["state"] == "closed"
        and issue.get("state_reason") == reason
    ):
        return

    github_request(
        "PATCH",
        f"/issues/{issue['number']}",
        json={
            "state": "closed",
            "state_reason": reason,
        },
    )

    print(f"[CLOSE] #{issue['number']} - {reason}")


# Reopen issue
def reopen_issue(issue):

    if issue["state"] == "open":
        return

    github_request(
        "PATCH",
        f"/issues/{issue['number']}",
        json={
            "state": "open",
        },
    )

    print(f"[REOPEN] #{issue['number']}")


# Synchronization
def synchronize():

    if not TODO_FILE.exists():
        raise FileNotFoundError(TODO_FILE)

    lines = TODO_FILE.read_text(
        encoding="utf-8"
    ).splitlines()

    tasks = parse_tasks(lines)

    # Save UUIDs before creating issues.
    persist_task_metadata(lines, tasks)

    issues = fetch_managed_issues()

    active_uuids = set()

    for task in tasks:

        active_uuids.add(task.task_uuid)

        issue = find_issue(task, issues)

        if issue is None:
            issue = create_issue(task)

        task.issue_id = issue["number"]

        update_issue(issue, task)

        if task.completed:
            close_issue(issue, "completed")
        else:
            reopen_issue(issue)

    # Close issues whose tasks were removed from Markdown.
    for issue in issues:

        marker = ISSUE_MARKER.search(
            issue.get("body") or ""
        )

        if not marker:
            continue

        task_uuid = marker.group(1)

        if task_uuid not in active_uuids:
            close_issue(issue, "not_planned")

    # Save issue numbers.
    persist_task_metadata(lines, tasks)

    print("[DONE] Synchronization completed.")


if __name__ == "__main__":
    synchronize()
