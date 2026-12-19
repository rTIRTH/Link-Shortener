/* Unshorten page: the Copy button next to the original link. */
(function () {
  'use strict';

  var button = document.getElementById('us-copy');
  var box = button ? document.getElementById(button.getAttribute('data-copy-from')) : null;
  if (!button || !box) return;

  var DATA = {};
  try { DATA = JSON.parse(document.getElementById('i18n-data').textContent) || {}; } catch (e) { DATA = {}; }
  var UI = DATA.ui || {};

  var status = document.getElementById('us-status');
  var label = button.querySelector('span') || button; // the words, so the icon stays
  var original = label.textContent;
  var timer = null;

  function select() {
    var range = document.createRange();
    range.selectNodeContents(box);
    var selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  }

  // Copy: the modern clipboard where allowed, otherwise select the text and use the old way.
  function copyText(value) {
    if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(value);
    return new Promise(function (resolve, reject) {
      select();
      try { document.execCommand('copy') ? resolve() : reject(new Error('copy failed')); } catch (e) { reject(e); }
    });
  }

  button.addEventListener('click', function () {
    copyText(box.textContent.trim()).then(function () {
      label.textContent = UI.share_copied || 'Copied!';
      if (status) status.hidden = true;
      clearTimeout(timer);
      timer = setTimeout(function () { label.textContent = original; }, 2200);
    }, function () {
      select(); // the person can press Ctrl+C themselves
      if (status) {
        status.textContent = UI.share_copy_failed || 'Could not copy automatically. Select the link and copy it.';
        status.hidden = false;
      }
    });
  });
})();
