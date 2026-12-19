const SHARPIE_COLOR = "#ff2a3c";
const ROLLUP_DEFAULT_STATUSES = new Set(["all", "approved", "killed"]);
const ICON_FULLSCREEN =
  '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 6V2.5H6M10 2.5h3.5V6M13.5 10v3.5H10M6 13.5H2.5V10"/></svg>';
const ICON_EXIT_FULLSCREEN =
  '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 2.5V6H2.5M10 2.5V6h3.5M10 13.5V10h3.5M6 13.5V10H2.5"/></svg>';
const ICON_CARET_UP =
  '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3.5 10L8 5.5L12.5 10"/></svg>';
const ICON_CARET_DOWN =
  '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3.5 6L8 10.5L12.5 6"/></svg>';

function isRollupStatus(status) {
  return ROLLUP_DEFAULT_STATUSES.has(status);
}

const STATUS_LABELS = {
  all: "All",
  in_review: "In Review",
  revise: "Revise",
  approved: "Approved",
  cooking: "Cooking",
  queued: "Queued",
  killed: "Killed",
};

const appState = {
  serverState: null,
  stateEtag: "",
  selectedDepts: null,
  statusFilter: "in_review",
  featureFilter: "all",
  viewMode: "grid",
  searchQuery: "",
  pendingReviews: {},
  activeMediaTab: {},
  lastBatchResult: null,
  lastRequestBanner: null,
  lastGhBanner: null,
  cacheBust: Date.now(),
  focusedTicketId: null,
  expandedInRollup: new Set(),
  collapsedParents: new Set(),
  observedCookingBatchIds: new Set(),
  capturedRedlineSource: null,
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

let h264Mp4SupportCache = null;

function browserSupportsH264Mp4() {
  if (h264Mp4SupportCache !== null) {
    return h264Mp4SupportCache;
  }
  try {
    const probe = document.createElement("video");
    if (!probe || typeof probe.canPlayType !== "function") {
      h264Mp4SupportCache = true;
      return h264Mp4SupportCache;
    }
    const baseline = probe.canPlayType('video/mp4; codecs="avc1.42E01E"');
    const high = probe.canPlayType('video/mp4; codecs="avc1.64001f"');
    h264Mp4SupportCache = Boolean(baseline || high);
  } catch (_err) {
    h264Mp4SupportCache = false;
  }
  return h264Mp4SupportCache;
}

function mediaUrl(relPath, opts = {}) {
  if (!relPath) {
    return "";
  }
  const encoded = relPath
    .split("/")
    .map((seg) => encodeURIComponent(seg))
    .join("/");
  const forceWebm = opts && opts.format === "webm";
  const autoWebm = Boolean(
    opts &&
      opts.isVideo &&
      relPath.toLowerCase().endsWith(".mp4") &&
      !browserSupportsH264Mp4()
  );
  const formatSuffix = forceWebm || autoWebm ? "&format=webm" : "";
  return `/media/${encoded}?v=${appState.cacheBust}${formatSuffix}`;
}

function getLatestTake(ticket) {
  const takes = ticket.takes || [];
  return takes.length > 0 ? takes[takes.length - 1] : null;
}

function getPreviousTake(ticket) {
  const takes = ticket.takes || [];
  return takes.length > 1 ? takes[takes.length - 2] : null;
}

function getVisualMediaRef(takeObj) {
  if (!takeObj || !takeObj.media) {
    return null;
  }
  if (takeObj.media.video) {
    return { relPath: takeObj.media.video, isVideo: true };
  }
  if (takeObj.media.gif) {
    return { relPath: takeObj.media.gif, isVideo: false };
  }
  if (takeObj.media.strip) {
    return { relPath: takeObj.media.strip, isVideo: false };
  }
  return null;
}

function getAvailableMediaOptions(ticket) {
  const latest = getLatestTake(ticket);
  const prev = getPreviousTake(ticket);
  const pending = appState.pendingReviews[ticket.id];
  const options = [];
  if (latest && latest.media) {
    if (Array.isArray(latest.media.variants) && latest.media.variants.length > 0) {
      options.push({
        key: "variants",
        label: `Variants (${latest.media.variants.length})`,
        isVariants: true,
        variants: latest.media.variants,
      });
    }
    if (latest.media.video) {
      options.push({
        key: "video",
        label: "Video (MP4)",
        url: mediaUrl(latest.media.video, { isVideo: true }),
        relPath: latest.media.video,
        isVideo: true,
      });
    }
    if (latest.media.gif) {
      options.push({ key: "gif", label: "Loop GIF", url: mediaUrl(latest.media.gif) });
    }
    if (latest.media.slomo_video) {
      options.push({
        key: "slomo_video",
        label: "Slow-Mo MP4",
        url: mediaUrl(latest.media.slomo_video, { isVideo: true }),
        relPath: latest.media.slomo_video,
        isVideo: true,
      });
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
    if (latest.media.wistar_map) {
      options.push({ key: "wistar_map", label: "Wistar Map", url: mediaUrl(latest.media.wistar_map) });
    }
  }
  if (prev && latest) {
    const prevRef = getVisualMediaRef(prev);
    const latestRef = getVisualMediaRef(latest);
    if (prevRef && latestRef) {
      options.push({
        key: "compare_prev",
        label: `Compare T${prev.take} vs T${latest.take}`,
        isCompare: true,
        prevTake: prev,
        prevRef,
        latestTake: latest,
        latestRef,
      });
    }
  }
  if (prev && prev.media && (prev.media.gif || prev.media.strip)) {
    const prevRel = prev.media.gif || prev.media.strip;
    options.push({
      key: "prev_take",
      label: `Prev (Take ${prev.take})`,
      url: mediaUrl(prevRel),
    });
  }
  const ev = ticket.wistar_evidence && typeof ticket.wistar_evidence === "object" ? ticket.wistar_evidence : null;
  if (ev) {
    if (ev.video) {
      options.push({ key: "ev_video", label: "Evidence Video", url: mediaUrl(ev.video, { isVideo: true }), relPath: ev.video, isVideo: true });
    }
    if (ev.gif) {
      options.push({ key: "ev_gif", label: "Evidence Repro", url: mediaUrl(ev.gif) });
    }
    if (ev.map) {
      options.push({ key: "ev_map", label: "Evidence Map", url: mediaUrl(ev.map) });
    }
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
  if (options.some((opt) => opt.key === "variants")) {
    return "variants";
  }
  if (options.some((opt) => opt.key === "video")) {
    return "video";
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
      verdictManual: false,
      note: "",
      redlineDataUrl: "",
      sourceMedia: "",
      pickedVariant: "",
      checklist: {},
    };
  }
  return appState.pendingReviews[ticketId];
}

function hasChecklistPendingChange(checklist) {
  if (!checklist || typeof checklist !== "object") {
    return false;
  }
  return Object.values(checklist).some(
    (item) => item && (Boolean(item.status) || Boolean(String(item.note || "").trim()))
  );
}

function hasAnyPendingChange(entry) {
  if (!entry) {
    return false;
  }
  return Boolean(
    entry.verdict ||
      entry.note.trim() ||
      entry.redlineDataUrl ||
      entry.pickedVariant ||
      hasChecklistPendingChange(entry.checklist)
  );
}

function pruneEmptyPending(ticketId) {
  const entry = appState.pendingReviews[ticketId];
  if (!entry) {
    return;
  }
  if (entry.checklist && typeof entry.checklist === "object") {
    const ticket = getTicketById(ticketId);
    const saved = getSavedChecklistMap(ticket);
    Object.keys(entry.checklist).forEach((key) => {
      const item = entry.checklist[key];
      const savedItem = saved[key];
      const hasSaved = Boolean(savedItem && (savedItem.status || String(savedItem.note || "").trim()));
      if (!item || (!item.status && !String(item.note || "").trim() && !hasSaved)) {
        delete entry.checklist[key];
      }
    });
  }
  if (!hasAnyPendingChange(entry)) {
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

function isTicketSplit(ticket) {
  if (!ticket) {
    return false;
  }
  if (String(ticket.killed_reason || "").toLowerCase() === "split") {
    return true;
  }
  if (Array.isArray(ticket.split_into) && ticket.split_into.length > 0) {
    return true;
  }
  const latestTake = getLatestTake(ticket);
  const savedReview = latestTake ? latestTake.review : ticket.review;
  return Boolean(savedReview && String(savedReview.verdict || "").toLowerCase() === "split");
}

function renderSplitBadge(ticket) {
  if (ticket && Array.isArray(ticket.split_into) && ticket.split_into.length > 0) {
    return `<span class="dept-pill split-pill" title="Split into ${escapeHtml(ticket.split_into.join(", "))}">Split &rarr; ${escapeHtml(ticket.split_into.join(", "))}</span>`;
  }
  if (isTicketSplit(ticket)) {
    return `<span class="dept-pill split-pill" title="Marked for split into smaller issues">Split (pending)</span>`;
  }
  if (ticket && ticket.split_from) {
    return `<span class="dept-pill split-pill" title="Split from ${escapeHtml(ticket.split_from)}">From ${escapeHtml(ticket.split_from)}</span>`;
  }
  return "";
}

function renderCommitBadge(ticket) {
  if (!ticket) {
    return "";
  }
  if (ticket.reverted) {
    const revTitle = ticket.revert_commit ? `Reverted by ${ticket.revert_commit}` : "Ticket commit reverted";
    return `<span class="status-pill status-killed" title="${escapeHtml(revTitle)}">Reverted</span>`;
  }
  if (ticket.landed_commit) {
    const shortSha = String(ticket.landed_commit).slice(0, 7);
    const title = ticket.landed_commit_subject || ticket.landed_commit;
    const bundledCls = ticket.landed_commit_bundled ? " is-bundled" : "";
    const bundledSuffix = ticket.landed_commit_bundled ? " (bundled)" : "";
    return `<span class="mono-pill commit-pill${bundledCls}" title="${escapeHtml(title)}">${escapeHtml(shortSha)}${bundledSuffix}</span>`;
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

function isDeptSelected(deptKey) {
  return appState.selectedDepts === null || appState.selectedDepts.has(deptKey);
}

function areAllDeptsSelected(deptsMap) {
  if (appState.selectedDepts === null) {
    return true;
  }
  const keys = Object.keys(deptsMap || getDepartmentsMap());
  return keys.length > 0 && keys.every((k) => appState.selectedDepts.has(k));
}

function renderViewModeToggle() {
  const container = document.getElementById("view-mode-toggle");
  if (!container) {
    return;
  }
  container.querySelectorAll("[data-view-mode]").forEach((btn) => {
    const active = btn.dataset.viewMode === appState.viewMode;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-pressed", String(active));
  });
}

function getTicketFeatureTag(ticket) {
  if (!ticket) {
    return "";
  }
  return String(ticket.feature || ticket.milestone || ticket.epic || "").trim();
}

function getSeriesPrefix(ticketId) {
  const m = String(ticketId || "").trim().toUpperCase().match(/^([A-Z]+-[A-Z]+)\d+$/);
  return m ? m[1] : "";
}

function truncateLabel(text, maxLen) {
  const clean = String(text || "").trim();
  return clean.length > maxLen ? `${clean.slice(0, maxLen - 1)}…` : clean;
}

function renderFeatureFilter() {
  const select = document.getElementById("feature-filter");
  if (!select) {
    return;
  }
  const tickets = getAllTickets().filter((t) => t.status !== "killed");
  const childrenByParent = new Map();
  tickets.forEach((t) => {
    const pid = String(t.parent_id || "").trim().toUpperCase();
    if (pid) {
      if (!childrenByParent.has(pid)) {
        childrenByParent.set(pid, []);
      }
      childrenByParent.get(pid).push(t);
    }
  });

  const parents = tickets.filter((t) => {
    const tid = String(t.id || "").toUpperCase();
    return (
      childrenByParent.has(tid) ||
      /^MS-/i.test(tid) ||
      /^milestone\b/i.test(String(t.title || "").trim())
    );
  });

  const activeParents = parents.filter((p) => {
    const kids = childrenByParent.get(String(p.id || "").toUpperCase()) || [];
    return (
      (p.status !== "approved" && p.status !== "killed") ||
      kids.some((c) => c.status !== "approved" && c.status !== "killed")
    );
  });

  const featureMap = new Map();
  tickets.forEach((t) => {
    const tag = getTicketFeatureTag(t);
    if (!tag) {
      return;
    }
    const key = tag.toLowerCase();
    if (!featureMap.has(key)) {
      featureMap.set(key, { label: tag, count: 0 });
    }
    featureMap.get(key).count += 1;
  });

  const seriesMap = new Map();
  parents.forEach((p) => {
    const prefix = getSeriesPrefix(p.id);
    if (!prefix) {
      return;
    }
    if (!seriesMap.has(prefix)) {
      seriesMap.set(prefix, []);
    }
    seriesMap.get(prefix).push(p);
  });

  const validValues = new Set(["all"]);
  const parts = [`<option value="all">All Milestones</option>`];

  if (activeParents.length > 0) {
    validValues.add("__active_milestones__");
    parts.push(
      `<option value="__active_milestones__">Active (${activeParents.length})</option>`
    );
  }

  const featureEntries = Array.from(featureMap.entries()).sort((a, b) =>
    a[1].label.localeCompare(b[1].label)
  );
  if (featureEntries.length > 0) {
    const opts = featureEntries.map(([key, info]) => {
      const val = `feature:${key}`;
      validValues.add(val);
      return `<option value="${escapeHtml(val)}">${escapeHtml(truncateLabel(info.label, 38))} (${info.count})</option>`;
    });
    parts.push(`<optgroup label="Features">${opts.join("")}</optgroup>`);
  }

  const seriesEntries = Array.from(seriesMap.entries())
    .filter(([, list]) => list.length >= 2)
    .sort((a, b) => a[0].localeCompare(b[0]));
  if (seriesEntries.length > 0) {
    const opts = seriesEntries.map(([prefix, list]) => {
      const sorted = [...list].sort((a, b) => String(a.id).localeCompare(String(b.id)));
      const totalItems = sorted.reduce(
        (sum, p) => sum + 1 + (childrenByParent.get(String(p.id).toUpperCase()) || []).length,
        0
      );
      const rangeLabel = `${sorted[0].id}–${sorted[sorted.length - 1].id}`;
      const val = `series:${prefix}`;
      validValues.add(val);
      return `<option value="${escapeHtml(val)}">${escapeHtml(prefix)} Series (${escapeHtml(rangeLabel)} · ${totalItems})</option>`;
    });
    parts.push(`<optgroup label="Milestone Series">${opts.join("")}</optgroup>`);
  }

  if (parents.length > 0) {
    const sortedParents = [...parents].sort((a, b) => {
      const aOpen = a.status !== "approved" && a.status !== "killed" ? 0 : 1;
      const bOpen = b.status !== "approved" && b.status !== "killed" ? 0 : 1;
      if (aOpen !== bOpen) {
        return aOpen - bOpen;
      }
      return String(a.id || "").localeCompare(String(b.id || ""));
    });
    const opts = sortedParents.map((p) => {
      const tid = String(p.id || "").toUpperCase();
      const count = 1 + (childrenByParent.get(tid) || []).length;
      const val = `parent:${tid}`;
      validValues.add(val);
      return `<option value="${escapeHtml(val)}">${escapeHtml(p.id)}: ${escapeHtml(truncateLabel(p.title, 34))} (${count})</option>`;
    });
    parts.push(`<optgroup label="Milestones">${opts.join("")}</optgroup>`);
  }

  validValues.add("__ungrouped__");
  parts.push(`<option value="__ungrouped__">Standalone</option>`);

  if (!validValues.has(appState.featureFilter)) {
    appState.featureFilter = "all";
  }
  select.innerHTML = parts.join("");
  select.value = appState.featureFilter;
  select.classList.toggle("is-active", appState.featureFilter !== "all");
}

function ticketMatchesFeatureFilter(ticket, children) {
  const sel = appState.featureFilter || "all";
  if (sel === "all") {
    return true;
  }
  const tid = String(ticket.id || "").toUpperCase();
  const pid = String(ticket.parent_id || "").toUpperCase();
  const kids = children || [];

  if (sel === "__active_milestones__") {
    const isMilestone =
      kids.length > 0 || /^MS-/i.test(tid) || /^milestone\b/i.test(String(ticket.title || "").trim());
    if (!isMilestone) {
      return false;
    }
    return (
      (ticket.status !== "approved" && ticket.status !== "killed") ||
      kids.some((c) => c.status !== "approved" && c.status !== "killed")
    );
  }
  if (sel === "__ungrouped__") {
    return (
      kids.length === 0 &&
      !pid &&
      !getTicketFeatureTag(ticket) &&
      !/^MS-/i.test(tid) &&
      !/^milestone\b/i.test(String(ticket.title || "").trim())
    );
  }
  if (sel.startsWith("feature:")) {
    const target = sel.slice("feature:".length);
    return (
      getTicketFeatureTag(ticket).toLowerCase() === target ||
      kids.some((c) => getTicketFeatureTag(c).toLowerCase() === target)
    );
  }
  if (sel.startsWith("series:")) {
    const prefix = sel.slice("series:".length);
    return getSeriesPrefix(tid) === prefix || getSeriesPrefix(pid) === prefix;
  }
  if (sel.startsWith("parent:")) {
    const target = sel.slice("parent:".length);
    return tid === target || pid === target;
  }
  return true;
}

function shortDeptLabel(info, fallbackKey) {
  if (info && info.short_label) {
    return String(info.short_label).trim();
  }
  const full = String((info && info.label) || fallbackKey || "").trim();
  if (/^codebase$/i.test(full)) {
    return "Code";
  }
  const primary = full.split(/\s*(?:&|,|\/|\+)\s*/)[0].trim();
  return primary || full;
}

function renderFilters() {
  renderViewModeToggle();
  renderFeatureFilter();
  const deptContainer = document.getElementById("dept-filters");
  const statusContainer = document.getElementById("status-filters");
  const depts = getDepartmentsMap();

  const allDeptsOn = areAllDeptsSelected(depts);
  const deptButtons = [
    `<button type="button" class="filter-pill ${allDeptsOn ? "active" : ""}" data-dept="all" aria-pressed="${allDeptsOn}" title="${allDeptsOn ? "Turn off all departments" : "Turn on all departments"}"><span class="toggle-dot" aria-hidden="true"></span><span>All</span></button>`,
    `<span class="filter-divider" aria-hidden="true"></span>`,
  ];
  Object.entries(depts).forEach(([key, info]) => {
    const isActive = isDeptSelected(key);
    const dotStyle = info.color ? ` style="background: ${escapeHtml(info.color)};"` : "";
    const shortText = shortDeptLabel(info, key);
    const fullText = String((info && info.label) || key);
    deptButtons.push(
      `<button type="button" class="filter-pill ${isActive ? "active" : ""}" data-dept="${escapeHtml(key)}" aria-pressed="${isActive}" title="${escapeHtml(fullText)}"><span class="toggle-dot" aria-hidden="true"${dotStyle}></span><span>${escapeHtml(shortText)}</span></button>`
    );
  });
  deptContainer.innerHTML = deptButtons.join("");

  const statusOrder = ["in_review", "all", "revise", "approved", "queued", "cooking", "killed"];
  const counts = appState.serverState ? appState.serverState.counts : {};
  const directorInReview = getAllTickets().filter(
    (t) => isDirectorReviewable(t) && !hasActiveChildren(t.id)
  ).length;
  statusContainer.innerHTML = statusOrder
    .map((key) => {
      const isActive = appState.statusFilter === key;
      const suffix =
        key === "all"
          ? counts.total ?? 0
          : key === "in_review"
            ? directorInReview
            : counts[key] ?? 0;
      const zeroCls = suffix === 0 ? "is-zero" : "";
      return `<button type="button" class="filter-pill ${isActive ? "active" : ""} ${zeroCls}" data-status="${key}" aria-pressed="${isActive}"><span class="toggle-dot" aria-hidden="true"></span><span>${escapeHtml(STATUS_LABELS[key])}</span><span class="filter-count">${suffix}</span></button>`;
    })
    .join("");
}

function renderChecksRow(latestTake) {
  if (!latestTake || !latestTake.checks) {
    return "";
  }
  const pills = Object.entries(latestTake.checks).map(([key, val]) => {
    const cls = val === "pass" ? "pass" : val === "fail" ? "fail" : val === "warn" ? "warn" : "";
    return `<span class="check-badge ${cls}">${escapeHtml(key)}: ${escapeHtml(val)}</span>`;
  });
  return `<div class="checks-row">${pills.join("")}</div>`;
}

function renderWistarReport(latestTake) {
  const rep = latestTake && latestTake.wistar_report;
  if (!rep || typeof rep !== "object" || !rep.summary) {
    return "";
  }
  const findings = Array.isArray(rep.findings) ? rep.findings : [];
  const items = findings.slice(0, 4).map((f) => {
    const sev = f.severity === "hard_fail" ? "is-fail" : "is-warn";
    const label = f.severity === "hard_fail" ? "FAIL" : "WARN";
    const pos = Array.isArray(f.pos) && f.pos.length >= 3 ? `(${f.pos[0]}, ${f.pos[1]}, ${f.pos[2]})` : "";
    return `<li class="${sev}"><strong>${label}</strong> ${escapeHtml(f.kind || "")} ${escapeHtml(pos)}: ${escapeHtml(f.detail || "")}</li>`;
  });
  const listHtml = items.length > 0 ? `<ul class="wistar-findings">${items.join("")}</ul>` : "";
  return `<div class="wistar-report"><div class="wistar-report-head"><span class="wistar-report-tag">Mazerunner · Wistar</span><span class="wistar-report-summary">${escapeHtml(rep.summary)}</span></div>${listHtml}</div>`;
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

function getSavedChecklistMap(ticket) {
  if (!ticket) {
    return {};
  }
  const latestTake = getLatestTake(ticket);
  const savedReview = latestTake ? latestTake.review : ticket.review;
  const raw = savedReview && savedReview.checklist;
  return raw && typeof raw === "object" ? raw : {};
}

function getPlaytestChecklistItems(ticket) {
  const lines = String((ticket && ticket.brief) || "")
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
  const items = [];
  lines.forEach((line) => {
    const checkMatch = line.match(/^- \[( |x|X)\]\s*(.*)$/);
    if (checkMatch) {
      items.push({
        idx: items.length,
        text: checkMatch[2],
        defaultChecked: checkMatch[1].toLowerCase() === "x",
      });
    }
  });
  return items;
}

function hasPlaytestChecklist(ticket) {
  return getPlaytestChecklistItems(ticket).length > 0;
}

function getEffectiveChecklistState(ticket, idx) {
  const key = String(idx);
  const pending = ticket ? appState.pendingReviews[ticket.id] : null;
  if (pending && pending.checklist && Object.prototype.hasOwnProperty.call(pending.checklist, key)) {
    const pItem = pending.checklist[key] || {};
    return {
      status: String(pItem.status || ""),
      note: String(pItem.note || ""),
    };
  }
  const saved = getSavedChecklistMap(ticket);
  if (Object.prototype.hasOwnProperty.call(saved, key)) {
    const sItem = saved[key] || {};
    return {
      status: String(sItem.status || ""),
      note: String(sItem.note || ""),
    };
  }
  return { status: "", note: "" };
}

function getEffectiveChecklistMap(ticket) {
  const items = getPlaytestChecklistItems(ticket);
  const result = {};
  items.forEach((item) => {
    const state = getEffectiveChecklistState(ticket, item.idx);
    if (state.status || state.note.trim()) {
      result[String(item.idx)] = { status: state.status, note: state.note.trim() };
    }
  });
  return result;
}

function deriveChecklistVerdict(ticket) {
  const items = getPlaytestChecklistItems(ticket);
  if (items.length === 0) {
    return "";
  }
  let allPass = true;
  for (let i = 0; i < items.length; i += 1) {
    const st = getEffectiveChecklistState(ticket, items[i].idx).status;
    if (st === "fail") {
      return "revise";
    }
    if (st !== "pass") {
      allPass = false;
    }
  }
  return allPass ? "approve" : "";
}

function composeChecklistNote(ticket, entry) {
  const items = getPlaytestChecklistItems(ticket);
  const parts = [];
  items.forEach((item) => {
    const state = getEffectiveChecklistState(ticket, item.idx);
    if (state.status !== "fail") {
      return;
    }
    const cleanText = String(item.text || "").replace(/`/g, "").trim();
    const snippet = cleanText.length > 72 ? `${cleanText.slice(0, 69)}...` : cleanText;
    const itemNote = String(state.note || "").trim();
    parts.push(itemNote ? `[X] ${snippet}: ${itemNote}` : `[X] ${snippet}`);
  });
  const generalNote = String((entry && entry.note) || "").trim();
  if (generalNote) {
    parts.push(generalNote);
  }
  return parts.join(" | ");
}

function renderPlaytestViewport(ticket) {
  const lines = String(ticket.brief || "")
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
  let itemIdx = 0;
  const blocks = lines.map((line) => {
    if (line.startsWith("#")) {
      return `<div class="playtest-heading">${formatInlineMd(line.replace(/^#+\s*/, ""))}</div>`;
    }
    const checkMatch = line.match(/^- \[( |x|X)\]\s*(.*)$/);
    if (checkMatch) {
      const idx = itemIdx;
      itemIdx += 1;
      const state = getEffectiveChecklistState(ticket, idx);
      const isPass = state.status === "pass";
      const isFail = state.status === "fail";
      const stateCls = isPass ? " is-pass" : isFail ? " is-fail" : "";
      const noteRow = isFail
        ? `<input
            type="text"
            class="playtest-note-input"
            data-action="qa-item-note"
            data-ticket="${escapeHtml(ticket.id)}"
            data-idx="${idx}"
            value="${escapeHtml(state.note)}"
            placeholder="What needs revision on this item?"
          >`
        : "";
      return `
        <div class="playtest-item${stateCls}">
          <div class="playtest-item-actions">
            <button type="button" class="qa-toggle-btn qa-pass${isPass ? " active" : ""}" data-action="qa-check" data-ticket="${escapeHtml(ticket.id)}" data-idx="${idx}" data-state="pass" title="Worked as intended" aria-label="Worked as intended" aria-pressed="${isPass}">&#10003;</button>
            <button type="button" class="qa-toggle-btn qa-fail${isFail ? " active" : ""}" data-action="qa-check" data-ticket="${escapeHtml(ticket.id)}" data-idx="${idx}" data-state="fail" title="Needs revision" aria-label="Needs revision" aria-pressed="${isFail}">&#10005;</button>
          </div>
          <div class="playtest-item-content">
            <div class="playtest-item-text">${formatInlineMd(checkMatch[2])}</div>
            ${noteRow}
          </div>
        </div>
      `;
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
  const target = String(ticketId || "").toUpperCase();
  if (!target) {
    return false;
  }
  return getAllTickets().some(
    (t) => String(t.parent_id || "").toUpperCase() === target && t.status !== "killed"
  );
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
    appState.viewMode === "list" &&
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
    { key: "approve", label: "Approve", title: "Approve this take" },
    { key: "revise", label: "Revise", title: "Send back for revision" },
    { key: "split", label: "Split", title: "Intelligently split into smaller issues" },
    { key: "kill", label: "Kill", title: "Discard this issue" },
  ]
    .map((item) => {
      const active = activeVerdict === item.key ? "active" : "";
      return `<button type="button" class="verdict-btn ${active}" data-action="verdict" data-ticket="${escapeHtml(ticket.id)}" data-verdict="${item.key}" title="${escapeHtml(item.title)}">${item.label}</button>`;
    })
    .join("");
  const subNotePlaceholder =
    activeVerdict === "split"
      ? `Optional split guidance for ${ticket.id} (or leave blank for AI auto-split)...`
      : `Feedback or bug note for ${ticket.id}...`;
  const useChecklistNotes = hasPlaytestChecklist(ticket);
  const showBottomNote = !useChecklistNotes || activeVerdict === "split" || Boolean(activeNote);
  return `
    <div class="milestone-subcard ${hasAnyPendingChange(pending) ? "has-pending" : ""} ${ticket.status === "approved" ? "is-approved" : ""}" data-ticket-card="${escapeHtml(ticket.id)}">
      <div class="milestone-subhead">
        <div class="shot-meta-row">
          <div class="shot-badges">
            <span class="mono-pill">${escapeHtml(ticket.id)}</span>
            <span class="status-pill status-${escapeHtml(ticket.status)}">${escapeHtml(STATUS_LABELS[ticket.status] || ticket.status)}</span>
            ${renderImplementationBadge(ticket)}
            ${renderSplitBadge(ticket)}
            ${renderCommitBadge(ticket)}
            ${ghBadgeHtml}
          </div>
        </div>
        <h3 class="milestone-subtitle">${escapeHtml(ticket.title)}</h3>
      </div>
      <div class="milestone-subbody">${renderPlaytestViewport(ticket)}</div>
      <div class="review-controls">
        ${savedBannerHtml}
        <div class="verdict-row">${verdictBtns}</div>
        ${
          showBottomNote
            ? `<div class="note-row">
          <input
            type="text"
            class="note-input"
            data-action="note-input"
            data-ticket="${escapeHtml(ticket.id)}"
            value="${escapeHtml(activeNote)}"
            placeholder="${escapeHtml(subNotePlaceholder)}"
          >
        </div>`
            : ""
        }
      </div>
    </div>
  `;
}

function renderMilestoneQaGroup(parent, children) {
  const depts = getDepartmentsMap();
  const deptInfo = depts[parent.department] || { label: parent.department, color: "#f5b841" };
  const isFocused = appState.focusedTicketId === parent.id;
  const isRolledUp = isCardRolledUp(parent);
  const isRollupUnrolled = appState.viewMode === "list" && !isFocused && !isRolledUp;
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
              <div class="shot-badges">
                <span class="mono-pill">${escapeHtml(parent.id)}</span>
                <span class="dept-pill" style="border-color: ${escapeHtml(deptInfo.color)}">${escapeHtml(deptInfo.label)}</span>
                <span class="dept-pill milestone-pill">Milestone QA (${approvedCount}/${total} Approved)</span>
                <span class="status-pill status-${escapeHtml(parent.status)}">${escapeHtml(STATUS_LABELS[parent.status] || parent.status)}</span>
                ${renderSplitBadge(parent)}
                ${ghBadgeHtml}
              </div>
              <h2 class="rollup-title">${escapeHtml(parent.title)}</h2>
            </div>
            <div class="shot-meta-right">
              <button type="button" class="btn btn-ghost btn-icon" data-action="toggle-rollup" data-ticket="${escapeHtml(parent.id)}" title="Expand issue" aria-label="Expand issue">${ICON_CARET_DOWN}</button>
            </div>
          </div>
        </div>
      </article>
    `;
  }
  const visibleChildren = children.filter((c) => {
    if (appState.statusFilter === "all") {
      return true;
    }
    if (appState.statusFilter === "in_review") {
      return isDirectorReviewable(c);
    }
    return c.status === appState.statusFilter;
  });
  const shownChildren = visibleChildren.length > 0 ? visibleChildren : children;
  const isSubsCollapsed = !isFocused && !isRollupUnrolled && appState.collapsedParents.has(parent.id);
  const hasPendingChild = children.some((c) => hasAnyPendingChange(appState.pendingReviews[c.id]));
  const subCardsHtml = isSubsCollapsed
    ? ""
    : shownChildren.map((sub) => renderSubTicketCard(sub)).join("");
  const subToggleBtnHtml = isFocused
    ? ""
    : isRollupUnrolled
      ? `<button type="button" class="btn btn-ghost btn-icon" data-action="toggle-rollup" data-ticket="${escapeHtml(parent.id)}" title="Roll up issue" aria-label="Roll up issue">${ICON_CARET_UP}</button>`
      : `<button type="button" class="btn btn-ghost btn-icon" data-action="toggle-parent-subs" data-ticket="${escapeHtml(parent.id)}" title="${isSubsCollapsed ? `Show ${shownChildren.length} sub-issues` : `Roll up ${shownChildren.length} sub-issues`}" aria-label="${isSubsCollapsed ? `Show ${shownChildren.length} sub-issues` : `Roll up ${shownChildren.length} sub-issues`}">${isSubsCollapsed ? ICON_CARET_DOWN : ICON_CARET_UP}</button>`;
  return `
    <article class="shot-card milestone-qa-group ${isFocused ? "is-focused" : ""} ${isSubsCollapsed ? "subs-collapsed" : ""} ${isSubsCollapsed && hasPendingChild ? "has-pending" : ""}" data-ticket-card="${escapeHtml(parent.id)}">
      <div class="shot-header milestone-qa-header">
        <div class="shot-meta-row">
          <div class="shot-badges">
            <span class="mono-pill">${escapeHtml(parent.id)}</span>
            <span class="dept-pill" style="border-color: ${escapeHtml(deptInfo.color)}">${escapeHtml(deptInfo.label)}</span>
            <span class="dept-pill milestone-pill">Milestone QA (${approvedCount}/${total} Approved)</span>
            <span class="status-pill status-${escapeHtml(parent.status)}">${escapeHtml(STATUS_LABELS[parent.status] || parent.status)}</span>
            ${renderSplitBadge(parent)}
            ${ghBadgeHtml}
          </div>
          <div class="shot-meta-right">
            ${subToggleBtnHtml}
            <button type="button" class="btn btn-ghost btn-icon" data-action="toggle-focus" data-ticket="${escapeHtml(parent.id)}" title="${isFocused ? "Exit full screen" : "Full screen"}" aria-label="${isFocused ? "Exit full screen" : "Full screen"}">
              ${isFocused ? ICON_EXIT_FULLSCREEN : ICON_FULLSCREEN}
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
      ${isSubsCollapsed ? "" : `<div class="milestone-subgrid">${subCardsHtml}</div>`}
    </article>
  `;
}

function renderVideoFrameBar(ticketId, relPath) {
  return `
    <div class="video-frame-bar" data-video-bar="${escapeHtml(relPath)}">
      <div class="video-frame-group">
        <button type="button" class="btn btn-ghost btn-sm" data-action="video-step" data-ticket="${escapeHtml(ticketId)}" data-step="-0.0334" title="Step back 1 frame">-1f</button>
        <button type="button" class="btn btn-ghost btn-sm" data-action="video-toggle" data-ticket="${escapeHtml(ticketId)}">Play/Pause</button>
        <button type="button" class="btn btn-ghost btn-sm" data-action="video-step" data-ticket="${escapeHtml(ticketId)}" data-step="0.0334" title="Step forward 1 frame">+1f</button>
      </div>
      <div class="video-frame-group">
        <button type="button" class="btn btn-ghost btn-sm" data-action="video-speed" data-ticket="${escapeHtml(ticketId)}" data-rate="0.25">0.25x</button>
        <button type="button" class="btn btn-ghost btn-sm" data-action="video-speed" data-ticket="${escapeHtml(ticketId)}" data-rate="0.5">0.5x</button>
        <button type="button" class="btn btn-ghost btn-sm" data-action="video-speed" data-ticket="${escapeHtml(ticketId)}" data-rate="1">1x</button>
        <button type="button" class="btn btn-redline-outline btn-sm" data-action="redline-video-frame" data-ticket="${escapeHtml(ticketId)}" data-rel="${escapeHtml(relPath)}">Redline Frame</button>
      </div>
    </div>
  `;
}

function renderVariantGrid(ticket, variants, pending, savedReview) {
  const pickedKey = (pending && pending.pickedVariant) || (savedReview && savedReview.picked_variant) || "";
  const cards = variants.map((v) => {
    const key = String(v.key || "");
    const label = String(v.label || `Variant ${key}`);
    const note = String(v.note || "");
    const rel = String(v.rel_path || "");
    const kind = String(v.kind || "").toLowerCase();
    const isPicked = pickedKey && pickedKey === key;
    const lower = rel.toLowerCase();
    const isVideo = kind === "video" || lower.endsWith(".mp4") || lower.endsWith(".webm");
    const isAudio = kind === "audio" || lower.endsWith(".wav") || lower.endsWith(".ogg") || lower.endsWith(".mp3");
    let mediaHtml = `<div class="media-empty">${escapeHtml(label)}</div>`;
    if (rel) {
      const src = mediaUrl(rel, { isVideo });
      if (isVideo) {
        mediaHtml = `<video class="shot-video" controls muted playsinline preload="metadata" data-video-rel="${escapeHtml(rel)}" data-ticket-id="${escapeHtml(ticket.id)}" src="${escapeHtml(src)}"></video>`;
      } else if (isAudio) {
        mediaHtml = `<audio class="audio-player" controls preload="metadata" src="${escapeHtml(src)}"></audio>`;
      } else {
        mediaHtml = `<img src="${escapeHtml(src)}" alt="${escapeHtml(label)}" loading="lazy" decoding="async">`;
      }
    }
    return `
      <div class="variant-card ${isPicked ? "is-picked" : ""}">
        <div class="variant-head">
          <span>${escapeHtml(key)}: ${escapeHtml(label)}</span>
          ${isPicked ? '<span class="picked-variant-pill">Picked</span>' : ""}
        </div>
        <div class="variant-media">${mediaHtml}</div>
        ${note ? `<p class="variant-note">${escapeHtml(note)}</p>` : ""}
        <div class="variant-actions">
          <button type="button" class="btn btn-sm ${isPicked ? "btn-primary" : "btn-ghost"}" data-action="pick-variant" data-ticket="${escapeHtml(ticket.id)}" data-variant="${escapeHtml(key)}">${isPicked ? `Picked ${escapeHtml(key)}` : `Pick ${escapeHtml(key)}`}</button>
          <button type="button" class="btn btn-sm btn-ghost" data-action="pick-variant-revise" data-ticket="${escapeHtml(ticket.id)}" data-variant="${escapeHtml(key)}">Pick + Revise</button>
        </div>
      </div>
    `;
  });
  return `<div class="variant-grid">${cards.join("")}</div>`;
}

function renderComparePane(title, refObj, ticketId = "") {
  let bodyHtml = `<div class="media-empty">Missing media</div>`;
  if (refObj && refObj.relPath) {
    const src = mediaUrl(refObj.relPath, { isVideo: Boolean(refObj.isVideo) });
    bodyHtml = refObj.isVideo
      ? `<video class="shot-video" controls loop muted playsinline preload="auto" data-video-rel="${escapeHtml(refObj.relPath)}" data-ticket-id="${escapeHtml(ticketId)}" src="${escapeHtml(src)}"></video>`
      : `<img src="${escapeHtml(src)}" alt="${escapeHtml(title)}" loading="lazy" decoding="async">`;
  }
  return `
    <div class="compare-pane">
      <span class="compare-label">${escapeHtml(title)}</span>
      ${bodyHtml}
    </div>
  `;
}

function renderCompareViewport(option, ticketId = "") {
  return `<div class="compare-grid">
    ${renderComparePane(`Prev (Take ${option.prevTake.take})`, option.prevRef, ticketId)}
    ${renderComparePane(`Current (Take ${option.latestTake.take})`, option.latestRef, ticketId)}
  </div>`;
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
  const isRollupUnrolled = appState.viewMode === "list" && !isFocused && !isRolledUp;

  if (isRolledUp) {
    return `
      <article class="shot-card is-rolled-up ${hasAnyPendingChange(pending) ? "has-pending" : ""}" data-ticket-card="${escapeHtml(ticket.id)}" data-action="toggle-rollup" data-ticket="${escapeHtml(ticket.id)}">
        <div class="shot-header">
          <div class="rollup-head-main">
            <div class="rollup-left">
              <span class="rollup-chevron" aria-hidden="true">&#9656;</span>
              <div class="shot-badges">
                <span class="mono-pill">${escapeHtml(ticket.id)}</span>
                <span class="dept-pill" style="border-color: ${escapeHtml(deptInfo.color)}">${escapeHtml(deptInfo.label)}</span>
                <span class="take-pill">Take ${ticket.current_take || 0}</span>
                <span class="status-pill status-${escapeHtml(ticket.status)}">${escapeHtml(STATUS_LABELS[ticket.status] || ticket.status)}</span>
                ${renderImplementationBadge(ticket)}
                ${renderSplitBadge(ticket)}
                ${renderCommitBadge(ticket)}
                ${ghBadgeHtml}
              </div>
              <h2 class="rollup-title">${escapeHtml(ticket.title)}</h2>
            </div>
            <div class="shot-meta-right">
              <button type="button" class="btn btn-ghost btn-icon" data-action="toggle-rollup" data-ticket="${escapeHtml(ticket.id)}" title="Expand issue" aria-label="Expand issue">${ICON_CARET_DOWN}</button>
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
  const canRedline = mediaOptions.some(
    (opt) =>
      !opt.isVariants &&
      !opt.isCompare &&
      opt.key !== "redline" &&
      opt.key !== "prev_take"
  );
  const hasWistarEvidence = Boolean(
    ticket.wistar_evidence &&
      typeof ticket.wistar_evidence === "object" &&
      (ticket.wistar_evidence.video || ticket.wistar_evidence.gif || ticket.wistar_evidence.map)
  );
  const evidenceBadgeHtml = hasWistarEvidence
    ? `<span class="wistar-evidence-badge">Wistar Repro</span>`
    : "";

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
  const isUnbounded = Boolean(activeMedia && (activeMedia.isVariants || activeMedia.isCompare || activeMedia.isVideo));
  const viewportClickable = Boolean(activeMedia && !isUnbounded) && !isFocused;
  const hintHtml = isFocused || isUnbounded ? "" : `<span class="expand-pill" title="Full screen">${ICON_FULLSCREEN}</span>`;
  let viewportHtml = playtestMode
    ? renderPlaytestViewport(ticket)
    : `<div class="media-empty">No media rendered yet. Brief: ${escapeHtml(ticket.brief)}</div>`;
  if (activeMedia) {
    if (activeMedia.isVariants) {
      viewportHtml = renderVariantGrid(ticket, activeMedia.variants, pending, savedReview);
    } else if (activeMedia.isCompare) {
      viewportHtml = renderCompareViewport(activeMedia, ticket.id);
    } else if (activeMedia.isVideo) {
      viewportHtml = `<video class="shot-video" controls loop muted playsinline preload="auto" data-video-rel="${escapeHtml(activeMedia.relPath || "")}" data-ticket-id="${escapeHtml(ticket.id)}" src="${escapeHtml(activeMedia.url)}"></video>${renderVideoFrameBar(ticket.id, activeMedia.relPath || "")}`;
    } else {
      viewportHtml = `<img src="${escapeHtml(activeMedia.url)}" alt="${escapeHtml(ticket.id)}" loading="lazy" decoding="async">${hintHtml}`;
    }
  }

  const savedPickedHtml =
    savedReview && savedReview.picked_variant
      ? `<span class="picked-variant-pill">Picked: ${escapeHtml(savedReview.picked_variant)}</span>`
      : "";
  const savedBannerHtml = savedReview
    ? `<div class="saved-review-strip">
         <span>Saved verdict: <strong>${escapeHtml(String(savedReview.verdict || "").toUpperCase())}</strong>${savedPickedHtml}${savedReview.note ? ` — "${escapeHtml(savedReview.note)}"` : ""}</span>
         <button type="button" class="btn btn-ghost btn-sm" data-action="reset-verdict" data-ticket="${escapeHtml(ticket.id)}">Reopen Review</button>
       </div>`
    : "";

  const verdictBtns = [
    { key: "approve", label: "Approve", title: "Approve this take" },
    { key: "revise", label: "Revise", title: "Send back for revision" },
    { key: "split", label: "Split", title: "Intelligently split into smaller issues" },
    { key: "kill", label: "Kill", title: "Discard this issue" },
  ]
    .map((item) => {
      const active = activeVerdict === item.key ? "active" : "";
      return `<button type="button" class="verdict-btn ${active}" data-action="verdict" data-ticket="${escapeHtml(ticket.id)}" data-verdict="${item.key}" title="${escapeHtml(item.title)}">${item.label}</button>`;
    })
    .join("");
  const notePlaceholder =
    activeVerdict === "split"
      ? `Optional split guidance for ${ticket.id} (or leave blank for AI auto-split)...`
      : "Director note (e.g. Wider arc on beat 3, lift arch 1m)...";
  const useChecklistNotes = playtestMode && hasPlaytestChecklist(ticket);
  const showBottomNote = !useChecklistNotes || activeVerdict === "split" || Boolean(activeNote);

  return `
    <article class="shot-card ${hasAnyPendingChange(pending) ? "has-pending" : ""} ${isFocused ? "is-focused" : ""}" data-ticket-card="${escapeHtml(ticket.id)}">
      <div class="shot-header">
        <div class="shot-meta-row">
          <div class="shot-badges">
            <span class="mono-pill">${escapeHtml(ticket.id)}</span>
            <span class="dept-pill" style="border-color: ${escapeHtml(deptInfo.color)}">${escapeHtml(deptInfo.label)}</span>
            <span class="take-pill">Take ${ticket.current_take || 0}</span>
            <span class="status-pill status-${escapeHtml(ticket.status)}">${escapeHtml(STATUS_LABELS[ticket.status] || ticket.status)}</span>
            ${renderImplementationBadge(ticket)}
            ${renderSplitBadge(ticket)}
            ${evidenceBadgeHtml}
            ${renderCommitBadge(ticket)}
            ${ghBadgeHtml}
          </div>
          <div class="shot-meta-right">
            ${isRollupUnrolled ? `<button type="button" class="btn btn-ghost btn-icon" data-action="toggle-rollup" data-ticket="${escapeHtml(ticket.id)}" title="Roll up issue" aria-label="Roll up issue">${ICON_CARET_UP}</button>` : ""}
            <button type="button" class="btn btn-ghost btn-icon" data-action="toggle-focus" data-ticket="${escapeHtml(ticket.id)}" title="${isFocused ? "Exit full screen" : "Full screen"}" aria-label="${isFocused ? "Exit full screen" : "Full screen"}">
              ${isFocused ? ICON_EXIT_FULLSCREEN : ICON_FULLSCREEN}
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
        ${activeMedia || !hasAudioClips ? `<div class="media-viewport ${viewportClickable ? "clickable" : ""} ${playtestMode ? "is-checklist" : ""} ${isUnbounded ? "is-unbounded" : ""}" ${viewportClickable ? `data-action="toggle-focus" data-ticket="${escapeHtml(ticket.id)}"` : ""}>${viewportHtml}</div>` : ""}
        ${audioTrayHtml}
      </div>

      ${renderChecksRow(latestTake)}
      ${renderWistarReport(latestTake)}

      <div class="review-controls">
        ${savedBannerHtml}
        <div class="verdict-row">${verdictBtns}</div>
        ${
          showBottomNote
            ? `<div class="note-row">
          <input
            type="text"
            class="note-input"
            data-action="note-input"
            data-ticket="${escapeHtml(ticket.id)}"
            value="${escapeHtml(activeNote)}"
            placeholder="${escapeHtml(notePlaceholder)}"
          >
        </div>`
            : ""
        }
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
    if (!ticketMatchesFeatureFilter(ticket, children)) {
      return false;
    }
    if (children.length > 0) {
      const deptMatch =
        isDeptSelected(ticket.department) ||
        children.some((c) => isDeptSelected(c.department));
      if (!deptMatch) {
        return false;
      }
      const statusMatch =
        appState.statusFilter === "all"
          ? true
          : appState.statusFilter === "in_review"
            ? children.some((c) => isDirectorReviewable(c))
            : ticket.status === appState.statusFilter ||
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
    if (!isDeptSelected(ticket.department)) {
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
  const isRollupListMode = appState.viewMode === "list" && !isFocusedMode;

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

function getWaitingRequests() {
  return appState.serverState && Array.isArray(appState.serverState.pending_requests)
    ? appState.serverState.pending_requests
    : [];
}

function getWaitingRevisions(excludeIds = null) {
  const excludeSet = new Set();
  if (excludeIds) {
    for (const rawId of excludeIds) {
      const key = String(rawId || "").trim().toUpperCase();
      if (key) {
        excludeSet.add(key);
      }
    }
  }
  const dailiesRoot =
    appState.serverState && appState.serverState.dailies_root
      ? String(appState.serverState.dailies_root).trim().replace(/\/+$/, "")
      : "";
  const items = [];
  getAllTickets().forEach((t) => {
    if (!t || t.department === "codebase" || hasActiveChildren(t.id)) {
      return;
    }
    const tidUpper = String(t.id || "").trim().toUpperCase();
    if (!tidUpper || excludeSet.has(tidUpper)) {
      return;
    }
    const latest = getLatestTake(t);
    const review = (latest && latest.review) || t.review || null;
    const isRevise = t.status === "revise";
    const splitAlreadyDone = Array.isArray(t.split_into) && t.split_into.length > 0;
    const needsSplit =
      t.status === "killed" &&
      !splitAlreadyDone &&
      (String(t.killed_reason || "").trim().toLowerCase() === "split" ||
        String((review && review.verdict) || "").trim().toLowerCase() === "split");
    if (!isRevise && !needsSplit) {
      return;
    }
    const redlineRel = review && review.redline_png ? String(review.redline_png).trim() : "";
    const redlineAbs =
      redlineRel && dailiesRoot ? `${dailiesRoot}/${redlineRel.replace(/^\/+/, "")}` : "";
    items.push({
      id: t.id,
      title: t.title || "",
      department: t.department || "",
      status: t.status || "",
      needs_split: needsSplit,
      director_note: review && review.note ? String(review.note).trim() : "",
      redline_abs_path: redlineAbs,
      reviewed_at: review && review.reviewed_at ? String(review.reviewed_at).trim() : "",
      _sort_ts:
        (review && review.reviewed_at ? String(review.reviewed_at).trim() : "") ||
        String(t.updated_at || t.created_at || "").trim(),
    });
  });
  items.sort((a, b) => {
    const rankA = a.needs_split ? 0 : 1;
    const rankB = b.needs_split ? 0 : 1;
    if (rankA !== rankB) {
      return rankA - rankB;
    }
    if (a._sort_ts !== b._sort_ts) {
      return a._sort_ts < b._sort_ts ? -1 : 1;
    }
    return String(a.id).localeCompare(String(b.id));
  });
  return items.map(({ _sort_ts, ...rest }) => rest);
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

  const waitingRequests = getWaitingRequests();
  const requestsPill = document.getElementById("dock-requests-pill");
  if (requestsPill) {
    if (waitingRequests.length > 0) {
      requestsPill.className = "dock-batch-pill is-requests";
      requestsPill.textContent = `${waitingRequests.length} request${waitingRequests.length === 1 ? "" : "s"} waiting`;
      requestsPill.title =
        "Will be bundled into your next batch prompt:\n" +
        waitingRequests.map((r) => `${r.id ? r.id + ": " : ""}${r.text}`).join("\n");
    } else {
      requestsPill.className = "dock-batch-pill hidden";
      requestsPill.textContent = "";
      requestsPill.removeAttribute("title");
    }
  }

  const waitingRevisions = getWaitingRevisions();
  const revisionsPill = document.getElementById("dock-revisions-pill");
  if (revisionsPill) {
    if (waitingRevisions.length > 0) {
      revisionsPill.className = "dock-batch-pill is-revisions";
      revisionsPill.textContent = `${waitingRevisions.length} revise waiting`;
      revisionsPill.title =
        "Still open in Revise/Split (will be carried into your next batch prompt; click to filter):\n" +
        waitingRevisions
          .map((r) => `${r.id}: ${r.director_note || r.title}`)
          .join("\n");
    } else {
      revisionsPill.className = "dock-batch-pill hidden";
      revisionsPill.textContent = "";
      revisionsPill.removeAttribute("title");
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
  const reqCount = Array.isArray(batch.included_requests)
    ? batch.included_requests.length
    : Array.isArray(batch.pending_requests)
      ? batch.pending_requests.length
      : 0;
  const reqSuffix = reqCount > 0 ? ` + ${reqCount} request${reqCount === 1 ? "" : "s"}` : "";
  const swarmSuffix = batch.use_swarm ? " (/swarm)" : "";
  const summaryText = (batch.director_summary || []).join("  |  ");
  banner.classList.remove("hidden");
  banner.innerHTML = `
    <div class="batch-banner-text">
      <strong>Batch sent back to kitchen (${batch.decisions.length} decision${batch.decisions.length === 1 ? "" : "s"}${reqSuffix})${swarmSuffix}</strong>
      <code>${escapeHtml(summaryText)}</code>
    </div>
    <div class="footer-actions">
      <button type="button" class="btn btn-primary btn-sm" id="btn-copy-prompt">Copy Producer Prompt</button>
      <button type="button" class="btn btn-ghost btn-sm" id="btn-dismiss-banner">Dismiss</button>
    </div>
  `;
}

function renderGhHeaderAndBanner() {
  const ghCfg = appState.serverState && appState.serverState.queue ? appState.serverState.queue.github : null;
  const badge = document.getElementById("gh-repo-badge");
  if (badge) {
    const repoName = ghCfg && ghCfg.repo ? String(ghCfg.repo).trim() : "";
    const projectName =
      appState.serverState && appState.serverState.project_name
        ? String(appState.serverState.project_name).trim()
        : "";
    const label = repoName || projectName;
    if (label) {
      badge.textContent = label;
      badge.classList.remove("hidden");
    } else {
      badge.classList.add("hidden");
    }
  }

  const gitPill = document.getElementById("git-metrics-pill");
  const gm = appState.serverState && appState.serverState.git_metrics;
  if (gitPill) {
    if (gm && gm.available) {
      const win = gm.since_policy || gm.all_time;
      const bundledSuffix = win.bundled_ticket_commits > 0 ? ` · ${win.bundled_ticket_commits} bundled` : "";
      gitPill.textContent = `Commits: ${win.atomic_ticket_commits} atomic · Reverts: ${win.reverted_atomic_commits} (${win.commit_revert_rate_pct}%)${bundledSuffix}`;
      gitPill.classList.toggle("is-warn", win.bundled_ticket_commits > 0);
      const sinceNote = gm.since_policy
        ? `Since ${gm.atomic_commits_since}: ${gm.since_policy.atomic_ticket_commits} atomic, ${gm.since_policy.bundled_ticket_commits} bundled, ${gm.since_policy.reverted_atomic_commits} reverted (${gm.since_policy.commit_revert_rate_pct}%)`
        : "No atomic_commits_since baseline configured";
      const allNote = gm.all_time
        ? `All history (${gm.all_time.total_commits} commits): ${gm.all_time.atomic_ticket_commits} atomic, ${gm.all_time.bundled_ticket_commits} bundled, ${gm.all_time.reverted_atomic_commits} reverted (${gm.all_time.commit_revert_rate_pct}%)`
        : "";
      gitPill.title = [sinceNote, allNote].filter(Boolean).join(" | ");
      gitPill.classList.remove("hidden");
    } else {
      gitPill.classList.add("hidden");
      gitPill.classList.remove("is-warn");
    }
  }

  const cachePill = document.getElementById("cache-status-pill");
  const pruneBtn = document.getElementById("btn-prune-cache");
  const cache = appState.serverState && appState.serverState.cache;
  if (cachePill && pruneBtn) {
    if (cache && typeof cache.total_mb === "number") {
      cachePill.textContent = `Cache: ${cache.total_mb} MB`;
      cachePill.classList.remove("hidden");
      pruneBtn.classList.toggle("hidden", cache.total_mb <= 0);
    } else {
      cachePill.classList.add("hidden");
      pruneBtn.classList.add("hidden");
    }
  }

  const syncPill = document.getElementById("gh-sync-pill");
  const syncStatus = appState.serverState && appState.serverState.github_sync_status;
  if (syncPill) {
    if (syncStatus && (syncStatus.pending > 0 || syncStatus.active_ticket || (syncStatus.errors && syncStatus.errors.length > 0))) {
      const errCount = Array.isArray(syncStatus.errors) ? syncStatus.errors.length : 0;
      syncPill.classList.toggle("is-warn", errCount > 0);
      syncPill.textContent = syncStatus.active_ticket
        ? `GH syncing ${syncStatus.active_ticket}${syncStatus.pending > 0 ? ` (+${syncStatus.pending})` : ""}`
        : syncStatus.pending > 0
          ? `GH queued: ${syncStatus.pending}`
          : `GH sync warn (${errCount})`;
      syncPill.classList.remove("hidden");
    } else {
      syncPill.classList.add("hidden");
      syncPill.classList.remove("is-warn");
    }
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

async function pruneCacheNow() {
  const pruneBtn = document.getElementById("btn-prune-cache");
  if (pruneBtn) {
    pruneBtn.disabled = true;
    pruneBtn.textContent = "Pruning...";
  }
  try {
    const res = await fetch("/api/prune-cache", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dry_run: false }),
    });
    const payload = await res.json();
    if (!res.ok || !payload.ok) {
      alert(payload.error || "Failed to prune media cache.");
      return;
    }
    if (payload.state) {
      appState.serverState = payload.state;
      appState.stateEtag = payload.state.etag || "";
    }
    appState.cacheBust = Date.now();
    const freed = typeof payload.freed_mb === "number" ? payload.freed_mb : 0;
    const count = typeof payload.deleted_count === "number" ? payload.deleted_count : 0;
    appState.lastGhBanner = {
      isError: false,
      title: `Pruned media cache (${freed} MB freed across ${count} item${count === 1 ? "" : "s"})`,
      detail: "Preserved latest takes, active shots, Wistar evidence, and redline overlays.",
    };
    renderAll();
  } finally {
    if (pruneBtn) {
      pruneBtn.disabled = false;
      pruneBtn.textContent = "Prune";
    }
  }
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
  renderFilters();
  renderRequestBanner();
  renderBatchBanner();
  renderShotsGrid();
  renderDirectorDock();
}

function buildProducerPrompt(batch) {
  const cliPath = getCliCommandPath();
  const commandPrefix = batch && batch.use_swarm ? "/swarm" : "/teamwork";
  const lines = [
    `${commandPrefix} Process the latest Lucas Red-Marker dailies review batch:`,
    `Run \`python ${cliPath} next-work\` and read \`.dailies/red_marker_batch.json\`.`,
  ];
  const decisions = batch.decisions || [];
  const decisionIds = new Set(decisions.map((item) => String(item.id || "").toUpperCase()));
  decisions.forEach((item) => {
    const verdictLabel =
      item.verdict === "split"
        ? "SPLIT — Intelligently decompose into smaller, atomic issues"
        : String(item.verdict).toUpperCase();
    const parts = [`- ${item.id} (${item.department}): ${verdictLabel}`];
    if (item.picked_variant) {
      parts.push(`Picked Variant: ${item.picked_variant}`);
    }
    if (item.note) {
      parts.push(`Note: "${item.note}"`);
    }
    if (item.redline_abs_path) {
      parts.push(`Inspect redline PNG with read_file: ${item.redline_abs_path}`);
    }
    lines.push(parts.join(" | "));
  });
  const pendingRevisions = Array.isArray(batch && batch.pending_revisions)
    ? batch.pending_revisions.filter(
        (item) => item && !decisionIds.has(String(item.id || "").toUpperCase())
      )
    : getWaitingRevisions(decisionIds);
  if (pendingRevisions.length > 0) {
    lines.push("");
    lines.push(
      "Also load and cook still-open REVISE / SPLIT ticket(s) waiting in the backlog (mark each `cooking` via `wave_plan` with `claim=true` or `set_status` before starting):"
    );
    pendingRevisions.forEach((item) => {
      const label = item.needs_split
        ? "SPLIT — Intelligently decompose into smaller, atomic issues"
        : "REVISE";
      const parts = [`- ${item.id} (${item.department}): ${label}`];
      const note = item.director_note || item.note || "";
      if (note) {
        parts.push(`Note: "${note}"`);
      }
      if (item.redline_abs_path) {
        parts.push(`Inspect redline PNG with read_file: ${item.redline_abs_path}`);
      }
      lines.push(parts.join(" | "));
    });
  }
  if (
    decisions.some((item) => item.verdict === "split") ||
    pendingRevisions.some((item) => item.needs_split)
  ) {
    lines.push("");
    lines.push(
      `For each SPLIT ticket: inspect its brief, takes, code/files, and any director note/redline, then decompose it into 2+ focused, independently reviewable tickets via add_ticket with split_from=<ORIGINAL_ID> (or \`python ${cliPath} add-ticket --split-from <ORIGINAL_ID>\`), picking the best department for each. Setting split_from links the sub-tickets and clears the original ticket from next_work.`
    );
  }
  const reqs = Array.isArray(batch && batch.included_requests)
    ? batch.included_requests
    : Array.isArray(batch && batch.pending_requests)
      ? batch.pending_requests
      : getWaitingRequests();
  if (reqs.length > 0) {
    const deptList =
      Object.keys(getDepartmentsMap())
        .filter((k) => k !== "dailies_qa")
        .join(", ") || "general, codebase";
    lines.push("");
    lines.push("Also triage and cook waiting Director Request(s):");
    reqs.forEach((req, idx) => {
      const label = req.id ? req.id : `Request ${idx + 1}`;
      lines.push(`- ${label}: "${req.text}"`);
    });
    lines.push(
      `For each request: split into atomic tickets if needed, pick department(s) (${deptList}), call add_ticket + resolve_request (or \`python ${cliPath} add-ticket\` / \`resolve-request\`), cook workers, verify checks, commit each ticket individually via \`commit_ticket\` / \`python ${cliPath} commit-ticket --id <ID>\`, and publish takes live to George Borde.`
    );
  }
  if (decisions.some((item) => item.verdict === "kill")) {
    lines.push("");
    lines.push(
      `For any KILL ticket whose changes were already committed to main, run \`revert_ticket\` (or \`python ${cliPath} revert-ticket --id <ID> --reason "Killed in dailies"\`) so its commit is cleanly reverted and tracked.`
    );
  }
  if (
    decisions.some((item) => item.verdict === "revise") ||
    pendingRevisions.some((item) => !item.needs_split)
  ) {
    lines.push("");
    lines.push(
      `Commit each REVISE ticket in its own single-ticket commit via \`commit_ticket\` (or \`python ${cliPath} commit-ticket --id <ID>\`) before \`publish_take\` (never bundle multiple tickets into one commit).`
    );
  }
  return lines.join("\n");
}

function openSwarmModal() {
  const readyCount = Object.values(appState.pendingReviews).filter((entry) =>
    Boolean(entry && entry.verdict)
  ).length;
  if (readyCount === 0) {
    return;
  }
  const pendingIds = Object.entries(appState.pendingReviews)
    .filter(([, entry]) => Boolean(entry && entry.verdict))
    .map(([tid]) => tid);
  const waitingRequests = getWaitingRequests();
  const waitingRevisions = getWaitingRevisions(pendingIds);
  const summaryEl = document.getElementById("swarm-modal-summary");
  if (summaryEl) {
    const extras = [];
    if (waitingRequests.length > 0) {
      extras.push(`${waitingRequests.length} waiting request${waitingRequests.length === 1 ? "" : "s"}`);
    }
    if (waitingRevisions.length > 0) {
      extras.push(`${waitingRevisions.length} waiting revision${waitingRevisions.length === 1 ? "" : "s"}`);
    }
    const reqSuffix = extras.length > 0 ? ` (+ ${extras.join(", ")})` : "";
    summaryEl.innerHTML = `Ready to send <strong>${readyCount} verdict${readyCount === 1 ? "" : "s"}${escapeHtml(reqSuffix)}</strong>. Run with <code>/swarm</code> (multi-agent swarm) or send normally with <code>/teamwork</code>?`;
  }
  document.getElementById("swarm-modal").classList.remove("hidden");
  const yesBtn = document.getElementById("btn-swarm-yes");
  if (yesBtn) {
    yesBtn.focus();
  }
}

function closeSwarmModal() {
  const modal = document.getElementById("swarm-modal");
  if (modal) {
    modal.classList.add("hidden");
  }
}

async function submitPendingBatch(useSwarm = false) {
  const swarmFlag = Boolean(useSwarm);
  const decisions = [];
  Object.entries(appState.pendingReviews).forEach(([ticketId, entry]) => {
    if (!entry.verdict) {
      return;
    }
    const ticket = getTicketById(ticketId);
    const composedNote = ticket ? composeChecklistNote(ticket, entry) : entry.note || "";
    const checklistMap = ticket ? getEffectiveChecklistMap(ticket) : entry.checklist || {};
    const decision = {
      id: ticketId,
      verdict: entry.verdict,
      note: composedNote,
      source_media: entry.sourceMedia || "",
      redline_png_data_url: entry.redlineDataUrl || "",
      picked_variant: entry.pickedVariant || "",
    };
    if (checklistMap && Object.keys(checklistMap).length > 0) {
      decision.checklist = checklistMap;
    }
    decisions.push(decision);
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
    const batch = payload.batch || {};
    batch.use_swarm = swarmFlag;
    batch.included_requests = Array.isArray(batch.pending_requests)
      ? batch.pending_requests
      : getWaitingRequests();
    appState.lastBatchResult = batch;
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
  const opts = getAvailableMediaOptions(ticket).filter(
    (opt) =>
      !opt.isVariants &&
      !opt.isCompare &&
      !opt.isVideo &&
      opt.key !== "redline" &&
      opt.key !== "prev_take"
  );
  if (
    appState.capturedRedlineSource &&
    appState.capturedRedlineSource.ticketId === ticket.id &&
    appState.capturedRedlineSource.option
  ) {
    opts.unshift(appState.capturedRedlineSource.option);
  }
  return opts;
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

function openRedlineModal(ticketId, customSource = null) {
  const ticket = getTicketById(ticketId);
  if (!ticket) {
    return;
  }
  if (customSource) {
    appState.capturedRedlineSource = { ticketId, option: customSource };
  } else if (appState.capturedRedlineSource && appState.capturedRedlineSource.ticketId !== ticketId) {
    appState.capturedRedlineSource = null;
  }
  const sources = getRedlineSourceOptions(ticket);
  if (sources.length === 0) {
    return;
  }
  const activeTab = appState.activeMediaTab[ticketId];
  const initialSource =
    (customSource && sources.find((s) => s.key === customSource.key)) ||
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
  const label = info.id ? `Request ${info.id} waiting` : "Request waiting";
  banner.classList.remove("hidden");
  banner.innerHTML = `
    <div class="batch-banner-text">
      <strong>${escapeHtml(label)} — Waiting as a request — will be included with your next batch prompt</strong>
      <code>${escapeHtml(info.text)}</code>
    </div>
    <div class="footer-actions">
      <button type="button" class="btn btn-ghost btn-sm" id="btn-copy-request-prompt">Copy Producer Prompt</button>
      <button type="button" class="btn btn-ghost btn-sm" id="btn-dismiss-request-banner">Dismiss</button>
    </div>
  `;
}

function openRequestModal() {
  const textarea = document.getElementById("request-text");
  const submitBtn = document.getElementById("btn-request-submit");
  textarea.value = "";
  submitBtn.disabled = false;
  submitBtn.textContent = "Save Request";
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
  submitBtn.textContent = "Saving...";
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
    submitBtn.textContent = "Save Request";
  }
}

function setupEventListeners() {
  document.getElementById("gh-banner").addEventListener("click", (event) => {
    if (event.target.id === "btn-dismiss-gh-banner") {
      appState.lastGhBanner = null;
      renderGhHeaderAndBanner();
    }
  });
  document.getElementById("btn-new-request").addEventListener("click", openRequestModal);
  document.getElementById("btn-empty-request").addEventListener("click", openRequestModal);
  document.getElementById("btn-request-close").addEventListener("click", closeRequestModal);
  document.getElementById("btn-request-cancel").addEventListener("click", closeRequestModal);
  document.getElementById("request-form").addEventListener("submit", submitNewRequest);
  document.getElementById("btn-send-kitchen").addEventListener("click", openSwarmModal);
  document.getElementById("btn-swarm-close").addEventListener("click", closeSwarmModal);
  document.getElementById("btn-swarm-cancel").addEventListener("click", closeSwarmModal);
  document.getElementById("btn-swarm-no").addEventListener("click", () => {
    closeSwarmModal();
    submitPendingBatch(false);
  });
  document.getElementById("btn-swarm-yes").addEventListener("click", () => {
    closeSwarmModal();
    submitPendingBatch(true);
  });
  document.getElementById("swarm-modal").addEventListener("click", (event) => {
    if (event.target.id === "swarm-modal") {
      closeSwarmModal();
    }
  });

  document.getElementById("btn-clear-pending").addEventListener("click", () => {
    appState.pendingReviews = {};
    renderAll();
  });

  const revisionsPill = document.getElementById("dock-revisions-pill");
  if (revisionsPill) {
    revisionsPill.addEventListener("click", () => {
      appState.statusFilter = "revise";
      renderAll();
    });
  }

  const pruneBtn = document.getElementById("btn-prune-cache");
  if (pruneBtn) {
    pruneBtn.addEventListener("click", pruneCacheNow);
  }

  document.addEventListener(
    "play",
    (event) => {
      const target = event.target;
      if (!target || target.tagName !== "AUDIO") {
        return;
      }
      document.querySelectorAll("audio").forEach((aud) => {
        if (aud !== target && !aud.paused) {
          aud.pause();
        }
      });
    },
    true
  );

  document.getElementById("shots-grid").addEventListener(
    "error",
    (event) => {
      const videoEl = event.target;
      if (!videoEl || videoEl.tagName !== "VIDEO") {
        return;
      }
      const relPath = videoEl.dataset.videoRel || "";
      const curSrc = videoEl.getAttribute("src") || "";
      if (
        relPath &&
        relPath.toLowerCase().endsWith(".mp4") &&
        !curSrc.includes("format=webm") &&
        videoEl.dataset.webmRetried !== "true"
      ) {
        videoEl.dataset.webmRetried = "true";
        videoEl.src = mediaUrl(relPath, { format: "webm" });
        videoEl.load();
      }
    },
    true
  );

  document.getElementById("dept-filters").addEventListener("click", (event) => {
    const btn = event.target.closest("[data-dept]");
    if (!btn) {
      return;
    }
    const clicked = btn.dataset.dept;
    const depts = getDepartmentsMap();
    const allKeys = Object.keys(depts);
    if (clicked === "all") {
      appState.selectedDepts = areAllDeptsSelected(depts) ? new Set() : null;
    } else {
      const next = appState.selectedDepts === null ? new Set(allKeys) : new Set(appState.selectedDepts);
      if (next.has(clicked)) {
        next.delete(clicked);
      } else {
        next.add(clicked);
      }
      appState.selectedDepts =
        allKeys.length > 0 && allKeys.every((k) => next.has(k)) ? null : next;
    }
    renderAll();
  });

  const featureSelect = document.getElementById("feature-filter");
  if (featureSelect) {
    featureSelect.addEventListener("change", (event) => {
      const nextVal = event.target.value || "all";
      appState.featureFilter = nextVal;
      if (nextVal !== "all" && appState.statusFilter !== "all" && getFilteredTickets().length === 0) {
        appState.statusFilter = "all";
        appState.viewMode = "grid";
      }
      renderAll();
    });
  }

  document.getElementById("view-mode-toggle").addEventListener("click", (event) => {
    const btn = event.target.closest("[data-view-mode]");
    if (!btn) {
      return;
    }
    const nextMode = btn.dataset.viewMode === "list" ? "list" : "grid";
    appState.viewMode = nextMode;
    if (nextMode === "list") {
      appState.expandedInRollup.clear();
    }
    renderViewModeToggle();
    renderShotsGrid();
  });

  document.getElementById("status-filters").addEventListener("click", (event) => {
    const btn = event.target.closest("[data-status]");
    if (!btn) {
      return;
    }
    const nextStatus = btn.dataset.status;
    appState.viewMode = isRollupStatus(nextStatus) ? "list" : "grid";
    if (appState.viewMode === "list") {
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
    } else if (action === "toggle-parent-subs") {
      if (appState.collapsedParents.has(ticketId)) {
        appState.collapsedParents.delete(ticketId);
      } else {
        appState.collapsedParents.add(ticketId);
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
    } else if (action === "pick-variant") {
      const variantKey = actionEl.dataset.variant || "";
      const entry = ensurePendingEntry(ticketId);
      const unpicking = entry.pickedVariant === variantKey;
      entry.pickedVariant = unpicking ? "" : variantKey;
      if (unpicking && !entry.verdictManual) {
        entry.verdict = "";
      } else if (!unpicking && !entry.verdictManual) {
        entry.verdict = "approve";
      }
      pruneEmptyPending(ticketId);
      renderShotsGrid();
      renderDirectorDock();
    } else if (action === "pick-variant-revise") {
      const variantKey = actionEl.dataset.variant || "";
      const entry = ensurePendingEntry(ticketId);
      entry.pickedVariant = variantKey;
      entry.verdict = "revise";
      entry.verdictManual = true;
      renderShotsGrid();
      renderDirectorDock();
      const noteEl = shotsGrid.querySelector(
        `.note-input[data-ticket="${CSS.escape(ticketId)}"]`
      );
      if (noteEl) {
        noteEl.focus();
      }
    } else if (action === "video-step" || action === "video-toggle" || action === "video-speed") {
      const card = actionEl.closest("[data-ticket-card]");
      const video = card ? card.querySelector("video.shot-video") : null;
      if (!video) {
        return;
      }
      if (action === "video-toggle") {
        if (video.paused) {
          video.play().catch(() => {});
        } else {
          video.pause();
        }
      } else if (action === "video-step") {
        if (!video.paused) {
          video.pause();
        }
        const delta = Number(actionEl.dataset.step || 0);
        const dur = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : 9999;
        video.currentTime = Math.max(0, Math.min(dur, (video.currentTime || 0) + delta));
      } else if (action === "video-speed") {
        const rate = Number(actionEl.dataset.rate || 1);
        if (rate > 0) {
          video.playbackRate = rate;
        }
      }
    } else if (action === "redline-video-frame") {
      const card = actionEl.closest("[data-ticket-card]");
      const video = card ? card.querySelector("video.shot-video") : null;
      if (!video || !video.videoWidth || !video.videoHeight) {
        openRedlineModal(ticketId);
        return;
      }
      if (!video.paused) {
        video.pause();
      }
      const off = document.createElement("canvas");
      off.width = video.videoWidth;
      off.height = video.videoHeight;
      off.getContext("2d").drawImage(video, 0, 0, off.width, off.height);
      const url = off.toDataURL("image/png");
      const relPath = actionEl.dataset.rel || "";
      openRedlineModal(ticketId, {
        key: "video_frame",
        label: `Video Frame (${(video.currentTime || 0).toFixed(2)}s)`,
        relPath,
        url,
      });
    } else if (action === "open-redline") {
      const card = actionEl.closest("[data-ticket-card]");
      const ticket = getTicketById(ticketId);
      const imgOpts = ticket
        ? getAvailableMediaOptions(ticket).filter(
            (o) => !o.isVariants && !o.isCompare && !o.isVideo && o.key !== "redline" && o.key !== "prev_take"
          )
        : [];
      const activeTab = appState.activeMediaTab[ticketId];
      const video = card ? card.querySelector(".media-viewport > video.shot-video") : null;
      if (video && video.videoWidth > 0 && video.videoHeight > 0 && (imgOpts.length === 0 || activeTab === "video" || activeTab === "slomo_video" || activeTab === "ev_video")) {
        if (!video.paused) {
          video.pause();
        }
        const off = document.createElement("canvas");
        off.width = video.videoWidth;
        off.height = video.videoHeight;
        off.getContext("2d").drawImage(video, 0, 0, off.width, off.height);
        openRedlineModal(ticketId, {
          key: "video_frame",
          label: `Video Frame (${(video.currentTime || 0).toFixed(2)}s)`,
          relPath: "",
          url: off.toDataURL("image/png"),
        });
      } else {
        openRedlineModal(ticketId);
      }
    } else if (action === "reset-verdict") {
      resetTicketVerdict(ticketId);
    } else if (action === "verdict") {
      const clicked = actionEl.dataset.verdict;
      const entry = ensurePendingEntry(ticketId);
      const nextVerdict = entry.verdict === clicked ? "" : clicked;
      entry.verdict = nextVerdict;
      entry.verdictManual = Boolean(nextVerdict);
      pruneEmptyPending(ticketId);
      renderShotsGrid();
      renderDirectorDock();
    } else if (action === "qa-check") {
      event.stopPropagation();
      const idx = String(actionEl.dataset.idx);
      const desired = actionEl.dataset.state;
      const ticket = getTicketById(ticketId);
      const current = getEffectiveChecklistState(ticket, idx);
      const nextStatus = current.status === desired ? "" : desired;
      const nextNote = nextStatus === "fail" ? current.note : "";
      const entry = ensurePendingEntry(ticketId);
      entry.checklist[idx] = { status: nextStatus, note: nextNote };
      if (!entry.verdictManual) {
        entry.verdict = deriveChecklistVerdict(ticket);
      }
      pruneEmptyPending(ticketId);
      renderShotsGrid();
      renderDirectorDock();
      if (nextStatus === "fail") {
        const inputEl = shotsGrid.querySelector(
          `.playtest-note-input[data-ticket="${CSS.escape(ticketId)}"][data-idx="${CSS.escape(idx)}"]`
        );
        if (inputEl) {
          inputEl.focus();
        }
      }
    }
  });

  shotsGrid.addEventListener("input", (event) => {
    const action = event.target.dataset.action;
    if (action === "qa-item-note") {
      const ticketId = event.target.dataset.ticket;
      const idx = String(event.target.dataset.idx);
      const entry = ensurePendingEntry(ticketId);
      const existing = entry.checklist[idx] || getEffectiveChecklistState(getTicketById(ticketId), idx);
      entry.checklist[idx] = {
        status: existing.status || "fail",
        note: event.target.value,
      };
      if (!entry.verdictManual) {
        entry.verdict = deriveChecklistVerdict(getTicketById(ticketId));
      }
      pruneEmptyPending(ticketId);
      const card = event.target.closest("[data-ticket-card]");
      if (card) {
        card.classList.toggle("has-pending", hasAnyPendingChange(appState.pendingReviews[ticketId]));
      }
      renderDirectorDock();
      return;
    }
    if (action !== "note-input") {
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
    const swarmEl = document.getElementById("swarm-modal");
    const swarmOpen = Boolean(swarmEl && !swarmEl.classList.contains("hidden"));
    if (event.key === "Escape" && swarmOpen) {
      closeSwarmModal();
      return;
    }
    if (event.key === "Escape" && !redlineOpen && !requestOpen && !swarmOpen && appState.focusedTicketId) {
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

  const TEXT_ENTRY_INPUT_TYPES = new Set([
    "",
    "text",
    "search",
    "url",
    "email",
    "number",
    "password",
  ]);

  function isTextEntryInput(el) {
    if (!el || !el.tagName || String(el.tagName).toUpperCase() !== "INPUT") {
      return false;
    }
    const inputType = String(el.type || "").trim().toLowerCase();
    return TEXT_ENTRY_INPUT_TYPES.has(inputType);
  }

  function canAutoPollNow() {
    if (document.hidden) {
      return false;
    }
    const modalOpen =
      !document.getElementById("redline-modal").classList.contains("hidden") ||
      !document.getElementById("request-modal").classList.contains("hidden") ||
      !document.getElementById("swarm-modal").classList.contains("hidden");
    const activeEl = document.activeElement;
    const activeTag = activeEl && activeEl.tagName ? String(activeEl.tagName).toUpperCase() : "";
    const isEditingField =
      activeTag === "TEXTAREA" ||
      (isTextEntryInput(activeEl) && activeEl.id !== "search-input");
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
