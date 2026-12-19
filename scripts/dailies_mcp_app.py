import argparse
import base64
import hashlib
import json
import mimetypes
from pathlib import Path
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import dailies_cli
import dailies_git
import dailies_github
import dailies_mcp_tools

APP_URI = "ui://dailies/board.html"
APP_MIME = "text/html;profile=mcp-app"
DEFAULT_HTML_PATH = SCRIPT_DIR.parent / "ui" / "mcp_app_board.html"
LOGO_PATH = SCRIPT_DIR.parent / "ui" / "logo.png"
ICON_PLACEHOLDER = "__GEORGE_BORDE_ICON_DATA_URL__"
MAX_MCP_IMAGE_BYTES = 2_500_000
MAX_MCP_RAW_BYTES = 2_900_000
STATE_ETAG_FILES = (
    "queue.json",
    "requests.json",
    "project.json",
    "red_marker_batch.json",
)


def compute_state_etag(dailies_root: Path) -> str:
    resolved_root = dailies_root.resolve()
    digest = hashlib.sha256()
    for filename in STATE_ETAG_FILES:
        file_path = resolved_root / filename
        try:
            st = file_path.stat()
            entry = f"{filename}:{st.st_mtime_ns}:{st.st_size}\n"
        except OSError:
            entry = f"{filename}:missing\n"
        digest.update(entry.encode("utf-8"))
    try:
        git_head_log = resolved_root.parent / ".git" / "logs" / "HEAD"
        if git_head_log.is_file():
            hst = git_head_log.stat()
            digest.update(f"git_head:{hst.st_mtime_ns}:{hst.st_size}\n".encode("utf-8"))
    except OSError:
        pass
    return digest.hexdigest()[:16]


def normalize_etag(value: str) -> str:
    cleaned = value.strip()
    if cleaned.startswith(("W/", "w/")):
        cleaned = cleaned[2:].strip()
    if len(cleaned) >= 2 and cleaned[0] == '"' and cleaned[-1] == '"':
        cleaned = cleaned[1:-1].strip()
    return cleaned


def etag_matches(raw_header: str, current_etag: str) -> bool:
    if not raw_header or not current_etag:
        return False
    for part in raw_header.split(","):
        token = normalize_etag(part)
        if token and (token == current_etag or token == "*"):
            return True
    return False


def render_app_html(html_path: Path) -> str:
    html_text = html_path.read_text(encoding="utf-8")
    if LOGO_PATH.is_file():
        b64 = base64.b64encode(LOGO_PATH.read_bytes()).decode("ascii")
        html_text = html_text.replace(ICON_PLACEHOLDER, f"data:image/png;base64,{b64}")
    return html_text


def build_state_payload(dailies_root: Path) -> dict:
    queue = dailies_cli.load_queue(dailies_root)
    return {
        "etag": compute_state_etag(dailies_root),
        "unchanged": False,
        "project_name": dailies_cli.get_project_name(dailies_root),
        "default_playtest_scene": dailies_cli.get_default_playtest_scene(dailies_root),
        "cli_path": (SCRIPT_DIR / "dailies_cli.py").resolve().as_posix(),
        "departments": dailies_cli.get_departments(dailies_root),
        "queue": queue,
        "counts": dailies_cli.compute_counts(queue),
        "batch_progress": dailies_cli.compute_batch_progress(queue),
        "latest_batch": dailies_cli.load_latest_batch(dailies_root),
        "pending_requests": dailies_cli.list_requests(dailies_root, status="pending"),
        "cache": dailies_cli.get_media_cache_stats(dailies_root),
        "github_sync_status": dailies_github.get_async_sync_status(),
        "git_metrics": dailies_git.get_cached_git_metrics(dailies_root),
        "dailies_root": dailies_root.resolve().as_posix(),
    }


