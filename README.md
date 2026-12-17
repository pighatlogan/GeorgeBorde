# George Borde

**Red-Marker Studio Dailies Review Board (MCP App + Standalone Web UI)**

George Borde is an AI management and review tool for inspecting AI-generated work and concepts—built around leveraging human taste to steer, critique, and curate agent output before it ships. Inspired by studio dailies, it gives directors a fast red-marker review board (via MCP App, standalone Web UI, CLI, and HTTP server) to inspect looping GIFs, slow-motion clips, 6-frame contact strips, stills, audio clips (`.wav`, `.ogg`, `.mp3`), and Wistar coverage maps; draw red Sharpie markups directly on frames; record verdicts (`approve`, `revise`, `split`, `kill`); log plain-English Director Requests; sync tickets and media with GitHub Issues; and launch Godot playtest scenes in one click.

---

## Prerequisites

### Quick Reference

| Tool / Dependency | Requirement | What Expects It |
| :--- | :--- | :--- |
| **Python 3.10+** | **Required** | Core CLI (`scripts/dailies_cli.py`), HTTP server (`scripts/dailies_server.py`), MCP App stdio server (`scripts/dailies_mcp_app.py`), GitHub sync (`scripts/dailies_github.py`). |
| **Git** | **Required** | Auto-detecting `origin` repository for GitHub sync and ticket branch/worktree workflows. |
| **Web Browser and/or MCP Apps Host** | **Required** | Standalone Web UI (`http://127.0.0.1:8765`, Canvas redline markup, PWA) and/or an MCP Apps-compatible host (such as Google Antigravity) for the embedded side-pane board. |
| **Pillow (`pillow`)** | **Recommended** | Automatic optimization of GIFs and still images over 2.5 MB (`MAX_BOARD_MEDIA_BYTES`) to fit under the 2.8 MB MCP frame payload limit (`MAX_MCP_RAW_BYTES`). |
| **Godot 4.x (`godot` / `godot4`)** | **Optional** *(Game Engine)* | One-click **Launch Playtest** (`launch-godot` / `app_launch_godot`) on QA & Playtest cards, `headless` compile checks, and windowed visual showcase capture. |
| **Blender** | **Optional** *(3D Pipeline)* | Authoring, rigging, and exporting `.blend`/`.glb` models and animations in 3D art/animation pipelines before Godot import and capture. *(Not invoked directly by George Borde.)* |
| **gdtoolkit (`gdformat`, `gdlint`)** | **Optional** *(QA Checks)* | Formatting and linting checks reported in take `gdformat` and `gdlint` check badges. |
| **GUT (Godot Unit Test)** | **Optional** *(QA Checks)* | Unit test execution reported in take `gut` check badges. |
| **Wistar** | **Optional** *(QA Checks)* | Automated bot playtests populating `wistar` check badges, `wistar_report` JSON summaries, and `wistar_map` top-down coverage PNGs. |
| **GitHub CLI (`gh`)** | **Optional** *(GitHub Sync)* | `github-setup` and `sync-github` for creating labels, managing the `dailies-media` branch, syncing issues, and posting take/review comments. |
| **GitHub App / Bot Token** | **Optional** *(GitHub Sync)* | Separating automated bot take comments from personal director review comments on GitHub Issues. |

---

### Core (Required)

- **Python 3.10+**: The scripts use Python 3.10+ type union syntax (`X | Y`). The CLI, standalone HTTP server, and MCP stdio server rely only on the Python standard library.
- **Git**: Required for `detect_github_repo` (`git remote get-url origin`) and branch-based ticket workflows.
- **Modern Web Browser and/or MCP Apps-Compatible Host**:
  - **Web Browser**: Required for the standalone Web UI (`http://127.0.0.1:8765`), HTML5 Canvas redline markup, audio playback, and mobile PWA support.
  - **MCP Apps Host** *(e.g., Google Antigravity)*: Required to render the embedded side-pane / sidebar UI served over stdio by `scripts/dailies_mcp_app.py`.

---

### Recommended Python Package

- **Pillow (`pip install pillow`)**: Optional at runtime, but strongly recommended. When publishing or serving media via MCP, `scripts/dailies_cli.py` uses Pillow (`PIL.Image`) to downscale or re-quantize GIFs and stills (`.png`, `.jpg`, `.jpeg`, `.webp`) larger than 2.5 MB (`MAX_BOARD_MEDIA_BYTES`) so they stay within the 2.8 MB MCP frame payload limit (`MAX_MCP_RAW_BYTES`).

---

### Game Engine & Asset Pipeline (Godot, Blender, QA Tools)

- **Godot 4.x (`godot` / `godot4`)**:
  - Expected on `PATH` (or on Windows at `~/AppData/Local/Microsoft/WinGet/Links/godot.cmd`).
  - Used by `launch-godot` / `app_launch_godot` to open `res://.../*.tscn` playtest scenes relative to the workspace root (the parent directory of `.dailies/`).
  - Also expected by studio departments running `godot --headless --quit` checks or capturing windowed visual showcase GIFs/strips.
