const SHARPIE_COLOR = "#ff2a3c";
const ROLLUP_DEFAULT_STATUSES = new Set(["all", "approved", "killed"]);

function isRollupStatus(status) {
  return ROLLUP_DEFAULT_STATUSES.has(status);
}

const STATUS_LABELS = {
  all: "All",
  in_review: "In Review",
  revise: "Revise",
  approved_tweak: "Approve + Tweak",
  approved: "Approved",
  cooking: "Cooking",
  queued: "Queued",
  killed: "Killed",
};

const appState = {
  serverState: null,
  stateEtag: "",
  deptFilter: "all",
  statusFilter: "in_review",
  searchQuery: "",
  pendingReviews: {},
  activeMediaTab: {},
  lastBatchResult: null,
  lastRequestBanner: null,
  lastGhBanner: null,
  cacheBust: Date.now(),
  focusedTicketId: null,
  expandedInRollup: new Set(),
  observedCookingBatchIds: new Set(),
  modal: {
    ticketId: null,
    tool: "sharpie",
    strokeWidth: 6,
    sourceKey: "strip",
    baseImage: null,
    strokes: [],
    draftStroke: null,
    isDrawing: false,
    pendingLabelPt: null,
  },
};

function escapeHtml(raw) {
  return String(raw ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function mediaUrl(relPath) {
  if (!relPath) {
    return "";
  }
  const encoded = relPath
    .split("/")
    .map((seg) => encodeURIComponent(seg))
    .join("/");
  return `/media/${encoded}?v=${appState.cacheBust}`;
}

function getLatestTake(ticket) {
  const takes = ticket.takes || [];
  return takes.length > 0 ? takes[takes.length - 1] : null;
}

function getPreviousTake(ticket) {
  const takes = ticket.takes || [];
  return takes.length > 1 ? takes[takes.length - 2] : null;
}

function getAvailableMediaOptions(ticket) {
  const latest = getLatestTake(ticket);
  const prev = getPreviousTake(ticket);
  const pending = appState.pendingReviews[ticket.id];
  const options = [];
  if (latest && latest.media) {
    if (latest.media.gif) {
      options.push({ key: "gif", label: "Loop GIF", url: mediaUrl(latest.media.gif) });
    }
    if (latest.media.slomo) {
      options.push({ key: "slomo", label: "Slow-Mo", url: mediaUrl(latest.media.slomo) });
    }
    if (latest.media.strip) {
      options.push({ key: "strip", label: "Contact Strip", url: mediaUrl(latest.media.strip) });
    }
    (latest.media.stills || []).forEach((stillRel, idx) => {
      options.push({ key: `still_${idx + 1}`, label: `Still ${idx + 1}`, url: mediaUrl(stillRel) });
    });
  }
  if (prev && prev.media && (prev.media.gif || prev.media.strip)) {
    const prevRel = prev.media.gif || prev.media.strip;
    options.push({
      key: "prev_take",
      label: `Prev (Take ${prev.take})`,
      url: mediaUrl(prevRel),
    });
  }
  if (pending && pending.redlineDataUrl) {
    options.push({
      key: "redline",
      label: "Redline (Draft)",
      url: pending.redlineDataUrl,
    });
  } else if (latest && latest.review && latest.review.redline_png) {
    options.push({
      key: "redline",
      label: "Redline",
      url: mediaUrl(latest.review.redline_png),
    });
  }
  return options;
}

function getDefaultMediaKey(ticket, options) {
  const saved = appState.activeMediaTab[ticket.id];
  if (saved && options.some((opt) => opt.key === saved)) {
    return saved;
  }
  if (options.some((opt) => opt.key === "gif")) {
    return "gif";
  }
  if (options.some((opt) => opt.key === "strip")) {
    return "strip";
  }
  return options.length > 0 ? options[0].key : "";
}

function ensurePendingEntry(ticketId) {
  if (!appState.pendingReviews[ticketId]) {
    appState.pendingReviews[ticketId] = {
      verdict: "",
      note: "",
      redlineDataUrl: "",
      sourceMedia: "",
    };
  }
  return appState.pendingReviews[ticketId];
}

function hasAnyPendingChange(entry) {
  if (!entry) {
    return false;
  }
  return Boolean(entry.verdict || entry.note.trim() || entry.redlineDataUrl);
}

function pruneEmptyPending(ticketId) {
  const entry = appState.pendingReviews[ticketId];
  if (entry && !hasAnyPendingChange(entry)) {
    delete appState.pendingReviews[ticketId];
  }
}

function normalizeEtag(raw) {
  return String(raw || "")
    .trim()
    .replace(/^W\//i, "")
    .replace(/^"+|"+$/g, "");
}

async function fetchState(silent = false) {
  const headers = {};
  if (silent && appState.stateEtag) {
    headers["If-None-Match"] = appState.stateEtag;
  }
  const res = await fetch(`/api/state?t=${Date.now()}`, {
    cache: "no-store",
    headers,
  });
  if (res.status === 304) {
    return;
  }
  if (!res.ok) {
    if (!silent) {
      alert(`Failed to load board state (${res.status}).`);
    }
    return;
  }
  const payload = await res.json();
  if (payload && payload.unchanged === true) {
    return;
  }
  const nextEtag = res.headers.get("ETag") || (payload && payload.etag) || "";
  const stateChanged =
    !nextEtag || normalizeEtag(nextEtag) !== normalizeEtag(appState.stateEtag);
  appState.stateEtag = nextEtag;
  appState.serverState = payload;
  if (!silent || stateChanged) {
    appState.cacheBust = Date.now();
  }
  renderAll();
}

function isDirectorReviewable(ticket) {
  return Boolean(ticket && ticket.status === "in_review" && ticket.department !== "codebase");
}

function renderStatsBar() {
  const bar = document.getElementById("stats-bar");
  const counts = appState.serverState ? appState.serverState.counts : {};
  const directorInReview = getAllTickets().filter((t) => isDirectorReviewable(t)).length;
  const keys = ["in_review", "revise", "approved_tweak", "approved", "cooking", "queued", "killed"];
  const chips = keys.map((key) => {
    const val = key === "in_review" ? directorInReview : counts[key] ?? 0;
    return `<div class="stat-chip"><span>${escapeHtml(STATUS_LABELS[key])}</span><strong>${val}</strong></div>`;
  });
  const pendingReqCount =
    appState.serverState && Array.isArray(appState.serverState.pending_requests)
      ? appState.serverState.pending_requests.length
      : 0;
  if (pendingReqCount > 0) {
    chips.push(
      `<div class="stat-chip"><span>${pendingReqCount === 1 ? "Pending Request" : "Pending Requests"}</span><strong>${pendingReqCount}</strong></div>`
    );
  }
  const pendingImplCount = getAllTickets().filter(
    (t) => t.department === "codebase" && t.status !== "killed" && !t.implemented
  ).length;
  if (pendingImplCount > 0) {
    chips.push(
      `<div class="stat-chip"><span>Codebase Pending</span><strong>${pendingImplCount}</strong></div>`
    );
  }
  bar.innerHTML = chips.join("");
}

function renderImplementationBadge(ticket) {
  if (ticket && ticket.implemented === true) {
    const titleText = ticket.implemented_at
      ? `Implemented at ${ticket.implemented_at}`
      : "Implemented in codebase";
    return `<span class="dept-pill impl-pill is-implemented" title="${escapeHtml(titleText)}">Implemented</span>`;
  }
  if (ticket && ticket.department === "codebase" && ticket.status !== "killed") {
    return `<span class="dept-pill impl-pill is-pending" title="Awaiting 2:00 AM - 7:00 AM codebase window">Not Implemented</span>`;
  }
  return "";
}

const DEFAULT_DEPARTMENTS = {
  general: { label: "General", prefix: "GEN", color: "#94a3b8" },
  gameplay: { label: "Gameplay", prefix: "GAME", color: "#fb7185" },
  art: { label: "Art & Animation", prefix: "ART", color: "#38bdf8" },
  ui: { label: "UI & VFX", prefix: "UI", color: "#c084fc" },
  audio: { label: "Audio & Music", prefix: "AUD", color: "#fb923c" },
  dailies_qa: { label: "QA & Playtest", prefix: "QA", color: "#f5b841" },
  codebase: { label: "Codebase", prefix: "CODE", color: "#2dd4bf" },
};

function getCliCommandPath() {
  return (appState.serverState && appState.serverState.cli_path) || "scripts/dailies_cli.py";
}

function getDepartmentsMap() {
  const remote = appState.serverState && appState.serverState.departments;
  const depts =
    remote && typeof remote === "object" && Object.keys(remote).length > 0
      ? { ...remote }
      : { ...DEFAULT_DEPARTMENTS };
  if (depts.dailies_qa) {
    depts.dailies_qa = { ...depts.dailies_qa, label: "QA & Playtest" };
  }
  return depts;
}

function renderFilters() {
  const deptContainer = document.getElementById("dept-filters");
  const statusContainer = document.getElementById("status-filters");
  const depts = getDepartmentsMap();

  const deptButtons = [
    `<button type="button" class="filter-pill ${appState.deptFilter === "all" ? "active" : ""}" data-dept="all">All Departments</button>`,
  ];
  Object.entries(depts).forEach(([key, info]) => {
    const active = appState.deptFilter === key ? "active" : "";
    deptButtons.push(
      `<button type="button" class="filter-pill ${active}" data-dept="${escapeHtml(key)}">${escapeHtml(info.label)}</button>`
    );
  });
  deptContainer.innerHTML = deptButtons.join("");

  const statusOrder = ["in_review", "all", "revise", "approved_tweak", "approved", "queued", "cooking", "killed"];
  const counts = appState.serverState ? appState.serverState.counts : {};
  const directorInReview = getAllTickets().filter((t) => isDirectorReviewable(t)).length;
  statusContainer.innerHTML = statusOrder
    .map((key) => {
      const active = appState.statusFilter === key ? "active" : "";
      const suffix =
        key === "all"
          ? counts.total ?? 0
          : key === "in_review"
            ? directorInReview
            : counts[key] ?? 0;
      return `<button type="button" class="filter-pill ${active}" data-status="${key}">${escapeHtml(STATUS_LABELS[key])} (${suffix})</button>`;
    })
    .join("");
}

function renderChecksRow(latestTake) {
  if (!latestTake || !latestTake.checks) {
    return "";
  }
  const pills = Object.entries(latestTake.checks).map(([key, val]) => {
    const cls = val === "pass" ? "pass" : val === "fail" ? "fail" : "";
    return `<span class="check-badge ${cls}">${escapeHtml(key)}: ${escapeHtml(val)}</span>`;
  });
  return `<div class="checks-row">${pills.join("")}</div>`;
}

function formatAudioClipLabel(relPath, idx) {
  const base = String(relPath || "").split("/").pop() || `clip_${idx + 1}`;
  return base.replace(/^audio_\d+_/, "");
}

function renderAudioTray(latestTake) {
  const clips =
    latestTake && latestTake.media && Array.isArray(latestTake.media.audio)
      ? latestTake.media.audio.filter(Boolean)
      : [];
  if (clips.length === 0) {
    return "";
  }
  const rows = clips.map((relPath, idx) => {
    const label = formatAudioClipLabel(relPath, idx);
    const url = mediaUrl(relPath);
    return `
      <div class="audio-item">
        <span class="audio-label">${escapeHtml(label)}</span>
        <audio class="audio-player" controls preload="metadata" src="${escapeHtml(url)}"></audio>
      </div>
    `;
  });
  return `<div class="audio-tray">${rows.join("")}</div>`;
}

function formatInlineMd(text) {
  return escapeHtml(text)
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
}

function isPlaytestTicket(ticket) {
  return (
    ticket.department === "dailies_qa" ||
    String(ticket.brief || "").includes("- [ ]") ||
    String(ticket.brief || "").includes("- [x]")
  );
}

function getSummaryLine(ticket, latestTake) {
  if (latestTake) {
    return latestTake.summary;
  }
  const raw = String(ticket.brief || "");
  if (!isPlaytestTicket(ticket)) {
    return raw;
  }
  const lines = raw
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line && !line.startsWith("#") && !line.startsWith("- ["));
  return lines[0] || ticket.title;
}

function extractLaunchScene(ticket) {
  if (ticket && ticket.launch_scene) {
    return String(ticket.launch_scene).trim();
  }
  const match = String((ticket && ticket.brief) || "").match(/res:\/\/[A-Za-z0-9_./-]+\.tscn/);
  if (match) {
    return match[0];
  }
  return (appState.serverState && appState.serverState.default_playtest_scene) || "";
}

function renderPlaytestLaunchBar(ticketId, launchScene, extraStyle) {
  const styleAttr = extraStyle ? ` style="${extraStyle}"` : "";
  const hasScene = Boolean(launchScene);
  const labelText = hasScene ? launchScene : "Set launch scene in project.json";
  const disabledAttr = hasScene ? "" : " disabled";
  return `<div class="playtest-launch-bar"${styleAttr}>
    <span class="playtest-launch-scene">${escapeHtml(labelText)}</span>
    <button type="button" class="btn btn-sm btn-launch" data-action="launch-godot" data-ticket="${escapeHtml(ticketId)}" data-scene="${escapeHtml(launchScene)}"${disabledAttr}>Launch in Godot</button>
  </div>`;
}

function renderPlaytestViewport(ticket) {
  const lines = String(ticket.brief || "")
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
  const blocks = lines.map((line) => {
    if (line.startsWith("#")) {
      return `<div class="playtest-heading">${formatInlineMd(line.replace(/^#+\s*/, ""))}</div>`;
    }
    const checkMatch = line.match(/^- \[( |x|X)\]\s*(.*)$/);
    if (checkMatch) {
      const checked = checkMatch[1].toLowerCase() === "x";
      return `<div class="playtest-item"><span class="playtest-box">${checked ? "[x]" : "[ ]"}</span><span>${formatInlineMd(checkMatch[2])}</span></div>`;
    }
    return `<div class="playtest-line">${formatInlineMd(line)}</div>`;
  });
  return `<div class="playtest-checklist">${blocks.join("")}</div>`;
}

function getAllTickets() {
  return appState.serverState && appState.serverState.queue && Array.isArray(appState.serverState.queue.tickets)
    ? appState.serverState.queue.tickets
    : [];
}

function getChildTickets(parentId) {
  const target = String(parentId || "").toUpperCase();
  if (!target) {
    return [];
  }
  return getAllTickets()
    .filter((t) => {
      if (String(t.parent_id || "").toUpperCase() !== target) {
        return false;
      }
      if (appState.statusFilter !== "killed" && t.status === "killed") {
        return false;
      }
      return true;
    })
    .sort((a, b) => String(a.id || "").localeCompare(String(b.id || "")));
}

function hasActiveChildren(ticketId) {
  return getChildTickets(ticketId).length > 0;
}

function hasVisibleParent(ticket) {
  const pid = String((ticket && ticket.parent_id) || "").toUpperCase();
  if (!pid) {
    return false;
  }
  return getAllTickets().some((t) => String(t.id || "").toUpperCase() === pid && t.status !== "killed");
}

function isCardRolledUp(ticket) {
  return (
    isRollupStatus(appState.statusFilter) &&
    appState.focusedTicketId !== ticket.id &&
    !appState.expandedInRollup.has(ticket.id)
  );
}

function renderSubTicketCard(ticket) {
  const latestTake = getLatestTake(ticket);
  const savedReview = latestTake ? latestTake.review : ticket.review;
  const pending = appState.pendingReviews[ticket.id];
  const activeVerdict = pending && pending.verdict ? pending.verdict : "";
  const activeNote = pending ? pending.note : "";
  const ghMeta = ticket.github && ticket.github.issue_number ? ticket.github : null;
  const ghBadgeHtml = ghMeta
    ? ghMeta.issue_url
      ? `<a class="dept-pill gh-pill" href="${escapeHtml(ghMeta.issue_url)}" target="_blank" rel="noopener">GH #${escapeHtml(ghMeta.issue_number)}</a>`
      : `<span class="dept-pill gh-pill">GH #${escapeHtml(ghMeta.issue_number)}</span>`
    : "";
  const savedBannerHtml = savedReview
    ? `<div class="saved-review-strip">
         <span>Saved verdict: <strong>${escapeHtml(String(savedReview.verdict || "").toUpperCase())}</strong>${savedReview.note ? ` — "${escapeHtml(savedReview.note)}"` : ""}</span>
         <button type="button" class="btn btn-ghost btn-sm" data-action="reset-verdict" data-ticket="${escapeHtml(ticket.id)}">Reopen Review</button>
       </div>`
    : "";
  const verdictBtns = [
    { key: "approve", label: "Approve" },
    { key: "approve_tweak", label: "Approve + Tweak" },
    { key: "revise", label: "Revise" },
    { key: "kill", label: "Kill" },
  ]
    .map((item) => {
      const active = activeVerdict === item.key ? "active" : "";
      return `<button type="button" class="verdict-btn ${active}" data-action="verdict" data-ticket="${escapeHtml(ticket.id)}" data-verdict="${item.key}">${item.label}</button>`;
    })
    .join("");
  return `
    <div class="milestone-subcard ${hasAnyPendingChange(pending) ? "has-pending" : ""} ${ticket.status === "approved" ? "is-approved" : ""}" data-ticket-card="${escapeHtml(ticket.id)}">
      <div class="milestone-subhead">
        <div class="shot-meta-row">
          <div class="shot-badges">
            <span class="mono-pill">${escapeHtml(ticket.id)}</span>
            ${renderImplementationBadge(ticket)}
            ${ghBadgeHtml}
          </div>
          <span class="status-pill status-${escapeHtml(ticket.status)}">${escapeHtml(STATUS_LABELS[ticket.status] || ticket.status)}</span>
        </div>
        <h3 class="milestone-subtitle">${escapeHtml(ticket.title)}</h3>
      </div>
      <div class="milestone-subbody">${renderPlaytestViewport(ticket)}</div>
      <div class="review-controls">
        ${savedBannerHtml}
        <div class="verdict-row">${verdictBtns}</div>
        <div class="note-row">
          <input
            type="text"
            class="note-input"
            data-action="note-input"
            data-ticket="${escapeHtml(ticket.id)}"
            value="${escapeHtml(activeNote)}"
            placeholder="Feedback or bug note for ${escapeHtml(ticket.id)}..."
          >
        </div>
      </div>
    </div>
  `;
}

function renderMilestoneQaGroup(parent, children) {
  const depts = getDepartmentsMap();
  const deptInfo = depts[parent.department] || { label: parent.department, color: "#f5b841" };
  const isFocused = appState.focusedTicketId === parent.id;
  const isRolledUp = isCardRolledUp(parent);
  const isRollupUnrolled = isRollupStatus(appState.statusFilter) && !isFocused && !isRolledUp;
  const launchScene = extractLaunchScene(parent);
  const total = children.length;
  const approvedCount = children.filter((c) => c.status === "approved").length;
  const pct = total > 0 ? Math.round((approvedCount / total) * 100) : 0;
  const ghMeta = parent.github && parent.github.issue_number ? parent.github : null;
  const ghBadgeHtml = ghMeta
    ? ghMeta.issue_url
      ? `<a class="dept-pill gh-pill" href="${escapeHtml(ghMeta.issue_url)}" target="_blank" rel="noopener">GH #${escapeHtml(ghMeta.issue_number)}</a>`
      : `<span class="dept-pill gh-pill">GH #${escapeHtml(ghMeta.issue_number)}</span>`
    : "";
  if (isRolledUp) {
    const hasPendingChild = children.some((c) => hasAnyPendingChange(appState.pendingReviews[c.id]));
    return `
      <article class="shot-card milestone-qa-group is-rolled-up ${hasPendingChild ? "has-pending" : ""}" data-ticket-card="${escapeHtml(parent.id)}" data-action="toggle-rollup" data-ticket="${escapeHtml(parent.id)}">
        <div class="shot-header milestone-qa-header">
          <div class="rollup-head-main">
            <div class="rollup-left">
              <span class="rollup-chevron" aria-hidden="true">&#9656;</span>
              <span class="mono-pill">${escapeHtml(parent.id)}</span>
              <span class="dept-pill" style="border-color: ${escapeHtml(deptInfo.color)}">${escapeHtml(deptInfo.label)}</span>
              <span class="dept-pill milestone-pill">Milestone QA (${approvedCount}/${total} Approved)</span>
              ${ghBadgeHtml}
              <h2 class="rollup-title">${escapeHtml(parent.title)}</h2>
            </div>
            <div class="shot-meta-right">
              <span class="status-pill status-${escapeHtml(parent.status)}">${escapeHtml(STATUS_LABELS[parent.status] || parent.status)}</span>
              <button type="button" class="btn btn-ghost btn-sm" data-action="toggle-rollup" data-ticket="${escapeHtml(parent.id)}">Expand</button>
            </div>
          </div>
        </div>
      </article>
    `;
  }
  const visibleChildren = children.filter((c) => {
    if (appState.statusFilter === "all" || parent.status === appState.statusFilter) {
      return true;
    }
    return c.status === appState.statusFilter || appState.statusFilter === "in_review";
  });
  const subCardsHtml = (visibleChildren.length > 0 ? visibleChildren : children)
    .map((sub) => renderSubTicketCard(sub))
    .join("");
  return `
    <article class="shot-card milestone-qa-group ${isFocused ? "is-focused" : ""}" data-ticket-card="${escapeHtml(parent.id)}">
      <div class="shot-header milestone-qa-header">
        <div class="shot-meta-row">
          <div class="shot-badges">
            <span class="mono-pill">${escapeHtml(parent.id)}</span>
            <span class="dept-pill" style="border-color: ${escapeHtml(deptInfo.color)}">${escapeHtml(deptInfo.label)}</span>
            <span class="dept-pill milestone-pill">Milestone QA (${approvedCount}/${total} Approved)</span>
            ${ghBadgeHtml}
          </div>
          <div class="shot-meta-right">
            <span class="status-pill status-${escapeHtml(parent.status)}">${escapeHtml(STATUS_LABELS[parent.status] || parent.status)}</span>
            ${isRollupUnrolled ? `<button type="button" class="btn btn-ghost btn-sm" data-action="toggle-rollup" data-ticket="${escapeHtml(parent.id)}">Roll Up</button>` : ""}
            <button type="button" class="btn btn-ghost btn-sm" data-action="toggle-focus" data-ticket="${escapeHtml(parent.id)}">
              ${isFocused ? "Collapse" : isRollupUnrolled ? "Focus" : "Expand"}
            </button>
          </div>
        </div>
        <h2 class="shot-title">${escapeHtml(parent.title)}</h2>
        <div class="milestone-progress-wrap">
          <div class="milestone-progress-track">
            <div class="milestone-progress-fill" style="width: ${pct}%"></div>
          </div>
          <div class="milestone-progress-hint">Auto-completes once all ${total} sub-issues are approved (${approvedCount}/${total} complete).</div>
        </div>
        ${renderPlaytestLaunchBar(parent.id, launchScene, "margin-top: 6px; margin-bottom: 0;")}
      </div>
      <div class="milestone-subgrid">${subCardsHtml}</div>
    </article>
  `;
}

function renderShotCard(ticket) {
  if (hasActiveChildren(ticket.id)) {
    return renderMilestoneQaGroup(ticket, getChildTickets(ticket.id));
  }
  const depts = getDepartmentsMap();
  const deptInfo = depts[ticket.department] || { label: ticket.department, color: "#38bdf8" };
  const pending = appState.pendingReviews[ticket.id];
  const ghMeta = ticket.github && ticket.github.issue_number ? ticket.github : null;
  const ghBadgeHtml = ghMeta
    ? ghMeta.issue_url
      ? `<a class="dept-pill gh-pill" href="${escapeHtml(ghMeta.issue_url)}" target="_blank" rel="noopener">GH #${escapeHtml(ghMeta.issue_number)}</a>`
      : `<span class="dept-pill gh-pill">GH #${escapeHtml(ghMeta.issue_number)}</span>`
    : "";
  const isFocused = appState.focusedTicketId === ticket.id;
  const isRolledUp = isCardRolledUp(ticket);
  const isRollupUnrolled = isRollupStatus(appState.statusFilter) && !isFocused && !isRolledUp;

  if (isRolledUp) {
    return `
      <article class="shot-card is-rolled-up ${hasAnyPendingChange(pending) ? "has-pending" : ""}" data-ticket-card="${escapeHtml(ticket.id)}" data-action="toggle-rollup" data-ticket="${escapeHtml(ticket.id)}">
        <div class="shot-header">
          <div class="rollup-head-main">
            <div class="rollup-left">
              <span class="rollup-chevron" aria-hidden="true">&#9656;</span>
              <span class="mono-pill">${escapeHtml(ticket.id)}</span>
              <span class="dept-pill" style="border-color: ${escapeHtml(deptInfo.color)}">${escapeHtml(deptInfo.label)}</span>
              <span class="take-pill">Take ${ticket.current_take || 0}</span>
              ${renderImplementationBadge(ticket)}
              ${ghBadgeHtml}
              <h2 class="rollup-title">${escapeHtml(ticket.title)}</h2>
            </div>
            <div class="shot-meta-right">
              <span class="status-pill status-${escapeHtml(ticket.status)}">${escapeHtml(STATUS_LABELS[ticket.status] || ticket.status)}</span>
              <button type="button" class="btn btn-ghost btn-sm" data-action="toggle-rollup" data-ticket="${escapeHtml(ticket.id)}">Expand</button>
            </div>
          </div>
        </div>
      </article>
    `;
  }

  const latestTake = getLatestTake(ticket);
  const mediaOptions = getAvailableMediaOptions(ticket);
  const activeKey = getDefaultMediaKey(ticket, mediaOptions);
  const activeMedia = mediaOptions.find((opt) => opt.key === activeKey);
  const savedReview = latestTake ? latestTake.review : ticket.review;

  const activeVerdict = pending && pending.verdict ? pending.verdict : "";
  const activeNote = pending ? pending.note : "";
  const hasDraftRedline = Boolean(pending && pending.redlineDataUrl);
  const canRedline = mediaOptions.some((opt) => opt.key !== "redline" && opt.key !== "prev_take");

  const tabsHtml = mediaOptions
    .map((opt) => {
      const cls = opt.key === activeKey ? "media-tab active" : "media-tab";
      return `<button type="button" class="${cls}" data-action="media-tab" data-ticket="${escapeHtml(ticket.id)}" data-media="${escapeHtml(opt.key)}">${escapeHtml(opt.label)}</button>`;
    })
    .join("");

  const audioTrayHtml = renderAudioTray(latestTake);
  const hasAudioClips = Boolean(audioTrayHtml);
  const playtestMode = !activeMedia && !hasAudioClips && isPlaytestTicket(ticket);
  const launchScene = playtestMode ? extractLaunchScene(ticket) : "";
  const launchBarHtml = playtestMode ? renderPlaytestLaunchBar(ticket.id, launchScene, "") : "";
  const viewportClickable = Boolean(activeMedia) && !isFocused;
  const hintHtml = isFocused ? "" : `<span class="expand-pill">Expand</span>`;
  const viewportHtml = activeMedia
    ? `<img src="${escapeHtml(activeMedia.url)}" alt="${escapeHtml(ticket.id)}" loading="lazy" decoding="async">${hintHtml}`
    : playtestMode
      ? renderPlaytestViewport(ticket)
      : `<div class="media-empty">No media rendered yet. Brief: ${escapeHtml(ticket.brief)}</div>`;

  const savedBannerHtml = savedReview
    ? `<div class="saved-review-strip">
         <span>Saved verdict: <strong>${escapeHtml(String(savedReview.verdict || "").toUpperCase())}</strong>${savedReview.note ? ` — "${escapeHtml(savedReview.note)}"` : ""}</span>
         <button type="button" class="btn btn-ghost btn-sm" data-action="reset-verdict" data-ticket="${escapeHtml(ticket.id)}">Reopen Review</button>
       </div>`
    : "";

  const verdictBtns = [
    { key: "approve", label: "Approve" },
    { key: "approve_tweak", label: "Approve + Tweak" },
    { key: "revise", label: "Revise" },
    { key: "kill", label: "Kill" },
  ]
    .map((item) => {
      const active = activeVerdict === item.key ? "active" : "";
      return `<button type="button" class="verdict-btn ${active}" data-action="verdict" data-ticket="${escapeHtml(ticket.id)}" data-verdict="${item.key}">${item.label}</button>`;
    })
    .join("");

  return `
    <article class="shot-card ${hasAnyPendingChange(pending) ? "has-pending" : ""} ${isFocused ? "is-focused" : ""}" data-ticket-card="${escapeHtml(ticket.id)}">
      <div class="shot-header">
        <div class="shot-meta-row">
          <div class="shot-badges">
            <span class="mono-pill">${escapeHtml(ticket.id)}</span>
            <span class="dept-pill" style="border-color: ${escapeHtml(deptInfo.color)}">${escapeHtml(deptInfo.label)}</span>
            <span class="take-pill">Take ${ticket.current_take || 0}</span>
            ${renderImplementationBadge(ticket)}
            ${ghBadgeHtml}
          </div>
          <div class="shot-meta-right">
            <span class="status-pill status-${escapeHtml(ticket.status)}">${escapeHtml(STATUS_LABELS[ticket.status] || ticket.status)}</span>
            ${isRollupUnrolled ? `<button type="button" class="btn btn-ghost btn-sm" data-action="toggle-rollup" data-ticket="${escapeHtml(ticket.id)}">Roll Up</button>` : ""}
            <button type="button" class="btn btn-ghost btn-sm" data-action="toggle-focus" data-ticket="${escapeHtml(ticket.id)}">
              ${isFocused ? "Collapse" : isRollupUnrolled ? "Focus" : "Expand"}
            </button>
          </div>
        </div>
        <h2 class="shot-title">${escapeHtml(ticket.title)}</h2>
        <p class="shot-summary">${escapeHtml(getSummaryLine(ticket, latestTake))}</p>
      </div>

      <div class="media-shell">
        ${
          playtestMode
            ? launchBarHtml
            : `<div class="media-tabs">
          <div class="media-tab-list">${tabsHtml}</div>
          <button type="button" class="btn btn-sm ${hasDraftRedline ? "btn-redline" : "btn-redline-outline"}" data-action="open-redline" data-ticket="${escapeHtml(ticket.id)}" ${canRedline ? "" : "disabled"}>
            ${hasDraftRedline ? "Edit Redline" : "Mark Up Frame"}
          </button>
        </div>`
        }
        ${activeMedia || !hasAudioClips ? `<div class="media-viewport ${viewportClickable ? "clickable" : ""} ${playtestMode ? "is-checklist" : ""}" ${viewportClickable ? `data-action="toggle-focus" data-ticket="${escapeHtml(ticket.id)}"` : ""}>${viewportHtml}</div>` : ""}
        ${audioTrayHtml}
      </div>

      ${renderChecksRow(latestTake)}

      <div class="review-controls">
        ${savedBannerHtml}
        <div class="verdict-row">${verdictBtns}</div>
        <div class="note-row">
          <input
            type="text"
            class="note-input"
            data-action="note-input"
            data-ticket="${escapeHtml(ticket.id)}"
            value="${escapeHtml(activeNote)}"
            placeholder="Director note (e.g. Wider arc on beat 3, lift arch 1m)..."
          >
        </div>
      </div>
    </article>
  `;
}

function ticketMatchesSearch(ticket, queryLower) {
  if (!ticket) {
    return false;
  }
  const latestTake = getLatestTake(ticket);
  const savedReview = latestTake ? latestTake.review : ticket.review;
  const pending = appState.pendingReviews[ticket.id];
  const fields = [
    ticket.id,
    ticket.title,
    ticket.brief,
    latestTake ? latestTake.summary : "",
    savedReview ? savedReview.note : "",
    ticket.review ? ticket.review.note : "",
    pending ? pending.note : "",
  ];
  return fields.some((val) => val && String(val).toLowerCase().includes(queryLower));
}

function getFilteredTickets() {
  const tickets = getAllTickets();
  const queryLower = String(appState.searchQuery || "").trim().toLowerCase();
  return tickets.filter((ticket) => {
    if (hasVisibleParent(ticket)) {
      return false;
    }
    if (appState.statusFilter === "in_review" && ticket.department === "codebase") {
      return false;
    }
    const children = getChildTickets(ticket.id);
    if (children.length > 0) {
      const deptMatch =
        appState.deptFilter === "all" ||
        ticket.department === appState.deptFilter ||
        children.some((c) => c.department === appState.deptFilter);
      if (!deptMatch) {
        return false;
      }
      const statusMatch =
        appState.statusFilter === "all" ||
        ticket.status === appState.statusFilter ||
        children.some((c) => c.status === appState.statusFilter);
      if (!statusMatch) {
        return false;
      }
      if (queryLower) {
        return (
          ticketMatchesSearch(ticket, queryLower) ||
          children.some((c) => ticketMatchesSearch(c, queryLower))
        );
      }
      return true;
    }
    if (appState.deptFilter !== "all" && ticket.department !== appState.deptFilter) {
      return false;
    }
    if (appState.statusFilter !== "all" && ticket.status !== appState.statusFilter) {
      return false;
    }
    if (queryLower && !ticketMatchesSearch(ticket, queryLower)) {
      return false;
    }
    return true;
  });
}

function renderShotsGrid() {
  const grid = document.getElementById("shots-grid");
  const empty = document.getElementById("empty-state");
  const focusBar = document.getElementById("focus-bar");
  const rollupBar = document.getElementById("rollup-bar");
  const filtered = getFilteredTickets();

  if (appState.focusedTicketId && !filtered.some((t) => t.id === appState.focusedTicketId)) {
    appState.focusedTicketId = null;
  }

  const focusedIdx = appState.focusedTicketId
    ? filtered.findIndex((t) => t.id === appState.focusedTicketId)
    : -1;
  const isFocusedMode = focusedIdx >= 0;
  const isRollupListMode = isRollupStatus(appState.statusFilter) && !isFocusedMode;

  document.body.classList.toggle("is-focused-shot", isFocusedMode);
  grid.classList.toggle("focused-mode", isFocusedMode);
  grid.classList.toggle("all-list-mode", isRollupListMode);

  if (isFocusedMode) {
    const prevTicket = focusedIdx > 0 ? filtered[focusedIdx - 1] : null;
    const nextTicket = focusedIdx < filtered.length - 1 ? filtered[focusedIdx + 1] : null;
    rollupBar.classList.add("hidden");
    rollupBar.innerHTML = "";
    focusBar.classList.remove("hidden");
    focusBar.innerHTML = `
      <button type="button" class="btn btn-ghost btn-sm" data-focus-nav="exit">Back to All Shots</button>
      <div class="focus-nav-group">
        <span class="focus-counter">Shot ${focusedIdx + 1} of ${filtered.length}</span>
        <button type="button" class="btn btn-ghost btn-sm" data-focus-nav="prev" data-target="${prevTicket ? escapeHtml(prevTicket.id) : ""}" ${prevTicket ? "" : "disabled"}>Prev</button>
        <button type="button" class="btn btn-ghost btn-sm" data-focus-nav="next" data-target="${nextTicket ? escapeHtml(nextTicket.id) : ""}" ${nextTicket ? "" : "disabled"}>Next</button>
      </div>
    `;
    empty.classList.add("hidden");
    grid.innerHTML = renderShotCard(filtered[focusedIdx]);
    return;
  }

  focusBar.classList.add("hidden");
  focusBar.innerHTML = "";

  if (filtered.length === 0) {
    rollupBar.classList.add("hidden");
    rollupBar.innerHTML = "";
    grid.innerHTML = "";
    empty.classList.remove("hidden");
    return;
  }

  if (isRollupListMode) {
    const expandedCount = filtered.filter((t) => appState.expandedInRollup.has(t.id)).length;
    const label =
      expandedCount > 0
        ? `${expandedCount} of ${filtered.length} expanded — click any rolled-up issue to load media`
        : `${filtered.length} issue${filtered.length === 1 ? "" : "s"} rolled up — click any issue to expand & load media`;
    rollupBar.classList.remove("hidden");
    rollupBar.innerHTML = `
      <span class="rollup-summary">${escapeHtml(label)}</span>
      ${expandedCount > 0 ? `<button type="button" class="btn btn-ghost btn-sm" data-rollup-action="collapse-all">Collapse All</button>` : ""}
    `;
  } else {
    rollupBar.classList.add("hidden");
    rollupBar.innerHTML = "";
  }

  empty.classList.add("hidden");
  grid.innerHTML = filtered.map((ticket) => renderShotCard(ticket)).join("");
}

function getBatchProgress() {
  const tickets = getAllTickets();
  const cookingTickets = tickets.filter((t) => t.status === "cooking");
  const cookingIds = cookingTickets.map((t) => t.id);
  const cookingRemaining = cookingIds.length;
  const serverProgress = appState.serverState && appState.serverState.batch_progress;

  if (cookingRemaining === 0) {
    appState.observedCookingBatchIds.clear();
  } else {
    cookingIds.forEach((tid) => {
      appState.observedCookingBatchIds.add(String(tid).toUpperCase());
    });
    if (
      serverProgress &&
      serverProgress.cooking_remaining > 0 &&
      Array.isArray(serverProgress.batch_ids)
    ) {
      serverProgress.batch_ids.forEach((tid) => {
        if (tid) {
          appState.observedCookingBatchIds.add(String(tid).toUpperCase());
        }
      });
    } else {
      const cookingTimes = cookingTickets
        .map((t) => String(t.updated_at || "").trim())
        .filter(Boolean);
      if (cookingTimes.length > 0) {
        const earliest = cookingTimes.reduce((minVal, curVal) => (curVal < minVal ? curVal : minVal));
        tickets.forEach((t) => {
          if (
            t.status === "in_review" &&
            !hasActiveChildren(t.id) &&
            String(t.updated_at || "").trim() >= earliest
          ) {
            appState.observedCookingBatchIds.add(String(t.id).toUpperCase());
          }
        });
      }
    }
  }

  const cookingTotal =
    cookingRemaining > 0
      ? Math.max(cookingRemaining, appState.observedCookingBatchIds.size)
      : 0;

  const reviewable = tickets.filter((t) => isDirectorReviewable(t) && !hasActiveChildren(t.id));
  const reviewTotal = reviewable.length;
  const reviewMarked = reviewable.filter((t) =>
    Boolean(appState.pendingReviews[t.id] && appState.pendingReviews[t.id].verdict)
  ).length;
  const reviewRemaining = Math.max(0, reviewTotal - reviewMarked);

  return {
    cookingRemaining,
    cookingTotal,
    cookingIds,
    reviewTotal,
    reviewMarked,
    reviewRemaining,
  };
}

function renderDirectorDock() {
  const entries = Object.entries(appState.pendingReviews).filter(([, val]) => hasAnyPendingChange(val));
  const readyToSend = entries.filter(([, val]) => Boolean(val.verdict));
  const redlineCount = entries.filter(([, val]) => Boolean(val.redlineDataUrl)).length;
  const progress = getBatchProgress();

  document.getElementById("dock-count").textContent = `${readyToSend.length} pending verdict${readyToSend.length === 1 ? "" : "s"}`;
  document.getElementById("dock-redlines").textContent = `${redlineCount} redline${redlineCount === 1 ? "" : "s"} attached`;

  const batchPill = document.getElementById("dock-batch-pill");
  if (batchPill) {
    batchPill.className = "dock-batch-pill";
    if (progress.cookingRemaining > 0) {
      batchPill.classList.add("is-cooking");
      batchPill.title = `Still cooking: ${progress.cookingIds.join(", ")}`;
      batchPill.innerHTML = `<span class="batch-dot" aria-hidden="true"></span><span>Batch: ${progress.cookingRemaining} of ${progress.cookingTotal} left cooking</span>`;
    } else if (progress.reviewTotal > 0) {
      batchPill.title = `${progress.reviewMarked} marked of ${progress.reviewTotal} waiting in review`;
      if (progress.reviewRemaining > 0) {
        batchPill.classList.add("is-review");
        batchPill.textContent = `Batch: ${progress.reviewRemaining} of ${progress.reviewTotal} left to review`;
      } else {
        batchPill.classList.add("is-ready");
        batchPill.textContent = `Batch: 0 of ${progress.reviewTotal} left — ready`;
      }
    } else {
      batchPill.classList.add("hidden");
      batchPill.textContent = "";
      batchPill.removeAttribute("title");
    }
  }

  const sendBtn = document.getElementById("btn-send-kitchen");
  sendBtn.disabled = readyToSend.length === 0;
}

function renderBatchBanner() {
  const banner = document.getElementById("batch-banner");
  const batch = appState.lastBatchResult;
  if (!batch) {
    banner.classList.add("hidden");
    banner.innerHTML = "";
    return;
  }
  const summaryText = (batch.director_summary || []).join("  |  ");
  banner.classList.remove("hidden");
  banner.innerHTML = `
    <div class="batch-banner-text">
      <strong>Batch sent back to kitchen (${batch.decisions.length} decision${batch.decisions.length === 1 ? "" : "s"})</strong>
      <code>${escapeHtml(summaryText)}</code>
    </div>
    <div class="footer-actions">
      <button type="button" class="btn btn-primary btn-sm" id="btn-copy-prompt">Copy Producer Prompt</button>
      <button type="button" class="btn btn-ghost btn-sm" id="btn-dismiss-banner">Dismiss</button>
    </div>
  `;
}

function renderGhHeaderAndBanner() {
  const subtitleEl = document.getElementById("board-subtitle");
  if (subtitleEl) {
    const projectName =
      appState.serverState && appState.serverState.project_name
        ? String(appState.serverState.project_name).trim()
        : "";
    subtitleEl.textContent = projectName
      ? `${projectName} · Lucas Red-Marker Review Board`
      : "Lucas Red-Marker Review Board";
  }

  const liveBtn = document.getElementById("btn-live-queue");
  const inReviewCount = getAllTickets().filter((t) => isDirectorReviewable(t)).length;
  if (inReviewCount > 0 && !appState.focusedTicketId) {
    liveBtn.textContent = `Live Review (${inReviewCount})`;
    liveBtn.classList.remove("hidden");
  } else {
    liveBtn.classList.add("hidden");
  }

  const badge = document.getElementById("gh-repo-badge");
  const ghCfg = appState.serverState && appState.serverState.queue ? appState.serverState.queue.github : null;
  if (ghCfg && ghCfg.enabled && ghCfg.repo) {
    badge.textContent = ghCfg.repo;
    badge.classList.remove("hidden");
  } else {
    badge.classList.add("hidden");
  }

  const banner = document.getElementById("gh-banner");
  const info = appState.lastGhBanner;
  if (!info) {
    banner.classList.add("hidden");
    banner.innerHTML = "";
    return;
  }
  banner.classList.remove("hidden");
  banner.classList.toggle("banner-error", Boolean(info.isError));
  banner.innerHTML = `
    <div class="batch-banner-text">
      <strong>${escapeHtml(info.title)}</strong>
      <code>${escapeHtml(info.detail)}</code>
    </div>
    <button type="button" class="btn btn-ghost btn-sm" id="btn-dismiss-gh-banner">Dismiss</button>
  `;
}

function noteAutoSyncWarnings(ghSync) {
  if (!ghSync) {
    return;
  }
  const list = Array.isArray(ghSync) ? ghSync : [ghSync];
  const failures = list.filter((item) => item && item.ok === false);
  if (failures.length > 0) {
    appState.lastGhBanner = {
      isError: true,
      title: "Local changes saved; GitHub sync hit a warning",
      detail: failures.map((f) => `${f.id || "ticket"}: ${f.error || "sync error"}`).join(" | "),
    };
  }
}

async function syncGitHubNow() {
  const btn = document.getElementById("btn-sync-github");
  btn.disabled = true;
  btn.textContent = "Syncing...";
  try {
    const res = await fetch("/api/sync-github", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pull: true }),
    });
    const payload = await res.json();
    if (!res.ok) {
      appState.lastGhBanner = {
        isError: true,
        title: "GitHub sync failed",
        detail: payload.error || `HTTP ${res.status}`,
      };
      renderGhHeaderAndBanner();
      return;
    }
    const s = payload.summary || {};
    const errCount = (s.errors || []).length;
    appState.lastGhBanner = {
      isError: errCount > 0,
      title: errCount > 0 ? "GitHub sync completed with warnings" : `GitHub synced (${s.repo || "repo"})`,
      detail: `pulled=${(s.pulled || []).length} created=${(s.created || []).length} takes=${s.takes_posted || 0} reviews=${s.reviews_posted || 0} updated=${(s.updated || []).length}${errCount ? ` errors=${errCount}` : ""}`,
    };
    appState.serverState = payload.state;
    appState.stateEtag = (payload.state && payload.state.etag) || "";
    appState.cacheBust = Date.now();
    renderAll();
  } finally {
    btn.disabled = false;
    btn.textContent = "Sync GitHub";
  }
}

