/* Install on a phone: starts the small service worker (it only shows an offline page) and keeps the
   phone's toolbar colour in step with the colours of the page (light, dark and the colour schemes). */
(function () {
  'use strict';

  if ('serviceWorker' in navigator) {
    window.addEventListener('load', function () {
      navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(function () {
        /* not allowed here (for example plain http): the site works the same without it */
      });
    });
  }

  var meta = document.querySelector('meta[name="theme-color"]');
  if (!meta) return;
  var root = document.documentElement;

  function paint() {
    var colour = getComputedStyle(root).getPropertyValue('--card').trim();
    if (colour) meta.setAttribute('content', colour);
  }

  paint();
  new MutationObserver(paint).observe(root, { attributes: true, attributeFilter: ['data-theme', 'data-scheme'] });
  if (window.matchMedia) {
    var dark = window.matchMedia('(prefers-color-scheme: dark)');
    if (dark.addEventListener) dark.addEventListener('change', paint);
  }
})();