- **Blender** *(optional, 3D art & animation workflow)*:
  - Expected when `art` / `hero_anim` / `world_levels` pipelines author, rig, or export `.blend` and `.glb` assets (via headless Blender scripts or a Blender MCP server) before importing into Godot and publishing takes to George Borde.
  - Note: George Borde itself does not invoke Blender directly; it consumes the exported/rendered takes (`.gif`, `.png`, stills) produced by your pipeline.
- **GDScript Quality & Test Check Tools** *(optional; populate take `checks` badges: `gdformat`, `gdlint`, `headless`, `gut`, `self_critique`, `wistar`)*:
  - **gdtoolkit** (`pip install gdtoolkit`): Provides `gdformat` and `gdlint`.
  - **Godot Headless** (`godot --headless --quit`): Verifies scene/script compilation for the `headless` badge.
  - **GUT (Godot Unit Test)**: Godot addon used to populate the `gut` check badge.
  - **Wistar**: Automated playtest harness (if used in your project) for `wistar` check badges, `wistar_report` JSON payloads, and `wistar_map` top-down coverage PNGs.
- **Companion Studio & MCP Integrations** *(optional)*:
  - **Godot MCP / Blender MCP servers**: Useful for agent-driven scene inspection, asset creation, and capture pipelines alongside George Borde.
  - **Level Editors**: Tools such as TrenchBroom + FuncGodot if your project builds `.map` / level geometry before Godot import.
  - **Audio Clips**: Standard browser-playable `.wav`, `.ogg`, or `.mp3` files when attaching audio takes.

---

### GitHub Issues & Media Sync (Optional)

- **GitHub CLI (`gh`)**:
  - Expected on `PATH` (or on Windows at `~/AppData/Local/Microsoft/WinGet/Packages/GitHub.cli_Microsoft.Winget.Source_8wekyb3d8bbwe/bin/gh.exe`).
  - Must be authenticated (`gh auth login`) with repository issue and branch write permissions.
  - Used by `github-setup` and `sync-github` to create labels (`dailies`, `dept:*`, `status:*`, `playtest`, `split`, `implemented`, `pending-implementation`), initialize and push media to the isolated `dailies-media` orphan branch, pull open issues, and post take/review comments.
- **Optional Bot Identity** *(separates automated take/summary comments from personal director reviews)*:
  - **GitHub App**: Configured via `~/.config/george-borde/github_app.json`, `GEORGE_BORDE_GITHUB_APP_CONFIG`, a `github_app` block in `.dailies/project.json`, or environment variables `GEORGE_BORDE_GITHUB_APP_ID` + `GEORGE_BORDE_GITHUB_APP_KEY_PATH` (plus optional `GEORGE_BORDE_GITHUB_APP_INSTALLATION_ID`). RS256 JWT signing uses only the Python standard library.
  - **Or Personal/Bot Token**: Set `GEORGE_BORDE_BOT_TOKEN` in the environment.

---

## Quick Start

1. **Initialize `.dailies/` in your project workspace:**

   ```bash
   python scripts/dailies_cli.py --root /path/to/project/.dailies init
   ```

2. **Seed a sample shot (`DEMO-01`) to verify the board:**

   ```bash
   python scripts/dailies_cli.py --root /path/to/project/.dailies seed-sample
   ```

3. **Start the standalone Web UI:**

   ```bash
   python scripts/dailies_server.py --root /path/to/project/.dailies --host 127.0.0.1 --port 8765
   ```

   Then open `http://127.0.0.1:8765` in your browser.

4. **Configure as an MCP App server** *(in your MCP host's `mcp_config.json`)*:

   ```json
   {
     "mcpServers": {
       "dailies": {
         "command": "python",
         "args": [
           "/path/to/GeorgeBorde/scripts/dailies_mcp_app.py",
           "--root",
           "/path/to/project/.dailies"
         ]
       }
     }
   }
   ```

5. **Enable GitHub Issues & Media Sync (optional):**

   ```bash
   python scripts/dailies_cli.py --root /path/to/project/.dailies github-setup
   ```

---

## Per-Project Configuration

Place a `project.json` file inside `.dailies/` to customize project metadata, default Godot playtest scene, GitHub repository fallback, and studio departments:

```json
{
  "project_name": "MyGame",
  "default_playtest_scene": "res://levels/main.tscn",
  "github_repo": "owner/repo",
  "departments": {
    "art": {
      "label": "Art & Visuals",
      "prefix": "ART",
      "color": "#34d399",
      "default_owners": ["assets/", "tools/"]
    }
  }
}
```

If `--root` is omitted when running George Borde scripts, `GEORGE_BORDE_ROOT` (or `DAILIES_ROOT`) is checked before falling back to `./.dailies`.
