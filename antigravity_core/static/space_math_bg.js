/**
 * space_math_bg.js — Antigravity OS high-tech "space + math" ambient background.
 * Lightweight canvas animation: drifting starfield with faint constellation
 * lines plus slowly rising math glyphs (NBHM-flavored: ∑ ∫ π √ ∞ Δ θ λ ≈ ∂).
 * Fully decorative — sits behind page content (z-index 0, pointer-events none)
 * and never intercepts clicks/scrolls.
 */
(function () {
  'use strict';

  const reduceMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  function init() {
    let canvas = document.getElementById('space-math-canvas');
    if (!canvas) {
      canvas = document.createElement('canvas');
      canvas.id = 'space-math-canvas';
      canvas.style.cssText = 'position:fixed;inset:0;z-index:0;pointer-events:none;display:block;';
      document.body.insertBefore(canvas, document.body.firstChild);
    }
    const ctx = canvas.getContext('2d');
    const GLYPHS = ['∑', '∫', 'π', '√', '∞', 'Δ', 'θ', 'λ', '≈', '∂', 'Ω', '⊕'];

    let dpr = Math.min(window.devicePixelRatio || 1, 2);
    let w = 0, h = 0;
    let stars = [];
    let glyphs = [];

    function sizeCanvas() {
      w = window.innerWidth;
      h = window.innerHeight;
      canvas.width = w * dpr;
      canvas.height = h * dpr;
      canvas.style.width = w + 'px';
      canvas.style.height = h + 'px';
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }

    function seed() {
      const starCount = Math.min(70, Math.round((w * h) / 18000));
      stars = Array.from({ length: starCount }, () => ({
        x: Math.random() * w,
        y: Math.random() * h,
        r: Math.random() * 1.4 + 0.3,
        vy: Math.random() * 0.06 + 0.015,
        twinklePhase: Math.random() * Math.PI * 2,
      }));

      const glyphCount = Math.min(10, Math.round(w / 140));
      glyphs = Array.from({ length: glyphCount }, () => spawnGlyph(Math.random() * h));
    }

    function spawnGlyph(startY) {
      return {
        ch: GLYPHS[Math.floor(Math.random() * GLYPHS.length)],
        x: Math.random() * w,
        y: startY,
        size: Math.random() * 14 + 16,
        vy: Math.random() * 0.12 + 0.05,
        opacity: Math.random() * 0.08 + 0.05,
      };
    }

    function draw() {
      ctx.clearRect(0, 0, w, h);

      // Constellation lines between nearby stars — faint, high-tech grid feel.
      ctx.strokeStyle = 'rgba(0, 229, 255, 0.07)';
      ctx.lineWidth = 1;
      for (let i = 0; i < stars.length; i++) {
        for (let j = i + 1; j < stars.length; j++) {
          const dx = stars[i].x - stars[j].x;
          const dy = stars[i].y - stars[j].y;
          const dist2 = dx * dx + dy * dy;
          if (dist2 < 120 * 120) {
            ctx.beginPath();
            ctx.moveTo(stars[i].x, stars[i].y);
            ctx.lineTo(stars[j].x, stars[j].y);
            ctx.stroke();
          }
        }
      }

      // Stars — soft twinkle.
      const t = performance.now() / 1000;
      stars.forEach(s => {
        const twinkle = 0.5 + 0.5 * Math.sin(t * 1.2 + s.twinklePhase);
        ctx.fillStyle = `rgba(226, 232, 248, ${0.25 + twinkle * 0.5})`;
        ctx.beginPath();
        ctx.arc(s.x, s.y, s.r, 0, Math.PI * 2);
        ctx.fill();
        if (!reduceMotion) {
          s.y -= s.vy;
          if (s.y < -5) { s.y = h + 5; s.x = Math.random() * w; }
        }
      });

      // Math glyphs — slow rising, fading NBHM-flavored symbols.
      ctx.font = '16px "JetBrains Mono", monospace';
      ctx.textAlign = 'center';
      glyphs.forEach((g, idx) => {
        ctx.font = `${g.size}px "JetBrains Mono", monospace`;
        ctx.fillStyle = `rgba(124, 58, 237, ${g.opacity})`;
        ctx.fillText(g.ch, g.x, g.y);
        if (!reduceMotion) {
          g.y -= g.vy;
          if (g.y < -30) glyphs[idx] = spawnGlyph(h + 30);
        }
      });
    }

    let rafId = null;
    function loop() {
      draw();
      if (!reduceMotion) rafId = requestAnimationFrame(loop);
    }

    function start() {
      if (rafId) cancelAnimationFrame(rafId);
      if (document.visibilityState === 'visible') loop();
    }

    sizeCanvas();
    seed();
    draw();
    if (!reduceMotion) start();

    window.addEventListener('resize', () => { sizeCanvas(); seed(); draw(); });
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') start();
      else if (rafId) { cancelAnimationFrame(rafId); rafId = null; }
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
