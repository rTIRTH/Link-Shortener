/* Install on a phone: starts the small service worker (it only shows an offline page), keeps the
   phone's toolbar colour in step with the page colours, and runs the "Get the app" bar and menu item. */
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

  // ---- "Get the app": the bar on a phone, and the item in the menu ----
  // Chrome and Edge hand over their own install box (one tap). Where they do not (an iPhone, or an
  // Android browser that stays quiet) the same buttons open a box with the steps instead.
  var dialog = document.getElementById('install-dialog');
  var bar = document.getElementById('app-bar');
  var menuItem = document.getElementById('app-menu-get');
  if (dialog) {
    var standalone = (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches) ||
      window.navigator.standalone === true;
    var agent = navigator.userAgent || '';
    var ios = /iPad|iPhone|iPod/.test(agent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
    var android = /Android/i.test(agent);
    var phone = (ios || android) && window.matchMedia && window.matchMedia('(max-width: 820px)').matches;
    var saved = null; // the browser's own install box, kept until a button is pressed
    var KEY = 'ls-app-bar-until';
    var MONTH = 30 * 24 * 3600 * 1000;

    var quiet = function () {
      try { return Number(localStorage.getItem(KEY)) > Date.now(); } catch (e) { return false; }
    };
    var mute = function () {
      try { localStorage.setItem(KEY, String(Date.now() + MONTH)); } catch (e) { /* private mode: it shows again */ }
    };

    var refresh = function () {
      var can = !standalone && (saved !== null || ios || android);
      if (menuItem) menuItem.hidden = !can;
      var show = !!bar && phone && can && !quiet();
      if (bar) bar.hidden = !show;
      document.body.classList.toggle('has-app-bar', show);
    };

    var steps = function () {
      document.getElementById('install-ios').hidden = !ios;
      document.getElementById('install-android').hidden = ios;
      if (typeof dialog.showModal === 'function') dialog.showModal(); else dialog.setAttribute('open', '');
    };
    var close = function () {
      if (typeof dialog.close === 'function') dialog.close(); else dialog.removeAttribute('open');
    };
    var get = function () {
      if (!saved) { steps(); return; }
      var offer = saved;
      saved = null; // the browser lets one box be shown once; the steps are the fallback after that
      offer.prompt();
      if (offer.userChoice) offer.userChoice.then(function (choice) {
        if (choice && choice.outcome === 'accepted') refresh();
      });
    };

    window.addEventListener('beforeinstallprompt', function (event) {
      event.preventDefault();
      saved = event;
      refresh();
    });
    window.addEventListener('appinstalled', function () { saved = null; standalone = true; refresh(); });

    if (bar) {
      document.getElementById('app-bar-get').addEventListener('click', get);
      document.getElementById('app-bar-close').addEventListener('click', function () { mute(); refresh(); });
    }
    if (menuItem) menuItem.addEventListener('click', function () {
      var menu = document.getElementById('usermenu');
      if (menu) menu.open = false;
      get();
    });
    document.getElementById('install-close').addEventListener('click', close);
    dialog.addEventListener('click', function (event) { if (event.target === dialog) close(); });
    refresh();
  }
})();