function renderAll() {
  if (!appState.serverState) {
    return;
  }
  renderGhHeaderAndBanner();
  renderStatsBar();
  renderFilters();
  renderRequestBanner();
  renderBatchBanner();
  renderShotsGrid();
  renderDirectorDock();
}

function buildProducerPrompt(batch) {
  const lines = [
    "/teamwork Process the latest Lucas Red-Marker dailies review batch:",
    `Run \`python ${getCliCommandPath()} next-work\` and read \`.dailies/red_marker_batch.json\`.`,
  ];
  (batch.decisions || []).forEach((item) => {
    const parts = [`- ${item.id} (${item.department}): ${String(item.verdict).toUpperCase()}`];
    if (item.note) {
      parts.push(`Note: "${item.note}"`);
    }
    if (item.redline_abs_path) {
      parts.push(`Inspect redline PNG with read_file: ${item.redline_abs_path}`);
    }
    lines.push(parts.join(" | "));
  });
  return lines.join("\n");
}

async function submitPendingBatch() {
  const decisions = [];
  Object.entries(appState.pendingReviews).forEach(([ticketId, entry]) => {
    if (!entry.verdict) {
      return;
    }
    decisions.push({
      id: ticketId,
      verdict: entry.verdict,
      note: entry.note || "",
      source_media: entry.sourceMedia || "",
      redline_png_data_url: entry.redlineDataUrl || "",
    });
  });
  if (decisions.length === 0) {
    return;
  }
  const sendBtn = document.getElementById("btn-send-kitchen");
  sendBtn.disabled = true;
  sendBtn.textContent = "Sending...";
  try {
    const res = await fetch("/api/submit-review", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decisions }),
    });
    const payload = await res.json();
    if (!res.ok || !payload.ok) {
      alert(payload.error || "Failed to submit review batch.");
      return;
    }
    decisions.forEach((d) => {
      delete appState.pendingReviews[d.id];
    });
    const wasFocused = Boolean(appState.focusedTicketId);
    appState.lastBatchResult = payload.batch;
    appState.serverState = payload.state;
    appState.stateEtag = (payload.state && payload.state.etag) || "";
    appState.cacheBust = Date.now();
    if (wasFocused) {
      const nextReady = getFilteredTickets();
      appState.focusedTicketId = nextReady.length > 0 ? nextReady[0].id : null;
    }
    noteAutoSyncWarnings(payload.github_sync);
    renderAll();
  } finally {
    sendBtn.textContent = "Send Back to Kitchen";
    renderDirectorDock();
  }
}