def tool_definitions(dailies_root: Path | None = None) -> list[dict]:
    app_only_meta = {"ui": {"visibility": ["app"]}}
    return [
        {
            "name": "open_dailies_board",
            "title": "George Borde",
            "description": "Open George Borde (the Lucas Red-Marker Dailies Review Board UI) to review shots, draw red Sharpie markups, and dispatch revisions.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "department": {"type": "string"},
                    "status": {"type": "string"},
                },
            },
            "_meta": {
                "ui": {"resourceUri": APP_URI},
                "ui/resourceUri": APP_URI,
                "com.google.antigravity/ui": {
                    "entrypoints": [
                        {
                            "type": "aux_pane",
                            "title": "George Borde",
                            "hideFloatingComposer": True,
                        },
                        {
                            "type": "global",
                            "title": "George Borde",
                        },
                    ]
                },
            },
        },
        {
            "name": "app_get_state",
            "title": "Get Dailies State",
            "description": "Fetch the full dailies queue, department metadata, counts, and latest review batch.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "if_none_match": {"type": "string"},
                },
            },
            "_meta": app_only_meta,
        },
        {
            "name": "app_get_media",
            "title": "Get Dailies Media",
            "description": "Load a shot media file from .dailies as a base64 data URL or chunked binary stream.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "rel_path": {"type": "string"},
                    "chunked": {"type": "boolean"},
                    "offset": {"type": "number"},
                    "chunk_bytes": {"type": "number"},
                    "prefer_webm": {"type": "boolean"},
                },
                "required": ["rel_path"],
            },
            "_meta": app_only_meta,
        },
        {
            "name": "app_submit_request",
            "title": "Submit Director Request",
            "description": "Log a plain-English director feature request for Producer AI auto-triage.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                },
                "required": ["text"],
            },
            "_meta": app_only_meta,
        },
        {
            "name": "app_add_ticket",
            "title": "Add Dailies Ticket",
            "description": "Add a new department ticket to the dailies queue.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "department": {"type": "string"},
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                    "brief": {"type": "string"},
                    "branch": {"type": "string"},
                    "owner_paths": {"type": "array", "items": {"type": "string"}},
                    "parent_id": {"type": "string"},
                    "launch_scene": {"type": "string"},
                    "split_from": {"type": "string"},
                },
                "required": ["department", "title", "brief"],
            },
            "_meta": app_only_meta,
        },
        {
            "name": "app_submit_review",
            "title": "Submit Red-Marker Review Batch",
            "description": "Persist director verdicts, notes, and redline PNG overlays to .dailies.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "decisions": {
                        "type": "array",
                        "items": {"type": "object"},
                    },
                },
                "required": ["decisions"],
            },
            "_meta": app_only_meta,
        },
        {
            "name": "app_reset_verdict",
            "title": "Reset Ticket Verdict",
            "description": "Reopen a reviewed ticket back to in_review.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                },
                "required": ["id"],
            },
            "_meta": app_only_meta,
        },
        {
            "name": "app_seed_sample",
            "title": "Seed Sample Shot",
            "description": "Create and publish DEMO-01 sample GIF and 6-frame contact strip.",
            "inputSchema": {
                "type": "object",
                "properties": {},
            },
            "_meta": app_only_meta,
        },
        {
            "name": "app_sync_github",
            "title": "Sync GitHub Issues & Media",
            "description": "Pull dailies issues from GitHub and push ticket updates, takes, visuals, and redlines.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "pull": {"type": "boolean"},
                    "id": {"type": "string"},
                },
            },
            "_meta": app_only_meta,
        },
        {
            "name": "app_launch_godot",
            "title": "Launch Playtest in Godot",
            "description": "Launch a validated Godot playtest scene for a QA & Playtest card.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "scene": {"type": "string"},
                    "id": {"type": "string"},
                },
            },
            "_meta": app_only_meta,
        },
        {
            "name": "app_prune_cache",
            "title": "Prune Media Cache",
            "description": "Prune old superseded takes and legacy raw folders while preserving latest takes and redlines.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "max_mb": {"type": "number"},
                    "old_takes_days": {"type": "number"},
                    "dry_run": {"type": "boolean"},
                },
            },
            "_meta": app_only_meta,
        },
        {
            "name": "app_reconcile_git",
            "title": "Reconcile With Git",
            "description": "Check recent git commits for landed ticket IDs.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "limit": {"type": "number"},
                    "apply": {"type": "boolean"},
                    "include_closed": {"type": "boolean"},
                },
            },
            "_meta": app_only_meta,
        },
        {
            "name": "app_git_metrics",
            "title": "Get Git Metrics",
            "description": "Compute atomic vs bundled commit counts and per-ticket revert rates.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "limit": {"type": "number"},
                    "since": {"type": "string"},
                },
            },
            "_meta": app_only_meta,
        },
    ] + dailies_mcp_tools.model_tool_definitions(dailies_root)


