"use strict";

// Hero shader: soft rows of light, like table rows, with a translucent window frame sliding across.
// WebGL1, one full-screen triangle. Colours come from the CSS tokens so dark mode follows the system.
(() => {
  const canvas = document.getElementById("hero-shader");
  if (!canvas) return;
  const hero = canvas.parentElement;
  const calm = window.matchMedia("(prefers-reduced-motion: reduce)");
  const scheme = window.matchMedia("(prefers-color-scheme: dark)");
  const PERIOD = 14; // seconds for one full left-right-left sweep
  const STILL_FRAME = 2.4; // reduced motion: one fixed moment of the sweep

  const gl = canvas.getContext("webgl", { antialias: false, alpha: false, powerPreference: "low-power" });
  if (!gl) {
    hero.classList.add("no-webgl");
    return;
  }

  const VERTEX = `
    attribute vec2 aPos;
    void main() { gl_Position = vec4(aPos, 0.0, 1.0); }
  `;

  const FRAGMENT = `
    #ifdef GL_FRAGMENT_PRECISION_HIGH
    precision highp float;
    #else
    precision mediump float;
    #endif
    uniform vec2 uRes;
    uniform float uPhase;   // 0..1 across one period
    uniform float uDark;
    uniform vec3 uPaper;
    uniform vec3 uLagoon;
    uniform vec3 uDawn;

    float roundBox(vec2 p, vec2 size, float r) {
      vec2 q = abs(p) - size + r;
      return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - r;
    }

    void main() {
      vec2 frag = gl_FragCoord.xy;
      float aspect = uRes.x / uRes.y;
      vec2 p = vec2(frag.x / uRes.y, frag.y / uRes.y); // height is 1.0, width is aspect

      // Six soft rows with a gap between them.
      float rows = 6.0;
      float top = 0.84, bottom = 0.14;
      float ry = (p.y - bottom) / (top - bottom) * rows;
      float inside = step(0.0, ry) * step(ry, rows);
      float rowId = floor(ry);
      float f = fract(ry);
      float band = smoothstep(0.08, 0.22, f) * (1.0 - smoothstep(0.58, 0.72, f)) * inside;

      // Cell breaks along each row so the bands read as table rows.
      float cell = 0.42 + 0.07 * rowId;
      float cx = fract(p.x / cell + rowId * 0.37);
      band *= 1.0 - 0.6 * smoothstep(0.94, 0.975, cx);

      // The sliding window.
      float t = 0.5 - 0.5 * cos(uPhase * 6.28318530718); // 0 -> 1 -> 0, eased at both ends
      float halfW = clamp(0.2 * aspect, 0.22, 0.46);
      float lo = mix(0.3, 0.64, smoothstep(0.8, 1.6, aspect)) * aspect;
      float cxWin = mix(lo, 0.9 * aspect, t);
      float cyWin = 0.5 + 0.015 * sin(uPhase * 6.28318530718 * 2.0);
      float halfH = 0.215;
      float d = roundBox(p - vec2(cxWin, cyWin), vec2(halfW, halfH), 0.035);

      float within = 1.0 - smoothstep(-0.006, 0.006, d);
      float edge = exp(-abs(d) * 42.0);
      float halo = exp(-max(d, 0.0) * 9.0);

      float along = smoothstep(cxWin - halfW, cxWin + halfW, p.x);
      vec3 win = mix(uLagoon, uDawn, along);

      float k = mix(1.0, 1.3, uDark); // dark mode needs a little more light to read on black
      vec3 col = uPaper;
      col = mix(col, uLagoon, band * 0.075 * k * (1.0 - within));
      col = mix(col, win, within * (0.05 * k + band * 0.2 * k));
      col = mix(col, win, edge * 0.42 * k);
      col = mix(col, win, halo * 0.05 * k);

      // Melt into the page at the bottom edge.
      col = mix(uPaper, col, smoothstep(0.0, 0.18, p.y));

      gl_FragColor = vec4(col, 1.0);
    }
  `;

  function compile(type, source) {
    const shader = gl.createShader(type);
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    return gl.getShaderParameter(shader, gl.COMPILE_STATUS) ? shader : null;
  }

  const vertex = compile(gl.VERTEX_SHADER, VERTEX);
  const fragment = compile(gl.FRAGMENT_SHADER, FRAGMENT);
  const program = gl.createProgram();
  if (!vertex || !fragment) {
    hero.classList.add("no-webgl");
    return;
  }
  gl.attachShader(program, vertex);
  gl.attachShader(program, fragment);
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
    hero.classList.add("no-webgl");
    return;
  }
  gl.useProgram(program);

  // One oversized triangle covers the screen.
  const buffer = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  const position = gl.getAttribLocation(program, "aPos");
  gl.enableVertexAttribArray(position);
  gl.vertexAttribPointer(position, 2, gl.FLOAT, false, 0, 0);

  const uniform = (name) => gl.getUniformLocation(program, name);
  const U = {
    res: uniform("uRes"), phase: uniform("uPhase"), dark: uniform("uDark"),
    paper: uniform("uPaper"), lagoon: uniform("uLagoon"), dawn: uniform("uDawn"),
  };

  // "#rgb", "#rrggbb" or "rgb(r, g, b)" from a custom property, as 0..1 floats.
  function parseColor(text, fallback) {
    const value = text.trim();
    let match = /^#([0-9a-f]{6})$/i.exec(value);
    if (match) {
      const n = parseInt(match[1], 16);
      return [(n >> 16) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255];
    }
    match = /^#([0-9a-f])([0-9a-f])([0-9a-f])$/i.exec(value);
    if (match) return match.slice(1).map((h) => parseInt(h + h, 16) / 255);
    match = /^rgba?\(([^)]+)\)/i.exec(value);
    if (match) return match[1].split(",").slice(0, 3).map((n) => parseFloat(n) / 255);
    return fallback;
  }

  function readColors() {
    const style = getComputedStyle(document.documentElement);
    const color = (name, fallback) => parseColor(style.getPropertyValue(name), fallback);
    gl.uniform3fv(U.paper, color("--paper", [0.984, 0.984, 0.992]));
    gl.uniform3fv(U.lagoon, color("--accent", [0.043, 0.478, 0.459]));
    gl.uniform3fv(U.dawn, color("--dawn", [0.541, 0.486, 1.0]));
    gl.uniform1f(U.dark, scheme.matches ? 1 : 0);
  }

  const DPR_CAP = 1.5;
  function resize() {
    const ratio = Math.min(window.devicePixelRatio || 1, DPR_CAP);
    const width = Math.max(1, Math.round(canvas.clientWidth * ratio));
    const height = Math.max(1, Math.round(canvas.clientHeight * ratio));
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    }
    gl.viewport(0, 0, width, height);
    gl.uniform2f(U.res, width, height);
  }

  function draw(seconds) {
    gl.uniform1f(U.phase, (seconds % PERIOD) / PERIOD);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }

  let frame = 0;
  let origin = null;
  let visible = true;
  let paused = false;

  // Signed in, or on a page other than home, the hero is not laid out.
  const gone = () => hero.clientHeight === 0;

  const animating = () => visible && !paused && !calm.matches && !document.hidden && !gone();

  function tick(now) {
    frame = 0;
    if (!animating()) return;
    if (origin === null) origin = now;
    draw((now - origin) / 1000);
    frame = requestAnimationFrame(tick);
  }

  function refresh() {
    cancelAnimationFrame(frame);
    frame = 0;
    if (gone()) return;
    resize();
    readColors();
    if (calm.matches) {
      draw(STILL_FRAME);
    } else if (animating()) {
      frame = requestAnimationFrame(tick);
    } else {
      draw(0);
    }
  }

  new ResizeObserver(refresh).observe(canvas);
  new IntersectionObserver((entries) => {
    visible = entries.some((entry) => entry.isIntersecting);
    refresh();
  }).observe(hero);
  document.addEventListener("visibilitychange", refresh);
  new MutationObserver(refresh).observe(document.body, { attributes: true, attributeFilter: ["class"] });
  for (const query of [scheme, calm]) query.addEventListener("change", refresh);
  canvas.addEventListener("webglcontextlost", (event) => {
    event.preventDefault();
    paused = true;
    hero.classList.add("no-webgl");
  });
  refresh();
})();
