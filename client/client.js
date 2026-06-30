/* Live Cursor Tracking — demo client (Phases 1-3).
 *
 * Connects to the Socket.IO server inside a *workspace* (room), streams local
 * cursor moves, and renders every remote cursor as a colored pointer with a
 * label. A stable clientId (persisted in sessionStorage) lets a brief
 * disconnect/reconnect resume the same identity instead of spawning a ghost.
 */

(function () {
  "use strict";

  const stage = document.getElementById("stage");
  const meEl = document.getElementById("me");
  const countEl = document.getElementById("count");
  const wsEl = document.getElementById("workspace");

  // userId -> { el, label, color }
  const cursors = new Map();
  let myUserId = null;

  // --- Identity & workspace resolution ------------------------------------

  // Workspace comes from ?workspace=<id> (or ?ws=<id>), default "lobby".
  const params = new URLSearchParams(window.location.search);
  const workspaceId = params.get("workspace") || params.get("ws") || "lobby";

  // Stable, per-tab client id so reconnects resume the same identity. We use
  // sessionStorage (not localStorage) on purpose: localStorage is shared across
  // every tab of the same origin, so two tabs would send the *same* clientId and
  // the server would treat the second tab as a reconnect of the first — both
  // tabs end up with one identity and never see each other. sessionStorage is
  // scoped to a single tab yet still survives reloads/reconnects within it.
  function getClientId() {
    let id = null;
    try {
      id = window.sessionStorage.getItem("cursorClientId");
      if (!id) {
        id = "c-" + Math.random().toString(36).slice(2) + Date.now().toString(36);
        window.sessionStorage.setItem("cursorClientId", id);
      }
    } catch (e) {
      // sessionStorage unavailable (private mode): fall back to an ephemeral id.
      id = "c-" + Math.random().toString(36).slice(2) + Date.now().toString(36);
    }
    return id;
  }

  const clientId = getClientId();
  if (wsEl) wsEl.textContent = "workspace: " + workspaceId;

  // Phase 4: explicit auto-reconnect with exponential backoff + jitter. In a
  // multi-replica deployment a replica can be killed/restarted/upgraded at any
  // time; the client must reconnect on its own. The stable clientId (sent in
  // auth on every attempt) means a reconnect — even onto a *different* replica
  // behind the load balancer — resumes the same identity from shared (Redis)
  // state. We also allow a polling fallback so the upgrade still succeeds if a
  // proxy briefly blocks the WebSocket upgrade during a rollover.
  const socket = io({
    transports: ["websocket", "polling"],
    auth: { workspaceId: workspaceId, clientId: clientId },
    reconnection: true,
    reconnectionAttempts: Infinity,
    reconnectionDelay: 500, // first retry after ~0.5s
    reconnectionDelayMax: 5000, // cap backoff at 5s
    randomizationFactor: 0.5, // jitter so replicas don't get a thundering herd
  });

  // --- Rendering helpers --------------------------------------------------

  function createCursorEl(color, label) {
    const wrap = document.createElement("div");
    wrap.className = "cursor";
    wrap.innerHTML =
      '<svg width="20" height="20" viewBox="0 0 20 20">' +
      '<path d="M2 2 L2 16 L6 12 L9 18 L11 17 L8 11 L14 11 Z" ' +
      'fill="' +
      color +
      '" stroke="#fff" stroke-width="1"/></svg>' +
      '<span class="label" style="background:' +
      color +
      '">' +
      escapeHtml(label) +
      "</span>";
    stage.appendChild(wrap);
    return wrap;
  }

  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function upsertCursor(userId, x, y, color, label) {
    let entry = cursors.get(userId);
    if (!entry) {
      entry = { el: createCursorEl(color, label), color: color, label: label };
      cursors.set(userId, entry);
      updateCount();
    }
    // x/y may be null for a member who hasn't moved yet — park them off-stage.
    const px = typeof x === "number" ? x : -50;
    const py = typeof y === "number" ? y : -50;
    entry.el.style.transform = "translate(" + px + "px," + py + "px)";
  }

  function removeCursor(userId) {
    const entry = cursors.get(userId);
    if (entry) {
      entry.el.remove();
      cursors.delete(userId);
      updateCount();
    }
  }

  function clearCursors() {
    cursors.forEach(function (entry) {
      entry.el.remove();
    });
    cursors.clear();
    updateCount();
  }

  function updateCount() {
    // +1 for ourselves.
    const n = cursors.size + 1;
    countEl.textContent = n + (n === 1 ? " user" : " users");
  }

  // --- Socket events ------------------------------------------------------

  socket.on("connect", function () {
    meEl.textContent = "connected";
  });

  socket.on("session_welcome", function (me) {
    myUserId = me.userId;
    meEl.textContent = me.label + (me.reconnected ? " (resumed)" : "");
    meEl.style.background = me.color;
    updateCount();
  });

  // Phase 2: full picture of everyone already in the room. Rebuild from scratch
  // so a reconnect can't leave stale cursors behind.
  socket.on("workspace_snapshot", function (snap) {
    clearCursors();
    (snap.cursors || []).forEach(function (c) {
      if (c.userId !== myUserId) {
        upsertCursor(c.userId, c.x, c.y, c.color, c.label);
      }
    });
  });

  socket.on("user_join", function (user) {
    // Pre-create the cursor so the count is accurate even before first move.
    if (user.userId !== myUserId) {
      upsertCursor(user.userId, null, null, user.color, user.label);
    }
  });

  socket.on("cursor_update", function (msg) {
    if (msg.userId === myUserId) return;
    upsertCursor(msg.userId, msg.x, msg.y, msg.color, msg.label);
  });

  socket.on("user_left", function (msg) {
    removeCursor(msg.userId);
  });

  socket.on("disconnect", function () {
    meEl.textContent = "disconnected — reconnecting…";
  });

  // --- Local cursor emission ---------------------------------------------

  stage.addEventListener("mousemove", function (e) {
    const rect = stage.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const y = e.clientY - rect.top;
    socket.emit("cursor_move", { x: x, y: y });
  });

  // Phase 3: periodic heartbeat keeps the server-side last-seen fresh so an
  // idle-but-alive client is never reaped as a stale cursor.
  setInterval(function () {
    if (socket.connected) socket.emit("heartbeat");
  }, 5000);
})();
