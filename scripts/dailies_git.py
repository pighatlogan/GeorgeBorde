from contextlib import contextmanager
import fnmatch
import os
from pathlib import Path
import re
import subprocess
import time
from typing import Iterator

FALLBACK_PREFIXES = {"ANIM", "CMBT", "LVL", "VFX", "AUD", "QA", "CODE", "GAME", "GEN", "ART", "UI"}
FORBIDDEN_COMMIT_PREFIXES = (".dailies/", ".wistar/", ".godot/", "_tmp_showcase_frames/")
FORBIDDEN_FILE_PATTERNS = ("_tmp_visual_showcase*", "*.tmp", "*.log")
TICKET_TOKEN_RE = re.compile(r"\b([A-Za-z][A-Za-z0-9]*-\d+)\b")
REVERT_COMMIT_BODY_RE = re.compile(r"This reverts commit ([0-9a-f]{7,40})", re.IGNORECASE)
REVERTS_TRAILER_RE = re.compile(r"^Reverts:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
DAILIES_TICKET_TRAILER_RE = re.compile(r"^Dailies-Ticket:\s*([A-Za-z][A-Za-z0-9]*-\d+)\s*$", re.IGNORECASE | re.MULTILINE)

_METRICS_CACHE: dict[tuple[str, str], dict] = {}


def _cli():
    import dailies_cli

    return dailies_cli


def _run_git(repo_dir: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_dir), "-c", "core.quotepath=false", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def get_ticket_prefixes(root: Path, queue_data: dict | None = None) -> set[str]:
    cli = _cli()
    prefixes: set[str] = set(FALLBACK_PREFIXES)
    depts = cli.get_departments(root)
    if isinstance(depts, dict):
        for cfg in depts.values():
            if isinstance(cfg, dict):
                pref = str(cfg.get("prefix", "")).strip().upper()
                if pref:
                    prefixes.add(pref)
    data = queue_data if isinstance(queue_data, dict) else cli.load_queue(root)
    for ticket in data.get("tickets", []):
        tid = str(ticket.get("id", "")).strip().upper()
        if "-" in tid:
            pref = tid.split("-", 1)[0].strip()
            if pref:
                prefixes.add(pref)
    prefixes.discard("REQ")
    prefixes.discard("DEMO")
    return prefixes


def extract_ticket_ids(text: str, prefixes: set[str], allow_demo: bool = False) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    allowed = set(prefixes)
    if allow_demo:
        allowed.add("DEMO")
    for match in TICKET_TOKEN_RE.finditer(str(text or "")):
        tok = match.group(1).upper()
        pref = tok.split("-", 1)[0]
        if pref not in allowed:
            continue
        if tok not in seen:
            seen.add(tok)
            found.append(tok)
    return found


def parse_revert_info(subject: str, body: str = "") -> tuple[bool, list[str]]:
    subj_low = str(subject or "").strip().lower()
    is_rev = subj_low.startswith("revert ") or subj_low.startswith('revert "')
    shas: list[str] = []
    seen: set[str] = set()
    body_text = str(body or "")
    for m in REVERT_COMMIT_BODY_RE.finditer(body_text):
        sha = m.group(1).lower()
        if sha not in seen:
            seen.add(sha)
            shas.append(sha)
            is_rev = True
    for m in REVERTS_TRAILER_RE.finditer(body_text):
        raw_list = m.group(1)
        for tok in re.findall(r"\b([0-9a-f]{7,40})\b", raw_list, re.IGNORECASE):
            sha = tok.lower()
            if sha not in seen:
                seen.add(sha)
                shas.append(sha)
                is_rev = True
    return is_rev, shas


@contextmanager
def acquire_git_lock(dailies_root: Path, timeout_sec: float = 60.0) -> Iterator[None]:
    resolved = dailies_root.resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    lock_path = resolved / ".git_commit.lock"
    deadline = time.monotonic() + max(1.0, float(timeout_sec))
    acquired = False
    while not acquired:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
            os.close(fd)
            acquired = True
        except FileExistsError:
            try:
                if time.time() - lock_path.stat().st_mtime > 120.0:
                    lock_path.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Timed out waiting for git commit lock: {lock_path}")
            time.sleep(0.15)
    try:
        yield
    finally:
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass


def _normalize_rel_path(raw: str) -> str:
    cleaned = str(raw or "").strip().strip('"').replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


def _strip_godot_sidecar(rel_posix: str) -> str:
    for ext in (".uid", ".import"):
        if rel_posix.endswith(ext):
            return rel_posix[: -len(ext)]
    return rel_posix


def _is_forbidden_commit_path(rel_posix: str) -> bool:
    norm = _normalize_rel_path(rel_posix)
    if not norm:
        return True
    for pref in FORBIDDEN_COMMIT_PREFIXES:
        if norm == pref.rstrip("/") or norm.startswith(pref):
            return True
    name = norm.rsplit("/", 1)[-1]
    for pat in FORBIDDEN_FILE_PATTERNS:
        if fnmatch.fnmatchcase(name, pat) or fnmatch.fnmatchcase(norm, pat):
            return True
    return False


def file_matches_owner_paths(rel_posix: str, owner_paths: list[str]) -> bool:
    norm = _normalize_rel_path(rel_posix)
    if not norm or not owner_paths:
        return False
    base = _strip_godot_sidecar(norm)
    for raw_pat in owner_paths:
        pat = _normalize_rel_path(str(raw_pat))
        if not pat:
            continue
        has_wild = "*" in pat or "?" in pat
        for candidate in (norm, base):
            if has_wild:
                if fnmatch.fnmatchcase(candidate, pat):
                    return True
            else:
                pat_clean = pat.rstrip("/")
                if candidate == pat_clean or candidate.startswith(pat_clean + "/"):
                    return True
    return False


def _parse_porcelain_paths(stdout: str) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    for line in stdout.splitlines():
        if len(line) < 4:
            continue
        xy = line[:2]
        raw_path = line[3:].strip()
        if " -> " in raw_path:
            old_raw, new_raw = raw_path.split(" -> ", 1)
            old_p = _normalize_rel_path(old_raw)
            new_p = _normalize_rel_path(new_raw)
            if old_p:
                entries.append((xy, old_p))
            if new_p and new_p != old_p:
                entries.append((xy, new_p))
        else:
            norm = _normalize_rel_path(raw_path)
            if norm:
                entries.append((xy, norm))
    return entries


def collect_ticket_dirty_paths(
    repo_dir: Path,
    owner_paths: list[str],
    explicit_paths: list[str] | None = None,
    require_owner_paths: bool = True,
) -> list[str]:
    res = _run_git(repo_dir, ["status", "--porcelain", "-uall"])
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or "git status failed").strip())
    dirty_entries = _parse_porcelain_paths(res.stdout)
    matched: set[str] = set()

    if explicit_paths:
        normalized_explicit: list[str] = []
        repo_resolved = repo_dir.resolve()
        for raw in explicit_paths:
            cleaned = str(raw or "").strip()
            if not cleaned:
                continue
            cand = Path(cleaned)
            if cand.is_absolute():
                try:
                    rel_p = cand.resolve().relative_to(repo_resolved).as_posix()
                except ValueError as exc:
                    raise ValueError(f"Explicit commit path escapes repository: {cleaned}") from exc
            else:
                rel_p = _normalize_rel_path(cleaned)
            if _is_forbidden_commit_path(rel_p):
                raise ValueError(f"Refusing to commit forbidden path: {rel_p}")
            normalized_explicit.append(rel_p.rstrip("/"))
        if not normalized_explicit:
            raise ValueError("Explicit paths list resolved to empty.")

        for _, dirty_path in dirty_entries:
            if _is_forbidden_commit_path(dirty_path):
                continue
            dirty_base = _strip_godot_sidecar(dirty_path)
            for exp in normalized_explicit:
                if (
                    dirty_path == exp
                    or dirty_base == exp
                    or dirty_path.startswith(exp + "/")
                    or fnmatch.fnmatchcase(dirty_path, exp)
                ):
                    matched.add(dirty_path)
                    break
        for exp in normalized_explicit:
            if "*" in exp or "?" in exp:
                continue
            tracked = _run_git(repo_dir, ["ls-files", "--error-unmatch", "--", exp])
            if tracked.returncode == 0:
                if any(p == exp for _, p in dirty_entries):
                    matched.add(exp)
        return sorted(matched)

    cleaned_owners = [str(p).strip() for p in (owner_paths or []) if str(p).strip()]
    if not cleaned_owners:
        if require_owner_paths:
            raise ValueError(
                "Ticket has no owner_paths configured and no explicit paths were passed."
            )
        return []

    for _, dirty_path in dirty_entries:
        if _is_forbidden_commit_path(dirty_path):
            continue
        if file_matches_owner_paths(dirty_path, cleaned_owners):
            matched.add(dirty_path)
    return sorted(matched)


