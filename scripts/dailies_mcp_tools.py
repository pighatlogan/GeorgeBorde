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
    split_from = str(refreshed.get("split_from", "")).strip()
    gh_sync = None
    if not no_github:
        ids_to_sync = [ticket_id]
        if parent_id:
            ids_to_sync.append(parent_id)
        if split_from:
            ids_to_sync.append(split_from)
        gh_sync = dailies_github.enqueue_auto_sync(dailies_root, ids_to_sync)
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
                    "video": {"type": "string", "description": "Path to looping MP4 video file (absolute or workspace-relative)."},
                    "slomo_video": {"type": "string", "description": "Path to slow-motion MP4 video file (absolute or workspace-relative)."},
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
                    "variants": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "Optional list of A/B/C/D variants: [{key, label, media, kind, note}].",
                    },
                    "checks": {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                        "description": f"Verification check results keyed by ({check_keys}) with values pass, fail, warn, or skip.",
                    },
                    "wistar_report": {
                        "type": "object",
                        "description": "Optional Wistar bot playtest report summary and findings.",
                    },
                    "wistar_map": {
                        "type": "string",
                        "description": "Optional path to Wistar top-down coverage map PNG.",
                    },
                    "wistar_payload": {
                        "type": "string",
                        "description": "Optional path to Wistar gborde_payload.json (auto-populates wistar_report, wistar_map, and checks.wistar).",
                    },
                    "commit": {
                        "type": "string",
                        "description": "Optional git commit SHA to attach to this take (otherwise auto-detected by ticket ID).",
                    },
                    "auto_commit": {
                        "type": "boolean",
                        "description": "If true, stage and commit the ticket's owned dirty files as a single-ticket commit before publishing.",
                    },
                    "commit_paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional explicit repo paths to commit as this ticket's single-ticket commit before publishing.",
                    },
                    "allow_uncommitted": {
                        "type": "boolean",
                        "description": "Escape hatch to skip the dirty-owned-files / missing-commit check when no repo commit applies.",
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
                    "split_from": {
                        "type": "string",
                        "description": "Optional source ticket ID that this ticket was split from (links split_into on the source ticket and clears it from next_work).",
                    },
                    "wistar_evidence": {
                        "type": "object",
                        "description": "Optional structured Wistar finding metadata.",
                    },
                    "wistar_map": {"type": "string", "description": "Optional Wistar coverage map PNG path to attach as evidence."},
                    "wistar_gif": {"type": "string", "description": "Optional Wistar repro GIF path to attach as evidence."},
                    "wistar_video": {"type": "string", "description": "Optional Wistar full_run.mp4 path to attach as evidence."},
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
            "description": "Record a director verdict (approve, revise, split, or kill) on a ticket and auto-sync to GitHub unless no_github is true.",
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
                    "picked_variant": {"type": "string", "description": "Optional selected variant key (e.g. A, B, C) for multi-variant takes."},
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
            "description": "List pending dailies tickets ordered by priority (split -> oldest revise (FIFO) -> queued) with director notes and redline paths. Use wave_plan (with claim=true) to select disjoint lanes and transition them into cooking.",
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
            "name": "wave_plan",
            "title": "Plan or Claim Next Dailies Wave",
            "description": "Plan the next disjoint-lane cooking wave (prioritizing split and oldest revise tickets before queued backlog) and optionally claim selected tickets into active cooking status.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "wip_cap": {
                        "type": "number",
                        "description": "Max in-review tickets before passive queued backlog is deferred (default 5; revise/split always pass).",
                    },
                    "max_wave": {
                        "type": "number",
                        "description": "Maximum number of disjoint-lane tickets to select (default 4).",
                    },
                    "include_codebase": {
                        "type": "boolean",
                        "description": "Optional override to include codebase tickets outside the 2 AM - 7 AM window.",
                    },
                    "claim": {
                        "type": "boolean",
                        "description": "When true, atomically transition selected revise/queued tickets into cooking status.",
                    },
                    "no_github": {
                        "type": "boolean",
                        "description": "Skip automatic GitHub sync for claimed tickets when true.",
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
        {
            "name": "prune_cache",
            "title": "Prune George Borde Media Cache",
            "description": "Prune superseded takes from approved/killed tickets and legacy raw media directories while preserving latest takes and redlines.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "max_mb": {"type": "number", "description": "Target media cache ceiling in MB (default 1024)."},
                    "old_takes_days": {"type": "number", "description": "Age threshold in days for superseded takes (default 14)."},
                    "dry_run": {"type": "boolean", "description": "Preview reclaimable files without deleting when true."},
                },
            },
        },
        {
            "name": "reconcile_git",
            "title": "Reconcile Queue With Git Commits",
            "description": "Scan recent git commits for ticket IDs and report (or annotate with apply=true) queued/open tickets already referenced on main.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "limit": {"type": "number", "description": "Number of recent commits to scan (default 100)."},
                    "apply": {"type": "boolean", "description": "Persist landed_commit metadata onto matching tickets when true."},
                    "include_closed": {"type": "boolean", "description": "Also scan and backfill approved/killed/revise tickets when true."},
                },
            },
        },
        {
            "name": "commit_ticket",
            "title": "Commit Atomic Ticket Changes",
            "description": "Stage and commit only this ticket's dirty files as a single-ticket commit (<ID> (Take N): <summary>) and record landed_commit.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Ticket ID (e.g. CMBT-01)."},
                    "summary": {"type": "string", "description": "Concise commit summary (never include other ticket IDs)."},
                    "paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional explicit file/directory paths relative to repo root; defaults to ticket owner_paths.",
                    },
                    "allow_unowned": {
                        "type": "boolean",
                        "description": "Allow explicit paths even if they fall inside another cooking ticket's owner_paths.",
                    },
                    "no_github": {"type": "boolean", "description": "Skip automatic GitHub sync when true."},
                },
                "required": ["id"],
            },
        },
        {
            "name": "revert_ticket",
            "title": "Revert Ticket Commits",
            "description": "Safely git-revert active single-ticket commit(s) for a ticket, mark it reverted in queue.json, and record revert metrics.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Ticket ID to revert."},
                    "reason": {"type": "string", "description": "Reason for reverting this ticket."},
                    "sha": {"type": "string", "description": "Optional specific commit SHA to revert (refuses bundled multi-ticket commits)."},
                    "no_github": {"type": "boolean", "description": "Skip automatic GitHub sync when true."},
                },
                "required": ["id"],
            },
        },
        {
            "name": "git_metrics",
            "title": "Get Git Commit & Revert Metrics",
            "description": "Compute atomic vs bundled commit counts and per-ticket/per-commit revert rates across repository history and since atomic_commits_since.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "limit": {"type": "number", "description": "Max commits to inspect per window (default 500)."},
                    "since": {"type": "string", "description": "Optional commit SHA overriding atomic_commits_since."},
                },
            },
        },
    ]


