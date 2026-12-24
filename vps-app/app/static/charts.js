// The app's charts: plain SVG, no library. Each reads its data from a <script type="application/json"> inside it.
// Every value is also in the table under the chart, and labels are written as text, never as HTML.
(function () {
  'use strict';
  const NS = 'http://www.w3.org/2000/svg';
  const INK = { text: '#e2e8f0', soft: '#94a3b8', grid: '#1e293b', surface: '#0c1322' };

  function el(name, attrs, parent) {
    const node = document.createElementNS(NS, name);
    for (const key in attrs) node.setAttribute(key, attrs[key]);
    if (parent) parent.appendChild(node);
    return node;
  }
  function text(parent, x, y, words, attrs) {
    const node = el('text', Object.assign({ x: x, y: y, fill: INK.soft, 'font-size': 11, 'font-family': 'inherit' }, attrs || {}), parent);
    node.textContent = words;
    return node;
  }
  function pounds(v, short) {
    const size = Math.abs(v);
    const words = short && size >= 1000 ? (size / 1000).toFixed(size >= 10000 ? 0 : 1).replace(/\.0$/, '') + 'k'
      : size.toLocaleString('en-GB', { minimumFractionDigits: short ? 0 : 2, maximumFractionDigits: short ? 0 : 2 });
    return (v < 0 ? '−£' : '£') + words;
  }
  function dayText(day, long) {
    return new Date(day + 'T12:00:00Z').toLocaleDateString('en-GB', long ? { day: 'numeric', month: 'short', year: 'numeric' } : { day: 'numeric', month: 'short' });
  }
  function ticks(low, high, count) {
    const raw = (high - low) / Math.max(1, count) || 1, size = Math.pow(10, Math.floor(Math.log10(raw)));
    const step = [1, 2, 2.5, 5, 10].map(function (m) { return m * size; }).find(function (s) { return s >= raw; });
    const out = [];
    for (let v = Math.floor(low / step) * step; v <= high + step * 0.001 || out[out.length - 1] < high; v += step) out.push(Math.round(v * 100) / 100);
    return out;
  }

  function tooltip(box) {
    let tip = box.querySelector('[data-tip]');
    if (!tip) {
      tip = document.createElement('div');
      tip.setAttribute('data-tip', '');
      tip.setAttribute('role', 'status');
      tip.style.cssText = 'position:absolute;pointer-events:none;display:none;z-index:5;min-width:9rem;max-width:15rem;padding:.5rem .65rem;border-radius:.6rem;' +
        'background:#020617;border:1px solid #334155;font-size:12px;line-height:1.45;color:' + INK.text + ';box-shadow:0 8px 24px rgba(0,0,0,.5)';
      box.appendChild(tip);
    }
    return {
      show: function (x, y, title, rows) {
        tip.textContent = '';
        const head = document.createElement('div');
        head.textContent = title;
        head.style.color = INK.soft;
        tip.appendChild(head);
        rows.forEach(function (row) {
          const line = document.createElement('div');
          line.style.cssText = 'display:flex;align-items:center;gap:.4rem';
          if (row.colour) {
            const key = document.createElement('span');
            key.style.cssText = 'width:12px;height:2px;border-radius:2px;background:' + row.colour;
            line.appendChild(key);
          }
          const value = document.createElement('strong');
          value.textContent = row.value;
          const name = document.createElement('span');
          name.textContent = row.name;
          name.style.color = INK.soft;
          line.append(value, name);
          tip.appendChild(line);
        });
        tip.style.display = 'block';
        const width = box.clientWidth, w = tip.offsetWidth;
        tip.style.left = Math.max(0, Math.min(width - w, x + 14 + w > width ? x - w - 14 : x + 14)) + 'px';
        tip.style.top = Math.max(0, y - tip.offsetHeight / 2) + 'px';
      },
      hide: function () { tip.style.display = 'none'; },
    };
  }

  // ---- lines over days: {"points": [{"day": "2026-12-23", "value": 1, ...}], "series": [{"key", "name", "colour"}], "extra": [{"key", "name"}]}
  function lines(box, data) {
    const old = box.querySelector('svg');
    if (old) old.remove();
    const pts = data.points, width = Math.max(260, box.clientWidth), height = 220, left = 46, right = 14, top = 12, bottom = 24;
    const all = pts.flatMap(function (p) { return data.series.map(function (s) { return p[s.key]; }); });
    const reach = Math.max.apply(null, all) - Math.min.apply(null, all);
    const marks = ticks(Math.min.apply(null, all) - reach * 0.05, Math.max.apply(null, all) + reach * 0.05 || 1, 4);
    const low = marks[0], high = marks[marks.length - 1];
    const times = pts.map(function (p) { return Date.parse(p.day + 'T00:00:00Z'); }), first = times[0], last = times[times.length - 1];
    const X = function (i) { return left + (times[i] - first) / Math.max(1, last - first) * (width - left - right); };
    const Y = function (v) { return top + (high - v) / Math.max(1e-9, high - low) * (height - top - bottom); };
    const svg = el('svg', { width: width, height: height, viewBox: '0 0 ' + width + ' ' + height, role: 'img', tabindex: 0, 'aria-label': box.dataset.label || 'Chart' });
    svg.style.cssText = 'display:block;max-width:100%;touch-action:pan-y;outline-offset:4px';
    marks.forEach(function (v) {
      el('line', { x1: left, x2: width - right, y1: Y(v), y2: Y(v), stroke: INK.grid, 'stroke-width': 1 }, svg);
      text(svg, left - 8, Y(v) + 4, pounds(v, true), { 'text-anchor': 'end' });
    });
    const labels = Math.min(pts.length, Math.max(2, Math.floor((width - left - right) / 90)));
    let before = -99;
    for (let n = 0; n < labels; n++) {
      const i = Math.round(n * (pts.length - 1) / Math.max(1, labels - 1)), x = X(i);
      if (x - before < 56) continue;
      before = x;
      text(svg, x, height - 6, dayText(pts[i].day), { 'text-anchor': n === 0 ? 'start' : n === labels - 1 ? 'end' : 'middle' });
    }
    data.series.forEach(function (s) {
      el('path', { d: pts.map(function (p, i) { return (i ? 'L' : 'M') + X(i).toFixed(1) + ' ' + Y(p[s.key]).toFixed(1); }).join(''), fill: 'none', stroke: s.colour,
        'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }, svg);
      el('circle', { cx: X(pts.length - 1), cy: Y(pts[pts.length - 1][s.key]), r: 4, fill: s.colour, stroke: INK.surface, 'stroke-width': 2 }, svg);
    });
    const hair = el('line', { y1: top, y2: height - bottom, stroke: INK.soft, 'stroke-width': 1, visibility: 'hidden' }, svg);
    const dots = data.series.map(function (s) { return el('circle', { r: 4, fill: s.colour, stroke: INK.surface, 'stroke-width': 2, visibility: 'hidden' }, svg); });
    const tip = tooltip(box);
    let at = -1;
    function show(i) {
      at = i;
      hair.setAttribute('x1', X(i));
      hair.setAttribute('x2', X(i));
      hair.setAttribute('visibility', 'visible');
      dots.forEach(function (dot, n) {
        dot.setAttribute('cx', X(i));
        dot.setAttribute('cy', Y(pts[i][data.series[n].key]));
        dot.setAttribute('visibility', 'visible');
      });
      tip.show(X(i), height / 2, dayText(pts[i].day, true), data.series.map(function (s) { return { value: pounds(pts[i][s.key]), name: s.name, colour: s.colour }; })
        .concat((data.extra || []).map(function (s) { return { value: pounds(pts[i][s.key]), name: s.name }; })));
    }
    function hide() {
      at = -1;
      [hair].concat(dots).forEach(function (n) { n.setAttribute('visibility', 'hidden'); });
      tip.hide();
    }
    svg.addEventListener('pointermove', function (event) {
      const x = event.clientX - svg.getBoundingClientRect().left;
      let best = 0;
      times.forEach(function (_, i) { if (Math.abs(X(i) - x) < Math.abs(X(best) - x)) best = i; });
      show(best);
    });
    svg.addEventListener('pointerleave', hide);
    svg.addEventListener('blur', hide);
    svg.addEventListener('focus', function () { if (at < 0 && svg.matches(':focus-visible')) show(pts.length - 1); });
    svg.addEventListener('keydown', function (event) {
      const move = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
      if (!move) return;
      event.preventDefault();
      show(Math.max(0, Math.min(pts.length - 1, (at < 0 ? pts.length - 1 : at) + move)));
    });
    box.insertBefore(svg, box.firstChild);
  }

  // ---- a week of hours: {"rows": ["Mon", ...], "cells": [[{"n": 2, "profit": 81.5} x 24] x 7], "max": 7}. One colour, more is lighter
  const RAMP = ['#0e3d7e', '#0f55ae', '#1f6fd0', '#4a92ea', '#86b8f5', '#cce3fd'];
  function heatmap(box, data) {
    const old = box.querySelector('svg');
    if (old) old.remove();
    const width = Math.max(260, box.clientWidth), left = 30, gap = 2, cell = Math.max(7, (width - left) / 24), tall = Math.min(26, Math.max(15, cell)), bottom = 40;
    const height = data.rows.length * tall + bottom;
    const svg = el('svg', { width: width, height: height, viewBox: '0 0 ' + width + ' ' + height, role: 'img', tabindex: 0, 'aria-label': box.dataset.label || 'Chart' });
    svg.style.cssText = 'display:block;max-width:100%;touch-action:pan-y;outline-offset:4px';
    const steps = Math.min(RAMP.length, data.max), first = steps < 3 ? 2 : 0;
    const shade = function (n) { return n ? RAMP[steps < 2 ? 3 : Math.min(RAMP.length - 1, first + Math.round((n - 1) / Math.max(1, data.max - 1) * (RAMP.length - 1 - first)))] : '#141d31'; };
    data.rows.forEach(function (name, r) {
      text(svg, 0, r * tall + tall / 2 + 4, name);
      data.cells[r].forEach(function (c, h) {
        el('rect', { x: left + h * cell, y: r * tall, width: cell - gap, height: tall - gap, rx: 2, fill: shade(c.n) }, svg);
      });
    });
    const base = data.rows.length * tall;
    [0, 6, 12, 18, 23].forEach(function (h) { text(svg, left + h * cell + (h === 23 ? cell - gap : 0), base + 13, (h < 10 ? '0' : '') + h + ':00', { 'text-anchor': h === 23 ? 'end' : 'start' }); });
    const keys = data.max > 1 ? Array.from(new Set([1, Math.ceil((1 + data.max) / 2), data.max])) : [1];
    let x = left;
    [0].concat(keys).forEach(function (n) {
      el('rect', { x: x, y: base + 24, width: 11, height: 11, rx: 2, fill: shade(n) }, svg);
      text(svg, x + 16, base + 34, n + (n === 1 ? ' win' : ' wins'));
      x += 64;
    });
    const ring = el('rect', { width: cell - gap + 2, height: tall - gap + 2, rx: 3, fill: 'none', stroke: INK.text, 'stroke-width': 1.5, visibility: 'hidden' }, svg);
    const tip = tooltip(box);
    let at = null;
    function show(r, h) {
      const c = data.cells[r][h];
      at = [r, h];
      ring.setAttribute('x', left + h * cell - 1);
      ring.setAttribute('y', r * tall - 1);
      ring.setAttribute('visibility', 'visible');
      const hour = function (v) { return (v < 10 ? '0' : '') + v + ':00'; };
      tip.show(left + (h + 0.5) * cell, (r + 0.5) * tall, data.rows[r] + ' ' + hour(h) + ' to ' + hour((h + 1) % 24),
        c.n ? [{ value: String(c.n), name: c.n === 1 ? 'win' : 'wins' }, { value: pounds(c.profit / c.n), name: 'average profit' }] : [{ value: 'None', name: 'in this period' }]);
    }
    function hide() { at = null; ring.setAttribute('visibility', 'hidden'); tip.hide(); }
    svg.addEventListener('pointermove', function (event) {
      const place = svg.getBoundingClientRect(), h = Math.floor((event.clientX - place.left - left) / cell), r = Math.floor((event.clientY - place.top) / tall);
      if (h >= 0 && h < 24 && r >= 0 && r < data.rows.length) show(r, h); else hide();
    });
    svg.addEventListener('pointerleave', hide);
    svg.addEventListener('blur', hide);
    svg.addEventListener('focus', function () { if (!at && svg.matches(':focus-visible')) show(0, 0); });
    svg.addEventListener('keydown', function (event) {
      const move = { ArrowLeft: [0, -1], ArrowRight: [0, 1], ArrowUp: [-1, 0], ArrowDown: [1, 0] }[event.key];
      if (!move) return;
      event.preventDefault();
      const from = at || [0, 0];
      show(Math.max(0, Math.min(data.rows.length - 1, from[0] + move[0])), Math.max(0, Math.min(23, from[1] + move[1])));
    });
    box.insertBefore(svg, box.firstChild);
  }

  const KINDS = { lines: lines, heatmap: heatmap };
  window.appCharts = { kinds: KINDS, el: el, text: text, pounds: pounds, ticks: ticks, tooltip: tooltip, dayText: dayText, INK: INK };

  function draw(box) {
    const data = box.querySelector('script[type="application/json"]');
    if (!data || !KINDS[box.dataset.chart]) return;
    box.style.position = 'relative';
    KINDS[box.dataset.chart](box, JSON.parse(data.textContent));
  }
  window.appCharts.draw = draw;

  function start() {
    document.querySelectorAll('[data-chart]').forEach(function (box) {
      draw(box);
      let width = box.clientWidth;
      if (window.ResizeObserver) new ResizeObserver(function () {
        if (Math.abs(box.clientWidth - width) < 2) return;
        width = box.clientWidth;
        draw(box);
      }).observe(box);
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();

  // ---- the what-if sliders: say so when an answer did not come, because the old one stays on the page
  document.addEventListener('DOMContentLoaded', function () {
    const form = document.getElementById('what-if-form'), note = document.getElementById('what-if-problem');
    if (!form || !note) return;
    function failed(event) {
      const status = event.detail.xhr ? event.detail.xhr.status : 0;
      note.textContent = status === 429 ? 'That was a lot of changes in one minute, so the answer below is out of date. Wait a minute, then move a slider again.'
        : 'That did not work, so the answer below is out of date. Please move a slider again.';
      note.hidden = false;
    }
    form.addEventListener('htmx:responseError', failed);
    form.addEventListener('htmx:sendError', failed);
    document.getElementById('what-if').addEventListener('htmx:afterSwap', function () { note.hidden = true; });
  });
})();