def _fetch_git_commits(repo_dir: Path, limit: int = 500, rev_range: str = "HEAD") -> list[tuple[str, str, str, str]]:
    args = [
        "log",
        "--no-merges",
        "-n",
        str(max(1, int(limit))),
        rev_range,
        "--pretty=format:%x1e%H%x1f%ad%x1f%s%x1f%b",
        "--date=iso-strict",
    ]
    res = _run_git(repo_dir, args)
    if res.returncode != 0:
        return []
    commits: list[tuple[str, str, str, str]] = []
    for raw_rec in res.stdout.split("\x1e"):
        rec = raw_rec.strip("\r\n")
        if not rec:
            continue
        parts = rec.split("\x1f", 3)
        if len(parts) >= 3:
            sha = parts[0].strip()
            cdate = parts[1].strip()
            subj = parts[2].strip()
            body = parts[3].strip() if len(parts) > 3 else ""
            if sha:
                commits.append((sha, cdate, subj, body))
    return commits


def inspect_commit(repo_dir: Path, commit_ref: str, prefixes: set[str]) -> dict | None:
    ref_clean = str(commit_ref or "").strip()
    if not ref_clean:
        return None
    res = _run_git(repo_dir, ["show", "-s", "--pretty=format:%H%x1f%ad%x1f%s%x1f%b", "--date=iso-strict", ref_clean])
    if res.returncode != 0:
        return None
    parts = res.stdout.strip().split("\x1f", 3)
    if len(parts) < 3 or not parts[0].strip():
        return None
    full_sha = parts[0].strip()
    cdate = parts[1].strip()
    subj = parts[2].strip()
    body = parts[3].strip() if len(parts) > 3 else ""
    is_rev, rev_shas = parse_revert_info(subj, body)
    tids = extract_ticket_ids(subj, prefixes)
    return {
        "sha": full_sha[:12],
        "full_sha": full_sha,
        "date": cdate,
        "subject": subj,
        "body": body,
        "ticket_ids": tids,
        "is_revert": is_rev,
        "reverted_shas": rev_shas,
    }


