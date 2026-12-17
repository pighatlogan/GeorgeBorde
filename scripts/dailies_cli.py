import argparse
import base64
from datetime import datetime, timezone
import fnmatch
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import zlib

HASH_CHAR = chr(35)

DEPARTMENTS = {
    "general": {
        "label": "General",
        "prefix": "GEN",
        "color": f"{HASH_CHAR}38bdf8",
        "default_owners": [],
    },
    "gameplay": {
        "label": "Gameplay",
        "prefix": "GAME",
        "color": f"{HASH_CHAR}fb7185",
        "default_owners": [],
    },
    "art": {
        "label": "Art & Visuals",
        "prefix": "ART",
        "color": f"{HASH_CHAR}34d399",
        "default_owners": [],
    },
    "ui": {
        "label": "UI & UX",
        "prefix": "UI",
        "color": f"{HASH_CHAR}c084fc",
        "default_owners": [],
    },
    "audio": {
        "label": "Audio",
        "prefix": "AUD",
        "color": f"{HASH_CHAR}fb923c",
        "default_owners": [],
    },
    "qa": {
        "label": "QA & Playtest",
        "prefix": "QA",
        "color": f"{HASH_CHAR}f5b841",
        "default_owners": [],
    },
    "codebase": {
        "label": "Codebase",
        "prefix": "CODE",
        "color": f"{HASH_CHAR}2dd4bf",
        "default_owners": [],
    },
}

VALID_STATUSES = (
    "queued",
    "cooking",
    "in_review",
    "revise",
    "approved",
    "approved_tweak",
    "killed",
)

VERDICT_TO_STATUS = {
    "approve": "approved",
    "approve_tweak": "approved_tweak",
    "revise": "revise",
    "kill": "killed",
}

CHECK_KEYS = ("gdformat", "gdlint", "headless", "gut", "self_critique")

CODEBASE_WINDOW_START_HOUR = 2
CODEBASE_WINDOW_END_HOUR = 7
MAX_BOARD_MEDIA_BYTES = 2_500_000

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_DATA_URL_PREFIX = "data:image/png;base64,"


def is_in_codebase_window(now_local: datetime | None = None) -> bool:
    current = now_local if now_local is not None else datetime.now().astimezone()
    return CODEBASE_WINDOW_START_HOUR <= current.hour < CODEBASE_WINDOW_END_HOUR


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def default_dailies_root() -> Path:
    env_root = os.environ.get("GEORGE_BORDE_ROOT") or os.environ.get("DAILIES_ROOT")
    if env_root and env_root.strip():
        return Path(env_root.strip()).expanduser().resolve()
    return (Path.cwd() / ".dailies").resolve()


def load_project_config(root: Path | None = None) -> dict:
    if root is None:
        return {}
    cfg_path = root.resolve() / "project.json"
    if not cfg_path.is_file():
        return {}
    try:
        parsed = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def get_project_name(root: Path | None = None) -> str:
    cfg = load_project_config(root)
    name = str(cfg.get("project_name", "")).strip()
    if name:
        return name
    if root is not None:
        parent_name = root.resolve().parent.name.strip()
        if parent_name:
            return parent_name
    return "Studio"


def get_default_playtest_scene(root: Path | None = None) -> str:
    cfg = load_project_config(root)
    return str(cfg.get("default_playtest_scene", "")).strip()


def get_departments(root: Path | None = None) -> dict:
    cfg = load_project_config(root)
    depts = cfg.get("departments")
    if isinstance(depts, dict) and depts:
        return depts
    return DEPARTMENTS


def ensure_dailies_root(root: Path) -> Path:
    resolved = root.resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    (resolved / "shots").mkdir(parents=True, exist_ok=True)
    (resolved / "reviews").mkdir(parents=True, exist_ok=True)
    gdignore = resolved / ".gdignore"
    if not gdignore.exists():
        gdignore.write_text("", encoding="utf-8")
    queue_path = resolved / "queue.json"
    if not queue_path.exists():
        initial = {
            "version": 1,
            "updated_at": utc_now_iso(),
            "github": {
                "enabled": False,
                "repo": "",
                "media_branch": "dailies-media",
                "last_sync_at": "",
            },
            "tickets": [],
        }
        save_queue(resolved, initial)
    return resolved


def load_queue(root: Path) -> dict:
    ensure_dailies_root(root)
    queue_path = root.resolve() / "queue.json"
    raw = queue_path.read_text(encoding="utf-8")
    data = json.loads(raw)
    if "tickets" not in data or not isinstance(data["tickets"], list):
        data["tickets"] = []
    if "version" not in data:
        data["version"] = 1
    if "github" not in data or not isinstance(data["github"], dict):
        data["github"] = {
            "enabled": False,
            "repo": "",
            "media_branch": "dailies-media",
            "last_sync_at": "",
        }
    return data


def save_queue(root: Path, data: dict) -> None:
    resolved = root.resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = utc_now_iso()
    queue_path = resolved / "queue.json"
    tmp_path = resolved / "queue.json.tmp"
    payload = json.dumps(data, indent=2) + "\n"
    tmp_path.write_text(payload, encoding="utf-8")
    os.replace(tmp_path, queue_path)


def requests_path(root: Path) -> Path:
    return root.resolve() / "requests.json"


def load_requests(root: Path) -> dict:
    ensure_dailies_root(root)
    req_file = requests_path(root)
    if not req_file.is_file():
        return {
            "version": 1,
            "updated_at": utc_now_iso(),
            "requests": [],
        }
    data = json.loads(req_file.read_text(encoding="utf-8"))
    if "requests" not in data or not isinstance(data["requests"], list):
        data["requests"] = []
    if "version" not in data:
        data["version"] = 1
    return data


def save_requests(root: Path, data: dict) -> None:
    resolved = root.resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = utc_now_iso()
    req_file = requests_path(root)
    tmp_path = resolved / "requests.json.tmp"
    payload = json.dumps(data, indent=2) + "\n"
    tmp_path.write_text(payload, encoding="utf-8")
    os.replace(tmp_path, req_file)


def next_request_id(data: dict) -> str:
    highest = 0
    for item in data.get("requests", []):
        rid = str(item.get("id", "")).upper()
        if rid.startswith("REQ-"):
            suffix = rid[4:]
            if suffix.isdigit():
                highest = max(highest, int(suffix))
    return f"REQ-{highest + 1:02d}"


def add_request(root: Path, text: str) -> dict:
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("Request text cannot be empty.")
    data = load_requests(root)
    req_id = next_request_id(data)
    now = utc_now_iso()
    req = {
        "id": req_id,
        "text": cleaned,
        "status": "pending",
        "created_at": now,
        "updated_at": now,
        "triaged_at": "",
        "ticket_ids": [],
        "triage_note": "",
    }
    data["requests"].append(req)
    save_requests(root, data)
    return req


def list_requests(root: Path, status: str = "") -> list[dict]:
    data = load_requests(root)
    items = list(data.get("requests", []))
    target = status.strip().lower()
    if target:
        items = [item for item in items if str(item.get("status", "")).lower() == target]
    return items


def resolve_request(
    root: Path,
    req_id: str,
    ticket_ids: list[str] | None = None,
    note: str = "",
) -> dict:
    target = req_id.strip().upper()
    if not target:
        raise ValueError("Request ID cannot be empty.")
    data = load_requests(root)
    found: dict | None = None
    for item in data.get("requests", []):
        if str(item.get("id", "")).upper() == target:
            found = item
            break
    if found is None:
        raise KeyError(f"Request '{target}' not found.")
    now = utc_now_iso()
    cleaned_tickets: list[str] = []
    for raw_tid in ticket_ids or []:
        tid_str = str(raw_tid).strip()
        if tid_str:
            cleaned_tickets.append(validate_ticket_id(tid_str))
    found["status"] = "triaged"
    found["triaged_at"] = now
    found["updated_at"] = now
    found["ticket_ids"] = cleaned_tickets
    found["triage_note"] = note.strip()
    save_requests(root, data)
    return found


def validate_department(department: str, root: Path | None = None) -> str:
    depts = get_departments(root)
    if department not in depts:
        valid = ", ".join(depts.keys())
        raise ValueError(f"Unknown department '{department}'. Expected one of: {valid}")
    return department


