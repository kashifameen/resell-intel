// The deal feed: narrowing and ordering the cards already on the page, swipes, keys and one-tap actions.
(function () {
  'use strict';
  const feed = document.getElementById('feed'), tools = document.getElementById('feedTools');
  if (!feed || !tools) return;
  const search = document.getElementById('feedSearch'), order = document.getElementById('feedSort');
  const narrows = Array.from(tools.querySelectorAll('[data-narrow]')), kinds = Array.from(tools.querySelectorAll('[data-kind]'));
  const clear = document.getElementById('feedClear'), count = document.getElementById('feedCount'), empty = document.getElementById('feedEmpty');
  const hiddenOnes = document.getElementById('feedHidden');
  const more = document.getElementById('feedMore'), filters = document.getElementById('feedFilters');
  const loaded = { kind: tools.dataset.category, sort: tools.dataset.sort, view: tools.dataset.view, q: search.defaultValue.trim().toLowerCase(), all: feed.dataset.more !== '1' };
  const KEEP = 'feed:' + loaded.view;
  const stays = ['bought', 'watching', 'scans'].indexOf(loaded.view) >= 0;  // a card stays in these lists whatever is done with it
  let kind = loaded.kind, picked = null;

  const cards = function () { return Array.from(feed.querySelectorAll('[data-deal]')); };
  const shown = function () { return cards().filter(function (c) { return !c.hidden; }); };
  const wish = function (name) { return tools.querySelector('[data-narrow="' + name + '"]').value; };

  // ---- narrowing down ------------------------------------------------------------------------------------------------------
  const PACE = { fast: ['fast', 'new'], steady: ['fast', 'steady', 'new'], known: ['fast', 'steady', 'slow', 'new'] };
  const SURE = { high: ['high'], medium: ['high', 'medium'] };

  function fits(card, words) {
    const d = card.dataset;
    return words.every(function (w) { return d.words.indexOf(w) >= 0; })
      && (!wish('min') || Number(d.net) >= Number(wish('min')))
      && (!wish('roi') || Number(d.roi) >= Number(wish('roi')))
      && (!wish('pace') || PACE[wish('pace')].indexOf(d.pace) >= 0)
      && (!wish('sure') || SURE[wish('sure')].indexOf(d.level) >= 0)
      && (!wish('shop') || d.shop === wish('shop'));
  }

  // what counts first in each order; the newest first where that is equal
  const VALUE = {
    newest: function (d) { return Number(d.at); }, profit: function (d) { return Number(d.net); }, roi: function (d) { return Number(d.roi); },
    speed: function (d) { return d.sold === '' ? -1 : Number(d.sold); }, confidence: function (d) { return Number(d.sure); },
  };

  function draw() {
    const words = search.value.toLowerCase().split(/\s+/).filter(Boolean), all = cards(), per = { all: 0 };
    let n = 0;
    all.forEach(function (card) {
      const ok = fits(card, words);
      if (ok) { per.all += 1; per[card.dataset.category] = (per[card.dataset.category] || 0) + 1; }
      card.hidden = !(ok && (kind === 'all' || card.dataset.category === kind));
      if (!card.hidden) n += 1;
    });
    const value = VALUE[order.value] || VALUE.newest;
    const sorted = all.slice().sort(function (a, b) { return value(b.dataset) - value(a.dataset) || Number(b.dataset.at) - Number(a.dataset.at); });
    if (sorted.some(function (card, i) { return card !== all[i]; })) feed.append.apply(feed, sorted);
    kinds.forEach(function (chip) {
      chip.setAttribute('aria-pressed', String(chip.dataset.kind === kind));
      // the server counted all of them; this page can only do that when it holds them all
      if (loaded.kind === 'all' && loaded.all) chip.querySelector('small').textContent = per[chip.dataset.kind] || 0;
    });
    const used = narrows.filter(function (s) { return s.value; }).length;
    clear.disabled = !used && !search.value && !loaded.q && kind === loaded.kind;
    clear.textContent = used ? 'Clear filters (' + used + ')' : 'Clear filters';
    more.classList.toggle('btn-on', used > 0);
    count.textContent = (n === all.length ? n + (n === 1 ? ' deal' : ' deals') : n + ' of ' + all.length) + (loaded.q && !search.value ? ' for "' + loaded.q + '"' : '');
    empty.hidden = n > 0;
    if (hiddenOnes) {  // a search says where the rest is: the deals the feed leaves out
      hiddenOnes.hidden = !words.length;
      hiddenOnes.querySelectorAll('a').forEach(function (link) {
        const to = new URL(link.href);
        to.searchParams.set('q', search.value.trim());
        link.href = to.href;
      });
    }
    try {
      sessionStorage.setItem(KEEP, JSON.stringify({ kind: kind, sort: order.value, narrow: narrows.map(function (s) { return s.value; }) }));
    } catch (e) { /* private browsing: not remembered */ }
  }

  narrows.forEach(function (field) { field.addEventListener('change', draw); });
  order.addEventListener('change', function () {
    if (loaded.all) { draw(); return; }
    tools.elements.category.value = kind;  // the best ones may not be on this page: the server puts all of them in order
    tools.submit();
  });
  search.addEventListener('input', draw);
  tools.addEventListener('submit', function (event) {  // Enter: look on the server too, when not every deal is on the page
    if (loaded.all && search.value.toLowerCase().indexOf(loaded.q) === 0) { event.preventDefault(); search.blur(); return; }
    tools.elements.category.value = kind;
  });
  kinds.forEach(function (chip) {
    chip.addEventListener('click', function (event) {
      if (loaded.kind !== 'all' && chip.dataset.kind !== loaded.kind) return;  // those are not on this page: follow the link
      if (!loaded.all && chip.dataset.kind !== 'all') return;  // there are more of them than are on this page
      if (event.metaKey || event.ctrlKey) return;
      event.preventDefault();
      kind = chip.dataset.kind;
      draw();
    });
  });
  clear.addEventListener('click', function () {
    narrows.forEach(function (s) { s.value = ''; });
    search.value = '';
    kind = loaded.kind;
    draw();
    if (loaded.q) leaveSearch();
  });
  function leaveSearch() {  // this page holds only what the search found
    const at = new URL(location.href);
    at.searchParams.delete('q');
    location.href = at.href;
  }
  search.addEventListener('search', function () { if (loaded.q && !search.value) leaveSearch(); });  // its own ✕
  more.addEventListener('click', function () {
    const open = filters.classList.toggle('hidden');
    filters.classList.toggle('grid', !open);
    more.setAttribute('aria-expanded', String(!open));
  });

  // What was chosen a moment ago comes back. A link's own category and order count more than that, but not when the page is only
  // shown again (a reload, Back): then they were chosen after the link was followed.
  const visit = performance.getEntriesByType('navigation')[0], again = Boolean(visit) && visit.type !== 'navigate';
  const asked = function (name) { return !again && new URLSearchParams(location.search).has(name); };
  try {
    const kept = JSON.parse(sessionStorage.getItem(KEEP) || 'null');
    if (kept) {
      narrows.forEach(function (field, i) {
        const value = kept.narrow[i] || '';
        field.value = value;
        if (field.selectedIndex < 0 && field.dataset.narrow === 'shop') field.add(new Option(value + ' (0)', value, false, true));
        if (field.selectedIndex < 0) field.value = '';
      });
      if (loaded.all && loaded.kind === 'all' && !asked('category') && kinds.some(function (k) { return k.dataset.kind === kept.kind; })) kind = kept.kind;
      if (loaded.all && !asked('sort') && VALUE[kept.sort]) order.value = kept.sort;
    }
  } catch (e) { /* nothing kept */ }
  draw();
  window.addEventListener('pageshow', function (event) {  // after Back the browser fills the boxes in once more, later than this script
    if (!again && !event.persisted) return;
    if (!loaded.all) order.value = loaded.sort;
    draw();
  });

  // ---- one-tap actions -------------------------------------------------------------------------------------------------------
  function setStatus(id, status) { return window.sendForm('/deals/' + encodeURIComponent(id) + '/status', { status: status }); }
  const failed = function (e) { window.showToast(e instanceof TypeError ? 'No connection. Nothing was changed.' : e.message); };

  async function dismiss(card) {
    if (card.dataset.busy) return;
    card.dataset.busy = '1';
    const id = card.dataset.deal, was = card.dataset.status, title = card.dataset.title, back = was === 'passed';
    const next = stays ? null : neighbour(card);
    try {
      const html = await setStatus(id, back ? card.dataset.was || 'new' : 'passed'), place = card.nextElementSibling;
      if (stays) window.swapCard(card, html).dataset.was = was;  // bought or watched before: a second press puts that back
      else { if (picked === card) pick(next, false); card.remove(); }
      draw();
      window.showToast(!back ? 'Dismissed' : stays ? 'Put back' : 'Back on the feed', back ? [] : [
        { label: 'Undo', run: async function () {
          try {
            const old = await setStatus(id, was);
            window.swapCard(document.getElementById('deal-' + id) || feed.insertBefore(document.createElement('article'), place && place.isConnected ? place : null), old);
            draw();
          } catch (e) { failed(e); }
        } },
        { label: 'Mute product', run: function () { mute(id, title); } },
      ], 7000, title);
    } catch (e) { delete card.dataset.busy; slide(card, 0); failed(e); }
  }

  async function mute(id, title) {
    try {
      const said = JSON.parse(await window.sendForm('/deals/' + encodeURIComponent(id) + '/mute'));
      // what the server dismissed; a deal that is watched or bought is not in there and keeps its card
      if (!stays && loaded.view !== 'passed') said.dismissed.forEach(function (other) { const card = document.getElementById('deal-' + other); if (card) card.remove(); });
      draw();
      window.showToast('Muted until ' + said.until, [{ label: 'Undo', run: async function () {
        try { await window.sendForm('/mutes/' + said.id + '/delete'); location.reload(); } catch (e) { failed(e); }
      } }], 8000, title);
    } catch (e) { failed(e); }
  }

  feed.addEventListener('click', function (event) {
    const button = event.target.closest('[data-act]'), card = event.target.closest('[data-deal]');
    if (!button || !card) return;
    if (button.dataset.act === 'dismiss') dismiss(card);
    if (button.dataset.act === 'mute') mute(card.dataset.deal, card.dataset.title);
  });
  // a card drawn anew (watched, bought, moved to another shop) keeps the marker
  function redrawn() {
    if (picked && !picked.isConnected) pick(document.getElementById(picked.id), false);
    else if (picked) picked.classList.add('is-picked');  // htmx puts the server's own classes back when it settles
    draw();
  }
  document.addEventListener('card:swapped', redrawn);
  document.addEventListener('htmx:afterSettle', redrawn);

  // ---- swipes: right to log a purchase, left to dismiss ------------------------------------------------------------------------
  const FAR = 90, EDGE = 24;  // how far counts; the phone's own back swipe starts at the edge
  let drag = null;

  function slide(card, x) {
    const face = card.querySelector('.deal-face');
    face.style.transform = x ? 'translateX(' + x + 'px)' : '';
    card.classList.toggle('is-moving', x !== 0);
    card.classList.toggle('goes-log', x > 0);
    card.classList.toggle('goes-out', x < 0);
  }
  feed.addEventListener('pointerdown', function (event) {
    const card = event.target.closest('[data-deal]');
    if (!card || event.pointerType !== 'touch' || !event.isPrimary || !card.querySelector('[data-act="log"]')) return;
    if (event.target.closest('input, select, button, summary') || event.clientX < EDGE || event.clientX > window.innerWidth - EDGE) return;
    drag = { card: card, x: event.clientX, y: event.clientY, id: event.pointerId, on: false, dx: 0 };
  });
  feed.addEventListener('pointermove', function (event) {
    if (!drag || event.pointerId !== drag.id) return;
    drag.dx = event.clientX - drag.x;
    const dy = Math.abs(event.clientY - drag.y);
    if (!drag.on) {
      if (dy > 12 && dy > Math.abs(drag.dx)) { drag = null; return; }  // they are scrolling
      if (Math.abs(drag.dx) < 14) return;
      drag.on = true;
      try { drag.card.setPointerCapture(drag.id); } catch (e) { /* already let go */ }
    }
    slide(drag.card, Math.sign(drag.dx) * Math.min(Math.abs(drag.dx), 170));
  });
  function drop(event) {
    if (!drag || event.pointerId !== drag.id) return;
    const done = drag;
    drag = null;
    if (!done.on) return;
    swallow = Date.now();
    const far = event.type === 'pointerup' && Math.abs(done.dx) >= FAR;
    if (far && done.dx < 0) { slide(done.card, -window.innerWidth); setTimeout(function () { dismiss(done.card); }, 140); return; }
    slide(done.card, 0);
    if (far) logPurchase(done.card);
  }
  let swallow = 0;  // the tap that ends a swipe must not open a link under the finger
  feed.addEventListener('pointerup', drop);
  feed.addEventListener('pointercancel', drop);
  feed.addEventListener('click', function (event) { if (event.isTrusted && Date.now() - swallow < 350) { event.preventDefault(); event.stopPropagation(); } }, true);

  // ---- keys -------------------------------------------------------------------------------------------------------------------
  function pick(card, scroll) {
    if (picked) picked.classList.remove('is-picked');
    picked = card;
    if (!card) return;
    card.classList.add('is-picked');
    card.focus({ preventScroll: true });
    if (scroll !== false) {
      const top = card.getBoundingClientRect().top, bar = tools.getBoundingClientRect().bottom + 10;
      if (top < bar || card.getBoundingClientRect().bottom > window.innerHeight - 20) window.scrollBy({ top: top - bar, behavior: 'auto' });
    }
  }
  function neighbour(card) {
    const list = shown(), at = list.indexOf(card);
    return list[at + 1] || list[at - 1] || null;
  }
  function step(by) {
    const list = shown();
    if (!list.length) return;
    const at = picked && picked.isConnected ? list.indexOf(picked) : -1;
    pick(list[at < 0 ? 0 : Math.min(list.length - 1, Math.max(0, at + by))]);
  }
  function press(card, act) { const button = card.querySelector('[data-act="' + act + '"]'); if (button) button.click(); }
  function logPurchase(card) { press(card, 'log'); }

  document.addEventListener('keydown', function (event) {
    if (event.ctrlKey || event.metaKey || event.altKey || event.isComposing) return;
    if (document.querySelector('[data-box].is-open')) return;
    const typing = event.target.closest && event.target.closest('input, select, textarea, [contenteditable]');
    if (typing) { if (event.key === 'Escape') { if (typing === search && search.value) { search.value = ''; draw(); } typing.blur(); } return; }
    const key = event.key.length === 1 ? event.key.toLowerCase() : event.key;
    if (event.repeat && ['j', 'k', 'ArrowDown', 'ArrowUp'].indexOf(key) < 0) return;  // a key held down does one deal, not a run of them
    const card = picked && picked.isConnected && !picked.hidden ? picked : null;
    const onButton = event.target.closest && event.target.closest('a, button, summary');
    if (key === 'j' || (key === 'ArrowDown' && card)) step(1);
    else if (key === 'k' || (key === 'ArrowUp' && card)) step(-1);
    else if (key === '/') { search.focus(); search.select(); }
    else if (key === '?') window.openBox('welcomeGuideModal');
    else if (key === 'r') location.reload();
    else if (key === 'Escape' && card) pick(null);
    else if (!card) return;
    else if (key === 'Enter') { if (onButton) return; location.href = '/reports/' + encodeURIComponent(card.dataset.deal); }
    else if (key === 'b') press(card, 'buy');
    else if (key === 'l') press(card, 'log');
    else if (key === 'x') { if (card.querySelector('[data-act="dismiss"]')) dismiss(card); }
    else if (key === 'w') press(card, 'watch');
    else if (key === 'e') press(card, 'listing');
    else if (key === 'd') { const box = card.querySelector('.deal-more'); box.open = !box.open; }
    else return;
    event.preventDefault();
  });
  feed.addEventListener('focusin', function (event) {  // Tab and the mouse move the same marker as J and K
    const card = event.target.closest('[data-deal]');
    if (!card || card === picked) return;
    if (picked) picked.classList.remove('is-picked');
    picked = card;
    card.classList.add('is-picked');
  });

  // ---- new deals while the page is open ------------------------------------------------------------------------------------------
  const fresh = document.getElementById('feedNew');
  async function look() {
    if (document.hidden || !navigator.onLine || loaded.view !== 'all') return;
    try {
      const reply = await fetch('/feed/new?since=' + encodeURIComponent(feed.dataset.newest), { credentials: 'same-origin' });
      if (!reply.ok) return;
      const n = (await reply.json()).count;
      fresh.hidden = !n;
      fresh.textContent = n === 1 ? 'Show 1 new deal' : 'Show ' + n + ' new deals';
    } catch (e) { /* no connection: next time */ }
  }
  fresh.addEventListener('click', function () { window.scrollTo(0, 0); location.reload(); });
  setInterval(look, 30000);
  document.addEventListener('visibilitychange', look);
})();