def _reverted_sha_matcher(reverted_prefixes: set[str], full_sha: str) -> bool:
    low = full_sha.lower()
    return any(low.startswith(pref) or pref.startswith(low[:7]) for pref in reverted_prefixes if len(pref) >= 7)


def list_active_ticket_commits(
    repo_dir: Path,
    ticket_id: str,
    prefixes: set[str],
    limit: int = 500,
) -> tuple[list[dict], list[dict]]:
    target = str(ticket_id or "").strip().upper()
    commits = _fetch_git_commits(repo_dir, limit=limit)
    reverted_shas: set[str] = set()
    ticket_revert_newest_idx: int | None = None
    for idx, (_, _, subj, body) in enumerate(commits):
        is_rev, rev_shas = parse_revert_info(subj, body)
        if not is_rev:
            continue
        for rs in rev_shas:
            reverted_shas.add(rs)
        rev_tids = extract_ticket_ids(subj, prefixes)
        for m in DAILIES_TICKET_TRAILER_RE.finditer(body):
            tok = m.group(1).upper()
            if tok not in rev_tids:
                rev_tids.append(tok)
        if not rev_shas and target in rev_tids and ticket_revert_newest_idx is None:
            ticket_revert_newest_idx = idx

    active_atomic: list[dict] = []
    bundled: list[dict] = []
    for idx, (full_sha, cdate, subj, body) in enumerate(commits):
        is_rev, _ = parse_revert_info(subj, body)
        if is_rev:
            continue
        tids = extract_ticket_ids(subj, prefixes)
        if target not in tids:
            continue
        reverted_by_ticket = ticket_revert_newest_idx is not None and idx > ticket_revert_newest_idx
        if _reverted_sha_matcher(reverted_shas, full_sha) or reverted_by_ticket:
            continue
        entry = {
            "sha": full_sha[:12],
            "full_sha": full_sha,
            "date": cdate,
            "subject": subj,
            "ticket_ids": tids,
        }
        if len(tids) == 1:
            active_atomic.append(entry)
        else:
            bundled.append(entry)
    return active_atomic, bundled


