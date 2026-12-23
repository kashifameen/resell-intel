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
      (document.querySelector('[data-window]:not(.hidden)') || document.body).appendChild(box);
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

  // ---- a window over the page ------------------------------------------------------------------------------------------
  let cameFrom = null;

  window.closeWindow = function () {
    const box = document.getElementById('pageWindow');
    if (!box || box.classList.contains('hidden')) return false;
    box.classList.add('hidden');
    box.classList.remove('flex');
    document.body.style.overflow = '';
    document.getElementById('pageWindowBody').textContent = '';
    if (cameFrom && cameFrom.isConnected) cameFrom.focus();
    return true;
  };

  // <a href="/listing/..." data-window-title="..."> opens in the window, and as a page of its own when that cannot be done
  document.addEventListener('click', async function (event) {
    const link = event.target.closest('a[data-window-title]');
    const box = document.getElementById('pageWindow');
    if (!link || !box || event.metaKey || event.ctrlKey || event.shiftKey) return;
    event.preventDefault();
    cameFrom = link;
    const body = document.getElementById('pageWindowBody');
    document.getElementById('pageWindowTitle').textContent = link.dataset.windowTitle;
    body.textContent = 'Loading…';
    box.classList.remove('hidden');
    box.classList.add('flex');
    document.body.style.overflow = 'hidden';
    document.getElementById('pageWindowClose').focus();
    try {
      const reply = await fetch(link.href, { headers: { 'HX-Request': 'true', 'HX-Current-URL': location.href }, credentials: 'same-origin' });
      const elsewhere = reply.headers.get('HX-Redirect');
      if (elsewhere) { location.href = elsewhere; return; }
      if (!reply.ok) throw new Error(String(reply.status));
      body.innerHTML = await reply.text();
      if (window.htmx) window.htmx.process(body);
      document.dispatchEvent(new CustomEvent('window:filled', { detail: body }));
    } catch (e) {
      location.href = link.href;
    }
  });

  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape' && window.closeWindow()) event.stopImmediatePropagation();
  }, true);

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
})();
