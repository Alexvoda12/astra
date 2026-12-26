/*
 * Астра — 3D-компаньон на главной.
 *
 * Загружает выбранный VRM (/assets/astra.vrm, /assets/astra-2.vrm,
 * /assets/astra-3.vrm, /assets/astra-4.vrm или /assets/astra-5.vrm)
 * в «Настройки → Моделька» и оживляет его:
 *   • в простое — три спокойных VRMA-клипа бездействия идут друг за другом
 *     по кругу с плавными переходами, не повторяя один и тот же подряд;
 *   • когда voice.py говорит — двигается только рот по громкости голоса
 *     (/api/voice/level), с запасной процедурной артикуляцией, если уровень
 *     недоступен; Waving_1.vrma не загружается и не используется.
 *   • офлайн-команда «танцуй» включает трек и VMD-танец «科目三» (VRMA),
 *     синхронно ведёт анимацию по /api/dance и завершает её с концом трека.
 *   • картинку можно перетаскивать мышью, колесо меняет размер,
 *     двойной клик возвращает на место.
 *
 * Настройки модельки (модель, скорость анимаций, цвет кожи) читаются из
 * localStorage и применяются на лету.
 * Лицензии и происхождение анимаций: /assets/animations/README.md.
 */
import * as THREE from 'three';
import { GLTFLoader } from '/vendor/three/examples/jsm/loaders/GLTFLoader.js';
import { VRMLoaderPlugin, VRMUtils } from '/vendor/three-vrm/three-vrm.module.js';
import {
  VRMAnimationLoaderPlugin,
  createVRMAnimationClip,
} from '/vendor/three-vrm-animation/three-vrm-animation.module.min.js';