def find_latest_ticket_commit(
    repo_dir: Path,
    ticket_id: str,
    prefixes: set[str],
    limit: int = 300,
) -> dict | None:
    active_atomic, bundled = list_active_ticket_commits(repo_dir, ticket_id, prefixes, limit=limit)
    if active_atomic:
        return active_atomic[0]
    if bundled:
        return bundled[0]
    return None


def _strip_leading_ticket_id(summary: str, ticket_id: str) -> str:
    cleaned = str(summary or "").strip()
    if not cleaned:
        return ""
    pattern = re.compile(rf"^{re.escape(ticket_id)}\s*(?:\(Take\s+\d+\))?\s*[:\-—]*\s*", re.IGNORECASE)
    stripped = pattern.sub("", cleaned, count=1).strip()
    return stripped or cleaned


def _record_commit_on_ticket(
    ticket: dict,
    sha12: str,
    full_sha: str,
    take_num: int,
    subject: str,
    files: list[str],
    committed_at: str,
) -> None:
    ticket["landed_commit"] = sha12
    ticket["landed_commit_subject"] = subject
    ticket["landed_commit_bundled"] = False
    ticket["reverted"] = False
    commits_list = ticket.setdefault("commits", [])
    if not isinstance(commits_list, list):
        commits_list = []
        ticket["commits"] = commits_list
    for existing in commits_list:
        if isinstance(existing, dict) and str(existing.get("sha", "")) == sha12:
            existing["full_sha"] = full_sha
            existing["subject"] = subject
            if files and not existing.get("files"):
                existing["files"] = files
            existing["reverted"] = False
            return
    commits_list.append(
        {
            "sha": sha12,
            "full_sha": full_sha,
            "take": take_num,
            "subject": subject,
            "files": files,
            "committed_at": committed_at,
            "reverted": False,
            "revert_commit": "",
        }
    )


