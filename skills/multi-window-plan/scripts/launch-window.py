#!/usr/bin/env python3
"""Helper CLI for multi-window-plan: create isolated git worktrees, spawn top-level
Antigravity conversations via local ConversationService, signal completion, and
wait with zero LLM token consumption for serial handoff.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def slugify(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", text.strip()).strip("-")
    return s or "task"


def run_git(repo: Path, args: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        text=True,
        capture_output=True,
        check=check,
    )


def default_state_root() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "multi-window-plan"


def locked_update_state(state_file: Path, updater) -> dict[str, Any]:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    lock_path = state_file.with_suffix(state_file.suffix + ".lock")
    with open(lock_path, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            data: dict[str, Any] = {"items": {}}
            if state_file.exists():
                raw = state_file.read_text(encoding="utf-8").strip()
                if raw:
                    data = json.loads(raw)
                    if not isinstance(data.get("items"), dict):
                        data["items"] = {}
            updater(data)
            data["updated_at"] = utc_now()
            fd, tmp_name = tempfile.mkstemp(dir=str(state_file.parent), prefix=".state-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as tf:
                    json.dump(data, tf, ensure_ascii=False, indent=2)
                    tf.write("\n")
                os.replace(tmp_name, state_file)
            except Exception:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
                raise
            return data
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def read_state(state_file: Path) -> dict[str, Any]:
    if not state_file.exists():
        return {"items": {}}
    raw = state_file.read_text(encoding="utf-8").strip()
    return json.loads(raw) if raw else {"items": {}}


def detect_current_model() -> str | None:
    conv_id = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
    app_dir = os.environ.get("ANTIGRAVITY_APP_DATA_DIR", "").strip() or str(
        Path.home() / ".gemini" / "antigravity"
    )
    if not conv_id:
        return None
    tpath = Path(app_dir) / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
    if not tpath.exists():
        return None
    last_model: str | None = None
    try:
        with open(tpath, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"model"' not in line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                m = obj.get("model")
                if isinstance(m, str) and m.strip():
                    last_model = m.strip()
    except OSError:
        return None
    return last_model


def resolve_model(model_arg: str) -> str:
    if model_arg and model_arg != "inherit":
        return model_arg
    return detect_current_model() or "pro"


def call_create_conversation(payload: dict[str, Any]) -> dict[str, Any]:
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not addr or not csrf:
        raise RuntimeError(
            "Missing ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN in environment."
        )
    url = f"http://{addr}/product.v1.ConversationService/CreateConversation"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf,
        },
    )
    # Explicitly bypass system HTTP(S)_PROXY for local Language Server calls.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError(f"CreateConversation HTTP {exc.code}: {detail}") from exc


def cmd_spawn(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve() if args.repo else None
    if args.prompt_file == "-":
        prompt_text = sys.stdin.read()
    else:
        prompt_text = Path(args.prompt_file).read_text(encoding="utf-8")
    if not prompt_text.strip():
        print("error: prompt text is empty", file=sys.stderr)
        return 2

    worktree_dir: Path | None = None
    git_plan: list[list[str]] = []

    if not args.no_worktree:
        if not repo or not repo.exists():
            print("error: --repo is required unless --no-worktree is set", file=sys.stderr)
            return 2
        if not args.branch:
            print("error: --branch is required unless --no-worktree is set", file=sys.stderr)
            return 2

        top = Path(run_git(repo, ["rev-parse", "--show-toplevel"]).stdout.strip())
        if args.worktree_dir:
            worktree_dir = Path(args.worktree_dir).expanduser().resolve()
        else:
            plan_slug = slugify(args.plan_slug or top.name)
            worktree_dir = default_state_root() / plan_slug / "worktrees" / slugify(args.branch)

        if not args.no_fetch:
            git_plan.append(["fetch", "origin"])
        if worktree_dir.exists():
            print(f"error: worktree directory already exists (refusing to overwrite): {worktree_dir}", file=sys.stderr)
            return 2
        branch_exists = run_git(top, ["show-ref", "--verify", f"refs/heads/{args.branch}"], check=False).returncode == 0
        if branch_exists:
            print(f"error: local branch already exists (refusing to overwrite): {args.branch}", file=sys.stderr)
            return 2
        git_plan.append(["worktree", "add", "-b", args.branch, str(worktree_dir), args.base])
    elif args.worktree_dir:
        worktree_dir = Path(args.worktree_dir).expanduser().resolve()
    elif repo:
        worktree_dir = repo

    rendered_prompt = prompt_text
    if worktree_dir is not None:
        rendered_prompt = rendered_prompt.replace("{{WORKTREE_DIR}}", str(worktree_dir))
    if args.branch:
        rendered_prompt = rendered_prompt.replace("{{BRANCH}}", args.branch)

    resolved_model = resolve_model(args.model)
    project_id = args.project_id or os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
    payload: dict[str, Any] = {
        "title": args.title,
        "model": resolved_model,
        "prompt": [{"text": rendered_prompt}],
    }
    if project_id:
        payload["projectId"] = project_id
    if args.environment_id:
        payload["environmentId"] = args.environment_id
    if args.tags:
        tags = [t.strip() for t in args.tags.split(",") if t.strip()]
        if tags:
            payload["tags"] = tags

    if args.dry_run:
        out = {
            "dry_run": True,
            "git_commands": [["git", "-C", str(repo), *cmd] for cmd in git_plan] if repo else [],
            "worktree_dir": str(worktree_dir) if worktree_dir else None,
            "branch": args.branch,
            "payload": {
                **payload,
                "prompt_preview": rendered_prompt[:200] + ("..." if len(rendered_prompt) > 200 else ""),
            },
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if not args.no_worktree and repo is not None:
        assert worktree_dir is not None
        worktree_dir.parent.mkdir(parents=True, exist_ok=True)
        for cmd in git_plan:
            res = run_git(repo, cmd, check=False)
            if res.returncode != 0:
                print(f"error: git {' '.join(cmd)} failed:\n{res.stderr}", file=sys.stderr)
                return 1

    resp = call_create_conversation(payload)
    conv = resp.get("conversation", resp)
    conv_id = conv.get("id", "")

    if args.state_file and args.item_id:
        state_path = Path(args.state_file).expanduser().resolve()

        def _record(data: dict[str, Any]) -> None:
            data["items"][args.item_id] = {
                "id": args.item_id,
                "title": args.title,
                "status": "running",
                "conversation_id": conv_id,
                "branch": args.branch,
                "base": args.base,
                "worktree": str(worktree_dir) if worktree_dir else None,
                "started_at": utc_now(),
            }

        locked_update_state(state_path, _record)

    result = {
        "conversation_id": conv_id,
        "title": args.title,
        "branch": args.branch,
        "worktree": str(worktree_dir) if worktree_dir else None,
        "model": resolved_model,
        "state_file": str(Path(args.state_file).expanduser().resolve()) if args.state_file else None,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_signal(args: argparse.Namespace) -> int:
    state_path = Path(args.state_file).expanduser().resolve()

    def _update(data: dict[str, Any]) -> None:
        item = data["items"].get(args.item_id, {"id": args.item_id})
        item["status"] = args.status
        item["signaled_at"] = utc_now()
        if args.mr:
            item["mr"] = args.mr
        if args.commit:
            item["commit"] = args.commit
        if args.note:
            item["note"] = args.note
        data["items"][args.item_id] = item

    data = locked_update_state(state_path, _update)
    print(json.dumps(data["items"][args.item_id], ensure_ascii=False, indent=2))
    return 0


def is_merged_to_origin_master(repo: Path, item: dict[str, Any]) -> bool:
    commit = (item.get("commit") or "").strip()
    if not commit:
        branch = (item.get("branch") or "").strip()
        if branch:
            r = run_git(repo, ["rev-parse", "--verify", f"refs/heads/{branch}"], check=False)
            if r.returncode == 0:
                commit = r.stdout.strip()
    if not commit:
        return False
    run_git(repo, ["fetch", "origin", "master"], check=False)
    chk = run_git(repo, ["merge-base", "--is-ancestor", commit, "origin/master"], check=False)
    return chk.returncode == 0


def cmd_wait(args: argparse.Namespace) -> int:
    state_path = Path(args.state_file).expanduser().resolve()
    targets = [x.strip() for x in args.item_id.split(",") if x.strip()]
    if not targets:
        print("error: --item-id requires at least one id", file=sys.stderr)
        return 2
    repo = Path(args.repo).resolve() if args.repo else None
    if args.wait_merge and not repo:
        print("error: --wait-merge requires --repo", file=sys.stderr)
        return 2

    deadline = time.monotonic() + args.timeout
    last_fetch = 0.0
    fetch_interval = max(args.interval, 60)

    while True:
        data = read_state(state_path)
        items = data.get("items", {})
        blocked = [tid for tid in targets if items.get(tid, {}).get("status") == "blocked"]
        if blocked:
            print(
                json.dumps(
                    {"result": "blocked", "blocked": blocked, "items": {t: items.get(t) for t in targets}},
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 1

        all_done = all(items.get(tid, {}).get("status") == "done" for tid in targets)
        if all_done:
            if not args.wait_merge:
                print(
                    json.dumps(
                        {"result": "ready", "items": {t: items.get(t) for t in targets}},
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 0
            now = time.monotonic()
            if now - last_fetch >= fetch_interval:
                last_fetch = now
                assert repo is not None
                if all(is_merged_to_origin_master(repo, items[tid]) for tid in targets):
                    print(
                        json.dumps(
                            {"result": "merged_ready", "items": {t: items.get(t) for t in targets}},
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                    return 0

        if time.monotonic() >= deadline:
            print(
                json.dumps(
                    {"result": "timeout", "items": {t: items.get(t) for t in targets}},
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 3
        time.sleep(args.interval)


def cmd_status(args: argparse.Namespace) -> int:
    state_path = Path(args.state_file).expanduser().resolve()
    data = read_state(state_path)
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Multi-window plan orchestrator for Antigravity.")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("spawn", help="Create optional git worktree and launch a new conversation.")
    sp.add_argument("--repo", help="Path to git repository")
    sp.add_argument("--branch", help="New branch name to create")
    sp.add_argument("--base", default="origin/master", help="Base ref for new branch (default: origin/master)")
    sp.add_argument("--worktree-dir", help="Explicit worktree directory path")
    sp.add_argument("--plan-slug", help="Plan folder slug for default worktree placement")
    sp.add_argument("--no-worktree", action="store_true", help="Do not create a new git worktree")
    sp.add_argument("--no-fetch", action="store_true", help="Skip git fetch origin before adding worktree")
    sp.add_argument("--title", required=True, help="Visible title for the new conversation")
    sp.add_argument("--prompt-file", required=True, help="Prompt markdown file path, or '-' for stdin")
    sp.add_argument(
        "--model",
        default="inherit",
        help="Model+thinking ID (see `agy models`), tier alias, or 'inherit' to match current window (default: inherit, fallback: pro)",
    )
    sp.add_argument("--project-id", help="Override ANTIGRAVITY_PROJECT_ID")
    sp.add_argument("--environment-id", help="Optional Antigravity environmentId")
    sp.add_argument("--tags", help="Comma-separated conversation tags")
    sp.add_argument("--state-file", help="Shared pipeline state JSON path")
    sp.add_argument("--item-id", help="Item identifier in state file (e.g. mr1)")
    sp.add_argument("--dry-run", action="store_true", help="Print actions without creating worktree/window")
    sp.set_defaults(func=cmd_spawn)

    sg = sub.add_parser("signal", help="Mark a pipeline item done or blocked in shared state JSON.")
    sg.add_argument("--state-file", required=True)
    sg.add_argument("--item-id", required=True)
    sg.add_argument("--status", required=True, choices=["done", "blocked", "running"])
    sg.add_argument("--mr", help="MR URL or IID")
    sg.add_argument("--commit", help="Head commit SHA")
    sg.add_argument("--note", help="Short summary or blocker reason")
    sg.set_defaults(func=cmd_signal)

    wt = sub.add_parser("wait", help="Zero-token local watcher for serial handoff.")
    wt.add_argument("--state-file", required=True)
    wt.add_argument("--item-id", required=True, help="Single item ID or comma-separated IDs")
    wt.add_argument("--wait-merge", action="store_true", help="Also wait until commits are merged into origin/master")
    wt.add_argument("--repo", help="Git repository path (required with --wait-merge)")
    wt.add_argument("--interval", type=int, default=15, help="Local state check interval in seconds (default: 15)")
    wt.add_argument("--timeout", type=int, default=28800, help="Max wait seconds (default: 28800)")
    wt.set_defaults(func=cmd_wait)

    st = sub.add_parser("status", help="Print shared pipeline state JSON.")
    st.add_argument("--state-file", required=True)
    st.set_defaults(func=cmd_status)

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
