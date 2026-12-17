import json
from pathlib import Path

import dailies_cli
import dailies_github


def make_json_result(payload: dict, is_error: bool = False) -> dict:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
        "structuredContent": payload,
        "isError": is_error,
    }


def parse_str_list(raw: object, allow_csv: bool = False) -> list[str] | None:
    if raw is None:
        return None
    if isinstance(raw, list):
        items = [str(item).strip() for item in raw if str(item).strip()]
        return items or None
    if isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned:
            return None
        if allow_csv:
            items = [seg.strip() for seg in cleaned.split(",") if seg.strip()]
            return items or None
        return [cleaned]
    raise ValueError("Expected a list of strings.")


def parse_checks_arg(raw: object) -> dict[str, str] | None:
    if raw is None:
        return None
    if isinstance(raw, dict):
        return {str(key).strip(): str(val).strip() for key, val in raw.items()}
    if isinstance(raw, list):
        return dailies_cli.parse_checks([str(item) for item in raw])
    raise ValueError("Expected 'checks' to be an object mapping check names to statuses or a list of key=value strings.")


def resolve_media_input(dailies_root: Path, raw_path: object) -> str:
    if raw_path is None:
        return ""
    cleaned = str(raw_path).strip()
    if not cleaned:
        return ""
    candidate = Path(cleaned).expanduser()
    if candidate.is_absolute():
        return str(candidate)
    workspace_root = dailies_root.resolve().parent
    return str((workspace_root / candidate).resolve())


def maybe_sync_ticket(dailies_root: Path, ticket_id: str, no_github: bool) -> dict | None:
    if no_github:
        return None
    return dailies_github.try_auto_sync_ticket(dailies_root, ticket_id)


def _sync_and_reload(dailies_root: Path, ticket_id: str, no_github: bool) -> dict:
    refreshed = dailies_cli.find_ticket(dailies_cli.load_queue(dailies_root), ticket_id)
    parent_id = str(refreshed.get("parent_id", "")).strip()
    gh_sync = maybe_sync_ticket(dailies_root, ticket_id, no_github)
    if parent_id and not no_github:
        maybe_sync_ticket(dailies_root, parent_id, False)
    refreshed = dailies_cli.find_ticket(dailies_cli.load_queue(dailies_root), ticket_id)
    return make_json_result({"ok": True, "ticket": refreshed, "github_sync": gh_sync})


