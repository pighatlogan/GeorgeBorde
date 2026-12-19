import base64
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import copy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import dailies_cli

GH_FALLBACK_PATH = (
    Path.home()
    / "AppData"
    / "Local"
    / "Microsoft"
    / "WinGet"
    / "Packages"
    / "GitHub.cli_Microsoft.Winget.Source_8wekyb3d8bbwe"
    / "bin"
    / "gh.exe"
)
DEFAULT_GITHUB_APP_CONFIG_PATH = Path.home() / ".config" / "george-borde" / "github_app.json"
PLUGIN_CONFIG_GLOB_ROOT = Path.home() / ".gemini" / "config" / "plugins"
_SHA256_DIGEST_INFO_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")
_BOT_TOKEN_CACHE: dict[tuple[str, str], tuple[str, float]] = {}
_BOT_TOKEN_LOCK = threading.Lock()
_SYNC_QUEUE_LOCK = threading.Lock()
_SYNC_QUEUE_EVENT = threading.Event()
_SYNC_PENDING: deque[tuple[Path, str]] = deque()
_SYNC_PENDING_KEYS: set[tuple[str, str]] = set()
_SYNC_WORKER_STARTED = False
_SYNC_STATUS: dict = {
    "active_ticket": "",
    "completed_count": 0,
    "last_synced_at": "",
    "errors": [],
}

GITHUB_LABELS = {
    "dailies": ("ff2a3c", "Tracked in George Borde"),
    "playtest": ("eab308", "Milestone build playtest session & director checklist"),
    "status:queued": ("64748b", "Queued for cooking"),
    "status:cooking": ("6366f1", "Department actively cooking"),
    "status:in_review": ("0ea5e9", "Ready for director review"),
    "status:revise": ("f59e0b", "Director requested revision"),
    "split": ("a855f7", "Split into smaller issues"),
    "status:approved": ("22c55e", "Director approved"),
    "status:killed": ("ef4444", "Director killed"),
    "implemented": ("10b981", "Codebase change implemented and verified in repo"),
    "pending-implementation": ("f59e0b", "Codebase ticket awaiting 2 AM - 7 AM implementation"),
}


def find_gh_exe() -> str:
    resolved = shutil.which("gh")
    if resolved:
        return resolved
    fallback = Path(GH_FALLBACK_PATH)
    if fallback.is_file():
        return str(fallback)
    raise FileNotFoundError("GitHub CLI (gh) was not found on PATH or default WinGet location.")


def detect_github_repo(repo_dir: Path, dailies_root: Path | None = None) -> str:
    try:
        res = subprocess.run(
            ["git", "-C", str(repo_dir), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            check=True,
        )
        remote = res.stdout.strip()
        match = re.search(r"github\.com[:/]([^/]+/[^/.]+?)(?:\.git)?$", remote)
        if match:
            return match.group(1)
    except Exception:
        pass
    effective_root = dailies_root if dailies_root is not None else (repo_dir / ".dailies")
    cfg = dailies_cli.load_project_config(effective_root)
    return str(cfg.get("github_repo", "")).strip()


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _der_read_tlv(buf: bytes, offset: int) -> tuple[int, bytes, int]:
    if offset >= len(buf):
        raise ValueError("Truncated ASN.1 DER buffer.")
    tag = buf[offset]
    offset += 1
    if offset >= len(buf):
        raise ValueError("Truncated ASN.1 DER length.")
    first_len = buf[offset]
    offset += 1
    if first_len < 0x80:
        length = first_len
    else:
        num_bytes = first_len & 0x7F
        if num_bytes == 0 or offset + num_bytes > len(buf):
            raise ValueError("Invalid ASN.1 DER length encoding.")
        length = int.from_bytes(buf[offset : offset + num_bytes], "big")
        offset += num_bytes
    end = offset + length
    if end > len(buf):
        raise ValueError("ASN.1 DER element exceeds buffer.")
    return tag, buf[offset:end], end


def _parse_rsa_private_key_der(der_bytes: bytes) -> tuple[int, int]:
    tag, seq_body, _ = _der_read_tlv(der_bytes, 0)
    if tag != 0x30:
        raise ValueError("Expected ASN.1 SEQUENCE for RSA private key.")
    pos = 0
    fields: list[tuple[int, bytes]] = []
    while pos < len(seq_body):
        el_tag, el_val, pos = _der_read_tlv(seq_body, pos)
        fields.append((el_tag, el_val))
    # PKCS#8 PrivateKeyInfo: [INTEGER version, SEQUENCE algId, OCTET STRING privateKey]
    if len(fields) >= 3 and fields[0][0] == 0x02 and fields[1][0] == 0x30 and fields[2][0] == 0x04:
        return _parse_rsa_private_key_der(fields[2][1])
    # PKCS#1 RSAPrivateKey: [version, n, e, d, ...]
    if len(fields) >= 4 and all(fields[i][0] == 0x02 for i in range(4)):
        n = int.from_bytes(fields[1][1], "big")
        d = int.from_bytes(fields[3][1], "big")
        if n <= 0 or d <= 0:
            raise ValueError("Invalid RSA modulus or private exponent.")
        return n, d
    raise ValueError("Unsupported RSA private key format.")


def _load_rsa_private_key(pem_path: Path) -> tuple[int, int]:
    pem_text = pem_path.read_text(encoding="utf-8")
    b64_lines = [
        line.strip()
        for line in pem_text.splitlines()
        if line.strip() and not line.strip().startswith("-----")
    ]
    if not b64_lines:
        raise ValueError(f"Empty PEM private key file: {pem_path}")
    der_bytes = base64.b64decode("".join(b64_lines))
    return _parse_rsa_private_key_der(der_bytes)


def _make_github_app_jwt(app_id: str, pem_path: Path) -> str:
    n, d = _load_rsa_private_key(pem_path)
    now = int(time.time())
    header = {"alg": "RS256", "typ": "JWT"}
    payload = {
        "iat": now - 60,
        "exp": now + 540,
        "iss": str(app_id).strip(),
    }
    signing_input = (
        f"{_b64url_encode(json.dumps(header, separators=(',', ':')).encode('utf-8'))}."
        f"{_b64url_encode(json.dumps(payload, separators=(',', ':')).encode('utf-8'))}"
    ).encode("ascii")
    digest = hashlib.sha256(signing_input).digest()
    t = _SHA256_DIGEST_INFO_PREFIX + digest
    k = (n.bit_length() + 7) // 8
    if k < len(t) + 11:
        raise ValueError("RSA key size too small for RS256.")
    ps = b"\xff" * (k - len(t) - 3)
    em = b"\x00\x01" + ps + b"\x00" + t
    sig_int = pow(int.from_bytes(em, "big"), d, n)
    sig_bytes = sig_int.to_bytes(k, "big")
    return f"{signing_input.decode('ascii')}.{_b64url_encode(sig_bytes)}"


def _github_app_http(
    path: str,
    jwt_token: str,
    method: str = "GET",
    payload: dict | None = None,
    allow_404: bool = False,
) -> dict | list | None:
    url = f"https://api.github.com/{path.lstrip('/')}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {jwt_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "GeorgeBorde-Dailies",
            **({"Content-Type": "application/json"} if data is not None else {}),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        if allow_404 and exc.code == 404:
            return None
        body = exc.read().decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"GitHub App API {method} {path} failed (HTTP {exc.code}): {body}") from exc


