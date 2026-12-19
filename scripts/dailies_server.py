import argparse
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import re
import sys
from urllib.parse import parse_qs, unquote, urlparse

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import dailies_cli
import dailies_git
import dailies_github
from dailies_mcp_app import compute_state_etag, etag_matches

UI_DIR = SCRIPT_DIR.parent / "ui"
APPLE_ICON_CACHE: bytes | None = None


def build_apple_touch_icon() -> bytes:
    global APPLE_ICON_CACHE
    if APPLE_ICON_CACHE is not None:
        return APPLE_ICON_CACHE
    logo_path = UI_DIR / "logo.png"
    if logo_path.is_file():
        APPLE_ICON_CACHE = logo_path.read_bytes()
        return APPLE_ICON_CACHE
    size = 180
    pixels = bytearray([13, 16, 22] * (size * size))
    dailies_cli.fill_rgb_rect(pixels, size, size, 12, 12, size - 24, size - 24, (21, 26, 35))
    dailies_cli.fill_rgb_rect(pixels, size, size, 12, 12, size - 24, 3, (38, 48, 66))
    dailies_cli.fill_rgb_rect(pixels, size, size, 12, size - 15, size - 24, 3, (38, 48, 66))
    dailies_cli.fill_rgb_rect(pixels, size, size, 12, 12, 3, size - 24, (38, 48, 66))
    dailies_cli.fill_rgb_rect(pixels, size, size, size - 15, 12, 3, size - 24, (38, 48, 66))

    for idx in range(4):
        stripe_x = 26 + idx * 34
        dailies_cli.fill_rgb_rect(pixels, size, size, stripe_x, 26, 22, 10, (238, 242, 248))

    cx = size // 2
    cy = size // 2 + 12
    outer_r2 = 46 * 46
    inner_r2 = 34 * 34
    dot_r2 = 16 * 16
    for y in range(cy - 48, cy + 49):
        dy = y - cy
        for x in range(cx - 48, cx + 49):
            dx = x - cx
            d2 = dx * dx + dy * dy
            if (inner_r2 <= d2 <= outer_r2) or d2 <= dot_r2:
                dailies_cli.set_rgb_pixel(pixels, size, size, x, y, (255, 42, 60))

    APPLE_ICON_CACHE = dailies_cli.encode_rgb_png(size, size, pixels)
    return APPLE_ICON_CACHE


def build_manifest_bytes() -> bytes:
    bg_hex = f"{dailies_cli.HASH_CHAR}0d1016"
    manifest = {
        "name": "George Borde",
        "short_name": "George Borde",
        "start_url": "/",
        "display": "standalone",
        "background_color": bg_hex,
        "theme_color": bg_hex,
        "icons": [
            {
                "src": "/apple-touch-icon.png",
                "sizes": "180x180",
                "type": "image/png",
            }
        ],
    }
    return (json.dumps(manifest, indent=2) + "\n").encode("utf-8")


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


