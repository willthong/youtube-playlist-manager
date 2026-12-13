import "@material/web/dialog/dialog.js";
import "@material/web/button/filled-button.js";
import "@material/web/button/filled-tonal-button.js";
import "@material/web/button/text-button.js";
import "@material/web/textfield/outlined-text-field.js";
import "@material/web/progress/circular-progress.js";

import "./theme.js";

const SNACKBAR_TIMEOUT_MS = 5000;
const APP_ERROR_BANNER_ID = "app-error-banner";

let snackbarTimer = 0;

export class ApiError extends Error {
  constructor(message, status, payload) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.payload = payload;
  }
}

/**
 * Fetch JSON and turn a structured API error into a thrown ApiError.
 * Shared by the playlist table, notes and sync UI.
 */
export async function apiFetch(url, options = {}) {
  const { headers, ...rest } = options;
  const response = await fetch(url, {
    ...rest,
    headers: {
      Accept: "application/json",
      ...(rest.body ? { "Content-Type": "application/json" } : {}),
      ...headers,
    },
  });

  let payload = null;
  if ((response.headers.get("content-type") || "").includes("application/json")) {
    try {
      payload = await response.json();
    } catch {
      payload = null;
    }
  }

  if (!response.ok) {
    const message = payload?.message || `Request failed (${response.status})`;
    const error = new ApiError(message, response.status, payload);
    const authUrl = response.status === 401 ? payload?.details?.auth_url : null;
    if (authUrl) {
      const target = new URL(authUrl, window.location.origin);
      if (target.origin === window.location.origin) {
        target.searchParams.set(
          "next",
          window.location.pathname + window.location.search,
        );
        error.redirecting = true;
        window.location.assign(target.href);
      }
    }
    throw error;
  }

  // A successful action is the moment to reconcile the UI with reality.
  clearAppError();
  return payload;
}

export function showSnackbar(message, { tone = "info", timeout = SNACKBAR_TIMEOUT_MS } = {}) {
  const snackbar = document.getElementById("snackbar");
  if (!snackbar) return;

  if (tone !== "error") clearAppError();
  window.clearTimeout(snackbarTimer);
  snackbar.textContent = message;
  snackbar.dataset.tone = tone;
  snackbar.hidden = false;
  if (timeout) {
    snackbarTimer = window.setTimeout(() => {
      snackbar.hidden = true;
    }, timeout);
  }
}

function errorDetail(error) {
  const payload = error && typeof error === "object" ? error.payload : null;
  const details = payload?.details;
  if (!details || typeof details !== "object") return "";

  const parts = [];
  if (details.quota) parts.push("YouTube quota exhausted");
  if (details.youtube_status) parts.push(String(details.youtube_status));

  const errors = Array.isArray(details.detail) ? details.detail : [];
  for (const item of errors) {
    if (!item || typeof item !== "object") continue;
    const reason = item.reason ? String(item.reason) : "";
    const message = item.message ? String(item.message) : "";
    if (reason && !parts.includes(reason)) parts.push(reason);
    if (message && message !== payload.message && !parts.includes(message)) {
      parts.push(message);
    }
  }

  if (details.rollback?.error) {
    parts.push(`rollback failed: ${details.rollback.error}`);
  }
  return parts.join(" — ");
}

/** Show a non-blocking app-level error banner (never a full-page error). */
export function showAppError(message) {
  const banner = document.getElementById(APP_ERROR_BANNER_ID);
  if (!banner) return;
  const text = banner.querySelector("[data-app-error-message]");
  if (text) {
    text.textContent = message;
  } else {
    banner.textContent = message;
  }
  banner.hidden = false;
}

export function clearAppError() {
  const banner = document.getElementById(APP_ERROR_BANNER_ID);
  if (!banner) return;
  const text = banner.querySelector("[data-app-error-message]");
  if (text) text.textContent = "";
  banner.hidden = true;
}

export function showError(errorOrMessage) {
  if (errorOrMessage?.redirecting) return;
  const message =
    (typeof errorOrMessage === "string" ? errorOrMessage : errorOrMessage?.message) ||
    "Something went wrong.";
  const detail = typeof errorOrMessage === "string" ? "" : errorDetail(errorOrMessage);
  showAppError(detail && !message.includes(detail) ? `${message} (${detail})` : message);
}

