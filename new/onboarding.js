/*
 * Астра — первое знакомство.
 *
 * Тёмный космос на canvas: статичное звёздное небо.
 * Шаг 1 начинается с короткой заставки: рукописное «АСТРА» и подпись,
 * затем плавный переход к форме имени, даты рождения и рассказа о себе.
 * Шаг 2 — выбор образа: слева список вариантов, справа крупная картинка
 * выбранной модельки (те же образы, что на витрине).
 *
 * Прогресс хранится в localStorage: astra_onboarding_v1, astra_user_name_v1,
 * astra_user_birthday_v1, astra_user_about_v1, astra_companion_enabled_v1,
 * astra_companion_model_v1. Профиль также сохраняется на сервере.
 */
(() => {
  'use strict';

  const DONE_KEY = 'astra_onboarding_v1';
  const NAME_KEY = 'astra_user_name_v1';
  const BIRTHDAY_KEY = 'astra_user_birthday_v1';
  const ABOUT_KEY = 'astra_user_about_v1';
  const MODEL_KEY = 'astra_companion_model_v1';
  const ENABLED_KEY = 'astra_companion_enabled_v1';
  const VALID_MODELS = ['astra', 'astra2', 'astra3', 'astra4', 'astra5', 'none'];
  const PREVIEW_MODELS = ['astra', 'astra2', 'astra3', 'astra4', 'astra5'];

  const root = document.documentElement;
  const overlay = document.getElementById('onboarding');
  if (!overlay) return;

  const readStored = (key, fallback = '') => {
    try {
      const value = localStorage.getItem(key);
      return value == null ? fallback : value;
    } catch (e) {
      return fallback;
    }
  };
  const writeStored = (key, value) => {
    try { localStorage.setItem(key, String(value)); } catch (e) { /* ignore */ }
  };
  const normalizeName = (value) => String(value || '').replace(/\s+/g, ' ').trim().slice(0, 32);
  const isValidName = (value) => {
    const name = normalizeName(value);
    return name.length >= 1 && /[\p{L}\p{N}]/u.test(name);
  };
  const normalizeBirthday = (value) => {
    const text = String(value || '').trim();
    if (!/^\d{4}-\d{2}-\d{2}$/.test(text)) return '';
    const [y, m, d] = text.split('-').map(Number);
    const dt = new Date(Date.UTC(y, m - 1, d));
    if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== m - 1 || dt.getUTCDate() !== d) return '';
    if (y < 1900) return '';
    return text;
  };
  const localTodayIso = () => {
    const d = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  };
  const isFutureBirthday = (value) => !!value && value > localTodayIso();
  const normalizeAbout = (value) => String(value || '')
    .replace(/\r\n?/g, '\n')
    .split('\n').map((line) => line.replace(/[ \t]+$/g, '')).join('\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim()
    .slice(0, 500);
  const normalizeModel = (value) => (VALID_MODELS.includes(value) ? value : 'astra');
  const STEP_PATHS = { 1: '/step/1', 2: '/step/2' };
  const stepFromPath = (pathname) => {
    const clean = String(pathname || '/').replace(/\/+$/, '') || '/';
    if (clean === STEP_PATHS[1]) return 1;
    if (clean === STEP_PATHS[2]) return 2;
    return 0;
  };
  const setStepRoute = (step, mode = 'replace') => {
    const path = STEP_PATHS[step];
    if (!path || location.protocol === 'file:') return;
    if (location.pathname === path && !location.search) return;
    const nextState = { onboarding: step };
    try {
      if (mode === 'push') history.pushState(nextState, '', path);
      else history.replaceState(nextState, '', path);
    } catch (e) { /* ignore */ }
  };
  const setHomeRoute = () => {
    if (location.protocol === 'file:') return;
    if (location.pathname === '/home' && !location.search) return;
    try {
      history.replaceState({ view: 'chat' }, '', '/home');
    } catch (e) { /* ignore */ }
  };

  const routeStep = stepFromPath(location.pathname);
  const forceOpen = routeStep > 0
    || root.dataset.onboardingForce === '1'
    || new URLSearchParams(location.search).get('onboarding') === '1';
  if (!forceOpen && readStored(DONE_KEY) === '1') {
    root.removeAttribute('data-onboarding');
    return;
  }

  // Подготовка ко входу всегда живёт на своём адресе: /step/1 или /step/2.
  const initialStep = routeStep || 1;
  setStepRoute(initialStep, 'replace');

  const app = document.querySelector('.app');
  const stage = document.getElementById('onboardingStage');
  const counterNow = document.getElementById('onboardingCounterNow');
  const nameField = document.getElementById('onboardingNameField');
  const form = document.getElementById('onboardingNameForm');
  const nameInput = document.getElementById('onboardingNameInput');
  const nameError = document.getElementById('onboardingNameError');
  const birthdayField = document.getElementById('onboardingBirthdayField');
  const birthInput = document.getElementById('onboardingBirthDate');
  const birthdayError = document.getElementById('onboardingBirthdayError');
  const aboutInput = document.getElementById('onboardingAbout');
  const nextButton = document.getElementById('onboardingNameNext');
  const panels = Array.from(overlay.querySelectorAll('[data-onboarding-panel]'));
  const intro = document.getElementById('onboardingIntro');
  const choicesWrap = document.getElementById('onboardingModels');
  const choices = Array.from(overlay.querySelectorAll('[data-onboarding-model]'));
  const modelNext = document.getElementById('onboardingModelNext');
  const modelBack = document.getElementById('onboardingModelBack');
  const previewStage = document.getElementById('onboardingPreviewStage');
  const previewImage = document.getElementById('onboardingPreviewImage');
  const previewNone = document.getElementById('onboardingPreviewNone');
  const previewBadge = document.getElementById('onboardingPreviewBadge');

  const bridge = window.__astraOnboardingBridge || null;
  const storedEnabled = readStored(ENABLED_KEY, '1') !== '0';
  const initialModel = normalizeModel(
    storedEnabled ? (readStored(MODEL_KEY, 'astra') || 'astra') : 'none'
  );

  const state = {
    step: 'name',
    name: normalizeName(readStored(NAME_KEY, '')),
    birthday: normalizeBirthday(readStored(BIRTHDAY_KEY, '')),
    about: normalizeAbout(readStored(ABOUT_KEY, '')),
    model: initialModel,
    busy: false,
    finishing: false,
    panel: '',
  };
  const touched = { name: false, birthday: false, about: false };
  if (birthInput) birthInput.max = localTodayIso();

  const timers = {};
  function setTimer(key, fn, ms) {
    clearTimeout(timers[key]);
    timers[key] = setTimeout(() => {
      timers[key] = 0;
      fn();
    }, ms);
  }
  function clearTimer(key) {
    clearTimeout(timers[key]);
    timers[key] = 0;
  }

  const clamp = (value, min, max) => Math.min(max, Math.max(min, value));
  const TAU = Math.PI * 2;
  const motionQuery = window.matchMedia('(prefers-reduced-motion: reduce)');
  let reduced = motionQuery.matches;

  /* ══ статичное звёздное небо на canvas ═════════════════════════════ */
  const skyCanvas = document.getElementById('onboardingSky');
  const cosmos = {
    ctx: skyCanvas ? skyCanvas.getContext('2d') : null,
    w: 0,
    h: 0,
    dpr: 1,
    active: false,
  };

  function seededRandom(seed) {
    let a = seed >>> 0;
    return () => {
      a |= 0;
      a = (a + 0x6D2B79F5) | 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }
  function softBlob(g, x, y, r, color, alpha) {
    const c = color || [255, 255, 255];
    const grad = g.createRadialGradient(x, y, 0, x, y, r);
    grad.addColorStop(0, `rgba(${c[0]},${c[1]},${c[2]},${alpha})`);
    grad.addColorStop(0.42, `rgba(${c[0]},${c[1]},${c[2]},${alpha * 0.5})`);
    grad.addColorStop(1, `rgba(${c[0]},${c[1]},${c[2]},0)`);
    g.fillStyle = grad;
    g.beginPath();
    g.arc(x, y, r, 0, TAU);
    g.fill();
  }

  function paintSky(g, w, h) {
    const rnd = seededRandom(0xA57A2026);
    g.clearRect(0, 0, w, h);
    g.fillStyle = '#02030a';
    g.fillRect(0, 0, w, h);

    const minDim = Math.min(w, h);
    const area = w * h;

    // Глубокий тёмный градиент.
    const bg = g.createLinearGradient(0, 0, w * 0.3, h);
    bg.addColorStop(0, '#02040d');
    bg.addColorStop(0.36, '#010207');
    bg.addColorStop(0.72, '#010206');
    bg.addColorStop(1, '#010207');
    g.fillStyle = bg;
    g.fillRect(0, 0, w, h);

    // Едва заметные нейтральные туманности.
    g.save();
    g.globalCompositeOperation = 'lighter';
    softBlob(g, w * 0.16, h * 0.22, minDim * 0.76, [150, 154, 162], 0.065);
    softBlob(g, w * 0.78, h * 0.74, minDim * 0.64, [136, 140, 148], 0.045);
    softBlob(g, w * 0.56, h * 0.34, minDim * 0.50, [160, 164, 172], 0.03);
    g.restore();

    const starTints = [
      [255, 255, 255],
      [238, 241, 246],
      [210, 214, 222],
      [255, 246, 232],
      [242, 235, 225],
      [224, 226, 230],
    ];

    // Россыпь звёзд по всему небу.
    const fieldStars = clamp(Math.round(area / 7200), 80, 210);
    g.save();
    g.globalCompositeOperation = 'lighter';
    for (let i = 0; i < fieldStars; i++) {
      const x = rnd() * w;
      const y = rnd() * h;
      const big = rnd() < 0.045;
      const rad = big ? 1.05 + rnd() * 0.95 : 0.32 + rnd() * 0.62;
      const tint = starTints[Math.floor(rnd() * starTints.length)];
      const alpha = (big ? 0.52 : 0.14) + rnd() * (big ? 0.26 : 0.36);
      if (big) {
        softBlob(g, x, y, rad * 7, tint, 0.075);
        g.strokeStyle = `rgba(${tint[0]},${tint[1]},${tint[2]},.26)`;
        g.lineWidth = 0.6;
        const cross = rad * 4.6;
        g.beginPath();
        g.moveTo(x - cross, y);
        g.lineTo(x + cross, y);
        g.moveTo(x, y - cross);
        g.lineTo(x, y + cross);
        g.stroke();
      }
      g.fillStyle = `rgba(${tint[0]},${tint[1]},${tint[2]},${alpha})`;
      g.beginPath();
      g.arc(x, y, rad, 0, TAU);
      g.fill();
    }
    g.restore();
  }

  function resizeCosmos() {
    const g = cosmos.ctx;
    if (!g || !skyCanvas) return;
    const w = Math.max(1, window.innerWidth);
    const h = Math.max(1, window.innerHeight);
    const dpr = Math.min(2, Math.max(1, window.devicePixelRatio || 1));
    cosmos.w = w;
    cosmos.h = h;
    cosmos.dpr = dpr;
    skyCanvas.width = Math.round(w * dpr);
    skyCanvas.height = Math.round(h * dpr);
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    paintSky(g, w, h);
  }

  function startCosmos() {
    if (!cosmos.ctx) return;
    cosmos.active = true;
    resizeCosmos();
  }

  function stopCosmos() {
    cosmos.active = false;
    cancelAnimationFrame(cosmosResizeTick);
    cosmosResizeTick = 0;
  }

  function onMotionPreferenceChange() {
    reduced = motionQuery.matches;
    if (reduced && state.step === 'intro') leaveIntro();
  }
  if (motionQuery.addEventListener) motionQuery.addEventListener('change', onMotionPreferenceChange);
  else if (motionQuery.addListener) motionQuery.addListener(onMotionPreferenceChange);

  let cosmosResizeTick = 0;
  window.addEventListener('resize', () => {
    if (!cosmos.active) return;
    cancelAnimationFrame(cosmosResizeTick);
    cosmosResizeTick = requestAnimationFrame(() => {
      cosmosResizeTick = 0;
      if (cosmos.active) resizeCosmos();
    });
  });

  /* ══ шаги и панели ══════════════════════════════════════════════════ */
  function lockApp() {
    if (!app) return;
    app.inert = true;
    app.setAttribute('aria-hidden', 'true');
  }
  function unlockApp() {
    if (!app) return;
    app.inert = false;
    app.removeAttribute('aria-hidden');
  }
  function syncOverlayLabel() {
    if (state.step === 'intro') overlay.setAttribute('aria-labelledby', 'onboardingIntroTitle');
    else if (state.step === 'name') overlay.setAttribute('aria-labelledby', 'onboardingNameTitle');
    else overlay.setAttribute('aria-labelledby', 'onboardingModelTitle');
  }
  function showPanel(name, options = {}) {
    state.panel = name;
    const enterMs = options.enterMs || 0;
    for (const panel of panels) {
      const active = panel.dataset.onboardingPanel === name;
      panel.hidden = !active;
      panel.classList.remove('is-visible', 'is-leaving');
      panel.style.removeProperty('--ob-enter');
      if (active) {
        if (enterMs) panel.style.setProperty('--ob-enter', `${enterMs}ms`);
        void panel.offsetWidth;
        panel.classList.add('is-visible');
      }
    }
  }
  function focusHeading(panelName) {
    const panel = panels.find((p) => p.dataset.onboardingPanel === panelName);
    const heading = panel && panel.querySelector('h2');
    if (!heading) return;
    heading.setAttribute('tabindex', '-1');
    heading.focus({ preventScroll: true });
  }

  /* ══ стартовая заставка шага 1 ══════════════════════════════════════ */
  function leaveIntro() {
    if (state.step !== 'intro' || state.finishing) return false;
    if (!intro || intro.classList.contains('is-leaving')) return false;
    clearTimer('introStart');
    clearTimer('introExit');
    intro.classList.add('is-leaving');
    overlay.removeAttribute('aria-busy');
    setTimer('introSwitch', () => {
      if (state.step !== 'intro' || state.finishing) return;
      state.step = 'name';
      state.panel = 'name';
      overlay.dataset.step = 'name';
      syncOverlayLabel();
      if (counterNow) counterNow.textContent = '01';
      clearNameError();
      clearBirthdayError();
      showPanel('name', { enterMs: 880 });
      if (stage) stage.scrollTop = 0;
      setTimer('focusName', () => {
        if (state.step === 'name' && !state.finishing) {
          nameInput.focus({ preventScroll: true });
          const end = nameInput.value.length;
          try { nameInput.setSelectionRange(end, end); } catch (e) { /* ignore */ }
        }
      }, reduced ? 20 : 420);
    }, reduced ? 0 : 160);
    setTimer('introHide', () => {
      if (state.step === 'intro') return;
      intro.hidden = true;
      intro.classList.remove('is-writing', 'is-leaving');
    }, reduced ? 20 : 760);
    return true;
  }

  function startIntro() {
    if (!intro) {
      state.step = 'name';
      state.panel = 'name';
      overlay.dataset.step = 'name';
      syncOverlayLabel();
      if (counterNow) counterNow.textContent = '01';
      showPanel('name');
      return;
    }
    clearTimer('introStart');
    clearTimer('introExit');
    clearTimer('introSwitch');
    clearTimer('introHide');
    clearTimer('focusName');
    state.step = 'intro';
    state.panel = 'intro';
    overlay.dataset.step = 'intro';
    syncOverlayLabel();
    if (counterNow) counterNow.textContent = '01';
    intro.hidden = false;
    intro.classList.remove('is-writing', 'is-leaving');
    overlay.setAttribute('aria-busy', 'true');
    showPanel('intro');
    if (stage) stage.scrollTop = 0;
    void intro.offsetWidth;
    setTimer('focusIntro', () => {
      if (state.step === 'intro' && !state.finishing) {
        overlay.focus({ preventScroll: true });
      }
    }, 20);
    setTimer('introStart', () => {
      if (state.step !== 'intro' || state.finishing) return;
      intro.classList.add('is-writing');
      setTimer('introExit', leaveIntro, 2750);
    }, 80);
  }

  function clearNameError() {
    form.classList.remove('is-invalid');
    nameField?.classList.remove('is-invalid');
    nameError.hidden = true;
    nameInput.removeAttribute('aria-invalid');
  }
  function showNameError() {
    form.classList.remove('is-invalid');
    nameField?.classList.remove('is-invalid');
    void nameField?.offsetWidth;
    nameField?.classList.add('is-invalid');
    nameError.hidden = false;
    nameInput.setAttribute('aria-invalid', 'true');
    nameInput.focus({ preventScroll: true });
    nameInput.select();
  }
  function clearBirthdayError() {
    birthdayField?.classList.remove('is-invalid');
    birthdayError.hidden = true;
    birthInput?.removeAttribute('aria-invalid');
  }
  function showBirthdayError() {
    birthdayField?.classList.remove('is-invalid');
    void birthdayField?.offsetWidth;
    birthdayField?.classList.add('is-invalid');
    birthdayError.hidden = false;
    birthInput?.setAttribute('aria-invalid', 'true');
    birthInput?.focus({ preventScroll: true });
  }
  function currentProfilePayload() {
    return {
      name: normalizeName(state.name),
      birth_date: normalizeBirthday(state.birthday),
      about: normalizeAbout(state.about),
    };
  }
  function persistProfileFields() {
    writeStored(NAME_KEY, state.name);
    writeStored(BIRTHDAY_KEY, state.birthday);
    writeStored(ABOUT_KEY, state.about);
    if (bridge && typeof bridge.setUserProfile === 'function') {
      try { bridge.setUserProfile(currentProfilePayload()); } catch (e) { /* ignore */ }
    } else if (bridge && typeof bridge.setUserName === 'function') {
      try { bridge.setUserName(state.name); } catch (e) { /* ignore */ }
    }
  }
  async function loadServerProfile() {
    if (location.protocol === 'file:') return;
    try {
      const res = await fetch('/api/profile', { cache: 'no-store' });
      if (!res.ok) return;
      const data = await res.json();
      if (!data || !data.ok || !data.profile || !data.has_profile) return;
      const prof = data.profile;
      if (!touched.name) {
        state.name = normalizeName(prof.name);
        nameInput.value = state.name;
        writeStored(NAME_KEY, state.name);
      }
      if (!touched.birthday) {
        state.birthday = normalizeBirthday(prof.birth_date);
        if (birthInput) birthInput.value = state.birthday;
        writeStored(BIRTHDAY_KEY, state.birthday);
      }
      if (!touched.about) {
        state.about = normalizeAbout(prof.about);
        if (aboutInput) aboutInput.value = state.about;
        writeStored(ABOUT_KEY, state.about);
      }
    } catch (e) { /* локальные данные уже подставлены */ }
  }

  /* ══ крупный просмотр выбранного образа ═════════════════════════════ */
  const PREVIEW_INFO = {
    astra: { label: 'Образ 1', image: '/assets/companions/astra-1.webp?v=2' },
    astra2: { label: 'Образ 2', image: '/assets/companions/astra-2.webp?v=3' },
    astra3: { label: 'Образ 3', image: '/assets/companions/astra-3.webp?v=2' },
    astra4: { label: 'Образ 4', image: '/assets/companions/astra-4.webp?v=6' },
    astra5: { label: 'Образ 5', image: '/assets/companions/astra-5.webp?v=3' },
  };

  function updatePreviewUi(choice) {
    const isNone = choice === 'none' || !PREVIEW_MODELS.includes(choice);
    const stageEl = previewStage;
    stageEl.classList.toggle('is-none', isNone);
    previewNone.hidden = !isNone;
    previewBadge.hidden = isNone;

    if (isNone) {
      previewImage.hidden = true;
      previewImage.removeAttribute('src');
      previewImage.alt = '';
      stageEl.setAttribute('aria-label', 'Без 3D-модельки — только голос и интерфейс.');
      return;
    }

    const info = PREVIEW_INFO[choice] || PREVIEW_INFO.astra;
    previewImage.src = info.image;
    previewImage.alt = `${info.label}: выбранный образ Астры`;
    previewImage.hidden = false;
    previewBadge.textContent = info.label;
    stageEl.setAttribute('aria-label', `${info.label}: выбранный образ Астры.`);
  }

  function requestPreview(choice) {
    if (state.step !== 'model' || state.finishing) {
      updatePreviewUi('none');
      return;
    }
    updatePreviewUi(choice);
  }

  /* ══ выбор модельки ═════════════════════════════════════════════════ */
  function selectModel(choice) {
    if (!VALID_MODELS.includes(choice)) return;
    state.model = choice;
    for (const card of choices) {
      const active = card.dataset.onboardingModel === choice;
      card.classList.toggle('active', active);
      card.setAttribute('aria-checked', active ? 'true' : 'false');
      card.tabIndex = active ? 0 : -1;
    }
  }

  function pickModel(choice) {
    if (!VALID_MODELS.includes(choice)) return;
    if (state.model === choice) return;
    selectModel(choice);
    if (state.step === 'model') requestPreview(choice);
  }

  for (const card of choices) {
    card.addEventListener('click', () => pickModel(card.dataset.onboardingModel));
  }

  choicesWrap.addEventListener('keydown', (event) => {
    const keys = ['ArrowDown', 'ArrowRight', 'ArrowUp', 'ArrowLeft', 'Home', 'End'];
    if (!keys.includes(event.key)) return;
    event.preventDefault();
    event.stopPropagation();
    const current = choices.findIndex((c) => c.dataset.onboardingModel === state.model);
    let target = current < 0 ? 0 : current;
    if (event.key === 'Home') target = 0;
    else if (event.key === 'End') target = choices.length - 1;
    else if (event.key === 'ArrowDown' || event.key === 'ArrowRight') target = (target + 1) % choices.length;
    else target = (target - 1 + choices.length) % choices.length;
    const card = choices[target];
    if (!card) return;
    pickModel(card.dataset.onboardingModel);
    card.focus();
  });

  /* ══ шаг 1 → шаг 2 ══════════════════════════════════════════════════ */
  function enterModelStepNow(options = {}) {
    const soft = !!options.soft;
    state.step = 'model';
    if (!options.keepUrl) setStepRoute(2, 'replace');
    if (!options.keepBusy) state.busy = false;
    overlay.dataset.step = 'model';
    syncOverlayLabel();
    if (counterNow) counterNow.textContent = '02';
    clearNameError();
    selectModel(state.model);
    showPanel('model', { enterMs: soft ? 1080 : 0 });
    if (stage) stage.scrollTop = 0;
    requestPreview(state.model);
    setTimer('focusModel', () => {
      if (state.step === 'model' && !state.finishing) focusHeading('model');
    }, reduced ? 24 : (soft ? 1120 : 280));
  }

  function returnToNameStep() {
    if (state.busy || state.finishing || state.step !== 'model') return false;
    clearTimer('focusModel');
    setStepRoute(1, 'replace');
    state.step = 'name';
    overlay.dataset.step = 'name';
    syncOverlayLabel();
    if (intro) {
      intro.hidden = true;
      intro.classList.remove('is-writing', 'is-leaving');
    }
    if (counterNow) counterNow.textContent = '01';
    clearNameError();
    clearBirthdayError();
    nameInput.value = state.name || nameInput.value;
    if (birthInput) birthInput.value = state.birthday || birthInput.value;
    if (aboutInput) aboutInput.value = state.about || aboutInput.value;
    showPanel('name');
    if (stage) stage.scrollTop = 0;
    setTimer('focusName', () => {
      if (state.step === 'name' && !state.finishing) {
        nameInput.focus({ preventScroll: true });
        const end = nameInput.value.length;
        try { nameInput.setSelectionRange(end, end); } catch (e) { /* ignore */ }
      }
    }, reduced ? 20 : 260);
    return true;
  }

  function startNameToModelWarp() {
    state.busy = true;
    overlay.setAttribute('aria-busy', 'true');
    overlay.classList.add('is-warping');
    const namePanel = panels.find((p) => p.dataset.onboardingPanel === 'name');
    if (namePanel) {
      namePanel.classList.remove('is-visible');
      void namePanel.offsetWidth;
      namePanel.classList.add('is-leaving');
    }

    setTimer('nameSwitch', () => {
      if (state.finishing) return;
      enterModelStepNow({ soft: true, keepBusy: true });
    }, 380);
    setTimer('nameDone', () => {
      overlay.classList.remove('is-warping');
      overlay.removeAttribute('aria-busy');
      state.busy = false;
    }, 1540);
  }

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    if (state.busy || state.finishing) return;
    if (state.step !== 'name') return;
    if (!isValidName(nameInput.value)) {
      showNameError();
      return;
    }
    const rawBirthday = birthInput ? String(birthInput.value || '').trim() : '';
    const birthday = normalizeBirthday(rawBirthday);
    if (rawBirthday && (!birthday || isFutureBirthday(birthday))) {
      showBirthdayError();
      return;
    }
    const name = normalizeName(nameInput.value);
    const about = aboutInput ? normalizeAbout(aboutInput.value) : state.about;
    state.name = name;
    state.birthday = birthday;
    state.about = about;
    nameInput.value = name;
    if (birthInput) birthInput.value = birthday;
    if (aboutInput) aboutInput.value = about;
    clearNameError();
    clearBirthdayError();
    persistProfileFields();
    if (reduced) {
      enterModelStepNow();
    } else {
      startNameToModelWarp();
    }
  });

  nameInput.addEventListener('input', () => {
    touched.name = true;
    if (!nameError.hidden) clearNameError();
  });
  birthInput?.addEventListener('input', () => {
    touched.birthday = true;
    if (birthdayError && !birthdayError.hidden) clearBirthdayError();
  });
  birthInput?.addEventListener('change', () => {
    touched.birthday = true;
    if (birthdayError && !birthdayError.hidden) clearBirthdayError();
  });
  aboutInput?.addEventListener('input', () => {
    touched.about = true;
  });

  /* ══ завершение онбординга ══════════════════════════════════════════ */
  function revealApp() {
    for (const key of ['nameSwitch', 'nameDone', 'finishFade', 'finishReveal', 'focusModel',
      'introStart', 'introExit', 'introSwitch', 'introHide', 'focusIntro']) clearTimer(key);
    stopCosmos();
    overlay.hidden = true;
    if (intro) {
      intro.hidden = true;
      intro.classList.remove('is-writing', 'is-leaving');
    }
    overlay.classList.remove('is-warping', 'is-warping-final', 'is-leaving');
    overlay.removeAttribute('aria-busy');
    for (const panel of panels) panel.classList.remove('is-leaving');
    root.removeAttribute('data-onboarding');
    root.removeAttribute('data-onboarding-force');
    delete overlay.dataset.step;
    root.dataset.onboarding = 'done';
    setHomeRoute();
    document.body.classList.remove('onboarding-open');
    unlockApp();

    const greeting = document.getElementById('homeGreeting');
    if (greeting) {
      greeting.setAttribute('tabindex', '-1');
      greeting.focus({ preventScroll: true });
    }
    try {
      window.dispatchEvent(new CustomEvent('astra:onboarding-complete', {
        detail: { name: state.name, model: state.model },
      }));
    } catch (e) { /* ignore */ }
  }

  function finishOnboarding() {
    if (state.busy || state.finishing || state.step !== 'model') return;
    const choice = normalizeModel(state.model);
    state.busy = true;
    state.finishing = true;
    modelNext.disabled = true;
    if (modelBack) modelBack.disabled = true;
    clearTimer('focusModel');

    if (bridge && typeof bridge.applyModelChoice === 'function') {
      bridge.applyModelChoice(choice);
    }
    if (choice === 'none') {
      writeStored(ENABLED_KEY, '0');
    } else {
      writeStored(ENABLED_KEY, '1');
      writeStored(MODEL_KEY, choice);
    }
    if (state.name) writeStored(NAME_KEY, state.name);
    writeStored(BIRTHDAY_KEY, state.birthday || '');
    writeStored(ABOUT_KEY, state.about || '');
    writeStored(DONE_KEY, '1');
    persistProfileFields();

    if (reduced) {
      overlay.classList.add('is-leaving');
      setTimer('reveal', revealApp, 30);
      return;
    }

    // Финальный переход: карточка уплывает вниз-вправо, а затем оверлей
    // плавно растворяется в приложении.
    overlay.setAttribute('aria-busy', 'true');
    overlay.classList.add('is-warping', 'is-warping-final');
    const modelPanel = panels.find((p) => p.dataset.onboardingPanel === 'model');
    if (modelPanel) {
      modelPanel.classList.remove('is-visible');
      void modelPanel.offsetWidth;
      modelPanel.classList.add('is-leaving');
    }
    setTimer('finishFade', () => {
      overlay.classList.add('is-leaving');
    }, 380);
    setTimer('finishReveal', revealApp, 1500);
  }

  modelBack?.addEventListener('click', returnToNameStep);
  modelNext.addEventListener('click', finishOnboarding);
  intro?.addEventListener('click', leaveIntro);

  /* ══ клавиатура и фокус ═════════════════════════════════════════════ */
  overlay.addEventListener('keydown', (event) => {
    if (state.step === 'intro') {
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      event.preventDefault();
      leaveIntro();
      return;
    }
    if (event.key !== 'Tab') return;
    const focusable = Array.from(overlay.querySelectorAll(
      'button:not([disabled]):not([hidden]), input:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
    )).filter((el) => {
      if (el.closest('[hidden]')) return false;
      const rect = el.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0;
    });
    if (!focusable.length) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && (document.activeElement === first || document.activeElement === overlay)) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  });

  /* ══ запуск ═════════════════════════════════════════════════════════ */
  const shouldPlayIntro = initialStep === 1 && !reduced && !!intro;
  state.step = initialStep === 2 ? 'model' : 'name';
  overlay.dataset.step = state.step;
  overlay.hidden = false;
  overlay.tabIndex = -1;
  overlay.style.outline = 'none';
  root.dataset.onboarding = 'open';
  document.body.classList.add('onboarding-open');
  lockApp();
  syncOverlayLabel();
  clearNameError();
  clearBirthdayError();
  nameInput.value = state.name;
  if (birthInput) birthInput.value = state.birthday;
  if (aboutInput) aboutInput.value = state.about;
  startCosmos();
  loadServerProfile();

  if (state.step === 'model') {
    if (counterNow) counterNow.textContent = '02';
    selectModel(state.model);
    updatePreviewUi(state.model);
    showPanel('model');
    setTimer('focusModel', () => {
      if (state.step === 'model' && !state.finishing) focusHeading('model');
    }, reduced ? 24 : 260);
  } else if (shouldPlayIntro) {
    startIntro();
  } else {
    if (counterNow) counterNow.textContent = '01';
    showPanel('name');
    setTimer('focusName', () => {
      if (state.step === 'name' && !state.finishing) {
        nameInput.focus({ preventScroll: true });
        const end = nameInput.value.length;
        try { nameInput.setSelectionRange(end, end); } catch (e) { /* ignore */ }
      }
    }, reduced ? 20 : 320);
  }

  window.addEventListener('popstate', () => {
    if (overlay.hidden || state.finishing) return;
    const step = stepFromPath(location.pathname);
    if (step === 2 && state.step !== 'model') {
      clearTimer('focusName');
      overlay.classList.remove('is-warping');
      overlay.removeAttribute('aria-busy');
      state.busy = false;
      enterModelStepNow({ keepBusy: true, keepUrl: true });
    } else if (step === 1 && state.step !== 'name') {
      clearTimer('focusName');
      clearTimer('focusModel');
      clearTimer('nameSwitch');
      clearTimer('nameDone');
      clearTimer('introStart');
      clearTimer('introExit');
      clearTimer('introSwitch');
      clearTimer('introHide');
      clearTimer('focusIntro');
      if (intro) {
        intro.hidden = true;
        intro.classList.remove('is-writing', 'is-leaving');
      }
      overlay.classList.remove('is-warping');
      overlay.removeAttribute('aria-busy');
      state.busy = false;
      state.finishing = false;
      state.step = 'name';
      overlay.dataset.step = 'name';
      syncOverlayLabel();
      if (counterNow) counterNow.textContent = '01';
      nameInput.value = state.name || nameInput.value;
      if (birthInput) birthInput.value = state.birthday || birthInput.value;
      if (aboutInput) aboutInput.value = state.about || aboutInput.value;
      showPanel('name');
    }
  });

  window.__astraOnboarding = {
    get state() {
      return {
        step: state.step,
        name: state.name,
        birthday: state.birthday,
        about: state.about,
        model: state.model,
        busy: state.busy,
        finishing: state.finishing,
        previewStatus: state.step === 'model' ? (state.model === 'none' ? 'none' : 'ready') : 'idle',
        comets: 0,
        cosmosActive: cosmos.active,
        warping: false,
        warpKind: '',
      };
    },
    enterModelStep() {
      if (state.step === 'name') {
        if (!state.name) state.name = normalizeName(nameInput.value) || 'Гость';
        enterModelStepNow();
      }
    },
    pickModel,
    skipIntro: leaveIntro,
    goBack: returnToNameStep,
    finishOnboarding,
  };
})();
