// Europa site: the guided workflow tour on the landing page. CSS runs the zoom
// and the progress bar; this file only holds state and reacts to events.
(function () {
  'use strict';

  var tour = document.querySelector('.tour');
  if (!tour) return;

  var box = tour.querySelector('.tour-slides');
  var slides = Array.prototype.slice.call(tour.querySelectorAll('.tour-slide'));
  var steps = tour.querySelector('.tour-steps');
  var count = tour.querySelector('.tour-count');
  var toggle = tour.querySelector('[data-tour="toggle"]');
  var reducedQuery = window.matchMedia('(prefers-reduced-motion: reduce)');

  var state = {
    index: 0,
    playing: true, // the visitor's choice; manual navigation turns it off
    reduced: reducedQuery.matches,
    onscreen: false,
    hidden: document.hidden
  };

  // Camera: scale the screenshot so the focus region fills the frame, and move
  // the region's centre to the frame's centre without showing past the edges.
  // Translations are percentages of the image, which is exactly the frame.
  function camera(slide, attr, prefix, width, height) {
    var r = slide.getAttribute(attr).split(/\s+/).map(Number);
    var s = Math.min(width / (r[2] - r[0]), height / (r[3] - r[1]));
    var cx = (r[0] + r[2]) / 2 / width;
    var cy = (r[1] + r[3]) / 2 / height;
    var tx = Math.min(0, Math.max(1 - s, 0.5 - s * cx));
    var ty = Math.min(0, Math.max(1 - s, 0.5 - s * cy));
    slide.style.setProperty('--' + prefix + 'x', (tx * 100).toFixed(2) + '%');
    slide.style.setProperty('--' + prefix + 'y', (ty * 100).toFixed(2) + '%');
    slide.style.setProperty('--' + prefix + 's', s.toFixed(3));
  }

  var segs = slides.map(function (slide, i) {
    var img = slide.querySelector('img');
    var width = Number(img.getAttribute('width'));
    var height = Number(img.getAttribute('height'));
    camera(slide, 'data-focus', 'w', width, height);
    camera(slide, 'data-focus-narrow', 'n', width, height);
    img.addEventListener('dragstart', function (event) { event.preventDefault(); });
    img.addEventListener('load', render);

    var seg = document.createElement('button');
    seg.type = 'button';
    seg.className = 'tour-seg';
    seg.setAttribute('aria-label', 'Step ' + (i + 1) + ': ' + slide.querySelector('.tour-caption strong').textContent.replace(/\.$/, ''));
    seg.innerHTML = '<span class="tour-track"><span class="tour-fill"></span></span>';
    seg.addEventListener('click', function () { go(i, true); });
    steps.appendChild(seg);
    return seg;
  });

  function render() {
    var auto = state.playing && !state.reduced;
    slides.forEach(function (slide, i) { slide.classList.toggle('is-active', i === state.index); });
    segs.forEach(function (seg, i) {
      seg.classList.toggle('is-done', i < state.index);
      seg.classList.toggle('is-active', i === state.index);
      if (i === state.index) seg.setAttribute('aria-current', 'step');
      else seg.removeAttribute('aria-current');
    });
    count.textContent = 'Step ' + (state.index + 1) + ' of ' + slides.length;
    tour.classList.toggle('is-playing', auto);
    tour.classList.toggle('is-reduced', state.reduced);
    // Hold the zoom and the clock until the visitor can see the screenshot.
    var loaded = slides[state.index].querySelector('img').complete;
    tour.classList.toggle('is-idle', !state.onscreen || state.hidden || !loaded);
    box.setAttribute('aria-live', auto ? 'off' : 'polite');
    toggle.hidden = state.reduced;
    toggle.setAttribute('aria-label', auto ? 'Pause the tour' : 'Play the tour');
  }

  function go(index, manual) {
    state.index = (index + slides.length) % slides.length;
    if (manual) state.playing = false;
    render();
  }

  // The active progress bar finishing is the auto-advance clock, so pausing the
  // CSS animation (paused, offscreen, hidden tab) also stops advancing.
  steps.addEventListener('animationend', function (event) {
    if (event.animationName === 'tour-progress') go(state.index + 1, false);
  });

  tour.querySelector('[data-tour="prev"]').addEventListener('click', function () { go(state.index - 1, true); });
  tour.querySelector('[data-tour="next"]').addEventListener('click', function () { go(state.index + 1, true); });
  toggle.addEventListener('click', function () {
    state.playing = !state.playing;
    render();
  });

  tour.addEventListener('keydown', function (event) {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    var keys = { ArrowLeft: state.index - 1, ArrowRight: state.index + 1, Home: 0, End: slides.length - 1 };
    if (!(event.key in keys)) return;
    event.preventDefault();
    go(keys[event.key], true);
  });

  var swipe = null;
  box.addEventListener('pointerdown', function (event) {
    if (event.isPrimary && event.button === 0) swipe = { id: event.pointerId, x: event.clientX, y: event.clientY };
  });
  box.addEventListener('pointerup', function (event) {
    if (!swipe || event.pointerId !== swipe.id) return;
    var dx = event.clientX - swipe.x;
    var dy = event.clientY - swipe.y;
    swipe = null;
    if (Math.abs(dx) > 40 && Math.abs(dx) > Math.abs(dy) * 1.5) go(state.index + (dx < 0 ? 1 : -1), true);
  });
  box.addEventListener('pointercancel', function () { swipe = null; });

  if ('IntersectionObserver' in window) {
    new IntersectionObserver(function (entries) {
      state.onscreen = entries[entries.length - 1].intersectionRatio >= 0.25;
      render();
    }, { threshold: [0, 0.25] }).observe(tour);
  } else {
    state.onscreen = true;
  }

  document.addEventListener('visibilitychange', function () {
    state.hidden = document.hidden;
    render();
  });

  reducedQuery.addEventListener('change', function (event) {
    state.reduced = event.matches;
    render();
  });

  tour.classList.add('is-ready');
  render();
})();
