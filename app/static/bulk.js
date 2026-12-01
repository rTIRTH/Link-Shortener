/* Bulk pages.
 *
 * (1) The Bulk page: pick links ("Select all", a count), then "Edit selected" wakes up.
 *
 * (2) The editing page. At the top, "the same for all": every setting has a "Change this" box, and
 *     its choices stay switched off (and are not sent) until it is ticked. Below, one card per link.
 *       - Ticking a top setting fills in the matching box on every card at once, so the result is
 *         visible before saving. Unticking puts the cards back as they were.
 *       - A box someone has changed by hand on a card is remembered (touched_<id>) and is never
 *         overwritten by the top: what is typed on a card always wins. The server follows the same rule.
 *       - Start and end use the browser's own date-and-time boxes, shown in the visitor's time; the exact
 *         moment (UTC) travels in a hidden box next to each, which is what the server reads.
 *       - Saving asks "This will change N links. Continue?" when anything at the top is ticked.
 * Without JavaScript both pages still work: the server only looks at what is ticked.
 */
(function () {
  'use strict';

  var DATA = {};
  try { DATA = JSON.parse(document.getElementById('i18n-data').textContent) || {}; } catch (e) { DATA = {}; }
  var DIGITS = DATA.digits || '';   // Hindi / Gujarati show their own digits; '' = keep 0-9
  function nd(value) {
    var text = String(value);
    return DIGITS ? text.replace(/[0-9]/g, function (c) { return DIGITS.charAt(+c); }) : text;
  }
  function say(template, n) { return String(template || '').replace('{n}', nd(n)); }
  function all(root, selector) { return Array.prototype.slice.call(root.querySelectorAll(selector)); }

  /* ---------- (1) the Bulk page: pick the links ---------- */
  (function () {
    var form = document.getElementById('pick-form');
    if (!form) return;
    var locked = form.getAttribute('data-locked') === '1';
    var max = parseInt(form.getAttribute('data-max'), 10) || 200;
    var picks = all(form, '.bulk-pick');
    var every = document.getElementById('bulk-all');
    var count = document.getElementById('bulk-count');
    var go = document.getElementById('pick-go');

    function sync() {
      var n = picks.filter(function (c) { return c.checked; }).length;
      if (count) {
        count.textContent = n > max ? say(form.getAttribute('data-toomany'), max)
          : say(form.getAttribute(n === 1 ? 'data-one' : 'data-many'), n);
        count.classList.toggle('over', n > max);
      }
      if (every) {
        every.checked = n > 0 && n === picks.length;
        every.indeterminate = n > 0 && n < picks.length;
      }
      if (go) go.disabled = locked || n === 0 || n > max;
    }
    if (every) every.addEventListener('change', function () {
      picks.forEach(function (c) { c.checked = every.checked; });
      sync();
    });
    picks.forEach(function (c) { c.addEventListener('change', sync); });
    sync();
  })();

  /* ---------- (2) the editing page ---------- */
  (function () {
    var form = document.getElementById('edit-form');
    if (!form) return;
    var cards = all(form, 'fieldset.each');
    var toggles = all(form, '.bs-toggle');

    function pad(n) { return n < 10 ? '0' + n : String(n); }
    function toLocal(iso) {
      var d = new Date(iso);
      if (isNaN(d.getTime())) return '';
      return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + 'T' +
             pad(d.getHours()) + ':' + pad(d.getMinutes());
    }
    function named(root, name) { return root.querySelector('[name="' + name + '"]'); }

    // date-and-time boxes, at the top and on every card: the visible box <-> a hidden UTC box
    all(form, '.each-dt').forEach(function (box) {
      var hidden = form.querySelector('input[type="hidden"][name="' + box.getAttribute('data-target') + '"]');
      if (!hidden) return;
      box.value = hidden.value ? toLocal(hidden.value) : '';
      box.addEventListener('input', function () {
        hidden.value = box.value ? new Date(box.value).toISOString() : '';
      });
    });

    // what each card holds when the page opens
    cards.forEach(function (card) {
      var id = card.querySelector('input[name="ids"]').value;
      var c = {
        url: named(card, 'url_' + id), limit: named(card, 'limit_' + id), active: named(card, 'active_' + id),
        start: named(card, 'start_' + id), end: named(card, 'end_' + id),
        startBox: card.querySelector('.each-dt[data-target="start_' + id + '"]'),
        endBox: card.querySelector('.each-dt[data-target="end_' + id + '"]'),
        pw: named(card, 'password_' + id), clear: named(card, 'clear_password_' + id),
        tags: named(card, 'tags_' + id), touched: named(card, 'touched_' + id)
      };
      card._c = c;
      card._orig = {
        url: c.url.value, limit: c.limit ? c.limit.value : '', active: c.active.value,
        start: c.start.value, end: c.end.value, tags: c.tags ? c.tags.value : ''
      };
    });

    function handled(card) {
      var text = card._c.touched.value;
      return text ? text.split(',') : [];
    }
    function mark(card, name) {
      var list = handled(card);
      if (list.indexOf(name) < 0) list.push(name);
      card._c.touched.value = list.join(',');
    }
    function fieldOf(el) {
      var name = el.name || '', target = el.getAttribute('data-target') || '';
      if (/^limit_/.test(name)) return 'limit';
      if (/^active_/.test(name)) return 'active';
      if (/^(clear_)?password_/.test(name)) return 'password';
      if (/^start_/.test(target)) return 'start';
      if (/^end_/.test(target)) return 'end';
      return '';
    }

    function ticked(name) {
      var box = form.querySelector('input[name="change_' + name + '"]');
      return !!(box && box.checked);
    }
    function value(name) { var e = named(form, name); return e ? e.value : ''; }
    function radio(name) {
      var e = form.querySelector('input[name="' + name + '"]:checked');
      return e ? e.value : '';
    }

    function differs(card) {
      var c = card._c, o = card._orig;
      return c.url.value !== o.url || (c.limit && c.limit.value !== o.limit) || c.active.value !== o.active ||
        c.start.value !== o.start || c.end.value !== o.end || (c.tags && c.tags.value !== o.tags) ||
        !!c.pw.value || !!(c.clear && c.clear.checked) || handled(card).length > 0;
    }

    // put the top settings into the cards (those that were not changed by hand)
    function refill() {
      var on = { limit: ticked('limit'), status: ticked('status'), start: ticked('start'),
                 end: ticked('end'), password: ticked('password') };
      var top = { limit: value('click_limit'), status: radio('status') === 'off' ? '0' : '1',
                  start: value('starts_at_utc'), end: value('expires_at_utc'),
                  mode: radio('password_action'), pw: value('new_password') };
      cards.forEach(function (card) {
        var c = card._c, o = card._orig, hand = handled(card);
        if (c.limit && hand.indexOf('limit') < 0) c.limit.value = on.limit ? top.limit : o.limit;
        if (hand.indexOf('active') < 0) c.active.value = on.status ? top.status : o.active;
        if (hand.indexOf('start') < 0) {
          c.start.value = on.start ? top.start : o.start;
          if (c.startBox) c.startBox.value = c.start.value ? toLocal(c.start.value) : '';
        }
        if (hand.indexOf('end') < 0) {
          c.end.value = on.end ? top.end : o.end;
          if (c.endBox) c.endBox.value = c.end.value ? toLocal(c.end.value) : '';
        }
        if (hand.indexOf('password') < 0) {
          if (c.clear) c.clear.checked = on.password && top.mode === 'remove';
          c.pw.value = on.password && top.mode !== 'remove' ? top.pw : '';
        }
        card.classList.toggle('changed', differs(card));
      });
    }

    // a setting's choices stay switched off until its "Change this" box is ticked
    function enable() {
      toggles.forEach(function (t) {
        t.closest('.bs').classList.toggle('on', t.checked);
        all(t.closest('.bs').querySelector('.bs-body'), 'input, select, textarea, button').forEach(function (c) {
          if (c.getAttribute('data-locked') !== '1') c.disabled = !t.checked;
        });
      });
    }

    // a change made by a person on a card is remembered, so the top never overwrites it
    cards.forEach(function (card) {
      var onUser = function (e) {
        if (!e.isTrusted) return;
        var name = fieldOf(e.target);
        if (name) mark(card, name);
        card.classList.toggle('changed', differs(card));
      };
      card.addEventListener('input', onUser);
      card.addEventListener('change', onUser);
    });

    var onTop = function (e) {
      if (e.target.closest && e.target.closest('.bs')) { enable(); refill(); }
    };
    form.addEventListener('input', onTop);
    form.addEventListener('change', onTop);

    form.addEventListener('submit', function (e) {
      if (!toggles.some(function (t) { return t.checked; })) return;   // nothing at the top: no need to ask
      if (!window.confirm(say(form.getAttribute('data-confirm'), cards.length))) e.preventDefault();
    });

    form.classList.add('ready');
    enable();
    refill();
  })();
})();
