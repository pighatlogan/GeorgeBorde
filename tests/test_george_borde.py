import base64
from datetime import datetime, timedelta, timezone
from functools import partial
from http.server import ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen
from PIL import Image

GBORDE_SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
if str(GBORDE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(GBORDE_SCRIPTS))

import dailies_cli
import dailies_github
import dailies_mcp_app
import dailies_server


def _write_png(path: Path, color: tuple[int, int, int] = (40, 120, 200), size: tuple[int, int] = (128, 72)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)


def _png_data_url() -> str:
    buf = io.BytesIO()
    Image.new("RGBA", (32, 32), (255, 42, 60, 200)).save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


class GeorgeBordeOptimizationsTests(unittest.TestCase):
    def test_publish_take_video_variants_wistar_payload_and_picked_variant(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            dailies = root / ".dailies"
            media_src = root / "src"
            media_src.mkdir(parents=True)
            dailies_cli.ensure_dailies_root(dailies)

            dailies_cli.add_ticket(
                dailies,
                ticket_id="ANIM-01",
                title="Slash arc test",
                department="gameplay",
                brief="Check variants and mp4",
            )

            vid_bytes = b"\x00\x00\x00\x18ftypmp42" + (b"\xAB\xCD\xEF\x01" * 1024)
            mp4_file = media_src / "clip.mp4"
            slomo_mp4 = media_src / "clip_slomo.mp4"
            mp4_file.write_bytes(vid_bytes)
            slomo_mp4.write_bytes(vid_bytes[:256])
            strip_file = media_src / "strip.png"
            _write_png(strip_file)
            var_a = media_src / "var_a.png"
            var_b = media_src / "var_b.mp4"
            _write_png(var_a, (220, 40, 40))
            var_b.write_bytes(vid_bytes[:512])
            wmap_file = media_src / "map.png"
            _write_png(wmap_file, (20, 200, 100))

            wpayload_file = media_src / "gborde_payload.json"
            wpayload_file.write_text(
                json.dumps(
                    {
                        "wistar_report": {"summary": "Visited 40 voxels", "findings": []},
                        "wistar_map": str(wmap_file),
                        "check_status": "pass",
                    }
                ),
                encoding="utf-8",
            )

            ticket = dailies_cli.publish_take(
                dailies,
                ticket_id="ANIM-01",
                summary="Two variants + MP4 + Wistar payload",
                strip_path=str(strip_file),
                video_path=str(mp4_file),
                slomo_video_path=str(slomo_mp4),
                variants=[
                    {"key": "A", "label": "Fast Snap", "media": str(var_a), "note": "Crisp start"},
                    {"key": "B", "label": "Wide Arc", "media": str(var_b), "note": "More reach"},
                ],
                wistar_payload_path=str(wpayload_file),
            )
            take = ticket["takes"][-1]
            media = take["media"]
            self.assertEqual((dailies / media["video"]).read_bytes(), vid_bytes)
            self.assertTrue((dailies / media["slomo_video"]).is_file())
            self.assertTrue((dailies / media["wistar_map"]).is_file())
            self.assertEqual(take["checks"].get("wistar"), "pass")
            self.assertEqual(len(media["variants"]), 2)
            self.assertEqual(media["variants"][0]["key"], "A")
            self.assertEqual(media["variants"][1]["kind"], "video")

            batch = dailies_cli.submit_review_batch(
                dailies,
                [{"id": "ANIM-01", "verdict": "approve", "note": "Go with B", "picked_variant": "B"}],
            )
            self.assertEqual(batch["decisions"][0]["picked_variant"], "B")
            self.assertIn("picked=B", "\n".join(batch["director_summary"]))

    def test_wistar_evidence_ticket_and_next_work(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            dailies = root / ".dailies"
            ev_src = root / "wistar_src"
            ev_src.mkdir(parents=True)
            dailies_cli.ensure_dailies_root(dailies)

            ev_map = ev_src / "map.png"
            ev_gif = ev_src / "repro.gif"
            ev_vid = ev_src / "run.mp4"
            _write_png(ev_map, (10, 80, 180))
            _write_png(ev_gif, (180, 20, 20))
            ev_vid.write_bytes(b"ftypisom" * 64)

            created = dailies_cli.add_ticket(
                dailies,
                ticket_id="QA-01",
                title="[Wistar] airlock stuck",
                department="general",
                brief="Repro on stairs",
                wistar_evidence={"run_id": "r1", "finding_id": "W-001", "kind": "airlock_failure"},
                wistar_map_path=str(ev_map),
                wistar_gif_path=str(ev_gif),
                wistar_video_path=str(ev_vid),
            )
            ev = created.get("wistar_evidence", {})
            self.assertTrue((dailies / ev["map"]).is_file())
            self.assertTrue((dailies / ev["gif"]).is_file())
            self.assertTrue((dailies / ev["video"]).is_file())

            wave = dailies_cli.compute_wave_plan(dailies)
            found = next(t for t in wave.get("selected", []) if t["id"] == "QA-01")
            self.assertEqual(found["wistar_evidence"]["finding_id"], "W-001")

    def test_prune_media_cache_preserves_latest_redlines_and_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            dailies = root / ".dailies"
            src = root / "src"
            src.mkdir(parents=True)
            dailies_cli.ensure_dailies_root(dailies)

            dailies_cli.add_ticket(dailies, "GAME-01", "Dodge test", "gameplay", "Brief")
            still1 = src / "s1.png"
            _write_png(still1, (100, 100, 100), (400, 300))
            dailies_cli.publish_take(dailies, "GAME-01", "Take 1", still_paths=[str(still1)])
            dailies_cli.submit_review_batch(
                dailies,
                [{"id": "GAME-01", "verdict": "revise", "note": "fix", "redline_png_data_url": _png_data_url()}],
            )
            mp4_2 = src / "t2.mp4"
            mp4_2.write_bytes(b"ftypmp42" * 512)
            dailies_cli.publish_take(dailies, "GAME-01", "Take 2", video_path=str(mp4_2))
            dailies_cli.submit_review_batch(dailies, [{"id": "GAME-01", "verdict": "approve", "note": "good"}])

            data = dailies_cli.load_queue(dailies)
            t1 = dailies_cli.find_ticket(data, "GAME-01")
            old_ts = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
            t1["takes"][0]["created_at"] = old_ts
            redline_rel = t1["takes"][0]["review"]["redline_png"]
            dailies_cli.save_queue(dailies, data)

            raw_dir = dailies / "media" / "legacy_clip_raw"
            raw_dir.mkdir(parents=True)
            (raw_dir / "frame_0001.png").write_bytes(b"\x00" * 4096)
            old_epoch = time.time() - (30 * 86400)
            os.utime(raw_dir, (old_epoch, old_epoch))

            ev_map = src / "ev_map.png"
            _write_png(ev_map)
            dailies_cli.add_ticket(dailies, "QA-02", "Evidence check", "general", "Keep evidence", wistar_map_path=str(ev_map))

            dry = dailies_cli.prune_media_cache(dailies, old_takes_days=7, dry_run=True)
            self.assertGreaterEqual(dry["deleted_count"], 2)
            self.assertTrue((dailies / "shots" / "GAME-01" / "take_1").is_dir())

            pruned = dailies_cli.prune_media_cache(dailies, old_takes_days=7, dry_run=False)
            self.assertGreaterEqual(pruned["deleted_count"], 2)
            self.assertFalse((dailies / "shots" / "GAME-01" / "take_1").exists())
            self.assertFalse(raw_dir.exists())
            self.assertTrue((dailies / "shots" / "GAME-01" / "take_2" / "anim.mp4").is_file())
            self.assertTrue((dailies / redline_rel).is_file())
            after_q = dailies_cli.load_queue(dailies)
            t1_after = dailies_cli.find_ticket(after_q, "GAME-01")
            self.assertTrue(t1_after["takes"][0].get("pruned"))
            qa2 = dailies_cli.find_ticket(after_q, "QA-02")
            self.assertTrue((dailies / qa2["wistar_evidence"]["map"]).is_file())

    def test_reconcile_git_commits_and_wave_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            dailies = repo / ".dailies"
            subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo, check=True, capture_output=True)

            dailies_cli.ensure_dailies_root(dailies)
            dailies_cli.add_ticket(dailies, "GAME-07", "Airlock curve", "gameplay", "Climb airlock")
            (repo / "work.txt").write_text("fixed\n", encoding="utf-8")
            subprocess.run(["git", "add", "work.txt"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "Implement GAME-07 airlock stairs"], cwd=repo, check=True, capture_output=True)

            wave = dailies_cli.compute_wave_plan(dailies)
            warnings = wave.get("already_committed_warnings", [])
            self.assertTrue(any(w["id"] == "GAME-07" for w in warnings))

            rec_dry = dailies_cli.reconcile_git_commits(dailies, limit=20, apply=False)
            self.assertTrue(rec_dry["ok"])
            self.assertTrue(any(m["id"] == "GAME-07" for m in rec_dry["matches"]))
            self.assertEqual(rec_dry["applied"], [])

            rec_apply = dailies_cli.reconcile_git_commits(dailies, limit=20, apply=True)
            self.assertIn("GAME-07", rec_apply["applied"])
            t = dailies_cli.find_ticket(dailies_cli.load_queue(dailies), "GAME-07")
            self.assertTrue(t.get("landed_commit"))

    def test_chunked_app_get_media_and_state_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dailies = Path(tmp) / ".dailies"
            src = Path(tmp) / "src"
            src.mkdir(parents=True)
            dailies_cli.ensure_dailies_root(dailies)
            dailies_cli.add_ticket(dailies, "VFX-01", "Shader pass", "ui", "Check mp4 chunking")

            payload_bytes = bytes((i % 251 for i in range(210_000)))
            mp4_file = src / "big.mp4"
            mp4_file.write_bytes(payload_bytes)
            t = dailies_cli.publish_take(dailies, "VFX-01", "Take 1", video_path=str(mp4_file))
            rel_vid = t["takes"][-1]["media"]["video"]

            reassembled = bytearray()
            offset = 0
            chunks = 0
            while True:
                res = dailies_mcp_app.handle_tool_call(
                    "app_get_media",
                    {"rel_path": rel_vid, "chunked": True, "offset": offset, "chunk_bytes": 65536},
                    dailies,
                )["structuredContent"]
                self.assertTrue(res["ok"])
                self.assertEqual(res["mime_type"], "video/mp4")
                reassembled.extend(base64.b64decode(res["chunk_b64"]))
                chunks += 1
                if res["done"]:
                    break
                offset = int(res["next_offset"])

            self.assertGreaterEqual(chunks, 3)
            self.assertEqual(bytes(reassembled), payload_bytes)

            state = dailies_mcp_app.handle_tool_call("app_get_state", {}, dailies)["structuredContent"]
            self.assertIn("cache", state)
            self.assertIn("github_sync_status", state)

    def test_http_range_requests_and_prune_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dailies = Path(tmp) / ".dailies"
            src = Path(tmp) / "src"
            src.mkdir(parents=True)
            dailies_cli.ensure_dailies_root(dailies)
            dailies_cli.add_ticket(dailies, "AUD-01", "Sword clang", "audio", "Stream clip")

            raw = bytes(range(256)) * 4
            mp4 = src / "clip.mp4"
            mp4.write_bytes(raw)
            t = dailies_cli.publish_take(dailies, "AUD-01", "Take 1", video_path=str(mp4))
            rel_vid = t["takes"][-1]["media"]["video"]

            handler = partial(dailies_server.DailiesRequestHandler, dailies_root=dailies)
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            port = server.server_address[1]
            try:
                req = Request(f"http://127.0.0.1:{port}/media/{rel_vid}", headers={"Range": "bytes=10-73"})
                with urlopen(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 206)
                    self.assertEqual(resp.headers.get("Accept-Ranges"), "bytes")
                    self.assertTrue(str(resp.headers.get("Content-Range", "")).startswith("bytes 10-73/"))
                    self.assertEqual(resp.read(), raw[10:74])

                post_req = Request(
                    f"http://127.0.0.1:{port}/api/prune-cache",
                    data=json.dumps({"dry_run": True}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(post_req, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    body = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(body["ok"])
                    self.assertTrue(body["dry_run"])
                    self.assertIn("state", body)
            finally:
                server.shutdown()
                server.server_close()

    def test_async_github_enqueue_and_queue_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dailies = Path(tmp) / ".dailies"
            dailies_cli.ensure_dailies_root(dailies)
            dailies_cli.add_ticket(dailies, "GEN-01", "Async test", "general", "Test lock")

            disabled = dailies_github.enqueue_auto_sync(dailies, ["GEN-01"])
            self.assertFalse(disabled["queued"])
            self.assertEqual(disabled["skipped"], "disabled")

            data = dailies_cli.load_queue(dailies)
            data["github"]["enabled"] = True
            dailies_cli.save_queue(dailies, data)

            synced_ids: list[str] = []
            done_event = threading.Event()

            def fake_sync(root: Path, tid: str) -> dict:
                synced_ids.append(tid)
                done_event.set()
                return {"ok": True, "id": tid}

            with patch.object(dailies_github, "sync_ticket", side_effect=fake_sync):
                queued = dailies_github.enqueue_auto_sync(dailies, ["GEN-01"])
                self.assertTrue(queued["queued"])
                self.assertTrue(done_event.wait(timeout=3.0))
                self.assertIn("GEN-01", synced_ids)
                for _ in range(20):
                    st = dailies_github.get_async_sync_status()
                    if st["pending"] == 0 and not st["active_ticket"]:
                        break
                    time.sleep(0.05)

    def test_submit_review_batch_snapshots_pending_requests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dailies = Path(tmp) / ".dailies"
            src = Path(tmp) / "src"
            src.mkdir(parents=True)
            dailies_cli.ensure_dailies_root(dailies)

            dailies_cli.add_ticket(dailies, "GAME-01", "Guard spark", "gameplay", "Check guard")
            still = src / "s1.png"
            _write_png(still)
            dailies_cli.publish_take(dailies, "GAME-01", "Take 1", still_paths=[str(still)])

            req1 = dailies_cli.add_request(dailies, "Add parry flash")
            req2 = dailies_cli.add_request(dailies, "Add parry clang")
            dailies_cli.resolve_request(dailies, req1["id"], ["GAME-01"], note="Already triaged")

            batch = dailies_cli.submit_review_batch(
                dailies,
                [{"id": "GAME-01", "verdict": "approve", "note": "Looks good"}],
            )
            pending_ids = [r["id"] for r in batch.get("pending_requests", [])]
            self.assertEqual(pending_ids, [req2["id"]])
            self.assertEqual(batch["pending_requests"][0]["text"], "Add parry clang")

            written = json.loads((dailies / "red_marker_batch.json").read_text(encoding="utf-8"))
            self.assertEqual([r["id"] for r in written.get("pending_requests", [])], [req2["id"]])

    def test_ui_new_requests_default_to_waiting_until_next_batch(self) -> None:
        ui_dir = Path(__file__).resolve().parent.parent / "ui"
        mcp_html = (ui_dir / "mcp_app_board.html").read_text(encoding="utf-8")
        index_html = (ui_dir / "index.html").read_text(encoding="utf-8")
        app_js = (ui_dir / "app.js").read_text(encoding="utf-8")

        self.assertIn('<input type="checkbox" id="chk-request-notify">', mcp_html)
        self.assertNotIn('id="chk-request-notify" checked', mcp_html)
        self.assertIn("notifyChk.checked = false;", mcp_html)
        self.assertIn('id="dock-requests-pill"', mcp_html)
        self.assertIn('id="dock-requests-pill"', index_html)
        self.assertIn(">Save Request<", mcp_html)
        self.assertIn(">Save Request<", index_html)

        self.assertIn("waiting: !notified && !queued", mcp_html)
        self.assertIn("function getWaitingRequests()", mcp_html)
        self.assertIn("function getMergedDispatchRequests()", mcp_html)
        self.assertIn("function markRequestsDispatched(requests)", mcp_html)
        self.assertIn("if (wantsImmediate)", mcp_html)
        self.assertIn("appState.queuedDispatch.decisions.length > 0 ||\n        appState.queuedDispatch.requests.length > 0", mcp_html)
        self.assertIn("batch.included_requests = waitingRequests;", mcp_html)
        self.assertIn("const mergedRequests = getMergedDispatchRequests();", mcp_html)
        self.assertIn("buildRequestsPromptLines(reqs, decisions.length > 0)", mcp_html)

        self.assertIn("function getWaitingRequests()", app_js)
        self.assertIn("Also triage and cook waiting Director Request(s):", app_js)
        self.assertIn("Waiting as a request", app_js)

    def test_parent_tracker_without_in_review_children_excluded_from_in_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dailies = Path(tmp) / ".dailies"
            dailies_cli.ensure_dailies_root(dailies)
            dailies_cli.add_ticket(dailies, "QA-04", "Milestone QA", "qa", "Parent tracker")
            dailies_cli.add_ticket(dailies, "QA-05", "Sub 1", "qa", "Sub 1", parent_id="QA-04")
            dailies_cli.add_ticket(dailies, "QA-06", "Sub 2", "qa", "Sub 2", parent_id="QA-04")
            dailies_cli.add_ticket(dailies, "QA-07", "Sub 3", "qa", "Sub 3", parent_id="QA-04")

            data = dailies_cli.load_queue(dailies)
            dailies_cli.find_ticket(data, "QA-04")["status"] = "in_review"
            dailies_cli.find_ticket(data, "QA-05")["status"] = "killed"
            dailies_cli.find_ticket(data, "QA-06")["status"] = "revise"
            dailies_cli.find_ticket(data, "QA-07")["status"] = "approved"
            dailies_cli.save_queue(dailies, data)

            progress = dailies_cli.compute_batch_progress(dailies_cli.load_queue(dailies))
            self.assertEqual(progress["review_total"], 0)
            self.assertEqual(progress["review_ids"], [])

            board_res = dailies_mcp_app.handle_tool_call("open_dailies_board", {}, dailies)
            self.assertIn("0 in review", board_res["content"][0]["text"])

        ui_dir = Path(__file__).resolve().parent.parent / "ui"
        for src_name in ("mcp_app_board.html", "app.js"):
            src = (ui_dir / src_name).read_text(encoding="utf-8")
            self.assertIn("isDirectorReviewable(t) && !hasActiveChildren(t.id)", src)
            self.assertIn("children.some((c) => isDirectorReviewable(c))", src)
            self.assertIn("return isDirectorReviewable(c);", src)
            self.assertNotIn('appState.statusFilter === "all" || parent.status === appState.statusFilter', src)
            self.assertNotIn('c.status === appState.statusFilter || appState.statusFilter === "in_review"', src)

    def test_mp4_webm_proxy_transcode_mcp_and_http(self) -> None:
        ffmpeg = dailies_cli.find_ffmpeg_exe()
        if not ffmpeg:
            self.skipTest("ffmpeg not available")
        with tempfile.TemporaryDirectory() as tmp:
            dailies = Path(tmp) / ".dailies"
            src = Path(tmp) / "src"
            src.mkdir(parents=True)
            dailies_cli.ensure_dailies_root(dailies)
            dailies_cli.add_ticket(dailies, "ANIM-09", "Punch clip", "art", "Test H264 to WebM")

            mp4_src = src / "punch.mp4"
            subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=red:s=64x64:d=0.2",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    str(mp4_src),
                ],
                check=True,
                capture_output=True,
            )
            ticket = dailies_cli.publish_take(dailies, "ANIM-09", "Take 1", video_path=str(mp4_src))
            rel_vid = ticket["takes"][-1]["media"]["video"]
            stored_mp4 = dailies / rel_vid

            webm_path = dailies_cli.ensure_webm_proxy(stored_mp4)
            self.assertIsNotNone(webm_path)
            assert webm_path is not None
            self.assertTrue(webm_path.is_file())
            webm_bytes = webm_path.read_bytes()
            self.assertEqual(webm_bytes[:4], b"\x1a\x45\xdf\xa3")

            mtime_before = webm_path.stat().st_mtime_ns
            cached_webm = dailies_cli.ensure_webm_proxy(stored_mp4)
            self.assertEqual(cached_webm, webm_path)
            self.assertEqual(webm_path.stat().st_mtime_ns, mtime_before)

            reassembled = bytearray()
            offset = 0
            while True:
                res = dailies_mcp_app.handle_tool_call(
                    "app_get_media",
                    {"rel_path": rel_vid, "chunked": True, "offset": offset, "prefer_webm": True},
                    dailies,
                )["structuredContent"]
                self.assertTrue(res["ok"])
                self.assertEqual(res["mime_type"], "video/webm")
                reassembled.extend(base64.b64decode(res["chunk_b64"]))
                if res["done"]:
                    break
                offset = int(res["next_offset"])
            self.assertEqual(bytes(reassembled), webm_bytes)

            handler = partial(dailies_server.DailiesRequestHandler, dailies_root=dailies)
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            port = server.server_address[1]
            try:
                req = Request(f"http://127.0.0.1:{port}/media/{rel_vid}?format=webm")
                with urlopen(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.headers.get("Content-Type"), "video/webm")
                    self.assertEqual(resp.read(), webm_bytes)
            finally:
                server.shutdown()
                server.server_close()

        ui_dir = Path(__file__).resolve().parent.parent / "ui"
        mcp_html = (ui_dir / "mcp_app_board.html").read_text(encoding="utf-8")
        app_js = (ui_dir / "app.js").read_text(encoding="utf-8")
        self.assertIn("function browserSupportsH264Mp4()", mcp_html)
        self.assertIn("prefer_webm: preferWebm", mcp_html)
        self.assertIn("function handleVideoPlaybackError(videoEl)", mcp_html)
        self.assertIn("readAsDataURL(meta.blob)", mcp_html)
        self.assertIn("function browserSupportsH264Mp4()", app_js)
        self.assertIn("&format=webm", app_js)

    def test_ui_send_kitchen_prompts_swarm_and_dispatches_slash_swarm(self) -> None:
        ui_dir = Path(__file__).resolve().parent.parent / "ui"
        mcp_html = (ui_dir / "mcp_app_board.html").read_text(encoding="utf-8")
        index_html = (ui_dir / "index.html").read_text(encoding="utf-8")
        app_js = (ui_dir / "app.js").read_text(encoding="utf-8")

        for html in (mcp_html, index_html):
            self.assertIn('id="swarm-modal"', html)
            self.assertIn('id="btn-swarm-yes"', html)
            self.assertIn('id="btn-swarm-no"', html)
            self.assertIn('id="btn-swarm-cancel"', html)
            self.assertIn("Swarm?", html)

        for js_src in (mcp_html, app_js):
            self.assertIn('document.getElementById("btn-send-kitchen").addEventListener("click", openSwarmModal)', js_src)
            self.assertNotIn('document.getElementById("btn-send-kitchen").addEventListener("click", submitPendingBatch)', js_src)
            self.assertIn("submitPendingBatch(true)", js_src)
            self.assertIn("submitPendingBatch(false)", js_src)
            self.assertIn('batch && batch.use_swarm ? "/swarm" : "/teamwork"', js_src)
            self.assertNotIn("window.confirm(", js_src)

        self.assertIn("useSwarm: false", mcp_html)
        self.assertIn("enqueueDecisionsForChat(batch.decisions || [], swarmFlag)", mcp_html)
        self.assertIn("buildProducerPrompt({ decisions, use_swarm: useSwarm })", mcp_html)
        self.assertIn("appState.queuedDispatch.useSwarm = false;", mcp_html)

    @staticmethod
    def _extract_js_block(src: str, signature: str) -> str:
        start = src.index(signature)
        brace_open = src.index("{", start)
        depth = 0
        for idx in range(brace_open, len(src)):
            ch = src[idx]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return src[start : idx + 1]
        raise AssertionError(f"Unclosed block for {signature}")

    def test_ui_editing_check_restricts_inputs_to_text_entry_types(self) -> None:
        ui_dir = Path(__file__).resolve().parent.parent / "ui"
        mcp_html = (ui_dir / "mcp_app_board.html").read_text(encoding="utf-8")
        app_js = (ui_dir / "app.js").read_text(encoding="utf-8")

        for src in (mcp_html, app_js):
            self.assertIn("TEXT_ENTRY_INPUT_TYPES", src)
            for allowed in ('""', '"text"', '"search"', '"url"', '"email"', '"number"', '"password"'):
                self.assertIn(allowed, src)
            fn_helper = self._extract_js_block(src, "function isTextEntryInput(el)")
            self.assertIn("TEXT_ENTRY_INPUT_TYPES.has(inputType)", fn_helper)
            for disallowed in ('"checkbox"', '"radio"', '"button"', '"submit"'):
                self.assertNotIn(disallowed, fn_helper)

        editing_fn = self._extract_js_block(mcp_html, "function isUserActivelyEditing()")
        self.assertIn("redline-modal", editing_fn)
        self.assertIn("request-modal", editing_fn)
        self.assertIn("swarm-modal", editing_fn)
        self.assertIn('activeTag === "TEXTAREA"', editing_fn)
        self.assertIn("isTextEntryInput(activeEl)", editing_fn)
        self.assertNotIn('activeTag === "INPUT"', editing_fn)

        poll_fn = self._extract_js_block(app_js, "function canAutoPollNow()")
        self.assertIn('activeTag === "TEXTAREA"', poll_fn)
        self.assertIn("isTextEntryInput(activeEl)", poll_fn)
        self.assertNotIn('activeEl.tagName === "INPUT"', poll_fn)

    def test_ui_immediate_dispatch_when_not_cooking_merges_and_clears_queue(self) -> None:
        ui_dir = Path(__file__).resolve().parent.parent / "ui"
        mcp_html = (ui_dir / "mcp_app_board.html").read_text(encoding="utf-8")

        self.assertIn('<input type="checkbox" id="chk-notify-chat" checked>', mcp_html)
        setup_fn = self._extract_js_block(mcp_html, "function setupListeners()")
        self.assertIn("notifyChatChk.checked = true;", setup_fn)

        dock_fn = self._extract_js_block(mcp_html, "function renderDirectorDock()")
        self.assertIn("const willQueue = canMessage && notifyChecked && progress.cookingRemaining > 0;", dock_fn)
        self.assertNotIn("progress.cookingRemaining > 0 || isQueued", dock_fn)

        batch_fn = self._extract_js_block(mcp_html, "async function submitPendingBatch(useSwarm = false)")
        self.assertNotIn("progress.cookingRemaining > 0 || hasQueuedDispatch()", batch_fn)
        self.assertIn("if (progress.cookingRemaining > 0)", batch_fn)
        self.assertIn("mergeDecisionsById(", batch_fn)
        self.assertIn("getMergedDispatchRequests()", batch_fn)
        self.assertIn("await sendChatMessage(", batch_fn)
        self.assertIn("markRequestsDispatched(mergedRequests)", batch_fn)
        self.assertIn("clearQueuedDispatchState()", batch_fn)

        req_fn = self._extract_js_block(mcp_html, "async function submitNewRequest(event)")
        self.assertNotIn("progress.cookingRemaining > 0 || hasQueuedDispatch()", req_fn)
        self.assertIn("if (progress.cookingRemaining > 0)", req_fn)
        self.assertIn("getMergedDispatchRequests()", req_fn)
        self.assertIn("mergeDispatchRequests(", req_fn)
        self.assertIn("buildCombinedDispatchPrompt(", req_fn)
        self.assertIn("await sendChatMessage(dispatchPrompt)", req_fn)
        self.assertIn("markRequestsDispatched(mergedRequests)", req_fn)
        self.assertIn("clearQueuedDispatchState()", req_fn)

        clear_fn = self._extract_js_block(mcp_html, "function clearQueuedDispatchState()")
        for field in ("decisions = []", "requests = []", "useSwarm = false", "queuedAt = 0", "settleSecondsLeft = 0"):
            self.assertIn(field, clear_fn)

    def test_ui_send_chat_message_handles_is_error_and_global_view_notice(self) -> None:
        ui_dir = Path(__file__).resolve().parent.parent / "ui"
        mcp_html = (ui_dir / "mcp_app_board.html").read_text(encoding="utf-8")

        send_fn = self._extract_js_block(mcp_html, "async function sendChatMessage(text)")
        self.assertIn('const res = await sendRequest("ui/message"', send_fn)
        self.assertIn("if (res && res.isError)", send_fn)
        self.assertIn("extractMcpErrorText(", send_fn)
        self.assertIn("appState.lastError =", send_fn)
        self.assertIn("renderErrorBanner()", send_fn)
        self.assertIn("return false;", send_fn)

        flush_fn = self._extract_js_block(mcp_html, "async function flushQueuedDispatch(manual = false)")
        self.assertIn("appState.lastError ||", flush_fn)

        batch_banner_fn = self._extract_js_block(mcp_html, "function renderBatchBanner()")
        self.assertIn("mcpBridge.hostCapabilities.message", batch_banner_fn)
        self.assertIn("Global sidebar view", batch_banner_fn)
        self.assertIn("conversation side pane", batch_banner_fn)
        self.assertIn("Copy Producer Prompt", batch_banner_fn)

        req_banner_fn = self._extract_js_block(mcp_html, "function renderRequestBanner()")
        self.assertIn("mcpBridge.hostCapabilities.message", req_banner_fn)
        self.assertIn("Global sidebar view", req_banner_fn)
        self.assertIn("conversation side pane", req_banner_fn)
        self.assertIn("Copy Producer Prompt", req_banner_fn)

    def test_ui_ensure_video_loaded_handles_data_url_fallback_and_empty_blob(self) -> None:
        ui_dir = Path(__file__).resolve().parent.parent / "ui"
        mcp_html = (ui_dir / "mcp_app_board.html").read_text(encoding="utf-8")

        sig = "async function ensureVideoLoaded(relPath, options = {})"
        fn_start = mcp_html.index(sig)
        loader_fn = self._extract_js_block(mcp_html[fn_start + len(sig) :], "{")
        self.assertIn('res.data_url.startsWith("data:")', loader_fn)
        self.assertIn("base64ToUint8Array(res.data_url.slice(commaIdx + 1))", loader_fn)
        self.assertIn("if (!blob.size)", loader_fn)
        self.assertIn("Received empty video payload", loader_fn)

    def test_optimize_media_file_handles_p_mode_gif_and_png_transparency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            # 1. Animated P-mode GIF with integer transparency=0 that exceeds max_bytes.
            gif_path = tmp_dir / "p_mode_anim.gif"
            gif_frames = []
            for idx in range(4):
                raw_noise = Image.frombytes(
                    "RGB",
                    (320, 240),
                    bytes(((i * 37 + idx * 53) % 256 for i in range(320 * 240 * 3))),
                )
                p_frame = raw_noise.quantize(colors=128)
                p_frame.info["transparency"] = 0
                gif_frames.append(p_frame)
            gif_frames[0].save(
                gif_path,
                format="GIF",
                save_all=True,
                append_images=gif_frames[1:],
                duration=80,
                loop=0,
                transparency=0,
                disposal=2,
            )
            orig_gif_size = gif_path.stat().st_size
            self.assertGreater(orig_gif_size, 2048)

            optimized_gif = dailies_cli.optimize_media_file(gif_path, max_bytes=2048)
            self.assertTrue(optimized_gif)
            with Image.open(gif_path) as verified_gif:
                self.assertEqual(verified_gif.format, "GIF")
                self.assertGreaterEqual(getattr(verified_gif, "n_frames", 1), 1)

            # 2. RGB PNG carrying an RGB tuple in info['transparency'] that hits the quantized P-mode fallback.
            png_path = tmp_dir / "rgb_trns.png"
            png_im = Image.frombytes(
                "RGB",
                (1024, 1024),
                bytes(((i * 19 + (i // 3) * 7) % 256 for i in range(1024 * 1024 * 3))),
            )
            png_im.info["transparency"] = (10, 20, 30)
            png_im.save(png_path, format="PNG", transparency=(10, 20, 30))
            self.assertGreater(png_path.stat().st_size, 1024)

            dailies_cli.optimize_media_file(png_path, max_bytes=1)
            with Image.open(png_path) as verified_png:
                self.assertEqual(verified_png.format, "PNG")

    @staticmethod
    def _init_temp_git_repo(repo: Path) -> None:
        subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo, check=True, capture_output=True)
        (repo / "README.md").write_text("seed\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "Initial commit"], cwd=repo, check=True, capture_output=True)

    def test_commit_ticket_stages_only_owned_files_and_sidecars(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_temp_git_repo(repo)
            dailies = repo / ".dailies"
            dailies_cli.ensure_dailies_root(dailies)

            dailies_cli.add_ticket(
                dailies,
                ticket_id="CMBT-01",
                title="Player hop guard",
                department="gameplay",
                brief="Guard during hop",
                owner_paths=["entities/player/"],
            )
            dailies_cli.add_ticket(
                dailies,
                ticket_id="VFX-01",
                title="HUD flash",
                department="ui",
                brief="Guard spark HUD",
                owner_paths=["ui/"],
            )

            player_file = repo / "entities" / "player" / "hop.gd"
            player_uid = repo / "entities" / "player" / "hop.gd.uid"
            ui_file = repo / "ui" / "hud.gd"
            tmp_showcase = repo / "_tmp_visual_showcase.gd"
            player_file.parent.mkdir(parents=True, exist_ok=True)
            ui_file.parent.mkdir(parents=True, exist_ok=True)
            player_file.write_text("extends Node\n", encoding="utf-8")
            player_uid.write_text("uid://abc\n", encoding="utf-8")
            ui_file.write_text("extends Control\n", encoding="utf-8")
            tmp_showcase.write_text("extends Node3D\n", encoding="utf-8")

            res = dailies_cli.commit_ticket(
                dailies,
                ticket_id="CMBT-01",
                summary="Keep shield raised during hop",
            )
            self.assertTrue(res["ok"])
            self.assertFalse(res["already_committed"])
            self.assertEqual(res["subject"], "CMBT-01 (Take 1): Keep shield raised during hop")
            self.assertEqual(
                sorted(res["files"]),
                ["entities/player/hop.gd", "entities/player/hop.gd.uid"],
            )

            status_out = subprocess.run(
                ["git", "status", "--porcelain", "-uall"],
                cwd=repo,
                check=True,
                capture_output=True,
                text=True,
            ).stdout
            self.assertIn("ui/hud.gd", status_out)
            self.assertIn("_tmp_visual_showcase.gd", status_out)
            self.assertNotIn("entities/player/hop.gd", status_out)

            ticket = dailies_cli.find_ticket(dailies_cli.load_queue(dailies), "CMBT-01")
            self.assertEqual(ticket["landed_commit"], res["commit"])
            self.assertFalse(ticket["landed_commit_bundled"])
            self.assertEqual(len(ticket["commits"]), 1)

    def test_bundled_commit_rejected_and_req_token_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_temp_git_repo(repo)
            dailies = repo / ".dailies"
            dailies_cli.ensure_dailies_root(dailies)
            src = repo / "_media_src"
            src.mkdir(parents=True)
            still = src / "s.png"
            _write_png(still)

            dailies_cli.add_ticket(
                dailies,
                ticket_id="CMBT-01",
                title="Sword arc",
                department="gameplay",
                brief="Slash",
                owner_paths=["entities/player/"],
            )
            dailies_cli.add_ticket(
                dailies,
                ticket_id="VFX-01",
                title="Slash smear",
                department="ui",
                brief="Smear",
                owner_paths=["ui/"],
            )

            p_file = repo / "entities" / "player" / "sword.gd"
            p_file.parent.mkdir(parents=True, exist_ok=True)
            p_file.write_text("extends Node\n", encoding="utf-8")

            with self.assertRaises(ValueError):
                dailies_cli.commit_ticket(dailies, "CMBT-01", summary="CMBT-01 + VFX-01 bundle")

            req_ok = dailies_cli.commit_ticket(dailies, "CMBT-01", summary="(REQ-06) tighten sword arc")
            self.assertTrue(req_ok["ok"])
            self.assertEqual(req_ok["subject"], "CMBT-01 (Take 1): (REQ-06) tighten sword arc")

            u_file = repo / "ui" / "smear.gd"
            u_file.parent.mkdir(parents=True, exist_ok=True)
            u_file.write_text("extends Node\n", encoding="utf-8")
            subprocess.run(["git", "add", "ui/smear.gd"], cwd=repo, check=True, capture_output=True)
            subprocess.run(
                ["git", "commit", "-m", "VFX-01 and CMBT-01 bundled wave"],
                cwd=repo,
                check=True,
                capture_output=True,
            )
            with self.assertRaises(ValueError):
                dailies_cli.publish_take(dailies, "VFX-01", "Take 1", still_paths=[str(still)])

    def test_publish_take_require_ticket_commit_and_demo_exempt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_temp_git_repo(repo)
            dailies = repo / ".dailies"
            dailies_cli.ensure_dailies_root(dailies)
            (dailies / "project.json").write_text(
                json.dumps({"project_name": "BlockGame", "require_ticket_commit": True}),
                encoding="utf-8",
            )
            src = repo / "_media_src"
            src.mkdir(parents=True)
            still = src / "s.png"
            _write_png(still)

            dailies_cli.add_ticket(
                dailies,
                ticket_id="GAME-01",
                title="Wayshrine heal",
                department="gameplay",
                brief="Heal on rest",
                owner_paths=["levels/"],
            )
            lvl_file = repo / "levels" / "shrine.gd"
            lvl_file.parent.mkdir(parents=True, exist_ok=True)
            lvl_file.write_text("extends Node3D\n", encoding="utf-8")

            with self.assertRaises(ValueError):
                dailies_cli.publish_take(dailies, "GAME-01", "Uncommitted take", still_paths=[str(still)])

            published = dailies_cli.publish_take(
                dailies,
                "GAME-01",
                "Auto-committed take",
                still_paths=[str(still)],
                auto_commit=True,
            )
            self.assertTrue(published.get("landed_commit"))
            self.assertEqual(published["takes"][-1]["commit"], published["landed_commit"])

            demo = dailies_cli.seed_sample_shot(dailies)
            self.assertEqual(demo["id"], "DEMO-01")

    def test_revert_ticket_and_git_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_temp_git_repo(repo)
            dailies = repo / ".dailies"
            dailies_cli.ensure_dailies_root(dailies)
            baseline_sha = subprocess.run(
                ["git", "rev-parse", "--short", "HEAD"],
                cwd=repo,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            (dailies / "project.json").write_text(
                json.dumps({"project_name": "BlockGame", "atomic_commits_since": baseline_sha}),
                encoding="utf-8",
            )

            dailies_cli.add_ticket(
                dailies, "CMBT-01", "Parry window", "gameplay", "Parry", owner_paths=["combat/"]
            )
            dailies_cli.add_ticket(
                dailies, "VFX-01", "Bloom flare", "ui", "Bloom", owner_paths=["vfx/"]
            )
            (repo / "combat").mkdir()
            (repo / "vfx").mkdir()
            (repo / "combat" / "parry.gd").write_text("extends Node\n", encoding="utf-8")
            (repo / "vfx" / "bloom.gd").write_text("extends Node\n", encoding="utf-8")

            dailies_cli.commit_ticket(dailies, "CMBT-01", summary="Add parry frame")
            dailies_cli.commit_ticket(dailies, "VFX-01", summary="Add bloom flare")

            rev_res = dailies_cli.revert_ticket(dailies, "VFX-01", reason="Too bright")
            self.assertTrue(rev_res["ok"])
            self.assertFalse((repo / "vfx" / "bloom.gd").exists())
            self.assertTrue((repo / "combat" / "parry.gd").exists())

            vfx_ticket = dailies_cli.find_ticket(dailies_cli.load_queue(dailies), "VFX-01")
            self.assertTrue(vfx_ticket["reverted"])
            self.assertEqual(vfx_ticket["revert_commit"], rev_res["revert_commit"])

            metrics = dailies_cli.compute_git_metrics(dailies)
            self.assertTrue(metrics["available"])
            sp = metrics["since_policy"]
            self.assertIsNotNone(sp)
            self.assertEqual(sp["atomic_ticket_commits"], 2)
            self.assertEqual(sp["bundled_ticket_commits"], 0)
            self.assertEqual(sp["reverted_atomic_commits"], 1)
            self.assertEqual(sp["commit_revert_rate_pct"], 50.0)
            self.assertEqual(sp["reverted_tickets"], ["VFX-01"])

            (repo / "vfx").mkdir(parents=True, exist_ok=True)
            (repo / "vfx" / "bundled.gd").write_text("extends Node\n", encoding="utf-8")
            subprocess.run(["git", "add", "vfx/bundled.gd"], cwd=repo, check=True, capture_output=True)
            subprocess.run(
                ["git", "commit", "-m", "GAME-98 and GAME-99 bundled"],
                cwd=repo,
                check=True,
                capture_output=True,
            )
            dailies_cli.add_ticket(dailies, "GAME-98", "Bundle test", "gameplay", "Test")
            with self.assertRaises(ValueError):
                dailies_cli.revert_ticket(dailies, "GAME-98")

    def test_mcp_http_and_ui_git_metrics_integration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_temp_git_repo(repo)
            dailies = repo / ".dailies"
            dailies_cli.ensure_dailies_root(dailies)
            dailies_cli.add_ticket(
                dailies, "CODE-01", "Split helper", "codebase", "Split script", owner_paths=["core/"]
            )
            (repo / "core").mkdir()
            (repo / "core" / "helper.gd").write_text("extends Node\n", encoding="utf-8")

            mcp_res = dailies_mcp_app.handle_tool_call(
                "commit_ticket",
                {"id": "CODE-01", "summary": "Extract core helper", "no_github": True},
                dailies,
            )
            self.assertFalse(mcp_res["isError"])
            self.assertEqual(mcp_res["structuredContent"]["id"], "CODE-01")

            metrics_res = dailies_mcp_app.handle_tool_call("git_metrics", {}, dailies)
            self.assertFalse(metrics_res["isError"])
            self.assertEqual(metrics_res["structuredContent"]["all_time"]["atomic_ticket_commits"], 1)

            rev_res = dailies_mcp_app.handle_tool_call(
                "revert_ticket",
                {"id": "CODE-01", "reason": "Test MCP revert", "no_github": True},
                dailies,
            )
            self.assertFalse(rev_res["isError"])
            self.assertTrue(rev_res["structuredContent"]["ticket"]["reverted"])

            handler = partial(dailies_server.DailiesRequestHandler, dailies_root=dailies)
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            port = server.server_address[1]
            try:
                with urlopen(f"http://127.0.0.1:{port}/api/git-metrics", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    body = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(body["available"])
                    self.assertEqual(body["all_time"]["reverted_atomic_commits"], 1)
                    self.assertEqual(body["all_time"]["commit_revert_rate_pct"], 100.0)
            finally:
                server.shutdown()
                server.server_close()

        ui_dir = Path(__file__).resolve().parent.parent / "ui"
        for fname in ("index.html", "mcp_app_board.html"):
            self.assertIn('id="git-metrics-pill"', (ui_dir / fname).read_text(encoding="utf-8"))
        for fname in ("app.js", "mcp_app_board.html"):
            txt = (ui_dir / fname).read_text(encoding="utf-8")
            self.assertIn("function renderCommitBadge(ticket)", txt)
            self.assertIn("${renderCommitBadge(ticket)}", txt)

    def test_revise_fifo_ordering_and_excludes_parent_trackers_from_next_work(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dailies = Path(tmp) / ".dailies"
            dailies_cli.ensure_dailies_root(dailies)
            dailies_cli.add_ticket(
                dailies,
                "ANIM-07",
                "Combo arc",
                "art",
                "Same lane",
                owner_paths=["tools/hero_anim_longsword.py"],
            )
            dailies_cli.add_ticket(
                dailies,
                "ANIM-08",
                "Overhead chop",
                "art",
                "Same lane",
                owner_paths=["tools/hero_anim_longsword.py"],
            )
            dailies_cli.add_ticket(
                dailies,
                "MS-S2",
                "Milestone S2",
                "general",
                "Parent tracker",
                owner_paths=["levels/"],
            )
            dailies_cli.add_ticket(
                dailies,
                "LVL-09",
                "Spiral airlock",
                "general",
                "Active child",
                owner_paths=["levels/common/"],
                parent_id="MS-S2",
            )

            data = dailies_cli.load_queue(dailies)
            t7 = dailies_cli.find_ticket(data, "ANIM-07")
            t7["status"] = "revise"
            t7["review"] = {
                "verdict": "revise",
                "note": "Newer note",
                "reviewed_at": "2026-12-18T22:00:00Z",
            }
            t8 = dailies_cli.find_ticket(data, "ANIM-08")
            t8["status"] = "revise"
            t8["review"] = {
                "verdict": "revise",
                "note": "Older note",
                "reviewed_at": "2026-12-18T20:00:00Z",
            }
            dailies_cli.save_queue(dailies, data)

            items = dailies_cli.get_next_work(dailies)
            ids = [item["id"] for item in items]
            self.assertNotIn("MS-S2", ids)
            self.assertIn("LVL-09", ids)
            self.assertLess(ids.index("ANIM-08"), ids.index("ANIM-07"))

            wave = dailies_cli.compute_wave_plan(dailies)
            selected_ids = [item["id"] for item in wave["selected"]]
            deferred_by_id = {item["id"]: item["reason"] for item in wave["deferred"]}
            self.assertNotIn("MS-S2", selected_ids)
            self.assertNotIn("MS-S2", deferred_by_id)
            self.assertIn("ANIM-08", selected_ids)
            self.assertEqual(deferred_by_id.get("ANIM-07"), "lane_overlap")

    def test_wave_plan_revise_no_false_already_committed_and_claim_to_cooking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self._init_temp_git_repo(repo)
            dailies = repo / ".dailies"
            src = repo / "_media_src"
            src.mkdir(parents=True)
            dailies_cli.ensure_dailies_root(dailies)
            still = src / "s.png"
            _write_png(still)

            dailies_cli.add_ticket(
                dailies,
                "ANIM-08",
                "Overhead chop",
                "art",
                "Fix wrist",
                owner_paths=["anim/"],
            )
            (repo / "anim").mkdir()
            (repo / "anim" / "chop.txt").write_text("take1\n", encoding="utf-8")
            dailies_cli.commit_ticket(dailies, "ANIM-08", summary="Initial chop")
            dailies_cli.publish_take(dailies, "ANIM-08", "Take 1", still_paths=[str(still)])
            dailies_cli.apply_verdict(dailies, "ANIM-08", "revise", note="Fix wrist")

            dailies_cli.add_ticket(
                dailies,
                "GAME-02",
                "Queued feature",
                "gameplay",
                "Build feature",
                owner_paths=["game/"],
            )
            dailies_cli.add_ticket(
                dailies,
                "GAME-03",
                "Split me",
                "gameplay",
                "Too big",
                owner_paths=["split_lane/"],
            )
            dailies_cli.apply_verdict(dailies, "GAME-03", "split", note="Break apart")

            wave = dailies_cli.compute_wave_plan(dailies)
            selected_ids = [item["id"] for item in wave["selected"]]
            self.assertEqual(selected_ids, ["GAME-03", "ANIM-08", "GAME-02"])
            warn_ids = [w["id"] for w in wave["already_committed_warnings"]]
            self.assertNotIn("ANIM-08", warn_ids)

            mcp_res = dailies_mcp_app.handle_tool_call(
                "wave_plan",
                {"claim": True, "no_github": True},
                dailies,
            )
            self.assertFalse(mcp_res["isError"])
            claimed = mcp_res["structuredContent"]
            self.assertEqual(claimed["claimed_ids"], ["ANIM-08", "GAME-02"])

            q = dailies_cli.load_queue(dailies)
            self.assertEqual(dailies_cli.find_ticket(q, "ANIM-08")["status"], "cooking")
            self.assertEqual(dailies_cli.find_ticket(q, "GAME-02")["status"], "cooking")
            self.assertEqual(dailies_cli.find_ticket(q, "GAME-03")["status"], "killed")
            self.assertEqual(q.get("active_batch", {}).get("ticket_ids"), ["ANIM-08", "GAME-02"])

            blocked = dailies_mcp_app.handle_tool_call("wave_plan", {}, dailies)["structuredContent"]
            self.assertFalse(blocked["can_dispatch"])
            self.assertEqual(blocked["reason"], "active_wave_cooking")

    def test_submit_review_batch_and_ui_carry_waiting_revisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dailies = Path(tmp) / ".dailies"
            src = Path(tmp) / "src"
            src.mkdir(parents=True)
            dailies_cli.ensure_dailies_root(dailies)
            still = src / "s.png"
            _write_png(still)

            dailies_cli.add_ticket(dailies, "ANIM-08", "Overhead chop", "art", "Fix wrist")
            dailies_cli.publish_take(dailies, "ANIM-08", "Take 1", still_paths=[str(still)])
            dailies_cli.apply_verdict(dailies, "ANIM-08", "revise", note="Wrist looks weird")

            dailies_cli.add_ticket(dailies, "ANIM-07", "Combo arc", "art", "Check arc")
            dailies_cli.publish_take(dailies, "ANIM-07", "Take 1", still_paths=[str(still)])

            batch = dailies_cli.submit_review_batch(
                dailies,
                [{"id": "ANIM-07", "verdict": "approve", "note": ""}],
            )
            rev_ids = [r["id"] for r in batch.get("pending_revisions", [])]
            self.assertEqual(rev_ids, ["ANIM-08"])
            written = json.loads((dailies / "red_marker_batch.json").read_text(encoding="utf-8"))
            self.assertEqual([r["id"] for r in written.get("pending_revisions", [])], ["ANIM-08"])

        ui_dir = Path(__file__).resolve().parent.parent / "ui"
        index_html = (ui_dir / "index.html").read_text(encoding="utf-8")
        mcp_html = (ui_dir / "mcp_app_board.html").read_text(encoding="utf-8")
        app_js = (ui_dir / "app.js").read_text(encoding="utf-8")

        self.assertIn('id="dock-revisions-pill"', index_html)
        self.assertIn('id="dock-revisions-pill"', mcp_html)
        for src_text in (mcp_html, app_js):
            self.assertIn("function getWaitingRevisions(", src_text)
            self.assertIn("pendingRevisions", src_text)
            self.assertIn("waitingRevisions.length > 0", src_text)
            self.assertIn("Also load and cook still-open REVISE / SPLIT ticket(s)", src_text)


if __name__ == "__main__":
    unittest.main()