def validate_ticket_id(ticket_id: str) -> str:
    cleaned = ticket_id.strip().upper()
    if not cleaned:
        raise ValueError("Ticket ID cannot be empty.")
    for ch in cleaned:
        if not (ch.isalnum() or ch in ("-", "_")):
            raise ValueError(f"Invalid character '{ch}' in ticket ID '{cleaned}'.")
    return cleaned


def find_ticket(data: dict, ticket_id: str) -> dict:
    target = ticket_id.strip().upper()
    for ticket in data["tickets"]:
        if str(ticket.get("id", "")).upper() == target:
            return ticket
    raise KeyError(f"Ticket '{target}' not found.")


def next_ticket_id(data: dict, department: str, root: Path | None = None) -> str:
    dept = validate_department(department, root)
    depts = get_departments(root)
    prefix = str(depts[dept].get("prefix", dept.upper()))
    highest = 0
    dash_prefix = f"{prefix}-"
    for ticket in data["tickets"]:
        tid = str(ticket.get("id", "")).upper()
        if tid.startswith(dash_prefix):
            suffix = tid[len(dash_prefix) :]
            if suffix.isdigit():
                highest = max(highest, int(suffix))
    return f"{prefix}-{highest + 1:02d}"


def add_ticket(
    root: Path,
    ticket_id: str,
    title: str,
    department: str,
    brief: str,
    branch: str = "",
    owner_paths: list[str] | None = None,
    parent_id: str = "",
    launch_scene: str = "",
) -> dict:
    dept = validate_department(department, root)
    depts = get_departments(root)
    data = load_queue(root)
    resolved_id = validate_ticket_id(ticket_id) if ticket_id.strip() else next_ticket_id(data, dept, root)
    for existing in data["tickets"]:
        if str(existing.get("id", "")).upper() == resolved_id:
            raise ValueError(f"Ticket '{resolved_id}' already exists.")
    resolved_parent = ""
    if parent_id.strip():
        resolved_parent = validate_ticket_id(parent_id)
        if resolved_parent == resolved_id:
            raise ValueError("Ticket cannot be its own parent.")
        find_ticket(data, resolved_parent)
    clean_title = title.strip()
    if not clean_title:
        raise ValueError("Ticket title cannot be empty.")
    owners = list(owner_paths) if owner_paths else list(depts[dept].get("default_owners", []))
    now = utc_now_iso()
    ticket = {
        "id": resolved_id,
        "title": clean_title,
        "department": dept,
        "brief": brief.strip(),
        "status": "queued",
        "branch": branch.strip(),
        "owner_paths": owners,
        "parent_id": resolved_parent,
        "current_take": 0,
        "takes": [],
        "created_at": now,
        "updated_at": now,
    }
    if launch_scene.strip():
        ticket["launch_scene"] = launch_scene.strip()
    if dept == "codebase":
        ticket["implemented"] = False
        ticket["implemented_at"] = ""
    data["tickets"].append(ticket)
    save_queue(root, data)
    return ticket


def sync_parent_ticket_status(data: dict, parent_id: str) -> dict | None:
    cleaned = parent_id.strip().upper()
    if not cleaned:
        return None
    try:
        parent = find_ticket(data, cleaned)
    except KeyError:
        return None
    if parent.get("status") == "killed":
        return None
    children = [
        t
        for t in data["tickets"]
        if str(t.get("parent_id", "")).strip().upper() == cleaned and t.get("status") != "killed"
    ]
    if not children:
        return None
    all_approved = all(c.get("status") == "approved" for c in children)
    now = utc_now_iso()
    if all_approved:
        if parent.get("status") != "approved":
            child_ids = ", ".join(str(c.get("id", "")) for c in children)
            parent["status"] = "approved"
            parent["updated_at"] = now
            parent["review"] = {
                "verdict": "approve",
                "note": f"Auto-completed: all {len(children)}/{len(children)} Milestone QA sub-issues approved ({child_ids}).",
                "redline_png": "",
                "source_media": "",
                "reviewed_at": now,
                "auto_completed": True,
            }
            return parent
    elif parent.get("status") == "approved":
        parent["status"] = "in_review"
        parent.pop("review", None)
        parent["updated_at"] = now
        return parent
    return None


def reconcile_all_parents(root: Path) -> list[str]:
    resolved_root = ensure_dailies_root(root)
    depts = get_departments(resolved_root)
    data = load_queue(resolved_root)
    parent_ids: list[str] = []
    seen: set[str] = set()
    for ticket in data["tickets"]:
        pid = str(ticket.get("parent_id", "")).strip().upper()
        if pid and pid not in seen:
            seen.add(pid)
            parent_ids.append(pid)
    changed_parents: list[str] = []
    for pid in parent_ids:
        updated = sync_parent_ticket_status(data, pid)
        if updated is not None:
            changed_parents.append(str(updated.get("id", "")))
    if changed_parents:
        save_queue(resolved_root, data)
    return changed_parents


def update_active_batch_for_status(data: dict, ticket_id: str, new_status: str) -> None:
    if new_status != "cooking":
        return
    tid_upper = ticket_id.strip().upper()
    other_cooking = [
        str(t.get("id", "")).strip().upper()
        for t in data.get("tickets", [])
        if t.get("status") == "cooking" and str(t.get("id", "")).strip().upper() != tid_upper
    ]
    active_batch = data.get("active_batch") if isinstance(data.get("active_batch"), dict) else None
    existing_ids = (
        [str(item).strip().upper() for item in active_batch.get("ticket_ids", []) if str(item).strip()]
        if active_batch
        else []
    )
    if not other_cooking or not any(cid in existing_ids for cid in other_cooking):
        data["active_batch"] = {
            "started_at": utc_now_iso(),
            "ticket_ids": [tid_upper],
        }
        return
    if tid_upper not in existing_ids:
        existing_ids.append(tid_upper)
    active_batch["ticket_ids"] = existing_ids
    if not active_batch.get("started_at"):
        active_batch["started_at"] = utc_now_iso()
    data["active_batch"] = active_batch


def set_status(
    root: Path,
    ticket_id: str,
    status: str,
    branch: str = "",
    implemented: bool | None = None,
) -> dict:
    if status not in VALID_STATUSES:
        valid = ", ".join(VALID_STATUSES)
        raise ValueError(f"Invalid status '{status}'. Expected one of: {valid}")
    data = load_queue(root)
    ticket = find_ticket(data, ticket_id)
    now = utc_now_iso()
    update_active_batch_for_status(data, str(ticket.get("id", "")), status)
    ticket["status"] = status
    if branch.strip():
        ticket["branch"] = branch.strip()
    if implemented is True:
        ticket["implemented"] = True
        ticket["implemented_at"] = now
    elif implemented is False:
        ticket["implemented"] = False
        ticket["implemented_at"] = ""
    elif ticket.get("department") == "codebase" and status in ("queued", "cooking", "revise"):
        ticket["implemented"] = False
        ticket["implemented_at"] = ""
    ticket["updated_at"] = now
    parent_id = str(ticket.get("parent_id", "")).strip()
    if parent_id:
        sync_parent_ticket_status(data, parent_id)
    save_queue(root, data)
    return ticket


def _optimize_gif_file(dest_path: Path, max_bytes: int, orig_size: int) -> bool:
    try:
        from PIL import Image
    except ImportError:
        return False

    frames: list = []
    durations: list[int] = []
    loop = 0
    with Image.open(dest_path) as im:
        loop = int(im.info.get("loop", 0) or 0)
        n_frames = int(getattr(im, "n_frames", 1) or 1)
        for idx in range(n_frames):
            im.seek(idx)
            frames.append(im.convert("RGB"))
            durations.append(int(im.info.get("duration", 100) or 100))
    if not frames:
        return False

    resampling = getattr(Image, "Resampling", Image).LANCZOS
    quant_method = getattr(getattr(Image, "Quantize", Image), "MEDIANCUT", 0)
    dither_mode = getattr(getattr(Image, "Dither", Image), "FLOYDSTEINBERG", 3)
    profiles = ((960, 1, 128), (720, 1, 128), (720, 2, 128), (640, 2, 96), (480, 2, 64), (480, 3, 64))
    tmp_path = dest_path.with_name(f"{dest_path.stem}.opt{dest_path.suffix}")

    for idx, (max_w, step, colors) in enumerate(profiles):
        kept_indices = list(range(0, len(frames), step))
        if not kept_indices:
            continue
        sampled_frames: list = []
        sampled_durations: list[int] = []
        for pos, frame_i in enumerate(kept_indices):
            end_i = kept_indices[pos + 1] if pos + 1 < len(kept_indices) else len(frames)
            dur = sum(durations[frame_i:end_i])
            sampled_durations.append(max(20, dur))
            fr = frames[frame_i]
            if fr.width > max_w:
                new_h = max(1, int(round(fr.height * (max_w / float(fr.width)))))
                fr = fr.resize((max_w, new_h), resampling)
            sampled_frames.append(
                fr.quantize(colors=colors, method=quant_method, dither=dither_mode)
            )
        try:
            sampled_frames[0].save(
                tmp_path,
                format="GIF",
                save_all=True,
                append_images=sampled_frames[1:],
                duration=sampled_durations,
                loop=loop,
                optimize=True,
                disposal=2,
            )
            new_size = tmp_path.stat().st_size
            is_last = idx == len(profiles) - 1
            if new_size <= max_bytes or (is_last and new_size < orig_size):
                os.replace(tmp_path, dest_path)
                return True
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
    return False


