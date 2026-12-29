(() => {
  const storageKey = "midnight-suki-theme";
  let storedTheme = null;
  try {
    storedTheme = localStorage.getItem(storageKey);
  } catch {
    // Theme switching still works when browser storage is unavailable.
  }
  let theme = storedTheme === "dark" ? "dark" : "light";

  document.documentElement.dataset.theme = theme;

  document.addEventListener("DOMContentLoaded", () => {
    const buttons = document.querySelectorAll("[data-theme-toggle]");

    document.querySelectorAll(".flash").forEach((flash) => {
      window.setTimeout(() => {
        flash.classList.add("flash-dismissed");
        window.setTimeout(() => flash.remove(), 250);
      }, 5000);
    });

    const updateButtons = () => {
      const nextTheme = theme === "dark" ? "light" : "dark";
      buttons.forEach((button) => {
        button.textContent = `${nextTheme.toUpperCase()} MODE`;
        button.setAttribute("aria-label", `Switch to ${nextTheme} mode`);
        button.setAttribute("aria-pressed", String(theme === "dark"));
      });
    };

    buttons.forEach((button) => {
      button.addEventListener("click", () => {
        theme = theme === "dark" ? "light" : "dark";
        const root = document.documentElement;
        root.classList.add("theme-transitioning");
        root.dataset.theme = theme;
        window.setTimeout(() => root.classList.remove("theme-transitioning"), 350);
        try {
          localStorage.setItem(storageKey, theme);
        } catch {
          // Keep the selected theme for this page even if it cannot be saved.
        }
        updateButtons();
      });
    });

    updateButtons();
  });
})();
