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
    cell.colSpan = 7;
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

  function setBulkButtonsDisabled(disabled) {
    toolbar?.querySelectorAll("button").forEach((button) => {
      button.disabled = disabled;
    });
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

  // -- reorder within the table ------------------------------------------
  tbody.addEventListener("dragstart", (event) => {
    // Selecting text inside a note must not start a row reorder.
    if (event.target.closest("[data-note-input]")) {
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
      event.dataTransfer.effectAllowed = "copyMove";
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

  tbody.addEventListener("drop", async (event) => {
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

    withoutSource.splice(targetPosition, 0, source);
    const anchor = emptyRow || null;
    withoutSource.forEach((row) => tbody.insertBefore(row, anchor));
    renumberRows();
    updateEmptyState();

    reorderBusy = true;
    try {
      await apiFetch(
        `/api/playlists/${encode(playlistId)}/videos/${encode(source.dataset.videoId)}`,
        { method: "PATCH", body: JSON.stringify({ position: targetPosition }) },
      );
      showSnackbar(`Moved to position ${targetPosition + 1}.`);
    } catch (error) {
      originalOrder
        .filter((row) => row.isConnected)
        .forEach((row) => tbody.insertBefore(row, anchor));
      renumberRows();
      updateEmptyState();
      showError(error.message);
    } finally {
      reorderBusy = false;
    }
  });

  // -- drag onto a sidebar playlist --------------------------------------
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
      const effect = event.shiftKey ? "move" : "copy";
      if (event.dataTransfer) event.dataTransfer.dropEffect = effect;
      clearDropTargets();
      clearDropIndicators();
      link.classList.add("is-drop-target");
      link.dataset.dropEffect = effect;
    });

    link.addEventListener("dragleave", (event) => {
      if (link.contains(event.relatedTarget)) return;
      link.classList.remove("is-drop-target");
      link.removeAttribute("data-drop-effect");
    });

    link.addEventListener("drop", async (event) => {
      event.preventDefault();
      event.stopPropagation();
      const state = dragState;
      const targetPlaylistId = link.dataset.playlistId;
      const move = event.shiftKey;
      clearDropTargets();
      clearDropIndicators();
      if (!state || !targetPlaylistId || targetPlaylistId === playlistId) return;

      const videoId = state.row.dataset.videoId;
      try {
        if (move) {
          await apiFetch(`/api/videos/${encode(videoId)}/move`, {
            method: "POST",
            body: JSON.stringify({
              from_playlist_id: playlistId,
              to_playlist_id: targetPlaylistId,
            }),
          });
          removeRow(state.row);
          updateSidebarCount(playlistId, -1);
          updateSidebarCount(targetPlaylistId, 1);
          showSnackbar("Moved to playlist.");
        } else {
          await apiFetch(`/api/videos/${encode(videoId)}/copy`, {
            method: "POST",
            body: JSON.stringify({ to_playlist_id: targetPlaylistId }),
          });
          updateSidebarCount(targetPlaylistId, 1);
          showSnackbar("Copied to playlist.");
        }
      } catch (error) {
        showError(error.message);
      }
    });
  });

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
      showError(error.message);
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
      showError(error.message);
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