def _optimize_still_file(dest_path: Path, max_bytes: int, orig_size: int) -> bool:
    try:
        from PIL import Image
    except ImportError:
        return False

    ext = dest_path.suffix.lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp"):
        return False

    with Image.open(dest_path) as raw_im:
        has_alpha = "A" in raw_im.getbands()
        base_im = raw_im.convert("RGBA" if (has_alpha and ext in (".png", ".webp")) else "RGB")

    resampling = getattr(Image, "Resampling", Image).LANCZOS
    widths = (1920, 1600, 1280, 960)
    tmp_path = dest_path.with_name(f"{dest_path.stem}.opt{dest_path.suffix}")

    for idx, max_w in enumerate(widths):
        candidate = base_im
        if candidate.width > max_w:
            new_h = max(1, int(round(candidate.height * (max_w / float(candidate.width)))))
            candidate = candidate.resize((max_w, new_h), resampling)
        is_last = idx == len(widths) - 1
        variants = [candidate]
        if is_last and ext == ".png":
            quant_method = getattr(getattr(Image, "Quantize", Image), "FASTOCTREE", 2)
            variants.append(candidate.quantize(colors=256, method=quant_method))
        for var_idx, img_out in enumerate(variants):
            save_kwargs: dict[str, object] = {"optimize": True}
            if ext in (".jpg", ".jpeg", ".webp"):
                save_kwargs["quality"] = 85
            try:
                img_out.save(tmp_path, **save_kwargs)
                new_size = tmp_path.stat().st_size
                final_try = is_last and var_idx == len(variants) - 1
                if new_size <= max_bytes or (final_try and new_size < orig_size):
                    os.replace(tmp_path, dest_path)
                    return True
            finally:
                if tmp_path.exists():
                    tmp_path.unlink(missing_ok=True)
    return False


def optimize_media_file(dest_path: Path, max_bytes: int = MAX_BOARD_MEDIA_BYTES) -> bool:
    if not dest_path.is_file():
        return False
    orig_size = dest_path.stat().st_size
    if orig_size <= max_bytes:
        return False
    ext = dest_path.suffix.lower()
    if ext == ".gif":
        return _optimize_gif_file(dest_path, max_bytes, orig_size)
    return _optimize_still_file(dest_path, max_bytes, orig_size)


def copy_media_file(src_str: str, dest_dir: Path, dest_name: str, dailies_root: Path) -> str:
    if not src_str or not src_str.strip():
        return ""
    src_path = Path(src_str).expanduser().resolve()
    if not src_path.is_file():
        raise FileNotFoundError(f"Media file not found: {src_str}")
    dest_path = dest_dir / dest_name
    shutil.copy2(src_path, dest_path)
    optimize_media_file(dest_path)
    return dest_path.relative_to(dailies_root.resolve()).as_posix()


def normalize_checks(checks: dict[str, str] | None) -> dict[str, str]:
    normalized = {key: "skip" for key in CHECK_KEYS}
    if not checks:
        return normalized
    for key, val in checks.items():
        if key in normalized and val:
            normalized[key] = str(val).strip().lower()
    return normalized


def publish_take(
    root: Path,
    ticket_id: str,
    summary: str,
    gif_path: str = "",
    slomo_path: str = "",
    strip_path: str = "",
    still_paths: list[str] | None = None,
    checks: dict[str, str] | None = None,
    audio_paths: list[str] | None = None,
) -> dict:
    resolved_root = ensure_dailies_root(root)
    depts = get_departments(resolved_root)
    data = load_queue(resolved_root)
    ticket = find_ticket(data, ticket_id)
    take_num = int(ticket.get("current_take", 0)) + 1
    take_dir = resolved_root / "shots" / ticket["id"] / f"take_{take_num}"
    take_dir.mkdir(parents=True, exist_ok=True)

    rel_gif = copy_media_file(gif_path, take_dir, "anim.gif", resolved_root)
    rel_slomo = copy_media_file(slomo_path, take_dir, "slomo.gif", resolved_root)
    rel_strip = copy_media_file(strip_path, take_dir, "strip.png", resolved_root)

    rel_stills: list[str] = []
    if still_paths:
        for idx, still_src in enumerate(still_paths, start=1):
            if still_src and still_src.strip():
                ext = Path(still_src).suffix.lower() or ".png"
                rel_stills.append(
                    copy_media_file(still_src, take_dir, f"still_{idx}{ext}", resolved_root)
                )

    rel_audio: list[str] = []
    if audio_paths:
        for idx, audio_src in enumerate(audio_paths, start=1):
            if audio_src and audio_src.strip():
                src_p = Path(audio_src.strip())
                ext = src_p.suffix.lower() or ".wav"
                safe_stem = re.sub(r"[^A-Za-z0-9_-]+", "_", src_p.stem).strip("_")
                dest_name = f"audio_{idx}_{safe_stem}{ext}" if safe_stem else f"audio_{idx}{ext}"
                rel_audio.append(
                    copy_media_file(audio_src, take_dir, dest_name, resolved_root)
                )

    now = utc_now_iso()
    take_obj = {
        "take": take_num,
        "created_at": now,
        "summary": summary.strip(),
        "media": {
            "gif": rel_gif,
            "slomo": rel_slomo,
            "strip": rel_strip,
            "stills": rel_stills,
            "audio": rel_audio,
        },
        "checks": normalize_checks(checks),
        "review": None,
    }
    ticket["current_take"] = take_num
    ticket["takes"].append(take_obj)
    if ticket.get("department") == "codebase":
        failed = [k for k, v in take_obj["checks"].items() if v == "fail"]
        if failed:
            ticket["status"] = "revise"
            ticket["implemented"] = False
            ticket["implemented_at"] = ""
            take_obj["review"] = {
                "verdict": "revise",
                "note": f"Auto-returned to codebase window: failed checks ({', '.join(failed)}).",
                "redline_png": "",
                "source_media": "",
                "reviewed_at": now,
                "auto_approved": False,
            }
        else:
            ticket["status"] = "approved"
            ticket["implemented"] = True
            ticket["implemented_at"] = now
            take_obj["review"] = {
                "verdict": "approve",
                "note": "Auto-approved (codebase department: automated checks passed).",
                "redline_png": "",
                "source_media": "",
                "reviewed_at": now,
                "auto_approved": True,
            }
        parent_id = str(ticket.get("parent_id", "")).strip()
        if parent_id:
            sync_parent_ticket_status(data, parent_id)
    else:
        ticket["status"] = "in_review"
    ticket["updated_at"] = now
    save_queue(resolved_root, data)
    return ticket


def save_redline_data_url(
    root: Path,
    ticket_id: str,
    take_num: int,
    data_url: str,
) -> tuple[str, str]:
    resolved_root = ensure_dailies_root(root)
    cleaned_id = validate_ticket_id(ticket_id)
    if not data_url.startswith(PNG_DATA_URL_PREFIX):
        raise ValueError("Redline image must be a PNG data URL.")
    b64_body = data_url[len(PNG_DATA_URL_PREFIX) :].strip()
    try:
        png_bytes = base64.b64decode(b64_body, validate=True)
    except Exception as exc:
        raise ValueError("Invalid base64 PNG payload for redline image.") from exc
    if not png_bytes.startswith(PNG_SIGNATURE):
        raise ValueError("Decoded redline payload is not a valid PNG file.")
    reviews_dir = resolved_root / "reviews"
    reviews_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{cleaned_id}_take{take_num}_redline.png"
    out_path = reviews_dir / filename
    out_path.write_bytes(png_bytes)
    rel_posix = out_path.relative_to(resolved_root).as_posix()
    abs_posix = out_path.resolve().as_posix()
    return rel_posix, abs_posix