class DailiesRequestHandler(BaseHTTPRequestHandler):
    def __init__(self, *args, dailies_root: Path, **kwargs):
        self.dailies_root = dailies_root.resolve()
        super().__init__(*args, **kwargs)

    def log_message(self, format: str, *args) -> None:
        return

    def send_json(
        self,
        status: int,
        payload: dict,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = json.dumps(payload, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for header_name, header_value in extra_headers.items():
                self.send_header(header_name, header_value)
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, file_path: Path, content_type: str | None = None) -> None:
        if not file_path.is_file():
            self.send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"})
            return
        guessed_type, _ = mimetypes.guess_type(str(file_path))
        if file_path.suffix.lower() == ".webm":
            fallback_mime = "video/webm"
        elif file_path.suffix.lower() == ".mp4":
            fallback_mime = "video/mp4"
        else:
            fallback_mime = "application/octet-stream"
        mime = content_type or guessed_type or fallback_mime
        file_size = file_path.stat().st_size
        range_hdr = (self.headers.get("Range") or "").strip()
        if range_hdr.startswith("bytes="):
            m = re.match(r"bytes=(\d*)-(\d*)", range_hdr)
            if m and file_size > 0:
                start_s, end_s = m.group(1), m.group(2)
                if start_s == "" and end_s != "":
                    suffix_len = int(end_s)
                    start = max(0, file_size - suffix_len)
                    end = file_size - 1
                else:
                    start = int(start_s) if start_s else 0
                    end = int(end_s) if end_s else file_size - 1
                end = min(end, file_size - 1)
                if start > end or start >= file_size:
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self.send_header("Content-Range", f"bytes */{file_size}")
                    self.end_headers()
                    return
                length = end - start + 1
                with file_path.open("rb") as fh:
                    fh.seek(start)
                    chunk = fh.read(length)
                self.send_response(HTTPStatus.PARTIAL_CONTENT)
                self.send_header("Content-Type", mime)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
                self.send_header("Content-Length", str(len(chunk)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(chunk)
                return

        data = file_path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mime)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def read_json_body(self) -> dict:
        length_raw = self.headers.get("Content-Length", "0")
        try:
            length = int(length_raw)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length header.") from exc
        if length <= 0:
            return {}
        if length > 25 * 1024 * 1024:
            raise ValueError("Request payload exceeds 25 MB limit.")
        raw = self.rfile.read(length)
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("JSON request body must be an object.")
        return parsed

    def resolve_safe_media_path(self, raw_rel: str) -> Path | None:
        decoded = unquote(raw_rel).lstrip("/")
        if not decoded:
            return None
        candidate = (self.dailies_root / decoded).resolve()
        if candidate == self.dailies_root:
            return None
        if not candidate.is_relative_to(self.dailies_root):
            return None
        return candidate

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/" or path == "/index.html":
            self.send_file(UI_DIR / "index.html", "text/html; charset=utf-8")
            return
        if path == "/manifest.json":
            data = build_manifest_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/manifest+json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/apple-touch-icon.png":
            data = build_apple_touch_icon()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/assets/styles.css":
            self.send_file(UI_DIR / "styles.css", "text/css; charset=utf-8")
            return
        if path == "/assets/app.js":
            self.send_file(UI_DIR / "app.js", "application/javascript; charset=utf-8")
            return
        if path == "/assets/logo.png":
            self.send_file(UI_DIR / "logo.png", "image/png")
            return
        if path == "/api/state":
            current_etag = compute_state_etag(self.dailies_root)
            if_none_match = self.headers.get("If-None-Match", "")
            query_etags = parse_qs(parsed.query).get("etag", [])
            matched = etag_matches(if_none_match, current_etag) or any(
                etag_matches(val, current_etag) for val in query_etags
            )
            if matched:
                self.send_response(HTTPStatus.NOT_MODIFIED)
                self.send_header("ETag", f'"{current_etag}"')
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            payload = build_state_payload(self.dailies_root)
            self.send_json(
                HTTPStatus.OK,
                payload,
                extra_headers={"ETag": f'"{payload["etag"]}"'},
            )
            return
        if path == "/api/git-metrics":
            qs = parse_qs(parsed.query)
            limit = int((qs.get("limit") or ["500"])[0] or 500)
            since = str((qs.get("since") or [""])[0] or "")
            res = dailies_cli.compute_git_metrics(self.dailies_root, limit=limit, since_commit=since)
            self.send_json(HTTPStatus.OK, res)
            return
        if path.startswith("/media/"):
            rel = path[len("/media/") :]
            safe_path = self.resolve_safe_media_path(rel)
            if safe_path is None:
                self.send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Forbidden media path"})
                return
            req_format = (parse_qs(parsed.query).get("format") or [""])[0].strip().lower()
            if req_format == "webm" and safe_path.suffix.lower() == ".mp4":
                webm_path = dailies_cli.ensure_webm_proxy(safe_path)
                if webm_path is not None:
                    self.send_file(webm_path, "video/webm")
                    return
            self.send_file(safe_path)
            return

        self.send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown route"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            body = self.read_json_body()
            if path == "/api/requests":
                req = dailies_cli.add_request(self.dailies_root, str(body.get("text", "")))
                state = build_state_payload(self.dailies_root)
                self.send_json(
                    HTTPStatus.OK,
                    {"ok": True, "request": req, "state": state},
                )
                return

            if path == "/api/tickets":
                owners_raw = body.get("owner_paths")
                owners: list[str] | None = None
                if isinstance(owners_raw, list):
                    owners = [str(item).strip() for item in owners_raw if str(item).strip()]
                elif isinstance(owners_raw, str) and owners_raw.strip():
                    owners = [seg.strip() for seg in owners_raw.split(",") if seg.strip()]
                split_from = str(body.get("split_from", "")).strip()
                ticket = dailies_cli.add_ticket(
                    self.dailies_root,
                    ticket_id=str(body.get("id", "")),
                    title=str(body.get("title", "")),
                    department=str(body.get("department", "")),
                    brief=str(body.get("brief", "")),
                    branch=str(body.get("branch", "")),
                    owner_paths=owners,
                    parent_id=str(body.get("parent_id", "")),
                    launch_scene=str(body.get("launch_scene", "")),
                    split_from=split_from,
                )
                gh_sync = dailies_github.enqueue_auto_sync(
                    self.dailies_root,
                    [ticket["id"], split_from] if split_from else [ticket["id"]],
                )
                state = build_state_payload(self.dailies_root)
                refreshed = dailies_cli.find_ticket(state["queue"], ticket["id"])
                self.send_json(
                    HTTPStatus.OK,
                    {"ok": True, "ticket": refreshed, "github_sync": gh_sync, "state": state},
                )
                return

            if path == "/api/submit-review":
                decisions = body.get("decisions", [])
                batch = dailies_cli.submit_review_batch(self.dailies_root, decisions)
                ids_to_sync: list[str] = []
                for item in batch.get("decisions", []):
                    tid = str(item.get("id", "")).strip()
                    if tid:
                        ids_to_sync.append(tid)
                for pid in batch.get("auto_updated_parents", []):
                    pid_str = str(pid).strip()
                    if pid_str:
                        ids_to_sync.append(pid_str)
                gh_syncs = dailies_github.enqueue_auto_sync(self.dailies_root, ids_to_sync)
                self.send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "batch": batch,
                        "github_sync": gh_syncs,
                        "state": build_state_payload(self.dailies_root),
                    },
                )
                return

            if path == "/api/reset-verdict":
                ticket_id = str(body.get("id", ""))
                ticket = dailies_cli.reset_verdict(self.dailies_root, ticket_id)
                parent_id = str(ticket.get("parent_id", "")).strip()
                gh_sync = dailies_github.enqueue_auto_sync(
                    self.dailies_root,
                    [ticket["id"], parent_id] if parent_id else [ticket["id"]],
                )
                state = build_state_payload(self.dailies_root)
                refreshed = dailies_cli.find_ticket(state["queue"], ticket["id"])
                self.send_json(
                    HTTPStatus.OK,
                    {"ok": True, "ticket": refreshed, "github_sync": gh_sync, "state": state},
                )
                return

            if path == "/api/seed-sample":
                ticket = dailies_cli.seed_sample_shot(self.dailies_root)
                self.send_json(
                    HTTPStatus.OK,
                    {"ok": True, "ticket": ticket, "state": build_state_payload(self.dailies_root)},
                )
                return

            if path == "/api/sync-github":
                pull_flag = bool(body.get("pull", True))
                target_id = str(body.get("id", ""))
                summary = dailies_github.sync_all(
                    self.dailies_root, pull=pull_flag, ticket_id=target_id
                )
                self.send_json(
                    HTTPStatus.OK,
                    {
                        "ok": summary.get("ok", False),
                        "summary": summary,
                        "state": build_state_payload(self.dailies_root),
                    },
                )
                return

            if path == "/api/launch-godot":
                scene_arg = str(body.get("scene", ""))
                ticket_arg = str(body.get("id", ""))
                res = dailies_cli.launch_godot_scene(
                    self.dailies_root,
                    scene=scene_arg,
                    ticket_id=ticket_arg,
                )
                self.send_json(HTTPStatus.OK, res)
                return

            if path == "/api/prune-cache":
                raw_mb = body.get("max_mb")
                raw_days = body.get("old_takes_days")
                res = dailies_cli.prune_media_cache(
                    self.dailies_root,
                    max_mb=float(raw_mb) if raw_mb not in (None, "") else None,
                    old_takes_days=float(raw_days) if raw_days not in (None, "") else None,
                    dry_run=bool(body.get("dry_run", False)),
                )
                res["state"] = build_state_payload(self.dailies_root)
                self.send_json(HTTPStatus.OK, res)
                return

            if path == "/api/reconcile-git":
                res = dailies_cli.reconcile_git_commits(
                    self.dailies_root,
                    limit=int(body.get("limit") or 100),
                    apply=bool(body.get("apply", False)),
                    include_closed=bool(body.get("include_closed", False)),
                )
                res["state"] = build_state_payload(self.dailies_root)
                self.send_json(HTTPStatus.OK, res)
                return

            self.send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown API route"})
        except (ValueError, KeyError, FileNotFoundError) as exc:
            self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
        except Exception as exc:
            self.send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})


def run_server(host: str, port: int, root: Path) -> None:
    resolved_root = dailies_cli.ensure_dailies_root(root)
    handler = partial(DailiesRequestHandler, dailies_root=resolved_root)
    server = ThreadingHTTPServer((host, port), handler)
    print(f"George Borde running at http://{host}:{port}", flush=True)
    print(f"Dailies root: {resolved_root.as_posix()}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down George Borde server.", flush=True)
    finally:
        server.server_close()


def main() -> int:
    parser = argparse.ArgumentParser(prog="dailies_server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--root", default="")
    args = parser.parse_args()
    root = Path(args.root).resolve() if args.root else dailies_cli.default_dailies_root()
    run_server(args.host, args.port, root)
    return 0


if __name__ == "__main__":
    sys.exit(main())