(() => {
  'use strict';

  const root = document.getElementById('companion');
  const canvas = document.getElementById('companionCanvas');
  const errorEl = document.getElementById('companionError');
  if (!root || !canvas) return;

  const STORAGE_KEY = 'astra.companion.v1';
  const ENABLED_KEY = 'astra_companion_enabled_v1';
  const MODEL_KEY = 'astra_companion_model_v1';
  const SPEED_KEY = 'astra_companion_speed_v1';
  const SKIN_KEY = 'astra_companion_skin_v1';
  const DEFAULT_WIDTH = 300;
  const ASPECT = 1.62;
  const MIN_WIDTH = 180;
  const MAX_WIDTH = 560;
  const DEFAULT_MODEL = 'astra';
  const DEFAULT_SPEED = 1;
  const MIN_SPEED = 0.5;
  const MAX_SPEED = 2;
  const DEFAULT_SKIN = '#f8c8b8'; // доминирующий тон кожи в текстурах обеих моделей
  // anims — набор правил анимаций (папка в /assets/animations):
  // у образов 3–5 свои VRM; 3-й использует astra, 4-й и 5-й — astra2.
  const MODELS = {
    astra: { url: '/assets/astra.vrm?v=1', label: 'Образ 1', anims: 'astra' },
    astra2: { url: '/assets/astra-2.vrm?v=1', label: 'Образ 2', anims: 'astra2' },
    astra3: { url: '/assets/astra-3.vrm?v=1', label: 'Образ 3', anims: 'astra' },
    astra4: { url: '/assets/astra-4.vrm?v=1', label: 'Образ 4', anims: 'astra2' },
    astra5: { url: '/assets/astra-5.vrm?v=1', label: 'Образ 5', anims: 'astra2' },
  };

  const defaultWidth = () => (
    (window.innerWidth < 760 || window.innerHeight < 700) ? 224 : DEFAULT_WIDTH
  );

  function readEnabled() {
    try {
      const raw = localStorage.getItem(ENABLED_KEY);
      if (raw === '0') return false;
      if (raw === '1') return true;
    } catch (e) { /* localStorage может быть недоступен */ }
    return document.documentElement.dataset.companion !== 'off';
  }
  let companionEnabled = readEnabled();
  if (!document.documentElement.dataset.companion) {
    document.documentElement.dataset.companion = companionEnabled ? 'on' : 'off';
  }

  const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  const isNum = (v) => typeof v === 'number' && Number.isFinite(v);

  /* ── настройки модельки (пишет app.js, читаем здесь и на storage) ── */
  const readStored = (key, fallback) => {
    try {
      const raw = localStorage.getItem(key);
      return raw == null ? fallback : raw;
    } catch (e) {
      return fallback;
    }
  };
  const readBoolStored = (key, fallback) => {
    const raw = readStored(key, null);
    if (raw === '0') return false;
    if (raw === '1') return true;
    return fallback;
  };
  const normalizeModel = (value) => (
    Object.prototype.hasOwnProperty.call(MODELS, value) ? value : DEFAULT_MODEL
  );
  const normalizeSpeed = (value) => {
    const n = Number(value);
    return Number.isFinite(n) ? Math.round(clamp(n, MIN_SPEED, MAX_SPEED) * 100) / 100 : DEFAULT_SPEED;
  };
  const normalizeSkin = (value) => {
    let s = String(value || '').trim().toLowerCase();
    if (/^#[0-9a-f]{3}$/.test(s)) {
      s = '#' + s[1] + s[1] + s[2] + s[2] + s[3] + s[3];
    }
    return /^#[0-9a-f]{6}$/.test(s) ? s : DEFAULT_SKIN;
  };
  const settings = {
    model: normalizeModel(readStored(MODEL_KEY, DEFAULT_MODEL)),
    speed: normalizeSpeed(readStored(SPEED_KEY, DEFAULT_SPEED)),
    skin: normalizeSkin(readStored(SKIN_KEY, DEFAULT_SKIN)),
  };

  /* ── геометрия окна: размер, позиция, перетаскивание ───────────── */
  let saved = {};
  try {
    saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || '{}') || {};
  } catch (e) {
    saved = {};
  }

  const state = {
    width: clamp(Number(saved.width) || defaultWidth(), MIN_WIDTH, MAX_WIDTH),
    x: isNum(saved.x) ? saved.x : null,
    y: isNum(saved.y) ? saved.y : null,
  };

  function viewport() {
    return { w: window.innerWidth || 1280, h: window.innerHeight || 720 };
  }

  const isSeatedUi = () => root.classList.contains('is-seated');
  const clampSeatX = (x, w) => clamp(x, -w + 56, viewport().w - 56);

  // В сидячих клипах (печатает или присел в простое) персонаж сидит на
  // нижней границе окна: ноги уходят ниже края и не видны, но модель
  // продолжает рисоваться целиком. Перетаскивать его можно только по X.
  function setSeatMode(seated) {
    const now = isSeatedUi();
    if (seated === now) return;
    if (seated) {
      if (state.x == null) {
        const rect = root.getBoundingClientRect();
        state.x = rect.left;
      }
      state.x = clampSeatX(state.x, state.width);
      root.style.left = state.x + 'px';
      root.style.right = 'auto';
      root.style.top = 'auto';
      root.style.bottom = '0px';
      root.classList.add('is-seated');
      return;
    }
    root.classList.remove('is-seated');
    root.style.bottom = '';
    root.style.top = '';
    if (state.x != null && state.y != null) {
      applyPosition(state.x, state.y);
    } else if (state.x != null) {
      state.x = clampSeatX(state.x, state.width);
      root.style.left = state.x + 'px';
      root.style.right = 'auto';
    } else {
      root.style.left = '';
      root.style.right = '';
    }
  }

  function clampPosition(x, y, w, h) {
    const vp = viewport();
    // Не даём утащить персонажа целиком за край: оставляем видимую часть.
    const margin = 56;
    const minX = -w + margin;
    const maxX = vp.w - margin;
    const minY = 8;
    const maxY = vp.h - margin;
    return { x: clamp(x, minX, maxX), y: clamp(y, minY, maxY) };
  }

  function sizeFor(w) {
    const width = clamp(Math.round(w), MIN_WIDTH, MAX_WIDTH);
    return { width, height: Math.round(width * ASPECT) };
  }

  function applySize(width) {
    const { width: w, height: h } = sizeFor(width);
    state.width = w;
    root.style.width = w + 'px';
    root.style.height = h + 'px';
    if (isSeatedUi()) {
      if (state.x != null) {
        state.x = clampSeatX(state.x, w);
        root.style.left = state.x + 'px';
      }
      root.style.right = 'auto';
      root.style.top = 'auto';
    } else if (state.x != null && state.y != null) {
      const p = clampPosition(state.x, state.y, w, h);
      state.x = p.x;
      state.y = p.y;
      root.style.left = p.x + 'px';
      root.style.top = p.y + 'px';
    }
    scheduleResize();
  }

  function applyPosition(x, y) {
    const rect = root.getBoundingClientRect();
    const w = rect.width || state.width;
    const h = rect.height || Math.round(state.width * ASPECT);
    const p = clampPosition(x, y, w, h);
    state.x = p.x;
    state.y = p.y;
    root.style.left = p.x + 'px';
    root.style.top = p.y + 'px';
    root.style.right = 'auto';
    root.style.bottom = 'auto';
  }

  function saveState() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify({
        width: state.width,
        x: state.x,
        y: state.y,
      }));
    } catch (e) { /* localStorage может быть недоступен */ }
  }

  function resetPlacement() {
    if (animation.gliding) finishUnseat();
    cancelEntryGlide();
    state.width = defaultWidth();
    const wasSeated = isSeatedUi();
    state.x = null;
    state.y = null;
    root.style.left = '';
    root.style.top = '';
    root.style.right = '';
    root.style.bottom = '';
    try { localStorage.removeItem(STORAGE_KEY); } catch (e) {}
    applySize(state.width);
    if (wasSeated) {
      const { width: w } = sizeFor(state.width);
      const vp = viewport();
      const right = clamp(vp.w * 0.042, 18, 64);
      state.x = clampSeatX(vp.w - right - w, w);
      root.style.left = state.x + 'px';
      root.style.right = 'auto';
      root.style.top = 'auto';
      root.style.bottom = '0px';
    }
  }

  function restorePlacement() {
    applySize(state.width);
    if (state.x != null && state.y != null) {
      requestAnimationFrame(() => applyPosition(state.x, state.y));
    }
  }

  /* ── перетаскивание и масштаб ──────────────────────────────────── */
  let drag = null;
  root.addEventListener('pointerdown', (event) => {
    if (event.button !== 0) return;
    event.preventDefault();
    const rect = root.getBoundingClientRect();
    drag = {
      id: event.pointerId,
      dx: event.clientX - rect.left,
      dy: event.clientY - rect.top,
    };
    root.classList.add('is-dragging');
    try { root.setPointerCapture(event.pointerId); } catch (e) {}
  });

  root.addEventListener('pointermove', (event) => {
    if (!drag || event.pointerId !== drag.id) return;
    if (isSeatedUi()) {
      // На нижней границе окна двигаем только по горизонтали.
      state.x = clampSeatX(event.clientX - drag.dx, state.width);
      root.style.left = state.x + 'px';
      root.style.right = 'auto';
      return;
    }
    applyPosition(event.clientX - drag.dx, event.clientY - drag.dy);
  });

  const endDrag = (event) => {
    if (!drag || (event && event.pointerId !== drag.id)) return;
    drag = null;
    root.classList.remove('is-dragging');
    if (event) {
      try { root.releasePointerCapture(event.pointerId); } catch (e) {}
    }
    saveState();
  };
  root.addEventListener('pointerup', endDrag);
  root.addEventListener('pointercancel', endDrag);

  root.addEventListener('wheel', (event) => {
    event.preventDefault();
    const step = event.deltaY > 0 ? -18 : 18;
    applySize(state.width + step);
    saveState();
  }, { passive: false });

  root.addEventListener('dblclick', (event) => {
    event.preventDefault();
    resetPlacement();
  });

  window.addEventListener('resize', () => {
    if (isSeatedUi()) {
      if (state.x != null) {
        state.x = clampSeatX(state.x, state.width);
        root.style.left = state.x + 'px';
      }
    } else if (state.x != null && state.y != null) {
      applyPosition(state.x, state.y);
    }
    scheduleResize();
  });

  /* ── three.js сцена ────────────────────────────────────────────── */
  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({
      canvas,
      alpha: true,
      antialias: true,
      premultipliedAlpha: true,
      powerPreference: 'low-power',
    });
  } catch (e) {
    if (errorEl) {
      errorEl.hidden = false;
      errorEl.textContent = 'WebGL недоступен';
    }
    return;
  }
  renderer.setClearColor(0x000000, 0);
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  if ('outputColorSpace' in renderer) renderer.outputColorSpace = THREE.SRGBColorSpace;

  const scene = new THREE.Scene();

  const camera = new THREE.PerspectiveCamera(26, 0.62, 0.05, 50);
  const hemi = new THREE.HemisphereLight(0xffffff, 0x3b3d55, 1.45);
  scene.add(hemi);
  const key = new THREE.DirectionalLight(0xffffff, 1.75);
  key.position.set(1.8, 3.2, 3.6);
  scene.add(key);
  const rim = new THREE.DirectionalLight(0xa9b8ff, 0.85);
  rim.position.set(-2.4, 2.2, -2.2);
  scene.add(rim);

  let vrm = null;
  let modelReady = false;
  let activeAnimSet = '';
  const bones = {};
  const base = new Map(); // bone -> { pos: Vector3, quat: Quaternion }
  let modelHeight = 1.55;
  let modelCenter = new THREE.Vector3(0, 0.8, 0);

  /* ── виртуальная клавиатура, парящая под руками при печати ─────── */
  const KB_ASPECT = 360 / 1024;
  const KB_TILT = -0.55;
  const KB_WIDTH_RATIO = 0.31;

  function createCompanionKeyboard() {
    const group = new THREE.Group();
    group.visible = false;

    const cw = 1024;
    const ch = 360;
    const rows = [
      [['Esc', 1.25], ['1', 1], ['2', 1], ['3', 1], ['4', 1], ['5', 1],
        ['6', 1], ['7', 1], ['8', 1], ['9', 1], ['0', 1], ['-', 1], ['=', 1],
        ['Backspace', 1.75]],
      [['Tab', 1.5], ['Q', 1], ['W', 1], ['E', 1], ['R', 1], ['T', 1],
        ['Y', 1], ['U', 1], ['I', 1], ['O', 1], ['P', 1], ['[', 1], [']', 1],
        ['\\', 1.5]],
      [['Caps', 1.75], ['A', 1], ['S', 1], ['D', 1], ['F', 1], ['G', 1],
        ['H', 1], ['J', 1], ['K', 1], ['L', 1], [';', 1], ["'", 1],
        ['Enter', 2.25]],
      [['Shift', 2.25], ['Z', 1], ['X', 1], ['C', 1], ['V', 1], ['B', 1],
        ['N', 1], ['M', 1], [',', 1], ['.', 1], ['/', 1], ['Shift', 2.75]],
      [['Ctrl', 1.25], ['Fn', 1], ['Win', 1], ['Alt', 1.25],
        ['', 5.75, 'space'], ['Alt', 1.25], ['Ctrl', 1.5],
        ['←', 0.5], ['↓', 0.5], ['↑', 0.5], ['→', 0.5]],
    ];

    function roundedPath(g, x, y, w, h, r) {
      const rr = Math.min(r, w / 2, h / 2);
      g.beginPath();
      g.moveTo(x + rr, y);
      g.lineTo(x + w - rr, y);
      g.quadraticCurveTo(x + w, y, x + w, y + rr);
      g.lineTo(x + w, y + h - rr);
      g.quadraticCurveTo(x + w, y + h, x + w - rr, y + h);
      g.lineTo(x + rr, y + h);
      g.quadraticCurveTo(x, y + h, x, y + h - rr);
      g.lineTo(x, y + rr);
      g.quadraticCurveTo(x, y, x + rr, y);
      g.closePath();
    }

    const marginX = 22;
    const marginY = 18;
    const gapX = 6;
    const gapY = 8;
    const usableW = cw - marginX * 2;
    const keyH = (ch - marginY * 2 - gapY * 4) / 5;
    const unitW = (usableW - gapX * 13) / 15;
    const keys = [];
    let rowY = marginY;
    rows.forEach((row) => {
      const totalUnits = row.reduce((sum, item) => sum + item[1], 0);
      const totalW = totalUnits * unitW + (row.length - 1) * gapX;
      let x = marginX + (usableW - totalW) / 2;
      row.forEach(([label, units, id]) => {
        const w = units * unitW;
        keys.push({
          x, y: rowY, w, h: keyH, label,
          id: id || label || 'key',
          special: units >= 1.25,
        });
        x += w + gapX;
      });
      rowY += keyH + gapY;
    });

    function paintKey(g, k, pressed) {
      const radius = Math.min(10, k.h * 0.18);
      if (pressed) {
        g.save();
        g.shadowColor = 'rgba(76, 196, 255, .95)';
        g.shadowBlur = 20;
        roundedPath(g, k.x, k.y, k.w, k.h, radius);
        g.fillStyle = '#55c5f2';
        g.fill();
        g.restore();
        roundedPath(g, k.x, k.y, k.w, k.h, radius);
        g.fillStyle = '#61cef7';
        g.fill();
        g.strokeStyle = 'rgba(225, 249, 255, .95)';
        g.lineWidth = 2;
        g.stroke();
      } else {
        const grad = g.createLinearGradient(0, k.y, 0, k.y + k.h);
        grad.addColorStop(0, k.special ? '#202b38' : '#263443');
        grad.addColorStop(0.55, k.special ? '#18212c' : '#1c2734');
        grad.addColorStop(1, '#101721');
        roundedPath(g, k.x, k.y, k.w, k.h, radius);
        g.fillStyle = grad;
        g.fill();
        g.strokeStyle = 'rgba(166, 213, 250, .24)';
        g.lineWidth = 1.4;
        g.stroke();
        g.beginPath();
        g.moveTo(k.x + radius + 2, k.y + 2.5);
        g.lineTo(k.x + k.w - radius - 2, k.y + 2.5);
        g.strokeStyle = 'rgba(226, 244, 255, .18)';
        g.lineWidth = 1.3;
        g.stroke();
      }
      if (!k.label) return;
      const len = k.label.length;
      const fs = k.h * (len > 3 ? 0.22 : len > 1 ? 0.28 : 0.34);
      g.font = `${len > 1 ? 600 : 650} ${Math.round(fs)}px "DejaVu Sans", Arial, sans-serif`;
      g.textAlign = 'center';
      g.textBaseline = 'middle';
      g.fillStyle = pressed ? '#04131e' : 'rgba(238, 247, 255, .97)';
      g.fillText(k.label, k.x + k.w / 2, k.y + k.h / 2 + 0.5);
    }

    const baseCanvas = document.createElement('canvas');
    baseCanvas.width = cw;
    baseCanvas.height = ch;
    const baseCtx = baseCanvas.getContext('2d');
    keys.forEach((k) => paintKey(baseCtx, k, false));

    const keyCanvas = document.createElement('canvas');
    keyCanvas.width = cw;
    keyCanvas.height = ch;
    const keyCtx = keyCanvas.getContext('2d');
    keyCtx.drawImage(baseCanvas, 0, 0);
    const keyTexture = new THREE.CanvasTexture(keyCanvas);
    keyTexture.colorSpace = THREE.SRGBColorSpace;
    keyTexture.anisotropy = Math.min(4, renderer.capabilities.getMaxAnisotropy());

    // Мягкое голубое свечение позади клавиатуры.
    const glowCanvas = document.createElement('canvas');
    glowCanvas.width = 512;
    glowCanvas.height = 256;
    const glowCtx = glowCanvas.getContext('2d');
    const glowGrad = glowCtx.createRadialGradient(256, 128, 18, 256, 128, 250);
    glowGrad.addColorStop(0, 'rgba(88, 190, 255, .42)');
    glowGrad.addColorStop(0.38, 'rgba(62, 146, 255, .24)');
    glowGrad.addColorStop(1, 'rgba(38, 104, 255, 0)');
    glowCtx.save();
    glowCtx.translate(256, 128);
    glowCtx.scale(1, 0.62);
    glowCtx.translate(-256, -128);
    glowCtx.fillStyle = glowGrad;
    glowCtx.fillRect(0, 0, 512, 256);
    glowCtx.restore();
    const glowTexture = new THREE.CanvasTexture(glowCanvas);
    glowTexture.colorSpace = THREE.SRGBColorSpace;

    const baseShape = new THREE.Shape();
    const bw = 1;
    const bh = KB_ASPECT;
    const br = 0.045;
    baseShape.moveTo(-bw / 2 + br, -bh / 2);
    baseShape.lineTo(bw / 2 - br, -bh / 2);
    baseShape.quadraticCurveTo(bw / 2, -bh / 2, bw / 2, -bh / 2 + br);
    baseShape.lineTo(bw / 2, bh / 2 - br);
    baseShape.quadraticCurveTo(bw / 2, bh / 2, bw / 2 - br, bh / 2);
    baseShape.lineTo(-bw / 2 + br, bh / 2);
    baseShape.quadraticCurveTo(-bw / 2, bh / 2, -bw / 2, bh / 2 - br);
    baseShape.lineTo(-bw / 2, -bh / 2 + br);
    baseShape.quadraticCurveTo(-bw / 2, -bh / 2, -bw / 2 + br, -bh / 2);
    const baseGeo = new THREE.ExtrudeGeometry(baseShape, {
      depth: 0.026,
      bevelEnabled: true,
      bevelThickness: 0.008,
      bevelSize: 0.011,
      bevelSegments: 2,
      curveSegments: 8,
    });
    baseGeo.computeBoundingBox();
    baseGeo.translate(0, 0, -baseGeo.boundingBox.max.z);

    const baseMat = new THREE.MeshStandardMaterial({
      color: 0x1b2838,
      roughness: 0.3,
      metalness: 0.42,
      emissive: 0x10243a,
      emissiveIntensity: 0.45,
      transparent: true,
      opacity: 0,
      depthWrite: false,
      side: THREE.DoubleSide,
    });
    const keyMat = new THREE.MeshBasicMaterial({
      map: keyTexture,
      transparent: true,
      opacity: 0,
      depthWrite: false,
      toneMapped: false,
      side: THREE.DoubleSide,
    });
    const glowMat = new THREE.MeshBasicMaterial({
      map: glowTexture,
      transparent: true,
      opacity: 0,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
      toneMapped: false,
      side: THREE.DoubleSide,
    });

    const glowMesh = new THREE.Mesh(new THREE.PlaneGeometry(1.52, 0.68), glowMat);
    glowMesh.position.z = -0.03;
    glowMesh.renderOrder = 1;
    const baseMesh = new THREE.Mesh(baseGeo, baseMat);
    baseMesh.renderOrder = 2;
    const keyMesh = new THREE.Mesh(new THREE.PlaneGeometry(1, KB_ASPECT), keyMat);
    keyMesh.position.z = 0.004;
    keyMesh.renderOrder = 3;
    group.add(glowMesh, baseMesh, keyMesh);
    // Клавиатура развёрнута лицом к персонажу: верхний край поднят и
    // чуть ближе к зрителю, а сама поверхность полупрозрачная.
    group.rotation.order = 'YXZ';
    group.rotation.set(KB_TILT, Math.PI, 0);

    const typeable = keys.filter((k) => k.id === 'space' || k.label.length === 1);
    // Буквенные клавиши для каждой руки. Из-за разворота клавиатуры к
    // персонажу левая половина полотна (x < cw/2) — это её левая рука
    // (правая сторона экрана), а правая половина — её правая рука.
    const leftKeys = [];
    const rightKeys = [];
    for (const k of keys) {
      if (!/^[A-Z]$/.test(k.label)) continue;
      const cx = k.x + k.w / 2;
      const cy = k.y + k.h / 2;
      // Только верхние два буквенных ряда и подальше от середины:
      // кисти не сталкиваются и не уходят вглубь клавиатуры.
      if (cy > 205 || Math.abs(cx - cw / 2) < 92) continue;
      if (cx < cw / 2) leftKeys.push(k);
      else rightKeys.push(k);
    }
    const _worldPoint = new THREE.Vector3();
    const kb = {
      group,
      keys: typeable,
      allKeys: keys,
      leftKeys,
      rightKeys,
      opacity: 0,
      posReady: false,
      pressT: 0,
      pressed: [],
      keyWorld(key, out = new THREE.Vector3()) {
        out.set(
          (key.x + key.w / 2) / cw - 0.5,
          (0.5 - (key.y + key.h / 2) / ch) * KB_ASPECT,
          0.014,
        );
        group.updateWorldMatrix(true, false);
        return out.applyMatrix4(group.matrixWorld);
      },
      setOpacity(value) {
        const o = clamp(value, 0, 1);
        baseMat.opacity = o * 0.4;
        keyMat.opacity = o * 0.78;
        glowMat.opacity = o * (0.48 + Math.sin(performance.now() * 0.0023) * 0.05);
      },
      setPressed(list) {
        kb.pressed = list;
        keyCtx.clearRect(0, 0, cw, ch);
        keyCtx.drawImage(baseCanvas, 0, 0);
        for (const k of list) paintKey(keyCtx, k, true);
        keyTexture.needsUpdate = true;
      },
      reset() {
        kb.opacity = 0;
        kb.posReady = false;
        kb.pressT = 0;
        kb.setOpacity(0);
        kb.setPressed([]);
        group.visible = false;
      },
    };
    return kb;
  }

  const keyboard = createCompanionKeyboard();
  scene.add(keyboard.group);

  function collectBones(v) {
    if (!v || !v.humanoid) return;
    for (const keyName of Object.keys(bones)) delete bones[keyName];
    base.clear();
    const names = [
      'hips', 'spine', 'chest', 'upperChest', 'neck', 'head',
      'leftShoulder', 'rightShoulder', 'leftUpperArm', 'rightUpperArm',
      'leftLowerArm', 'rightLowerArm', 'leftHand', 'rightHand',
      'leftUpperLeg', 'rightUpperLeg', 'leftLowerLeg', 'rightLowerLeg',
      'leftFoot', 'rightFoot', 'leftToes', 'rightToes',
    ];
    for (const side of ['left', 'right']) {
      for (const finger of ['ThumbMetacarpal', 'ThumbProximal', 'ThumbDistal']) {
        names.push(side + finger);
      }
      for (const finger of ['Index', 'Middle', 'Ring', 'Little']) {
        names.push(side + finger + 'Proximal');
        names.push(side + finger + 'Intermediate');
        names.push(side + finger + 'Distal');
      }
    }
    for (const name of names) {
      const b = v.humanoid.getNormalizedBoneNode(name);
      if (!b) continue;
      bones[name] = b;
      base.set(b, { pos: b.position.clone(), quat: b.quaternion.clone() });
    }
  }

  const _q = new THREE.Quaternion();
  const _q2 = new THREE.Quaternion();
  const _e = new THREE.Euler();

  function setRot(name, x, y, z) {
    const b = bones[name];
    const rest = b && base.get(b);
    if (!b || !rest) return;
    _e.set(x, y, z, 'YXZ');
    _q2.setFromEuler(_e);
    b.quaternion.copy(rest.quat).multiply(_q2);
  }

  function addRot(name, x, y, z) {
    const b = bones[name];
    const rest = b && base.get(b);
    if (!b || !rest) return;
    _e.set(x, y, z, 'XYZ');
    _q.setFromEuler(_e);
    b.quaternion.copy(rest.quat).multiply(_q);
  }

  // В исходных VRMA набора astra2 кисти заметно выдвинуты вперёд.
  // После микшера доворачиваем плечи назад вокруг поперечной оси модели:
  // так руки во всех клипах этого набора опускаются естественнее.
  const ARM_BACK_BY_ANIM = { astra2: 0.18 };
  const _armParentQ = new THREE.Quaternion();
  const _armDeltaQ = new THREE.Quaternion();
  const _armLocalQ = new THREE.Quaternion();
  const _armAxisX = new THREE.Vector3(1, 0, 0);
  function applyArmPoseCorrection() {
    const angle = ARM_BACK_BY_ANIM[activeAnimSet] || 0;
    if (!angle || !vrm) return;
    _armDeltaQ.setFromAxisAngle(_armAxisX, angle);
    for (const name of ['leftUpperArm', 'rightUpperArm']) {
      const bone = bones[name];
      if (!bone || !bone.parent) continue;
      bone.parent.getWorldQuaternion(_armParentQ);
      _armLocalQ.copy(_armParentQ).invert().multiply(_armDeltaQ).multiply(_armParentQ);
      bone.quaternion.premultiply(_armLocalQ);
    }
  }

  function frameCamera() {
    if (!vrm) return;
    const box = new THREE.Box3().setFromObject(vrm.scene);
    if (box.isEmpty()) return;
    const size = box.getSize(new THREE.Vector3());
    const center = box.getCenter(new THREE.Vector3());
    modelHeight = Math.max(0.5, size.y);
    modelCenter = center;

    const fov = THREE.MathUtils.degToRad(camera.fov);
    const width = root.clientWidth || DEFAULT_WIDTH;
    const height = root.clientHeight || Math.round(DEFAULT_WIDTH * ASPECT);
    const aspect = width / Math.max(1, height);
    camera.aspect = aspect;
    camera.updateProjectionMatrix();

    const fitHeight = (modelHeight * 0.5) / Math.tan(fov * 0.5);
    // Руки в стойке опущены, поэтому по ширине ориентируемся на корпус,
    // а не на T-позу из исходного bounding box.
    const bodyWidth = modelHeight * 0.66;
    const fitWidth = (bodyWidth * 0.5) / (Math.tan(fov * 0.5) * aspect);
    const dist = Math.max(fitHeight * 1.16, fitWidth * 1.05)
      + Math.max(0, size.z) * 0.12;

    // Чуть опускаем центр кадра: анимации двигают корпус, а обувь должна
    // оставаться в кадре с запасом, а не упираться в нижний край.
    const lookY = center.y - modelHeight * 0.012;
    camera.position.set(center.x + 0.045, lookY + modelHeight * 0.014, center.z + dist);
    camera.lookAt(center.x, lookY, center.z);
    camera.near = Math.max(0.02, dist * 0.02);
    camera.far = Math.max(20, dist * 8);
    camera.updateProjectionMatrix();
  }

  function scheduleResize() {
    const w = Math.max(1, root.clientWidth);
    const h = Math.max(1, root.clientHeight);
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(w, h, false);
    if (vrm) frameCamera();
  }

  function showError(message) {
    root.classList.add('has-error');
    if (errorEl) {
      errorEl.hidden = false;
      errorEl.textContent = message;
    }
  }

  /* ── Анимации ───────────────────────────────────────────────────
   * Для каждого набора правил лежит свой VRMA в /assets/animations/<anims>/:
   * astra — для Образов 1 и 3, astra2 — для Образов 2, 4 и 5.
   * В простое три Idle-клипа идут по очереди (Idle → Idle_1 → Idle_2 → …)
   * с перекрёстным затуханием, иногда персонаж присаживается на нижний
   * край окна (три сидячих клипа). Пока ассистент работает над задачей,
   * включается Typing, а после печати персонаж остаётся в сидячем клипе.
   * Waving_1 не используется. Остальные клипы набора лежат рядом и описаны
   * в /assets/animations/README.md.
   */
  const ANIMATION_DIR = '/assets/animations';
  const ANIMATION_FILES = {
    idles: ['Idle.vrma', 'Idle_1.vrma', 'Idle_2.vrma'],
    typing: 'Typing.vrma',
    sitting: [
      'Male_Sitting_Pose.vrma',
      'Female_Sitting_Pose_3.vrma',
      'Sitting_Idle.vrma',
    ],
    // VMD «科目三 连招版.vmd» преобразован в VRMA под humanoid-скелет VRM.
    dance: '科目三 连招版.vrma',
  };
  const IDLE_CROSSFADE = 0.85;
  const SEAT_GLIDE = 0.38;
  const FIRST_SIT_DELAY = [14, 24];
  const NEXT_SIT_DELAY = [28, 50];
  const SIT_STATIC_HOLD = [9, 14.5];
  const POST_TYPING_SIT_HOLD = [15, 25];
  const animation = {
    mixer: null,
    actions: {},
    idleActions: [],
    idleIndex: 0,
    idleAction: null,
    sittingActions: [],
    sittingIndex: -1,
    sittingAction: null,
    lastSittingIndex: -1,
    nextSitAt: 0,
    sitUntil: 0,
    sitPersistent: false,
    typingLiftFrom: 0,
    typingLiftTo: 0,
    typingLiftStart: 0,
    typingLiftEnd: 0,
    unseating: false,
    unseatAt: 0,
    unseatWasTyping: false,
    gliding: false,
    glideUntil: 0,
    entering: false,
    enterFromTop: 0,
    enterUntil: 0,
    docking: false,
    dockUntil: 0,
    retiring: [],
    current: null,
    ready: false,
    t: 0,
    silenceSince: 0,
    danceAction: null,
  };
  // Синхронизация с треком 科目三音频.WAV через /api/dance.
  const dance = {
    active: false,
    id: '',
    duration: 0,
    anchorPos: 0,
    anchorMono: 0,
    pollMs: 90,
    lastFetch: -1e9,
    pollSeq: 0,
    lastSeenAt: 0,
  };

  const loader = new GLTFLoader();
  loader.register((parser) => new VRMLoaderPlugin(parser));
  const animationLoader = new GLTFLoader();
  animationLoader.register((parser) => new VRMAnimationLoaderPlugin(parser));

  let activeModel = null;
  let modelLoadToken = 0;
  const animationSources = new Map();

  function disposeVRM(instance) {
    if (!instance || !instance.scene) return;
    try {
      if (typeof VRMUtils.deepDispose === 'function') VRMUtils.deepDispose(instance.scene);
    } catch (e) { /* ignore */ }
  }

  function teardownModel() {
    if (animation.mixer) {
      try {
        animation.mixer.stopAllAction();
        const mixerRoot = animation.mixer.getRoot();
        if (mixerRoot) animation.mixer.uncacheRoot(mixerRoot);
      } catch (e) { /* ignore */ }
    }
    animation.mixer = null;
    animation.actions = {};
    animation.idleActions = [];
    animation.idleIndex = 0;
    animation.idleAction = null;
    animation.sittingActions = [];
    animation.sittingIndex = -1;
    animation.sittingAction = null;
    animation.lastSittingIndex = -1;
    animation.nextSitAt = 0;
    animation.sitUntil = 0;
    animation.sitPersistent = false;
    animation.typingLiftFrom = 0;
    animation.typingLiftTo = 0;
    animation.typingLiftStart = 0;
    animation.typingLiftEnd = 0;
    animation.unseating = false;
    animation.unseatAt = 0;
    animation.unseatWasTyping = false;
    animation.gliding = false;
    animation.glideUntil = 0;
    animation.entering = false;
    animation.enterFromTop = 0;
    animation.enterUntil = 0;
    animation.docking = false;
    animation.dockUntil = 0;
    animation.retiring = [];
    animation.current = null;
    animation.ready = false;
    animation.t = 0;
    animation.silenceSince = 0;
    cancelUnseat();
    keyboard.reset();
    resetTypingHandsState();
    setSeatMode(false);
    if (vrm) {
      scene.remove(vrm.scene);
      disposeVRM(vrm);
    }
    vrm = null;
    activeModel = null;
    activeAnimSet = '';
    modelReady = false;
    for (const keyName of Object.keys(bones)) delete bones[keyName];
    base.clear();
    root.classList.remove('is-ready');
    if (errorEl) errorEl.hidden = true;
  }

  function setupModel(loaded, modelKey, animSet) {
    vrm = loaded;
    activeModel = modelKey;
    activeAnimSet = animSet || '';
    VRMUtils.rotateVRM0(vrm);
    vrm.scene.traverse((obj) => {
      if (obj.isMesh) {
        obj.frustumCulled = false;
        const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
        for (const m of mats) {
          if (!m) continue;
          // MToon-материалы уже настроены VRM; трогаем только прозрачность.
          if (m.transparent) m.depthWrite = false;
        }
      }
    });
    scene.add(vrm.scene);
    collectBones(vrm);
    applySkinTone();
    frameCamera();
    modelReady = true;
    root.classList.remove('has-error');
    if (errorEl) errorEl.hidden = true;

    const token = modelLoadToken;
    initAnimations(vrm, animSet || modelKey, token).then((ok) => {
      if (token !== modelLoadToken || vrm !== loaded) return;
      if (!ok) applyFallbackStance();
      // Кадрируем уже по анимированной позе, а не по T-позе.
      requestAnimationFrame(() => { if (vrm === loaded) frameCamera(); });
      root.classList.add('is-ready');
      root.setAttribute('aria-busy', 'false');
    }).catch((e) => {
      if (token !== modelLoadToken || vrm !== loaded) return;
      console.error('[companion] animation init failed', e);
      applyFallbackStance();
      requestAnimationFrame(() => { if (vrm === loaded) frameCamera(); });
      root.classList.add('is-ready');
      root.setAttribute('aria-busy', 'false');
    });
  }

  async function loadModel(requestedKey) {
    const modelKey = normalizeModel(requestedKey);
    const entry = MODELS[modelKey] || MODELS[DEFAULT_MODEL];
    const token = ++modelLoadToken;
    root.setAttribute('aria-busy', 'true');
    try {
      const gltf = await loader.loadAsync(entry.url, (event) => {
        if (event && event.total) {
          const pct = Math.min(99, Math.round((event.loaded / event.total) * 100));
          root.style.setProperty('--load', pct + '%');
        }
      });
      if (token !== modelLoadToken) {
        disposeVRM(gltf.userData && gltf.userData.vrm);
        return false;
      }
      const loaded = gltf.userData && gltf.userData.vrm;
      if (!loaded) throw new Error('VRM не найден в файле');
      teardownModel();
      setupModel(loaded, modelKey, entry.anims);
      return true;
    } catch (e) {
      if (token !== modelLoadToken) return false;
      console.error('[companion] model load failed:', modelKey, e);
      root.setAttribute('aria-busy', 'false');
      if (!vrm) {
        showError('Модель не загрузилась');
        root.classList.add('is-ready');
      }
      return false;
    }
  }

  /* ── озвучка: громкость из voice.py через /api/voice/level ─────── */
  const speech = {
    speaking: false,
    raw: 0,
    level: 0,
    open: 0,
    lastFetch: 0,
    lastVoiceTs: 0,
    lastLevelAt: 0,
    vowel: 'aa',
    nextVowel: 0,
    weights: { aa: 1, ih: 0, ou: 0, ee: 0, oh: 0 },
    activeMs: 0,
  };

  async function pollVoice(now) {
    if (now - speech.lastFetch < 50) return;
    speech.lastFetch = now;
    try {
      const r = await fetch('/api/voice/level', { cache: 'no-store' });
      if (!r.ok) throw new Error('http ' + r.status);
      const d = await r.json();
      speech.speaking = !!(d && d.speaking);
      const lv = Number(d && d.level);
      speech.raw = isNum(lv) ? clamp(lv, 0, 1) : 0;
      if (speech.raw > 0.015) speech.lastLevelAt = performance.now();
      if (d && d.ts) speech.lastVoiceTs = Number(d.ts) || 0;
    } catch (e) {
      // Сервер мог перезапускаться — просто не ломаем анимацию.
      speech.raw = 0;
    }
  }

  function danceTargetTime() {
    if (!dance.active) return 0;
    const elapsed = (performance.now() - dance.anchorMono) / 1000;
    return Math.max(0, dance.anchorPos + Math.max(0, elapsed));
  }

  function anchorDance(position, duration) {
    dance.anchorPos = Math.max(0, Number(position) || 0);
    dance.anchorMono = performance.now();
    dance.duration = Math.max(0, Number(duration) || 0);
    dance.lastSeenAt = dance.anchorMono;
  }

  async function pollDance(now) {
    if (now - dance.lastFetch < dance.pollMs) return;
    dance.lastFetch = now;
    const seq = ++dance.pollSeq;
    try {
      const r = await fetch('/api/dance', { cache: 'no-store' });
      if (!r.ok) throw new Error('http ' + r.status);
      const d = await r.json();
      if (seq !== dance.pollSeq) return;
      const active = !!(d && d.active);
      const id = String((d && d.id) || '');
      const duration = Math.max(0, Number(d && d.duration) || 0);
      const position = Math.max(0, Number(d && d.position) || 0);
      if (active) {
        const fresh = !dance.active || dance.id !== id;
        dance.active = true;
        dance.id = id;
        anchorDance(position, duration);
        if (fresh && animation.ready && animation.danceAction) {
          startDanceAction(0.32);
        }
      } else if (dance.active) {
        dance.active = false;
        dance.id = '';
        dance.duration = 0;
        dance.anchorPos = 0;
        if (animation.current === 'dance') leaveDance(0.45);
      }
    } catch (e) {
      // Сервер мог перезапускаться — оставляем текущее состояние до ответа.
    }
  }

  const VOWELS = ['aa', 'ih', 'ou', 'ee', 'oh'];

  function pickVowel(level, now) {
    if (now < speech.nextVowel) return;
    speech.nextVowel = now + 75 + Math.random() * 95;
    // Рот чаще всего открывается на «а», остальные гласные добавляют живости.
    const roll = Math.random();
    let v = 'aa';
    if (roll > 0.40 && roll <= 0.62) v = 'ih';
    else if (roll > 0.62 && roll <= 0.78) v = 'ou';
    else if (roll > 0.78 && roll <= 0.90) v = 'ee';
    else if (roll > 0.90) v = 'oh';
    speech.vowel = v;
  }

  function updateSpeech(dt, t, now) {
    const lvlTarget = speech.speaking ? speech.raw : 0;
    // Атака быстрее спада — так рот не «плывёт» между слогами.
    const rate = lvlTarget > speech.level ? 26 : 11;
    speech.level += (lvlTarget - speech.level) * Math.min(1, dt * rate);

    const em = vrm && vrm.expressionManager;
    if (!em) return;

    let level = speech.level;
    // Если голосовой режим включён, но уровень не пришёл (нет parec/пауза
    // между фразами), оставляем небольшую процедурную артикуляцию.
    const stale = now - speech.lastLevelAt > 450;
    if (speech.speaking && stale) {
      speech.activeMs += dt;
      const env = 0.5 + 0.5 * Math.sin(t * 5.2 + Math.sin(t * 1.7) * 1.1);
      const syllable = Math.pow(Math.max(0, Math.sin(t * 9.3 + 0.7)), 0.8);
      level = Math.max(level, env * syllable * 0.62);
    } else {
      speech.activeMs = 0;
    }

    if (!speech.speaking && speech.level < 0.01) {
      speech.open += (0 - speech.open) * Math.min(1, dt * 14);
      speech.weights.aa += (1 - speech.weights.aa) * Math.min(1, dt * 7);
      for (const v of VOWELS) {
        if (v !== 'aa') speech.weights[v] += (0 - speech.weights[v]) * Math.min(1, dt * 7);
        em.setValue(v, 0);
      }
      return;
    }

    if (level > 0.025) pickVowel(level, now);
    const blend = Math.min(1, dt * 16);
    for (const v of VOWELS) {
      const target = v === speech.vowel ? 1 : 0;
      speech.weights[v] += (target - speech.weights[v]) * blend;
    }

    // Небольшая пульсация громкости, чтобы рот не был статично приоткрыт.
    const pulse = 0.82 + 0.18 * Math.sin(t * 15.5 + 0.4);
    const open = clamp(level * 1.45 * pulse, 0, 1);
    speech.open += (open - speech.open) * Math.min(1, dt * 18);

    for (const v of VOWELS) {
      const amount = clamp(speech.open * speech.weights[v] * 1.12, 0, 1);
      em.setValue(v, amount);
    }
  }

  /* ── VRMA-анимации: бездействие и жесты в речи ────────────────── */
  const idle = {
    t: 0,
    blinkAt: 2.4,
    blinkPhase: -1,
    blinkValue: 0,
  };

  // Если VRMA почему-то не загрузились, хотя бы ставим спокойную стойку
  // из T-позы. Это только аварийный запасной вариант, не анимация.
  const FALLBACK_POSE = {
    leftUpperArm: [0, -0.120, 1.360],
    rightUpperArm: [0, 0.110, -1.350],
    leftLowerArm: [0, -0.420, -0.050],
    rightLowerArm: [0, 0.420, 0.050],
    leftUpperLeg: [0, 0, -0.028],
    rightUpperLeg: [0, 0, 0.028],
  };

  function applyFallbackStance() {
    for (const [name, rot] of Object.entries(FALLBACK_POSE)) addRot(name, rot[0], rot[1], rot[2]);
  }

  function animationUrl(animSet, file) {
    if (file === ANIMATION_FILES.dance) {
      return encodeURI(`${ANIMATION_DIR}/dance/${file}?v=1`);
    }
    return `${ANIMATION_DIR}/${animSet}/${file}?v=2`;
  }

  /* ── настройки модельки: тон кожи и скорость анимаций ──────────── */
  const _skinBase = new THREE.Color(DEFAULT_SKIN);

  function applySkinTone() {
    if (!vrm) return;
    // Текстура кожи уже содержит базовый оттенок DEFAULT_SKIN, поэтому
    // material.color умножаем на отношение «выбранный тон / базовый».
    // Так оттенок меняется только у материалов кожи, не затрагивая одежду,
    // волосы и глаза; для светлых тонов множитель может быть чуть больше 1.
    const target = new THREE.Color(settings.skin);
    const ratio = [
      clamp(target.r / Math.max(0.02, _skinBase.r), 0.03, 3.2),
      clamp(target.g / Math.max(0.02, _skinBase.g), 0.03, 3.2),
      clamp(target.b / Math.max(0.02, _skinBase.b), 0.03, 3.2),
    ];
    vrm.scene.traverse((obj) => {
      if (!obj.isMesh) return;
      const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
      for (const m of mats) {
        if (!m || !m.color || !/(^|_)SKIN($|_)/i.test(m.name || '')) continue;
        if (!m.userData.astraBaseColor) m.userData.astraBaseColor = m.color.clone();
        const source = m.userData.astraBaseColor;
        m.color.setRGB(source.r * ratio[0], source.g * ratio[1], source.b * ratio[2]);
      }
    });
  }

  function applyAnimationSpeed() {
    for (const action of Object.values(animation.actions)) {
      action.setEffectiveTimeScale(settings.speed);
    }
  }

  function refreshCompanionSettings() {
    const prev = { ...settings };
    settings.model = normalizeModel(readStored(MODEL_KEY, DEFAULT_MODEL));
    settings.speed = normalizeSpeed(readStored(SPEED_KEY, DEFAULT_SPEED));
    settings.skin = normalizeSkin(readStored(SKIN_KEY, DEFAULT_SKIN));

    if (settings.model !== prev.model) void loadModel(settings.model);
    if (settings.speed !== prev.speed) applyAnimationSpeed();
    if (settings.skin !== prev.skin) applySkinTone();
  }

  function loadAnimationSource(name, url) {
    if (!animationSources.has(name)) {
      const pending = animationLoader.loadAsync(url).then((gltf) => {
        const vrmAnim = gltf.userData.vrmAnimations && gltf.userData.vrmAnimations[0];
        if (!vrmAnim) throw new Error('в файле нет VRM-анимации');
        return vrmAnim;
      }).catch((e) => {
        animationSources.delete(name);
        throw e;
      });
      animationSources.set(name, pending);
    }
    return animationSources.get(name);
  }

  function activeAction() {
    if (animation.current === 'idle') return animation.idleAction;
    if (animation.current === 'sit') return animation.sittingAction;
    if (animation.current === 'dance') return animation.danceAction;
    return animation.actions[animation.current] || null;
  }

  function isActionActive(action) {
    return !!action && activeAction() === action;
  }

  function syncSeatMode(fade = 0) {
    const seated = animation.current === 'typing' || animation.current === 'sit';
    if (seated) {
      const wasSeated = isSeatedUi();
      const fromTop = wasSeated ? 0 : root.getBoundingClientRect().top;
      cancelUnseat();
      setSeatMode(true);
      if (!wasSeated && fade > 0) {
        animation.entering = true;
        animation.enterFromTop = fromTop;
        animation.enterUntil = animation.t + fade;
      }
      return;
    }
    // При выходе из сидячего режима класс остаётся, пока идёт перекрестное
    // затухание и плавный подъём обратно в стойку.
    if (animation.unseating || animation.gliding) return;
    setSeatMode(false);
  }

  function cancelEntryGlide() {
    const active = animation.entering || animation.docking;
    animation.entering = false;
    animation.enterUntil = 0;
    animation.docking = false;
    animation.dockUntil = 0;
    if (active) {
      root.classList.remove('is-docking');
      root.style.transform = '';
      root.style.removeProperty('--dock-ms');
    }
  }

  function cancelUnseat() {
    const active = animation.unseating || animation.gliding || animation.entering || animation.docking;
    cancelEntryGlide();
    animation.unseating = false;
    animation.unseatAt = 0;
    animation.unseatWasTyping = false;
    animation.gliding = false;
    animation.glideUntil = 0;
    if (active) {
      root.classList.remove('is-undocking', 'is-docking');
      root.style.transform = '';
      root.style.removeProperty('--dock-ms');
      root.style.bottom = '0px';
    }
  }

  function scheduleUnseat(duration, wasTyping = false) {
    cancelEntryGlide();
    animation.gliding = false;
    animation.glideUntil = 0;
    animation.unseating = true;
    animation.unseatAt = animation.t + Math.max(0.12, duration);
    animation.unseatWasTyping = !!wasTyping;
  }

  function finishUnseat() {
    animation.unseating = false;
    animation.unseatAt = 0;
    animation.unseatWasTyping = false;
    animation.gliding = false;
    animation.glideUntil = 0;
    root.classList.remove('is-undocking');
    root.style.transform = '';
    root.style.removeProperty('--dock-ms');
    setSeatMode(false);
  }

  function beginSeatGlide() {
    const currentTop = root.getBoundingClientRect().top;
    const w = state.width;
    const h = root.clientHeight || sizeFor(w).height;
    const vp = viewport();
    let targetTop;
    if (state.y != null) {
      targetTop = clampPosition(state.x == null ? 0 : state.x, state.y, w, h).y;
    } else {
      const defaultBottom = window.innerWidth <= 760 ? 88 : 76;
      targetTop = vp.h - defaultBottom - h;
    }
    const delta = targetTop - currentTop;
    animation.unseating = false;
    animation.unseatAt = 0;
    animation.gliding = true;
    animation.glideUntil = animation.t + SEAT_GLIDE;
    root.classList.add('is-undocking');
    root.style.transform = 'translateY(0px)';
    void root.offsetHeight;
    root.style.transform = `translateY(${delta.toFixed(2)}px)`;
  }

  function updateSeatTransition() {
    if (animation.unseating) {
      if (animation.t >= animation.unseatAt) beginSeatGlide();
    } else if (animation.gliding) {
      if (animation.t >= animation.glideUntil) finishUnseat();
    }
  }

  function scheduleNextSit(range = NEXT_SIT_DELAY) {
    if (!animation.sittingActions.length) {
      animation.nextSitAt = 0;
      return;
    }
    animation.nextSitAt = animation.t + range[0] + Math.random() * (range[1] - range[0]);
  }

  function removeRetiring(action) {
    if (!action) return;
    animation.retiring = animation.retiring.filter((entry) => entry.action !== action);
  }

  function retireAction(action, duration) {
    if (!action || !animation.mixer) return;
    removeRetiring(action);
    animation.retiring.push({
      action,
      stopAt: animation.mixer.time + duration + 0.12,
    });
  }

  function cleanupRetiring() {
    if (!animation.retiring.length || !animation.mixer) return;
    const now = animation.mixer.time;
    animation.retiring = animation.retiring.filter((entry) => {
      if (now < entry.stopAt) return true;
      if (!isActionActive(entry.action)) {
        try { entry.action.stop(); } catch (e) { /* ignore */ }
      }
      return false;
    });
  }

  function startIdle(index, duration, prevAction) {
    const list = animation.idleActions;
    if (!animation.ready || !list.length) return false;
    const prevName = animation.current;
    const prevWasSeated = prevName === 'sit' || prevName === 'typing';
    const n = list.length;
    const safeIndex = ((index % n) + n) % n;
    const next = list[safeIndex];
    const prev = prevAction === undefined
      ? (animation.current === 'idle' ? animation.idleAction : null)
      : prevAction;

    removeRetiring(next);
    next.reset();
    next.enabled = true;
    next.setEffectiveTimeScale(settings.speed);
    next.setEffectiveWeight(1);
    next.play();

    if (prev && prev !== next) {
      if (duration > 0) {
        prev.crossFadeTo(next, duration, false);
        retireAction(prev, duration);
      } else {
        prev.stop();
      }
    } else if (duration > 0) {
      next.fadeIn(duration);
    }

    animation.idleIndex = safeIndex;
    animation.idleAction = next;
    animation.current = 'idle';
    animation.sitPersistent = false;
    if (prevName !== 'idle') {
      // После загрузки персонаж присаживается чуть раньше, а после работы
      // или речи выдерживает более долгую паузу.
      scheduleNextSit(prevName ? NEXT_SIT_DELAY : FIRST_SIT_DELAY);
    }
    if (prevWasSeated && duration > 0) scheduleUnseat(duration, prevName === 'typing');
    else syncSeatMode();
    return true;
  }

  function advanceIdle(duration = IDLE_CROSSFADE) {
    if (animation.current !== 'idle' || animation.idleActions.length < 2) return false;
    return startIdle(
      (animation.idleIndex + 1) % animation.idleActions.length,
      duration,
      animation.idleAction,
    );
  }

  function nextIdleIndexAfterInterruption() {
    const n = animation.idleActions.length;
    if (!n) return 0;
    return (animation.idleIndex + 1) % n;
  }

  // Иногда в простое персонаж садится на нижний край окна: случайный из
  // трёх сидячих клипов, без повтора подряд. Статичные позы держим
  // несколько секунд, Sitting Idle прокручиваем целиком.
  function startSitting(index = null, duration = 0, fade = 0.55, persistent = false) {
    if (!animation.ready || !animation.sittingActions.length) return false;
    let picked = null;
    if (index != null) {
      picked = animation.sittingActions.find((entry) => entry.index === index) || null;
    }
    if (!picked) {
      const choices = animation.sittingActions.filter(
        (entry) => entry.index !== animation.lastSittingIndex,
      );
      const pool = choices.length ? choices : animation.sittingActions;
      picked = pool[Math.floor(Math.random() * pool.length)];
    }
    if (!picked || !picked.action) return false;

    const prev = activeAction();
    const next = picked.action;
    removeRetiring(next);
    next.reset();
    next.enabled = true;
    next.setEffectiveTimeScale(settings.speed);
    next.setEffectiveWeight(1);
    next.play();

    if (prev && prev !== next) {
      if (fade > 0) {
        prev.crossFadeTo(next, fade, false);
        retireAction(prev, fade);
      } else {
        prev.stop();
      }
    } else if (fade > 0) {
      next.fadeIn(fade);
    }

    animation.sittingIndex = picked.index;
    animation.lastSittingIndex = picked.index;
    animation.sittingAction = next;
    animation.current = 'sit';
    animation.silenceSince = 0;
    if (!duration) {
      const clipDuration = next.getClip().duration;
      duration = clipDuration > 1
        ? clipDuration + 1.5 + Math.random() * 3.5
        : SIT_STATIC_HOLD[0] + Math.random() * (SIT_STATIC_HOLD[1] - SIT_STATIC_HOLD[0]);
    }
    animation.sitUntil = animation.t + duration;
    animation.sitPersistent = !!persistent;
    animation.unseatWasTyping = false;
    cancelUnseat();
    syncSeatMode(fade);
    return true;
  }

  // После печати персонаж не встаёт обратно в стойку, а переходит в одну из
  // сидячих анимаций (по-турецки или просто сидя) и остаётся в ней, пока
  // его не прервут речь или новая работа ассистента.
  function startPostTypingSit(fade = 0.5) {
    const hold = POST_TYPING_SIT_HOLD[0]
      + Math.random() * (POST_TYPING_SIT_HOLD[1] - POST_TYPING_SIT_HOLD[0]);
    if (!startSitting(null, hold, fade, true)) return false;
    rampTypingLift(0, fade);
    return true;
  }

  function startDanceAction(fade = 0.32) {
    if (!animation.ready) return false;
    const next = animation.danceAction;
    if (!next) return false;
    if (animation.current === 'dance' && animation.danceAction === next) return false;
    const prevName = animation.current;
    const prev = activeAction();
    const prevWasSeated = prevName === 'typing' || prevName === 'sit';

    removeRetiring(next);
    next.reset();
    next.enabled = true;
    next.setLoop(THREE.LoopOnce, 1);
    next.clampWhenFinished = true;
    next.setEffectiveTimeScale(1);
    next.setEffectiveWeight(1);
    next.play();
    next.paused = true;
    const clipDur = next.getClip().duration;
    next.time = clamp(danceTargetTime(), 0, clipDur);

    if (prev && prev !== next) {
      if (fade > 0) {
        prev.fadeOut(fade);
        next.fadeIn(fade);
        retireAction(prev, fade);
      } else {
        prev.stop();
      }
    } else if (fade > 0) {
      next.fadeIn(fade);
    }
    animation.danceAction = next;
    animation.current = 'dance';
    animation.silenceSince = 0;
    animation.sitPersistent = false;
    if (prevWasSeated && fade > 0) scheduleUnseat(fade, prevName === 'typing');
    else syncSeatMode();
    return true;
  }

  function leaveDance(fade = 0.45) {
    if (animation.current !== 'dance') return;
    const working = document.body.dataset.assistantBusy === '1'
      && !!animation.actions.typing;
    if (working) fadeTo('typing', fade);
    else fadeTo('idle', fade);
  }

  async function initAnimations(modelVrm, animSet, token) {
    const jobs = [
      ...ANIMATION_FILES.idles.map((file, i) => ['idle' + i, file]),
      ['typing', ANIMATION_FILES.typing],
      ...ANIMATION_FILES.sitting.map((file, i) => ['sit' + i, file]),
      ['dance', ANIMATION_FILES.dance],
    ];
    const loaded = await Promise.all(jobs.map(async ([key, file]) => {
      const url = animationUrl(animSet, file);
      try {
        const vrmAnim = await loadAnimationSource(url, url);
        return [key, vrmAnim];
      } catch (e) {
        console.error('[companion] не удалось загрузить анимацию:', key, url, e);
        return [key, null];
      }
    }));

    // Пока грузились VRMA-клипы, пользователь мог переключить модель.
    if (token !== modelLoadToken || vrm !== modelVrm) return false;

    const mixer = new THREE.AnimationMixer(modelVrm.scene);
    const actions = {};
    const idleActions = [];
    const sittingActions = [];
    const vrmAnims = new Map(loaded);
    const makeLoopAction = (animKey) => {
      const vrmAnim = vrmAnims.get(animKey);
      if (!vrmAnim) return null;
      const action = mixer.clipAction(createVRMAnimationClip(vrmAnim, modelVrm));
      action.setEffectiveTimeScale(settings.speed);
      action.setLoop(THREE.LoopRepeat, Infinity);
      return action;
    };

    for (let i = 0; i < ANIMATION_FILES.idles.length; i++) {
      const action = makeLoopAction('idle' + i);
      if (!action) continue;
      actions['idle' + i] = action;
      idleActions.push(action);
    }

    const typingAction = makeLoopAction('typing');
    if (typingAction) actions.typing = typingAction;
    else console.warn('[companion] нет VRMA-клипа Typing, остаётся бездействие');

    for (let i = 0; i < ANIMATION_FILES.sitting.length; i++) {
      const action = makeLoopAction('sit' + i);
      if (!action) continue;
      actions['sit' + i] = action;
      sittingActions.push({ index: i, file: ANIMATION_FILES.sitting[i], action });
    }

    const danceVrmAnim = vrmAnims.get('dance');
    let danceAction = null;
    if (danceVrmAnim) {
      danceAction = mixer.clipAction(createVRMAnimationClip(danceVrmAnim, modelVrm));
      danceAction.setLoop(THREE.LoopOnce, 1);
      danceAction.clampWhenFinished = true;
      danceAction.enabled = true;
      danceAction.setEffectiveTimeScale(1);
    } else {
      console.warn('[companion] нет VRMA-клипа танца «科目三»');
    }

    if (!idleActions.length) {
      try {
        mixer.stopAllAction();
        mixer.uncacheRoot(modelVrm.scene);
      } catch (e) { /* ignore */ }
      console.error('[companion] нет VRMA-клипов бездействия');
      return false;
    }

    animation.mixer = mixer;
    animation.actions = actions;
    animation.idleActions = idleActions;
    animation.idleIndex = 0;
    animation.idleAction = null;
    animation.sittingActions = sittingActions;
    animation.sittingIndex = -1;
    animation.sittingAction = null;
    animation.lastSittingIndex = -1;
    animation.nextSitAt = 0;
    animation.sitUntil = 0;
    animation.sitPersistent = false;
    animation.typingLiftFrom = 0;
    animation.typingLiftTo = 0;
    animation.typingLiftStart = 0;
    animation.typingLiftEnd = 0;
    animation.unseating = false;
    animation.unseatAt = 0;
    animation.unseatWasTyping = false;
    animation.gliding = false;
    animation.glideUntil = 0;
    animation.entering = false;
    animation.enterFromTop = 0;
    animation.enterUntil = 0;
    animation.docking = false;
    animation.dockUntil = 0;
    animation.retiring = [];
    animation.current = null;
    animation.ready = true;
    animation.t = 0;
    animation.silenceSince = 0;
    animation.danceAction = danceAction;
    startIdle(0, 0, null);
    if (dance.active && danceAction) startDanceAction(0);
    return true;
  }

  function fadeTo(name, duration = 0.45) {
    if (!animation.ready) return false;
    if (animation.current === name) return false;

    const prevName = animation.current;
    const prevWasSeated = prevName === 'typing' || prevName === 'sit';
    const prev = activeAction();

    if (name === 'idle') {
      const index = nextIdleIndexAfterInterruption();
      return startIdle(index, duration, prev);
    }

    const next = animation.actions[name];
    if (!next) return false;

    removeRetiring(next);
    next.reset();
    next.enabled = true;
    next.setEffectiveTimeScale(settings.speed);
    next.setEffectiveWeight(1);
    next.play();

    if (prev && prev !== next) {
      if (duration > 0) {
        prev.crossFadeTo(next, duration, false);
        retireAction(prev, duration);
      } else {
        prev.stop();
      }
    } else if (duration > 0) {
      next.fadeIn(duration);
    }
    animation.current = name;
    if (name === 'typing') {
      rampTypingLift(1, prevName === 'sit' ? duration : 0);
    }
    const nowSeated = name === 'typing' || name === 'sit';
    if (prevWasSeated && !nowSeated && duration > 0) {
      scheduleUnseat(duration, prevName === 'typing');
    } else syncSeatMode(duration);
    return true;
  }

  function updateAnimations(dt) {
    if (!animation.ready) return;
    animation.t += dt;
    cleanupRetiring();
    updateSeatTransition();

    // Танец важнее печати и сидения: трек и клип идут строго по часам трека,
    // а по окончании трека анимация плавно возвращается к обычному поведению.
    if (dance.active && animation.danceAction) {
      animation.silenceSince = 0;
      if (animation.current !== 'dance') startDanceAction(0.32);
      if (animation.current === 'dance' && animation.danceAction) {
        const action = animation.danceAction;
        const clipDur = action.getClip().duration;
        // Держим последний кадр, если 43.5-секундный VMD короче 45-секундного трека.
        action.time = clamp(danceTargetTime(), 0, clipDur);
        action.paused = true;
      }
      return;
    }
    if (animation.current === 'dance') {
      leaveDance(0.45);
      return;
    }

    const working = document.body.dataset.assistantBusy === '1'
      && !!animation.actions.typing;

    // Любая работа ассистента важнее бездействия: он печатает.
    if (working) {
      animation.silenceSince = 0;
      if (animation.current !== 'typing') fadeTo('typing', 0.38);
      return;
    }
    if (animation.current === 'typing') {
      animation.silenceSince = 0;
      if (!startPostTypingSit(0.5)) fadeTo('idle', 0.5);
      return;
    }
    if (animation.current === 'sit') {
      animation.silenceSince = 0;
      if (animation.t >= animation.sitUntil) fadeTo('idle', 0.7);
      return;
    }
    if (animation.current === 'idle') {
      animation.silenceSince = 0;
      if (animation.sittingActions.length && animation.nextSitAt > 0
          && animation.t >= animation.nextSitAt) {
        if (startSitting()) return;
      }
      if (animation.idleActions.length > 1 && animation.idleAction) {
        const clipDuration = animation.idleAction.getClip().duration;
        const speed = Math.max(MIN_SPEED, settings.speed || 1);
        if (clipDuration - animation.idleAction.time <= IDLE_CROSSFADE * speed) {
          advanceIdle(IDLE_CROSSFADE);
        }
      }
    }
  }

  // Моргание остаётся отдельным выражением: VRMA-клипы его не содержат.
  function updateBlink(dt) {
    const now = performance.now() / 1000;
    if (idle.blinkPhase < 0 && now >= idle.blinkAt) {
      idle.blinkPhase = 0;
    }
    if (idle.blinkPhase >= 0) {
      idle.blinkPhase += dt / 0.17;
      if (idle.blinkPhase >= 1) {
        idle.blinkPhase = -1;
        idle.blinkValue = 0;
        idle.blinkAt = now + 2.6 + Math.random() * 3.2;
      } else {
        idle.blinkValue = Math.sin(Math.PI * idle.blinkPhase);
      }
    } else {
      idle.blinkValue = 0;
    }
    if (vrm && vrm.expressionManager) {
      vrm.expressionManager.setValue('blink', idle.blinkValue * 0.92);
    }
  }

  // Небольшой отладочный доступ: по нему удобно проверять позу,
  // анимации, настройки и артикуляцию, не трогая остальной интерфейс.
  window.__astraCompanion = {
    camera, scene, renderer, root, bones, base, keyboard,
    get typing() { return typingHands; },
    get vrm() { return vrm; },
    get modelReady() { return modelReady; },
    get activeModel() { return activeModel; },
    frameCamera, idle, speech, state, animation, settings,
    dance, pollDance, startDanceAction, leaveDance, danceTargetTime,
    setRot, addRot, fadeTo, startSitting, updateAnimations, updateBlink,
    applySkinTone, applyAnimationSpeed, refreshCompanionSettings, loadModel,
    posePaused: false,
    bounds() {
      if (!vrm) return null;
      const b = new THREE.Box3().setFromObject(vrm.scene);
      return { min: b.min.toArray(), max: b.max.toArray() };
    },
  };

  /* ── цикл рендера ──────────────────────────────────────────────── */
  let last = performance.now();
  let visibleCache = true;
  function refreshVisibility() {
    visibleCache = companionEnabled && document.body.dataset.view === 'chat';
  }
  function syncCompanionEnabled() {
    const next = readEnabled();
    if (next === companionEnabled) return;
    companionEnabled = next;
    if (!companionEnabled) {
      drag = null;
      root.classList.remove('is-dragging');
    }
    refreshVisibility();
    if (companionEnabled && modelReady) {
      last = performance.now();
      scheduleResize();
    }
  }
  const viewObserver = new MutationObserver(refreshVisibility);
  viewObserver.observe(document.body, { attributes: true, attributeFilter: ['data-view'] });
  const enabledObserver = new MutationObserver(syncCompanionEnabled);
  enabledObserver.observe(document.documentElement, {
    attributes: true,
    attributeFilter: ['data-companion'],
  });
  const COMPANION_SETTING_KEYS = new Set([
    MODEL_KEY, SPEED_KEY, SKIN_KEY,
  ]);
  window.addEventListener('astra:companion-settings', refreshCompanionSettings);
  window.addEventListener('storage', (event) => {
    if (event.key === ENABLED_KEY) syncCompanionEnabled();
    else if (event.key && COMPANION_SETTING_KEYS.has(event.key)) refreshCompanionSettings();
  });
  refreshVisibility();

  // В сидячем режиме привязываем таз персонажа к нижней границе окна:
  // бёдра и ноги уходят ниже края и обрезаются только экраном, а сама
  // модель по-прежнему рендерится целиком.
  // Подъём при печати плавно набирается при переходе из сидячей позы и
  // плавно опускается, когда печать сменяется сидячей анимацией.
  function typingLiftAt(t) {
    const dur = animation.typingLiftEnd - animation.typingLiftStart;
    if (!(dur > 0)) return animation.typingLiftTo;
    const x = clamp((t - animation.typingLiftStart) / dur, 0, 1);
    const eased = x * x * (3 - 2 * x);
    return animation.typingLiftFrom + (animation.typingLiftTo - animation.typingLiftFrom) * eased;
  }

  function rampTypingLift(to, duration) {
    const now = animation.t;
    const current = typingLiftAt(now);
    const dur = Math.max(0, duration);
    animation.typingLiftFrom = dur > 0 ? current : to;
    animation.typingLiftTo = to;
    animation.typingLiftStart = now;
    animation.typingLiftEnd = now + dur;
  }

  const _hipWorld = new THREE.Vector3();
  function updateSeatAnchor() {
    if (!isSeatedUi() || !vrm || animation.gliding) return;
    const hips = vrm.humanoid && vrm.humanoid.getNormalizedBoneNode('hips');
    if (!hips) return;
    hips.getWorldPosition(_hipWorld);
    _hipWorld.project(camera);
    const h = root.clientHeight || 1;
    const hipFromBottom = (_hipWorld.y * 0.5 + 0.5) * h;
    // Таз сидит прямо на нижней границе окна: бёдра и ноги обрезаются краем.
    // При печати приподнимаем персонажа, чтобы были видны колени.
    const lift = 1;
    const typing = animation.current === 'typing'
      || (animation.unseating && animation.unseatWasTyping);
    let typingLiftFactor = 0;
    if (typing || (animation.current === 'sit' && animation.sitPersistent)) {
      typingLiftFactor = typingLiftAt(animation.t);
    }
    const typingLift = (root.clientWidth || DEFAULT_WIDTH) * 0.07 * typingLiftFactor;
    const bottom = lift + typingLift - hipFromBottom;
    root.style.top = 'auto';
    root.style.bottom = bottom.toFixed(2) + 'px';

    if (animation.entering) {
      // Вход в сидячий режим: стартуем из стойки и плавно опускаемся к
      // нижней границе, пока клип перекрестно переходит в сидячий.
      const dockTop = viewport().h - bottom - h;
      const delta = animation.enterFromTop - dockTop;
      const remain = Math.max(0.1, animation.enterUntil - animation.t);
      animation.entering = false;
      animation.docking = true;
      animation.dockUntil = animation.t + remain;
      root.style.setProperty('--dock-ms', Math.round(remain * 1000) + 'ms');
      root.style.transform = `translateY(${delta.toFixed(2)}px)`;
      void root.offsetHeight;
      root.classList.add('is-docking');
      root.style.transform = 'translateY(0px)';
    } else if (animation.docking && animation.t >= animation.dockUntil) {
      animation.docking = false;
      animation.dockUntil = 0;
      root.classList.remove('is-docking');
      root.style.transform = '';
      root.style.removeProperty('--dock-ms');
    }
  }

  const _kbHip = new THREE.Vector3();
  const _kbTarget = new THREE.Vector3();
  function updateKeyboard(dt) {
    const typingActive = animation.ready && animation.current === 'typing';
    const targetOpacity = typingActive ? 1 : 0;
    const rate = typingActive ? 12 : 16;
    keyboard.opacity += (targetOpacity - keyboard.opacity)
      * (1 - Math.exp(-dt * rate));
    const hips = bones.hips;
    if (!vrm || !modelReady || !hips
        || (keyboard.opacity < 0.015 && !typingActive)) {
      if (keyboard.group.visible) {
        keyboard.opacity = 0;
        keyboard.posReady = false;
        keyboard.pressT = 0;
        if (keyboard.pressed.length) keyboard.setPressed([]);
        keyboard.group.visible = false;
      }
      return;
    }
    const width = Math.max(0.08, modelHeight * KB_WIDTH_RATIO);
    if (typingActive || !keyboard.posReady) {
      // Клавиатура парит перед персонажем и больше не привязана к кистям:
      // её положение задаётся корпусом, чтобы руки могли печатать по ней.
      hips.getWorldPosition(_kbHip);
      _kbTarget.set(
        _kbHip.x,
        _kbHip.y + width * 0.22,
        _kbHip.z + width * 1.12,
      );
      if (!keyboard.posReady) {
        keyboard.group.position.copy(_kbTarget);
        keyboard.posReady = true;
      } else {
        keyboard.group.position.lerp(_kbTarget, 1 - Math.exp(-dt * 16));
      }
      keyboard.group.scale.setScalar(width);
    }
    keyboard.group.visible = true;
    keyboard.setOpacity(keyboard.opacity);
    keyboard.pressT = 0;
    if (!typingActive && keyboard.pressed.length) keyboard.setPressed([]);
  }

  /* ── ритмичная печать по виртуальной клавиатуре ─────────────────── */
  const TYPING_BEAT = 0.27;
  const TYPING_HOVER_RATIO = 0.32;
  const TYPING_PRESS_RATIO = 0.055;
  const TYPING_ARC_RATIO = 0.03;
  const TYPING_PALM_REACH_RATIO = 0.10;
  const TYPING_PRESS_START = 0.26;
  const TYPING_PRESS_END = 0.74;
  const typingHands = {
    active: false,
    weight: 0,
    t: 0,
    beat: 0,
    phase: 0,
    keyCache: [],
    lastKeyBySide: { left: null, right: null },
    pressedKey: null,
    activeKey: null,
    activeSide: 'left',
    rng: 0x51ed270b,
    session: 0,
    handLocalQ: { left: null, right: null },
  };

  function resetTypingHandsState() {
    typingHands.active = false;
    typingHands.weight = 0;
    typingHands.t = 0;
    typingHands.beat = 0;
    typingHands.phase = 0;
    typingHands.keyCache = [];
    typingHands.lastKeyBySide.left = null;
    typingHands.lastKeyBySide.right = null;
    typingHands.pressedKey = null;
    typingHands.activeKey = null;
    typingHands.handLocalQ.left = null;
    typingHands.handLocalQ.right = null;
  }

  function resetTypingPlan() {
    typingHands.t = 0;
    typingHands.beat = 0;
    typingHands.phase = 0;
    typingHands.keyCache = [];
    typingHands.lastKeyBySide.left = null;
    typingHands.lastKeyBySide.right = null;
    typingHands.pressedKey = null;
    typingHands.activeKey = null;
    typingHands.rng = (0x51ed270b
      ^ Math.imul(++typingHands.session, 0x9e3779b1)) >>> 0;
  }

  function typingRandom() {
    let t = typingHands.rng += 0x6d2b79f5;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  }

  function keyCenterPx(k) {
    return [k.x + k.w / 2, k.y + k.h / 2];
  }

  function ensureTypingKey(beat) {
    while (typingHands.keyCache.length <= beat) {
      const n = typingHands.keyCache.length;
      const side = n % 2 === 0 ? 'left' : 'right';
      const pool = side === 'left' ? keyboard.leftKeys : keyboard.rightKeys;
      if (!pool.length) {
        typingHands.keyCache.push(null);
        continue;
      }
      const last = typingHands.lastKeyBySide[side];
      let choices = last ? pool.filter((k) => k !== last) : pool.slice();
      if (!choices.length) choices = pool.slice();
      if (last && choices.length > 1) {
        const [lx, ly] = keyCenterPx(last);
        const near = choices.filter((k) => {
          const [kx, ky] = keyCenterPx(k);
          return Math.abs(kx - lx) <= 240 && Math.abs(ky - ly) <= 170;
        });
        if (near.length) choices = near;
      }
      const pick = choices[Math.floor(typingRandom() * choices.length)] || pool[0];
      typingHands.keyCache.push(pick);
      typingHands.lastKeyBySide[side] = pick;
    }
    return typingHands.keyCache[beat];
  }

  function typingPressDepth(p) {
    if (p <= TYPING_PRESS_START || p >= TYPING_PRESS_END) return 0;
    const q = (p - TYPING_PRESS_START)
      / (TYPING_PRESS_END - TYPING_PRESS_START);
    return Math.pow(Math.sin(Math.PI * q), 0.75);
  }

  function handLocalBasisQuat(side) {
    const cached = typingHands.handLocalQ[side];
    if (cached) return cached;
    const middle = bones[side + 'MiddleProximal'];
    const f = middle
      ? middle.position.clone()
      : new THREE.Vector3(side === 'left' ? -1 : 1, 0, 0);
    if (f.lengthSq() < 1e-8) f.set(side === 'left' ? -1 : 1, 0, 0);
    f.normalize();
    const p = new THREE.Vector3(0, -1, 0);
    p.addScaledVector(f, -p.dot(f));
    if (p.lengthSq() < 1e-8) p.set(0, 0, 1).addScaledVector(f, -f.z);
    p.normalize();
    const z = new THREE.Vector3().crossVectors(f, p).normalize();
    const q = new THREE.Quaternion().setFromRotationMatrix(
      new THREE.Matrix4().makeBasis(f, p, z),
    );
    typingHands.handLocalQ[side] = q;
    return q;
  }

  // Естественная ориентация кисти над клавиатурой: тыльная сторона
  // повёрнута к зрителю, ладонь — вниз-назад, пальцы вытянуты вперёд-вниз.
  function typingHandFrame(side, outF, outP) {
    const sideSign = side === 'left' ? 1 : -1;
    // Кисти развёрнуты к себе (к центру клавиатуры) примерно на 30°.
    outF.set(-sideSign * 0.10, -0.20, 0.97).normalize()
      .applyAxisAngle(new THREE.Vector3(0, 1, 0), -sideSign * THREE.MathUtils.degToRad(30));
    outP.set(0, -1, -0.15);
    outP.addScaledVector(outF, -outP.dot(outF));
    if (outP.lengthSq() < 1e-8) outP.set(0, 0, 1);
    outP.normalize();
  }

  // Двухзвенная IK для нормализованных костей руки: ставит кисть над
  // клавишей (ладонью к ней) так, чтобы пальцы не проваливались под плоскость.
  function solveTypingArm(side, wristTargetWorld, outUpper, outLower, outHand) {
    const upper = bones[side + 'UpperArm'];
    const lower = bones[side + 'LowerArm'];
    const hand = bones[side + 'Hand'];
    if (!upper || !lower || !hand) return false;
    const sideSign = side === 'left' ? 1 : -1;
    const S = upper.getWorldPosition(new THREE.Vector3());
    const Eold = lower.getWorldPosition(new THREE.Vector3());
    const Wold = hand.getWorldPosition(new THREE.Vector3());
    const L1 = Eold.distanceTo(S);
    const L2 = Wold.distanceTo(Eold);
    if (!(L1 > 1e-5) || !(L2 > 1e-5)) return false;

    const toT = wristTargetWorld.clone().sub(S);
    let dist = toT.length();
    const maxD = (L1 + L2) * 0.995;
    const minD = Math.abs(L1 - L2) + 1e-3;
    if (dist > maxD) {
      toT.multiplyScalar(maxD / dist);
      dist = maxD;
    } else if (dist < minD) {
      if (dist < 1e-5) toT.set(0, -1, 0);
      toT.setLength(minD);
      dist = minD;
    }
    const dir = toT.clone().normalize();
    const T = S.clone().add(toT);
    const a = (L1 * L1 - L2 * L2 + dist * dist) / (2 * dist);
    const h = Math.sqrt(Math.max(0, L1 * L1 - a * a));
    const pole = new THREE.Vector3(sideSign * 0.45, -0.85, 0.75);
    pole.addScaledVector(dir, -pole.dot(dir));
    if (pole.lengthSq() < 1e-6) {
      pole.set(sideSign, 0, 0);
      pole.addScaledVector(dir, -pole.dot(dir));
    }
    pole.normalize();
    const E = S.clone().addScaledVector(dir, a).addScaledVector(pole, h);

    const cur1 = Eold.clone().sub(S).normalize();
    const des1 = E.clone().sub(S).normalize();
    const q1 = new THREE.Quaternion().setFromUnitVectors(cur1, des1);
    const parentWorldQ = upper.parent.getWorldQuaternion(new THREE.Quaternion());
    const upperWorldOld = upper.getWorldQuaternion(new THREE.Quaternion());
    const lowerWorldOld = lower.getWorldQuaternion(new THREE.Quaternion());
    const upperWorldNew = q1.clone().multiply(upperWorldOld);
    outUpper.copy(parentWorldQ).invert().multiply(upperWorldNew);

    const cur2 = Wold.clone().sub(Eold).normalize().applyQuaternion(q1);
    const des2 = T.clone().sub(E).normalize();
    const q2 = new THREE.Quaternion().setFromUnitVectors(cur2, des2);
    const lowerWorldNew = q2.clone().multiply(q1).multiply(lowerWorldOld);
    outLower.copy(upperWorldNew).invert().multiply(lowerWorldNew);

    const F = new THREE.Vector3();
    const palm = new THREE.Vector3();
    typingHandFrame(side, F, palm);
    const zWorld = new THREE.Vector3().crossVectors(F, palm).normalize();
    const handWorldQ = new THREE.Quaternion().setFromRotationMatrix(
      new THREE.Matrix4().makeBasis(F, palm, zWorld),
    );
    const localHandQ = handLocalBasisQuat(side);
    handWorldQ.multiply(localHandQ.clone().invert());
    outHand.copy(lowerWorldNew).invert().multiply(handWorldQ);
    return true;
  }

  const _typingTargets = {
    left: new THREE.Vector3(),
    right: new THREE.Vector3(),
  };
  const _typingBase = {
    left: { upper: new THREE.Quaternion(), lower: new THREE.Quaternion(), hand: new THREE.Quaternion() },
    right: { upper: new THREE.Quaternion(), lower: new THREE.Quaternion(), hand: new THREE.Quaternion() },
  };
  const _typingOut = {
    left: { upper: new THREE.Quaternion(), lower: new THREE.Quaternion(), hand: new THREE.Quaternion() },
    right: { upper: new THREE.Quaternion(), lower: new THREE.Quaternion(), hand: new THREE.Quaternion() },
  };
  const _typingOk = { left: false, right: false };
  const _typingNormal = new THREE.Vector3();
  const _typingF = new THREE.Vector3();
  const _typingP = new THREE.Vector3();
  const _typingFA = new THREE.Vector3();
  const _typingPA = new THREE.Vector3();
  const _typingFB = new THREE.Vector3();
  const _typingPB = new THREE.Vector3();
  const _typingKeyA = new THREE.Vector3();
  const _typingKeyP0 = new THREE.Vector3();
  const _typingKeyP1 = new THREE.Vector3();

  const TYPING_FINGER_CURLS = {
    Index: [24, 28, 14],
    Middle: [27, 32, 15],
    Ring: [30, 34, 17],
    Little: [32, 36, 18],
  };
  const _curlQ = new THREE.Quaternion();
  const _curlAxis = new THREE.Vector3(0, 0, 1);
  const _curlTarget = new THREE.Quaternion();
  function applyTypingFingers(side, w) {
    const sideSign = side === 'left' ? 1 : -1;
    for (const finger of Object.keys(TYPING_FINGER_CURLS)) {
      const angles = TYPING_FINGER_CURLS[finger];
      const parts = ['Proximal', 'Intermediate', 'Distal'];
      for (let i = 0; i < parts.length; i++) {
        const bone = bones[side + finger + parts[i]];
        const rest = bone && base.get(bone);
        if (!bone || !rest) continue;
        const rad = THREE.MathUtils.degToRad(angles[i]) * sideSign;
        _curlQ.setFromAxisAngle(_curlAxis, rad);
        _curlTarget.copy(rest.quat).multiply(_curlQ);
        bone.quaternion.slerp(_curlTarget, w);
      }
    }
  }

  function updateTypingHands(dt) {
    const typingActive = animation.ready && animation.current === 'typing';
    if (!vrm || !modelReady || !bones.hips
        || !bones.leftUpperArm || !bones.leftLowerArm || !bones.leftHand
        || !bones.rightUpperArm || !bones.rightLowerArm || !bones.rightHand) {
      resetTypingHandsState();
      if (keyboard.pressed.length) keyboard.setPressed([]);
      return;
    }
    if (typingActive && !typingHands.active) {
      typingHands.active = true;
      resetTypingPlan();
    } else if (!typingActive && typingHands.active) {
      typingHands.active = false;
    }
    const targetWeight = typingActive ? 1 : 0;
    const weightRate = typingActive ? 16 : 11;
    typingHands.weight += (targetWeight - typingHands.weight)
      * (1 - Math.exp(-dt * weightRate));
    if (!typingActive && typingHands.weight < 0.002) {
      typingHands.weight = 0;
      typingHands.pressedKey = null;
      if (keyboard.pressed.length) keyboard.setPressed([]);
      return;
    }
    if (typingActive) typingHands.t += dt;

    const beatPos = typingHands.t / TYPING_BEAT;
    const beat = Math.floor(beatPos);
    const p = beatPos - beat;
    typingHands.beat = beat;
    typingHands.phase = p;
    const activeSide = beat % 2 === 0 ? 'left' : 'right';
    const otherSide = activeSide === 'left' ? 'right' : 'left';
    const activeKey = ensureTypingKey(beat);
    const nextKey = ensureTypingKey(beat + 1);
    const prevOtherKey = beat > 0 ? ensureTypingKey(beat - 1) : nextKey;
    typingHands.activeSide = activeSide;
    typingHands.activeKey = activeKey;
    if (!activeKey || !nextKey) {
      typingHands.pressedKey = null;
      if (keyboard.pressed.length) keyboard.setPressed([]);
      return;
    }

    keyboard.group.updateMatrixWorld(true);
    _typingNormal.set(0, 0, 1)
      .transformDirection(keyboard.group.matrixWorld).normalize();
    const width = keyboard.group.scale.x
      || Math.max(0.08, modelHeight * KB_WIDTH_RATIO);
    const hover = width * TYPING_HOVER_RATIO;
    const pressDrop = width * TYPING_PRESS_RATIO;
    const arc = width * TYPING_ARC_RATIO;
    const reach = width * TYPING_PALM_REACH_RATIO;
    const depth = typingPressDepth(p);
    const u = p * p * (3 - 2 * p);

    typingHandFrame(activeSide, _typingFA, _typingPA);
    typingHandFrame(otherSide, _typingFB, _typingPB);
    keyboard.keyWorld(activeKey, _typingKeyA);
    _typingTargets[activeSide].copy(_typingKeyA)
      .addScaledVector(_typingFA, -reach)
      .addScaledVector(_typingNormal, hover - pressDrop * depth);

    keyboard.keyWorld(prevOtherKey, _typingKeyP0);
    keyboard.keyWorld(nextKey, _typingKeyP1);
    _typingKeyP0.lerp(_typingKeyP1, u);
    const travelArc = beat > 0 ? arc * Math.sin(Math.PI * p) : 0;
    _typingTargets[otherSide].copy(_typingKeyP0)
      .addScaledVector(_typingFB, -reach)
      .addScaledVector(_typingNormal, hover + travelArc);

    const pressedKey = typingActive && depth > 0.35 && typingHands.weight > 0.3
      ? activeKey : null;
    typingHands.pressedKey = pressedKey;
    const wanted = pressedKey ? [pressedKey] : [];
    if (keyboard.pressed.length !== wanted.length
        || (wanted.length && keyboard.pressed[0] !== pressedKey)) {
      keyboard.setPressed(wanted);
    }

    for (const side of ['left', 'right']) {
      _typingBase[side].upper.copy(bones[side + 'UpperArm'].quaternion);
      _typingBase[side].lower.copy(bones[side + 'LowerArm'].quaternion);
      _typingBase[side].hand.copy(bones[side + 'Hand'].quaternion);
      _typingOk[side] = solveTypingArm(
        side, _typingTargets[side],
        _typingOut[side].upper, _typingOut[side].lower, _typingOut[side].hand,
      );
    }
    const w = clamp(typingHands.weight, 0, 1);
    for (const side of ['left', 'right']) {
      if (!_typingOk[side]) continue;
      const upper = bones[side + 'UpperArm'];
      const lower = bones[side + 'LowerArm'];
      const hand = bones[side + 'Hand'];
      upper.quaternion.copy(_typingBase[side].upper).slerp(_typingOut[side].upper, w);
      lower.quaternion.copy(_typingBase[side].lower).slerp(_typingOut[side].lower, w);
      hand.quaternion.copy(_typingBase[side].hand).slerp(_typingOut[side].hand, w);
      applyTypingFingers(side, w);
    }
  }

  function frame(now) {
    requestAnimationFrame(frame);
    const dt = Math.min(0.05, Math.max(0.001, (now - last) / 1000));
    last = now;

    // Сцена и опрос голоса — только когда компаньон включён и виден на главной.
    if (!visibleCache || document.hidden) return;
    pollVoice(now);
    void pollDance(now);

    if (modelReady && vrm) {
      const dbg = window.__astraCompanion;
      if (!dbg || !dbg.posePaused) {
        idle.t += dt;
        updateAnimations(dt);
        updateBlink(dt);
        if (animation.mixer) animation.mixer.update(dt);
        applyArmPoseCorrection();
        updateKeyboard(dt);
        updateTypingHands(dt);
      }
      updateSpeech(dt, idle.t, now);
      vrm.update(dt);
      renderer.render(scene, camera);
      updateSeatAnchor();
    }
  }

  restorePlacement();
  scheduleResize();
  void loadModel(settings.model);
  requestAnimationFrame(frame);
})();
