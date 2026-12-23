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
  var root = document.documentElement;

  function paint() {
    var colour = getComputedStyle(root).getPropertyValue('--card').trim();
    if (colour && meta) meta.setAttribute('content', colour);
  }

  if (meta) {
    paint();
    new MutationObserver(paint).observe(root, { attributes: true, attributeFilter: ['data-theme', 'data-scheme'] });
    if (window.matchMedia) {
      var dark = window.matchMedia('(prefers-color-scheme: dark)');
      if (dark.addEventListener) dark.addEventListener('change', paint);
    }
  }

  // ---- the "Install app" button on the start page and the login page ----
  // Chrome and Edge (phone or computer) hand over their own install box: one tap. Where they do not
  // (iPhone, or an Android browser that stays quiet) the button opens a box with the steps instead.
  var row = document.getElementById('install-row');
  var button = document.getElementById('install-app');
  var dialog = document.getElementById('install-dialog');
  if (row && button && dialog) {
    var standalone = (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches) ||
      window.navigator.standalone === true;
    var agent = navigator.userAgent || '';
    var ios = /iPad|iPhone|iPod/.test(agent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
    var android = /Android/i.test(agent);
    var saved = null; // the browser's own install box, kept until the button is pressed

    if (!standalone && (ios || android)) row.hidden = false; // on a phone the button always helps
    window.addEventListener('beforeinstallprompt', function (event) {
      event.preventDefault();
      saved = event;
      if (!standalone) row.hidden = false;
    });
    window.addEventListener('appinstalled', function () {
      saved = null;
      row.hidden = true;
    });

    var steps = function () {
      document.getElementById('install-ios').hidden = !ios;
      document.getElementById('install-android').hidden = ios;
      if (typeof dialog.showModal === 'function') dialog.showModal(); else dialog.setAttribute('open', '');
    };
    var close = function () {
      if (typeof dialog.close === 'function') dialog.close(); else dialog.removeAttribute('open');
    };

    button.addEventListener('click', function () {
      if (!saved) { steps(); return; }
      var offer = saved;
      saved = null; // the browser lets one box be shown once; the steps are the fallback after that
      offer.prompt();
      if (offer.userChoice) offer.userChoice.then(function (choice) {
        if (choice && choice.outcome === 'accepted') row.hidden = true;
      });
    });
    document.getElementById('install-close').addEventListener('click', close);
    dialog.addEventListener('click', function (event) { if (event.target === dialog) close(); });
  }
})();
