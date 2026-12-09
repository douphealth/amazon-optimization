/* The saved light or dark theme, applied before the page paints. A file rather than an inline script, so the
   Content-Security-Policy can refuse every inline script. */
try { var t = localStorage.getItem("ace-theme"); if (t) document.documentElement.dataset.theme = t; } catch (e) {}