async function seedSampleShot() {
  const res = await fetch("/api/seed-sample", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
  const payload = await res.json();
  if (!res.ok || !payload.ok) {
    alert(payload.error || "Failed to seed sample shot.");
    return;
  }
  appState.statusFilter = "in_review";
  appState.serverState = payload.state;
  appState.stateEtag = (payload.state && payload.state.etag) || "";
  appState.cacheBust = Date.now();
  noteAutoSyncWarnings(payload.github_sync);
  renderAll();
}

async function handleLaunchGodot(ticketId, scenePath, btn) {
  const originalText = btn ? btn.textContent : "Launch in Godot";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Launching...";
  }
  try {
    const res = await fetch("/api/launch-godot", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: ticketId, scene: scenePath }),
    });
    const payload = await res.json();
    if (!res.ok || !payload.ok) {
      throw new Error(payload.error || "Failed to launch Godot.");
    }
    appState.lastGhBanner = {
      isError: false,
      title: `Launched ${ticketId} in Godot`,
      detail: `${payload.command || scenePath}${payload.pid ? ` (pid ${payload.pid})` : ""}`,
    };
  } catch (err) {
    appState.lastGhBanner = {
      isError: true,
      title: `Could not launch ${ticketId}`,
      detail: err && err.message ? err.message : String(err),
    };
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = originalText;
    }
    renderGhHeaderAndBanner();
  }
}

