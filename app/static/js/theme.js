const THEME_STORAGE_KEY = "ytpm-theme";
const THEME_ATTRIBUTE = "data-theme";

function applyTheme(theme) {
  document.documentElement.setAttribute(THEME_ATTRIBUTE, theme);
}

const themeToggle = document.querySelector("[data-theme-toggle]");
if (themeToggle) {
  themeToggle.checked = document.documentElement.getAttribute(THEME_ATTRIBUTE) === "dark";

  themeToggle.addEventListener("change", () => {
    const theme = themeToggle.checked ? "dark" : "light";
    applyTheme(theme);
    try {
      localStorage.setItem(THEME_STORAGE_KEY, theme);
    } catch {
      // Storage may be unavailable; the theme still applies for this page.
    }
  });
}
