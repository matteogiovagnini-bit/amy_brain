// Campo visivo di Amy: rete neuronale a tutto schermo e nucleo luminoso.
// Ispirato all'HUD di Jarvis (MIT), riscritto per lo stato e i colori di Amy.
// Canvas locale, nessuna risorsa esterna. Rispetta «Movimento: ridotto» e
// prefers-reduced-motion disegnando un solo fotogramma statico.
(function () {
  "use strict";

  const TAU = Math.PI * 2;
  const ACTIVE_STATES = new Set([
    "conversation",
    "processing",
    "executing",
    "speaking",
    "waiting_confirmation",
    "interrupted",
    "error",
  ]);
  const FRAME_INTERVAL = 1 / 24;
  const SLOW_FRAME_INTERVAL = 1 / 12;
  const STATES = {
    idle: { speed: 0.65, glow: 0.7 },
    listening: { speed: 1.1, glow: 1.05 },
    conversation: { speed: 1.0, glow: 0.95 },
    processing: { speed: 1.5, glow: 1.2 },
    executing: { speed: 1.45, glow: 1.2 },
    speaking: { speed: 1.15, glow: 1.05 },
    waiting_confirmation: { speed: 0.95, glow: 1.0 },
    interrupted: { speed: 0.8, glow: 0.85 },
    error: { speed: 0.65, glow: 0.8 },
    offline: { speed: 0.4, glow: 0.45 },
  };

  let canvas = null;
  let ctx = null;
  let width = 0;
  let height = 0;
  let dpr = 1;
  let nodes = [];
  let raf = 0;
  let running = false;
  let last = 0;
  let time = 0;
  let state = "idle";
  let reduced = false;
  let active = false;
  let focused = true;
  let accumulator = 0;
  let resizeObserver = null;

  function random(min, max) {
    return min + Math.random() * (max - min);
  }

  function color(name, fallback) {
    const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return value || fallback;
  }

  function motionReduced() {
    const flag = document.documentElement.getAttribute("data-motion");
    const media = window.matchMedia
      ? window.matchMedia("(prefers-reduced-motion: reduce)").matches
      : false;
    return flag === "off" || (flag !== "full" && media);
  }

  function seed() {
    const count = Math.max(38, Math.min(86, Math.round((width * height) / 26000)));
    const cx = width / 2;
    const cy = height * 0.46;
    const rx = Math.min(width * 0.42, 620);
    const ry = Math.min(height * 0.38, 420);
    nodes = [];
    for (let i = 0; i < count; i += 1) {
      const angle = random(0, TAU);
      const radius = random(0.72, 1.16);
      nodes.push({
        angle: angle,
        radius: radius,
        baseRadius: radius,
        drift: random(0.012, 0.055) * (Math.random() < 0.5 ? -1 : 1),
        wobble: random(0.4, 1.2),
        phase: random(0, TAU),
        size: random(1.1, 2.8),
        cx: cx,
        cy: cy,
        rx: rx,
        ry: ry,
      });
    }
  }

  function resize() {
    if (!canvas) return;
    width = Math.max(1, window.innerWidth);
    height = Math.max(1, window.innerHeight);
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    canvas.style.width = width + "px";
    canvas.style.height = height + "px";
    if (ctx) ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    seed();
    if (reduced || !active) draw(0);
  }

  function position(node) {
    const radius = node.radius + Math.sin(time * node.wobble + node.phase) * 0.025;
    return {
      x: node.cx + Math.cos(node.angle) * node.rx * radius,
      y: node.cy + Math.sin(node.angle) * node.ry * radius,
    };
  }

  function drawRings(min, cfg) {
    const cx = width / 2;
    const cy = height * 0.46;
    const base = Math.min(width, height);
    const accent = color("--cyan", "#2ea8ff");
    const blue = color("--blue", "#1b86d9");

    // Alone del nucleo.
    const glow = ctx.createRadialGradient(cx, cy, 0, cx, cy, base * 0.22);
    glow.addColorStop(0, "rgba(210, 250, 255, " + (0.34 * cfg.glow).toFixed(3) + ")");
    glow.addColorStop(0.22, "rgba(46, 168, 255, " + (0.22 * cfg.glow).toFixed(3) + ")");
    glow.addColorStop(1, "rgba(2, 6, 12, 0)");
    ctx.fillStyle = glow;
    ctx.beginPath();
    ctx.arc(cx, cy, base * 0.24, 0, TAU);
    ctx.fill();

    ctx.save();
    ctx.translate(cx, cy);
    const rings = [
      { r: base * 0.15, w: 1, a: 0.28, dash: [] },
      { r: base * 0.205, w: 1.4, a: 0.5, dash: [70, 26, 18, 26], spin: 30 },
      { r: base * 0.265, w: 1, a: 0.24, dash: [3, 9], spin: -70 },
      { r: base * 0.32, w: 1.2, a: 0.16, dash: [120, 40], spin: 55 },
    ];
    for (const ring of rings) {
      ctx.save();
      ctx.rotate(((ring.spin || 0) * time * 0.01) % TAU);
      ctx.strokeStyle = ring.a > 0.35 ? accent : blue;
      ctx.globalAlpha = ring.a * cfg.glow;
      ctx.lineWidth = ring.w;
      ctx.setLineDash(ring.dash);
      ctx.beginPath();
      ctx.arc(0, 0, ring.r, 0, TAU);
      ctx.stroke();
      ctx.restore();
    }

    // Tacche radiali.
    ctx.globalAlpha = 0.28 * cfg.glow;
    ctx.strokeStyle = accent;
    ctx.lineWidth = 1;
    for (let i = 0; i < 48; i += 1) {
      const angle = (i / 48) * TAU;
      const inner = base * 0.335;
      const outer = inner + (i % 5 === 0 ? 8 : 4);
      ctx.beginPath();
      ctx.moveTo(Math.cos(angle) * inner, Math.sin(angle) * inner);
      ctx.lineTo(Math.cos(angle) * outer, Math.sin(angle) * outer);
      ctx.stroke();
    }

    // Archi luminosi.
    ctx.globalAlpha = 0.55 * cfg.glow;
    ctx.strokeStyle = accent;
    ctx.lineWidth = 3;
    ctx.lineCap = "round";
    for (let i = 0; i < 3; i += 1) {
      const start = time * 0.08 + i * 2.1;
      ctx.beginPath();
      ctx.arc(0, 0, base * (0.19 + i * 0.025), start, start + 0.55);
      ctx.stroke();
    }
    ctx.restore();
  }

  function draw(delta) {
    if (!ctx) return;
    const cfg = STATES[state] || STATES.idle;
    const min = Math.min(width, height);
    ctx.clearRect(0, 0, width, height);
    ctx.globalCompositeOperation = "lighter";
    drawRings(min, cfg);

    const points = nodes.map(position);
    const linkDistance = Math.min(width * 0.22, height * 0.24);
    for (let i = 0; i < points.length; i += 1) {
      for (let j = i + 1; j < points.length; j += 1) {
        const dx = points[i].x - points[j].x;
        const dy = points[i].y - points[j].y;
        const distance = Math.hypot(dx, dy);
        if (distance > linkDistance) continue;
        const alpha = (1 - distance / linkDistance) * 0.22 * cfg.glow;
        ctx.strokeStyle = "rgba(46, 168, 255, " + alpha.toFixed(3) + ")";
        ctx.lineWidth = 0.6;
        ctx.beginPath();
        ctx.moveTo(points[i].x, points[i].y);
        ctx.lineTo(points[j].x, points[j].y);
        ctx.stroke();
      }
    }

    for (let i = 0; i < nodes.length; i += 1) {
      const node = nodes[i];
      const point = points[i];
      const pulse = 0.72 + 0.28 * Math.sin(time * 1.2 + node.phase);
      const radius = node.size * (1 + 0.14 * Math.sin(time * 0.8 + node.phase));
      ctx.fillStyle = "rgba(46, 168, 255, " + (0.065 * pulse * cfg.glow).toFixed(3) + ")";
      ctx.beginPath();
      ctx.arc(point.x, point.y, radius * 5.5, 0, TAU);
      ctx.fill();
      ctx.fillStyle = "rgba(207, 232, 255, " + (0.78 * pulse * cfg.glow).toFixed(3) + ")";
      ctx.beginPath();
      ctx.arc(point.x, point.y, radius, 0, TAU);
      ctx.fill();
      ctx.fillStyle = "rgba(255, 255, 255, " + (0.55 * pulse).toFixed(3) + ")";
      ctx.beginPath();
      ctx.arc(point.x, point.y, Math.max(0.35, radius * 0.3), 0, TAU);
      ctx.fill();
    }

    ctx.globalCompositeOperation = "source-over";
  }

  function frameInterval() {
    return ACTIVE_STATES.has(state) ? FRAME_INTERVAL : SLOW_FRAME_INTERVAL;
  }

  function frame(timestamp) {
    if (!running) return;
    if (reduced || !active || document.hidden || !focused) {
      stop();
      draw(0);
      return;
    }
    if (!last) last = timestamp;
    const delta = Math.min(0.1, (timestamp - last) / 1000);
    last = timestamp;
    accumulator += delta;
    if (accumulator < frameInterval()) {
      raf = window.requestAnimationFrame(frame);
      return;
    }
    const step = Math.min(accumulator, 0.1);
    accumulator = 0;
    time += step * ((STATES[state] || STATES.idle).speed);
    for (const node of nodes) {
      node.angle += node.drift * step;
      if (node.angle > TAU) node.angle -= TAU;
      if (node.angle < 0) node.angle += TAU;
    }
    draw(step);
    raf = window.requestAnimationFrame(frame);
  }

  function start() {
    canvas = document.getElementById("neuronField");
    if (!canvas) return;
    ctx = canvas.getContext("2d");
    if (!ctx) return;
    reduced = motionReduced();
    resize();
    if (resizeObserver) resizeObserver.disconnect();
    if (window.ResizeObserver) {
      resizeObserver = new ResizeObserver(resize);
      resizeObserver.observe(canvas);
    } else {
      window.addEventListener("resize", resize);
    }
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("focus", onFocus);
    window.addEventListener("blur", onBlur);
    const observer = new MutationObserver(() => {
      const next = motionReduced();
      if (next === reduced) return;
      reduced = next;
      if (reduced) {
        stop();
        draw(0);
      } else {
        updateActive();
      }
    });
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-motion"],
    });
    updateActive();
  }

  function startLoop() {
    if (running) return;
    if (!active || reduced) {
      draw(0);
      return;
    }
    running = true;
    last = 0;
    accumulator = 0;
    raf = window.requestAnimationFrame(frame);
  }

  function stop() {
    running = false;
    if (raf) window.cancelAnimationFrame(raf);
    raf = 0;
  }

  function updateActive() {
    active = !document.hidden && focused;
    if (active && !reduced) {
      startLoop();
    } else {
      stop();
      draw(0);
    }
  }

  function onVisibility() {
    updateActive();
  }

  function onFocus() {
    focused = true;
    updateActive();
  }

  function onBlur() {
    focused = false;
    updateActive();
  }

  function setState(next) {
    const value = STATES[next] ? next : "idle";
    if (value === state) return;
    state = value;
    updateActive();
  }

  window.AmyNeurons = { start: start, setState: setState };
})();
