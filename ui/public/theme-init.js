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

  var root = document.documentElement;
  var favicon = document.querySelector('link[rel="icon"]');
  function updateFavicon() {
    if (favicon) favicon.href = root.classList.contains('dark') ? '/kestrel.svg' : '/kestrel-light.svg';
  }
  updateFavicon();
  new MutationObserver(updateFavicon).observe(root, { attributes: true, attributeFilter: ['class'] });

  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', function (event) {
    try {
      if ((localStorage.getItem('kestrel-ui-theme') || 'system') !== 'system') return;
      root.classList.remove('light', 'dark');
      root.classList.add(event.matches ? 'dark' : 'light');
    } catch (e) {
      /* storage unavailable */
    }
  });
})();