def make_tool_result(text: str, structured: dict, is_error: bool = False) -> dict:
    return {
        "content": [{"type": "text", "text": text}],
        "structuredContent": structured,
        "isError": is_error,
    }


def resolve_safe_media(dailies_root: Path, rel_path: str) -> Path:
    resolved_root = dailies_root.resolve()
    cleaned = rel_path.strip().lstrip("/\\")
    if not cleaned:
        raise ValueError("rel_path cannot be empty.")
    candidate = (resolved_root / cleaned).resolve()
    if candidate == resolved_root or not candidate.is_relative_to(resolved_root):
        raise ValueError("Media path escapes dailies root.")
    if not candidate.is_file():
        raise FileNotFoundError(f"Media file not found: {rel_path}")
    return candidate


def handle_tool_call(name: str, args: dict, dailies_root: Path) -> dict:
    try:
        if name == "open_dailies_board":
            queue = dailies_cli.load_queue(dailies_root)
            counts = dailies_cli.compute_counts(queue)
            batch_progress = dailies_cli.compute_batch_progress(queue)
            dept_filter = str(args.get("department", "")).strip() or "all"
            status_filter = str(args.get("status", "")).strip() or "in_review"
            review_total = batch_progress.get("review_total", counts.get("in_review", 0))
            summary_text = (
                f"Opened George Borde: {review_total} in review, "
                f"{counts.get('revise', 0)} revise, {counts.get('approved', 0)} approved "
                f"({counts.get('total', 0)} total)."
            )
            return make_tool_result(
                summary_text,
                {
                    "counts": counts,
                    "filters": {"department": dept_filter, "status": status_filter},
                    "dailies_root": dailies_root.resolve().as_posix(),
                    "ticket_count": len(queue.get("tickets", [])),
                },
            )

        if name == "app_get_state":
            raw_if_none_match = args.get("if_none_match")
            candidate_etag = (
                str(raw_if_none_match).strip() if raw_if_none_match is not None else ""
            )
            if candidate_etag:
                current_etag = compute_state_etag(dailies_root)
                if normalize_etag(candidate_etag) == current_etag:
                    return make_tool_result(
                        "Unchanged.",
                        {"unchanged": True, "etag": current_etag},
                    )
            state = build_state_payload(dailies_root)
            return make_tool_result("Loaded dailies state.", state)

        if name == "app_get_media":
            rel_path = str(args.get("rel_path", ""))
            media_path = resolve_safe_media(dailies_root, rel_path)
            if bool(args.get("prefer_webm", False)) and media_path.suffix.lower() == ".mp4":
                webm_path = dailies_cli.ensure_webm_proxy(media_path)
                if webm_path is not None:
                    media_path = webm_path
            guessed, _ = mimetypes.guess_type(str(media_path))
            if media_path.suffix.lower() == ".webm":
                mime_type = "video/webm"
            else:
                mime_type = guessed or (
                    "video/mp4" if media_path.suffix.lower() == ".mp4" else "application/octet-stream"
                )
            file_size = media_path.stat().st_size
            if bool(args.get("chunked", False)):
                offset = max(0, int(args.get("offset") or 0))
                chunk_bytes = min(2_000_000, max(65_536, int(args.get("chunk_bytes") or 1_500_000)))
                with media_path.open("rb") as fh:
                    fh.seek(offset)
                    raw_chunk = fh.read(chunk_bytes)
                next_offset = offset + len(raw_chunk)
                return make_tool_result(
                    f"Chunk {offset}-{next_offset} of {rel_path}",
                    {
                        "ok": True,
                        "rel_path": rel_path,
                        "chunk_b64": base64.b64encode(raw_chunk).decode("ascii"),
                        "offset": offset,
                        "next_offset": next_offset,
                        "total_bytes": file_size,
                        "done": next_offset >= file_size,
                        "mime_type": mime_type,
                    },
                )
            if mime_type.startswith("image/") and file_size > MAX_MCP_IMAGE_BYTES:
                dailies_cli.optimize_media_file(media_path, max_bytes=MAX_MCP_IMAGE_BYTES)
                file_size = media_path.stat().st_size
            if file_size > MAX_MCP_RAW_BYTES:
                err_msg = (
                    f"Media file too large for MCP frame ({file_size / 1048576:.1f} MB > 2.8 MB); use chunked=true: {rel_path}"
                )
                return make_tool_result(
                    err_msg,
                    {"ok": False, "error": err_msg},
                    is_error=True,
                )
            b64 = base64.b64encode(media_path.read_bytes()).decode("ascii")
            return make_tool_result(
                f"Loaded {rel_path}",
                {
                    "ok": True,
                    "rel_path": rel_path,
                    "mime_type": mime_type,
                    "data_url": f"data:{mime_type};base64,{b64}",
                },
            )

        if name == "app_submit_request":
            req = dailies_cli.add_request(dailies_root, str(args.get("text", "")))
            state = build_state_payload(dailies_root)
            return make_tool_result(
                f"Logged request {req['id']}.",
                {"ok": True, "request": req, "state": state},
            )

        if name == "app_add_ticket":
            owners_raw = args.get("owner_paths")
            owners: list[str] | None = None
            if isinstance(owners_raw, list):
                owners = [str(item).strip() for item in owners_raw if str(item).strip()]
            elif isinstance(owners_raw, str) and owners_raw.strip():
                owners = [seg.strip() for seg in owners_raw.split(",") if seg.strip()]
            split_from = str(args.get("split_from", "")).strip()
            ticket = dailies_cli.add_ticket(
                dailies_root,
                ticket_id=str(args.get("id", "")),
                title=str(args.get("title", "")),
                department=str(args.get("department", "")),
                brief=str(args.get("brief", "")),
                branch=str(args.get("branch", "")),
                owner_paths=owners,
                parent_id=str(args.get("parent_id", "")),
                launch_scene=str(args.get("launch_scene", "")),
                split_from=split_from,
            )
            gh_sync = dailies_github.enqueue_auto_sync(
                dailies_root,
                [ticket["id"], split_from] if split_from else [ticket["id"]],
            )
            state = build_state_payload(dailies_root)
            refreshed = dailies_cli.find_ticket(state["queue"], ticket["id"])
            return make_tool_result(
                f"Created ticket {refreshed['id']}.",
                {"ok": True, "ticket": refreshed, "github_sync": gh_sync, "state": state},
            )

        if name == "app_submit_review":
            decisions = args.get("decisions", [])
            batch = dailies_cli.submit_review_batch(dailies_root, decisions)
            ids_to_sync: list[str] = []
            for item in batch.get("decisions", []):
                tid = str(item.get("id", "")).strip()
                if tid:
                    ids_to_sync.append(tid)
            for pid in batch.get("auto_updated_parents", []):
                pid_str = str(pid).strip()
                if pid_str:
                    ids_to_sync.append(pid_str)
            gh_syncs = dailies_github.enqueue_auto_sync(dailies_root, ids_to_sync)
            return make_tool_result(
                f"Submitted {len(batch['decisions'])} review decision(s).",
                {
                    "ok": True,
                    "batch": batch,
                    "github_sync": gh_syncs,
                    "state": build_state_payload(dailies_root),
                },
            )

        if name == "app_reset_verdict":
            ticket = dailies_cli.reset_verdict(dailies_root, str(args.get("id", "")))
            parent_id = str(ticket.get("parent_id", "")).strip()
            gh_sync = dailies_github.enqueue_auto_sync(
                dailies_root,
                [ticket["id"], parent_id] if parent_id else [ticket["id"]],
            )
            state = build_state_payload(dailies_root)
            refreshed = dailies_cli.find_ticket(state["queue"], ticket["id"])
            return make_tool_result(
                f"Reopened {refreshed['id']}.",
                {"ok": True, "ticket": refreshed, "github_sync": gh_sync, "state": state},
            )

        if name == "app_seed_sample":
            ticket = dailies_cli.seed_sample_shot(dailies_root)
            return make_tool_result(
                f"Seeded {ticket['id']}.",
                {"ok": True, "ticket": ticket, "state": build_state_payload(dailies_root)},
            )

        if name == "app_sync_github":
            pull_flag = bool(args.get("pull", True))
            target_id = str(args.get("id", ""))
            summary = dailies_github.sync_all(dailies_root, pull=pull_flag, ticket_id=target_id)
            return make_tool_result(
                f"Synced GitHub ({summary.get('repo', '')}).",
                {
                    "ok": summary.get("ok", False),
                    "summary": summary,
                    "state": build_state_payload(dailies_root),
                },
            )

        if name == "app_launch_godot":
            scene_arg = str(args.get("scene", ""))
            ticket_arg = str(args.get("id", ""))
            res = dailies_cli.launch_godot_scene(
                dailies_root,
                scene=scene_arg,
                ticket_id=ticket_arg,
            )
            return make_tool_result(
                f"Launched Godot ({res['scene']}).",
                res,
            )

        if name == "app_prune_cache":
            raw_mb = args.get("max_mb")
            raw_days = args.get("old_takes_days")
            res = dailies_cli.prune_media_cache(
                dailies_root,
                max_mb=float(raw_mb) if raw_mb not in (None, "") else None,
                old_takes_days=float(raw_days) if raw_days not in (None, "") else None,
                dry_run=bool(args.get("dry_run", False)),
            )
            res["state"] = build_state_payload(dailies_root)
            return make_tool_result(f"Pruned {res['freed_mb']} MB.", res)

        if name == "app_reconcile_git":
            res = dailies_cli.reconcile_git_commits(
                dailies_root,
                limit=int(args.get("limit") or 100),
                apply=bool(args.get("apply", False)),
                include_closed=bool(args.get("include_closed", False)),
            )
            res["state"] = build_state_payload(dailies_root)
            return make_tool_result(
                f"Scanned {res.get('checked_commits', 0)} commits; {len(res.get('matches', []))} match(es).",
                res,
                is_error=not bool(res.get("ok", False)),
            )

        if name == "app_git_metrics":
            res = dailies_cli.compute_git_metrics(
                dailies_root,
                limit=int(args.get("limit") or 500),
                since_commit=str(args.get("since") or ""),
            )
            res["state"] = build_state_payload(dailies_root)
            return make_tool_result("Computed git metrics.", res)

        model_result = dailies_mcp_tools.handle_model_tool(name, args, dailies_root)
        if model_result is not None:
            return model_result

        return make_tool_result(
            f"Unknown tool: {name}",
            {"ok": False, "error": f"Unknown tool: {name}"},
            is_error=True,
        )
    except (ValueError, KeyError, FileNotFoundError, RuntimeError) as exc:
        return make_tool_result(
            str(exc),
            {"ok": False, "error": str(exc)},
            is_error=True,
        )