def apply_verdict(
    root: Path,
    ticket_id: str,
    verdict: str,
    note: str = "",
    redline_path: str = "",
    source_media: str = "",
) -> dict:
    clean_verdict = verdict.strip().lower()
    if clean_verdict not in VERDICT_TO_STATUS:
        valid = ", ".join(VERDICT_TO_STATUS.keys())
        raise ValueError(f"Unknown verdict '{verdict}'. Expected one of: {valid}")
    resolved_root = ensure_dailies_root(root)
    depts = get_departments(resolved_root)
    data = load_queue(resolved_root)
    ticket = find_ticket(data, ticket_id)
    now = utc_now_iso()
    takes = ticket.get("takes", [])
    review_obj = {
        "verdict": clean_verdict,
        "note": note.strip(),
        "redline_png": redline_path.strip(),
        "source_media": source_media.strip(),
        "reviewed_at": now,
    }
    if takes:
        takes[-1]["review"] = review_obj
    else:
        ticket["review"] = review_obj
    ticket["status"] = VERDICT_TO_STATUS[clean_verdict]
    ticket["updated_at"] = now
    parent_id = str(ticket.get("parent_id", "")).strip()
    if parent_id:
        sync_parent_ticket_status(data, parent_id)
    save_queue(resolved_root, data)
    return ticket


def build_director_summary(decisions: list[dict]) -> list[str]:
    lines: list[str] = []
    for item in decisions:
        tid = item.get("id", "")
        verdict = str(item.get("verdict", "")).upper()
        note = item.get("note", "").strip()
        redline_abs = item.get("redline_abs_path", "")
        parts = [f"{tid}: {verdict}"]
        if note:
            parts.append(f'note="{note}"')
        if redline_abs:
            parts.append(f"redline={redline_abs}")
        lines.append(" | ".join(parts))
    return lines