async function resetTicketVerdict(ticketId) {
  const res = await fetch("/api/reset-verdict", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: ticketId }),
  });
  const payload = await res.json();
  if (!res.ok || !payload.ok) {
    alert(payload.error || "Failed to reopen review.");
    return;
  }
  appState.serverState = payload.state;
  appState.stateEtag = (payload.state && payload.state.etag) || "";
  appState.cacheBust = Date.now();
  noteAutoSyncWarnings(payload.github_sync);
  renderAll();
}

function getTicketById(ticketId) {
  const tickets = appState.serverState ? appState.serverState.queue.tickets : [];
  return tickets.find((t) => t.id === ticketId) || null;
}

function getRedlineSourceOptions(ticket) {
  return getAvailableMediaOptions(ticket).filter(
    (opt) => opt.key !== "redline" && opt.key !== "prev_take"
  );
}

function loadCanvasBaseImage(url) {
  const canvas = document.getElementById("redline-canvas");
  const ctx = canvas.getContext("2d");
  const img = new Image();
  img.onload = () => {
    const scale = img.naturalWidth < 640 ? 2 : 1;
    canvas.width = Math.max(1, img.naturalWidth * scale);
    canvas.height = Math.max(1, img.naturalHeight * scale);
    appState.modal.baseImage = img;
    redrawRedlineCanvas();
  };
  img.onerror = () => {
    canvas.width = 960;
    canvas.height = 540;
    ctx.fillStyle = "#121722";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
  };
  img.src = url;
}