export function showBanner(elementOrSelector, message) {
  const banner = resolveElement(elementOrSelector);
  if (!banner) return;
  banner.textContent = message;
  banner.hidden = false;
}

export function clearBanner(elementOrSelector) {
  const banner = resolveElement(elementOrSelector);
  if (!banner) return;
  banner.textContent = "";
  banner.hidden = true;
}

export function formatTimestamp(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(date);
}

function resolveElement(elementOrSelector) {
  if (!elementOrSelector) return null;
  if (typeof elementOrSelector === "string") {
    return document.querySelector(elementOrSelector);
  }
  return elementOrSelector;
}

function setLastSync(value) {
  const lastSync = document.getElementById("last-sync");
  if (!lastSync) return;

  lastSync.dataset.iso = value || "";
  lastSync.replaceChildren();
  if (!value) {
    lastSync.textContent = "Never synced";
    return;
  }

  lastSync.append(document.createTextNode("Last sync: "));
  const time = document.createElement("time");
  time.dateTime = value;
  time.textContent = formatTimestamp(value);
  lastSync.append(time);
}

export function openDialog(dialog) {
  if (typeof dialog.show === "function") {
    dialog.show();
  } else {
    dialog.open = true;
  }
}

export function closeDialog(dialog) {
  if (typeof dialog.close === "function") {
    dialog.close();
  } else {
    dialog.open = false;
  }
}

function setFieldError(message) {
  const error = document.getElementById("new-playlist-error");
  if (!error) return;
  error.textContent = message || "";
  error.hidden = !message;
}

function initNewPlaylistDialog() {
  const dialog = document.getElementById("new-playlist-dialog");
  const form = document.getElementById("new-playlist-form");
  const titleField = document.getElementById("new-playlist-title");
  const createButton = document.getElementById("new-playlist-create");
  const cancelButton = document.getElementById("new-playlist-cancel");
  if (!dialog || !form || !titleField || !createButton) return;

  const open = () => {
    form.reset();
    titleField.value = "";
    setFieldError("");
    createButton.disabled = false;
    createButton.textContent = "Create";
    openDialog(dialog);
    window.requestAnimationFrame(() => titleField.focus?.());
  };

  document.getElementById("new-playlist-button")?.addEventListener("click", open);
  document.querySelectorAll("[data-open-new-playlist]").forEach((button) => {
    button.addEventListener("click", open);
  });

  cancelButton?.addEventListener("click", () => closeDialog(dialog));

  createButton.addEventListener("click", (event) => {
    event.preventDefault();
    form.requestSubmit();
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const title = (titleField.value || "").trim();
    if (!title) {
      setFieldError("Enter a playlist title.");
      titleField.focus?.();
      return;
    }

    setFieldError("");
    createButton.disabled = true;
    createButton.textContent = "Creating…";
    try {
      const created = await apiFetch(
        document.body.dataset.createPlaylistUrl || "/api/playlists",
        { method: "POST", body: JSON.stringify({ title }) },
      );
      closeDialog(dialog);
      showSnackbar(`Created “${created?.title || title}”.`);
      window.location.reload();
    } catch (error) {
      setFieldError(error.message);
      showError(error);
    } finally {
      createButton.disabled = false;
      createButton.textContent = "Create";
    }
  });
}

function initSyncButton() {
  const button = document.getElementById("sync-button");
  const label = document.getElementById("sync-label");
  const progress = document.getElementById("sync-progress");
  if (!button) return;

  const setBusy = (busy) => {
    button.disabled = busy;
    if (label) label.textContent = busy ? "Syncing…" : "Sync now";
    if (progress) progress.hidden = !busy;
  };

  button.addEventListener("click", async () => {
    if (button.disabled) return;
    setBusy(true);
    try {
      const summary = await apiFetch(document.body.dataset.syncUrl || "/api/sync", {
        method: "POST",
      });
      setLastSync(summary?.last_sync_at);
      const skipped = summary?.skipped_playlists || [];
      if (skipped.length > 0) {
        console.warn("[sync] skipped playlists", skipped);
        showSnackbar(
          `Sync complete; ${skipped.length} playlist(s) skipped. See the sync panel.`,
        );
      } else {
        showSnackbar("Sync complete.");
      }
      document.dispatchEvent(new CustomEvent("app:sync-complete", { detail: summary }));
      if (document.body.dataset.reloadAfterSync === "true") {
        window.setTimeout(() => window.location.reload(), 400);
      }
    } catch (error) {
      showError(error);
    } finally {
      setBusy(false);
    }
  });
}