def submit_review_batch(root: Path, decisions: list[dict]) -> dict:
    resolved_root = ensure_dailies_root(root)
    if not isinstance(decisions, list) or not decisions:
        raise ValueError("Decisions list cannot be empty.")
    data = load_queue(resolved_root)
    prev_statuses = {str(t.get("id", "")).upper(): str(t.get("status", "")) for t in data["tickets"]}
    recorded_decisions: list[dict] = []
    submitted_ids: set[str] = set()
    for raw_item in decisions:
        tid = validate_ticket_id(str(raw_item.get("id", "")))
        submitted_ids.add(tid)
        ticket = find_ticket(data, tid)
        verdict = str(raw_item.get("verdict", "")).strip().lower()
        note = str(raw_item.get("note", "")).strip()
        source_media = str(raw_item.get("source_media", "")).strip()
        redline_data_url = str(raw_item.get("redline_png_data_url", "")).strip()
        redline_rel = str(raw_item.get("redline_png", "")).strip()
        redline_abs = ""
        take_num = int(ticket.get("current_take", 0))
        if redline_data_url:
            redline_rel, redline_abs = save_redline_data_url(
                resolved_root, tid, take_num, redline_data_url
            )
        elif redline_rel:
            candidate = (resolved_root / redline_rel).resolve()
            if candidate.is_file():
                redline_abs = candidate.as_posix()
        updated_ticket = apply_verdict(
            resolved_root,
            tid,
            verdict,
            note=note,
            redline_path=redline_rel,
            source_media=source_media,
        )
        recorded_decisions.append(
            {
                "id": updated_ticket["id"],
                "department": updated_ticket["department"],
                "take": take_num,
                "verdict": verdict,
                "status": updated_ticket["status"],
                "note": note,
                "source_media": source_media,
                "redline_png": redline_rel,
                "redline_abs_path": redline_abs,
                "branch": updated_ticket.get("branch", ""),
            }
        )
    reconcile_all_parents(resolved_root)
    after_data = load_queue(resolved_root)
    changed_parents = [
        str(t.get("id", ""))
        for t in after_data["tickets"]
        if str(t.get("id", "")).upper() not in submitted_ids
        and str(t.get("status", "")) != prev_statuses.get(str(t.get("id", "")).upper(), "")
    ]
    batch_payload = {
        "submitted_at": utc_now_iso(),
        "decisions": recorded_decisions,
        "director_summary": build_director_summary(recorded_decisions),
        "auto_updated_parents": changed_parents,
    }
    batch_path = resolved_root / "red_marker_batch.json"
    tmp_path = resolved_root / "red_marker_batch.json.tmp"
    tmp_path.write_text(json.dumps(batch_payload, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_path, batch_path)
    return batch_payload


def reset_verdict(root: Path, ticket_id: str) -> dict:
    resolved_root = ensure_dailies_root(root)
    depts = get_departments(resolved_root)
    data = load_queue(resolved_root)
    ticket = find_ticket(data, ticket_id)
    takes = ticket.get("takes", [])
    if ticket.get("department") == "codebase":
        if takes:
            takes[-1]["review"] = None
        else:
            ticket.pop("review", None)
        ticket["status"] = "queued"
        ticket["implemented"] = False
        ticket["implemented_at"] = ""
    elif takes:
        takes[-1]["review"] = None
        ticket["status"] = "in_review"
    else:
        ticket.pop("review", None)
        ticket["status"] = "queued"
    ticket["updated_at"] = utc_now_iso()
    parent_id = str(ticket.get("parent_id", "")).strip()
    if parent_id:
        sync_parent_ticket_status(data, parent_id)
    save_queue(resolved_root, data)
    return ticket


def auto_approve_codebase_in_review(root: Path) -> list[str]:
    resolved_root = ensure_dailies_root(root)
    depts = get_departments(resolved_root)
    data = load_queue(resolved_root)
    now = utc_now_iso()
    updated_ids: list[str] = []
    for ticket in data.get("tickets", []):
        if ticket.get("department") != "codebase" or ticket.get("status") != "in_review":
            continue
        takes = ticket.get("takes", [])
        if takes:
            latest = takes[-1]
            checks = latest.get("checks", {})
            failed = [k for k, v in checks.items() if v == "fail"]
            if failed:
                ticket["status"] = "revise"
                ticket["implemented"] = False
                ticket["implemented_at"] = ""
                latest["review"] = {
                    "verdict": "revise",
                    "note": f"Auto-returned to codebase window: failed checks ({', '.join(failed)}).",
                    "redline_png": "",
                    "source_media": "",
                    "reviewed_at": now,
                    "auto_approved": False,
                }
            else:
                ticket["status"] = "approved"
                ticket["implemented"] = True
                ticket["implemented_at"] = now
                latest["review"] = {
                    "verdict": "approve",
                    "note": "Auto-approved (codebase department: automated checks passed).",
                    "redline_png": "",
                    "source_media": "",
                    "reviewed_at": now,
                    "auto_approved": True,
                }
        else:
            ticket["status"] = "queued"
            ticket["implemented"] = False
            ticket["implemented_at"] = ""
        ticket["updated_at"] = now
        updated_ids.append(str(ticket.get("id", "")))
        parent_id = str(ticket.get("parent_id", "")).strip()
        if parent_id:
            sync_parent_ticket_status(data, parent_id)
    if updated_ids:
        save_queue(resolved_root, data)
    return updated_ids


def backfill_codebase_implemented(root: Path) -> list[str]:
    resolved_root = ensure_dailies_root(root)
    depts = get_departments(resolved_root)
    data = load_queue(resolved_root)
    updated_ids: list[str] = []
    for ticket in data.get("tickets", []):
        if ticket.get("department") != "codebase":
            continue
        takes = ticket.get("takes", [])
        latest = takes[-1] if takes else None
        checks = latest.get("checks", {}) if isinstance(latest, dict) else {}
        has_fail = any(v == "fail" for v in checks.values())
        if ticket.get("status") == "approved" and latest is not None and not has_fail:
            if not ticket.get("implemented") or not ticket.get("implemented_at"):
                ticket["implemented"] = True
                ticket["implemented_at"] = str(
                    latest.get("created_at") or ticket.get("updated_at") or utc_now_iso()
                )
                updated_ids.append(str(ticket.get("id", "")))
        elif "implemented" not in ticket:
            ticket["implemented"] = False
            ticket["implemented_at"] = ""
            updated_ids.append(str(ticket.get("id", "")))
    if updated_ids:
        save_queue(resolved_root, data)
    return updated_ids


def latest_review_for_ticket(ticket: dict) -> dict | None:
    takes = ticket.get("takes", [])
    if takes:
        return takes[-1].get("review")
    return ticket.get("review")


def get_next_work(
    root: Path,
    department: str = "",
    include_codebase: bool | None = None,
) -> list[dict]:
    resolved_root = ensure_dailies_root(root)
    reconcile_all_parents(resolved_root)
    dept_clean = department.strip()
    if dept_clean:
        validate_department(dept_clean, resolved_root)
    if dept_clean == "codebase":
        allow_codebase = True
    elif include_codebase is not None:
        allow_codebase = bool(include_codebase)
    else:
        allow_codebase = is_in_codebase_window()
    data = load_queue(resolved_root)
    priority = {"revise": 0, "approved_tweak": 1, "queued": 2}
    items: list[dict] = []
    for ticket in data["tickets"]:
        status = ticket.get("status", "")
        needs_codebase_impl = (
            ticket.get("department") == "codebase"
            and status == "approved"
            and not bool(ticket.get("implemented", False))
        )
        if status not in priority and not needs_codebase_impl:
            continue
        if dept_clean and ticket.get("department") != dept_clean:
            continue
        if ticket.get("department") == "codebase" and not allow_codebase:
            continue
        review = latest_review_for_ticket(ticket) or {}
        redline_rel = str(review.get("redline_png", "")).strip()
        redline_abs = ""
        if redline_rel:
            candidate = (resolved_root / redline_rel).resolve()
            if candidate.exists():
                redline_abs = candidate.as_posix()
        rank = priority.get(status, 2)
        items.append(
            {
                "priority_rank": rank,
                "id": ticket["id"],
                "title": ticket["title"],
                "department": ticket["department"],
                "status": status,
                "implemented": bool(ticket.get("implemented", False)),
                "implemented_at": str(ticket.get("implemented_at", "")),
                "current_take": ticket.get("current_take", 0),
                "branch": ticket.get("branch", ""),
                "owner_paths": ticket.get("owner_paths", []),
                "brief": ticket.get("brief", ""),
                "director_note": str(review.get("note", "")),
                "redline_png": redline_rel,
                "redline_abs_path": redline_abs,
            }
        )
    items.sort(key=lambda entry: (entry["priority_rank"], entry["id"]))
    for entry in items:
        entry.pop("priority_rank", None)
    return items


def _normalize_owner_pattern(raw: str) -> tuple[str, str]:
    cleaned = raw.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.rstrip("/")
    if "*" in cleaned:
        parent = cleaned.rsplit("/", 1)[0] if "/" in cleaned else ""
        return cleaned, parent
    return cleaned, cleaned


def _paths_overlap(paths_a: list[str], paths_b: list[str]) -> bool:
    for raw_a in paths_a:
        pat_a, dir_a = _normalize_owner_pattern(str(raw_a))
        if not pat_a:
            continue
        wild_a = "*" in pat_a
        for raw_b in paths_b:
            pat_b, dir_b = _normalize_owner_pattern(str(raw_b))
            if not pat_b:
                continue
            wild_b = "*" in pat_b
            if not wild_a and not wild_b:
                if (
                    pat_a == pat_b
                    or pat_a.startswith(pat_b + "/")
                    or pat_b.startswith(pat_a + "/")
                ):
                    return True
                continue
            if fnmatch.fnmatchcase(pat_a, pat_b) or fnmatch.fnmatchcase(pat_b, pat_a):
                return True
            if not wild_b and (dir_a == pat_b or dir_a.startswith(pat_b + "/")):
                return True
            if not wild_a and (dir_b == pat_a or dir_b.startswith(pat_a + "/")):
                return True
    return False


def compute_wave_plan(
    root: Path,
    wip_cap: int = 5,
    max_wave: int = 4,
    include_codebase: bool | None = None,
) -> dict:
    resolved_root = ensure_dailies_root(root)
    depts = get_departments(resolved_root)
    data = load_queue(resolved_root)
    batch_progress = compute_batch_progress(data)
    cooking_count = int(batch_progress.get("cooking_remaining", 0))
    cooking_ids = list(batch_progress.get("cooking_ids", []))
    director_in_review = int(batch_progress.get("review_total", 0))
    wip_cap_reached = director_in_review >= wip_cap
    pending_requests = list_requests(resolved_root, status="pending")
    candidates = get_next_work(resolved_root, department="", include_codebase=include_codebase)

    if cooking_count > 0:
        return {
            "can_dispatch": False,
            "reason": "active_wave_cooking",
            "cooking_count": cooking_count,
            "cooking_ids": cooking_ids,
            "director_in_review": director_in_review,
            "wip_cap": wip_cap,
            "wip_cap_reached": wip_cap_reached,
            "pending_requests": pending_requests,
            "selected": [],
            "deferred": [],
        }

    selected: list[dict] = []
    deferred: list[dict] = []
    selected_lanes: list[list[str]] = []

    for item in candidates:
        status = str(item.get("status", ""))
        is_priority = status in ("revise", "approved_tweak")
        if wip_cap_reached and not is_priority:
            deferred.append(
                {
                    "id": item["id"],
                    "title": item["title"],
                    "department": item["department"],
                    "status": status,
                    "reason": "wip_cap",
                }
            )
            continue
        if len(selected) >= max_wave:
            deferred.append(
                {
                    "id": item["id"],
                    "title": item["title"],
                    "department": item["department"],
                    "status": status,
                    "reason": "wave_limit",
                }
            )
            continue
        owners = [str(p) for p in item.get("owner_paths", []) if str(p).strip()]
        if any(_paths_overlap(owners, taken) for taken in selected_lanes):
            deferred.append(
                {
                    "id": item["id"],
                    "title": item["title"],
                    "department": item["department"],
                    "status": status,
                    "reason": "lane_overlap",
                }
            )
            continue
        selected.append(item)
        selected_lanes.append(owners)

    can_dispatch = len(selected) > 0 or len(pending_requests) > 0
    if can_dispatch:
        reason = "ready"
    elif wip_cap_reached and deferred:
        reason = "wip_cap_reached"
    else:
        reason = "queue_empty"

    return {
        "can_dispatch": can_dispatch,
        "reason": reason,
        "cooking_count": cooking_count,
        "cooking_ids": cooking_ids,
        "director_in_review": director_in_review,
        "wip_cap": wip_cap,
        "wip_cap_reached": wip_cap_reached,
        "pending_requests": pending_requests,
        "selected": selected,
        "deferred": deferred,
    }


def compute_counts(data: dict) -> dict[str, int]:
    counts = {status: 0 for status in VALID_STATUSES}
    counts["total"] = len(data["tickets"])
    for ticket in data["tickets"]:
        status = ticket.get("status", "")
        if status in counts:
            counts[status] += 1
    return counts


def compute_batch_progress(data: dict) -> dict:
    tickets = data.get("tickets", [])
    parent_ids_with_children = {
        str(t.get("parent_id", "")).strip().upper()
        for t in tickets
        if str(t.get("parent_id", "")).strip() and t.get("status") != "killed"
    }
    cooking_tickets = [t for t in tickets if t.get("status") == "cooking"]
    cooking_ids = [str(t.get("id", "")) for t in cooking_tickets]
    cooking_set = {tid.upper() for tid in cooking_ids}
    batch_ids: list[str] = []
    if cooking_ids:
        active = data.get("active_batch") if isinstance(data.get("active_batch"), dict) else {}
        stored = [str(item).strip().upper() for item in active.get("ticket_ids", []) if str(item).strip()]
        if stored and any(tid in cooking_set for tid in stored):
            for tid in stored:
                if tid not in batch_ids:
                    batch_ids.append(tid)
            for tid in cooking_ids:
                tid_upper = tid.upper()
                if tid_upper not in batch_ids:
                    batch_ids.append(tid_upper)
        else:
            for tid in cooking_ids:
                tid_upper = tid.upper()
                if tid_upper not in batch_ids:
                    batch_ids.append(tid_upper)
            cooking_times = [
                str(t.get("updated_at", "")).strip()
                for t in cooking_tickets
                if str(t.get("updated_at", "")).strip()
            ]
            if cooking_times:
                earliest = min(cooking_times)
                for t in tickets:
                    tid_upper = str(t.get("id", "")).strip().upper()
                    if (
                        t.get("status") == "in_review"
                        and tid_upper not in parent_ids_with_children
                        and str(t.get("updated_at", "")).strip() >= earliest
                        and tid_upper not in batch_ids
                    ):
                        batch_ids.append(tid_upper)
    review_ids = [
        str(t.get("id", ""))
        for t in tickets
        if t.get("status") == "in_review"
        and t.get("department") != "codebase"
        and str(t.get("id", "")).strip().upper() not in parent_ids_with_children
    ]
    return {
        "cooking_remaining": len(cooking_ids),
        "cooking_total": max(len(batch_ids), len(cooking_ids)) if cooking_ids else 0,
        "cooking_ids": cooking_ids,
        "batch_ids": batch_ids,
        "review_total": len(review_ids),
        "review_ids": review_ids,
    }


def load_latest_batch(root: Path) -> dict | None:
    batch_path = root.resolve() / "red_marker_batch.json"
    if not batch_path.is_file():
        return None
    return json.loads(batch_path.read_text(encoding="utf-8"))


def build_carousel_markdown(root: Path) -> str:
    resolved_root = ensure_dailies_root(root)
    depts = get_departments(resolved_root)
    data = load_queue(resolved_root)
    review_tickets = [
        t
        for t in data["tickets"]
        if t.get("status") == "in_review" and t.get("department") != "codebase"
    ]
    if not review_tickets:
        return "No tickets currently in `in_review`."
    blocks: list[str] = []
    for ticket in review_tickets:
        takes = ticket.get("takes", [])
        if not takes:
            continue
        latest = takes[-1]
        media = latest.get("media", {})
        checks = latest.get("checks", {})
        check_summary = " ".join(f"{k}={v}" for k, v in checks.items())
        dept_label = depts.get(ticket["department"], {}).get("label", ticket["department"])
        header = (
            f"{HASH_CHAR * 3} {ticket['id']} — {ticket['title']} (Take {latest['take']}, {dept_label})\n"
            f"- Summary: {latest.get('summary', '')}\n"
            f"- Checks: `{check_summary}`"
        )
        slides: list[str] = []
        for label, key in (
            ("Loop GIF", "gif"),
            ("Slow-Mo", "slomo"),
            ("Contact Strip", "strip"),
        ):
            rel = media.get(key, "")
            if rel:
                abs_path = (resolved_root / rel).resolve().as_posix()
                slides.append(f"![{ticket['id']} Take {latest['take']} {label}]({abs_path})")
        for idx, rel in enumerate(media.get("stills", []), start=1):
            if rel:
                abs_path = (resolved_root / rel).resolve().as_posix()
                slides.append(f"![{ticket['id']} Take {latest['take']} Still {idx}]({abs_path})")
        if slides:
            carousel = "````carousel\n" + "\n<!-- slide -->\n".join(slides) + "\n````"
            blocks.append(f"{header}\n\n{carousel}")
        else:
            blocks.append(header)
    return "\n\n".join(blocks)


def png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    header = struct.pack(">I", len(data)) + chunk_type + data
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return header + struct.pack(">I", crc)


def encode_rgb_png(width: int, height: int, pixels: bytearray) -> bytes:
    raw_rows = bytearray()
    stride = width * 3
    for y in range(height):
        raw_rows.append(0)
        start = y * stride
        raw_rows.extend(pixels[start : start + stride])
    compressed = zlib.compress(bytes(raw_rows), level=6)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        PNG_SIGNATURE
        + png_chunk(b"IHDR", ihdr)
        + png_chunk(b"IDAT", compressed)
        + png_chunk(b"IEND", b"")
    )