def commit_ticket(
    root: Path,
    ticket_id: str,
    summary: str = "",
    paths: list[str] | None = None,
    allow_unowned: bool = False,
) -> dict:
    cli = _cli()
    resolved_root = cli.ensure_dailies_root(root)
    repo_dir = resolved_root.parent
    if not (repo_dir / ".git").exists():
        raise ValueError("Workspace is not a git repository.")

    cleaned_id = cli.validate_ticket_id(ticket_id)
    with cli.QUEUE_LOCK:
        data = cli.load_queue(resolved_root)
        ticket = cli.find_ticket(data, cleaned_id)
        prefixes = get_ticket_prefixes(resolved_root, data)
        ticket_title = str(ticket.get("title", "")).strip()
        dept = str(ticket.get("department", "")).strip()
        status = str(ticket.get("status", "")).strip()
        cur_take = int(ticket.get("current_take", 0) or 0)
        owner_paths = [str(p) for p in ticket.get("owner_paths", []) if str(p).strip()]
        other_cooking = [
            (
                str(t.get("id", "")).upper(),
                [str(p) for p in t.get("owner_paths", []) if str(p).strip()],
            )
            for t in data.get("tickets", [])
            if str(t.get("id", "")).upper() != cleaned_id and t.get("status") == "cooking"
        ]

    take_num = cur_take + 1 if status in ("queued", "cooking", "revise") else max(1, cur_take)
    raw_summary = summary.strip() or ticket_title
    clean_summary = _strip_leading_ticket_id(raw_summary, cleaned_id)
    subject = f"{cleaned_id} (Take {take_num}): {clean_summary}" if clean_summary else f"{cleaned_id} (Take {take_num})"

    subject_tids = extract_ticket_ids(subject, prefixes, allow_demo=(cleaned_id.startswith("DEMO-")))
    if subject_tids != [cleaned_id]:
        raise ValueError(
            f"Commit subject references unexpected/multiple tickets ({subject_tids}). "
            f"Each George Borde ticket must have its own single-ticket commit."
        )

    with acquire_git_lock(resolved_root):
        target_paths = collect_ticket_dirty_paths(
            repo_dir,
            owner_paths,
            explicit_paths=paths,
            require_owner_paths=True,
        )
        if target_paths and not allow_unowned:
            for rel_p in target_paths:
                if owner_paths and file_matches_owner_paths(rel_p, owner_paths):
                    continue
                for other_id, other_owners in other_cooking:
                    if other_owners and file_matches_owner_paths(rel_p, other_owners):
                        raise ValueError(
                            f"Refusing to commit '{rel_p}' for {cleaned_id}: it belongs to cooking ticket {other_id}."
                        )

        if not target_paths:
            existing = find_latest_ticket_commit(repo_dir, cleaned_id, prefixes)
            if existing and len(existing.get("ticket_ids", [])) == 1:
                now = cli.utc_now_iso()
                with cli.QUEUE_LOCK:
                    data_now = cli.load_queue(resolved_root)
                    ticket_now = cli.find_ticket(data_now, cleaned_id)
                    _record_commit_on_ticket(
                        ticket_now,
                        existing["sha"],
                        existing["full_sha"],
                        take_num,
                        existing["subject"],
                        [],
                        existing.get("date") or now,
                    )
                    ticket_now["updated_at"] = now
                    cli.save_queue(resolved_root, data_now)
                return {
                    "ok": True,
                    "already_committed": True,
                    "id": cleaned_id,
                    "take": take_num,
                    "commit": existing["sha"],
                    "full_sha": existing["full_sha"],
                    "subject": existing["subject"],
                    "files": [],
                    "ticket": ticket_now,
                }
            raise ValueError(
                f"No dirty files matched for {cleaned_id} (owner_paths={owner_paths}). "
                f"Pass --paths / paths=[...] if files live outside default owner_paths."
            )

        _run_git(repo_dir, ["reset", "-q"])
        add_res = _run_git(repo_dir, ["add", "-A", "--", *target_paths])
        if add_res.returncode != 0:
            _run_git(repo_dir, ["reset", "-q"])
            raise RuntimeError(f"git add failed for {cleaned_id}: {(add_res.stderr or add_res.stdout).strip()}")

        staged_res = _run_git(repo_dir, ["diff", "--cached", "--name-only"])
        staged_files = [ln.strip() for ln in staged_res.stdout.splitlines() if ln.strip()]
        if not staged_files:
            _run_git(repo_dir, ["reset", "-q"])
            raise ValueError(f"No staged changes after git add for {cleaned_id}.")

        trailer_body = (
            f"Dailies-Ticket: {cleaned_id}\n"
            f"Dailies-Department: {dept}\n"
            f"Dailies-Take: {take_num}"
        )
        commit_res = _run_git(repo_dir, ["commit", "-m", subject, "-m", trailer_body])
        if commit_res.returncode != 0:
            _run_git(repo_dir, ["reset", "-q"])
            raise RuntimeError(
                f"git commit failed for {cleaned_id}: {(commit_res.stderr or commit_res.stdout).strip()}"
            )

        head_res = _run_git(repo_dir, ["rev-parse", "HEAD"])
        full_sha = head_res.stdout.strip()
        files_res = _run_git(repo_dir, ["show", "--pretty=format:", "--name-only", full_sha])
        committed_files = [ln.strip() for ln in files_res.stdout.splitlines() if ln.strip()]

    now = cli.utc_now_iso()
    with cli.QUEUE_LOCK:
        data_after = cli.load_queue(resolved_root)
        ticket_after = cli.find_ticket(data_after, cleaned_id)
        _record_commit_on_ticket(
            ticket_after,
            full_sha[:12],
            full_sha,
            take_num,
            subject,
            committed_files,
            now,
        )
        ticket_after["updated_at"] = now
        cli.save_queue(resolved_root, data_after)

    return {
        "ok": True,
        "already_committed": False,
        "id": cleaned_id,
        "take": take_num,
        "commit": full_sha[:12],
        "full_sha": full_sha,
        "subject": subject,
        "files": committed_files,
        "ticket": ticket_after,
    }


