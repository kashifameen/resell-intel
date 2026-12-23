// Small helpers every page uses. No dependencies.
(function () {
  'use strict';

  // ---- copying -------------------------------------------------------------------------------------------------------
  // The clipboard API is refused in some in-app browsers, so there is an old-fashioned way behind it
  window.copyText = async function (text, button) {
    let ok = false;
    try {
      await navigator.clipboard.writeText(text);
      ok = true;
    } catch (e) {
      const box = document.createElement('textarea');
      box.value = text;
      box.setAttribute('readonly', '');
      box.style.cssText = 'position:fixed;top:0;left:0;opacity:0';
      (document.querySelector('[data-box].is-open') || document.body).appendChild(box);
      box.focus();
      box.select();
      box.setSelectionRange(0, text.length);
      try { ok = document.execCommand('copy'); } catch (err) { ok = false; }
      box.remove();
    }
    if (button) {
      if (!button.dataset.label) button.dataset.label = button.textContent;
      button.textContent = ok ? '✓ Copied' : 'Press and hold to copy';
      clearTimeout(button._back);
      button._back = setTimeout(function () { button.textContent = button.dataset.label; }, 1600);
    }
    return ok;
  };

  // <button data-copy-from="#id"> copies that field, <button data-copy-text="..."> copies the text itself
  document.addEventListener('click', function (event) {
    const button = event.target.closest('[data-copy-from], [data-copy-text]');
    if (!button) return;
    event.preventDefault();
    const field = button.dataset.copyFrom ? document.querySelector(button.dataset.copyFrom) : null;
    window.copyText(field ? (field.value !== undefined ? field.value : field.textContent) : button.dataset.copyText, button);
  });

  // ---- boxes over the page: menus, windows, the guide ----------------------------------------------------------------------
  // <button data-open-box="id"> opens <div id data-box>; its ✕, Escape, a tap outside it or the phone's back button closes it
  const cameFrom = [];

  function openBoxes() { return Array.from(document.querySelectorAll('[data-box].is-open')); }

  window.openBox = function (id, from) {
    const box = document.getElementById(id);
    if (!box || box.classList.contains('is-open')) return;
    clearNotes();  // it would lie over the box's own buttons
    cameFrom.push(from || document.activeElement);
    box.classList.add('is-open');
    document.body.style.overflow = 'hidden';
    const first = box.querySelector('[data-close-box]');
    if (first) first.focus({ preventScroll: true });
  };

  window.closeBox = function () {
    const box = openBoxes().pop();
    if (!box) return false;
    box.classList.remove('is-open');
    if (box.id === 'pageWindow') document.getElementById('pageWindowBody').textContent = '';
    if (box.hasAttribute('data-first-visit')) {
      try { localStorage.setItem('resell_intel_welcome_seen_v1', '1'); } catch (e) { /* private browsing */ }
    }
    if (!openBoxes().length) document.body.style.overflow = '';
    const back = cameFrom.pop();
    if (back && back.isConnected) back.focus({ preventScroll: true });
    return true;
  };
  window.closeWindow = window.closeBox;  // the name the Android app's back button knows

  document.addEventListener('click', function (event) {
    const opener = event.target.closest('[data-open-box]');
    if (opener) { event.preventDefault(); window.openBox(opener.dataset.openBox, opener); return; }
    if (event.target.closest('[data-close-box]') || event.target.matches('[data-box]')) window.closeBox();
  });
  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape' && window.closeBox()) { event.preventDefault(); event.stopImmediatePropagation(); }
    if (event.key !== 'Tab') return;
    const box = openBoxes().pop();  // Tab goes round inside the open box, not off into the page behind it
    if (!box) return;
    const stops = Array.from(box.querySelectorAll('a[href], button, input, select, textarea, summary')).filter(function (n) { return !n.disabled && n.offsetParent !== null; });
    if (!stops.length) return;
    const first = stops[0], last = stops[stops.length - 1];
    if (event.shiftKey && (document.activeElement === first || !box.contains(document.activeElement))) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && (document.activeElement === last || !box.contains(document.activeElement))) { event.preventDefault(); first.focus(); }
  }, true);

  // Opens a page of ours in the window. When that cannot be done it opens as a page of its own.
  window.openInWindow = async function (href, title, from) {
    const body = document.getElementById('pageWindowBody');
    if (!body) { location.href = href; return; }
    document.getElementById('pageWindowTitle').textContent = title;
    body.textContent = 'Loading…';
    window.openBox('pageWindow', from);
    try {
      const reply = await fetch(href, { headers: { 'HX-Request': 'true', 'HX-Current-URL': location.href }, credentials: 'same-origin' });
      const elsewhere = reply.headers.get('HX-Redirect');
      if (elsewhere) { location.href = elsewhere; return; }
      if (!reply.ok) throw new Error(String(reply.status));
      body.innerHTML = await reply.text();
      if (window.htmx) window.htmx.process(body);
      const start = body.querySelector('[data-start-here]');
      if (start) start.focus({ preventScroll: true });
    } catch (e) {
      location.href = href;
    }
  };
  document.addEventListener('click', function (event) {
    const link = event.target.closest('a[data-window-title]');
    if (!link || event.metaKey || event.ctrlKey || event.shiftKey || event.button) return;
    event.preventDefault();
    window.openInWindow(link.href, link.dataset.windowTitle, link);
  });

  // ---- short messages ------------------------------------------------------------------------------------------------------
  // showToast('Dismissed', [{ label: 'Undo', run: fn }, { label: 'Open', href: '/x' }], 6000)
  function clearNotes() { document.querySelectorAll('#toast [data-passing]').forEach(function (n) { n.remove(); }); }
  window.showToast = function (text, actions, stay, more) {
    const holder = document.getElementById('toast');
    if (!holder) return null;
    const passing = !stay || stay < 10000;  // a note about what was just done, not a deal alert
    if (passing) clearNotes();
    while (holder.children.length > 2) holder.firstElementChild.remove();
    const card = document.createElement('div');
    if (passing) card.dataset.passing = '1';
    card.className = 'pointer-events-auto w-full max-w-md rounded-xl border border-slate-600 bg-raised px-4 py-3 text-sm text-white shadow-2xl';
    const line = document.createElement('p');
    line.className = 'font-semibold';
    line.textContent = text;
    card.append(line);
    if (more) {
      const extra = document.createElement('p');
      extra.className = 'mt-1 whitespace-pre-line text-[13px] text-slate-300';
      extra.textContent = more;
      card.append(extra);
    }
    const row = document.createElement('div');
    row.className = 'mt-2 flex flex-wrap gap-2';
    const gone = function () { clearTimeout(timer); card.remove(); };
    (actions || []).forEach(function (action) {
      const button = document.createElement(action.href ? 'a' : 'button');
      button.className = 'btn' + (action.go ? ' btn-go' : '');
      button.textContent = action.label;
      if (action.href) {
        button.href = action.href;
        if (action.outside) { button.target = '_blank'; button.rel = 'noopener noreferrer'; }
      } else { button.type = 'button'; }
      button.addEventListener('click', function () { gone(); if (action.run) action.run(); });
      row.append(button);
    });
    if (row.children.length) card.append(row);
    holder.append(card);
    let timer = setTimeout(gone, stay || 6000);
    card.addEventListener('pointerenter', function () { clearTimeout(timer); });
    card.addEventListener('pointerleave', function () { timer = setTimeout(gone, 2500); });
    return card;
  };

  // ---- sending a form without leaving the page ----------------------------------------------------------------------------------
  window.sendForm = async function (url, fields) {
    const reply = await fetch(url, { method: 'POST', body: fields instanceof FormData ? new URLSearchParams(fields) : new URLSearchParams(fields || {}),
      headers: { 'HX-Request': 'true', 'HX-Current-URL': location.href }, credentials: 'same-origin' });
    const elsewhere = reply.headers.get('HX-Redirect');
    if (elsewhere) { location.href = elsewhere; throw new Error('signed out'); }
    const text = await reply.text();
    if (!reply.ok) {
      let why = 'That did not work (' + reply.status + ').';
      try { const said = JSON.parse(text).detail; if (typeof said === 'string') why = said; } catch (e) { /* not JSON */ }
      throw new Error(why);
    }
    return text;
  };

  // ---- logging a purchase: open, check, save ------------------------------------------------------------------------------------
  document.addEventListener('submit', async function (event) {
    const form = event.target;
    if (!form.matches('[data-log-purchase]')) return;
    event.preventDefault();
    const save = form.querySelector('[type=submit]'), wrong = form.querySelector('[data-form-error]');
    if (save.disabled) return;  // a double tap must not log it twice
    save.disabled = true;
    wrong.hidden = true;
    try {
      const card = await window.sendForm(form.action, new FormData(form));
      const id = form.dataset.logPurchase, title = form.elements.title.value;
      const onPage = document.getElementById('deal-' + id);
      if (!form.closest('[data-window]')) { location.href = '/holdings'; return; }
      window.closeBox();
      if (onPage) window.swapCard(onPage, card);
      document.querySelectorAll('[data-logged-for="' + CSS.escape(id) + '"]').forEach(function (n) { n.hidden = false; });
      window.showToast('Purchase logged', [{ label: 'Open Holdings', href: '/holdings' }], 7000, title);
    } catch (e) {
      save.disabled = false;
      wrong.textContent = e instanceof TypeError ? 'No connection. Nothing was saved: try again.' : e.message;
      wrong.hidden = false;
    }
  });
  document.addEventListener('input', function (event) {
    const form = event.target.form;
    if (form && form.matches('[data-log-purchase]')) logSums(form);
  });
  function logSums(form) {
    const out = form.querySelector('[data-log-sum]');
    const each = Number(form.elements.actual_buy_gbp.value), units = Number(form.elements.quantity_bought.value) || 1;
    if (out) out.textContent = each >= 0 ? '£' + (each * units - (Number(form.elements.cashback_earned_gbp.value) || 0)).toFixed(2) : '';
  }

  // A deal's card as the server drew it again, in place of the one on the page
  window.swapCard = function (card, html) {
    const holder = document.createElement('template');
    holder.innerHTML = html.trim();
    const fresh = holder.content.firstElementChild;
    if (!fresh) return card;
    card.replaceWith(fresh);
    if (window.htmx) window.htmx.process(fresh);
    document.dispatchEvent(new CustomEvent('card:swapped', { detail: fresh }));
    return fresh;
  };

  // ---- the sales behind a deal's price ------------------------------------------------------------------------------------------
  function add(parent, tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    parent.append(node);
    return node;
  }
  const money = function (n) { return '£' + Number(n || 0).toFixed(2); };

  document.addEventListener('click', function (event) {
    const button = event.target.closest('[data-sold-for]');
    if (!button) return;
    const data = document.getElementById('comps-data-' + button.dataset.soldFor);
    if (!data) return;
    const deal = JSON.parse(data.textContent), body = document.getElementById('soldModalBody');
    document.getElementById('soldModalTitle').textContent = deal.title || 'Sold prices';
    document.getElementById('soldModalMeta').textContent = 'Sells for about ' + money(deal.avg_sold) + (deal.velocity ? ' · ' + deal.velocity : '');
    document.getElementById('soldModalReport').href = '/reports/' + encodeURIComponent(button.dataset.soldFor);
    document.getElementById('soldModalEbay').href = deal.ebay_sold;
    body.textContent = '';
    if (!deal.comps || !deal.comps.length) add(body, 'p', 'py-4 text-sm text-slate-300', 'No single sales were kept for this one. See eBay UK\u2019s own list below.');
    (deal.comps || []).forEach(function (sale) {
      // only a link to the very sale counts as proof: not a search page, not an AI search result
      const real = /^https?:\/\//.test(sale.url || '') && sale.url.indexOf('vertexaisearch') < 0 && sale.url.indexOf('/sch/') < 0;
      const row = add(body, 'div', 'flex items-start justify-between gap-4 py-3');
      const left = add(row, 'div', 'min-w-0');
      add(left, 'p', 'text-sm text-slate-100', sale.title || deal.title);
      add(left, 'p', 'mt-0.5 text-xs text-slate-400', [sale.sold_date || 'Recent', sale.condition, sale.marketplace || 'eBay UK'].filter(Boolean).join(' · '));
      const right = add(row, 'div', 'shrink-0 text-right');
      add(right, 'p', 'font-mono text-base font-bold text-white', money(sale.price_gbp));
      if (real) {
        const link = add(right, 'a', 'text-xs font-semibold text-emerald-300 underline', 'View this sale ↗');
        link.href = sale.url; link.target = '_blank'; link.rel = 'noopener noreferrer';
      } else {
        add(right, 'span', 'text-xs text-slate-400', 'AI estimate · unverified').title = 'Reported by AI web search; no listing link could be verified';
      }
    });
    window.openBox('soldCompsModal', button);
  });

  // ---- small things that used to be written into the pages ----------------------------------------------------------------------
  // a photo that will not load goes away, with its frame when it has one
  function dropImage(img) { (img.dataset.drop === 'frame' ? img.parentElement : img).remove(); }
  document.addEventListener('error', function (event) { if (event.target.matches && event.target.matches('img[data-drop]')) dropImage(event.target); }, true);
  document.querySelectorAll('img[data-drop]').forEach(function (img) { if (img.complete && !img.naturalWidth && img.currentSrc) dropImage(img); });
  document.addEventListener('change', function (event) { if (event.target.matches('[data-autosend]')) event.target.form.submit(); });
  // <button data-add-word="general" data-to="#ignored_channels"> puts a word in a comma-separated field, once
  document.addEventListener('click', function (event) {
    const chip = event.target.closest('[data-add-word]');
    if (!chip) return;
    const field = document.querySelector(chip.dataset.to);
    const words = field.value.split(',').map(function (w) { return w.trim().toLowerCase(); }).filter(Boolean);
    if (words.indexOf(chip.dataset.addWord) < 0) field.value = words.concat(chip.dataset.addWord).join(', ');
  });
  document.addEventListener('click', function (event) {
    const link = event.target.closest('a[data-with-invite]');  // "Sign up with Microsoft" takes the invite code along
    const code = link && document.getElementById('invite_code');
    if (code && code.value) link.href = link.href.replace(/&invite=[^&]*$/, '') + '&invite=' + encodeURIComponent(code.value);
  });

  // ---- the eBay listing kit ----------------------------------------------------------------------------------------------
  function kitOf(node) { return node.closest('[data-kit]'); }

  function countTitle(kit) {
    const field = kit.querySelector('[data-kit-title]'), out = kit.querySelector('[data-kit-count]');
    if (field && out) out.textContent = field.value.length + ' / ' + field.maxLength;
  }

  function showDelivery(kit) {
    const pick = kit.querySelector('[data-kit-band]'), out = kit.querySelector('[data-kit-delivery]');
    if (!pick || !out) return;
    const price = Number(kit.dataset.price || 0), limits = JSON.parse(kit.dataset.limits);
    const prices = JSON.parse(pick.selectedOptions[0].dataset.prices);
    const at = limits.findIndex(function (limit) { return price <= limit; });
    out.textContent = at < 0 ? 'not offered at this price' : '£' + prices[at].toFixed(2);
    kit.querySelector('[data-kit-size]').textContent = pick.selectedOptions[0].dataset.size;
  }

  document.addEventListener('input', function (event) {
    const kit = kitOf(event.target);
    if (!kit) return;
    if (event.target.matches('[data-kit-title]')) countTitle(kit);
    if (event.target.matches('[data-kit-band]')) showDelivery(kit);
  });
  document.addEventListener('click', function (event) {
    const tier = event.target.closest('[data-kit-tier]');
    if (!tier) return;
    const kit = kitOf(tier);
    kit.dataset.price = tier.dataset.kitTier;
    kit.querySelectorAll('[data-kit-tier]').forEach(function (t) { t.closest('[data-tier-card]').classList.toggle('ring-1', t === tier); });
    showDelivery(kit);
  });

  // ---- logging a cost: a journey has miles, everything else an amount -----------------------------------------------------------
  function costFields(form) {
    const driven = form.querySelector('[data-cost-kind]').value === 'mileage';
    form.querySelector('[data-cost-miles]').hidden = !driven;
    form.querySelector('[data-cost-amount]').hidden = driven;
  }
  document.addEventListener('change', function (event) {
    if (event.target.matches('[data-cost-kind]')) costFields(event.target.form);
  });
  document.addEventListener('DOMContentLoaded', function () { document.querySelectorAll('[data-cost-form]').forEach(costFields); });
  document.querySelectorAll('[data-cost-form]').forEach(costFields);

  // ---- confirm before a form is sent ----------------------------------------------------------------------------------------
  document.addEventListener('submit', function (event) {
    const ask = event.target.dataset ? event.target.dataset.confirm : '';
    if (ask && !window.confirm(ask)) event.preventDefault();
  });

  // ---- sliders (Analytics): the number beside each one, and "Back to my rules" -------------------------------------------
  document.addEventListener('input', function (event) {
    const shown = event.target.type === 'range' && event.target.closest('label') ? event.target.closest('label').querySelector('[data-slider-value]') : null;
    if (shown) shown.textContent = shown.dataset.before + event.target.value + shown.dataset.after;
  });
  document.addEventListener('click', function (event) {
    if (!event.target.closest('[data-what-if-reset]')) return;
    const form = document.getElementById('what-if-form');
    form.querySelectorAll('[data-start]').forEach(function (field) {
      field.value = field.dataset.start;
      field.dispatchEvent(new Event('input', { bubbles: true }));
    });
  });

  // ---- the app on a home screen ------------------------------------------------------------------------------------------------
  // The Android app is a window on this site with its own bridge, which a service worker would get in the way of
  const native = window.Capacitor && window.Capacitor.isNativePlatform && window.Capacitor.isNativePlatform();
  if ('serviceWorker' in navigator && !native) {
    window.addEventListener('load', function () { navigator.serviceWorker.register('/sw.js').catch(function () { /* works without it */ }); });
  }
  let askToInstall = null;
  const installed = window.matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
  const installRow = document.querySelector('[data-install]');
  window.addEventListener('beforeinstallprompt', function (event) {
    event.preventDefault();
    askToInstall = event;
    if (installRow) installRow.hidden = false;
  });
  window.addEventListener('appinstalled', function () { if (installRow) installRow.hidden = true; });
  if (installRow) {
    if (/iphone|ipad|ipod/i.test(navigator.userAgent) && !installed) {  // Safari has no button for it
      installRow.hidden = false;
      installRow.querySelector('[data-install-how]').textContent = 'In Safari: Share, then Add to Home Screen';
    }
    installRow.addEventListener('click', function () {
      if (askToInstall) { askToInstall.prompt(); askToInstall = null; installRow.hidden = true; }
    });
  }

  const offline = document.getElementById('offlineNote');
  function line() { if (offline) offline.hidden = navigator.onLine; }
  window.addEventListener('online', line);
  window.addEventListener('offline', line);
  line();

  // the guide opens by itself once
  try {
    const guide = document.querySelector('[data-first-visit]');
    if (guide && document.getElementById('tabBar') && !localStorage.getItem('resell_intel_welcome_seen_v1')) window.openBox(guide.id);
  } catch (e) { /* private browsing */ }
})();