function drawStrokeOnContext(ctx, stroke) {
  ctx.save();
  ctx.strokeStyle = stroke.color;
  ctx.fillStyle = stroke.color;
  ctx.lineWidth = stroke.width;
  ctx.lineCap = "round";
  ctx.lineJoin = "round";

  if (stroke.type === "sharpie") {
    const pts = stroke.points;
    if (pts.length === 1) {
      ctx.beginPath();
      ctx.arc(pts[0].x, pts[0].y, stroke.width * 0.5, 0, Math.PI * 2);
      ctx.fill();
    } else if (pts.length > 1) {
      ctx.beginPath();
      ctx.moveTo(pts[0].x, pts[0].y);
      for (let i = 1; i < pts.length; i += 1) {
        ctx.lineTo(pts[i].x, pts[i].y);
      }
      ctx.stroke();
    }
  } else if (stroke.type === "circle") {
    const cx = (stroke.x0 + stroke.x1) * 0.5;
    const cy = (stroke.y0 + stroke.y1) * 0.5;
    const rx = Math.max(4, Math.abs(stroke.x1 - stroke.x0) * 0.5);
    const ry = Math.max(4, Math.abs(stroke.y1 - stroke.y0) * 0.5);
    ctx.beginPath();
    ctx.ellipse(cx, cy, rx, ry, 0, 0, Math.PI * 2);
    ctx.stroke();
  } else if (stroke.type === "arrow") {
    const dx = stroke.x1 - stroke.x0;
    const dy = stroke.y1 - stroke.y0;
    const angle = Math.atan2(dy, dx);
    const headLen = Math.max(16, stroke.width * 3.4);
    ctx.beginPath();
    ctx.moveTo(stroke.x0, stroke.y0);
    ctx.lineTo(stroke.x1, stroke.y1);
    ctx.stroke();

    ctx.beginPath();
    ctx.moveTo(stroke.x1, stroke.y1);
    ctx.lineTo(
      stroke.x1 - headLen * Math.cos(angle - Math.PI / 6),
      stroke.y1 - headLen * Math.sin(angle - Math.PI / 6)
    );
    ctx.lineTo(
      stroke.x1 - headLen * Math.cos(angle + Math.PI / 6),
      stroke.y1 - headLen * Math.sin(angle + Math.PI / 6)
    );
    ctx.closePath();
    ctx.fill();
  } else if (stroke.type === "label") {
    const fontSize = Math.max(16, stroke.width * 3 + 6);
    ctx.font = `700 ${fontSize}px "Segoe UI", sans-serif`;
    const metrics = ctx.measureText(stroke.text);
    const padX = 8;
    const padY = 5;
    const boxW = metrics.width + padX * 2;
    const boxH = fontSize + padY * 2;
    const bx = Math.max(4, Math.min(ctx.canvas.width - boxW - 4, stroke.x));
    const by = Math.max(4, Math.min(ctx.canvas.height - boxH - 4, stroke.y - boxH * 0.5));
    ctx.fillStyle = "rgba(15, 19, 27, 0.9)";
    ctx.fillRect(bx, by, boxW, boxH);
    ctx.lineWidth = 2;
    ctx.strokeRect(bx, by, boxW, boxH);
    ctx.fillStyle = stroke.color;
    ctx.textBaseline = "top";
    ctx.fillText(stroke.text, bx + padX, by + padY);
  }
  ctx.restore();
}