def set_rgb_pixel(pixels: bytearray, width: int, height: int, x: int, y: int, rgb: tuple[int, int, int]) -> None:
    if 0 <= x < width and 0 <= y < height:
        idx = (y * width + x) * 3
        pixels[idx] = rgb[0]
        pixels[idx + 1] = rgb[1]
        pixels[idx + 2] = rgb[2]


def fill_rgb_rect(
    pixels: bytearray,
    width: int,
    height: int,
    x0: int,
    y0: int,
    w: int,
    h: int,
    rgb: tuple[int, int, int],
) -> None:
    for y in range(max(0, y0), min(height, y0 + h)):
        for x in range(max(0, x0), min(width, x0 + w)):
            idx = (y * width + x) * 3
            pixels[idx] = rgb[0]
            pixels[idx + 1] = rgb[1]
            pixels[idx + 2] = rgb[2]


def draw_rgb_line(
    pixels: bytearray,
    width: int,
    height: int,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    thickness: int,
    rgb: tuple[int, int, int],
) -> None:
    steps = max(abs(x1 - x0), abs(y1 - y0), 1)
    radius = max(0, thickness // 2)
    for step in range(steps + 1):
        t = step / steps
        cx = int(round(x0 + (x1 - x0) * t))
        cy = int(round(y0 + (y1 - y0) * t))
        for dy in range(-radius, radius + 1):
            for dx in range(-radius, radius + 1):
                if dx * dx + dy * dy <= radius * radius + 1:
                    set_rgb_pixel(pixels, width, height, cx + dx, cy + dy, rgb)


def draw_hero_beat(
    pixels: bytearray,
    width: int,
    height: int,
    ox: int,
    oy: int,
    panel_w: int,
    panel_h: int,
    beat_idx: int,
) -> None:
    fill_rgb_rect(pixels, width, height, ox, oy, panel_w, panel_h, (24, 30, 42))
    floor_y = oy + int(panel_h * 0.74)
    fill_rgb_rect(pixels, width, height, ox, floor_y, panel_w, panel_h - (floor_y - oy), (44, 54, 46))
    fill_rgb_rect(pixels, width, height, ox, floor_y, panel_w, 2, (98, 122, 92))

    cx = ox + panel_w // 2
    cy = floor_y - 26
    fill_rgb_rect(pixels, width, height, cx - 10, cy - 22, 20, 26, (52, 138, 92))
    fill_rgb_rect(pixels, width, height, cx - 8, cy - 38, 16, 15, (232, 198, 164))
    fill_rgb_rect(pixels, width, height, cx - 12, cy - 38, 8, 16, (48, 152, 90))
    fill_rgb_rect(pixels, width, height, cx - 16, cy - 16, 8, 18, (64, 158, 224))

    angles = (-70, -30, 15, 60, 105, -10)
    sword_x = cx + 10
    sword_y = cy - 14
    import math

    rad = math.radians(angles[beat_idx % len(angles)])
    tip_x = sword_x + int(round(math.cos(rad) * 44))
    tip_y = sword_y + int(round(math.sin(rad) * 44))
    prev_rad = math.radians(angles[(beat_idx - 1) % len(angles)])
    prev_x = sword_x + int(round(math.cos(prev_rad) * 40))
    prev_y = sword_y + int(round(math.sin(prev_rad) * 40))
    if beat_idx > 0:
        draw_rgb_line(pixels, width, height, prev_x, prev_y, tip_x, tip_y, 5, (110, 215, 255))
    draw_rgb_line(pixels, width, height, sword_x, sword_y, tip_x, tip_y, 3, (238, 245, 255))
    fill_rgb_rect(pixels, width, height, ox + 6, oy + 6, 16 + beat_idx * 4, 4, (245, 184, 65))


def generate_sample_strip_png(out_path: Path) -> None:
    width = 480
    height = 320
    pad = 8
    cols = 3
    rows = 2
    panel_w = (width - pad * (cols + 1)) // cols
    panel_h = (height - pad * (rows + 1)) // rows
    pixels = bytearray([14, 18, 26] * (width * height))
    for beat_idx in range(6):
        col = beat_idx % cols
        row = beat_idx // cols
        ox = pad + col * (panel_w + pad)
        oy = pad + row * (panel_h + pad)
        draw_hero_beat(pixels, width, height, ox, oy, panel_w, panel_h, beat_idx)
    out_path.write_bytes(encode_rgb_png(width, height, pixels))


def lzw_encode_indices(indices: list[int], min_code_size: int) -> bytes:
    clear_code = 1 << min_code_size
    end_code = clear_code + 1
    code_size = min_code_size + 1
    next_code = end_code + 1
    dictionary: dict[tuple[int, ...], int] = {(i,): i for i in range(clear_code)}

    bit_buffer = 0
    bit_count = 0
    out = bytearray()

    def write_code(code: int, size: int) -> None:
        nonlocal bit_buffer, bit_count
        bit_buffer |= code << bit_count
        bit_count += size
        while bit_count >= 8:
            out.append(bit_buffer & 0xFF)
            bit_buffer >>= 8
            bit_count -= 8

    write_code(clear_code, code_size)
    phrase: tuple[int, ...] = ()
    for pixel in indices:
        candidate = phrase + (pixel,)
        if candidate in dictionary:
            phrase = candidate
        else:
            write_code(dictionary[phrase], code_size)
            if next_code < 4096:
                dictionary[candidate] = next_code
                next_code += 1
                if next_code > (1 << code_size) and code_size < 12:
                    code_size += 1
            else:
                write_code(clear_code, code_size)
                dictionary = {(i,): i for i in range(clear_code)}
                code_size = min_code_size + 1
                next_code = end_code + 1
            phrase = (pixel,)
    if phrase:
        write_code(dictionary[phrase], code_size)
    write_code(end_code, code_size)
    if bit_count > 0:
        out.append(bit_buffer & 0xFF)

    blocks = bytearray()
    blocks.append(min_code_size)
    pos = 0
    while pos < len(out):
        chunk = out[pos : pos + 255]
        blocks.append(len(chunk))
        blocks.extend(chunk)
        pos += 255
    blocks.append(0)
    return bytes(blocks)


def generate_sample_gif(out_path: Path) -> None:
    width = 240
    height = 160
    palette = [
        (18, 22, 32),
        (44, 54, 46),
        (52, 138, 92),
        (232, 198, 164),
        (64, 158, 224),
        (238, 245, 255),
        (110, 215, 255),
        (245, 184, 65),
    ]
    out = bytearray()
    out.extend(b"GIF89a")
    out.extend(struct.pack("<HHBBB", width, height, 0xA2, 0, 0))
    for rgb in palette:
        out.extend(bytes(rgb))
    out.extend(b"\x21\xFF\x0BNETSCAPE2.0\x03\x01\x00\x00\x00")

    for frame_idx in range(4):
        grid = [0] * (width * height)
        for y in range(118, height):
            row_off = y * width
            for x in range(width):
                grid[row_off + x] = 1
        for y in range(62, 118):
            row_off = y * width
            for x in range(106, 134):
                grid[row_off + x] = 2
        for y in range(44, 62):
            row_off = y * width
            for x in range(110, 130):
                grid[row_off + x] = 3
        for y in range(72, 98):
            row_off = y * width
            for x in range(96, 108):
                grid[row_off + x] = 4
        arc_offsets = ((-28, -32), (8, -36), (34, -8), (22, 24))
        dx_end, dy_end = arc_offsets[frame_idx]
        sx, sy = 132, 74
        steps = 44
        for step in range(steps + 1):
            t = step / steps
            px = int(round(sx + dx_end * t))
            py = int(round(sy + dy_end * t))
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    gx = px + dx
                    gy = py + dy
                    if 0 <= gx < width and 0 <= gy < height:
                        grid[gy * width + gx] = 5 if step > 10 else 6
        bar_w = 18 + frame_idx * 14
        for y in range(12, 18):
            for x in range(14, 14 + bar_w):
                grid[y * width + x] = 7

        delay_cs = 22
        out.extend(struct.pack("<BBBBHBB", 0x21, 0xF9, 4, 0x04, delay_cs, 0, 0))
        out.extend(struct.pack("<BHHHHB", 0x2C, 0, 0, width, height, 0))
        out.extend(lzw_encode_indices(grid, 3))

    out.append(0x3B)
    out_path.write_bytes(bytes(out))


def seed_sample_shot(root: Path) -> dict:
    resolved_root = ensure_dailies_root(root)
    scratch = resolved_root / "_seed_tmp"
    scratch.mkdir(parents=True, exist_ok=True)
    strip_src = scratch / "sample_strip.png"
    gif_src = scratch / "sample_anim.gif"
    generate_sample_strip_png(strip_src)
    generate_sample_gif(gif_src)

    data = load_queue(resolved_root)
    depts = get_departments(resolved_root)
    sample_dept = "art" if "art" in depts else next(iter(depts))
    existing = [t for t in data["tickets"] if t.get("id") == "DEMO-01"]
    if not existing:
        add_ticket(
            resolved_root,
            ticket_id="DEMO-01",
            title="Longsword 3-hit combo arc & smear timing",
            department=sample_dept,
            brief="Verify wide horizontal follow-through on beat 3 and ensure shield stays docked cleanly on the left arm.",
            branch="dailies/demo-01-sample",
        )
    data = load_queue(resolved_root)
    demo_ticket = find_ticket(data, "DEMO-01")
    demo_ticket["skip_github"] = True
    save_queue(resolved_root, data)
    updated = publish_take(
        resolved_root,
        ticket_id="DEMO-01",
        summary="Sample studio arena capture for Red-Marker Review Board verification.",
        gif_path=str(gif_src),
        strip_path=str(strip_src),
        checks={
            "gdformat": "pass",
            "gdlint": "pass",
            "headless": "pass",
            "gut": "pass",
            "self_critique": "pass",
        },
    )
    shutil.rmtree(scratch, ignore_errors=True)
    return updated


GODOT_WINGET_FALLBACK = (
    Path.home() / "AppData" / "Local" / "Microsoft" / "WinGet" / "Links" / "godot.cmd"
)


def _unwrap_cmd_target(path_str: str) -> str:
    lower = path_str.lower()
    if lower.endswith((".cmd", ".bat")) and os.path.isfile(path_str):
        try:
            text = Path(path_str).read_text(encoding="utf-8", errors="ignore")
            match = re.search(r'"([^"]+\.exe)"\s+%\*', text, re.IGNORECASE)
            if match and os.path.isfile(match.group(1)):
                return match.group(1)
        except OSError:
            pass
    return path_str


def find_godot_exe() -> str:
    for candidate in ("godot", "godot.cmd", "godot.exe", "godot4"):
        found = shutil.which(candidate)
        if found:
            return _unwrap_cmd_target(found)
    fallback = Path(GODOT_WINGET_FALLBACK)
    if fallback.is_file():
        return _unwrap_cmd_target(str(fallback))
    raise FileNotFoundError("Godot executable was not found on PATH or WinGet links.")


def extract_scene_from_text(text: str, default_scene: str = "") -> str:
    match = re.search(r"res://[A-Za-z0-9_./-]+\.tscn", str(text or ""))
    if match:
        return match.group(0)
    return default_scene


def launch_godot_scene(
    root: Path,
    scene: str = "",
    ticket_id: str = "",
    dry_run: bool = False,
) -> dict:
    resolved_root = ensure_dailies_root(root)
    workspace_root = resolved_root.parent
    default_scene = get_default_playtest_scene(resolved_root)
    target_scene = scene.strip()
    if not target_scene and ticket_id.strip():
        data = load_queue(resolved_root)
        ticket = find_ticket(data, ticket_id)
        target_scene = str(ticket.get("launch_scene", "")).strip() or extract_scene_from_text(
            str(ticket.get("brief", "")),
            default_scene=default_scene,
        )
    if not target_scene:
        target_scene = default_scene
    if not target_scene:
        raise ValueError(
            "No playtest scene configured. Pass --scene, set ticket launch_scene, or set default_playtest_scene in project.json."
        )
    if not re.fullmatch(r"res://[A-Za-z0-9_./-]+\.tscn", target_scene):
        raise ValueError(f"Invalid Godot scene path: {target_scene}")
    rel_scene = target_scene[len("res://") :]
    scene_file = (workspace_root / rel_scene).resolve()
    if scene_file == workspace_root or not scene_file.is_relative_to(workspace_root):
        raise ValueError("Scene path escapes workspace root.")
    if not scene_file.is_file():
        raise FileNotFoundError(f"Godot scene not found: {target_scene}")

    godot_exe = find_godot_exe()
    pid = 0
    if not dry_run:
        popen_kwargs: dict = {
            "cwd": str(workspace_root),
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "stdin": subprocess.DEVNULL,
        }
        if os.name == "nt":
            detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            popen_kwargs["creationflags"] = detached | new_group
        else:
            popen_kwargs["start_new_session"] = True
        proc = subprocess.Popen(
            [godot_exe, "--path", str(workspace_root), target_scene],
            **popen_kwargs,
        )
        pid = int(proc.pid)

    return {
        "ok": True,
        "scene": target_scene,
        "godot_exe": godot_exe,
        "pid": pid,
        "command": f"godot --path . {target_scene}",
        "dry_run": dry_run,
    }


def parse_checks(pairs: list[str] | None) -> dict[str, str]:
    parsed: dict[str, str] = {}
    if not pairs:
        return parsed
    for item in pairs:
        if "=" not in item:
            raise ValueError(f"Invalid check format '{item}'. Use key=value.")
        key, val = item.split("=", 1)
        parsed[key.strip()] = val.strip()
    return parsed


def print_json(obj: object) -> None:
    print(json.dumps(obj, indent=2))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dailies_cli")
    parser.add_argument("--root", default="", help="Path to .dailies root directory")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init")

    p_add = sub.add_parser("add-ticket")
    p_add.add_argument("--id", default="")
    p_add.add_argument("--title", required=True)
    p_add.add_argument("--dept", required=True)
    p_add.add_argument("--brief", required=True)
    p_add.add_argument("--branch", default="")
    p_add.add_argument("--owners", nargs="*", default=None)
    p_add.add_argument("--parent", default="")
    p_add.add_argument("--scene", default="")
    p_add.add_argument("--no-github", action="store_true")

    p_reconcile = sub.add_parser("reconcile-parents")
    p_reconcile.add_argument("--no-github", action="store_true")

    p_status = sub.add_parser("set-status")
    p_status.add_argument("--id", required=True)
    p_status.add_argument("--status", required=True, choices=list(VALID_STATUSES))
    p_status.add_argument("--branch", default="")
    impl_group = p_status.add_mutually_exclusive_group()
    impl_group.add_argument("--implemented", action="store_true")
    impl_group.add_argument("--not-implemented", action="store_true")
    p_status.add_argument("--no-github", action="store_true")

    p_pub = sub.add_parser("publish-take")
    p_pub.add_argument("--id", required=True)
    p_pub.add_argument("--summary", required=True)
    p_pub.add_argument("--gif", default="")
    p_pub.add_argument("--slomo", default="")
    p_pub.add_argument("--strip", default="")
    p_pub.add_argument("--stills", nargs="*", default=None)
    p_pub.add_argument("--audio", nargs="*", default=None)
    p_pub.add_argument("--checks", nargs="*", default=None)
    p_pub.add_argument("--no-github", action="store_true")

    p_verdict = sub.add_parser("apply-verdict")
    p_verdict.add_argument("--id", required=True)
    p_verdict.add_argument("--verdict", required=True, choices=list(VERDICT_TO_STATUS.keys()))
    p_verdict.add_argument("--note", default="")
    p_verdict.add_argument("--redline", default="")
    p_verdict.add_argument("--source-media", default="")
    p_verdict.add_argument("--no-github", action="store_true")

    p_next = sub.add_parser("next-work")
    p_next.add_argument("--dept", default="")
    p_next.add_argument("--include-codebase", action="store_true")

    p_wave = sub.add_parser("wave-plan")
    p_wave.add_argument("--wip-cap", type=int, default=5)
    p_wave.add_argument("--max-wave", type=int, default=4)
    p_wave.add_argument("--include-codebase", action="store_true")

    p_list = sub.add_parser("list")
    p_list.add_argument("--status", default="")
    p_list.add_argument("--dept", default="")

    sub.add_parser("export-carousel")
    sub.add_parser("seed-sample")

    p_gh_setup = sub.add_parser("github-setup")
    p_gh_setup.add_argument("--repo", default="")
    p_gh_setup.add_argument("--media-branch", default="dailies-media")

    p_gh_sync = sub.add_parser("sync-github")
    p_gh_sync.add_argument("--id", default="")
    p_gh_sync.add_argument("--no-pull", action="store_true")

    p_req_add = sub.add_parser("add-request")
    p_req_add.add_argument("--text", required=True)

    p_req_list = sub.add_parser("list-requests")
    p_req_list.add_argument("--status", default="")

    p_req_res = sub.add_parser("resolve-request")
    p_req_res.add_argument("--id", required=True)
    p_req_res.add_argument("--tickets", nargs="*", default=[])
    p_req_res.add_argument("--note", default="")

    p_launch = sub.add_parser("launch-godot")
    p_launch.add_argument("--scene", default="")
    p_launch.add_argument("--id", default="")
    p_launch.add_argument("--dry-run", action="store_true")
    return parser


def maybe_cli_auto_sync(root: Path, ticket_id: str, no_github: bool) -> dict:
    data = load_queue(root)
    ticket = find_ticket(data, ticket_id)
    parent_id = str(ticket.get("parent_id", "")).strip()
    if not no_github:
        import dailies_github

        dailies_github.try_auto_sync_ticket(root, ticket_id)
        if parent_id:
            dailies_github.try_auto_sync_ticket(root, parent_id)
    return find_ticket(load_queue(root), ticket_id)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    root = Path(args.root).resolve() if args.root else default_dailies_root()

    if args.command == "init":
        resolved = ensure_dailies_root(root)
        print_json({"ok": True, "dailies_root": resolved.as_posix()})
        return 0
    if args.command == "add-ticket":
        ticket = add_ticket(
            root,
            ticket_id=args.id,
            title=args.title,
            department=args.dept,
            brief=args.brief,
            branch=args.branch,
            owner_paths=args.owners,
            parent_id=args.parent,
            launch_scene=args.scene,
        )
        print_json(maybe_cli_auto_sync(root, ticket["id"], args.no_github))
        return 0
    if args.command == "reconcile-parents":
        changed = reconcile_all_parents(root)
        if not args.no_github and changed:
            import dailies_github

            for pid in changed:
                dailies_github.try_auto_sync_ticket(root, pid)
        print_json({"ok": True, "updated_parents": changed})
        return 0
    if args.command == "set-status":
        impl_flag = True if args.implemented else (False if args.not_implemented else None)
        ticket = set_status(root, args.id, args.status, branch=args.branch, implemented=impl_flag)
        print_json(maybe_cli_auto_sync(root, ticket["id"], args.no_github))
        return 0
    if args.command == "publish-take":
        ticket = publish_take(
            root,
            ticket_id=args.id,
            summary=args.summary,
            gif_path=args.gif,
            slomo_path=args.slomo,
            strip_path=args.strip,
            still_paths=args.stills,
            checks=parse_checks(args.checks),
            audio_paths=args.audio,
        )
        print_json(maybe_cli_auto_sync(root, ticket["id"], args.no_github))
        return 0
    if args.command == "apply-verdict":
        ticket = apply_verdict(
            root,
            ticket_id=args.id,
            verdict=args.verdict,
            note=args.note,
            redline_path=args.redline,
            source_media=args.source_media,
        )
        print_json(maybe_cli_auto_sync(root, ticket["id"], args.no_github))
        return 0
    if args.command == "next-work":
        print_json(
            get_next_work(
                root,
                department=args.dept,
                include_codebase=(True if args.include_codebase else None),
            )
        )
        return 0
    if args.command == "wave-plan":
        print_json(
            compute_wave_plan(
                root,
                wip_cap=int(args.wip_cap),
                max_wave=int(args.max_wave),
                include_codebase=(True if args.include_codebase else None),
            )
        )
        return 0
    if args.command == "list":
        data = load_queue(root)
        tickets = data["tickets"]
        if args.status:
            tickets = [t for t in tickets if t.get("status") == args.status]
        if args.dept:
            tickets = [t for t in tickets if t.get("department") == args.dept]
        print_json({"counts": compute_counts(data), "tickets": tickets})
        return 0
    if args.command == "export-carousel":
        print(build_carousel_markdown(root))
        return 0
    if args.command == "seed-sample":
        print_json(seed_sample_shot(root))
        return 0
    if args.command == "github-setup":
        import dailies_github

        print_json(dailies_github.setup_github(root, repo=args.repo, media_branch=args.media_branch))
        return 0
    if args.command == "sync-github":
        import dailies_github

        print_json(
            dailies_github.sync_all(
                root,
                pull=not args.no_pull,
                ticket_id=args.id,
            )
        )
        return 0
    if args.command == "add-request":
        print_json(add_request(root, text=args.text))
        return 0
    if args.command == "list-requests":
        print_json(list_requests(root, status=args.status))
        return 0
    if args.command == "resolve-request":
        print_json(resolve_request(root, req_id=args.id, ticket_ids=args.tickets, note=args.note))
        return 0
    if args.command == "launch-godot":
        print_json(
            launch_godot_scene(
                root,
                scene=args.scene,
                ticket_id=args.id,
                dry_run=bool(args.dry_run),
            )
        )
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