def dispatch_request(msg: dict, dailies_root: Path, html_path: Path) -> dict | None:
    if "id" not in msg:
        return None
    req_id = msg["id"]
    method = str(msg.get("method", ""))
    params = msg.get("params") or {}

    if method == "initialize":
        client_proto = str(params.get("protocolVersion") or "2025-03-26")
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": client_proto,
                "capabilities": {
                    "tools": {},
                    "resources": {},
                },
                "serverInfo": {
                    "name": "george-borde",
                    "version": "1.0.0",
                },
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "resources/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "resources": [
                    {
                        "uri": APP_URI,
                        "name": "George Borde",
                        "description": "Interactive Lucas Red-Marker Review Board",
                        "mimeType": APP_MIME,
                        "_meta": {"ui": {"prefersBorder": False}},
                    }
                ]
            },
        }

    if method == "resources/read":
        uri = str(params.get("uri", ""))
        if uri != APP_URI:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": f"Unknown resource URI: {uri}"},
            }
        html_text = render_app_html(html_path)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "contents": [
                    {
                        "uri": APP_URI,
                        "mimeType": APP_MIME,
                        "text": html_text,
                        "_meta": {"ui": {"prefersBorder": False}},
                    }
                ]
            },
        }

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": tool_definitions(dailies_root)},
        }

    if method == "tools/call":
        tool_name = str(params.get("name", ""))
        tool_args = params.get("arguments") or {}
        if not isinstance(tool_args, dict):
            tool_args = {}
        result = handle_tool_call(tool_name, tool_args, dailies_root)
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio(dailies_root: Path, html_path: Path) -> None:
    dailies_cli.ensure_dailies_root(dailies_root)
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            err = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(err) + "\n")
            sys.stdout.flush()
            continue

        if not isinstance(msg, dict):
            continue
        response = dispatch_request(msg, dailies_root, html_path)
        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()


def main() -> int:
    parser = argparse.ArgumentParser(prog="dailies_mcp_app")
    parser.add_argument("--root", default="")
    parser.add_argument("--html", default="")
    args = parser.parse_args()
    root = Path(args.root).resolve() if args.root else dailies_cli.default_dailies_root()
    html_path = Path(args.html).resolve() if args.html else DEFAULT_HTML_PATH
    serve_stdio(root, html_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