function initAppErrorBanner() {
  document.getElementById("app-error-dismiss")?.addEventListener("click", clearAppError);
}

function initSearchForm() {
  const form = document.getElementById("global-search-form");
  const input = document.getElementById("global-search-input");
  if (!form || !input) return;

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const target = new URL(form.action, window.location.href);
    const q = (input.value || "").trim();
    if (q) {
      target.searchParams.set("q", q);
    } else {
      target.searchParams.delete("q");
    }
    window.location.assign(target.toString());
  });
}

function initPlaylistVisibility() {
  const section = document.getElementById("hidden-playlists");
  const visibleList = document.getElementById("visible-playlist-list");
  const hiddenList = document.getElementById("hidden-playlist-list");
  const count = document.getElementById("hidden-playlist-count");
  const empty = document.getElementById("playlist-nav-empty");
  if (!section || !visibleList || !hiddenList) return;

  const itemsIn = (list) => [...list.querySelectorAll("[data-playlist-item]")];

  function updateState() {
    const hiddenCount = itemsIn(hiddenList).length;
    section.hidden = hiddenCount === 0;
    if (count) count.textContent = String(hiddenCount);
    if (!empty) return;
    const visibleCount = itemsIn(visibleList).length;
    empty.hidden = visibleCount > 0;
    if (visibleCount === 0) {
      empty.textContent = hiddenCount > 0 ? "No visible playlists." : "No playlists yet.";
    }
  }

  document.addEventListener("click", async (event) => {
    const button = event.target.closest?.("[data-playlist-visibility-toggle]");
    if (!button) return;
    const item = button.closest("[data-playlist-item]");
    if (!item) return;

    event.preventDefault();
    const hidden = item.dataset.hidden !== "true";
    const title = item.dataset.playlistTitle || "playlist";
    const label = `${hidden ? "Unhide" : "Hide"} playlist ${title}`;
    button.disabled = true;
    try {
      await apiFetch(`/api/playlists/${encodeURIComponent(item.dataset.playlistId)}/hidden`, {
        method: "PUT",
        body: JSON.stringify({ hidden }),
      });
      (hidden ? hiddenList : visibleList).append(item);
      item.dataset.hidden = String(hidden);
      button.dataset.hidden = String(hidden);
      button.setAttribute("aria-label", label);
      button.title = label;
      if (hidden) section.open = true;
      updateState();
      scheduleTitleTruncationRefresh();
      showSnackbar(hidden ? `Hid “${title}”.` : `Unhid “${title}”.`);
    } catch (error) {
      showError(error);
    } finally {
      button.disabled = false;
    }
  });

  updateState();
}

const TRUNCATED_TITLE_CLASS = "is-truncated";

let titleMeasureFrame = 0;

/**
 * Flag each playlist title whose text overflows its column.
 *
 * The flagged wrapper lets CSS fade only the overflowing text and paint the
 * ellipsis outside the masked inner span. The DOM text is never changed.
 */
export function refreshPlaylistTitleTruncation() {
  document.querySelectorAll(".playlist-title").forEach((title) => {
    const text = title.querySelector(".playlist-title-text");
    if (!text) return;
    title.classList.toggle(TRUNCATED_TITLE_CLASS, text.scrollWidth > text.clientWidth);
  });
}

function scheduleTitleTruncationRefresh() {
  if (titleMeasureFrame) return;
  titleMeasureFrame = window.requestAnimationFrame(() => {
    titleMeasureFrame = 0;
    refreshPlaylistTitleTruncation();
  });
}

function initPlaylistTitleTruncation() {
  refreshPlaylistTitleTruncation();
  window.addEventListener("resize", scheduleTitleTruncationRefresh);
  document
    .getElementById("hidden-playlists")
    ?.addEventListener("toggle", scheduleTitleTruncationRefresh);
}

export const App = {
  apiFetch,
  clearAppError,
  clearBanner,
  closeDialog,
  formatTimestamp,
  openDialog,
  showAppError,
  showBanner,
  showError,
  showSnackbar,
};

window.App = App;
initAppErrorBanner();
initNewPlaylistDialog();
initSyncButton();
initSearchForm();
initPlaylistVisibility();
initPlaylistTitleTruncation();
