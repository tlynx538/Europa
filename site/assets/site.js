// Europa site: theme toggle, mobile nav, install tabs, copy buttons, screenshot
// placeholders and the hero flow-field artwork. No dependencies.
(function () {
  'use strict';

  var root = document.documentElement;
  var THEME_KEY = 'europa.site.theme';

  // Theme ------------------------------------------------------------------

  function setTheme(theme) {
    root.setAttribute('data-theme', theme);
    try { localStorage.setItem(THEME_KEY, theme); } catch (e) { /* storage blocked */ }
    syncThemeButtons();
  }

  function syncThemeButtons() {
    var light = root.getAttribute('data-theme') === 'light';
    document.querySelectorAll('.theme-toggle').forEach(function (button) {
      button.setAttribute('aria-label', light ? 'Switch to dark theme' : 'Switch to light theme');
      button.setAttribute('title', light ? 'Dark theme' : 'Light theme');
    });
  }

  document.querySelectorAll('.theme-toggle').forEach(function (button) {
    button.addEventListener('click', function () {
      setTheme(root.getAttribute('data-theme') === 'light' ? 'dark' : 'light');
    });
  });
  syncThemeButtons();

  // Mobile nav -------------------------------------------------------------

  var navToggle = document.querySelector('.nav-toggle');
  var nav = document.getElementById('site-nav');
  if (navToggle && nav) {
    navToggle.addEventListener('click', function () {
      var open = navToggle.getAttribute('aria-expanded') !== 'true';
      navToggle.setAttribute('aria-expanded', String(open));
      navToggle.querySelector('.nav-toggle-sign').textContent = open ? '−' : '+';
      nav.classList.toggle('open', open);
    });
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && nav.classList.contains('open')) {
        navToggle.click();
        navToggle.focus();
      }
    });
  }

  // Tabs -------------------------------------------------------------------

  document.querySelectorAll('[role="tablist"]').forEach(function (list) {
    var tabs = Array.prototype.slice.call(list.querySelectorAll('[role="tab"]'));
    function select(tab, focus) {
      tabs.forEach(function (other) {
        var selected = other === tab;
        other.setAttribute('aria-selected', String(selected));
        other.tabIndex = selected ? 0 : -1;
        document.getElementById(other.getAttribute('aria-controls')).hidden = !selected;
      });
      if (focus) tab.focus();
    }
    tabs.forEach(function (tab, index) {
      tab.addEventListener('click', function () { select(tab, false); });
      tab.addEventListener('keydown', function (event) {
        var step = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0;
        if (!step) return;
        event.preventDefault();
        select(tabs[(index + step + tabs.length) % tabs.length], true);
      });
    });
  });

  // Copy buttons -----------------------------------------------------------

  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text);
    return new Promise(function (resolve, reject) {
      var area = document.createElement('textarea');
      area.value = text;
      area.setAttribute('readonly', '');
      area.style.position = 'fixed';
      area.style.opacity = '0';
      document.body.appendChild(area);
      area.select();
      var ok = document.execCommand('copy');
      document.body.removeChild(area);
      if (ok) resolve(); else reject(new Error('copy failed'));
    });
  }

  document.querySelectorAll('pre').forEach(function (pre) {
    var wrapper = pre.parentElement;
    if (!wrapper.classList.contains('code')) {
      wrapper = document.createElement('div');
      wrapper.className = 'code';
      pre.parentNode.insertBefore(wrapper, pre);
      wrapper.appendChild(pre);
    }
    var button = document.createElement('button');
    button.type = 'button';
    button.className = 'copy';
    button.textContent = 'Copy';
    button.setAttribute('aria-label', 'Copy code');
    var timer = 0;
    button.addEventListener('click', function () {
      copyText(pre.innerText.replace(/\n$/, '')).then(function () {
        button.textContent = 'Copied';
        button.setAttribute('data-copied', '');
        clearTimeout(timer);
        timer = setTimeout(function () {
          button.textContent = 'Copy';
          button.removeAttribute('data-copied');
        }, 1600);
      }, function () {
        button.textContent = 'Select and copy';
      });
    });
    wrapper.appendChild(button);
  });

  // Screenshots that are not there yet show a calm placeholder.

  document.querySelectorAll('.shot img').forEach(function (img) {
    function missing() { img.closest('.shot').classList.add('missing'); }
    if (img.complete && img.naturalWidth === 0 && img.currentSrc) missing();
    img.addEventListener('error', missing);
  });

  // Hero artwork -----------------------------------------------------------

  var canvas = document.querySelector('.art canvas');
  if (canvas) flowField(canvas);

  function flowField(canvas) {
    var box = canvas.parentElement;
    var ctx = canvas.getContext('2d');
    if (!ctx) return;

    var MAX = 960;
    var px = new Float32Array(MAX), py = new Float32Array(MAX);
    var ox = new Float32Array(MAX), oy = new Float32Array(MAX);
    var vx = new Float32Array(MAX), vy = new Float32Array(MAX);
    var life = new Float32Array(MAX);

    var width = 0, height = 0, dpr = 1, count = 0, simple = false;
    var colorMain = '', colorMuted = '';
    var time = Math.random() * 10000;
    var visible = true, running = false, frame = 0, last = 0;
    var reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
    var coarse = window.matchMedia('(pointer: coarse)');

    // Pointer influence eases in on movement and back out on leave.
    var pointer = { x: 0, y: 0, active: false, strength: 0 };

    function readColors() {
      var style = getComputedStyle(root);
      colorMain = style.getPropertyValue('--accent').trim();
      colorMuted = style.getPropertyValue('--muted').trim();
    }

    // Smooth angle field in box-relative units, so the swirls look alike at any size.
    var inv = 1;
    function field(x, y, t) {
      var u = x * inv, v = y * inv;
      return (Math.sin(u * 7.1 + t * 0.00023) +
              Math.cos(v * 8.3 - t * 0.00019) +
              Math.sin((u + v) * 4.7 - t * 0.00011) +
              Math.cos((u - v) * 11.0 + t * 0.00017) * 0.5) * 1.25;
    }

    function spawn(i) {
      px[i] = ox[i] = Math.random() * width;
      py[i] = oy[i] = Math.random() * height;
      vx[i] = vy[i] = 0;
      life[i] = 60 + Math.random() * 200;
    }

    function resize() {
      var rect = box.getBoundingClientRect();
      width = Math.max(1, rect.width);
      height = Math.max(1, rect.height);
      inv = 1 / Math.min(width, height);
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      simple = width < 520 || coarse.matches;
      var full = Math.min(MAX, Math.round(width * height / 260));
      count = simple ? Math.round(full / 3) : full;
      for (var i = 0; i < count; i++) spawn(i);
      if (reduced.matches) drawStatic();
    }

    function step() {
      var t = time;
      var s = pointer.strength;
      var radius = Math.min(width, height) * 0.28;
      var r2 = radius * radius;
      var mx = pointer.x, my = pointer.y;
      for (var i = 0; i < count; i++) {
        var x = px[i], y = py[i];
        var a = field(x, y, t);
        var nx = vx[i] * 0.9 + Math.cos(a) * 0.16;
        var ny = vy[i] * 0.9 + Math.sin(a) * 0.16;
        if (s > 0.01) {
          var dx = x - mx, dy = y - my;
          var d2 = dx * dx + dy * dy;
          if (d2 < r2 && d2 > 1) {
            var d = Math.sqrt(d2);
            var f = (1 - d / radius) * s;
            // Swirl around the pointer with a gentle push outwards.
            nx += (-dy / d * 0.9 + dx / d * 0.35) * f;
            ny += (dx / d * 0.9 + dy / d * 0.35) * f;
          }
        }
        vx[i] = nx; vy[i] = ny;
        ox[i] = x; oy[i] = y;
        px[i] = x + nx; py[i] = y + ny;
        life[i] -= 1;
        if (life[i] <= 0 || px[i] < -4 || py[i] < -4 || px[i] > width + 4 || py[i] > height + 4) spawn(i);
      }
    }

    function draw() {
      // Fade old trails towards transparent so the page background shows through.
      ctx.globalCompositeOperation = 'destination-out';
      ctx.globalAlpha = 0.06;
      ctx.fillRect(0, 0, width, height);
      ctx.globalCompositeOperation = 'source-over';
      ctx.lineWidth = 1.1;
      ctx.lineCap = 'round';

      // Three passes keep the path batching cheap: accent lines, muted lines, triangles.
      ctx.strokeStyle = colorMain;
      ctx.globalAlpha = 0.85;
      ctx.beginPath();
      for (var i = 0; i < count; i += 2) {
        ctx.moveTo(ox[i], oy[i]);
        ctx.lineTo(px[i], py[i]);
      }
      ctx.stroke();

      ctx.strokeStyle = colorMuted;
      ctx.globalAlpha = 0.45;
      ctx.beginPath();
      for (var j = 1; j < count; j += 2) {
        ctx.moveTo(ox[j], oy[j]);
        ctx.lineTo(px[j], py[j]);
      }
      ctx.stroke();

      if (!simple) {
        ctx.fillStyle = colorMain;
        ctx.globalAlpha = 0.5;
        ctx.beginPath();
        for (var k = 0; k < count; k += 13) {
          var vxk = vx[k], vyk = vy[k];
          var len = Math.sqrt(vxk * vxk + vyk * vyk) || 1;
          var ux = vxk / len * 3.2, uy = vyk / len * 3.2;
          ctx.moveTo(px[k] + ux, py[k] + uy);
          ctx.lineTo(px[k] - ux - uy * 0.6, py[k] - uy + ux * 0.6);
          ctx.lineTo(px[k] - ux + uy * 0.6, py[k] - uy - ux * 0.6);
        }
        ctx.fill();
      }
      ctx.globalAlpha = 1;
    }

    // Reduced motion: trace the field once as calm streamlines.
    function drawStatic() {
      ctx.clearRect(0, 0, width, height);
      ctx.lineWidth = 1;
      ctx.lineCap = 'round';
      var lines = simple ? 90 : 220;
      for (var pass = 0; pass < 2; pass++) {
        ctx.strokeStyle = pass ? colorMuted : colorMain;
        ctx.globalAlpha = pass ? 0.4 : 0.7;
        ctx.beginPath();
        for (var i = pass; i < lines; i += 2) {
          var x = (i * 0.618034 % 1) * width;
          var y = (i * 0.754877 % 1) * height;
          ctx.moveTo(x, y);
          for (var n = 0; n < 36; n++) {
            var a = field(x, y, 0);
            x += Math.cos(a) * 2.4;
            y += Math.sin(a) * 2.4;
            ctx.lineTo(x, y);
          }
        }
        ctx.stroke();
      }
      ctx.globalAlpha = 1;
    }

    function loop(now) {
      if (!running) return;
      var dt = last ? Math.min(now - last, 50) : 16;
      last = now;
      time += dt;
      pointer.strength += ((pointer.active ? 1 : 0) - pointer.strength) * (pointer.active ? 0.12 : 0.04);
      step();
      draw();
      frame = requestAnimationFrame(loop);
    }

    function update() {
      var should = visible && !document.hidden && !reduced.matches;
      if (should && !running) {
        running = true;
        last = 0;
        frame = requestAnimationFrame(loop);
      } else if (!should && running) {
        running = false;
        cancelAnimationFrame(frame);
      }
      if (reduced.matches) drawStatic();
    }

    function onPointer(event) {
      var rect = canvas.getBoundingClientRect();
      pointer.x = event.clientX - rect.left;
      pointer.y = event.clientY - rect.top;
      pointer.active = true;
    }
    function onLeave() { pointer.active = false; }

    box.addEventListener('pointermove', onPointer);
    box.addEventListener('pointerdown', onPointer);
    box.addEventListener('pointerleave', onLeave);
    box.addEventListener('pointercancel', onLeave);
    box.addEventListener('pointerup', function (event) {
      if (event.pointerType !== 'mouse') onLeave();
    });

    readColors();
    new MutationObserver(function () {
      readColors();
      ctx.clearRect(0, 0, width, height);
      if (reduced.matches) drawStatic();
    }).observe(root, { attributes: true, attributeFilter: ['data-theme'] });

    new ResizeObserver(resize).observe(box);
    new IntersectionObserver(function (entries) {
      visible = entries[entries.length - 1].isIntersecting;
      update();
    }).observe(box);
    document.addEventListener('visibilitychange', update);
    reduced.addEventListener('change', function () {
      ctx.clearRect(0, 0, width, height);
      update();
    });
    coarse.addEventListener('change', resize);
    resize();
    update();
  }

  // Footer credit ----------------------------------------------------------

  var creditCanvas = document.querySelector('.credit-torus');
  if (creditCanvas) torus(creditCanvas);

  // A slowly revolving wireframe torus: circles around the tube plus a few
  // circles around the axis, projected with a little perspective.
  function torus(canvas) {
    var ctx = canvas.getContext('2d');
    if (!ctx) return;

    var MAJOR = 1, MINOR = 0.46;
    var TUBES = 24, TUBE_STEPS = 20;   // circles around the tube
    var RINGS = 4, RING_STEPS = 56;    // circles around the axis
    var COUNT = TUBES * TUBE_STEPS + RINGS * RING_STEPS;
    var EXTENT = MAJOR + MINOR;
    var CAMERA = 4.2;
    // Largest projected radius of a sphere around the torus is EXTENT·CAMERA/√(CAMERA²−EXTENT²).
    var FIT = 0.94 * Math.sqrt(CAMERA * CAMERA - EXTENT * EXTENT) / (CAMERA * EXTENT);

    // Every circle is closed, so there is one segment per point.
    var bx = new Float32Array(COUNT), by = new Float32Array(COUNT), bz = new Float32Array(COUNT);
    var sx = new Float32Array(COUNT), sy = new Float32Array(COUNT), sz = new Float32Array(COUNT);
    var segA = new Uint16Array(COUNT), segB = new Uint16Array(COUNT);
    var layer = new Uint8Array(COUNT);
    var ALPHA = [0.22, 0.5, 0.95];

    var n = 0;
    function point(u, v, next) {
      var w = MAJOR + MINOR * Math.cos(v);
      bx[n] = w * Math.cos(u);
      by[n] = w * Math.sin(u);
      bz[n] = MINOR * Math.sin(v);
      segA[n] = n;
      segB[n] = next;
      n++;
    }
    var TAU = Math.PI * 2, start, i, j;
    for (i = 0; i < TUBES; i++) {
      start = n;
      for (j = 0; j < TUBE_STEPS; j++) {
        point(i / TUBES * TAU, j / TUBE_STEPS * TAU, start + (j + 1) % TUBE_STEPS);
      }
    }
    for (i = 0; i < RINGS; i++) {
      start = n;
      for (j = 0; j < RING_STEPS; j++) {
        point(j / RING_STEPS * TAU, (i / RINGS + 0.25) * TAU, start + (j + 1) % RING_STEPS);
      }
    }

    var size = 0, color = '';
    var time = 0, last = 0, frame = 0;
    var visible = false, running = false;
    var reduced = window.matchMedia('(prefers-reduced-motion: reduce)');

    function readColor() { color = getComputedStyle(root).getPropertyValue('--accent').trim(); }

    function resize() {
      size = Math.max(1, canvas.getBoundingClientRect().width);
      var dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = canvas.height = Math.round(size * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      draw();
    }

    function draw() {
      // Spin around its own axis while the axis sways, mostly facing the viewer.
      var spin = time * 0.00022;
      var tilt = 0.42 + Math.sin(time * 0.00029) * 0.22;
      var turn = Math.sin(time * 0.00017) * 0.38;
      var cs = Math.cos(spin), ss = Math.sin(spin);
      var ct = Math.cos(tilt), st = Math.sin(tilt);
      var cr = Math.cos(turn), sr = Math.sin(turn);
      var half = size / 2;
      var scale = FIT * half;
      for (var k = 0; k < COUNT; k++) {
        var x = bx[k] * cs - by[k] * ss;
        var y1 = bx[k] * ss + by[k] * cs;
        var z1 = bz[k];
        var y = y1 * ct - z1 * st;
        var z2 = y1 * st + z1 * ct;
        var x3 = x * cr + z2 * sr;
        var z = z2 * cr - x * sr;
        var f = scale * CAMERA / (CAMERA - z);
        sx[k] = half + x3 * f;
        sy[k] = half + y * f;
        sz[k] = z;
      }
      for (var s = 0; s < COUNT; s++) {
        var depth = (sz[segA[s]] + sz[segB[s]]) / (2 * EXTENT); // -1 back … 1 front
        layer[s] = depth < -0.3 ? 0 : depth < 0.3 ? 1 : 2;
      }

      ctx.clearRect(0, 0, size, size);
      ctx.strokeStyle = color;
      ctx.lineWidth = 0.6;
      ctx.lineCap = 'round';
      for (var l = 0; l < 3; l++) {
        ctx.globalAlpha = ALPHA[l];
        ctx.beginPath();
        for (var q = 0; q < COUNT; q++) {
          if (layer[q] !== l) continue;
          ctx.moveTo(sx[segA[q]], sy[segA[q]]);
          ctx.lineTo(sx[segB[q]], sy[segB[q]]);
        }
        ctx.stroke();
      }
      ctx.globalAlpha = 1;
    }

    function creditLoop(now) {
      if (!running) return;
      time += last ? Math.min(now - last, 50) : 16;
      last = now;
      draw();
      frame = requestAnimationFrame(creditLoop);
    }

    function update() {
      var should = visible && !document.hidden && !reduced.matches;
      if (should && !running) {
        running = true;
        last = 0;
        frame = requestAnimationFrame(creditLoop);
      } else if (!should && running) {
        running = false;
        cancelAnimationFrame(frame);
      }
    }

    readColor();
    new MutationObserver(function () {
      readColor();
      draw();
    }).observe(root, { attributes: true, attributeFilter: ['data-theme'] });
    new ResizeObserver(resize).observe(canvas);
    new IntersectionObserver(function (entries) {
      visible = entries[entries.length - 1].isIntersecting;
      update();
    }).observe(canvas);
    document.addEventListener('visibilitychange', update);
    reduced.addEventListener('change', update);
  }
})();
