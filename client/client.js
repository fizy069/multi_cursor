/* Live Cursor Tracking — demo client (Phase 1).
 *
 * Connects to the Socket.IO server, streams local cursor moves, and renders
 * every remote cursor as a colored pointer with a label.
 */

(function () {
  "use strict";

  const stage = document.getElementById("stage");
  const meEl = document.getElementById("me");
  const countEl = document.getElementById("count");

  // userId -> { el, label, color }
  const cursors = new Map();
  let myUserId = null;

  const socket = io({ transports: ["websocket"] });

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
    entry.el.style.transform = "translate(" + x + "px," + y + "px)";
  }

  function removeCursor(userId) {
    const entry = cursors.get(userId);
    if (entry) {
      entry.el.remove();
      cursors.delete(userId);
      updateCount();
    }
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
    meEl.textContent = me.label;
    meEl.style.background = me.color;
    updateCount();
  });

  socket.on("user_join", function (user) {
    // Pre-create the cursor so the count is accurate even before first move.
    if (user.userId !== myUserId) {
      upsertCursor(user.userId, -50, -50, user.color, user.label);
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
    meEl.textContent = "disconnected";
  });

  // --- Local cursor emission ---------------------------------------------

  stage.addEventListener("mousemove", function (e) {
    const rect = stage.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const y = e.clientY - rect.top;
    socket.emit("cursor_move", { x: x, y: y });
  });
})();
