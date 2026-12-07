import { apiFetch, closeDialog, openDialog, showError, showSnackbar } from "./app.js";
import { initNoteFields } from "./notes.js";

function encode(value) {
  return encodeURIComponent(String(value));
}

function cssEscape(value) {
  if (window.CSS?.escape) return window.CSS.escape(String(value));
  return String(value).replace(/["\\]/g, "\\$&");
}

function isAfterMidpoint(event, row) {
  const rect = row.getBoundingClientRect();
  return event.clientY > rect.top + rect.height / 2;
}

function initPlaylistTable(table) {
  const tbody = table.querySelector("tbody");
  if (!tbody) return;

  const playlistId = table.dataset.playlistId || document.body.dataset.playlistId || "";
  let emptyRow = document.getElementById("playlist-empty-row");
  const selectAll = document.getElementById("select-all");
  const toolbar = document.getElementById("bulk-toolbar");
  const bulkCount = document.getElementById("bulk-count");
  const destinationDialog = document.getElementById("bulk-destination-dialog");
  const destinationTitle = document.getElementById("bulk-destination-title");
  const destinationOptions = document.getElementById("bulk-destination-options");
  const destinationCancel = document.getElementById("bulk-destination-cancel");

  let dragState = null;
  let pointerDrag = null;
  let pendingBulkAction = null;
  let bulkBusy = false;
  let reorderBusy = false;

  const rows = () => [...tbody.querySelectorAll("tr[data-video-id]")];
  const selectedRows = () => rows().filter((row) => row.querySelector(".row-checkbox")?.checked);

  function renumberRows() {
    rows().forEach((row, index) => {
      row.dataset.position = String(index);
    });
  }

  function updateEmptyState() {
    const hasRows = rows().length > 0;
    if (hasRows) {
      emptyRow?.remove();
      emptyRow = null;
      return;
    }
    if (emptyRow?.isConnected) return;
    const row = document.createElement("tr");
    row.id = "playlist-empty-row";
    const cell = document.createElement("td");
    cell.colSpan = 8;
    cell.textContent =
      "No videos in this playlist yet. This playlist is empty — drag a video here or press Sync now.";
    row.append(cell);
    emptyRow = row;
    tbody.append(row);
  }

  function updateSelection() {
    const total = rows().length;
    const selected = selectedRows().length;
    if (bulkCount) bulkCount.textContent = `${selected} selected`;
    if (toolbar) toolbar.hidden = selected === 0;
    if (selectAll) {
      selectAll.checked = total > 0 && selected === total;
      selectAll.indeterminate = selected > 0 && selected < total;
      selectAll.disabled = total === 0;
    }
    rows().forEach((row) => {
      const checkbox = row.querySelector(".row-checkbox");
      row.classList.toggle("is-selected", Boolean(checkbox?.checked));
    });
  }

  function clearSelection() {
    rows().forEach((row) => {
      const checkbox = row.querySelector(".row-checkbox");
      if (checkbox) checkbox.checked = false;
    });
    updateSelection();
  }

  function updateSidebarCount(targetPlaylistId, delta) {
    if (!targetPlaylistId || !delta) return;
    const link = document.querySelector(
      `[data-drop-target="playlist"][data-playlist-id="${cssEscape(targetPlaylistId)}"]`,
    );
    const count = link?.querySelector(".playlist-count");
    if (!count) return;
    const current = Number.parseInt(count.textContent || "0", 10);
    count.textContent = String(Math.max(0, (Number.isNaN(current) ? 0 : current) + delta));
  }

  function removeRow(row) {
    row.remove();
    updateEmptyState();
    renumberRows();
    updateSelection();
  }

  function restoreOrder(originalOrder) {
    const anchor = emptyRow || null;
    originalOrder
      .filter((row) => row.isConnected)
      .forEach((row) => tbody.insertBefore(row, anchor));
    renumberRows();
    updateEmptyState();
    updateSelection();
  }

  function clearDropTargets() {
    document.querySelectorAll(".is-drop-target").forEach((element) => {
      element.classList.remove("is-drop-target");
      element.removeAttribute("data-drop-effect");
    });
  }

  function clearDropIndicators() {
    tbody.querySelectorAll(".drop-before, .drop-after").forEach((row) => {
      row.classList.remove("drop-before", "drop-after");
    });
  }

  function markDropTarget(link) {
    clearDropTargets();
    clearDropIndicators();
    link.classList.add("is-drop-target");
    link.dataset.dropEffect = "Move";
  }

  function setBulkButtonsDisabled(disabled) {
    toolbar?.querySelectorAll("button").forEach((button) => {
      button.disabled = disabled;
    });
  }

  function moveRowDom(source, targetPosition) {
    const withoutSource = rows().filter((row) => row !== source);
    withoutSource.splice(targetPosition, 0, source);
    const anchor = emptyRow || null;
    withoutSource.forEach((row) => tbody.insertBefore(row, anchor));
    renumberRows();
    updateEmptyState();
  }

  async function persistReorder(source, targetPosition, originalOrder) {
    if (reorderBusy) return;
    reorderBusy = true;
    try {
      await apiFetch(
        `/api/playlists/${encode(playlistId)}/videos/${encode(source.dataset.videoId)}`,
        { method: "PATCH", body: JSON.stringify({ position: targetPosition }) },
      );
      showSnackbar(`Moved to position ${targetPosition + 1}.`);
    } catch (error) {
      restoreOrder(originalOrder);
      showError(error);
    } finally {
      reorderBusy = false;
    }
  }

  async function moveRowToPlaylist(row, targetPlaylistId, originalOrder = null) {
    const videoId = row.dataset.videoId;
    try {
      await apiFetch(`/api/videos/${encode(videoId)}/move`, {
        method: "POST",
        body: JSON.stringify({
          from_playlist_id: playlistId,
          to_playlist_id: targetPlaylistId,
        }),
      });
      if (originalOrder) {
        removeRow(row);
        const anchor = emptyRow || null;
        originalOrder
          .filter((candidate) => candidate !== row && candidate.isConnected)
          .forEach((candidate) => tbody.insertBefore(candidate, anchor));
        renumberRows();
        updateEmptyState();
        updateSelection();
      } else {
        removeRow(row);
      }
      updateSidebarCount(playlistId, -1);
      updateSidebarCount(targetPlaylistId, 1);
      showSnackbar("Moved to playlist.");
      return true;
    } catch (error) {
      showError(error);
      return false;
    }
  }

  // -- selection ----------------------------------------------------------
  tbody.addEventListener("change", (event) => {
    if (event.target.matches(".row-checkbox")) updateSelection();
  });

  selectAll?.addEventListener("change", () => {
    rows().forEach((row) => {
      const checkbox = row.querySelector(".row-checkbox");
      if (checkbox) checkbox.checked = selectAll.checked;
    });
    updateSelection();
  });

  // -- native mouse drag: reorder or move to a sidebar playlist ----------
  tbody.addEventListener("dragstart", (event) => {
    if (event.target.closest("[data-note-input], .drag-handle, input, button, a")) {
      event.preventDefault();
      return;
    }
    const row = event.target.closest("tr[data-video-id]");
    if (!row) return;
    dragState = {
      row,
      originalOrder: rows(),
      playlistId,
      dropReference: null,
    };
    row.classList.add("is-dragging");
    if (event.dataTransfer) {
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", row.dataset.videoId || "");
      event.dataTransfer.setData(
        "application/x-playlist-video",
        JSON.stringify({ videoId: row.dataset.videoId, playlistId }),
      );
    }
  });

  tbody.addEventListener("dragend", () => {
    dragState?.row?.classList.remove("is-dragging");
    clearDropIndicators();
    clearDropTargets();
    dragState = null;
  });

  tbody.addEventListener("dragover", (event) => {
    if (!dragState || dragState.playlistId !== playlistId) return;
    const row = event.target.closest("tr[data-video-id]");
    if (!row) return;
    if (row === dragState.row) {
      clearDropIndicators();
      dragState.dropReference = null;
      return;
    }
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
    clearDropIndicators();
    const after = isAfterMidpoint(event, row);
    row.classList.add(after ? "drop-after" : "drop-before");
    dragState.dropReference = { row, after };
  });

  tbody.addEventListener("drop", (event) => {
    if (!dragState || dragState.playlistId !== playlistId) return;
    const reference = dragState.dropReference;
    if (!reference) return;
    event.preventDefault();
    clearDropIndicators();

    const source = dragState.row;
    const originalOrder = dragState.originalOrder;
    const allRows = rows();
    const withoutSource = allRows.filter((row) => row !== source);
    const referenceIndex = withoutSource.indexOf(reference.row);
    if (referenceIndex === -1) return;

    const targetPosition = referenceIndex + (reference.after ? 1 : 0);
    const currentPosition = allRows.indexOf(source);
    if (targetPosition === currentPosition || reorderBusy) return;

    moveRowDom(source, targetPosition);
    void persistReorder(source, targetPosition, originalOrder);
  });

  // -- sidebar playlist is a move target (no copy modifier) --------------
  document.querySelectorAll('[data-drop-target="playlist"]').forEach((link) => {
    link.addEventListener("dragover", (event) => {
      if (!dragState) return;
      const targetPlaylistId = link.dataset.playlistId;
      if (!targetPlaylistId || targetPlaylistId === playlistId) {
        clearDropTargets();
        clearDropIndicators();
        if (event.dataTransfer) event.dataTransfer.dropEffect = "none";
        return;
      }
      event.preventDefault();
      if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
      markDropTarget(link);
    });

    link.addEventListener("dragleave", (event) => {
      if (link.contains(event.relatedTarget)) return;
      link.classList.remove("is-drop-target");
      link.removeAttribute("data-drop-effect");
    });

    link.addEventListener("drop", (event) => {
      event.preventDefault();
      event.stopPropagation();
      const state = dragState;
      const targetPlaylistId = link.dataset.playlistId;
      clearDropTargets();
      clearDropIndicators();
      if (!state || !targetPlaylistId || targetPlaylistId === playlistId) return;
      void moveRowToPlaylist(state.row, targetPlaylistId);
    });
  });

  // -- touch/mouse pointer drag from the handle --------------------------
  function createDragGhost(row) {
    const ghost = document.createElement("div");
    ghost.className = "drag-ghost";

    const thumb = document.createElement("span");
    thumb.className = "drag-ghost-thumb";
    const sourceImage = row.querySelector(".video-thumb img");
    if (sourceImage) {
      const image = sourceImage.cloneNode();
      image.removeAttribute("loading");
      thumb.append(image);
    }

    const title = document.createElement("span");
    title.className = "drag-ghost-title";
    title.textContent = row.querySelector(".video-title-link")?.textContent?.trim() || "Video";

    const destination = document.createElement("span");
    destination.className = "drag-ghost-destination";
    destination.hidden = true;

    ghost.append(thumb, title, destination);
    return ghost;
  }

  function setGhostDestination(ghost, destination) {
    const label = ghost.querySelector(".drag-ghost-destination");
    if (!label) return;
    label.hidden = !destination;
    if (destination) label.textContent = destination;
    ghost.classList.toggle("is-over-destination", Boolean(destination));
  }

  function autoScroll(y) {
    if (y < 90) window.scrollBy(0, -14);
    else if (y > window.innerHeight - 90) window.scrollBy(0, 14);
  }

  function onPointerMove(event) {
    if (!pointerDrag || event.pointerId !== pointerDrag.pointerId) return;
    event.preventDefault();

    const { row, ghost } = pointerDrag;
    const y = event.clientY;
    ghost.style.top = `${y - pointerDrag.offsetY}px`;

    const link = document
      .elementFromPoint(event.clientX, event.clientY)
      ?.closest('[data-drop-target="playlist"]');
    const targetPlaylistId = link?.dataset.playlistId;

    if (targetPlaylistId && targetPlaylistId !== playlistId) {
      pointerDrag.dropPlaylistId = targetPlaylistId;
      markDropTarget(link);
      const title = link.querySelector(".playlist-title")?.textContent?.trim() || "playlist";
      setGhostDestination(ghost, `Move to ${title}`);
      autoScroll(y);
      return;
    }

    pointerDrag.dropPlaylistId = null;
    clearDropTargets();
    setGhostDestination(ghost, "");

    const candidates = rows().filter((candidate) => candidate !== row);
    const under = document
      .elementFromPoint(event.clientX, event.clientY)
      ?.closest("tr[data-video-id]");
    let target = under && candidates.includes(under) ? under : null;

    if (!target) {
      target = candidates.find((candidate) => {
        const rect = candidate.getBoundingClientRect();
        return y >= rect.top && y <= rect.bottom;
      });
    }

    if (target) {
      const rect = target.getBoundingClientRect();
      const after = y > rect.top + rect.height / 2;
      target.parentElement.insertBefore(row, after ? target.nextSibling : target);
      pointerDrag.moved = true;
      renumberRows();
      updateEmptyState();
    }

    autoScroll(y);
  }

  async function endPointer(event) {
    if (!pointerDrag) return;
    if (event && event.pointerId !== pointerDrag.pointerId) return;

    const { row, ghost, handle, pointerId, moved, dropPlaylistId, originalOrder } = pointerDrag;
    try {
      handle.releasePointerCapture(pointerId);
    } catch (error) {
      // Pointer capture is best-effort.
    }
    ghost.remove();
    row.classList.remove("is-dragging");
    document.body.classList.remove("is-reordering");
    clearDropTargets();
    window.removeEventListener("pointermove", onPointerMove);
    window.removeEventListener("pointerup", endPointer);
    window.removeEventListener("pointercancel", endPointer);
    pointerDrag = null;

    if (dropPlaylistId) {
      const movedToPlaylist = await moveRowToPlaylist(row, dropPlaylistId, originalOrder);
      if (!movedToPlaylist) restoreOrder(originalOrder);
      return;
    }

    if (!moved) return;
    const targetPosition = rows().indexOf(row);
    if (targetPosition === originalOrder.indexOf(row)) return;
    await persistReorder(row, targetPosition, originalOrder);
  }

  tbody.addEventListener("pointerdown", (event) => {
    const handle = event.target.closest(".drag-handle");
    if (!handle) return;
    const row = handle.closest("tr[data-video-id]");
    if (!row) return;
    if (event.pointerType === "mouse" && event.button !== 0) return;

    event.preventDefault();
    event.stopPropagation();

    const rect = row.getBoundingClientRect();
    const ghost = createDragGhost(row);
    ghost.style.width = `${Math.min(rect.width, 440)}px`;
    ghost.style.left = `${rect.left}px`;
    ghost.style.top = `${rect.top}px`;
    document.body.append(ghost);

    pointerDrag = {
      row,
      handle,
      pointerId: event.pointerId,
      offsetY: event.clientY - rect.top,
      originalOrder: rows(),
      moved: false,
      dropPlaylistId: null,
      ghost,
    };

    try {
      handle.setPointerCapture(event.pointerId);
    } catch (error) {
      // Pointer capture is best-effort.
    }

    row.classList.add("is-dragging");
    document.body.classList.add("is-reordering");
    window.addEventListener("pointermove", onPointerMove, { passive: false });
    window.addEventListener("pointerup", endPointer);
    window.addEventListener("pointercancel", endPointer);
  });

  // Keep mobile browsers from turning the gesture into a page scroll.
  document.addEventListener(
    "touchmove",
    (event) => {
      if (!pointerDrag) return;
      event.preventDefault();
    },
    { passive: false },
  );

  // -- bulk actions -------------------------------------------------------
  toolbar?.querySelectorAll("[data-bulk-action]").forEach((button) => {
    button.addEventListener("click", () => {
      const action = button.dataset.bulkAction;
      if (action === "remove") {
        void runBulkAction("remove", null);
      } else {
        openDestinationDialog(action);
      }
    });
  });

  destinationCancel?.addEventListener("click", () => closeDialog(destinationDialog));

  destinationOptions?.addEventListener("click", (event) => {
    const option = event.target.closest("[data-destination-playlist-id]");
    if (!option) return;
    const destinationId = option.dataset.destinationPlaylistId;
    const action = pendingBulkAction;
    closeDialog(destinationDialog);
    if (action) void runBulkAction(action, destinationId);
  });

  function openDestinationDialog(action) {
    if (!destinationDialog || !destinationOptions) return;
    if (selectedRows().length === 0) return;
    if (destinationOptions.querySelectorAll("[data-destination-playlist-id]").length === 0) {
      showError("No other playlists are available.");
      return;
    }
    pendingBulkAction = action;
    if (destinationTitle) {
      destinationTitle.textContent = action === "move" ? "Move to playlist" : "Copy to playlist";
    }
    openDialog(destinationDialog);
  }

  async function runBulkAction(action, destinationId) {
    const selected = selectedRows();
    if (bulkBusy || selected.length === 0) return;
    if (action !== "remove" && (!destinationId || destinationId === playlistId)) return;

    bulkBusy = true;
    setBulkButtonsDisabled(true);
    try {
      for (const row of selected) {
        const videoId = row.dataset.videoId;
        if (action === "copy") {
          await apiFetch(`/api/videos/${encode(videoId)}/copy`, {
            method: "POST",
            body: JSON.stringify({ to_playlist_id: destinationId }),
          });
        } else if (action === "move") {
          await apiFetch(`/api/videos/${encode(videoId)}/move`, {
            method: "POST",
            body: JSON.stringify({
              from_playlist_id: playlistId,
              to_playlist_id: destinationId,
            }),
          });
        } else {
          await apiFetch(`/api/playlists/${encode(playlistId)}/videos/${encode(videoId)}`, {
            method: "DELETE",
          });
        }
      }

      if (action === "remove") {
        selected.forEach((row) => removeRow(row));
        updateSidebarCount(playlistId, -selected.length);
        showSnackbar(`Removed ${selected.length} video${selected.length === 1 ? "" : "s"}.`);
      } else if (action === "move") {
        selected.forEach((row) => removeRow(row));
        updateSidebarCount(playlistId, -selected.length);
        updateSidebarCount(destinationId, selected.length);
        showSnackbar(`Moved ${selected.length} video${selected.length === 1 ? "" : "s"}.`);
      } else {
        updateSidebarCount(destinationId, selected.length);
        showSnackbar(`Copied ${selected.length} video${selected.length === 1 ? "" : "s"}.`);
      }
      clearSelection();
    } catch (error) {
      showError(error);
      window.setTimeout(() => window.location.reload(), 1200);
    } finally {
      bulkBusy = false;
      setBulkButtonsDisabled(false);
    }
  }

  // -- single-row remove action ------------------------------------------
  tbody.addEventListener("click", async (event) => {
    const button = event.target.closest('[data-row-action="remove"]');
    if (!button) return;
    const row = button.closest("tr[data-video-id]");
    if (!row) return;
    button.disabled = true;
    try {
      await apiFetch(
        `/api/playlists/${encode(playlistId)}/videos/${encode(row.dataset.videoId)}`,
        { method: "DELETE" },
      );
      removeRow(row);
      updateSidebarCount(playlistId, -1);
      showSnackbar("Removed from playlist.");
    } catch (error) {
      showError(error);
      window.setTimeout(() => window.location.reload(), 1200);
    } finally {
      button.disabled = false;
    }
  });

  updateEmptyState();
  updateSelection();
  // Notes are wired by the shared module; this call is a no-op for rows it
  // already initialised and picks up any row markup added later.
  initNoteFields(tbody);
}

const table = document.getElementById("playlist-table");
if (table) initPlaylistTable(table);
