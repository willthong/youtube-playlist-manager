import { apiFetch, showError } from "./app.js";

/** Longest note the API and the schema accept. */
export const NOTE_MAX_LENGTH = 1000;

/** Idle time before a typed note is saved. */
export const NOTE_DEBOUNCE_MS = 600;

const INITIALISED = "noteReady";

function statusElement(field) {
  return field.parentElement?.querySelector("[data-note-status]") || null;
}

function setStatus(field, message, state) {
  field.dataset.noteState = state;
  const status = statusElement(field);
  if (!status) return;
  status.textContent = message;
  if (state) {
    status.dataset.state = state;
  } else {
    delete status.dataset.state;
  }
}

/**
 * Wire one note field: debounced PUT to /api/videos/{id}/note, flushed on
 * blur or Enter. Never sends an unchanged note and never reloads the page.
 */
export function initNoteField(field) {
  const videoId = field.dataset.videoId;
  if (!videoId || field.dataset[INITIALISED] === "true") return;
  field.dataset[INITIALISED] = "true";

  let timer = 0;
  let saving = false;
  let queued = false;

  const value = () => String(field.value ?? "").slice(0, NOTE_MAX_LENGTH);
  const savedValue = () => field.dataset.noteSaved ?? "";
  const isDirty = () => value() !== savedValue();

  function schedule() {
    window.clearTimeout(timer);
    timer = window.setTimeout(() => {
      void save();
    }, NOTE_DEBOUNCE_MS);
  }

  async function save() {
    window.clearTimeout(timer);
    timer = 0;
    if (saving) {
      queued = true;
      return;
    }
    if (!isDirty()) return;

    const note = value();
    saving = true;
    setStatus(field, "Saving…", "saving");
    try {
      await apiFetch(`/api/videos/${encodeURIComponent(videoId)}/note`, {
        method: "PUT",
        body: JSON.stringify({ note }),
      });
      field.dataset.noteSaved = note;
      setStatus(field, "Saved", "saved");
    } catch (error) {
      setStatus(field, error.message || "Could not save the note.", "error");
      showError(error);
    } finally {
      saving = false;
      if (queued) {
        queued = false;
        if (isDirty()) void save();
      }
    }
  }

  field.addEventListener("input", () => {
    if (field.value.length > NOTE_MAX_LENGTH) {
      field.value = field.value.slice(0, NOTE_MAX_LENGTH);
    }
    setStatus(field, "", "");
    schedule();
  });

  field.addEventListener("blur", () => {
    void save();
  });

  field.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void save();
    }
  });

  return { flush: save };
}

/** Wire every ``[data-note-input]`` below ``root``, including new rows. */
export function initNoteFields(root = document) {
  root.querySelectorAll?.("[data-note-input]").forEach(initNoteField);
}

function whenReady(callback) {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", callback, { once: true });
  } else {
    callback();
  }
}

whenReady(() => initNoteFields());