def revert_ticket(
    root: Path,
    ticket_id: str,
    reason: str = "",
    sha: str = "",
) -> dict:
    cli = _cli()
    resolved_root = cli.ensure_dailies_root(root)
    repo_dir = resolved_root.parent
    if not (repo_dir / ".git").exists():
        raise ValueError("Workspace is not a git repository.")

    cleaned_id = cli.validate_ticket_id(ticket_id)
    with cli.QUEUE_LOCK:
        data = cli.load_queue(resolved_root)
        ticket = cli.find_ticket(data, cleaned_id)
        prefixes = get_ticket_prefixes(resolved_root, data)
        ticket_title = str(ticket.get("title", "")).strip()
        dept = str(ticket.get("department", "")).strip()
        recorded_reverted = {
            str(c.get("sha", "")).lower()
            for c in ticket.get("commits", [])
            if isinstance(c, dict) and c.get("reverted") and c.get("sha")
        }

    target_shas: list[str] = []
    if sha.strip():
        ver_res = _run_git(repo_dir, ["rev-parse", "--verify", f"{sha.strip()}^{{commit}}"])
        if ver_res.returncode != 0:
            raise ValueError(f"Commit '{sha}' not found in repository.")
        full_sha = ver_res.stdout.strip()
        info = inspect_commit(repo_dir, full_sha, prefixes)
        if not info:
            raise ValueError(f"Unable to inspect commit '{sha}'.")
        tids = info["ticket_ids"]
        if cleaned_id not in tids:
            raise ValueError(f"Commit {full_sha[:12]} does not reference ticket {cleaned_id} (found {tids}).")
        if len(tids) > 1:
            raise ValueError(
                f"Cannot auto-revert bundled multi-ticket commit {full_sha[:12]} ({', '.join(tids)}). "
                f"Bundled commits touch multiple tickets and must be reverted manually."
            )
        target_shas = [full_sha]
    else:
        active_atomic, bundled = list_active_ticket_commits(repo_dir, cleaned_id, prefixes)
        filtered = [
            item["full_sha"]
            for item in active_atomic
            if item["sha"].lower() not in recorded_reverted
        ]
        if not filtered:
            if bundled:
                first_b = bundled[0]
                raise ValueError(
                    f"Cannot auto-revert {cleaned_id}: only bundled multi-ticket commit {first_b['sha']} "
                    f"({', '.join(first_b['ticket_ids'])}) exists in history."
                )
            raise ValueError(f"No active atomic commits found to revert for {cleaned_id}.")
        target_shas = filtered

    clean_reason = reason.strip()
    rev_subject = f'Revert "{cleaned_id}: {ticket_title}"'
    short_list = ", ".join(s[:12] for s in target_shas)
    rev_body = (
        f"Reverts: {short_list}\n"
        f"Dailies-Ticket: {cleaned_id}\n"
        f"Reason: {clean_reason or 'Reverted via George Borde'}"
    )

    with acquire_git_lock(resolved_root):
        _run_git(repo_dir, ["reset", "-q"])
        rev_res = _run_git(repo_dir, ["revert", "--no-commit", *target_shas])
        if rev_res.returncode != 0:
            _run_git(repo_dir, ["revert", "--abort"])
            raise RuntimeError(
                f"git revert failed for {cleaned_id}: {(rev_res.stderr or rev_res.stdout).strip()}"
            )
        staged = _run_git(repo_dir, ["diff", "--cached", "--name-only"])
        if not staged.stdout.strip():
            _run_git(repo_dir, ["revert", "--abort"])
            raise RuntimeError(f"git revert for {cleaned_id} produced no diff to commit.")
        c_res = _run_git(repo_dir, ["commit", "-m", rev_subject, "-m", rev_body])
        if c_res.returncode != 0:
            _run_git(repo_dir, ["revert", "--abort"])
            _run_git(repo_dir, ["reset", "-q"])
            raise RuntimeError(
                f"git commit for revert of {cleaned_id} failed: {(c_res.stderr or c_res.stdout).strip()}"
            )
        rev_full_sha = _run_git(repo_dir, ["rev-parse", "HEAD"]).stdout.strip()

    now = cli.utc_now_iso()
    reverted_prefixes = {s.lower() for s in target_shas}
    with cli.QUEUE_LOCK:
        data_after = cli.load_queue(resolved_root)
        ticket_after = cli.find_ticket(data_after, cleaned_id)
        for entry in ticket_after.get("commits", []):
            if not isinstance(entry, dict):
                continue
            e_full = str(entry.get("full_sha", "")).lower()
            e_short = str(entry.get("sha", "")).lower()
            if (e_full and e_full in reverted_prefixes) or (
                e_short and any(p.startswith(e_short) for p in reverted_prefixes)
            ):
                entry["reverted"] = True
                entry["revert_commit"] = rev_full_sha[:12]
                entry["reverted_at"] = now
                entry["revert_reason"] = clean_reason
        ticket_after["reverted"] = True
        ticket_after["revert_commit"] = rev_full_sha[:12]
        ticket_after["reverted_at"] = now
        ticket_after["revert_reason"] = clean_reason
        if dept == "codebase":
            ticket_after["implemented"] = False
            ticket_after["implemented_at"] = ""
        ticket_after["updated_at"] = now
        cli.save_queue(resolved_root, data_after)

    return {
        "ok": True,
        "id": cleaned_id,
        "revert_commit": rev_full_sha[:12],
        "full_sha": rev_full_sha,
        "reverted_commits": [s[:12] for s in target_shas],
        "reason": clean_reason,
        "ticket": ticket_after,
    }


