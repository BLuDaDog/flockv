// SPDX-License-Identifier: Apache-2.0
// Pre-paint theme & accent initializer for Enterprise Portal (strict CSP external script).
(() => {
  try {
    const rawTheme = window.localStorage ? window.localStorage.getItem("flock_ent_theme") : "";
    const theme = (rawTheme === "dark" || rawTheme === "light") ? rawTheme : "light";
    const rawAccent = window.localStorage ? window.localStorage.getItem("flock_ent_accent") : "";
    const accent = ["teal", "blue", "indigo", "emerald"].includes(rawAccent) ? rawAccent : "teal";
    document.documentElement.setAttribute("data-theme", theme);
    document.documentElement.setAttribute("data-accent", accent);
  } catch (_) {
    document.documentElement.setAttribute("data-theme", "light");
    document.documentElement.setAttribute("data-accent", "teal");
  }
})();