function redrawRedlineCanvas() {
  const canvas = document.getElementById("redline-canvas");
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  if (appState.modal.baseImage) {
    ctx.drawImage(appState.modal.baseImage, 0, 0, canvas.width, canvas.height);
  }
  appState.modal.strokes.forEach((stroke) => drawStrokeOnContext(ctx, stroke));
  if (appState.modal.draftStroke) {
    drawStrokeOnContext(ctx, appState.modal.draftStroke);
  }
}

function openRedlineModal(ticketId) {
  const ticket = getTicketById(ticketId);
  if (!ticket) {
    return;
  }
  const sources = getRedlineSourceOptions(ticket);
  if (sources.length === 0) {
    return;
  }
  const activeTab = appState.activeMediaTab[ticketId];
  const initialSource =
    sources.find((s) => s.key === activeTab) ||
    sources.find((s) => s.key === "strip") ||
    sources[0];

  appState.modal.ticketId = ticketId;
  appState.modal.sourceKey = initialSource.key;
  appState.modal.strokes = [];
  appState.modal.draftStroke = null;
  appState.modal.isDrawing = false;
  appState.modal.pendingLabelPt = null;

  document.getElementById("redline-ticket-id").textContent = ticket.id;
  document.getElementById("redline-ticket-title").textContent = ticket.title;
  renderRedlineSourceTabs(sources);
  hideCanvasLabelInput();
  document.getElementById("redline-modal").classList.remove("hidden");
  loadCanvasBaseImage(initialSource.url);
}