def model_tool_definitions(dailies_root: Path | None = None) -> list[dict]:
    check_keys = ", ".join(dailies_cli.CHECK_KEYS)
    return [
        {
            "name": "publish_take",
            "title": "Publish Dailies Take",
            "description": "Publish a new visual take for a ticket (copying GIF, slow-mo, contact strip, and stills into .dailies/shots), set status to in_review, and sync to GitHub unless no_github is true.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Ticket ID (e.g. VFX-05)."},
                    "summary": {"type": "string", "description": "Take summary describing changes and visual checks."},
                    "gif": {"type": "string", "description": "Path to looping GIF file (absolute or workspace-relative)."},
                    "slomo": {"type": "string", "description": "Path to slow-motion GIF file (absolute or workspace-relative)."},
                    "strip": {"type": "string", "description": "Path to contact strip PNG file (absolute or workspace-relative)."},
                    "stills": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional list of still image paths (absolute or workspace-relative).",
                    },
                    "audio": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional list of audio clip paths (.wav/.ogg/.mp3, absolute or workspace-relative).",
                    },
                    "checks": {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                        "description": f"Verification check results keyed by ({check_keys}) with values pass, fail, or skip.",
                    },
                    "no_github": {"type": "boolean", "description": "Skip automatic GitHub sync when true."},
                },
                "required": ["id", "summary"],
            },
        },
        {
            "name": "add_ticket",
            "title": "Add Dailies Ticket",
            "description": "Create a new department ticket in the dailies queue and auto-sync to GitHub unless no_github is true.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "department": {
                        "type": "string",
                        "enum": list(dailies_cli.get_departments(dailies_root).keys()),
                        "description": "Owning studio department.",
                    },
                    "title": {"type": "string", "description": "Concise ticket title."},
                    "brief": {"type": "string", "description": "Director brief and acceptance criteria."},
                    "id": {"type": "string", "description": "Optional explicit ticket ID; auto-generated if omitted."},
                    "branch": {"type": "string", "description": "Optional working branch name."},
                    "owner_paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Disjoint owned file/directory prefixes.",
                    },
                    "parent_id": {"type": "string", "description": "Optional parent Milestone QA ticket ID."},
                    "launch_scene": {"type": "string", "description": "Optional Godot scene path (res://...tscn) for playtest cards."},
                    "no_github": {"type": "boolean", "description": "Skip automatic GitHub sync when true."},
                },
                "required": ["department", "title", "brief"],
            },
        },
        {
            "name": "set_status",
            "title": "Set Dailies Ticket Status",
            "description": "Update a ticket's workflow status (and optionally branch), then auto-sync to GitHub unless no_github is true.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Ticket ID."},
                    "status": {
                        "type": "string",
                        "enum": list(dailies_cli.VALID_STATUSES),
                        "description": "New ticket status.",
                    },
                    "branch": {"type": "string", "description": "Optional branch name to attach to the ticket."},
                    "implemented": {
                        "type": "boolean",
                        "description": "Optional flag marking whether a codebase ticket has actually been implemented in the repo.",
                    },
                    "no_github": {"type": "boolean", "description": "Skip automatic GitHub sync when true."},
                },
                "required": ["id", "status"],
            },
        },
        {
            "name": "apply_verdict",
            "title": "Apply Dailies Verdict",
            "description": "Record a director verdict (approve, approve_tweak, revise, or kill) on a ticket and auto-sync to GitHub unless no_github is true.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Ticket ID."},
                    "verdict": {
                        "type": "string",
                        "enum": list(dailies_cli.VERDICT_TO_STATUS.keys()),
                        "description": "Director verdict.",
                    },
                    "note": {"type": "string", "description": "Optional director note."},
                    "redline": {"type": "string", "description": "Optional relative path inside .dailies to a redline PNG."},
                    "source_media": {"type": "string", "description": "Optional source media identifier that was annotated."},
                    "no_github": {"type": "boolean", "description": "Skip automatic GitHub sync when true."},
                },
                "required": ["id", "verdict"],
            },
        },
        {
            "name": "reset_verdict",
            "title": "Reset Dailies Verdict",
            "description": "Clear the latest director verdict and reopen the ticket to in_review (or queued if no takes exist).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Ticket ID."},
                    "no_github": {"type": "boolean", "description": "Skip automatic GitHub sync when true."},
                },
                "required": ["id"],
            },
        },
        {
            "name": "next_work",
            "title": "Get Next Dailies Work",
            "description": "List pending dailies tickets ordered by priority (revise -> approved_tweak -> queued) with director notes and redline paths.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "department": {
                        "type": "string",
                        "description": "Optional department filter; empty string returns all departments.",
                    },
                    "include_codebase": {
                        "type": "boolean",
                        "description": "Optional override to include codebase tickets outside the 2 AM - 7 AM window.",
                    },
                },
            },
        },
        {
            "name": "list_tickets",
            "title": "List Dailies Tickets",
            "description": "List dailies queue counts and tickets, optionally filtered by status and/or department.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "description": "Optional status filter."},
                    "department": {"type": "string", "description": "Optional department filter."},
                },
            },
        },
        {
            "name": "export_carousel",
            "title": "Export Dailies Carousel",
            "description": "Generate markdown carousel blocks for all tickets currently in in_review.",
            "inputSchema": {
                "type": "object",
                "properties": {},
            },
        },
        {
            "name": "sync_github",
            "title": "Sync Dailies With GitHub",
            "description": "Pull new dailies issues from GitHub (unless pull is false) and push local tickets, takes, media, and verdicts.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "pull": {"type": "boolean", "description": "Whether to pull open dailies issues from GitHub first (default true)."},
                    "id": {"type": "string", "description": "Optional single ticket ID to sync (skips pulling new issues)."},
                },
            },
        },
        {
            "name": "github_setup",
            "title": "Setup Dailies GitHub Sync",
            "description": "Create dailies labels and the dailies-media branch via GitHub API and enable GitHub sync in .dailies/queue.json.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "repo": {"type": "string", "description": "Optional owner/repo slug; auto-detected from git origin if omitted."},
                    "media_branch": {"type": "string", "description": "Branch name for uploaded media (default dailies-media)."},
                },
            },
        },
        {
            "name": "seed_sample",
            "title": "Seed Sample Dailies Shot",
            "description": "Create and publish DEMO-01 sample GIF and 6-frame contact strip locally.",
            "inputSchema": {
                "type": "object",
                "properties": {},
            },
        },
        {
            "name": "list_requests",
            "title": "List Director Requests",
            "description": "List plain-English director feature requests, optionally filtered by status (e.g. pending or triaged).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "description": "Optional status filter (pending or triaged)."},
                },
            },
        },
        {
            "name": "resolve_request",
            "title": "Resolve Director Request",
            "description": "Mark a director request as triaged and attach the created atomic ticket IDs.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Request ID (e.g. REQ-01)."},
                    "ticket_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Ticket IDs created from this request.",
                    },
                    "note": {"type": "string", "description": "Optional triage summary note."},
                },
                "required": ["id"],
            },
        },
    ]


