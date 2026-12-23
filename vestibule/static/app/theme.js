// Before the first paint, so the page never flashes in the wrong theme.
(() => {
  const root = document.documentElement, dark = matchMedia("(prefers-color-scheme: dark)");
  const set = () => { root.dataset.theme = localStorage.getItem("theme") || (dark.matches ? "dark" : "light"); };
  set();
  dark.addEventListener("change", set);
  addEventListener("themechange", set);
})();