def load_github_app_config(dailies_root: Path | None = None) -> dict | None:
    env_app_id = os.environ.get("GEORGE_BORDE_GITHUB_APP_ID", "").strip()
    env_key_path = os.environ.get("GEORGE_BORDE_GITHUB_APP_KEY_PATH", "").strip()
    env_inst_id = os.environ.get("GEORGE_BORDE_GITHUB_APP_INSTALLATION_ID", "").strip()
    if env_app_id and env_key_path:
        key_file = Path(env_key_path).expanduser()
        if key_file.is_file():
            return {
                "app_id": env_app_id,
                "private_key_path": str(key_file),
                "installation_id": env_inst_id,
            }

    candidates: list[dict] = []
    if dailies_root is not None:
        proj_cfg = dailies_cli.load_project_config(dailies_root)
        app_block = proj_cfg.get("github_app")
        if isinstance(app_block, dict):
            candidates.append(app_block)

    config_files: list[Path] = []
    env_cfg_path = os.environ.get("GEORGE_BORDE_GITHUB_APP_CONFIG", "").strip()
    if env_cfg_path:
        config_files.append(Path(env_cfg_path).expanduser())
    config_files.append(DEFAULT_GITHUB_APP_CONFIG_PATH)
    if PLUGIN_CONFIG_GLOB_ROOT.is_dir():
        config_files.extend(sorted(PLUGIN_CONFIG_GLOB_ROOT.glob("*/github_app.json")))

    for cfg_file in config_files:
        if not cfg_file.is_file():
            continue
        try:
            loaded = json.loads(cfg_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                candidates.append(loaded)
        except Exception:
            pass

    for cfg in candidates:
        if cfg.get("enabled") is False:
            continue
        app_id = str(cfg.get("app_id", "")).strip()
        key_raw = str(cfg.get("private_key_path", "")).strip()
        inst_id = str(cfg.get("installation_id", "")).strip()
        if not app_id or not key_raw:
            continue
        key_file = Path(key_raw).expanduser()
        if key_file.is_file():
            return {
                "app_id": app_id,
                "private_key_path": str(key_file),
                "installation_id": inst_id,
            }
    return None


def _extract_repo_from_endpoint(endpoint: str) -> str:
    match = re.match(r"^/?repos/([^/]+/[^/]+)(?:/|$|\?)", str(endpoint or "").strip())
    return match.group(1) if match else ""


def get_bot_token(repo: str, dailies_root: Path | None = None) -> str | None:
    env_pat = os.environ.get("GEORGE_BORDE_BOT_TOKEN", "").strip()
    if env_pat:
        return env_pat

    clean_repo = str(repo or "").strip()
    if not clean_repo:
        return None
    app_cfg = load_github_app_config(dailies_root)
    if not app_cfg:
        return None

    app_id = app_cfg["app_id"]
    key_path = Path(app_cfg["private_key_path"])
    cache_key = (app_id, clean_repo.lower())
    now = time.time()

    with _BOT_TOKEN_LOCK:
        cached = _BOT_TOKEN_CACHE.get(cache_key)
        if cached and cached[1] > now + 120:
            return cached[0]

    jwt_token = _make_github_app_jwt(app_id, key_path)
    installation_id = app_cfg.get("installation_id", "")
    if not installation_id:
        inst = _github_app_http(f"repos/{clean_repo}/installation", jwt_token, "GET", allow_404=True)
        if not isinstance(inst, dict) or not inst.get("id"):
            return None
        installation_id = str(inst["id"])

    token_resp = _github_app_http(
        f"app/installations/{installation_id}/access_tokens",
        jwt_token,
        "POST",
        {},
    )
    if not isinstance(token_resp, dict) or not token_resp.get("token"):
        raise RuntimeError(f"Failed to mint GitHub App installation token for {clean_repo}.")

    token = str(token_resp["token"])
    expires_at = now + 3000.0
    raw_exp = str(token_resp.get("expires_at", "")).strip()
    if raw_exp:
        try:
            dt = datetime.fromisoformat(raw_exp.replace("Z", "+00:00"))
            expires_at = dt.astimezone(timezone.utc).timestamp()
        except ValueError:
            pass

    with _BOT_TOKEN_LOCK:
        _BOT_TOKEN_CACHE[cache_key] = (token, expires_at)
    return token


def gh_api(
    endpoint: str,
    method: str = "GET",
    payload: dict | None = None,
    allow_404: bool = False,
    actor: str = "bot",
    repo: str = "",
    dailies_root: Path | None = None,
) -> dict | list | None:
    gh_exe = find_gh_exe()
    cmd = [gh_exe, "api", "--method", method, endpoint]
    input_bytes: bytes | None = None
    if payload is not None:
        cmd.extend(["--input", "-"])
        input_bytes = json.dumps(payload).encode("utf-8")

    env: dict[str, str] | None = None
    if actor == "bot":
        effective_repo = repo.strip() or _extract_repo_from_endpoint(endpoint)
        bot_token = get_bot_token(effective_repo, dailies_root=dailies_root)
        if bot_token:
            env = dict(os.environ)
            env["GH_TOKEN"] = bot_token
            env.pop("GITHUB_TOKEN", None)

    res = subprocess.run(cmd, input=input_bytes, capture_output=True, env=env)
    stdout_txt = res.stdout.decode("utf-8", errors="replace").strip()
    stderr_txt = res.stderr.decode("utf-8", errors="replace").strip()
    if res.returncode != 0:
        if allow_404 and ("HTTP 404" in stderr_txt or "404 Not Found" in stderr_txt):
            return None
        raise RuntimeError(f"gh api {method} {endpoint} failed: {stderr_txt or stdout_txt}")
    if not stdout_txt:
        return None
    return json.loads(stdout_txt)


def ensure_labels(repo: str, root: Path | None = None) -> list[str]:
    labels_to_ensure = dict(GITHUB_LABELS)
    for dept_key, info in dailies_cli.get_departments(root).items():
        color = str(info.get("color", "38bdf8")).lstrip(dailies_cli.HASH_CHAR).strip() or "38bdf8"
        label_text = str(info.get("label", dept_key)).strip() or dept_key
        labels_to_ensure[f"dept:{dept_key}"] = (color, f"{label_text} department")
    existing_raw = gh_api(f"repos/{repo}/labels?per_page=100", "GET")
    existing_names = {
        str(item.get("name", ""))
        for item in (existing_raw if isinstance(existing_raw, list) else [])
    }
    created: list[str] = []
    for name, (color, description) in labels_to_ensure.items():
        if name not in existing_names:
            gh_api(
                f"repos/{repo}/labels",
                "POST",
                {"name": name, "color": color, "description": description},
            )
            created.append(name)
    return created


def ensure_media_branch(repo: str, branch: str = "dailies-media") -> bool:
    ref = gh_api(f"repos/{repo}/git/ref/heads/{branch}", "GET", allow_404=True)
    if isinstance(ref, dict) and ref.get("object"):
        return False
    blob = gh_api(
        f"repos/{repo}/git/blobs",
        "POST",
        {"content": "dailies media storage branch\n", "encoding": "utf-8"},
    )
    tree = gh_api(
        f"repos/{repo}/git/trees",
        "POST",
        {
            "tree": [
                {
                    "path": ".keep",
                    "mode": "100644",
                    "type": "blob",
                    "sha": blob["sha"],
                }
            ]
        },
    )
    commit = gh_api(
        f"repos/{repo}/git/commits",
        "POST",
        {
            "message": "Initialize dailies-media branch",
            "tree": tree["sha"],
            "parents": [],
        },
    )
    gh_api(
        f"repos/{repo}/git/refs",
        "POST",
        {"ref": f"refs/heads/{branch}", "sha": commit["sha"]},
    )
    return True


def blob_media_url(repo: str, branch: str, remote_path: str) -> str:
    clean_rel = remote_path.lstrip("/")
    return f"https://github.com/{repo}/blob/{branch}/{clean_rel}?raw=true"


def upload_media_batch(
    repo: str,
    branch: str,
    items: list[tuple[Path, str]],
    commit_message: str,
) -> dict[str, str]:
    deduped: list[tuple[Path, str]] = []
    seen_rels: set[str] = set()
    for local_path, remote_path in items:
        clean_rel = remote_path.lstrip("/")
        if not clean_rel or clean_rel in seen_rels or not local_path.is_file():
            continue
        seen_rels.add(clean_rel)
        deduped.append((local_path, clean_rel))

    if not deduped:
        return {}

    def create_blob(entry: tuple[Path, str]) -> tuple[str, str]:
        local_path, clean_rel = entry
        b64 = base64.b64encode(local_path.read_bytes()).decode("ascii")
        blob = gh_api(
            f"repos/{repo}/git/blobs",
            "POST",
            {"content": b64, "encoding": "base64"},
        )
        return clean_rel, str(blob["sha"])

    blob_shas: dict[str, str] = {}
    max_workers = max(1, min(6, len(deduped)))
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        for clean_rel, sha in pool.map(create_blob, deduped):
            blob_shas[clean_rel] = sha

    tree_entries = [
        {"path": clean_rel, "mode": "100644", "type": "blob", "sha": sha}
        for clean_rel, sha in blob_shas.items()
    ]

    last_exc: Exception | None = None
    for attempt in range(1, 4):
        try:
            ref = gh_api(f"repos/{repo}/git/ref/heads/{branch}", "GET", allow_404=True)
            if not isinstance(ref, dict) or not ref.get("object"):
                ensure_media_branch(repo, branch)
                ref = gh_api(f"repos/{repo}/git/ref/heads/{branch}", "GET")
            head_sha = str(ref["object"]["sha"])
            head_commit = gh_api(f"repos/{repo}/git/commits/{head_sha}", "GET")
            base_tree_sha = str(head_commit["tree"]["sha"])
            new_tree = gh_api(
                f"repos/{repo}/git/trees",
                "POST",
                {"base_tree": base_tree_sha, "tree": tree_entries},
            )
            new_commit = gh_api(
                f"repos/{repo}/git/commits",
                "POST",
                {
                    "message": commit_message,
                    "tree": str(new_tree["sha"]),
                    "parents": [head_sha],
                },
            )
            gh_api(
                f"repos/{repo}/git/refs/heads/{branch}",
                "PATCH",
                {"sha": str(new_commit["sha"]), "force": False},
            )
            last_exc = None
            break
        except RuntimeError as exc:
            last_exc = exc
            if attempt < 3:
                time.sleep(0.4 * attempt)

    if last_exc is not None:
        raise last_exc

    return {clean_rel: blob_media_url(repo, branch, clean_rel) for clean_rel in blob_shas}


def upload_media_file(repo: str, branch: str, local_path: Path, remote_path: str) -> str:
    clean_rel = remote_path.lstrip("/")
    urls = upload_media_batch(repo, branch, [(local_path, clean_rel)], f"Upload {clean_rel}")
    return urls.get(clean_rel, blob_media_url(repo, branch, clean_rel))


def setup_github(root: Path, repo: str = "", media_branch: str = "dailies-media") -> dict:
    resolved_root = dailies_cli.ensure_dailies_root(root)
    target_repo = repo.strip() or detect_github_repo(resolved_root.parent, dailies_root=resolved_root)
    if not target_repo:
        raise ValueError("Could not detect GitHub repository. Pass repo or set github_repo in project.json.")
    target_branch = media_branch.strip() or "dailies-media"
    created_labels = ensure_labels(target_repo, root=resolved_root)
    branch_created = ensure_media_branch(target_repo, target_branch)

    data = dailies_cli.load_queue(resolved_root)
    data["github"] = {
        "enabled": True,
        "repo": target_repo,
        "media_branch": target_branch,
        "last_sync_at": dailies_cli.utc_now_iso(),
    }
    dailies_cli.save_queue(resolved_root, data)
    return {
        "ok": True,
        "repo": target_repo,
        "media_branch": target_branch,
        "created_labels": created_labels,
        "media_branch_created": branch_created,
    }


def desired_labels_for_ticket(ticket: dict) -> list[str]:
    labels = ["dailies"]
    dept = str(ticket.get("department", "")).strip()
    status = str(ticket.get("status", "")).strip()
    if dept:
        labels.append(f"dept:{dept}")
    if dept in ("dailies_qa", "qa"):
        labels.append("playtest")
    if status:
        labels.append(f"status:{status}")
    if dailies_cli.is_split_ticket(ticket):
        labels.append("split")
    if bool(ticket.get("implemented")):
        labels.append("implemented")
    elif dept == "codebase" and status != "killed":
        labels.append("pending-implementation")
    return labels


def format_issue_body(ticket: dict, dailies_root: Path | None = None) -> str:
    dept = str(ticket.get("department", ""))
    dept_label = dailies_cli.get_departments(dailies_root).get(dept, {}).get("label", dept)
    owners = ", ".join(f"`{p}`" for p in ticket.get("owner_paths", [])) or "Default department lanes"
    branch = ticket.get("branch", "") or "TBD"
    parent_id = str(ticket.get("parent_id", "")).strip()
    brief = ticket.get("brief", "") or ticket.get("title", "")
    lines = [
        "| Field | Value |",
        "| :--- | :--- |",
        f"| **Ticket ID** | `{ticket['id']}` |",
        f"| **Department** | {dept_label} (`{dept}`) |",
        f"| **Branch** | `{branch}` |",
        f"| **Owner Paths** | {owners} |",
    ]
    if dept == "codebase" or "implemented" in ticket:
        impl_done = bool(ticket.get("implemented"))
        impl_at = str(ticket.get("implemented_at", "")).strip()
        impl_text = (
            f"Implemented (`{impl_at}`)"
            if impl_done and impl_at
            else ("Implemented" if impl_done else "Pending (2:00 AM – 7:00 AM window)")
        )
        lines.append(f"| **Implementation** | {impl_text} |")
    if parent_id:
        lines.append(f"| **Parent Milestone QA** | `{parent_id}` |")
    split_from = str(ticket.get("split_from", "")).strip()
    if split_from:
        lines.append(f"| **Split From** | `{split_from}` |")
    split_into = [str(x).strip() for x in (ticket.get("split_into") or []) if str(x).strip()]
    if split_into:
        lines.append(f"| **Split Into** | {', '.join(f'`{x}`' for x in split_into)} |")
    ev = ticket.get("wistar_evidence")
    if isinstance(ev, dict):
        pos = ev.get("pos", [])
        pos_str = f"({pos[0]}, {pos[1]}, {pos[2]})" if isinstance(pos, list) and len(pos) >= 3 else ""
        if pos_str:
            lines.append(f"| **Wistar Coordinates** | `{ev.get('scene_key', '')}` `{ev.get('kind', '')}` `{pos_str}` |")
    lines.extend(
        [
            "",
            f"{dailies_cli.HASH_CHAR * 3} Director Brief",
            brief,
        ]
    )
    return "\n".join(lines)


def format_take_comment(ticket: dict, take: dict) -> str:
    take_num = take.get("take", 1)
    checks = take.get("checks", {})
    gh_media = take.get("github_media", {})
    check_row = " | ".join(f"`{k}`: **{v}**" for k, v in checks.items())
    lines = [
        f"{dailies_cli.HASH_CHAR * 3} Take {take_num} — {ticket['id']}",
        take.get("summary", ""),
        "",
        f"**Checks:** {check_row}" if check_row else "",
        "",
    ]
    wistar_rep = take.get("wistar_report")
    if isinstance(wistar_rep, dict) and wistar_rep.get("summary"):
        lines.extend([f"**Wistar Mazerunner Report:** {wistar_rep.get('summary')}", ""])
    if gh_media.get("video"):
        lines.extend([f"**Loop Video (.mp4):** [Watch / Download]({gh_media['video']})", ""])
    if gh_media.get("slomo_video"):
        lines.extend([f"**Slow-Mo Video (.mp4):** [Watch / Download]({gh_media['slomo_video']})", ""])
    if gh_media.get("gif"):
        lines.extend([f"**Loop GIF**", f"![{ticket['id']} Take {take_num} GIF]({gh_media['gif']})", ""])
    if gh_media.get("slomo"):
        lines.extend([f"**Slow-Mo**", f"![{ticket['id']} Take {take_num} Slow-Mo]({gh_media['slomo']})", ""])
    if gh_media.get("strip"):
        lines.extend([f"**6-Frame Contact Strip**", f"![{ticket['id']} Take {take_num} Strip]({gh_media['strip']})", ""])
    if gh_media.get("wistar_map"):
        lines.extend([f"**Wistar Coverage Map**", f"![{ticket['id']} Take {take_num} Wistar Map]({gh_media['wistar_map']})", ""])
    for v_item in gh_media.get("variants", []):
        if isinstance(v_item, dict) and v_item.get("url"):
            lines.append(f"- **Variant {v_item.get('key', '')}** ({v_item.get('label', '')}): [View]({v_item['url']})")
    if gh_media.get("variants"):
        lines.append("")
    for idx, url in enumerate(gh_media.get("stills", []), start=1):
        lines.extend([f"**Still {idx}**", f"![{ticket['id']} Take {take_num} Still {idx}]({url})", ""])
    for idx, url in enumerate(gh_media.get("audio", []), start=1):
        clip_name = Path(url.split("?")[0]).name
        lines.extend([f"**Audio Clip {idx} ({clip_name}):** [Listen / Download]({url})", ""])
    return "\n".join(lines).strip()


def format_review_comment(ticket: dict, take_num: int, review: dict) -> str:
    verdict = str(review.get("verdict", "")).upper()
    note = str(review.get("note", "")).strip()
    picked = str(review.get("picked_variant", "")).strip()
    redline_url = str(review.get("github_redline_url", "")).strip()
    take_label = f" (Take {take_num})" if take_num > 0 else ""
    lines = [
        f"{dailies_cli.HASH_CHAR * 3} Director Red-Marker Review{take_label} — `{verdict}`",
    ]
    if picked:
        lines.append(f"**Picked Variant:** `{picked}`")
    if note:
        lines.extend(["", f"> {note}"])
    if redline_url:
        alt_label = f"{ticket['id']} Take {take_num} Redline" if take_num > 0 else f"{ticket['id']} Redline"
        lines.extend(["", f"![{alt_label}]({redline_url})"])
    return "\n".join(lines)


def format_approval_summary_comment(ticket: dict) -> str:
    status = str(ticket.get("status", "approved"))
    is_split = dailies_cli.is_split_ticket(ticket)
    if status == "approved":
        heading = f"{dailies_cli.HASH_CHAR * 3} Approved Summary — {ticket['id']}"
    elif status == "killed" and is_split:
        heading = f"{dailies_cli.HASH_CHAR * 3} Split Summary — {ticket['id']}"
    else:
        heading = f"{dailies_cli.HASH_CHAR * 3} Killed Summary — {ticket['id']}"

    takes = ticket.get("takes", [])
    lines = [heading, ""]
    if str(ticket.get("department", "")) == "codebase" or bool(ticket.get("implemented")):
        impl_done = bool(ticket.get("implemented"))
        impl_at = str(ticket.get("implemented_at", "")).strip()
        impl_text = (
            f"Implemented (`{impl_at}`)"
            if impl_done and impl_at
            else ("Implemented" if impl_done else "Pending (2:00 AM – 7:00 AM window)")
        )
        lines.extend([f"**Implementation:** {impl_text}", ""])
    lines.append(f"{dailies_cli.HASH_CHAR * 4} What Transpired")

    if takes:
        for take in takes:
            take_num = take.get("take", 1)
            summary = str(take.get("summary", "")).strip()
            entry = f"- **Take {take_num}:** {summary}" if summary else f"- **Take {take_num}**"
            review = take.get("review")
            if isinstance(review, dict):
                verdict = str(review.get("verdict", "")).strip().upper()
                note = str(review.get("note", "")).strip()
                if verdict and note:
                    entry += f' — Director (`{verdict}`): "{note}"'
                elif verdict:
                    entry += f" — Director (`{verdict}`)"
            lines.append(entry)
    else:
        review = ticket.get("review")
        if isinstance(review, dict):
            verdict = str(review.get("verdict", "")).strip().upper()
            note = str(review.get("note", "")).strip()
            line = f"- Director (`{verdict}`)" if verdict else "- Closed"
            if note:
                line += f': "{note}"'
            lines.append(line)

    if is_split and ticket.get("split_into"):
        split_list = ", ".join(f"`{str(x).strip()}`" for x in ticket.get("split_into", []) if str(x).strip())
        if split_list:
            lines.extend([f"- **Split into:** {split_list}", ""])

    if status == "approved" and takes:
        final_take = takes[-1]
        final_num = int(final_take.get("take", 1))
        checks = final_take.get("checks", {})
        gh_media = final_take.get("github_media", {})
        check_row = " | ".join(f"`{k}`: **{v}**" for k, v in checks.items())
        lines.append("")
        if check_row:
            lines.extend([f"**Checks (Take {final_num}):** {check_row}", ""])
        if gh_media.get("video"):
            lines.extend([f"**Loop Video (.mp4):** [Watch / Download]({gh_media['video']})", ""])
        if gh_media.get("slomo_video"):
            lines.extend([f"**Slow-Mo Video (.mp4):** [Watch / Download]({gh_media['slomo_video']})", ""])
        if gh_media.get("gif"):
            lines.extend(["**Loop GIF**", f"![{ticket['id']} Take {final_num} GIF]({gh_media['gif']})", ""])
        if gh_media.get("slomo"):
            lines.extend(["**Slow-Mo**", f"![{ticket['id']} Take {final_num} Slow-Mo]({gh_media['slomo']})", ""])
        if gh_media.get("strip"):
            lines.extend(
                [
                    "**6-Frame Contact Strip**",
                    f"![{ticket['id']} Take {final_num} Strip]({gh_media['strip']})",
                    "",
                ]
            )
        for idx, url in enumerate(gh_media.get("stills", []), start=1):
            lines.extend([f"**Still {idx}**", f"![{ticket['id']} Take {final_num} Still {idx}]({url})", ""])
        for idx, url in enumerate(gh_media.get("audio", []), start=1):
            clip_name = Path(url.split("?")[0]).name
            lines.extend([f"**Audio Clip {idx} ({clip_name}):** [Listen / Download]({url})", ""])

    return "\n".join(lines).strip()


def find_existing_issue_for_ticket(repo: str, ticket_id: str) -> dict | None:
    issues_raw = gh_api(f"repos/{repo}/issues?labels=dailies&state=all&per_page=100", "GET")
    if not isinstance(issues_raw, list):
        return None
    prefix = f"[{ticket_id}]"
    for issue in issues_raw:
        if "pull_request" in issue:
            continue
        title = str(issue.get("title", "")).strip()
        if title == prefix or title.startswith(f"{prefix} "):
            return issue
    return None


def upload_take_media(
    resolved_root: Path,
    repo: str,
    branch: str,
    ticket_id: str,
    take: dict,
) -> dict:
    take_num = int(take.get("take", 1))
    media = take.get("media", {})
    uploaded: dict[str, object] = {
        "gif": "",
        "slomo": "",
        "video": "",
        "slomo_video": "",
        "strip": "",
        "wistar_map": "",
        "stills": [],
        "audio": [],
        "variants": [],
    }
    batch_items: list[tuple[Path, str]] = []
    single_rels: dict[str, str] = {}
    still_rels: list[str] = []
    audio_rels: list[str] = []
    variant_entries: list[tuple[dict, str]] = []

    for key in ("gif", "slomo", "video", "slomo_video", "strip", "wistar_map"):
        clean_rel = str(media.get(key, "")).strip().lstrip("/")
        if not clean_rel:
            continue
        local_file = (resolved_root / clean_rel).resolve()
        if local_file.is_file():
            single_rels[key] = clean_rel
            batch_items.append((local_file, clean_rel))

    for rel in media.get("stills", []):
        clean_rel = str(rel).strip().lstrip("/")
        if not clean_rel:
            continue
        local_file = (resolved_root / clean_rel).resolve()
        if local_file.is_file():
            still_rels.append(clean_rel)
            batch_items.append((local_file, clean_rel))

    for rel in media.get("audio", []):
        clean_rel = str(rel).strip().lstrip("/")
        if not clean_rel:
            continue
        local_file = (resolved_root / clean_rel).resolve()
        if local_file.is_file():
            audio_rels.append(clean_rel)
            batch_items.append((local_file, clean_rel))

    for raw_var in media.get("variants", []):
        if not isinstance(raw_var, dict):
            continue
        clean_rel = str(raw_var.get("rel_path", "")).strip().lstrip("/")
        if not clean_rel:
            continue
        local_file = (resolved_root / clean_rel).resolve()
        if local_file.is_file():
            variant_entries.append((raw_var, clean_rel))
            batch_items.append((local_file, clean_rel))

    urls = upload_media_batch(
        repo,
        branch,
        batch_items,
        f"Upload {ticket_id} take {take_num} media",
    )

    for key, clean_rel in single_rels.items():
        uploaded[key] = urls.get(clean_rel, "")
    uploaded["stills"] = [urls[rel] for rel in still_rels if rel in urls]
    uploaded["audio"] = [urls[rel] for rel in audio_rels if rel in urls]
    uploaded["variants"] = [
        {
            "key": str(v.get("key", "")),
            "label": str(v.get("label", "")),
            "url": urls[rel],
        }
        for v, rel in variant_entries
        if rel in urls
    ]
    take["github_media"] = uploaded
    return uploaded


def _merge_ticket_github_state(
    resolved_root: Path,
    ticket_id: str,
    gh_meta: dict,
    take_media_updates: dict[int, dict],
    redline_url_update: tuple[str, str] | None,
) -> None:
    with dailies_cli.QUEUE_LOCK:
        fresh_data = dailies_cli.load_queue(resolved_root)
        fresh_ticket = dailies_cli.find_ticket(fresh_data, ticket_id)
        fresh_gh = fresh_ticket.setdefault("github", {})
        for k, v in gh_meta.items():
            fresh_gh[k] = v
        if take_media_updates:
            for tk in fresh_ticket.get("takes", []):
                tnum = int(tk.get("take", 0) or 0)
                if tnum in take_media_updates:
                    tk["github_media"] = take_media_updates[tnum]
        if redline_url_update:
            target_rev_at, rl_url = redline_url_update
            fresh_takes = fresh_ticket.get("takes", [])
            fresh_rev = fresh_takes[-1].get("review") if fresh_takes else fresh_ticket.get("review")
            if isinstance(fresh_rev, dict) and str(fresh_rev.get("reviewed_at", "")).strip() == target_rev_at:
                fresh_rev["github_redline_url"] = rl_url
        dailies_cli.save_queue(resolved_root, fresh_data)


def sync_ticket(root: Path, ticket_id: str) -> dict:
    resolved_root = dailies_cli.ensure_dailies_root(root)
    with dailies_cli.QUEUE_LOCK:
        data = dailies_cli.load_queue(resolved_root)
        gh_cfg = data.get("github", {})
        if not gh_cfg.get("enabled"):
            return {"ok": False, "skipped": "disabled"}

        raw_ticket = dailies_cli.find_ticket(data, ticket_id)
        if raw_ticket.get("skip_github"):
            return {"ok": True, "id": raw_ticket["id"], "skipped": True}

        repo = str(gh_cfg.get("repo") or detect_github_repo(resolved_root.parent, dailies_root=resolved_root))
        if not repo:
            raise ValueError("Could not detect GitHub repository. Configure repo or project.json github_repo.")
        media_branch = str(gh_cfg.get("media_branch") or "dailies-media")
        ticket = copy.deepcopy(raw_ticket)

    gh_meta = ticket.setdefault("github", {})
    take_media_updates: dict[int, dict] = {}
    redline_url_update: tuple[str, str] | None = None

    created_issue = False
    takes_posted = 0
    reviews_posted = 0
    summaries_posted = 0

    if not gh_meta.get("issue_number"):
        existing = find_existing_issue_for_ticket(repo, ticket["id"])
        if existing:
            gh_meta["issue_number"] = int(existing["number"])
            gh_meta["issue_url"] = str(existing["html_url"])
        else:
            issue = gh_api(
                f"repos/{repo}/issues",
                "POST",
                {
                    "title": f"[{ticket['id']}] {ticket['title']}",
                    "body": format_issue_body(ticket, dailies_root=resolved_root),
                    "labels": desired_labels_for_ticket(ticket),
                },
            )
            gh_meta["issue_number"] = int(issue["number"])
            gh_meta["issue_url"] = str(issue["html_url"])
            created_issue = True
        gh_meta.setdefault("synced_take", 0)
        gh_meta.setdefault("synced_review_at", "")
        gh_meta.setdefault("synced_summary_key", "")
        _merge_ticket_github_state(resolved_root, ticket["id"], gh_meta, take_media_updates, redline_url_update)

    issue_num = int(gh_meta["issue_number"])
    status = str(ticket.get("status", "queued"))
    takes = ticket.get("takes", [])
    latest_take = takes[-1] if takes else None
    latest_take_num = int(latest_take.get("take", 0)) if latest_take else 0
    latest_review = latest_take.get("review") if latest_take else ticket.get("review")
    reviewed_at = (
        str(latest_review.get("reviewed_at", "")).strip() if isinstance(latest_review, dict) else ""
    )

    is_codebase_unimplemented = (
        str(ticket.get("department", "")) == "codebase"
        and status == "approved"
        and not bool(ticket.get("implemented", False))
    )

    prev_synced_review_at = str(gh_meta.get("synced_review_at", "")).strip()
    if isinstance(latest_review, dict) and reviewed_at and reviewed_at != prev_synced_review_at:
        verdict = str(latest_review.get("verdict", "")).strip().lower()
        note_text = str(latest_review.get("note", "")).strip()
        redline_rel = str(latest_review.get("redline_png", "")).strip().lstrip("/")
        if redline_rel and not str(latest_review.get("github_redline_url", "")).strip():
            local_redline = (resolved_root / redline_rel).resolve()
            if local_redline.is_file():
                rl_url = upload_media_file(
                    repo,
                    media_branch,
                    local_redline,
                    redline_rel,
                )
                latest_review["github_redline_url"] = rl_url
                redline_url_update = (reviewed_at, rl_url)
        has_director_input = bool(note_text or latest_review.get("github_redline_url") or redline_rel)
        if has_director_input or verdict in ("revise", "split"):
            gh_api(
                f"repos/{repo}/issues/{issue_num}/comments",
                "POST",
                {"body": format_review_comment(ticket, latest_take_num, latest_review)},
                actor="director",
                repo=repo,
                dailies_root=resolved_root,
            )
            reviews_posted += 1
        gh_meta["synced_review_at"] = reviewed_at
        _merge_ticket_github_state(resolved_root, ticket["id"], gh_meta, take_media_updates, redline_url_update)

    is_split = dailies_cli.is_split_ticket(ticket)
    is_split_completed = is_split and bool(ticket.get("split_into"))
    is_split_pending = is_split and not bool(ticket.get("split_into"))
    if (status in ("approved", "killed") and not is_codebase_unimplemented and not is_split_pending) or is_split_completed:
        summary_key = f"{status}:{latest_take_num}:{reviewed_at}"
        already_migrated_final = (
            not str(gh_meta.get("synced_summary_key", "")).strip()
            and status in ("approved", "killed")
            and bool(reviewed_at)
            and reviewed_at == prev_synced_review_at
            and latest_take_num == int(gh_meta.get("synced_take", 0))
        )
        if already_migrated_final:
            gh_meta["synced_summary_key"] = summary_key
            _merge_ticket_github_state(resolved_root, ticket["id"], gh_meta, take_media_updates, redline_url_update)
        elif summary_key != str(gh_meta.get("synced_summary_key", "")):
            if status == "approved" and latest_take is not None:
                uploaded_m = upload_take_media(resolved_root, repo, media_branch, ticket["id"], latest_take)
                take_media_updates[latest_take_num] = uploaded_m
                takes_posted = 1
            gh_api(
                f"repos/{repo}/issues/{issue_num}/comments",
                "POST",
                {"body": format_approval_summary_comment(ticket)},
                actor="bot",
                repo=repo,
                dailies_root=resolved_root,
            )
            gh_meta["synced_summary_key"] = summary_key
            gh_meta["synced_take"] = latest_take_num
            gh_meta["synced_review_at"] = reviewed_at
            summaries_posted = 1
            _merge_ticket_github_state(resolved_root, ticket["id"], gh_meta, take_media_updates, redline_url_update)

    current_issue = gh_api(f"repos/{repo}/issues/{issue_num}", "GET")
    existing_labels = [
        str(lbl.get("name", ""))
        for lbl in (current_issue.get("labels", []) if isinstance(current_issue, dict) else [])
    ]
    preserved = [
        lbl
        for lbl in existing_labels
        if lbl != "dailies"
        and not lbl.startswith("dept:")
        and not lbl.startswith("status:")
        and lbl not in ("split", "implemented", "pending-implementation")
    ]
    target_labels = sorted(set(preserved + desired_labels_for_ticket(ticket)))

    target_state = (
        "closed"
        if (
            (status in ("approved", "killed") and not is_codebase_unimplemented and not is_split_pending)
            or is_split_completed
        )
        else "open"
    )
    target_reason = (
        "completed"
        if ((status == "approved" or is_split_completed) and target_state == "closed")
        else ("not_planned" if status == "killed" else "reopened")
    )

    patch_payload: dict[str, object] = {}
    if sorted(set(existing_labels)) != target_labels:
        patch_payload["labels"] = target_labels
    if isinstance(current_issue, dict) and current_issue.get("state") != target_state:
        patch_payload["state"] = target_state
        if target_state == "closed":
            patch_payload["state_reason"] = target_reason
    elif (
        target_state == "closed"
        and isinstance(current_issue, dict)
        and current_issue.get("state_reason") != target_reason
    ):
        patch_payload["state_reason"] = target_reason

    updated_issue = False
    if patch_payload:
        gh_api(f"repos/{repo}/issues/{issue_num}", "PATCH", patch_payload)
        updated_issue = True

    gh_meta["last_synced_at"] = dailies_cli.utc_now_iso()
    _merge_ticket_github_state(resolved_root, ticket["id"], gh_meta, take_media_updates, redline_url_update)
    return {
        "ok": True,
        "id": ticket["id"],
        "issue_number": issue_num,
        "issue_url": gh_meta["issue_url"],
        "created_issue": created_issue,
        "takes_posted": takes_posted,
        "reviews_posted": reviews_posted,
        "summaries_posted": summaries_posted,
        "updated_issue": updated_issue,
    }


def infer_department_from_issue(
    labels: list[str],
    parsed_id: str,
    dailies_root: Path | None = None,
) -> str:
    depts = dailies_cli.get_departments(dailies_root)
    if "playtest" in labels or parsed_id.startswith("PLAYTEST"):
        if "dailies_qa" in depts:
            return "dailies_qa"
        if "qa" in depts:
            return "qa"
        return next(iter(depts))
    for lbl in labels:
        if lbl.startswith("dept:"):
            candidate = lbl[len("dept:") :]
            if candidate in depts:
                return candidate
    if parsed_id:
        for dept_key, info in depts.items():
            prefix = str(info.get("prefix", "")).strip()
            if prefix and parsed_id.startswith(f"{prefix}-"):
                return dept_key
    return "general" if "general" in depts else next(iter(depts))


def pull_issues(root: Path) -> dict:
    resolved_root = dailies_cli.ensure_dailies_root(root)
    data = dailies_cli.load_queue(resolved_root)
    gh_cfg = data.get("github", {})
    if not gh_cfg.get("enabled"):
        return {"ok": False, "skipped": "disabled", "pulled": []}

    repo = str(gh_cfg.get("repo") or detect_github_repo(resolved_root.parent, dailies_root=resolved_root))
    if not repo:
        raise ValueError("Could not detect GitHub repository. Configure repo or project.json github_repo.")
    issues_by_num: dict[int, dict] = {}
    for label_q in ("dailies", "playtest"):
        batch = gh_api(f"repos/{repo}/issues?labels={label_q}&state=open&per_page=100", "GET")
        if isinstance(batch, list):
            for item in batch:
                if isinstance(item, dict) and "pull_request" not in item and item.get("number"):
                    issues_by_num[int(item["number"])] = item
    issues_raw = [issues_by_num[num] for num in sorted(issues_by_num)]
    if not issues_raw:
        return {"ok": True, "pulled": []}

    linked_numbers = {
        int(t["github"]["issue_number"])
        for t in data["tickets"]
        if isinstance(t.get("github"), dict) and t["github"].get("issue_number")
    }
    existing_ids = {str(t.get("id", "")).upper() for t in data["tickets"]}
    pulled_ids: list[str] = []

    for issue in issues_raw:
        issue_num = int(issue["number"])
        if issue_num in linked_numbers:
            continue

        raw_title = str(issue.get("title", "")).strip()
        match = re.match(r"^\[([A-Za-z0-9_-]+)\]\s*(.*)$", raw_title)
        parsed_id = match.group(1).upper() if match else ""
        clean_title = (match.group(2) if match else raw_title).strip() or f"GitHub Issue {issue_num}"

        label_names = [str(lbl.get("name", "")) for lbl in issue.get("labels", [])]
        is_playtest = ("playtest" in label_names) or parsed_id.startswith("PLAYTEST")
        dept = infer_department_from_issue(label_names, parsed_id, dailies_root=resolved_root)

        fresh_data = dailies_cli.load_queue(resolved_root)
        if parsed_id and not is_playtest and parsed_id not in existing_ids:
            tid = parsed_id
        else:
            tid = dailies_cli.next_ticket_id(fresh_data, dept, resolved_root)
        existing_ids.add(tid)

        brief = str(issue.get("body") or "").strip() or clean_title
        dailies_cli.add_ticket(
            resolved_root,
            ticket_id=tid,
            title=clean_title,
            department=dept,
            brief=brief,
        )
        updated_data = dailies_cli.load_queue(resolved_root)
        new_ticket = dailies_cli.find_ticket(updated_data, tid)
        if is_playtest:
            new_ticket["status"] = "in_review"
            new_ticket["updated_at"] = dailies_cli.utc_now_iso()
        new_ticket["github"] = {
            "issue_number": issue_num,
            "issue_url": str(issue.get("html_url", "")),
            "synced_take": 0,
            "synced_review_at": "",
            "last_synced_at": dailies_cli.utc_now_iso(),
        }
        dailies_cli.save_queue(resolved_root, updated_data)

        preserved = [
            lbl
            for lbl in label_names
            if lbl != "dailies" and not lbl.startswith("dept:") and not lbl.startswith("status:")
        ]
        normalized_labels = sorted(set(preserved + desired_labels_for_ticket(new_ticket)))
        patch_payload: dict[str, object] = {"labels": normalized_labels}
        if not is_playtest:
            patch_payload["title"] = f"[{tid}] {clean_title}"
        gh_api(
            f"repos/{repo}/issues/{issue_num}",
            "PATCH",
            patch_payload,
        )
        pulled_ids.append(tid)

    return {"ok": True, "pulled": pulled_ids}


def sync_all(root: Path, pull: bool = True, ticket_id: str = "") -> dict:
    resolved_root = dailies_cli.ensure_dailies_root(root)
    data = dailies_cli.load_queue(resolved_root)
    gh_cfg = data.get("github", {})
    if not gh_cfg.get("enabled"):
        raise ValueError("GitHub sync is not enabled. Run github-setup first.")

    repo = str(gh_cfg.get("repo") or detect_github_repo(resolved_root.parent, dailies_root=resolved_root))
    if not repo:
        raise ValueError("Could not detect GitHub repository. Configure repo or project.json github_repo.")
    media_branch = str(gh_cfg.get("media_branch") or "dailies-media")
    pulled: list[str] = []
    created: list[str] = []
    updated: list[str] = []
    takes_posted = 0
    reviews_posted = 0
    summaries_posted = 0
    errors: list[dict] = []

    if pull and not ticket_id.strip():
        pull_res = pull_issues(resolved_root)
        pulled = list(pull_res.get("pulled", []))

    refreshed = dailies_cli.load_queue(resolved_root)
    target_id = ticket_id.strip().upper()
    for ticket in refreshed["tickets"]:
        tid = str(ticket.get("id", "")).upper()
        if target_id and tid != target_id:
            continue
        if ticket.get("skip_github"):
            continue
        try:
            res = sync_ticket(resolved_root, tid)
            if res.get("created_issue"):
                created.append(tid)
            if res.get("updated_issue"):
                updated.append(tid)
            takes_posted += int(res.get("takes_posted", 0))
            reviews_posted += int(res.get("reviews_posted", 0))
            summaries_posted += int(res.get("summaries_posted", 0))
        except Exception as exc:
            errors.append({"id": tid, "error": str(exc)})

    latest = dailies_cli.load_queue(resolved_root)
    latest["github"]["last_sync_at"] = dailies_cli.utc_now_iso()
    dailies_cli.save_queue(resolved_root, latest)
    return {
        "ok": len(errors) == 0,
        "repo": repo,
        "media_branch": media_branch,
        "pulled": pulled,
        "created": created,
        "takes_posted": takes_posted,
        "reviews_posted": reviews_posted,
        "summaries_posted": summaries_posted,
        "updated": updated,
        "errors": errors,
    }


def try_auto_sync_ticket(root: Path, ticket_id: str) -> dict | None:
    resolved_root = dailies_cli.ensure_dailies_root(root)
    with dailies_cli.QUEUE_LOCK:
        data = dailies_cli.load_queue(resolved_root)
        gh_cfg = data.get("github", {})
        if not gh_cfg.get("enabled"):
            return None
    try:
        return sync_ticket(resolved_root, ticket_id)
    except Exception as exc:
        return {"ok": False, "id": ticket_id, "error": str(exc)}


def _sync_worker_loop() -> None:
    while True:
        with _SYNC_QUEUE_LOCK:
            if not _SYNC_PENDING:
                _SYNC_STATUS["active_ticket"] = ""
                _SYNC_QUEUE_EVENT.clear()
                should_wait = True
                item = None
            else:
                item = _SYNC_PENDING.popleft()
                _SYNC_PENDING_KEYS.discard((str(item[0]), item[1]))
                _SYNC_STATUS["active_ticket"] = item[1]
                should_wait = False
        if should_wait:
            _SYNC_QUEUE_EVENT.wait(timeout=5.0)
            continue
        root_path, tid = item
        res = try_auto_sync_ticket(root_path, tid)
        with _SYNC_QUEUE_LOCK:
            _SYNC_STATUS["active_ticket"] = ""
            if isinstance(res, dict) and res.get("ok") is False and res.get("skipped") != "disabled":
                errs = list(_SYNC_STATUS.get("errors", []))
                errs.insert(0, {"id": tid, "error": str(res.get("error", "sync error")), "at": dailies_cli.utc_now_iso()})
                _SYNC_STATUS["errors"] = errs[:10]
            else:
                _SYNC_STATUS["completed_count"] = int(_SYNC_STATUS.get("completed_count", 0)) + 1
                _SYNC_STATUS["last_synced_at"] = dailies_cli.utc_now_iso()


def _ensure_sync_worker_started() -> None:
    global _SYNC_WORKER_STARTED
    if not _SYNC_WORKER_STARTED:
        _SYNC_WORKER_STARTED = True
        threading.Thread(target=_sync_worker_loop, name="gb-github-sync", daemon=True).start()


def enqueue_auto_sync(root: Path, ticket_ids: list[str] | str) -> dict:
    resolved_root = dailies_cli.ensure_dailies_root(root)
    with dailies_cli.QUEUE_LOCK:
        data = dailies_cli.load_queue(resolved_root)
        gh_cfg = data.get("github", {})
        if not gh_cfg.get("enabled"):
            return {"queued": False, "skipped": "disabled", "ticket_ids": []}
    raw_list = [ticket_ids] if isinstance(ticket_ids, str) else list(ticket_ids)
    added: list[str] = []
    with _SYNC_QUEUE_LOCK:
        _ensure_sync_worker_started()
        root_key = str(resolved_root)
        for raw_tid in raw_list:
            tid = str(raw_tid or "").strip().upper()
            if not tid:
                continue
            key = (root_key, tid)
            if key not in _SYNC_PENDING_KEYS:
                _SYNC_PENDING.append((resolved_root, tid))
                _SYNC_PENDING_KEYS.add(key)
                added.append(tid)
        if added:
            _SYNC_QUEUE_EVENT.set()
        pending_count = len(_SYNC_PENDING)
    return {"queued": bool(added), "ticket_ids": added, "pending": pending_count}


def get_async_sync_status() -> dict:
    with _SYNC_QUEUE_LOCK:
        return {
            "pending": len(_SYNC_PENDING),
            "active_ticket": str(_SYNC_STATUS.get("active_ticket", "")),
            "completed_count": int(_SYNC_STATUS.get("completed_count", 0)),
            "last_synced_at": str(_SYNC_STATUS.get("last_synced_at", "")),
            "errors": list(_SYNC_STATUS.get("errors", [])),
        }
