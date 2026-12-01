// Runs before first paint so a saved theme never flashes.
try {
  var t = JSON.parse(localStorage.getItem("eiaop-ui") || "{}");
  var mode = (t.state && t.state.theme) || "system";
  var dark = mode === "dark" || (mode === "system" && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.classList.toggle("dark", dark);
} catch (e) {}
