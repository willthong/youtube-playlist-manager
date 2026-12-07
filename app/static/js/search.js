import { apiFetch, showError } from "./app.js";
import { NOTE_MAX_LENGTH, initNoteFields } from "./notes.js";

const FILTER_NAMES = ["q", "playlist_id", "has_note", "status"];

const form = document.getElementById("search-filters");
const output = document.getElementById("search-output");
const count = document.getElementById("search-count");
const submit = form?.querySelector(".filter-submit");

function encode(value) {
  return encodeURIComponent(String(value));
}

function formatDuration(seconds) {
  if (seconds === null || seconds === undefined) return "—";
  const total = Math.max(0, Math.trunc(Number(seconds)) || 0);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const remainder = total % 60;
  const pad = (value) => String(value).padStart(2, "0");
  return hours ? `${hours}:${pad(minutes)}:${pad(remainder)}` : `${minutes}:${pad(remainder)}`;
}

function playlistTitles() {
  const titles = new Map();
  form?.querySelectorAll('select[name="playlist_id"] option').forEach((option) => {
    if (option.value) titles.set(option.value, option.textContent.trim());
  });
  return titles;
}

function cell(className, text) {
  const element = document.createElement("td");
  if (className) element.className = className;
  element.textContent = text;
  return element;
}

function buildNoteCell(video) {
  const noteCell = document.createElement("td");
  noteCell.className = "video-note";
  noteCell.dataset.label = "Note";

  const field = document.createElement("textarea");
  field.className = "note-input";
  field.name = "note";
  field.rows = 1;
  field.maxLength = NOTE_MAX_LENGTH;
  field.draggable = false;
  field.setAttribute("aria-label", `Note for ${video.title || "Untitled video"}`);
  field.dataset.noteInput = "";
  field.dataset.videoId = video.id;
  field.dataset.noteSaved = video.note ?? "";
  field.value = video.note ?? "";

  const status = document.createElement("span");
  status.className = "note-status";
  status.dataset.noteStatus = "";
  status.setAttribute("aria-live", "polite");

  noteCell.append(field, status);
  return noteCell;
}

function buildMembershipCell(video, titles) {
  const membershipCell = document.createElement("td");
  membershipCell.className = "video-memberships";
  membershipCell.dataset.label = "Playlists";
  const playlistIds = video.playlist_ids || [];

  if (playlistIds.length === 0) {
    const none = document.createElement("span");
    none.className = "membership-none";
    none.textContent = "No playlists";
    membershipCell.append(none);
    return membershipCell;
  }

  playlistIds.forEach((playlistId, index) => {
    if (index > 0) membershipCell.append(document.createTextNode(", "));
    const link = document.createElement("a");
    link.className = "membership-link";
    link.href = `/playlists/${encode(playlistId)}`;
    link.dataset.playlistId = playlistId;
    link.textContent = titles.get(playlistId) || playlistId;
    membershipCell.append(link);
  });
  return membershipCell;
}

function buildThumbCell(video) {
  const thumbCell = document.createElement("td");
  thumbCell.className = "col-thumb";

  const link = document.createElement("a");
  link.className = "video-thumb-link";
  link.href = video.watch_url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  link.tabIndex = -1;
  link.setAttribute("aria-hidden", "true");
  link.draggable = false;

  const frame = document.createElement("span");
  frame.className = "video-thumb";
  const image = document.createElement("img");
  image.src = video.thumbnail_url;
  image.alt = "";
  image.loading = "lazy";
  image.decoding = "async";
  image.draggable = false;
  frame.append(image);
  link.append(frame);
  thumbCell.append(link);
  return thumbCell;
}

function buildTitleCell(video) {
  const titleCell = document.createElement("td");
  titleCell.className = "video-title";

  const link = document.createElement("a");
  link.className = "video-title-link";
  link.href = video.watch_url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  link.draggable = false;

  if (video.status === "unavailable") {
    const prefix = document.createElement("span");
    prefix.className = "deleted-prefix";
    prefix.textContent = "[Deleted]";
    link.append(prefix, document.createTextNode(" "));
  }
  link.append(document.createTextNode(video.title || "Untitled video"));
  titleCell.append(link);
  return titleCell;
}

function buildRow(video, titles) {
  const row = document.createElement("tr");
  row.className = "video-row";
  if (video.status === "unavailable") row.classList.add("is-unavailable");
  row.dataset.videoId = video.id;

  row.append(
    buildThumbCell(video),
    buildTitleCell(video),
    cell("video-channel", video.channel || ""),
    cell("video-duration", formatDuration(video.duration)),
    buildNoteCell(video),
    buildMembershipCell(video, titles),
  );
  return row;
}

function buildTable(videos) {
  const wrapper = document.createElement("div");
  wrapper.className = "table-scroll";

  const table = document.createElement("table");
  table.id = "search-table";
  table.className = "playlist-table data-table";
  table.setAttribute("aria-label", "Search results");

  const head = document.createElement("thead");
  const headRow = document.createElement("tr");
  for (const heading of ["Thumb", "Title", "Channel", "Duration", "Note", "Playlists"]) {
    const th = document.createElement("th");
    th.scope = "col";
    if (heading === "Thumb") th.className = "col-thumb";
    th.textContent = heading;
    headRow.append(th);
  }
  head.append(headRow);

  const body = document.createElement("tbody");
  body.id = "search-results-body";
  const titles = playlistTitles();
  videos.forEach((video) => body.append(buildRow(video, titles)));

  table.append(head, body);
  wrapper.append(table);
  return wrapper;
}

function buildEmpty() {
  const empty = document.createElement("p");
  empty.id = "search-empty";
  empty.className = "results-empty";
  empty.textContent =
    "No videos match these filters. Try a broader search, or press Sync now to import your playlists.";
  return empty;
}

function renderResults(payload) {
  const videos = payload.videos || [];
  if (count) {
    count.textContent = `${payload.count} video${payload.count === 1 ? "" : "s"}`;
    count.dataset.count = String(payload.count);
  }
  output.replaceChildren(videos.length ? buildTable(videos) : buildEmpty());
  initNoteFields(output);
}

function currentParams() {
  const params = new URLSearchParams();
  for (const name of FILTER_NAMES) {
    const field = form.elements.namedItem(name);
    const value = String(field?.value ?? "").trim();
    if (value) params.set(name, value);
  }
  return params;
}

function setBusy(busy) {
  if (submit) submit.disabled = busy;
  output?.setAttribute("aria-busy", busy ? "true" : "false");
}

async function applyFilters() {
  if (!form || !output) return;
  const params = currentParams();
  setBusy(true);
  try {
    const payload = await apiFetch(`/api/search?${params.toString()}`);
    renderResults(payload);
    const url = new URL(window.location.href);
    url.search = params.toString();
    window.history.replaceState({}, "", url);
  } catch (error) {
    showError(error);
  } finally {
    setBusy(false);
  }
}

if (form && output) {
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    void applyFilters();
  });

  form.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && event.target instanceof HTMLInputElement) {
      event.preventDefault();
      void applyFilters();
    }
  });
}