function renderRedlineSourceTabs(sources) {
  const container = document.getElementById("redline-source-tabs");
  container.innerHTML = sources
    .map((src) => {
      const active = src.key === appState.modal.sourceKey ? "active" : "";
      return `<button type="button" class="media-tab ${active}" data-redline-source="${escapeHtml(src.key)}">${escapeHtml(src.label)}</button>`;
    })
    .join("");
}

function closeRedlineModal() {
  hideCanvasLabelInput();
  appState.modal.ticketId = null;
  appState.modal.isDrawing = false;
  document.getElementById("redline-modal").classList.add("hidden");
}

function hideCanvasLabelInput() {
  const input = document.getElementById("canvas-label-input");
  input.classList.add("hidden");
  input.value = "";
  appState.modal.pendingLabelPt = null;
}

function commitCanvasLabelInput() {
  const input = document.getElementById("canvas-label-input");
  const text = input.value.trim();
  const pt = appState.modal.pendingLabelPt;
  hideCanvasLabelInput();
  if (text && pt) {
    appState.modal.strokes.push({
      type: "label",
      color: SHARPIE_COLOR,
      width: appState.modal.strokeWidth,
      x: pt.x,
      y: pt.y,
      text,
    });
    redrawRedlineCanvas();
  }
}

function getCanvasCoords(clientX, clientY) {
  const canvas = document.getElementById("redline-canvas");
  const rect = canvas.getBoundingClientRect();
  return {
    x: ((clientX - rect.left) / rect.width) * canvas.width,
    y: ((clientY - rect.top) / rect.height) * canvas.height,
  };
}

function attachRedlineToTicket() {
  const ticketId = appState.modal.ticketId;
  if (!ticketId) {
    return;
  }
  commitCanvasLabelInput();
  redrawRedlineCanvas();
  const canvas = document.getElementById("redline-canvas");
  const dataUrl = canvas.toDataURL("image/png");
  const entry = ensurePendingEntry(ticketId);
  entry.redlineDataUrl = dataUrl;
  entry.sourceMedia = appState.modal.sourceKey;
  if (!entry.verdict) {
    entry.verdict = "revise";
  }
  appState.activeMediaTab[ticketId] = "redline";
  closeRedlineModal();
  renderAll();
}

function buildRequestProducerPrompt(req) {
  const reqId = req && req.id ? String(req.id).trim() : "";
  const cliPath = getCliCommandPath();
  const deptList =
    Object.keys(getDepartmentsMap())
      .filter((k) => k !== "dailies_qa")
      .join(", ") || "general, codebase";
  const header = reqId
    ? `/teamwork Triage and cook new Director Request ${reqId}:`
    : "/teamwork Triage and cook new Director Request:";
  const triageAction = reqId
    ? `resolve_request / python ${cliPath} resolve-request --id ${reqId} --tickets <IDs>`
    : "resolve_request";
  return [
    header,
    `"${req.text}"`,
    "",
    "Instructions:",
    "1. Decide whether this should be 1 atomic ticket or broken into 2+ small, independently reviewable sub-feature tickets (1 feature or tight micro-set per ticket).",
    `2. Auto-pick the right department(s) (${deptList}) and clear titles via add_ticket / python ${cliPath} add-ticket, then mark ${reqId || "the request"} triaged via ${triageAction}.`,
    "3. Dispatch workers, verify checks, and publish visual takes live to George Borde.",
  ].join("\n");
}

function renderRequestBanner() {
  const banner = document.getElementById("request-banner");
  const info = appState.lastRequestBanner;
  if (!info) {
    banner.classList.add("hidden");
    banner.innerHTML = "";
    return;
  }
  const label = info.id ? `Request ${info.id} queued` : "Request queued";
  banner.classList.remove("hidden");
  banner.innerHTML = `
    <div class="batch-banner-text">
      <strong>${escapeHtml(label)} — Copy prompt to dispatch Producer</strong>
      <code>${escapeHtml(info.text)}</code>
    </div>
    <div class="footer-actions">
      <button type="button" class="btn btn-primary btn-sm" id="btn-copy-request-prompt">Copy Producer Prompt</button>
      <button type="button" class="btn btn-ghost btn-sm" id="btn-dismiss-request-banner">Dismiss</button>
    </div>
  `;
}

function openRequestModal() {
  const textarea = document.getElementById("request-text");
  const submitBtn = document.getElementById("btn-request-submit");
  textarea.value = "";
  submitBtn.disabled = false;
  submitBtn.textContent = "Send Request";
  document.getElementById("request-modal").classList.remove("hidden");
  textarea.focus();
}

function closeRequestModal() {
  document.getElementById("request-modal").classList.add("hidden");
}