def handle_model_tool(name: str, args: dict, dailies_root: Path) -> dict | None:
    if name == "publish_take":
        raw_stills = parse_str_list(args.get("stills"))
        resolved_stills = [resolve_media_input(dailies_root, path) for path in raw_stills] if raw_stills else None
        raw_audio = parse_str_list(args.get("audio"))
        resolved_audio = [resolve_media_input(dailies_root, path) for path in raw_audio] if raw_audio else None
        ticket = dailies_cli.publish_take(
            dailies_root,
            ticket_id=str(args.get("id") or ""),
            summary=str(args.get("summary") or ""),
            gif_path=resolve_media_input(dailies_root, args.get("gif")),
            slomo_path=resolve_media_input(dailies_root, args.get("slomo")),
            strip_path=resolve_media_input(dailies_root, args.get("strip")),
            still_paths=resolved_stills,
            checks=parse_checks_arg(args.get("checks")),
            audio_paths=resolved_audio,
        )
        return _sync_and_reload(dailies_root, ticket["id"], bool(args.get("no_github", False)))

    if name == "add_ticket":
        owners = parse_str_list(args.get("owner_paths"), allow_csv=True)
        ticket = dailies_cli.add_ticket(
            dailies_root,
            ticket_id=str(args.get("id") or ""),
            title=str(args.get("title") or ""),
            department=str(args.get("department") or ""),
            brief=str(args.get("brief") or ""),
            branch=str(args.get("branch") or ""),
            owner_paths=owners,
            parent_id=str(args.get("parent_id") or ""),
            launch_scene=str(args.get("launch_scene") or ""),
        )
        return _sync_and_reload(dailies_root, ticket["id"], bool(args.get("no_github", False)))

    if name == "set_status":
        impl_flag = bool(args["implemented"]) if "implemented" in args else None
        ticket = dailies_cli.set_status(
            dailies_root,
            ticket_id=str(args.get("id") or ""),
            status=str(args.get("status") or ""),
            branch=str(args.get("branch") or ""),
            implemented=impl_flag,
        )
        return _sync_and_reload(dailies_root, ticket["id"], bool(args.get("no_github", False)))

    if name == "apply_verdict":
        ticket = dailies_cli.apply_verdict(
            dailies_root,
            ticket_id=str(args.get("id") or ""),
            verdict=str(args.get("verdict") or ""),
            note=str(args.get("note") or ""),
            redline_path=str(args.get("redline") or ""),
            source_media=str(args.get("source_media") or ""),
        )
        return _sync_and_reload(dailies_root, ticket["id"], bool(args.get("no_github", False)))

    if name == "reset_verdict":
        ticket = dailies_cli.reset_verdict(dailies_root, str(args.get("id") or ""))
        return _sync_and_reload(dailies_root, ticket["id"], bool(args.get("no_github", False)))

    if name == "next_work":
        include_cb = bool(args["include_codebase"]) if "include_codebase" in args else None
        items = dailies_cli.get_next_work(
            dailies_root,
            department=str(args.get("department") or ""),
            include_codebase=include_cb,
        )
        return make_json_result({"ok": True, "count": len(items), "items": items})

    if name == "list_tickets":
        status_filter = str(args.get("status") or "").strip()
        dept_filter = str(args.get("department") or "").strip()
        if status_filter and status_filter not in dailies_cli.VALID_STATUSES:
            valid = ", ".join(dailies_cli.VALID_STATUSES)
            raise ValueError(f"Invalid status '{status_filter}'. Expected one of: {valid}")
        if dept_filter:
            dailies_cli.validate_department(dept_filter, dailies_root)
        data = dailies_cli.load_queue(dailies_root)
        tickets = data["tickets"]
        if status_filter:
            tickets = [t for t in tickets if t.get("status") == status_filter]
        if dept_filter:
            tickets = [t for t in tickets if t.get("department") == dept_filter]
        return make_json_result({"ok": True, "counts": dailies_cli.compute_counts(data), "tickets": tickets})

    if name == "export_carousel":
        markdown = dailies_cli.build_carousel_markdown(dailies_root)
        return {
            "content": [{"type": "text", "text": markdown}],
            "structuredContent": {"ok": True, "markdown": markdown},
            "isError": False,
        }

    if name == "sync_github":
        pull_flag = bool(args.get("pull", True))
        target_id = str(args.get("id") or "")
        summary = dailies_github.sync_all(dailies_root, pull=pull_flag, ticket_id=target_id)
        return make_json_result(summary, is_error=not bool(summary.get("ok", False)))

    if name == "github_setup":
        repo = str(args.get("repo") or "")
        media_branch = str(args.get("media_branch") or "dailies-media").strip() or "dailies-media"
        result = dailies_github.setup_github(dailies_root, repo=repo, media_branch=media_branch)
        return make_json_result(result)

    if name == "seed_sample":
        ticket = dailies_cli.seed_sample_shot(dailies_root)
        return make_json_result({"ok": True, "ticket": ticket})

    if name == "list_requests":
        status_filter = str(args.get("status") or "").strip()
        items = dailies_cli.list_requests(dailies_root, status=status_filter)
        return make_json_result({"ok": True, "requests": items})

    if name == "resolve_request":
        req_id = str(args.get("id") or "")
        ticket_ids = parse_str_list(args.get("ticket_ids"), allow_csv=True)
        note = str(args.get("note") or "")
        req = dailies_cli.resolve_request(dailies_root, req_id=req_id, ticket_ids=ticket_ids, note=note)
        return make_json_result({"ok": True, "request": req})

    return None