def _summarize_commit_window(
    commits: list[tuple[str, str, str, str]],
    prefixes: set[str],
) -> dict:
    atomic_list: list[tuple[int, str, str, str]] = []
    bundled_list: list[dict] = []
    untracked_count = 0
    revert_list: list[dict] = []

    for idx, (full_sha, _, subj, body) in enumerate(commits):
        is_rev, rev_shas = parse_revert_info(subj, body)
        tids = extract_ticket_ids(subj, prefixes)
        if is_rev:
            for m in DAILIES_TICKET_TRAILER_RE.finditer(body):
                tok = m.group(1).upper()
                if tok not in tids:
                    tids.append(tok)
            revert_list.append(
                {
                    "_idx": idx,
                    "commit": full_sha[:12],
                    "subject": subj,
                    "tickets": tids,
                    "reverted_shas": rev_shas,
                }
            )
            continue

        if len(tids) == 1:
            atomic_list.append((idx, full_sha, subj, tids[0]))
        elif len(tids) > 1:
            bundled_list.append({"commit": full_sha[:12], "subject": subj, "tickets": tids})
        else:
            untracked_count += 1

    reverted_sha_prefixes: set[str] = set()
    reverted_ticket_newest_idx: dict[str, int] = {}
    for rev in revert_list:
        if rev["reverted_shas"]:
            for rs in rev["reverted_shas"]:
                reverted_sha_prefixes.add(rs.lower())
        else:
            for tid in rev["tickets"]:
                if tid not in reverted_ticket_newest_idx:
                    reverted_ticket_newest_idx[tid] = rev["_idx"]

    reverted_atomic_commits = 0
    reverted_tickets: set[str] = set()
    tickets_with_atomic: set[str] = set()
    for idx, full_sha, _, tid in atomic_list:
        tickets_with_atomic.add(tid)
        rev_idx = reverted_ticket_newest_idx.get(tid)
        reverted_by_tid = rev_idx is not None and idx > rev_idx
        if _reverted_sha_matcher(reverted_sha_prefixes, full_sha) or reverted_by_tid:
            reverted_atomic_commits += 1
            reverted_tickets.add(tid)

    atomic_count = len(atomic_list)
    bundled_count = len(bundled_list)
    ticket_total = atomic_count + bundled_count
    atomic_share_pct = round((100.0 * atomic_count / ticket_total), 1) if ticket_total > 0 else 100.0
    commit_revert_rate_pct = (
        round((100.0 * reverted_atomic_commits / atomic_count), 2) if atomic_count > 0 else 0.0
    )
    tickets_atomic_count = len(tickets_with_atomic)
    ticket_revert_rate_pct = (
        round((100.0 * len(reverted_tickets) / tickets_atomic_count), 2)
        if tickets_atomic_count > 0
        else 0.0
    )

    return {
        "total_commits": len(commits),
        "atomic_ticket_commits": atomic_count,
        "bundled_ticket_commits": bundled_count,
        "untracked_commits": untracked_count,
        "atomic_share_pct": atomic_share_pct,
        "revert_commits": len(revert_list),
        "reverted_atomic_commits": reverted_atomic_commits,
        "tickets_with_atomic_commits": tickets_atomic_count,
        "reverted_tickets": sorted(reverted_tickets),
        "commit_revert_rate_pct": commit_revert_rate_pct,
        "ticket_revert_rate_pct": ticket_revert_rate_pct,
        "recent_bundled": bundled_list[:5],
        "recent_reverts": [{k: v for k, v in r.items() if k != "_idx"} for r in revert_list[:5]],
    }