def handle_model_tool(name: str, args: dict, dailies_root: Path) -> dict | None:
    if name == "publish_take":
        raw_stills = parse_str_list(args.get("stills"))
        resolved_stills = [resolve_media_input(dailies_root, path) for path in raw_stills] if raw_stills else None
        raw_audio = parse_str_list(args.get("audio"))
        resolved_audio = [resolve_media_input(dailies_root, path) for path in raw_audio] if raw_audio else None
        raw_wistar_rep = args.get("wistar_report")
        wistar_report_obj = raw_wistar_rep if isinstance(raw_wistar_rep, dict) else None
        raw_variants = args.get("variants")
        variants_list = raw_variants if isinstance(raw_variants, list) else None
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
            wistar_report=wistar_report_obj,
            wistar_map_path=resolve_media_input(dailies_root, args.get("wistar_map")),
            video_path=resolve_media_input(dailies_root, args.get("video")),
            slomo_video_path=resolve_media_input(dailies_root, args.get("slomo_video")),
            variants=variants_list,
            wistar_payload_path=resolve_media_input(dailies_root, args.get("wistar_payload")),
            commit=str(args.get("commit") or ""),
            auto_commit=bool(args.get("auto_commit", False)),
            commit_paths=parse_str_list(args.get("commit_paths"), allow_csv=True),
            allow_uncommitted=bool(args.get("allow_uncommitted", False)),
        )
        return _sync_and_reload(dailies_root, ticket["id"], bool(args.get("no_github", False)))

    if name == "add_ticket":
        owners = parse_str_list(args.get("owner_paths"), allow_csv=True)
        raw_ev = args.get("wistar_evidence")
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
            split_from=str(args.get("split_from") or ""),
            wistar_evidence=raw_ev if isinstance(raw_ev, dict) else None,
            wistar_map_path=resolve_media_input(dailies_root, args.get("wistar_map")),
            wistar_gif_path=resolve_media_input(dailies_root, args.get("wistar_gif")),
            wistar_video_path=resolve_media_input(dailies_root, args.get("wistar_video")),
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
            picked_variant=str(args.get("picked_variant") or ""),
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

    if name == "wave_plan":
        include_cb = bool(args["include_codebase"]) if "include_codebase" in args else None
        res = dailies_cli.compute_wave_plan(
            dailies_root,
            wip_cap=int(args.get("wip_cap") or 5),
            max_wave=int(args.get("max_wave") or 4),
            include_codebase=include_cb,
            claim=bool(args.get("claim", False)),
        )
        if res.get("claimed_ids") and not bool(args.get("no_github", False)):
            res["github_sync"] = dailies_github.enqueue_auto_sync(
                dailies_root, list(res["claimed_ids"])
            )
        return make_json_result(res)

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

    if name == "prune_cache":
        raw_mb = args.get("max_mb")
        raw_days = args.get("old_takes_days")
        res = dailies_cli.prune_media_cache(
            dailies_root,
            max_mb=float(raw_mb) if raw_mb not in (None, "") else None,
            old_takes_days=float(raw_days) if raw_days not in (None, "") else None,
            dry_run=bool(args.get("dry_run", False)),
        )
        return make_json_result(res)

    if name == "reconcile_git":
        res = dailies_cli.reconcile_git_commits(
            dailies_root,
            limit=int(args.get("limit") or 100),
            apply=bool(args.get("apply", False)),
            include_closed=bool(args.get("include_closed", False)),
        )
        return make_json_result(res, is_error=not bool(res.get("ok", False)))

    if name == "commit_ticket":
        res = dailies_cli.commit_ticket(
            dailies_root,
            ticket_id=str(args.get("id") or ""),
            summary=str(args.get("summary") or ""),
            paths=parse_str_list(args.get("paths"), allow_csv=True),
            allow_unowned=bool(args.get("allow_unowned", False)),
        )
        sync_res = _sync_and_reload(dailies_root, res["id"], bool(args.get("no_github", False)))
        res["ticket"] = sync_res["structuredContent"]["ticket"]
        res["github_sync"] = sync_res["structuredContent"]["github_sync"]
        return make_json_result(res)

    if name == "revert_ticket":
        res = dailies_cli.revert_ticket(
            dailies_root,
            ticket_id=str(args.get("id") or ""),
            reason=str(args.get("reason") or ""),
            sha=str(args.get("sha") or ""),
        )
        sync_res = _sync_and_reload(dailies_root, res["id"], bool(args.get("no_github", False)))
        res["ticket"] = sync_res["structuredContent"]["ticket"]
        res["github_sync"] = sync_res["structuredContent"]["github_sync"]
        return make_json_result(res)

    if name == "git_metrics":
        res = dailies_cli.compute_git_metrics(
            dailies_root,
            limit=int(args.get("limit") or 500),
            since_commit=str(args.get("since") or ""),
        )
        return make_json_result(res)

    return None
