/* Dark-first dashboard, with explicit persistent light/dark choice before first paint. */
var t = "dark";
try { var saved = localStorage.getItem("ace-theme"); if (saved === "light" || saved === "dark") t = saved; } catch (e) {}
document.documentElement.dataset.theme = t;
var themeMeta = document.querySelector('meta[name="theme-color"]');
if (themeMeta) themeMeta.setAttribute("content", t === "dark" ? "#09090c" : "#f5f4fa");