async function submitNewRequest(event) {
  event.preventDefault();
  const text = document.getElementById("request-text").value.trim();
  if (!text) {
    return;
  }
  const submitBtn = document.getElementById("btn-request-submit");
  submitBtn.disabled = true;
  submitBtn.textContent = "Sending...";
  try {
    const res = await fetch("/api/requests", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    const payload = await res.json();
    if (!res.ok || !payload.ok) {
      alert(payload.error || "Failed to submit request.");
      return;
    }
    const req = payload.request || { id: "", text };
    appState.lastRequestBanner = {
      id: req.id || "",
      text,
      prompt: buildRequestProducerPrompt(req),
    };
    closeRequestModal();
    appState.serverState = payload.state;
    appState.stateEtag = (payload.state && payload.state.etag) || "";
    appState.cacheBust = Date.now();
    renderAll();
  } finally {
    submitBtn.disabled = false;
    submitBtn.textContent = "Send Request";
  }
}

function setupEventListeners() {
  document.getElementById("btn-live-queue").addEventListener("click", () => {
    appState.deptFilter = "all";
    appState.statusFilter = "in_review";
    const first = getFilteredTickets()[0];
    appState.focusedTicketId = first ? first.id : null;
    renderAll();
    window.scrollTo({ top: 0, behavior: "smooth" });
  });
  document.getElementById("btn-sync-github").addEventListener("click", syncGitHubNow);
  document.getElementById("gh-banner").addEventListener("click", (event) => {
    if (event.target.id === "btn-dismiss-gh-banner") {
      appState.lastGhBanner = null;
      renderGhHeaderAndBanner();
    }
  });
  document.getElementById("btn-refresh").addEventListener("click", () => fetchState(false));
  document.getElementById("btn-seed-sample").addEventListener("click", seedSampleShot);
  document.getElementById("btn-empty-seed").addEventListener("click", seedSampleShot);
  document.getElementById("btn-new-request").addEventListener("click", openRequestModal);
  document.getElementById("btn-empty-request").addEventListener("click", openRequestModal);
  document.getElementById("btn-request-close").addEventListener("click", closeRequestModal);
  document.getElementById("btn-request-cancel").addEventListener("click", closeRequestModal);
  document.getElementById("request-form").addEventListener("submit", submitNewRequest);
  document.getElementById("btn-send-kitchen").addEventListener("click", submitPendingBatch);

  document.getElementById("btn-clear-pending").addEventListener("click", () => {
    appState.pendingReviews = {};
    renderAll();
  });

  document.getElementById("dept-filters").addEventListener("click", (event) => {
    const btn = event.target.closest("[data-dept]");
    if (!btn) {
      return;
    }
    appState.deptFilter = btn.dataset.dept;
    renderAll();
  });

  document.getElementById("status-filters").addEventListener("click", (event) => {
    const btn = event.target.closest("[data-status]");
    if (!btn) {
      return;
    }
    const nextStatus = btn.dataset.status;
    if (isRollupStatus(nextStatus)) {
      appState.expandedInRollup.clear();
    }
    appState.statusFilter = nextStatus;
    renderAll();
  });

  const searchInput = document.getElementById("search-input");
  const searchClearBtn = document.getElementById("btn-search-clear");
  if (searchInput && searchClearBtn) {
    const syncSearchClear = () => {
      searchClearBtn.classList.toggle("hidden", !appState.searchQuery);
    };
    searchInput.addEventListener("input", () => {
      appState.searchQuery = searchInput.value;
      syncSearchClear();
      renderShotsGrid();
    });
    searchInput.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        if (searchInput.value || appState.searchQuery) {
          searchInput.value = "";
          appState.searchQuery = "";
          syncSearchClear();
          renderShotsGrid();
        }
      }
    });
    searchClearBtn.addEventListener("click", () => {
      searchInput.value = "";
      appState.searchQuery = "";
      syncSearchClear();
      renderShotsGrid();
      searchInput.focus();
    });
  }

  document.getElementById("rollup-bar").addEventListener("click", (event) => {
    const btn = event.target.closest("[data-rollup-action]");
    if (!btn) {
      return;
    }
    if (btn.dataset.rollupAction === "collapse-all") {
      appState.expandedInRollup.clear();
      renderShotsGrid();
    }
  });

  document.getElementById("request-banner").addEventListener("click", async (event) => {
    if (event.target.id === "btn-copy-request-prompt" && appState.lastRequestBanner) {
      await navigator.clipboard.writeText(appState.lastRequestBanner.prompt);
      event.target.textContent = "Copied!";
      setTimeout(() => {
        event.target.textContent = "Copy Producer Prompt";
      }, 1500);
    } else if (event.target.id === "btn-dismiss-request-banner") {
      appState.lastRequestBanner = null;
      renderRequestBanner();
    }
  });

  document.getElementById("batch-banner").addEventListener("click", async (event) => {
    if (event.target.id === "btn-copy-prompt" && appState.lastBatchResult) {
      const promptText = buildProducerPrompt(appState.lastBatchResult);
      await navigator.clipboard.writeText(promptText);
      event.target.textContent = "Copied!";
      setTimeout(() => {
        event.target.textContent = "Copy Producer Prompt";
      }, 1500);
    } else if (event.target.id === "btn-dismiss-banner") {
      appState.lastBatchResult = null;
      renderBatchBanner();
    }
  });

  document.getElementById("focus-bar").addEventListener("click", (event) => {
    const btn = event.target.closest("[data-focus-nav]");
    if (!btn) {
      return;
    }
    const nav = btn.dataset.focusNav;
    if (nav === "exit") {
      appState.focusedTicketId = null;
      renderShotsGrid();
    } else if (btn.dataset.target) {
      appState.focusedTicketId = btn.dataset.target;
      renderShotsGrid();
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  });

  const shotsGrid = document.getElementById("shots-grid");
  shotsGrid.addEventListener("click", (event) => {
    if (event.target.closest("a")) {
      return;
    }
    const actionEl = event.target.closest("[data-action]");
    if (!actionEl) {
      return;
    }
    const action = actionEl.dataset.action;
    const ticketId = actionEl.dataset.ticket;
    if (action === "toggle-rollup") {
      if (appState.expandedInRollup.has(ticketId)) {
        appState.expandedInRollup.delete(ticketId);
      } else {
        appState.expandedInRollup.add(ticketId);
      }
      renderShotsGrid();
    } else if (action === "toggle-focus") {
      appState.focusedTicketId = appState.focusedTicketId === ticketId ? null : ticketId;
      renderShotsGrid();
      window.scrollTo({ top: 0, behavior: "smooth" });
    } else if (action === "launch-godot") {
      handleLaunchGodot(ticketId, actionEl.dataset.scene || "", actionEl);
    } else if (action === "media-tab") {
      appState.activeMediaTab[ticketId] = actionEl.dataset.media;
      renderShotsGrid();
    } else if (action === "open-redline") {
      openRedlineModal(ticketId);
    } else if (action === "reset-verdict") {
      resetTicketVerdict(ticketId);
    } else if (action === "verdict") {
      const clicked = actionEl.dataset.verdict;
      const entry = ensurePendingEntry(ticketId);
      entry.verdict = entry.verdict === clicked ? "" : clicked;
      pruneEmptyPending(ticketId);
      renderShotsGrid();
      renderDirectorDock();
    }
  });

  shotsGrid.addEventListener("input", (event) => {
    if (event.target.dataset.action !== "note-input") {
      return;
    }
    const ticketId = event.target.dataset.ticket;
    const entry = ensurePendingEntry(ticketId);
    entry.note = event.target.value;
    pruneEmptyPending(ticketId);
    const card = event.target.closest("[data-ticket-card]");
    if (card) {
      card.classList.toggle("has-pending", hasAnyPendingChange(appState.pendingReviews[ticketId]));
    }
    renderDirectorDock();
  });

  document.getElementById("redline-source-tabs").addEventListener("click", (event) => {
    const btn = event.target.closest("[data-redline-source]");
    if (!btn || !appState.modal.ticketId) {
      return;
    }
    const ticket = getTicketById(appState.modal.ticketId);
    const sources = getRedlineSourceOptions(ticket);
    const selected = sources.find((s) => s.key === btn.dataset.redlineSource);
    if (!selected) {
      return;
    }
    appState.modal.sourceKey = selected.key;
    appState.modal.strokes = [];
    renderRedlineSourceTabs(sources);
    loadCanvasBaseImage(selected.url);
  });

  document.getElementById("redline-tool-buttons").addEventListener("click", (event) => {
    const btn = event.target.closest("[data-tool]");
    if (!btn) {
      return;
    }
    appState.modal.tool = btn.dataset.tool;
    document.querySelectorAll("#redline-tool-buttons .tool-btn").forEach((el) => {
      el.classList.toggle("active", el.dataset.tool === appState.modal.tool);
    });
  });

  document.getElementById("redline-size-buttons").addEventListener("click", (event) => {
    const btn = event.target.closest("[data-size]");
    if (!btn) {
      return;
    }
    appState.modal.strokeWidth = Number(btn.dataset.size);
    document.querySelectorAll("#redline-size-buttons .tool-btn").forEach((el) => {
      el.classList.toggle("active", Number(el.dataset.size) === appState.modal.strokeWidth);
    });
  });

  document.getElementById("btn-redline-undo").addEventListener("click", () => {
    appState.modal.strokes.pop();
    redrawRedlineCanvas();
  });

  document.getElementById("btn-redline-clear").addEventListener("click", () => {
    appState.modal.strokes = [];
    redrawRedlineCanvas();
  });

  document.getElementById("btn-redline-cancel").addEventListener("click", closeRedlineModal);
  document.getElementById("btn-redline-attach").addEventListener("click", attachRedlineToTicket);

  window.addEventListener("keydown", (event) => {
    const redlineOpen = !document.getElementById("redline-modal").classList.contains("hidden");
    const requestOpen = !document.getElementById("request-modal").classList.contains("hidden");
    if (event.key === "Escape" && !redlineOpen && !requestOpen && appState.focusedTicketId) {
      appState.focusedTicketId = null;
      renderShotsGrid();
    }
  });

  const canvas = document.getElementById("redline-canvas");
  const labelInput = document.getElementById("canvas-label-input");
  const stage = document.getElementById("canvas-stage");

  labelInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      commitCanvasLabelInput();
    } else if (event.key === "Escape") {
      event.preventDefault();
      hideCanvasLabelInput();
    }
  });

  canvas.addEventListener("pointerdown", (event) => {
    if (appState.modal.tool === "label") {
      if (!labelInput.classList.contains("hidden")) {
        commitCanvasLabelInput();
      }
      const pt = getCanvasCoords(event.clientX, event.clientY);
      const stageRect = stage.getBoundingClientRect();
      appState.modal.pendingLabelPt = pt;
      labelInput.style.left = `${Math.max(12, event.clientX - stageRect.left + stage.scrollLeft)}px`;
      labelInput.style.top = `${Math.max(12, event.clientY - stageRect.top + stage.scrollTop)}px`;
      labelInput.classList.remove("hidden");
      labelInput.focus();
      return;
    }
    const pt = getCanvasCoords(event.clientX, event.clientY);
    appState.modal.isDrawing = true;
    canvas.setPointerCapture(event.pointerId);
    if (appState.modal.tool === "sharpie") {
      appState.modal.draftStroke = {
        type: "sharpie",
        color: SHARPIE_COLOR,
        width: appState.modal.strokeWidth,
        points: [pt],
      };
    } else {
      appState.modal.draftStroke = {
        type: appState.modal.tool,
        color: SHARPIE_COLOR,
        width: appState.modal.strokeWidth,
        x0: pt.x,
        y0: pt.y,
        x1: pt.x,
        y1: pt.y,
      };
    }
    redrawRedlineCanvas();
  });

  canvas.addEventListener("pointermove", (event) => {
    if (!appState.modal.isDrawing || !appState.modal.draftStroke) {
      return;
    }
    const pt = getCanvasCoords(event.clientX, event.clientY);
    if (appState.modal.draftStroke.type === "sharpie") {
      appState.modal.draftStroke.points.push(pt);
    } else {
      appState.modal.draftStroke.x1 = pt.x;
      appState.modal.draftStroke.y1 = pt.y;
    }
    redrawRedlineCanvas();
  });

  function finishPointerStroke() {
    if (!appState.modal.isDrawing || !appState.modal.draftStroke) {
      return;
    }
    appState.modal.strokes.push(appState.modal.draftStroke);
    appState.modal.draftStroke = null;
    appState.modal.isDrawing = false;
    redrawRedlineCanvas();
  }

  canvas.addEventListener("pointerup", finishPointerStroke);
  canvas.addEventListener("pointercancel", finishPointerStroke);

  function canAutoPollNow() {
    if (document.hidden) {
      return false;
    }
    const autoEnabled = document.getElementById("auto-refresh-toggle").checked;
    if (!autoEnabled) {
      return false;
    }
    const modalOpen =
      !document.getElementById("redline-modal").classList.contains("hidden") ||
      !document.getElementById("request-modal").classList.contains("hidden");
    const activeEl = document.activeElement;
    const isEditingField =
      activeEl &&
      (activeEl.tagName === "TEXTAREA" ||
        (activeEl.tagName === "INPUT" && activeEl.id !== "search-input"));
    return !modalOpen && !isEditingField;
  }

  document.addEventListener("visibilitychange", () => {
    if (canAutoPollNow()) {
      fetchState(true);
    }
  });

  setInterval(() => {
    if (!canAutoPollNow()) {
      return;
    }
    fetchState(true);
  }, 5000);
}

setupEventListeners();
fetchState(false);