def compute_git_metrics(root: Path, limit: int = 500, since_commit: str = "") -> dict:
    cli = _cli()
    resolved_root = cli.ensure_dailies_root(root)
    repo_dir = resolved_root.parent
    if not (repo_dir / ".git").exists():
        return {"available": False}

    head_res = _run_git(repo_dir, ["rev-parse", "HEAD"])
    if head_res.returncode != 0 or not head_res.stdout.strip():
        return {"available": False}
    head_sha = head_res.stdout.strip()

    cfg = cli.load_project_config(resolved_root)
    effective_since = str(since_commit or cfg.get("atomic_commits_since", "")).strip()
    prefixes = get_ticket_prefixes(resolved_root)

    all_commits = _fetch_git_commits(repo_dir, limit=limit, rev_range="HEAD")
    all_time_summary = _summarize_commit_window(all_commits, prefixes)

    since_summary: dict | None = None
    if effective_since:
        check_ref = _run_git(repo_dir, ["cat-file", "-e", f"{effective_since}^{{commit}}"])
        if check_ref.returncode == 0:
            since_commits = _fetch_git_commits(repo_dir, limit=limit, rev_range=f"{effective_since}..HEAD")
            since_summary = _summarize_commit_window(since_commits, prefixes)

    return {
        "available": True,
        "head": head_sha[:12],
        "atomic_commits_since": effective_since,
        "all_time": all_time_summary,
        "since_policy": since_summary,
        "active_window": "since_policy" if since_summary is not None else "all_time",
    }


def get_cached_git_metrics(root: Path, limit: int = 300) -> dict:
    resolved_root = Path(root).resolve()
    repo_dir = resolved_root.parent
    if not (repo_dir / ".git").exists():
        return {"available": False}
    head_res = _run_git(repo_dir, ["rev-parse", "HEAD"])
    if head_res.returncode != 0 or not head_res.stdout.strip():
        return {"available": False}
    head_sha = head_res.stdout.strip()
    cfg_since = str(_cli().load_project_config(resolved_root).get("atomic_commits_since", "")).strip()
    key = (str(repo_dir), f"{head_sha}:{cfg_since}")
    cached = _METRICS_CACHE.get(key)
    if cached is not None:
        return cached
    computed = compute_git_metrics(resolved_root, limit=limit, since_commit=cfg_since)
    if len(_METRICS_CACHE) > 16:
        _METRICS_CACHE.clear()
    _METRICS_CACHE[key] = computed
    return computed
