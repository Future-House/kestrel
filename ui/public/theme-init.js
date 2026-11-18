// Apply the saved/system theme before first paint (avoids a light->dark flash).
// Same key and logic as the vendored Feathers ThemeProvider (storageKey "kestrel-ui-theme").
(function () {
  try {
    var t = localStorage.getItem('kestrel-ui-theme') || 'system';
    if (t === 'system') {
      t = window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
    }
    document.documentElement.classList.add(t === 'dark' ? 'dark' : 'light');
  } catch (e) {
    /* storage unavailable: ThemeProvider will apply the theme after mount */
  }
})();
