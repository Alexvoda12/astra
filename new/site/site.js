(() => {
  'use strict';

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  /* ── Nav: scrolled look + active section ─────────────────── */
  const navShell = $('#nav');
  const navLinks = $$('.nav-links a');
  const sectionIds = ['features', 'ai', 'companion', 'commands', 'widgets', 'island', 'voice', 'settings', 'workshop', 'launch'];
  const sections = sectionIds.map((id) => document.getElementById(id)).filter(Boolean);

  let navTick = false;
  function updateNav() {
    navTick = false;
    if (navShell) navShell.classList.toggle('is-scrolled', window.scrollY > 24);

    let current = null;
    const line = window.scrollY + Math.min(240, window.innerHeight * 0.34);
    for (const section of sections) {
      const top = section.getBoundingClientRect().top + window.scrollY;
      if (top <= line) current = section.id;
    }
    for (const link of navLinks) {
      const active = Boolean(current) && link.getAttribute('href') === '#' + current;
      link.classList.toggle('is-active', active);
      if (active) link.setAttribute('aria-current', 'true');
      else link.removeAttribute('aria-current');
    }
  }
  function requestNavUpdate() {
    if (navTick) return;
    navTick = true;
    window.requestAnimationFrame(updateNav);
  }
  updateNav();
  window.addEventListener('scroll', requestNavUpdate, { passive: true });
  window.addEventListener('resize', requestNavUpdate, { passive: true });

  /* ── Mobile menu ─────────────────────────────────────────── */
  const burger = $('.nav-burger');
  if (burger) {
    const summary = $('summary', burger);
    $$('a', burger).forEach((link) => link.addEventListener('click', () => burger.removeAttribute('open')));
    document.addEventListener('click', (event) => {
      if (burger.open && !burger.contains(event.target)) burger.removeAttribute('open');
    });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && burger.open) {
        burger.removeAttribute('open');
        if (summary) summary.focus();
      }
    });
  }

  /* ── Scroll reveal ───────────────────────────────────────── */
  const revealEls = $$('.reveal');
  if (reduceMotion || !('IntersectionObserver' in window)) {
    revealEls.forEach((el) => el.classList.add('in'));
  } else {
    const observer = new IntersectionObserver((entries, obs) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        entry.target.classList.add('in');
        obs.unobserve(entry.target);
      });
    }, { rootMargin: '0px 0px -5% 0px', threshold: 0.06 });
    revealEls.forEach((el) => observer.observe(el));
  }

  /* ── AI tabs in the bento card ───────────────────────────── */
  const aiTabs = $$('[data-ai-tab]');
  const aiPanels = $$('[data-ai-panel]');
  function activateAi(name, focus) {
    aiTabs.forEach((tab) => {
      const on = tab.dataset.aiTab === name;
      tab.classList.toggle('is-active', on);
      tab.setAttribute('aria-selected', String(on));
      tab.tabIndex = on ? 0 : -1;
      if (on && focus) tab.focus();
    });
    aiPanels.forEach((panel) => {
      const on = panel.dataset.aiPanel === name;
      panel.classList.toggle('is-active', on);
      panel.hidden = !on;
    });
  }
  aiTabs.forEach((tab, index) => {
    const name = tab.dataset.aiTab;
    const panel = aiPanels.find((item) => item.dataset.aiPanel === name);
    tab.id = 'ai-tab-' + name;
    tab.setAttribute('aria-controls', 'ai-panel-' + name);
    tab.tabIndex = tab.classList.contains('is-active') ? 0 : -1;
    if (panel) {
      panel.id = 'ai-panel-' + name;
      panel.setAttribute('aria-labelledby', tab.id);
    }
    tab.addEventListener('click', () => activateAi(name, false));
    tab.addEventListener('keydown', (event) => {
      const keys = ['ArrowDown', 'ArrowUp', 'ArrowLeft', 'ArrowRight', 'Home', 'End'];
      if (!keys.includes(event.key)) return;
      event.preventDefault();
      let next = index;
      if (event.key === 'ArrowDown' || event.key === 'ArrowRight') next = (index + 1) % aiTabs.length;
      else if (event.key === 'ArrowUp' || event.key === 'ArrowLeft') next = (index - 1 + aiTabs.length) % aiTabs.length;
      else if (event.key === 'Home') next = 0;
      else next = aiTabs.length - 1;
      activateAi(aiTabs[next].dataset.aiTab, true);
    });
  });

  /* ── Island: interactive demo (modes, edges, queue) ──────── */
  const islandDemo = $('[data-island-demo]');
  if (islandDemo) {
    const ISLAND_ALERTS = [
      { kind: 'timer', title: 'Таймер сработал', sub: 'Время вышло' },
      { kind: 'alarm', title: 'Будильник сработал', sub: 'Пора вставать' },
    ];
    const ISLAND_EDGE_NAMES = { top: 'сверху', bottom: 'снизу', left: 'слева', right: 'справа' };
    const modeTabs = $$('[data-island-mode]', islandDemo);
    const edgeButtons = $$('[data-island-edge]', islandDemo);
    const timeEl = $('.island-time', islandDemo);
    const hintEl = $('[data-island-hint]', islandDemo);
    const alertTitle = $('[data-island-alert-title]', islandDemo);
    const alertSub = $('[data-island-alert-sub]', islandDemo);
    const queueEl = $('[data-island-queue]', islandDemo);
    const alertFace = $('.island-face-alert', islandDemo);
    const closeBtn = $('.island-close', islandDemo);
    const dateToggle = $('[data-island-opt="date"]', islandDemo);
    const secondsToggle = $('[data-island-opt="seconds"]', islandDemo);
    let islandQueue = ISLAND_ALERTS.slice();

    function renderIslandClock() {
      if (timeEl) timeEl.textContent = secondsToggle && secondsToggle.checked ? '12:34:56' : '12:34';
      islandDemo.dataset.showDate = dateToggle && dateToggle.checked ? 'true' : 'false';
    }

    function renderIslandAlert(animate) {
      const current = islandQueue[0];
      if (!current) return;
      islandDemo.dataset.alertKind = current.kind;
      if (alertTitle) alertTitle.textContent = current.title;
      if (alertSub) alertSub.textContent = current.sub;
      if (queueEl) {
        queueEl.textContent = String(islandQueue.length);
        queueEl.hidden = islandQueue.length < 2;
      }
      if (animate && alertFace) {
        alertFace.classList.remove('is-swapping');
        void alertFace.offsetWidth;
        alertFace.classList.add('is-swapping');
      }
    }

    function setIslandMode(next) {
      if (next === 'alert') {
        islandQueue = ISLAND_ALERTS.slice();
        renderIslandAlert(false);
        if (alertFace) alertFace.classList.remove('is-swapping');
      }
      islandDemo.dataset.mode = next;
      modeTabs.forEach((tab) => {
        const active = tab.dataset.islandMode === next;
        tab.classList.toggle('is-active', active);
        tab.setAttribute('aria-selected', String(active));
        tab.tabIndex = active ? 0 : -1;
      });
      $$('.island-face', islandDemo).forEach((face) => {
        face.setAttribute('aria-hidden', face.classList.contains('island-face-' + next) ? 'false' : 'true');
      });
    }

    function setIslandEdge(next) {
      islandDemo.dataset.edge = next;
      edgeButtons.forEach((btn) => {
        const active = btn.dataset.islandEdge === next;
        btn.classList.toggle('is-active', active);
        btn.setAttribute('aria-pressed', String(active));
      });
      if (hintEl) hintEl.textContent = ISLAND_EDGE_NAMES[next] + ' · 8 px';
    }

    modeTabs.forEach((tab, index) => {
      tab.addEventListener('click', () => setIslandMode(tab.dataset.islandMode));
      tab.addEventListener('keydown', (event) => {
        const keys = ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'];
        if (!keys.includes(event.key)) return;
        event.preventDefault();
        let next = index;
        if (event.key === 'ArrowRight' || event.key === 'ArrowDown') next = (index + 1) % modeTabs.length;
        else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') next = (index - 1 + modeTabs.length) % modeTabs.length;
        else if (event.key === 'Home') next = 0;
        else next = modeTabs.length - 1;
        setIslandMode(modeTabs[next].dataset.islandMode);
        modeTabs[next].focus();
      });
    });
    edgeButtons.forEach((btn) => btn.addEventListener('click', () => setIslandEdge(btn.dataset.islandEdge)));
    if (closeBtn) {
      closeBtn.addEventListener('click', () => {
        if (islandQueue.length > 1) {
          islandQueue.shift();
          renderIslandAlert(true);
        } else {
          islandQueue = ISLAND_ALERTS.slice();
          setIslandMode('idle');
          const idleTab = modeTabs.find((tab) => tab.dataset.islandMode === 'idle');
          if (idleTab) idleTab.focus();
        }
      });
    }
    if (dateToggle) dateToggle.addEventListener('change', renderIslandClock);
    if (secondsToggle) secondsToggle.addEventListener('change', renderIslandClock);

    renderIslandClock();
    renderIslandAlert(false);
    setIslandMode('idle');
    setIslandEdge('top');
  }

  /* ── Companion outfits (card + main section) ─────────────── */
  const OUTFITS = [
    {
      src: 'assets/companion-1.webp?v=6',
      caption: 'кардиган · белые кроссовки',
      short: 'кардиган',
      alt: '3D-компаньон Астра в образе 1: укороченный кардиган и белые кроссовки',
    },
    {
      src: 'assets/companion-2.webp?v=7',
      caption: 'оверсайз-худи · тёмные кеды',
      short: 'худи',
      alt: '3D-компаньон Астра в образе 2: оверсайз-худи и тёмные кеды',
    },
    {
      src: 'assets/companion-3.webp?v=6',
      caption: 'белая футболка · тёмные шорты',
      short: 'футболка',
      alt: '3D-компаньон Астра в образе 3: белая футболка, тёмные шорты и кроссовки',
    },
    {
      src: 'assets/companion-4.webp?v=10',
      caption: 'светлое худи · светлые брюки',
      short: 'худи',
      alt: '3D-компаньон Астра в образе 4: светлое оверсайз-худи и светлые брюки',
    },
    {
      src: 'assets/companion-5.webp?v=7',
      caption: 'вязаная кофта · тёмная юбка',
      short: 'кофта',
      alt: '3D-компаньон Астра в образе 5: белая вязаная кофта и тёмная плиссированная юбка',
    },
  ];
  OUTFITS.forEach((outfit) => { const img = new Image(); img.src = outfit.src; });

  const outfitButtons = $$('[data-char], [data-look]');
  const outfitImgs = [$('#charImg'), $('#lookModel')].filter(Boolean);
  const outfitCaptions = [$('#charCaption'), $('#lookCaption')].filter(Boolean);
  let outfitIndex = 1;
  let outfitTimer = 0;

  function applyOutfit(next, animate) {
    if (next === outfitIndex || !OUTFITS[next]) return;
    outfitIndex = next;
    const data = OUTFITS[next];
    outfitButtons.forEach((btn) => {
      const value = Number(btn.dataset.char ?? btn.dataset.look);
      const on = value === next;
      btn.classList.toggle('is-active', on);
      btn.setAttribute('aria-pressed', String(on));
    });

    const swap = () => {
      outfitImgs.forEach((img) => {
        img.src = data.src;
        img.alt = data.alt;
        img.classList.remove('is-switching');
      });
      outfitCaptions.forEach((caption) => { caption.textContent = data.caption; });
    };

    window.clearTimeout(outfitTimer);
    if (animate && !reduceMotion) {
      outfitImgs.forEach((img) => img.classList.add('is-switching'));
      outfitTimer = window.setTimeout(swap, 150);
    } else {
      swap();
    }
  }
  outfitButtons.forEach((btn) => {
    btn.addEventListener('click', () => applyOutfit(Number(btn.dataset.char ?? btn.dataset.look), true));
  });

  /* ── Copy command buttons ────────────────────────────────── */
  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (error) { /* fall through to legacy path */ }
    try {
      const area = document.createElement('textarea');
      area.value = text;
      area.setAttribute('readonly', '');
      area.style.position = 'fixed';
      area.style.top = '-1000px';
      area.style.opacity = '0';
      document.body.appendChild(area);
      area.select();
      const ok = document.execCommand('copy');
      area.remove();
      return ok;
    } catch (error) {
      return false;
    }
  }

  $$('.copy-btn[data-copy]').forEach((button) => {
    const label = $('span', button);
    const original = label ? label.textContent : '';
    let resetTimer = 0;
    button.addEventListener('click', async () => {
      const ok = await copyText(button.dataset.copy || '');
      if (!label) return;
      label.textContent = ok ? 'Скопировано' : 'Выдели вручную';
      button.classList.toggle('is-copied', ok);
      window.clearTimeout(resetTimer);
      resetTimer = window.setTimeout(() => {
        label.textContent = original;
        button.classList.remove('is-copied');
      }, 1700);
    });
  });
  /* ════════════════════════════════════════════════════════════
     Interactive simplified UI examples
     ════════════════════════════════════════════════════════════ */

  const escHtml = (value) => String(value).replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[ch]));

  function pluralRu(count, one, few, many) {
    const n = Math.abs(count) % 100;
    const n1 = n % 10;
    if (n > 10 && n < 20) return `${count} ${many}`;
    if (n1 > 1 && n1 < 5) return `${count} ${few}`;
    if (n1 === 1) return `${count} ${one}`;
    return `${count} ${many}`;
  }

  function shortText(value, max = 48) {
    const text = String(value).replace(/\s+/g, ' ').trim();
    return text.length > max ? text.slice(0, Math.max(1, max - 1)).trimEnd() + '…' : text;
  }

  /* Bottom toast notifications are intentionally disabled. */
  function showToast() {}

  /* Tap reaction for bubbles / chips that are not buttons */
  document.addEventListener('click', (event) => {
    const target = event.target instanceof Element ? event.target.closest('[data-demo-tap]') : null;
    if (!target) return;
    target.classList.remove('is-tapped');
    void target.offsetWidth;
    target.classList.add('is-tapped');
    window.setTimeout(() => target.classList.remove('is-tapped'), 360);
    const note = target.dataset.demoNote || target.textContent.replace(/\s+/g, ' ').trim();
    showToast(note);
  });

  /* ── Shared demo facts: memory, persona, provider, answers ─ */
  const MEMORY_KIND_LABELS = { fact: 'факт', preference: 'предпочтение', skill: 'умение', summary: 'сводка' };
  const MEMORY_KIND_GEN = { fact: 'фактов', preference: 'предпочтений', skill: 'умений', summary: 'сводок' };
  const MEMORY_KIND_NOM = { fact: 'факты', preference: 'предпочтения', skill: 'умения', summary: 'сводки' };
  const memoryStore = [
    { id: 1, kind: 'preference', text: 'Отвечать кратко, по делу и спокойным тоном.' },
    { id: 2, kind: 'skill', text: 'Пользователь работает с Python и любит тёмные темы.' },
  ];
  let memoryNextId = 3;
  let memoryFilter = null;

  function renderMemory() {
    const lists = $$('[data-memory-list]');
    lists.forEach((list) => {
      const rows = memoryStore.filter((item) => !memoryFilter || item.kind === memoryFilter);
      if (!rows.length) {
        const label = memoryFilter ? MEMORY_KIND_NOM[memoryFilter] : 'памяти';
        list.innerHTML = `<p class="memory-empty">Пока нет записей в категории «${escHtml(label)}». Добавь первую строку ниже — она появится сразу.</p>`;
        return;
      }
      list.innerHTML = rows.map((item) => `
        <div class="memory-row" data-kind="${item.kind}" data-memory-id="${item.id}">
          <span class="memory-tag">${MEMORY_KIND_LABELS[item.kind]}</span>
          <p>${escHtml(item.text)}</p>
          <button class="memory-del" type="button" data-memory-del="${item.id}" aria-label="Удалить воспоминание: ${escHtml(item.text)}" title="Удалить">×</button>
        </div>`).join('');
    });
    $$('[data-memory-filter]').forEach((btn) => {
      const on = btn.dataset.memoryFilter === memoryFilter;
      btn.classList.toggle('is-active', on);
      btn.setAttribute('aria-pressed', String(on));
    });
    const countLabel = memoryStore.length ? pluralRu(memoryStore.length, 'запись', 'записи', 'записей') : 'пока пусто';
    $$('[data-ai-memory-count]').forEach((el) => { el.textContent = countLabel; });
  }

  document.addEventListener('click', (event) => {
    if (!(event.target instanceof Element)) return;
    const filterBtn = event.target.closest('[data-memory-filter]');
    if (filterBtn) {
      const kind = filterBtn.dataset.memoryFilter;
      memoryFilter = memoryFilter === kind ? null : kind;
      renderMemory();
      if (!memoryFilter) {
        showToast('Фильтр памяти снят — показаны все записи.');
      } else {
        const count = memoryStore.filter((item) => item.kind === memoryFilter).length;
        if (!count) {
          showToast(`В категории «${MEMORY_KIND_NOM[memoryFilter]}» пока пусто — добавь запись, и она появится здесь.`);
        } else {
          showToast(`Фильтр памяти: ${MEMORY_KIND_NOM[memoryFilter]} · ${pluralRu(count, 'запись', 'записи', 'записей')}.`);
        }
      }
      return;
    }
    const delBtn = event.target.closest('[data-memory-del]');
    if (delBtn) {
      const id = Number(delBtn.dataset.memoryDel);
      const index = memoryStore.findIndex((item) => item.id === id);
      if (index >= 0) {
        const [removed] = memoryStore.splice(index, 1);
        renderMemory();
        showToast(`Воспоминание удалено: «${shortText(removed.text, 46)}».`);
      }
    }
  });

  $$('[data-memory-form]').forEach((form) => {
    const input = $('input', form);
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      if (!input) return;
      const text = input.value.trim();
      if (!text) {
        input.focus();
        showToast('Напиши, что запомнить, — например, «люблю короткие ответы».');
        return;
      }
      const kind = memoryFilter || 'fact';
      memoryStore.push({ id: memoryNextId++, kind, text });
      input.value = '';
      renderMemory();
      showToast(`Запомнено (${MEMORY_KIND_LABELS[kind]}): «${shortText(text, 48)}».`);
    });
  });
  renderMemory();

  /* Personalities */
  const PERSONA_INFO = {
    neutral: { title: 'Нейтральный', note: 'Активная личность: «Нейтральный» — просто по делу.' },
    butler: { title: 'Дворецкий', note: 'Активная личность: «Дворецкий» — «сэр» и лаконичные ответы по делу.' },
    mentor: { title: 'Наставник', note: 'Активная личность: «Наставник» — объясняет по шагам и проверяет понимание.' },
  };
  let activePersona = 'neutral';
  let customPersona = 'Отвечай спокойно, коротко и по делу. Называй меня Саша.';

  function updatePersonaUI() {
    $$('[data-ai-persona]').forEach((btn) => {
      const on = btn.dataset.aiPersona === activePersona;
      btn.classList.toggle('is-active', on);
      btn.setAttribute('aria-pressed', String(on));
      const state = $('[data-persona-state]', btn);
      if (state) state.textContent = on ? 'активен' : 'Применить';
    });
    $$('[data-ai-persona-note]').forEach((note) => {
      if (activePersona === 'custom') {
        note.textContent = `Активная личность: своя — «${shortText(customPersona, 74)}».`;
      } else if (PERSONA_INFO[activePersona]) {
        note.textContent = PERSONA_INFO[activePersona].note;
      }
    });
  }

  document.addEventListener('click', (event) => {
    if (!(event.target instanceof Element)) return;
    const btn = event.target.closest('[data-ai-persona]');
    if (!btn) return;
    const name = btn.dataset.aiPersona;
    if (!PERSONA_INFO[name]) return;
    activePersona = name;
    updatePersonaUI();
    showToast(`Личность: «${PERSONA_INFO[name].title}». Применяется и в чате, и в проверке ответа.`);
  });

  const aiLab = $('[data-ai-lab]');
  if (aiLab) {
    const labTabs = $$('[data-ai-lab-tab]', aiLab);
    const labPanels = $$('[data-ai-lab-panel]', aiLab);
    function activateLabTab(name, focus) {
      labTabs.forEach((tab) => {
        const on = tab.dataset.aiLabTab === name;
        tab.classList.toggle('is-active', on);
        tab.setAttribute('aria-selected', String(on));
        tab.tabIndex = on ? 0 : -1;
        if (on && focus) tab.focus();
      });
      labPanels.forEach((panel) => { panel.hidden = panel.dataset.aiLabPanel !== name; });
    }
    labTabs.forEach((tab) => {
      tab.addEventListener('click', () => {
        activateLabTab(tab.dataset.aiLabTab, false);
        showToast(tab.dataset.aiLabTab === 'custom'
          ? 'Своя личность: опиши характер и нажми «Сохранить личность».'
          : 'Шаблоны личностей: выбери готовый или перейди на вкладку «Своя личность».');
      });
    });
    const customArea = $('[data-ai-custom]', aiLab);
    if (customArea) {
      customArea.value = customPersona;
      customArea.addEventListener('input', () => {
        const saveBtn = $('[data-ai-custom-save]', aiLab);
        if (saveBtn) saveBtn.textContent = 'Сохранить личность';
      });
    }
    const customSave = $('[data-ai-custom-save]', aiLab);
    if (customSave && customArea) {
      customSave.addEventListener('click', () => {
        const text = customArea.value.trim();
        if (!text) {
          customArea.focus();
          showToast('Опиши характер хотя бы одной фразой — например, «отвечай с юмором».');
          return;
        }
        customPersona = text;
        activePersona = 'custom';
        updatePersonaUI();
        showToast(`Своя личность сохранена в демо: «${shortText(text, 52)}». Теперь она отвечает в проверке.`);
      });
    }

    /* Provider + key + model + history + save + test */
    const PROVIDERS = {
      'Ollama': { local: true, model: 'llama3.2:3b' },
      'LM Studio': { local: true, model: 'qwen2.5:7b' },
      'Ollama Cloud': { local: false, model: 'qwen2.5:7b' },
      'Groq API': { local: false, model: 'llama-3.3-70b-versatile' },
      'OpenRouter': { local: false, model: 'openai/gpt-4o-mini' },
    };
    const aiState = $('[data-ai-state]');
    const providerSelect = $('[data-ai-provider]', aiLab);
    const keyInput = $('[data-ai-key]', aiLab);
    const keyHint = $('[data-ai-key-hint]', aiLab);
    const keyToggle = $('[data-ai-key-toggle]', aiLab);
    const modelInput = $('[data-ai-model]', aiLab);
    const historyInput = $('[data-ai-history]', aiLab);
    const memoryToggle = $('[data-ai-check="memory"]', aiLab);
    const toolsToggle = $('[data-ai-check="tools"]', aiLab);
    const saveBtn = $('[data-ai-save]', aiLab);
    const testBtn = $('[data-ai-test]', aiLab);
    const testForm = $('[data-ai-test-form]', aiLab);
    const testInput = testForm ? $('input', testForm) : null;
    const replyEl = $('[data-ai-reply]', aiLab);
    let activeProvider = 'OpenRouter';
    let cloudKeyCache = 'demo-openrouter-key';
    let replyTimer = 0;

    function markAiDirty() {
      if (aiState) {
        aiState.textContent = 'есть изменения · нажми «Сохранить»';
        aiState.classList.remove('is-ok');
      }
    }
    function aiModelValue() {
      return modelInput ? (modelInput.value.trim() || 'модель не указана') : 'модель не указана';
    }
    function applyProvider(name, opts = {}) {
      if (!PROVIDERS[name]) return;
      const prev = PROVIDERS[activeProvider];
      if (prev && !prev.local && keyInput && !keyInput.disabled) cloudKeyCache = keyInput.value;
      activeProvider = name;
      const info = PROVIDERS[name];
      if (providerSelect) providerSelect.value = name;
      $$('[data-provider]').forEach((btn) => {
        btn.setAttribute('aria-pressed', String(btn.dataset.provider === name));
        btn.classList.toggle('is-active', btn.dataset.provider === name);
      });
      if (keyInput) {
        keyInput.disabled = info.local;
        keyInput.value = info.local ? '' : cloudKeyCache;
        keyInput.placeholder = info.local ? 'локально — ключ не нужен' : 'вставь API-ключ';
        if (info.local) {
          keyInput.type = 'password';
          if (keyToggle) keyToggle.textContent = 'показать';
        }
      }
      if (keyHint) keyHint.textContent = info.local ? 'не нужен локально' : 'нужен для облака';
      if (opts.syncModel !== false && modelInput) modelInput.value = info.model;
      if (aiState) {
        aiState.textContent = opts.initial ? `${name} · ${info.local ? 'локально' : 'по ключу'}` : 'провайдер выбран · нажми «Сохранить»';
        aiState.classList.remove('is-ok');
      }
      if (opts.toast) {
        showToast(`Провайдер: ${name} · ${info.local ? 'локально, ключ не нужен' : 'облако, по ключу'}${opts.syncModel !== false ? ` · модель ${info.model}` : ''}.`);
      }
    }

    function demoAnswerFor(inputText) {
      const raw = String(inputText).trim();
      const q = raw.toLowerCase();
      let answer;
      if (/погод|дожд|солнц|температур/.test(q)) {
        answer = 'В Москве +18°, ясно. Вечером прохладнее — возьми куртку.';
      } else if (/таймер|будильник|25 минут|минут/.test(q)) {
        answer = 'Таймер на 25 минут запущен. В приложении он свернётся в островок и напомнит, когда время выйдет.';
      } else if (/помн|памят|помнишь|запомн/.test(q)) {
        answer = memoryStore.length
          ? `Я помню: ${memoryStore.map((item) => item.text).join(' ')}`
          : 'Память пока пуста — добавь первую запись в блоке «Память», и я её запомню.';
      } else if (/умеешь|можешь|что ты|help|помощь/.test(q)) {
        answer = 'Я умею отвечать в чате, помнить важное, говорить голосом, запускать команды и показывать виджеты. В демо ответы идут по сценарию, а в приложении — через выбранного провайдера.';
      } else if (/привет|здравств|хай|добрый/.test(q)) {
        answer = 'Привет! Я Астра. Спроси о погоде, таймере или памяти — или нажми кнопки в примере.';
      } else if (/голос|скажи|озвуч/.test(q)) {
        answer = 'Голос выбирается в разделе «Голос»: у silero 35 голосов, есть скорость речи, живость тона и фирменное «секунду, сэр».';
      } else if (/настро|тема|островок/.test(q)) {
        answer = 'В «Настройках» можно свернуть лишние группы, выбрать режим распознавания речи, скрыть островок и переключить тему.';
      } else {
        answer = 'Поняла, сделаю.';
      }
      if (activePersona === 'butler') {
        answer = `Сэр, ${answer.charAt(0).toLowerCase()}${answer.slice(1)}`;
      } else if (activePersona === 'mentor') {
        answer = `${answer} Давай разберём по шагам: проверь, что тебе это понятно, и задай следующий вопрос.`;
      } else if (activePersona === 'custom') {
        answer = `Своя личность. ${answer} (характер: «${shortText(customPersona, 58)}»).`;
      }
      return answer;
    }

    function setAiReply(text, typing = false) {
      if (!replyEl) return;
      replyEl.textContent = text;
      replyEl.classList.toggle('is-typing', typing);
    }

    function runAiTest(question, opts = {}) {
      const q = String(question || '').trim();
      if (!q) {
        if (testInput) testInput.focus();
        showToast('Напиши вопрос для проверки — например, «Что ты помнишь?».');
        return;
      }
      window.clearTimeout(replyTimer);
      if (aiState) {
        aiState.textContent = 'проверка ответа…';
        aiState.classList.remove('is-ok');
      }
      setAiReply(`Проверяю через ${activeProvider} · ${aiModelValue()}…`, true);
      if (testBtn) testBtn.disabled = true;
      replyTimer = window.setTimeout(() => {
        const answer = demoAnswerFor(q);
        setAiReply(`[${activeProvider} · ${aiModelValue()}] ${answer}`, false);
        if (aiState) {
          aiState.textContent = 'ответ получен · демо';
          aiState.classList.add('is-ok');
        }
        if (testBtn) testBtn.disabled = false;
        if (opts.toast !== false) showToast(`Демо-ответ готов: спросили «${shortText(q, 42)}».`);
        if (replyEl && opts.reveal !== false) {
          try { replyEl.scrollIntoView({ block: 'nearest', behavior: reduceMotion ? 'auto' : 'smooth' }); } catch (error) { /* ignore */ }
        }
      }, reduceMotion ? 140 : 560);
    }
    window.__astraDemoAnswer = demoAnswerFor;

    if (providerSelect) {
      providerSelect.addEventListener('change', () => applyProvider(providerSelect.value, { toast: true }));
    }
    document.addEventListener('click', (event) => {
      if (!(event.target instanceof Element)) return;
      const chip = event.target.closest('[data-provider]');
      if (!chip) return;
      if (chip.dataset.provider === activeProvider) {
        showToast(`Провайдер уже выбран: ${activeProvider}.`);
        return;
      }
      applyProvider(chip.dataset.provider, { toast: true });
    });
    if (keyInput) {
      keyInput.addEventListener('input', () => {
        if (!keyInput.disabled) cloudKeyCache = keyInput.value;
        markAiDirty();
      });
    }
    if (keyToggle && keyInput) {
      keyToggle.addEventListener('click', () => {
        if (keyInput.disabled) {
          showToast('Локальному провайдеру ключ не нужен — он работает на твоём компьютере.');
          return;
        }
        const show = keyInput.type === 'password';
        keyInput.type = show ? 'text' : 'password';
        keyToggle.textContent = show ? 'скрыть' : 'показать';
        showToast(show ? 'Ключ показан. В демо он никуда не отправляется.' : 'Ключ скрыт.');
      });
    }
    if (modelInput) {
      modelInput.addEventListener('input', markAiDirty);
      modelInput.addEventListener('change', () => {
        if (aiState && aiState.textContent !== 'проверка ответа…') {
          aiState.textContent = `${activeProvider} · ${aiModelValue()}`;
          aiState.classList.remove('is-ok');
        }
      });
    }
    if (historyInput) {
      historyInput.addEventListener('change', () => {
        let value = Number.parseInt(historyInput.value, 10);
        if (!Number.isFinite(value)) value = 30;
        value = Math.max(2, Math.min(60, value));
        historyInput.value = String(value);
        markAiDirty();
        showToast(`Реплик в истории: ${value}. В демо значение сохранено до нажатия «Сохранить».`);
      });
    }
    if (memoryToggle) {
      memoryToggle.addEventListener('change', () => {
        markAiDirty();
        showToast(memoryToggle.checked ? 'Память ИИ включена: важное будет учитываться в ответах.' : 'Память ИИ выключена: Астра не будет использовать сохранённое.');
      });
    }
    if (toolsToggle) {
      toolsToggle.addEventListener('change', () => {
        markAiDirty();
        showToast(toolsToggle.checked ? 'Инструменты включены: команды и действия доступны.' : 'Инструменты выключены: останется только текстовый ответ.');
      });
    }
    if (saveBtn) {
      saveBtn.addEventListener('click', () => {
        const info = PROVIDERS[activeProvider];
        if (!info.local && keyInput && !keyInput.value.trim()) {
          keyInput.focus();
          showToast('Для облачного провайдера нужен API Key — впиши любой демо-ключ.');
          return;
        }
        const history = historyInput ? historyInput.value : '30';
        if (aiState) {
          aiState.textContent = 'сохранено · демо';
          aiState.classList.add('is-ok');
        }
        showToast(`Сохранено в демо: ${activeProvider} · ${aiModelValue()} · история ${history}${memoryToggle && !memoryToggle.checked ? ' · без памяти' : ''}${toolsToggle && !toolsToggle.checked ? ' · без инструментов' : ''}.`);
      });
    }
    if (testForm) {
      testForm.addEventListener('submit', (event) => {
        event.preventDefault();
        const q = testInput ? testInput.value.trim() : '';
        if (!q) {
          if (testInput) testInput.focus();
          showToast('Напиши вопрос для проверки — например, «Что ты помнишь?».');
          return;
        }
        runAiTest(q, { toast: true });
      });
    }
    if (testBtn && (!testForm || !testForm.contains(testBtn))) {
      testBtn.addEventListener('click', () => {
        const q = testInput && testInput.value.trim() ? testInput.value.trim() : 'Что ты умеешь?';
        if (testInput && !testInput.value.trim()) testInput.value = q;
        runAiTest(q, { toast: true });
      });
    }

    applyProvider('OpenRouter', { initial: true, syncModel: false });
    updatePersonaUI();
  }

  /* ── Hero interactive app screen ────────────────────────── */
  const homeDemo = $('[data-home-demo]');
  if (homeDemo) {
    const DEMO_CITIES = [
      { city: 'Москва', temp: '+18°', sky: 'ясно' },
      { city: 'Санкт-Петербург', temp: '+14°', sky: 'облачно' },
      { city: 'Сочи', temp: '+24°', sky: 'солнечно' },
    ];
    const homeChat = $('[data-home-chat]', homeDemo);
    const homeForm = $('[data-home-form]', homeDemo);
    const homeInput = homeForm ? $('input', homeForm) : null;
    const homeMic = $('[data-home-mic]', homeDemo);
    const homeGreeting = $('[data-home-greeting]', homeDemo);
    const homeWeatherBtn = $('[data-home-weather]', homeDemo);
    const homeMusicBtn = $('[data-home-music]', homeDemo);
    const homeSysBtn = $('[data-home-sys]', homeDemo);
    const homeCurBtn = $('[data-home-cur]', homeDemo);
    const homeTasks = $$('[data-home-task]', homeDemo);
    const HOME_LOADS = [
      { cpu: 41, ram: 68, gpu: 32 },
      { cpu: 18, ram: 55, gpu: 22 },
      { cpu: 63, ram: 81, gpu: 47 },
    ];
    const HOME_CUR = [
      { pair: 'USD/RUB', rate: '74,95 ₽', delta: '↓ 0,48%', change: 'снижение 0,48%' },
      { pair: 'EUR/RUB', rate: '82,40 ₽', delta: '↑ 0,21%', change: 'рост 0,21%' },
      { pair: 'CNY/RUB', rate: '10,35 ₽', delta: '↓ 0,07%', change: 'снижение 0,07%' },
    ];
    let homeCity = 0;
    let homeMusicOn = false;
    let homeLoad = 0;
    let homeCur = 0;
    let homeMicTimer = 0;

    function homeReplyFor(text) {
      const q = text.toLowerCase();
      if (/погод|дожд|солнц/.test(q)) return 'В Москве +18°, ясно. Вечером прохладнее — возьми куртку.';
      if (/таймер|25 минут|минут/.test(q)) return 'Таймер на 25 минут запущен. В приложении он свернётся в островок.';
      if (/умеешь|можешь|что ты/.test(q)) return 'Я умею отвечать в чате, помнить важное, говорить голосом, запускать команды и показывать виджеты.';
      if (/привет|здравств/.test(q)) return 'Привет! Я Астра. Спроси о погоде, таймере или памяти.';
      return 'Поняла, сделаю.';
    }
    function homeAppend(role, text) {
      if (!homeChat) return;
      const bubble = document.createElement('div');
      bubble.className = 'bubble ' + role;
      bubble.dataset.demoTap = '';
      if (role === 'bot') {
        bubble.dataset.demoNote = `Ответ Астры в примере: «${shortText(text, 80)}»`;
        bubble.innerHTML = `<span class="bot-ava"><svg class="ic"><use href="#i-spark"></use></svg></span><div><b>Астра</b><p>${escHtml(text)}</p></div>`;
      } else {
        bubble.dataset.demoNote = `Твоё сообщение в примере: «${shortText(text, 80)}»`;
        bubble.textContent = text;
      }
      homeChat.appendChild(bubble);
      while (homeChat.children.length > 12) homeChat.removeChild(homeChat.firstElementChild);
      homeChat.scrollTop = homeChat.scrollHeight;
    }
    function homeSend(text) {
      const clean = String(text || '').trim();
      if (!clean) return false;
      homeAppend('user', clean);
      if (homeInput) {
        homeInput.value = '';
        homeInput.focus();
      }
      const reply = homeReplyFor(clean);
      window.setTimeout(() => {
        homeAppend('bot', reply);
        if (homeChat) homeChat.scrollTop = homeChat.scrollHeight;
        showToast('Астра ответила в примере. Так же отвечает и в приложении.');
      }, reduceMotion ? 60 : 460);
      return true;
    }
    if (homeForm && homeInput) {
      homeForm.addEventListener('submit', (event) => {
        event.preventDefault();
        if (!homeSend(homeInput.value)) {
          homeInput.focus();
          showToast('Напиши сообщение — Астра ответит в примере.');
        }
      });
    }
    if (homeMic && homeInput) {
      homeMic.addEventListener('click', () => {
        if (homeMic.classList.contains('is-listening')) return;
        homeMic.classList.add('is-listening');
        homeMic.setAttribute('aria-pressed', 'true');
        homeForm.classList.add('is-listening');
        showToast('Голосовой ввод — демо: слушаю фразу…', 1600);
        window.clearTimeout(homeMicTimer);
        homeMicTimer = window.setTimeout(() => {
          homeMic.classList.remove('is-listening');
          homeMic.removeAttribute('aria-pressed');
          homeForm.classList.remove('is-listening');
          homeInput.value = 'Какая сегодня погода?';
          homeInput.focus();
          showToast('Распознано в демо: «Какая сегодня погода?». Нажми отправку или Enter.');
        }, reduceMotion ? 200 : 1100);
      });
    }
    $$('[data-home-prompt]', homeDemo).forEach((btn) => {
      btn.addEventListener('click', () => {
        if (!homeInput) return;
        homeInput.value = btn.dataset.homePrompt || btn.textContent.trim();
        homeInput.focus();
        showToast(`Подсказка вставлена в поле: «${homeInput.value}». Нажми отправку или Enter.`);
      });
    });
    const adViews = $$('[data-ad-view]', homeDemo);
    const homeNavButtons = $$('[data-home-nav]', homeDemo);
    const adNavToView = { '#top': 'home', '#commands': 'commands', '#ai': 'ai', '#voice': 'voice', '#settings': 'settings' };

    function activateAdView(viewName) {
      const target = adViews.some((view) => view.dataset.adView === viewName) ? viewName : 'home';
      const scrollY = window.scrollY;
      adViews.forEach((view) => {
        const on = view.dataset.adView === target;
        view.hidden = !on;
        view.classList.toggle('is-active', on);
      });
      homeNavButtons.forEach((btn) => {
        const on = adNavToView[btn.dataset.homeNav] === target;
        btn.classList.toggle('is-active', on);
        btn.setAttribute('aria-pressed', String(on));
      });
      window.requestAnimationFrame(() => {
        if (Math.abs(window.scrollY - scrollY) > 1) window.scrollTo({ top: scrollY, behavior: 'auto' });
      });
    }
    homeNavButtons.forEach((btn) => {
      btn.addEventListener('click', () => activateAdView(adNavToView[btn.dataset.homeNav] || 'home'));
    });
    homeNavButtons.forEach((btn) => {
      btn.addEventListener('keydown', (event) => {
        if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        const idx = homeNavButtons.indexOf(btn);
        let next = idx;
        if (event.key === 'ArrowRight') next = (idx + 1) % homeNavButtons.length;
        else if (event.key === 'ArrowLeft') next = (idx - 1 + homeNavButtons.length) % homeNavButtons.length;
        else if (event.key === 'Home') next = 0;
        else next = homeNavButtons.length - 1;
        homeNavButtons[next].focus();
        activateAdView(adNavToView[homeNavButtons[next].dataset.homeNav] || 'home');
      });
    });
    activateAdView('home');

    /* ── In-window tab: commands ─────────────────────────── */
    const adCmdList = $('[data-ad-cmd-list]', homeDemo);
    const adCmdState = $('[data-ad-cmd-state]', homeDemo);
    const adCmdEmpty = $('[data-ad-cmd-empty]', homeDemo);
    const adCmdSearch = $('[data-ad-cmd-search]', homeDemo);
    const adCmdNew = $('[data-ad-cmd-new]', homeDemo);
    const adFlowCard = $('[data-ad-flow-card]', homeDemo);
    const adFlowTitle = $('[data-ad-flow-title]', homeDemo);
    const adFlowState = $('[data-ad-flow-state]', homeDemo);
    const adFlowTrigger = $('[data-ad-flow-trigger]', homeDemo);
    const adFlowList = $('[data-ad-flow]', homeDemo);
    const adCmdDefs = {
      youtube: { title: 'Открыть YouTube и найти', trigger: 'Alt + Y', steps: [['Хоткей', 'Alt + Y'], ['Открыть URL', 'youtube.com'], ['Условие', 'Астра активна?'], ['Ввести текст', 'lofi hip hop'], ['Уведомление', 'Готово']] },
      notes: { title: 'Заметки со встречи', trigger: 'Хоткей', steps: [['Хоткей', 'Назначенный хоткей'], ['Ввести текст', 'Заметки со встречи'], ['Уведомление', 'Готово']] },
      focus: { title: 'Режим фокуса (25 мин)', trigger: 'Таймер 25:00', steps: [['Таймер', '25:00'], ['Уведомление', 'Готово']] },
      hello: { title: 'Поздороваться', trigger: 'Голос «Привет!»', steps: [['Голос', '«Привет!»'], ['Уведомление', 'Готово']] },
      shot: { title: 'Сделать скриншот', trigger: 'Хоткей', steps: [['Хоткей', 'Назначенный хоткей'], ['Уведомление', 'Скриншот сохранён']] },
    };
    let adCmdSelected = $('.ad-cmd-row.is-active', adCmdList)?.dataset.adCmd || 'youtube';
    let adCmdCounter = 0;
    function adCmdRows() { return $$('.ad-cmd-row', adCmdList); }
    function adCmdEnabled(id) {
      const cb = adCmdList?.querySelector(`[data-ad-cmd-toggle="${id}"]`);
      return cb ? cb.checked : false;
    }
    function updateAdCmdCount() {
      if (!adCmdState) return;
      const rows = adCmdRows();
      const enabled = rows.filter((row) => adCmdEnabled(row.dataset.adCmd)).length;
      adCmdState.textContent = `${enabled} из ${rows.length} включено · демо`;
    }
    function renderAdCmdFlow(id) {
      const def = adCmdDefs[id];
      if (!def) return;
      const on = adCmdEnabled(id);
      if (adFlowTitle) adFlowTitle.textContent = def.title;
      if (adFlowTrigger) adFlowTrigger.textContent = def.trigger;
      if (adFlowState) adFlowState.textContent = on ? 'включена' : 'выключена';
      if (adFlowCard) adFlowCard.classList.toggle('is-off', !on);
      if (adFlowList) {
        adFlowList.innerHTML = def.steps.map(([label, val], i) => `<li><span class="ad-flow-dot">${i + 1}</span><span><b>${escHtml(label)}:</b> ${escHtml(val)}</span></li>`).join('');
      }
    }
    function selectAdCmd(id) {
      if (!adCmdDefs[id]) return;
      adCmdSelected = id;
      adCmdRows().forEach((row) => row.classList.toggle('is-active', row.dataset.adCmd === id));
      renderAdCmdFlow(id);
    }
    adCmdList?.addEventListener('click', (event) => {
      const pick = event.target.closest('[data-ad-cmd-pick]');
      if (!pick || !adCmdList.contains(pick)) return;
      selectAdCmd(pick.dataset.adCmdPick);
    });
    adCmdList?.addEventListener('change', (event) => {
      const toggle = event.target.closest('[data-ad-cmd-toggle]');
      if (!toggle) return;
      const id = toggle.dataset.adCmdToggle;
      if (id === adCmdSelected) renderAdCmdFlow(id);
      updateAdCmdCount();
      const def = adCmdDefs[id];
      showToast(`${toggle.checked ? 'Команда включена' : 'Команда выключена'} в примере${def ? `: «${def.title}»` : ''}.`);
    });
    adCmdSearch?.addEventListener('input', () => {
      const q = adCmdSearch.value.trim().toLowerCase();
      let visible = 0;
      adCmdRows().forEach((row) => {
        const match = !q || (row.dataset.search || '').includes(q);
        row.hidden = !match;
        if (match) visible += 1;
      });
      if (adCmdEmpty) adCmdEmpty.hidden = visible > 0;
    });
    adCmdNew?.addEventListener('click', () => {
      adCmdCounter += 1;
      const id = `new${adCmdCounter}`;
      const title = `Новая команда ${adCmdCounter}`;
      adCmdDefs[id] = { title, trigger: 'Хоткей', steps: [['Хоткей', 'Назначенный хоткей'], ['Уведомление', 'Готово']] };
      if (adCmdSearch && adCmdSearch.value.trim()) {
        adCmdSearch.value = '';
        adCmdRows().forEach((row) => { row.hidden = false; });
        if (adCmdEmpty) adCmdEmpty.hidden = true;
      }
      adCmdList?.insertAdjacentHTML('beforeend', `<div class="ad-cmd-row" data-ad-cmd="${id}" data-search="${title.toLowerCase()}"><button class="ad-cmd-pick" type="button" data-ad-cmd-pick="${id}"><span class="ad-cmd-ic"><svg class="ic"><use href="#i-command"></use></svg></span><span class="ad-cmd-copy"><b>${title}</b><small>хоткей · 2 действия</small></span></button><input class="sd-switch" type="checkbox" checked data-ad-cmd-toggle="${id}" aria-label="Включить команду «${title}»"></div>`);
      selectAdCmd(id);
      updateAdCmdCount();
      showToast(`В примере добавлена «${title}». В приложении она открылась бы в редакторе.`);
    });
    renderAdCmdFlow(adCmdSelected);
    updateAdCmdCount();

    /* ── In-window tab: AI ───────────────────────────────── */
    const adAiProvider = $('[data-ad-ai-provider]', homeDemo);
    const adAiModel = $('[data-ad-ai-model]', homeDemo);
    const adAiProviderLabel = $('[data-ad-ai-provider-label]', homeDemo);
    const adAiState = $('[data-ad-ai-state]', homeDemo);
    const adAiNote = $('[data-ad-ai-note]', homeDemo);
    const adAiMemory = $('[data-ad-ai-memory]', homeDemo);
    const adAiSave = $('[data-ad-ai-save]', homeDemo);
    const adAiForm = $('[data-ad-ai-form]', homeDemo);
    const adAiQuestion = $('[data-ad-ai-question]', homeDemo);
    const adAiReply = $('[data-ad-ai-reply]', homeDemo);
    const adAiPersonaLabel = $('[data-ad-ai-persona-label]', homeDemo);
    const adAiPersonaNote = $('[data-ad-ai-persona-note]', homeDemo);
    const adPersonaBtns = $$('[data-ad-ai-persona]', homeDemo);
    const AD_AI_PERSONAS = {
      butler: { label: 'Дворецкий', note: 'Официальный, вежливый ассистент: обращение «сэр», лаконичные ответы по делу.', reply: (q) => `Разумеется, сэр. Принято: «${q}».` },
      neutral: { label: 'Нейтральный', note: 'Просто по делу: без обращений и лишних украшений.', reply: (q, provider) => `Принято: «${q}». В приложении ответит выбранная модель через ${provider} — коротко и по делу.` },
      mentor: { label: 'Наставник', note: 'Развёрнуто объясняет, приводит примеры и в конце проверяет понимание.', reply: (q) => `Хороший вопрос. Разберём по шагам: начнём с «${q}» — в приложении я объясню подробнее и проверю, всё ли понятно.` },
    };
    let adAiPersona = 'neutral';
    function updateAdAiState() {
      const provider = adAiProvider?.value || 'OpenRouter';
      const model = (adAiModel?.value || '').trim() || 'модель не выбрана';
      if (adAiProviderLabel) adAiProviderLabel.textContent = ['Ollama', 'LM Studio'].includes(provider) ? 'локально' : 'по ключу';
      if (adAiState) adAiState.textContent = `${provider} · ${model.split('/').pop()}`;
    }
    function setAdPersona(key) {
      if (!AD_AI_PERSONAS[key]) return;
      adAiPersona = key;
      adPersonaBtns.forEach((btn) => {
        const on = btn.dataset.adAiPersona === key;
        btn.classList.toggle('is-active', on);
        btn.setAttribute('aria-pressed', String(on));
      });
      if (adAiPersonaLabel) adAiPersonaLabel.textContent = AD_AI_PERSONAS[key].label;
      if (adAiPersonaNote) adAiPersonaNote.textContent = AD_AI_PERSONAS[key].note;
    }
    adPersonaBtns.forEach((btn) => {
      btn.addEventListener('click', () => {
        setAdPersona(btn.dataset.adAiPersona);
        showToast(`Личность в примере: «${AD_AI_PERSONAS[btn.dataset.adAiPersona].label}».`);
      });
    });
    adAiProvider?.addEventListener('change', () => {
      updateAdAiState();
      showToast(`Провайдер в примере: ${adAiProvider.value}.`);
    });
    adAiModel?.addEventListener('input', updateAdAiState);
    adAiSave?.addEventListener('click', () => {
      updateAdAiState();
      if (adAiNote) adAiNote.textContent = 'Сохранено в примере — локально.';
      showToast('Настройки ИИ сохранены в примере.');
    });
    adAiForm?.addEventListener('submit', (event) => {
      event.preventDefault();
      const q = (adAiQuestion?.value || '').trim();
      if (!q) {
        adAiQuestion?.focus();
        showToast('Напиши вопрос — Астра ответит в примере.');
        return;
      }
      const provider = adAiProvider?.value || 'OpenRouter';
      const memoryOn = adAiMemory ? adAiMemory.checked : true;
      let reply;
      if (/помнишь|память/i.test(q)) {
        reply = memoryOn ? 'Помню, что тебя зовут Саша и что ты предпочитаешь спокойные ответы.' : 'Память в примере выключена — сейчас я ничего не запоминаю.';
      } else {
        reply = AD_AI_PERSONAS[adAiPersona].reply(q, provider);
      }
      if (adAiReply) {
        adAiReply.textContent = reply;
        adAiReply.classList.remove('is-fresh');
        void adAiReply.offsetWidth;
        adAiReply.classList.add('is-fresh');
      }
      if (adAiQuestion) {
        adAiQuestion.value = '';
        adAiQuestion.focus();
      }
      showToast('Ответ в примере готов. В приложении его сгенерирует выбранная модель.');
    });
    setAdPersona('neutral');
    updateAdAiState();

    /* ── In-window tab: voice ────────────────────────────── */
    const adVoiceOpts = $$('[data-ad-voice]', homeDemo);
    const adVoicePicked = $('[data-ad-voice-picked]', homeDemo);
    const adVoiceCard = $('[data-ad-voice-card]', homeDemo);
    const adVoiceForm = $('[data-ad-voice-form]', homeDemo);
    const adVoicePhrase = $('[data-ad-voice-phrase]', homeDemo);
    const adVoiceProgress = $('[data-ad-voice-progress]', homeDemo);
    const adVoiceStatus = $('[data-ad-voice-status]', homeDemo);
    const adVoiceState = $('[data-ad-voice-state]', homeDemo);
    const adVoiceRange = $('[data-ad-voice-range]', homeDemo);
    const adVoiceRate = $('[data-ad-voice-rate]', homeDemo);
    let adVoiceName = $('.ad-voice-opt.is-active', homeDemo)?.dataset.adVoice || 'Kseniya';
    let adVoiceVer = $('.ad-voice-opt.is-active', homeDemo)?.dataset.adVoiceVer || 'v5';
    let adVoiceTimer = 0;
    function selectAdVoice(btn) {
      if (!btn) return;
      adVoiceName = btn.dataset.adVoice || adVoiceName;
      adVoiceVer = btn.dataset.adVoiceVer || adVoiceVer;
      adVoiceOpts.forEach((opt) => {
        const on = opt === btn;
        opt.classList.toggle('is-active', on);
        opt.setAttribute('aria-pressed', String(on));
      });
      if (adVoicePicked) adVoicePicked.textContent = `${adVoiceName} · ${adVoiceVer}`;
      if (adVoiceStatus) adVoiceStatus.textContent = `Выбран голос ${adVoiceName} (${adVoiceVer}). Нажми «Сказать».`;
      if (adVoiceState) adVoiceState.textContent = 'готов · локально';
      adVoiceCard?.classList.remove('is-speaking');
      window.clearTimeout(adVoiceTimer);
      if (adVoiceProgress) {
        adVoiceProgress.style.transition = 'none';
        adVoiceProgress.style.width = '0%';
      }
    }
    adVoiceOpts.forEach((btn) => {
      btn.addEventListener('click', () => {
        selectAdVoice(btn);
        showToast(`Голос в примере: ${adVoiceName} (${adVoiceVer}).`);
      });
    });
    adVoiceForm?.addEventListener('submit', (event) => {
      event.preventDefault();
      const phrase = (adVoicePhrase?.value || '').trim();
      if (!phrase) {
        adVoicePhrase?.focus();
        showToast('Напиши фразу для синтеза в примере.');
        return;
      }
      window.clearTimeout(adVoiceTimer);
      adVoiceCard?.classList.add('is-speaking');
      if (adVoiceState) adVoiceState.textContent = 'синтез…';
      if (adVoiceProgress) {
        adVoiceProgress.style.transition = 'none';
        adVoiceProgress.style.width = '0%';
        void adVoiceProgress.offsetWidth;
        adVoiceProgress.style.transition = `width ${reduceMotion ? 0.25 : 1.1}s linear`;
        adVoiceProgress.style.width = '100%';
      }
      if (adVoiceStatus) adVoiceStatus.textContent = `Озвучиваю в демо: «${phrase}» — ${adVoiceName} (${adVoiceVer}).`;
      showToast(`Голос в примере: ${adVoiceName} (${adVoiceVer}).`);
      adVoiceTimer = window.setTimeout(() => {
        adVoiceCard?.classList.remove('is-speaking');
        if (adVoiceState) adVoiceState.textContent = 'готов · локально';
        if (adVoiceStatus) adVoiceStatus.textContent = `Озвучено в демо: «${phrase}» — ${adVoiceName} (${adVoiceVer}).`;
        if (adVoiceProgress) {
          adVoiceProgress.style.transition = 'none';
          adVoiceProgress.style.width = '0%';
        }
      }, reduceMotion ? 250 : 1150);
    });
    adVoiceRange?.addEventListener('input', () => {
      const v = Number(adVoiceRange.value) || 0;
      if (adVoiceRate) adVoiceRate.textContent = `${v > 0 ? '+' : ''}${v}%`;
    });
    selectAdVoice($('.ad-voice-opt.is-active', homeDemo));

    /* ── In-window tab: settings ─────────────────────────── */
    const adSettingsRecognizer = $('[data-ad-settings-recognizer]', homeDemo);
    const adSettingsEngine = $('[data-ad-settings-engine]', homeDemo);
    const adSettingsCleanup = $('[data-ad-settings-cleanup]', homeDemo);
    const adSettingsSpeechNote = $('[data-ad-settings-speech-note]', homeDemo);
    const adSettingsIsland = $('[data-ad-settings-island]', homeDemo);
    const adSettingsIslandState = $('[data-ad-settings-island-state]', homeDemo);
    const adSettingsIslandCapsule = $('[data-ad-settings-island-capsule]', homeDemo);
    const adSettingsIslandNote = $('[data-ad-settings-island-note]', homeDemo);
    const AD_SPEECH_LABELS = { local: 'на этом компьютере', cloud: 'в облаке', off: 'выключено' };
    function updateAdSettingsSpeech() {
      const mode = adSettingsRecognizer?.value || 'local';
      if (adSettingsEngine) adSettingsEngine.textContent = AD_SPEECH_LABELS[mode] || AD_SPEECH_LABELS.local;
      if (adSettingsCleanup) adSettingsCleanup.disabled = mode === 'off';
      if (adSettingsSpeechNote) {
        adSettingsSpeechNote.textContent = mode === 'cloud'
          ? 'Для облачного режима используется выбранное подключение.'
          : mode === 'off'
            ? 'Распознавание речи выключено — микрофон не используется.'
            : 'Речь распознаётся на этом компьютере — без отправки наружу.';
      }
    }
    function updateAdSettingsIsland() {
      const visible = Boolean(adSettingsIsland?.checked);
      if (adSettingsIslandState) adSettingsIslandState.textContent = visible ? 'островок виден' : 'островок скрыт';
      if (adSettingsIslandNote) adSettingsIslandNote.textContent = visible ? 'Островок виден на рабочем столе.' : 'Островок скрыт.';
      if (adSettingsIslandCapsule) adSettingsIslandCapsule.classList.toggle('is-hidden', !visible);
    }
    adSettingsRecognizer?.addEventListener('change', () => {
      updateAdSettingsSpeech();
      const mode = adSettingsRecognizer.value;
      showToast(`Распознавание речи в примере: ${AD_SPEECH_LABELS[mode] || AD_SPEECH_LABELS.local}.`);
    });
    adSettingsCleanup?.addEventListener('change', () => {
      showToast(adSettingsCleanup.checked ? 'Шумоподавление включено в примере.' : 'Шумоподавление выключено в примере.');
    });
    adSettingsIsland?.addEventListener('change', () => {
      updateAdSettingsIsland();
      showToast(adSettingsIsland.checked ? 'Островок в примере показан.' : 'Островок в примере скрыт.');
    });
    updateAdSettingsSpeech();
    updateAdSettingsIsland();
    if (homeWeatherBtn) {
      homeWeatherBtn.addEventListener('click', () => {
        homeCity = (homeCity + 1) % DEMO_CITIES.length;
        const data = DEMO_CITIES[homeCity];
        const temp = $('[data-home-temp]', homeWeatherBtn);
        const city = $('[data-home-city]', homeWeatherBtn);
        const sky = $('[data-home-sky]', homeWeatherBtn);
        if (temp) temp.textContent = data.temp;
        if (city) city.textContent = data.city;
        if (sky) sky.textContent = data.sky;
        showToast(`Погода в примере: ${data.city}, ${data.temp}, ${data.sky}.`);
      });
    }
    if (homeMusicBtn) {
      const stateEl = $('[data-home-music-state]', homeMusicBtn);
      homeMusicBtn.addEventListener('click', () => {
        homeMusicOn = !homeMusicOn;
        homeMusicBtn.classList.toggle('is-playing', homeMusicOn);
        homeMusicBtn.setAttribute('aria-pressed', String(homeMusicOn));
        if (stateEl) stateEl.textContent = homeMusicOn ? 'играет · 1:30 / 3:41' : 'пауза · 1:30 / 3:41';
        showToast(homeMusicOn ? 'Трек в примере играет: Midnight Drive — The Midnight.' : 'Трек в примере на паузе.');
      });
    }
    if (homeSysBtn) {
      homeSysBtn.addEventListener('click', () => {
        const load = HOME_LOADS[homeLoad];
        homeLoad = (homeLoad + 1) % HOME_LOADS.length;
        Object.entries(load).forEach(([key, value]) => {
          const bar = $(`[data-home-sys-bar="${key}"]`, homeSysBtn);
          const val = $(`[data-home-sys-val="${key}"]`, homeSysBtn);
          if (bar) bar.style.width = `${value}%`;
          if (val) val.textContent = `${value}%`;
        });
        showToast(`Нагрузка в примере обновлена: CPU ${load.cpu}%, RAM ${load.ram}%, GPU ${load.gpu}%.`);
      });
    }
    if (homeCurBtn) {
      homeCurBtn.addEventListener('click', () => {
        homeCur = (homeCur + 1) % HOME_CUR.length;
        const data = HOME_CUR[homeCur];
        const pair = $('[data-home-cur-pair]', homeCurBtn);
        const rate = $('[data-home-cur-rate]', homeCurBtn);
        const delta = $('[data-home-cur-delta]', homeCurBtn);
        if (pair) pair.textContent = data.pair;
        if (rate) rate.textContent = data.rate;
        if (delta) delta.textContent = data.delta;
        showToast(`Валюты в примере: ${data.pair} — ${data.rate}, ${data.change}.`);
      });
    }
    homeTasks.forEach((taskBtn) => {
      taskBtn.addEventListener('click', () => {
        const done = taskBtn.classList.toggle('is-done');
        taskBtn.setAttribute('aria-pressed', String(done));
        const count = $('[data-home-tasks-count]', homeDemo);
        if (count) count.textContent = `${homeTasks.filter((item) => item.classList.contains('is-done')).length} из ${homeTasks.length}`;
        const label = $('span', taskBtn)?.textContent || 'задача';
        showToast(done ? `Задача выполнена в примере: «${label}».` : `Задача возвращена в работу в примере: «${label}».`);
      });
    });
  }

  /* ── Character image click toggles outfit ──────────────── */
  const charImg = $('#charImg');
  if (charImg) {
    const toggleCharOutfit = () => {
      const nextIndex = (outfitIndex + 1) % OUTFITS.length;
      applyOutfit(nextIndex, true);
      const next = OUTFITS[nextIndex];
      showToast(`Образ сменён: ${next ? next.caption : 'новый образ'}.`);
    };
    charImg.addEventListener('click', toggleCharOutfit);
    charImg.addEventListener('keydown', (event) => {
      if (event.key !== 'Enter' && event.key !== ' ') return;
      event.preventDefault();
      toggleCharOutfit();
    });
  }

  /* ── Bento chat with scripted answers ───────────────────── */
  $$('[data-chat-form]').forEach((form) => {
    const input = $('input', form);
    const thread = form.closest('.ai-panel')?.querySelector('[data-chat-thread]') || $('[data-chat-thread]');
    const mic = $('[data-chat-mic]', form);
    let micTimer = 0;
    function append(role, text) {
      if (!thread) return;
      const bubble = document.createElement('div');
      bubble.className = 'bubble ' + role;
      bubble.dataset.demoTap = '';
      if (role === 'bot') {
        bubble.dataset.demoNote = `Ответ Астры в примере: «${shortText(text, 80)}»`;
        bubble.innerHTML = `<span class="bot-ava"><svg class="ic"><use href="#i-spark"></use></svg></span><div><b>Астра</b><p>${escHtml(text)}</p></div>`;
      } else {
        bubble.dataset.demoNote = `Твоё сообщение в демо-чате: «${shortText(text, 80)}»`;
        bubble.textContent = text;
      }
      thread.appendChild(bubble);
      while (thread.children.length > 10) thread.removeChild(thread.firstElementChild);
      thread.scrollTop = thread.scrollHeight;
    }
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      if (!input) return;
      const text = input.value.trim();
      if (!text) {
        input.focus();
        showToast('Напиши сообщение — Астра ответит в демо-чате.');
        return;
      }
      append('user', text);
      input.value = '';
      const answer = window.__astraDemoAnswer ? window.__astraDemoAnswer(text) : 'Отвечаю в демо.';
      window.setTimeout(() => {
        append('bot', answer);
        showToast('Астра ответила в демо-чате — блок «Чат» работает как в приложении.');
      }, reduceMotion ? 60 : 480);
    });
    if (mic && input) {
      mic.addEventListener('click', () => {
        if (mic.classList.contains('is-listening')) return;
        mic.classList.add('is-listening');
        showToast('Голосовой ввод — демо: слушаю фразу…', 1500);
        window.clearTimeout(micTimer);
        micTimer = window.setTimeout(() => {
          mic.classList.remove('is-listening');
          input.value = 'Что ты умеешь?';
          input.focus();
          showToast('Распознано в демо: «Что ты умеешь?». Нажми отправку.');
        }, reduceMotion ? 200 : 1050);
      });
    }
  });

  /* ── Bento flow nodes & chips ───────────────────────────── */
  const bentoCard = $('.card-cmd');
  const bentoFlow = bentoCard ? $('.flow', bentoCard) : null;
  const bentoRunBtn = bentoCard ? $('[data-flow-run]', bentoCard) : null;
  const bentoRunLabel = bentoRunBtn ? $('span', bentoRunBtn) : null;
  const bentoStatus = bentoCard ? $('[data-flow-status]', bentoCard) : null;
  let bentoRunTimer = 0;
  let bentoRunActive = false;
  let bentoRunToken = 0;

  function setBentoStatus(text, kind) {
    if (!bentoStatus) return;
    bentoStatus.textContent = text;
    bentoStatus.dataset.state = kind || '';
  }
  function setBentoRunButton(active) {
    if (!bentoRunBtn) return;
    bentoRunBtn.classList.toggle('is-running', active);
    if (bentoRunLabel) bentoRunLabel.textContent = active ? 'Остановить' : 'Запустить';
    bentoRunBtn.setAttribute('aria-label', active ? 'Остановить пример цепочки' : 'Запустить пример цепочки');
  }
  function clearBentoRun(options = {}) {
    bentoRunToken += 1;
    window.clearTimeout(bentoRunTimer);
    bentoRunTimer = 0;
    bentoRunActive = false;
    setBentoRunButton(false);
    if (bentoFlow) {
      bentoFlow.classList.remove('is-demo-running');
      $$('.flow-node', bentoFlow).forEach((item) => item.classList.remove('is-running', 'is-done', 'is-selected'));
      $$('.flow-link', bentoFlow).forEach((item) => item.classList.remove('is-running', 'is-done', 'is-active'));
    }
    if (options.status != null) setBentoStatus(options.status, options.kind || '');
  }
  function startBentoRun() {
    if (!bentoFlow) return;
    if (bentoRunActive) {
      clearBentoRun({ status: 'остановлено · можно выбрать блок', kind: 'stopped' });
      showToast('Выполнение примера остановлено.');
      return;
    }
    clearBentoRun();
    const nodes = $$('.flow-node', bentoFlow);
    const links = $$('.flow-link', bentoFlow);
    if (!nodes.length) return;
    bentoRunActive = true;
    const token = ++bentoRunToken;
    const total = nodes.length;
    let index = 0;
    setBentoRunButton(true);
    bentoFlow.classList.add('is-demo-running');
    const labelFor = (nodeEl, fallback) => {
      const label = nodeEl ? nodeEl.querySelector('i') : null;
      return (label ? label.textContent : fallback || 'Блок').trim();
    };
    const paintStep = () => {
      nodes.forEach((item, i) => {
        item.classList.toggle('is-done', i < index);
        item.classList.toggle('is-running', i === index);
      });
      links.forEach((item, i) => {
        item.classList.toggle('is-done', i < index - 1);
        item.classList.toggle('is-running', i === index - 1);
      });
      if (index < total) {
        setBentoStatus(`Шаг ${index + 1} из ${total}: «${labelFor(nodes[index])}» — выполняется…`, 'running');
      }
    };
    const next = () => {
      if (token !== bentoRunToken || !bentoRunActive) return;
      index += 1;
      if (index >= total) {
        bentoRunActive = false;
        bentoRunTimer = 0;
        bentoFlow.classList.remove('is-demo-running');
        nodes.forEach((item) => { item.classList.remove('is-running'); item.classList.add('is-done'); });
        links.forEach((item) => { item.classList.remove('is-running'); item.classList.add('is-done'); });
        setBentoRunButton(false);
        setBentoStatus(`Готово · ${pluralRu(total, 'шаг', 'шага', 'шагов')}`, 'done');
        showToast('Пример цепочки выполнен в демо.');
        return;
      }
      paintStep();
      bentoRunTimer = window.setTimeout(next, reduceMotion ? 320 : 700);
    };
    paintStep();
    bentoRunTimer = window.setTimeout(next, reduceMotion ? 320 : 700);
  }

  document.addEventListener('click', (event) => {
    if (!(event.target instanceof Element)) return;
    if (event.target.closest('[data-flow-run]')) {
      startBentoRun();
      return;
    }
    const node = event.target.closest('[data-flow-node]');
    if (node) {
      const flow = node.closest('.flow') || node.parentElement;
      const wasRunning = bentoRunActive;
      if (wasRunning || flow === bentoFlow) clearBentoRun();
      $$('[data-flow-node]', flow).forEach((item) => item.classList.toggle('is-selected', item === node));
      $$('[data-flow-link]', flow).forEach((item) => item.classList.remove('is-active'));
      if (flow === bentoFlow) setBentoStatus(`Выбран блок: ${node.dataset.flowNode}`, 'selected');
      showToast(`Блок выбран: ${node.dataset.flowNode}. В полном редакторе его соединяют с другими блоками.`);
      return;
    }
    const link = event.target.closest('[data-flow-link]');
    if (link) {
      const flow = link.closest('.flow') || link.parentElement;
      const wasRunning = bentoRunActive;
      if (wasRunning || flow === bentoFlow) clearBentoRun();
      $$('[data-flow-link]', flow).forEach((item) => item.classList.toggle('is-active', item === link));
      $$('[data-flow-node]', flow).forEach((item) => item.classList.remove('is-selected'));
      if (flow === bentoFlow) setBentoStatus(`Связь: ${link.dataset.flowLink}`, 'selected');
      showToast(`Связь: ${link.dataset.flowLink}. Так блоки соединяются в цепочку.`);
      return;
    }
    const tag = event.target.closest('[data-demo-tag]');
    if (tag) {
      const on = tag.getAttribute('aria-pressed') !== 'true';
      tag.setAttribute('aria-pressed', String(on));
      tag.classList.toggle('is-active', on);
      const messages = {
        'тёмная тема': ['В примере «Настройки» можно переключить тёмную и светлую базовую тему.', 'Тёмная тема — основная для Астры.'],
        'цветовая тема': ['Цветовая тема меняет акценты интерфейса; в примере настроек доступна базовая тёмная и светлая тема.', 'Цветовая тема отмечена.'],
        'стиль': ['Стиль интерфейса настраивается в приложении — в примере показана базовая тема.', 'Стиль отмечен.'],
        'таймер': ['Вид таймера настраивается в приложении.', 'Таймер отмечен.'],
        'островок': ['Островок можно скрыть и вернуть — попробуй переключатель в примере «Настройки → Островок».', 'Островок отмечен.'],
        'верхняя панель': ['Верхняя панель настраивается в приложении.', 'Верхняя панель отмечена.'],
        'речь': ['Режим распознавания речи выбирается в примере «Настройки → Речь».', 'Речь отмечена.'],
        'тема': ['В примере настроек тему можно переключить сразу.', 'Тема отмечена.'],
      };
      const pair = messages[tag.dataset.demoTag] || ['Тег отмечен в примере.', 'Тег отмечен.'];
      showToast(pair[0]);
      return;
    }
    const empty = event.target.closest('[data-demo-empty]');
    if (empty) {
      empty.classList.remove('is-tapped');
      void empty.offsetWidth;
      empty.classList.add('is-tapped');
      window.setTimeout(() => empty.classList.remove('is-tapped'), 380);
      showToast('Мастерская пока пуста — это честно. Инструменты, шаблоны и эксперименты появятся здесь позже.');
    }
  });

  /* ── Bento mini widgets ─────────────────────────────────── */
  const wminiWeather = $('[data-wmini-weather]');
  if (wminiWeather) {
    const CITIES = [
      { city: 'Москва', temp: '+18°', sky: 'ясно' },
      { city: 'Санкт-Петербург', temp: '+14°', sky: 'облачно' },
      { city: 'Сочи', temp: '+24°', sky: 'солнечно' },
    ];
    let i = 0;
    wminiWeather.addEventListener('click', () => {
      i = (i + 1) % CITIES.length;
      const data = CITIES[i];
      const city = $('[data-wmini-city]', wminiWeather);
      const temp = $('[data-wmini-temp]', wminiWeather);
      const sky = $('[data-wmini-sky]', wminiWeather);
      if (city) city.textContent = data.city;
      if (temp) temp.textContent = data.temp;
      if (sky) sky.textContent = data.sky;
      wminiWeather.setAttribute('aria-label', `Погода в ${data.city}: ${data.temp}, ${data.sky}. Нажми, чтобы сменить город`);
      showToast(`Мини-погода: ${data.city}, ${data.temp}, ${data.sky}.`);
    });
  }
  const wminiSystem = $('[data-wmini-system]');
  if (wminiSystem) {
    const PROFILES = [
      { cpu: 26, ram: 74, gpu: 37, note: 'Работаем в спокойном темпе.' },
      { cpu: 58, ram: 66, gpu: 71, note: 'Идёт рендер и синтез речи.' },
      { cpu: 91, ram: 82, gpu: 88, note: 'Пик нагрузки — но всё под контролем.' },
    ];
    const bars = $$('.wmini-bar', wminiSystem);
    let i = 0;
    function renderProfile() {
      const p = PROFILES[i];
      const data = [p.cpu, p.ram, p.gpu];
      bars.forEach((bar, idx) => {
        const key = ['CPU', 'RAM', 'GPU'][idx];
        const b = $('b', bar);
        const em = $('em', bar);
        if (b) b.style.width = data[idx] + '%';
        if (em) em.textContent = data[idx] + '%';
        bar.setAttribute('data-profile', key);
      });
      wminiSystem.setAttribute('aria-label', `Нагрузка компьютера: CPU ${p.cpu}%, RAM ${p.ram}%, GPU ${p.gpu}%. Нажми, чтобы сменить профиль`);
    }
    renderProfile();
    wminiSystem.addEventListener('click', () => {
      i = (i + 1) % PROFILES.length;
      renderProfile();
      const p = PROFILES[i];
      showToast(`Профиль нагрузки: CPU ${p.cpu}%, RAM ${p.ram}%, GPU ${p.gpu}%. ${p.note}`);
    });
  }
  const wminiMusic = $('[data-wmini-music]');
  if (wminiMusic) {
    const play = $('.wmini-play', wminiMusic);
    const timeEl = $('[data-wmini-time]', wminiMusic);
    let on = false;
    let timer = 0;
    function renderWminiMusic() {
      wminiMusic.classList.toggle('is-playing', on);
      if (play) {
        play.setAttribute('aria-label', on ? 'Поставить на паузу' : 'Воспроизвести');
        play.setAttribute('aria-pressed', String(on));
        const use = play.querySelector('use');
        if (use) use.setAttribute('href', on ? '#i-pause' : '#i-play');
      }
      if (timeEl) timeEl.textContent = on ? 'играет · 1:30 / 3:41' : '1:30 / 3:41';
    }
    if (play) {
      play.addEventListener('click', () => {
        on = !on;
        window.clearInterval(timer);
        if (on) timer = window.setInterval(() => {}, 60000);
        renderWminiMusic();
        showToast(on ? 'Мини-плеер: Midnight Drive играет.' : 'Мини-плеер: пауза.');
      });
    }
    renderWminiMusic();
  }
  $$('[data-vmini]').forEach((vmini) => {
    const play = $('.vmini-play', vmini);
    const wave = $('.wave', vmini);
    const status = $('[data-vmini-status]', vmini);
    let on = false;
    let timer = 0;
    function stop() {
      on = false;
      window.clearTimeout(timer);
      vmini.classList.remove('is-playing');
      if (play) {
        play.setAttribute('aria-pressed', 'false');
        play.setAttribute('aria-label', 'Послушать образец голоса');
        const use = play.querySelector('use');
        if (use) use.setAttribute('href', '#i-play');
      }
      if (status) status.textContent = 'выбран · локальный синтез';
    }
    function start() {
      on = true;
      vmini.classList.add('is-playing');
      if (play) {
        play.setAttribute('aria-pressed', 'true');
        play.setAttribute('aria-label', 'Остановить образец голоса');
        const use = play.querySelector('use');
        if (use) use.setAttribute('href', '#i-pause');
      }
      if (status) status.textContent = 'образец Eugene (v5) · демо';
      timer = window.setTimeout(() => {
        stop();
        showToast('Образец озвучен (визуальное демо). Полный выбор из 35 голосов — в разделе «Голос».');
      }, reduceMotion ? 900 : 2400);
    }
    function toggle() {
      if (on) {
        stop();
        showToast('Образец остановлен.');
      } else {
        start();
        showToast('Образец Eugene (v5) — волна показывает озвучку.');
      }
    }
    if (play) play.addEventListener('click', toggle);
    if (wave) wave.addEventListener('click', toggle);
    stop();
  });

  /* ── Companion stage: outfits / dock ────────────────────── */
  const lookModel = $('#lookModel');
  const lookReply = $('[data-look-reply]');
  const lookDock = $('.look-dock');
  const lookInput = $('[data-look-input]');
  const lookPlus = $('[data-look-action="plus"]');
  const lookMic = $('[data-look-action="mic"]');
  const lookSend = $('[data-look-action="send"]');
  const lwSub = $('[data-lw-sub]');
  if (lookModel) {
    let lookMicTimer = 0;
    let lookListening = false;
    let lookAttached = false;

    /* App window nav around the companion */
    const lwNav = $$('[data-lw-nav]');
    lwNav.forEach((btn) => {
      btn.addEventListener('click', () => {
        lwNav.forEach((b) => b.classList.toggle('is-active', b === btn));
        const target = btn.dataset.lwNav;
        const targetEl = target === '#top' ? document.body : document.querySelector(target);
        if (target === '#top') {
          window.scrollTo({ top: 0, behavior: reduceMotion ? 'auto' : 'smooth' });
          showToast('Экран приложения: главная.');
        } else if (targetEl) {
          targetEl.scrollIntoView({ behavior: reduceMotion ? 'auto' : 'smooth', block: 'start' });
          showToast(`Открыт раздел «${btn.textContent.trim()}».`);
        }
      });
    });
    if (lookDock) {
      const toggleAttach = () => {
        lookAttached = !lookAttached;
        lookDock.classList.toggle('has-attachment', lookAttached);
        if (lookPlus) {
          lookPlus.setAttribute('aria-pressed', String(lookAttached));
          lookPlus.setAttribute('aria-label', lookAttached ? 'Убрать прикреплённый файл' : 'Прикрепить файл');
        }
        if (lookInput) {
          lookInput.placeholder = lookAttached ? 'Файл прикреплён: screenshot.png — спроси о нём' : 'Спроси о чём угодно...';
        }
        showToast(lookAttached ? 'Файл прикреплён: screenshot.png (демо). Теперь спроси о нём.' : 'Файл убран из сообщения.');
      };
      const startLookListening = () => {
        if (lookListening) return;
        lookListening = true;
        lookDock.classList.add('is-listening');
        if (lookMic) {
          lookMic.classList.add('is-listening');
          lookMic.setAttribute('aria-pressed', 'true');
        }
        if (lookInput) lookInput.placeholder = 'Слушаю фразу…';
        showToast('Голосовой ввод — демо: слушаю…', 1500);
        window.clearTimeout(lookMicTimer);
        lookMicTimer = window.setTimeout(() => {
          lookListening = false;
          lookDock.classList.remove('is-listening');
          if (lookMic) {
            lookMic.classList.remove('is-listening');
            lookMic.setAttribute('aria-pressed', 'false');
          }
          if (lookInput) {
            lookInput.value = 'Какая сегодня погода?';
            lookInput.placeholder = lookAttached ? 'Файл прикреплён: screenshot.png — спроси о нём' : 'Спроси о чём угодно...';
            lookInput.focus();
          }
          showToast('Распознано в демо: «Какая сегодня погода?». Нажми «Отправить» или Enter.');
        }, reduceMotion ? 220 : 1200);
      };
      const sendLookMessage = () => {
        if (!lookInput) return;
        const text = lookInput.value.trim();
        if (!text) {
          lookInput.focus();
          showToast('Напиши сообщение в поле под моделькой — Астра ответит в демо-окне.');
          return;
        }
        window.clearTimeout(lookMicTimer);
        if (lookListening) {
          lookListening = false;
          lookDock.classList.remove('is-listening');
          if (lookMic) {
            lookMic.classList.remove('is-listening');
            lookMic.setAttribute('aria-pressed', 'false');
          }
        }
        const answer = window.__astraDemoAnswer ? window.__astraDemoAnswer(text) : 'Отвечаю в демо.';
        if (lookReply) {
          lookReply.hidden = false;
          lookReply.textContent = `Астра: ${answer}`;
          lookReply.classList.remove('is-tapped');
          void lookReply.offsetWidth;
          lookReply.classList.add('is-tapped');
        }
        if (lwSub) lwSub.textContent = 'Ответила в демо';
        lookInput.value = '';
        if (lookAttached) {
          lookAttached = false;
          lookDock.classList.remove('has-attachment');
          if (lookPlus) {
            lookPlus.setAttribute('aria-pressed', 'false');
            lookPlus.setAttribute('aria-label', 'Прикрепить файл');
          }
        }
        lookInput.placeholder = 'Спроси о чём угодно...';
        lookInput.focus();
        showToast('Астра ответила в демо-окне под моделькой. Ответ учитывает выбранную личность и память.');
      };
      if (lookPlus) lookPlus.addEventListener('click', toggleAttach);
      if (lookMic) lookMic.addEventListener('click', startLookListening);
      if (lookSend) lookSend.addEventListener('click', sendLookMessage);
      if (lookInput) {
        lookInput.addEventListener('keydown', (event) => {
          if (event.key === 'Enter') {
            event.preventDefault();
            sendLookMessage();
          }
        });
      }
      if (lookReply) {
        lookReply.addEventListener('click', () => {
          lookReply.classList.remove('is-tapped');
          void lookReply.offsetWidth;
          lookReply.classList.add('is-tapped');
          showToast('Это ответ Астры в упрощённом примере — задай новый вопрос в поле ниже.');
        });
      }
    }
  }

  /* ── Commands editor ────────────────────────────────────── */
  const cmdLab = $('[data-cmd-lab]');
  if (cmdLab) {
    const NODE_DEFS = {
      start: { label: 'Старт', val: 'нажми «Поехали»', note: 'триггер запускает команду', icon: 'i-play' },
      msg: { label: 'Сообщение', val: 'Готово!', note: 'напишет сообщение в чат', icon: 'i-chat' },
      notify: { label: 'Уведомление', val: 'Готово', note: 'покажет системное уведомление', icon: 'i-bell' },
      url: { label: 'Открыть сайт', val: 'youtube.com', note: 'откроет сайт в браузере', icon: 'i-window' },
      condition: { label: 'Условие', val: 'Астра активна?', note: 'проверит условие перед действием', icon: 'i-sliders' },
      pause: { label: 'Пауза', val: '0.5 с', note: 'подождёт перед следующим шагом', icon: 'i-clock' },
    };
    const BLOCK_TYPES = Object.keys(NODE_DEFS);
    const MAX_NODES = 8;
    const STAGE_W = 700;
    const STAGE_H = 330;
    const NODE_W = 148;
    const EDGE_PAD = 10;
    const EXAMPLE_DEFS = [
      {
        id: 'youtube', name: 'Открыть YouTube и найти', enabled: true,
        items: [
          { type: 'start', value: 'найди на YouTube' },
          { type: 'condition', value: 'Астра активна?' },
          { type: 'url', value: 'youtube.com' },
          { type: 'msg', value: 'Открываю YouTube' },
          { type: 'notify', value: 'Поиск запущен' },
        ],
      },
      {
        id: 'notes', name: 'Заметки со встречи', enabled: true,
        items: [
          { type: 'start', value: 'запиши со встречи' },
          { type: 'msg', value: 'Записала' },
          { type: 'notify', value: 'Заметка сохранена' },
        ],
      },
      {
        id: 'focus', name: 'Режим фокуса (25 мин)', enabled: true,
        items: [
          { type: 'start', value: 'режим фокуса' },
          { type: 'condition', value: 'Музыка играет?' },
          { type: 'pause', value: '25 минут' },
          { type: 'msg', value: 'Фокус включён' },
          { type: 'notify', value: 'Таймер запущен' },
        ],
      },
      {
        id: 'hello', name: 'Поздороваться', enabled: true,
        items: [
          { type: 'start', value: 'привет, Астра' },
          { type: 'msg', value: 'Привет! На связи.' },
          { type: 'notify', value: 'Приветствие' },
        ],
      },
      {
        id: 'shot', name: 'Сделать скриншот', enabled: true,
        items: [
          { type: 'start', value: 'сделай скриншот' },
          { type: 'pause', value: '0.3 с' },
          { type: 'msg', value: 'Скриншот сохранён' },
          { type: 'notify', value: 'Скриншот' },
        ],
      },
    ];

    const clamp = (value, min, max) => Math.max(min, Math.min(max, value));
    const capitalize = (text) => String(text || '').charAt(0).toUpperCase() + String(text || '').slice(1);

    function defaultPositions(count) {
      if (count <= 0) return [];
      const midY = Math.round((STAGE_H - 84) / 2);
      if (count === 1) return [{ x: Math.round((STAGE_W - NODE_W) / 2), y: midY }];
      if (count === 2) return [{ x: 166, y: midY }, { x: 390, y: midY }];
      if (count === 3) return [{ x: 34, y: midY }, { x: 276, y: midY }, { x: 518, y: midY }];
      if (count === 4) return [{ x: 16, y: midY }, { x: 190, y: midY }, { x: 364, y: midY }, { x: 538, y: midY }];
      const xs3 = [34, 276, 518];
      const xs2 = [166, 390];
      const xs4 = [16, 190, 364, 538];
      if (count === 5) {
        return [
          { x: xs3[0], y: 64 }, { x: xs3[1], y: 64 }, { x: xs3[2], y: 64 },
          { x: xs2[0], y: 196 }, { x: xs2[1], y: 196 },
        ];
      }
      if (count === 6) {
        return [
          { x: xs3[0], y: 62 }, { x: xs3[1], y: 62 }, { x: xs3[2], y: 62 },
          { x: xs3[0], y: 194 }, { x: xs3[1], y: 194 }, { x: xs3[2], y: 194 },
        ];
      }
      if (count === 7) {
        return [
          { x: xs4[0], y: 48 }, { x: xs4[1], y: 48 }, { x: xs4[2], y: 48 }, { x: xs4[3], y: 48 },
          { x: xs3[0], y: 190 }, { x: xs3[1], y: 190 }, { x: xs3[2], y: 190 },
        ];
      }
      return [
        { x: xs4[0], y: 48 }, { x: xs4[1], y: 48 }, { x: xs4[2], y: 48 }, { x: xs4[3], y: 48 },
        { x: xs4[0], y: 190 }, { x: xs4[1], y: 190 }, { x: xs4[2], y: 190 }, { x: xs4[3], y: 190 },
      ];
    }

    let nodeSeq = 0;
    function makeNode(type, value) {
      const def = NODE_DEFS[type];
      return {
        id: `n${++nodeSeq}`,
        type,
        value: typeof value === 'string' && value ? value : def.val,
        x: 0,
        y: 0,
        status: 'idle',
      };
    }
    function buildExample(def) {
      const nodes = def.items.map((item) => makeNode(item.type, item.value));
      const positions = defaultPositions(nodes.length);
      nodes.forEach((node, index) => {
        node.x = positions[index].x;
        node.y = positions[index].y;
      });
      return { id: def.id, name: def.name, enabled: def.enabled !== false, nodes };
    }

    const listEl = $('[data-cmd-list]', cmdLab);
    const flowEl = $('[data-cmd-flow]', cmdLab);
    const nodesEl = $('[data-cmd-nodes]', cmdLab);
    const wiresEl = $('[data-cmd-wires]', cmdLab);
    const paletteEl = $('[data-cmd-palette]', cmdLab);
    const nameInput = $('[data-cmd-name]', cmdLab);
    const searchInput = $('[data-cmd-search]', cmdLab);
    const newBtn = $('[data-cmd-new]', cmdLab);
    const layoutBtn = $('[data-cmd-layout]', cmdLab);
    const runBtn = $('[data-cmd-run]', cmdLab);
    const logEl = $('[data-cmd-log]', cmdLab);
    const stateEl = $('[data-cmd-state]', cmdLab);
    const runbarEl = $('[data-cmd-runbar]', cmdLab);
    const runTitleEl = $('[data-cmd-run-title]', cmdLab);
    const runSubEl = $('[data-cmd-run-sub]', cmdLab);
    const runChipEl = $('[data-cmd-run-chip]', cmdLab);

    let commands = EXAMPLE_DEFS.map(buildExample);
    let selectedId = commands.length ? commands[0].id : null;
    let searchQuery = '';
    let newCounter = 1;
    let nameBefore = null;
    let logEntries = [];
    let runActive = false;
    let runToken = 0;
    let runTimer = 0;
    let runCmdId = null;
    let nodeDrag = null;
    let paletteDrag = null;
    let suppressPaletteClickUntil = 0;

    function selectedCommand() {
      return commands.find((item) => item.id === selectedId) || null;
    }
    function nodeDef(node) {
      return NODE_DEFS[node.type] || { label: node.type, val: '', note: '', icon: 'i-command' };
    }
    function nodeValue(node) {
      const def = nodeDef(node);
      return node.value == null ? def.val : node.value;
    }
    function statusLabel(status) {
      if (status === 'queued') return 'ждёт';
      if (status === 'running') return 'выполняется';
      if (status === 'done') return 'готово';
      if (status === 'error') return 'ошибка';
      if (status === 'stopped') return 'остановлено';
      return 'блок';
    }
    function nodeAria(node) {
      const def = nodeDef(node);
      return `${def.label}: ${nodeValue(node)}. ${def.note}. Статус: ${statusLabel(node.status || 'idle')}.`;
    }
    function resetStatuses(command) {
      if (command) command.nodes.forEach((node) => { node.status = 'idle'; });
    }

    function renderCmdState() {
      if (stateEl) stateEl.textContent = `${pluralRu(commands.length, 'команда', 'команды', 'команд')} · демо`;
    }

    function renderCmdList() {
      if (!listEl) return;
      const query = searchQuery.trim().toLowerCase();
      const visible = commands.filter((item) => !query || item.name.toLowerCase().includes(query));
      if (!visible.length) {
        listEl.innerHTML = `<p class="cl-empty">Ничего не нашлось по запросу «${escHtml(shortText(searchQuery, 28))}». Измени поиск или нажми «+ Своя».</p>`;
        return;
      }
      listEl.innerHTML = visible.map((item) => `
        <div class="cl-item${item.id === selectedId ? ' is-selected' : ''}${item.enabled ? '' : ' is-disabled'}" data-cmd-id="${escHtml(item.id)}">
          <button class="cl-pick" type="button" aria-pressed="${item.id === selectedId}">
            <span class="cl-item-name">${escHtml(item.name)}</span>
            <small>${pluralRu(item.nodes.length, 'блок', 'блока', 'блоков')} · ${item.enabled ? 'включена' : 'выключена'}</small>
          </button>
          <button class="cl-toggle" type="button" role="switch" aria-checked="${item.enabled}" aria-label="Включить или выключить команду «${escHtml(item.name)}»" title="${item.enabled ? 'Выключить команду' : 'Включить команду'}"><i></i></button>
        </div>`).join('');
    }

    function setRunbar(state, title, sub, chip) {
      if (!runbarEl) return;
      runbarEl.dataset.state = state;
      if (runTitleEl) runTitleEl.textContent = title;
      if (runSubEl) runSubEl.textContent = sub;
      if (runChipEl) runChipEl.textContent = chip;
    }
    function renderRunbarForCurrent() {
      const current = selectedCommand();
      if (!current) {
        setRunbar('idle', 'Нет команд', 'Нажми «+ Своя», чтобы создать первую.', 'пусто');
        return;
      }
      const count = current.nodes.length;
      if (!current.enabled) {
        setRunbar('idle', 'Команда выключена', 'Включи тумблер слева, чтобы запускать цепочку.', 'выключена');
      } else if (!count) {
        setRunbar('idle', 'Пока пусто', 'Добавь хотя бы один блок из палитры — тогда команду можно запустить.', 'ожидание');
      } else {
        setRunbar('idle', 'Готова к запуску', `«${shortText(current.name, 34)}» · ${pluralRu(count, 'блок', 'блока', 'блоков')} в цепочке.`, 'ожидание');
      }
    }

    function renderLog() {
      if (!logEl) return;
      logEl.innerHTML = logEntries.map((entry) => `<span class="cl-log-line is-${entry.kind || 'info'}">${escHtml(entry.text)}</span>`).join('');
      logEl.scrollTop = logEl.scrollHeight;
    }
    function setLog(text, kind = 'info') {
      logEntries = [{ text, kind }];
      renderLog();
    }
    function pushLog(text, kind = 'info') {
      logEntries.push({ text, kind });
      if (logEntries.length > 12) logEntries.shift();
      renderLog();
    }

    function updateWires() {
      if (!wiresEl || !nodesEl) return;
      const current = selectedCommand();
      if (!current || current.nodes.length < 2) {
        wiresEl.innerHTML = '';
        return;
      }
      const nodeEls = new Map();
      $$('.cl-node', nodesEl).forEach((el) => nodeEls.set(el.dataset.cmdNodeId, el));
      let paths = '';
      for (let index = 0; index < current.nodes.length - 1; index += 1) {
        const from = current.nodes[index];
        const to = current.nodes[index + 1];
        const fromEl = nodeEls.get(from.id);
        const toEl = nodeEls.get(to.id);
        if (!fromEl || !toEl) continue;
        const fromH = fromEl.offsetHeight || 82;
        const toH = toEl.offsetHeight || 82;
        const ax = from.x + NODE_W;
        const ay = from.y + fromH / 2;
        const bx = to.x;
        const by = to.y + toH / 2;
        let d = '';
        if (bx >= ax + 12) {
          const curve = Math.max(24, Math.abs(bx - ax) * 0.38);
          d = `M ${ax.toFixed(1)} ${ay.toFixed(1)} C ${(ax + curve).toFixed(1)} ${ay.toFixed(1)} ${(bx - curve).toFixed(1)} ${by.toFixed(1)} ${bx.toFixed(1)} ${by.toFixed(1)}`;
        } else if (to.y >= from.y + fromH * 0.55) {
          const sx = from.x + NODE_W / 2;
          const sy = from.y + fromH;
          const tx = to.x + NODE_W / 2;
          const ty = to.y;
          const curve = Math.min(58, Math.max(16, (ty - sy) * 0.6));
          d = `M ${sx.toFixed(1)} ${sy.toFixed(1)} C ${sx.toFixed(1)} ${(sy + curve).toFixed(1)} ${tx.toFixed(1)} ${(ty - curve).toFixed(1)} ${tx.toFixed(1)} ${ty.toFixed(1)}`;
        } else if (from.y >= to.y + toH * 0.55) {
          const sx = from.x + NODE_W / 2;
          const sy = from.y;
          const tx = to.x + NODE_W / 2;
          const ty = to.y + toH;
          const curve = Math.min(58, Math.max(16, (sy - ty) * 0.6));
          d = `M ${sx.toFixed(1)} ${sy.toFixed(1)} C ${sx.toFixed(1)} ${(sy - curve).toFixed(1)} ${tx.toFixed(1)} ${(ty + curve).toFixed(1)} ${tx.toFixed(1)} ${ty.toFixed(1)}`;
        } else {
          const sx = from.x + NODE_W / 2;
          const sy = from.y + fromH;
          const tx = to.x + NODE_W / 2;
          const ty = to.y + toH;
          const curve = Math.min(52, Math.max(26, Math.abs(tx - sx) * 0.2));
          d = `M ${sx.toFixed(1)} ${sy.toFixed(1)} C ${sx.toFixed(1)} ${(sy + curve).toFixed(1)} ${tx.toFixed(1)} ${(ty + curve).toFixed(1)} ${tx.toFixed(1)} ${ty.toFixed(1)}`;
        }
        let cls = '';
        if (to.status === 'running' || from.status === 'running') cls = ' is-active';
        else if (from.status === 'done') cls = ' is-done';
        else if (from.status === 'queued') cls = ' is-queued';
        paths += `<path class="cl-wire${cls}" d="${d}" marker-end="url(#cl-wire-arrow)"></path>`;
      }
      wiresEl.innerHTML = `<defs><marker id="cl-wire-arrow" viewBox="0 0 8 8" refX="6.5" refY="4" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0L8 4L0 8Z" fill="rgba(255,255,255,.5)"></path></marker></defs>${paths}`;
    }

    function updateNodeDom(node) {
      if (!nodesEl) return;
      const el = nodesEl.querySelector(`[data-cmd-node-id="${node.id}"]`);
      if (!el) return;
      const status = node.status || 'idle';
      ['idle', 'queued', 'running', 'done', 'error', 'stopped'].forEach((name) => {
        el.classList.toggle(`is-${name}`, name === status);
      });
      const statusEl = el.querySelector('[data-cmd-node-status]');
      if (statusEl) statusEl.textContent = statusLabel(status);
      el.setAttribute('aria-label', nodeAria(node));
    }
    function refreshStatuses() {
      const current = selectedCommand();
      if (!current) return;
      current.nodes.forEach(updateNodeDom);
      updateWires();
    }

    function renderFlow() {
      if (!flowEl || !nodesEl) return;
      const current = selectedCommand();
      if (!current) {
        flowEl.setAttribute('aria-label', 'Схема команды');
        nodesEl.innerHTML = '';
        updateWires();
        return;
      }
      if (!current.nodes.length) {
        flowEl.setAttribute('aria-label', `Схема команды «${current.name}»: пусто`);
        nodesEl.innerHTML = '<p class="cl-empty-flow">В команде пока нет блоков. Нажми на блок в палитре выше или перетащи его сюда.</p>';
        updateWires();
        return;
      }
      flowEl.setAttribute('aria-label', `Схема команды «${current.name}»: ${pluralRu(current.nodes.length, 'блок', 'блока', 'блоков')}. Блоки можно перетаскивать.`);
      nodesEl.innerHTML = current.nodes.map((node) => {
        const def = nodeDef(node);
        const value = nodeValue(node);
        const status = node.status || 'idle';
        return `<div class="cl-node type-${escHtml(node.type)} is-${escHtml(status)}" role="group" tabindex="0" data-cmd-node-id="${escHtml(node.id)}" style="left:${Math.round(node.x)}px;top:${Math.round(node.y)}px" aria-label="${escHtml(nodeAria(node))}">
          <button class="cl-node-del" type="button" aria-label="Удалить блок «${escHtml(def.label)}»" title="Удалить блок">×</button>
          <i><svg class="ic" aria-hidden="true"><use href="#${def.icon}"></use></svg>${escHtml(def.label)}</i>
          <b title="${escHtml(value)}">${escHtml(value)}</b>
          <span class="cl-node-status"><span class="cl-node-dot" aria-hidden="true"></span><span data-cmd-node-status>${escHtml(statusLabel(status))}</span></span>
        </div>`;
      }).join('');
      updateWires();
    }

    function renderPalette() {
      if (!paletteEl) return;
      paletteEl.innerHTML = '<span class="cl-palette-label">Добавить блок</span>' + BLOCK_TYPES.map((type) => {
        const def = NODE_DEFS[type];
        return `<button class="cl-pal-btn type-${escHtml(type)}" type="button" data-cmd-pal-type="${escHtml(type)}" title="${escHtml(def.note)}"><svg class="ic" aria-hidden="true"><use href="#${def.icon}"></use></svg>${escHtml(def.label)}</button>`;
      }).join('');
    }
    function updatePaletteState() {
      if (!paletteEl) return;
      const current = selectedCommand();
      const full = !current || current.nodes.length >= MAX_NODES;
      $$('.cl-pal-btn', paletteEl).forEach((btn) => {
        const def = NODE_DEFS[btn.dataset.cmdPalType];
        btn.disabled = full;
        btn.title = full ? `В витрине максимум ${MAX_NODES} блоков в одной команде` : (def ? def.note : '');
      });
    }

    function renderCmds(options = {}) {
      renderCmdState();
      renderCmdList();
      const current = selectedCommand();
      if (nameInput && document.activeElement !== nameInput) nameInput.value = current ? current.name : '';
      renderFlow();
      updatePaletteState();
      if (!runActive && options.keepBar !== true) renderRunbarForCurrent();
    }

    function setRunButton(active) {
      if (runBtn) {
        runBtn.classList.toggle('is-running', active);
        runBtn.textContent = active ? '■ Остановить' : '▶ Запустить';
        runBtn.setAttribute('aria-label', active ? 'Остановить выполнение команды' : 'Запустить выбранную команду');
      }
      if (flowEl) flowEl.classList.toggle('is-running', active);
    }

    function stopRun(options = {}) {
      const wasActive = runActive;
      runToken += 1;
      window.clearTimeout(runTimer);
      runTimer = 0;
      runActive = false;
      runCmdId = null;
      setRunButton(false);
      const current = selectedCommand();
      if (wasActive) {
        if (options.markStopped) {
          if (current) current.nodes.forEach((node) => {
            if (node.status === 'running') node.status = 'stopped';
            else if (node.status === 'queued') node.status = 'idle';
          });
          logEntries.forEach((entry) => {
            if (entry.kind === 'run') {
              entry.kind = 'stopped';
              entry.text = entry.text.replace('выполняется…', 'остановлено');
            }
          });
        } else if (current) {
          resetStatuses(current);
        }
        refreshStatuses();
        renderLog();
      } else if (options.resetStatuses && current) {
        resetStatuses(current);
        refreshStatuses();
      }
      if (options.bar !== false) {
        if (wasActive && options.markStopped) {
          const total = current ? current.nodes.length : 0;
          const done = current ? current.nodes.filter((node) => node.status === 'done').length : 0;
          setRunbar('stopped', 'Выполнение остановлено', `Пройдено шагов: ${done} из ${total}. Можно запустить снова.`, 'стоп');
        } else {
          renderRunbarForCurrent();
        }
      }
      if (wasActive && options.markStopped) {
        pushLog(options.log || 'Выполнение остановлено пользователем.', 'stopped');
      } else if (options.log) {
        pushLog(options.log, options.logKind || 'stopped');
      }
      return wasActive;
    }

    function startRun(current) {
      if (!current) return;
      if (!current.enabled) {
        setRunbar('error', 'Команда выключена', 'Включи тумблер слева — без этого запуск недоступен.', 'ошибка');
        setLog(`Команда «${current.name}» выключена. Включи тумблер слева и попробуй снова.`, 'error');
        showToast('Сначала включи команду тумблером слева.');
        return;
      }
      if (!current.nodes.length) {
        setRunbar('error', 'Нечего запускать', 'В цепочке нет блоков — добавь хотя бы один из палитры.', 'ошибка');
        setLog('В цепочке нет блоков. Добавь хотя бы один блок через палитру над холстом.', 'error');
        showToast('Добавь блок, чтобы запустить команду.');
        return;
      }
      current.nodes.forEach((node) => { node.status = 'queued'; });
      runActive = true;
      runCmdId = current.id;
      const token = ++runToken;
      setRunButton(true);
      refreshStatuses();
      const total = current.nodes.length;
      setRunbar('running', 'Выполняется', `«${current.name}» · шаг 0 из ${total}.`, 'выполняется');
      logEntries = [{ text: `▶ Запуск «${current.name}» · ${pluralRu(total, 'шаг', 'шага', 'шагов')}`, kind: 'run' }];
      renderLog();
      runTimer = window.setTimeout(() => runStep(token, 0), reduceMotion ? 80 : 260);
    }

    function runStep(token, index) {
      if (token !== runToken || !runActive) return;
      const current = commands.find((item) => item.id === runCmdId);
      if (!current || index >= current.nodes.length) {
        finishRun(token);
        return;
      }
      const total = current.nodes.length;
      const node = current.nodes[index];
      const def = nodeDef(node);
      const value = nodeValue(node);
      node.status = 'running';
      refreshStatuses();
      setRunbar('running', 'Выполняется', `«${current.name}» · шаг ${index + 1} из ${total}: «${def.label}»`, `шаг ${index + 1}/${total}`);
      const entry = { text: `Шаг ${index + 1}/${total} · «${def.label}» — выполняется…`, kind: 'run' };
      logEntries.push(entry);
      if (logEntries.length > 12) logEntries.shift();
      renderLog();
      runTimer = window.setTimeout(() => {
        if (token !== runToken || !runActive) return;
        const live = commands.find((item) => item.id === runCmdId);
        if (!live || live.nodes[index] !== node) return;
        node.status = 'done';
        entry.kind = 'done';
        entry.text = `Шаг ${index + 1}/${total} · «${def.label}» — готово · ${value}`;
        refreshStatuses();
        renderLog();
        setRunbar('running', 'Выполняется', `«${live.name}» · шаг ${index + 1} из ${total} готов · ${value}`, `шаг ${index + 1}/${total}`);
        runTimer = window.setTimeout(() => runStep(token, index + 1), reduceMotion ? 90 : 230);
      }, reduceMotion ? 320 : 700);
    }

    function finishRun(token) {
      if (token !== runToken) return;
      const live = commands.find((item) => item.id === runCmdId);
      const name = live ? live.name : 'Команда';
      const total = live ? live.nodes.length : 0;
      runActive = false;
      runCmdId = null;
      runTimer = 0;
      setRunButton(false);
      const totalWord = pluralRu(total, 'шаг', 'шага', 'шагов');
      setRunbar('done', 'Команда выполнена', `«${name}» · ${totalWord} пройдено. В приложении блоки выполнили бы реальные действия.`, 'готово');
      pushLog(`Готово: «${name}» прошла ${totalWord}.`, 'done');
      showToast('Команда выполнена в демо.');
    }

    function selectCommand(id) {
      if (id === selectedId) return;
      if (runActive) stopRun({ bar: false });
      const old = selectedCommand();
      if (old) resetStatuses(old);
      selectedId = id;
      const current = selectedCommand();
      if (current) resetStatuses(current);
      renderCmds();
      if (current) {
        setLog(`Выбран пример «${current.name}» · ${pluralRu(current.nodes.length, 'блок', 'блока', 'блоков')}. Блоки можно перетаскивать, добавлять из палитры и запускать.`, 'info');
      } else {
        setLog('Выбери пример слева.', 'info');
      }
      renderRunbarForCurrent();
    }

    function addNode(type, at) {
      const def = NODE_DEFS[type];
      const current = selectedCommand();
      if (!def || !current) return null;
      if (runActive) stopRun({ bar: false });
      if (current.nodes.length >= MAX_NODES) {
        setRunbar('error', 'Достигнут лимит', `В витрине — не больше ${MAX_NODES} блоков в одной команде. Удали лишний блок, чтобы добавить новый.`, 'лимит');
        setLog(`В витрине максимум ${MAX_NODES} блоков в цепочке. Удали один блок, чтобы добавить новый.`, 'error');
        return null;
      }
      const node = makeNode(type);
      const positions = defaultPositions(current.nodes.length + 1);
      const fallback = positions[positions.length - 1] || { x: EDGE_PAD, y: EDGE_PAD };
      let nextX = fallback.x;
      let nextY = fallback.y;
      if (at && Number.isFinite(at.x) && Number.isFinite(at.y)) {
        nextX = clamp(at.x, EDGE_PAD, STAGE_W - NODE_W - EDGE_PAD);
        nextY = clamp(at.y, EDGE_PAD, STAGE_H - 86 - EDGE_PAD);
      }
      node.x = Math.round(nextX);
      node.y = Math.round(nextY);
      current.nodes.push(node);
      current.nodes.forEach((item) => { item.status = 'idle'; });
      renderCmds();
      setLog(`Добавлен блок «${def.label}» · ${node.value}. ${capitalize(def.note)}.`, 'info');
      const nodeEl = nodesEl && nodesEl.querySelector(`[data-cmd-node-id="${node.id}"]`);
      if (nodeEl) nodeEl.focus({ preventScroll: true });
      showToast(`Блок «${def.label}» добавлен в цепочку.`);
      return node;
    }

    function removeNode(id) {
      const current = selectedCommand();
      if (!current) return;
      const index = current.nodes.findIndex((node) => node.id === id);
      if (index < 0) return;
      const def = nodeDef(current.nodes[index]);
      if (runActive) stopRun({ bar: false });
      current.nodes.splice(index, 1);
      current.nodes.forEach((node) => { node.status = 'idle'; });
      renderCmds();
      setLog(`Блок «${def.label}» удалён. В цепочке ${pluralRu(current.nodes.length, 'блок', 'блока', 'блоков')}.`, 'info');
      const nextFocus = nodesEl && (nodesEl.querySelector('.cl-node') || paletteEl && paletteEl.querySelector('.cl-pal-btn'));
      if (nextFocus) nextFocus.focus({ preventScroll: true });
      showToast(`Блок «${def.label}» удалён.`);
    }

    function moveNodeBy(node, el, dx, dy) {
      const width = el.offsetWidth || NODE_W;
      const height = el.offsetHeight || 82;
      node.x = clamp(node.x + dx, EDGE_PAD, Math.max(EDGE_PAD, STAGE_W - width - EDGE_PAD));
      node.y = clamp(node.y + dy, EDGE_PAD, Math.max(EDGE_PAD, STAGE_H - height - EDGE_PAD));
      node.x = Math.round(node.x);
      node.y = Math.round(node.y);
      el.style.left = `${node.x}px`;
      el.style.top = `${node.y}px`;
      updateWires();
    }

    function onNodePointerDown(event) {
      if (event.pointerType === 'mouse' && event.button !== 0) return;
      const target = event.target instanceof Element ? event.target : null;
      if (!target || target.closest('.cl-node-del')) return;
      const el = target.closest('.cl-node');
      if (!el || !nodesEl || !nodesEl.contains(el)) return;
      const current = selectedCommand();
      if (!current) return;
      const node = current.nodes.find((item) => item.id === el.dataset.cmdNodeId);
      if (!node) return;
      nodeDrag = {
        pointerId: event.pointerId,
        nodeId: node.id,
        el,
        startClientX: event.clientX,
        startClientY: event.clientY,
        startX: node.x,
        startY: node.y,
        moved: false,
      };
      try { el.setPointerCapture(event.pointerId); } catch (error) { /* ignore */ }
      el.focus({ preventScroll: true });
      event.preventDefault();
    }

    function onNodePointerMove(event) {
      if (!nodeDrag || event.pointerId !== nodeDrag.pointerId) return;
      const current = selectedCommand();
      if (!current) return;
      const node = current.nodes.find((item) => item.id === nodeDrag.nodeId);
      if (!node) return;
      const dx = event.clientX - nodeDrag.startClientX;
      const dy = event.clientY - nodeDrag.startClientY;
      if (!nodeDrag.moved && Math.hypot(dx, dy) < 4) return;
      if (!nodeDrag.moved) {
        nodeDrag.moved = true;
        if (runActive) stopRun({ bar: false });
        nodeDrag.el.classList.add('is-dragging');
        if (flowEl) flowEl.classList.add('is-dragging');
      }
      const width = nodeDrag.el.offsetWidth || NODE_W;
      const height = nodeDrag.el.offsetHeight || 82;
      node.x = Math.round(clamp(nodeDrag.startX + dx, EDGE_PAD, Math.max(EDGE_PAD, STAGE_W - width - EDGE_PAD)));
      node.y = Math.round(clamp(nodeDrag.startY + dy, EDGE_PAD, Math.max(EDGE_PAD, STAGE_H - height - EDGE_PAD)));
      nodeDrag.el.style.left = `${node.x}px`;
      nodeDrag.el.style.top = `${node.y}px`;
      updateWires();
      if (event.cancelable) event.preventDefault();
    }

    function onNodePointerEnd(event) {
      if (!nodeDrag || event.pointerId !== nodeDrag.pointerId) return;
      const drag = nodeDrag;
      nodeDrag = null;
      try { drag.el.releasePointerCapture(drag.pointerId); } catch (error) { /* ignore */ }
      drag.el.classList.remove('is-dragging');
      if (flowEl) flowEl.classList.remove('is-dragging');
      const current = selectedCommand();
      const node = current && current.nodes.find((item) => item.id === drag.nodeId);
      if (!node) return;
      const def = nodeDef(node);
      if (!drag.moved) {
        if (!runActive) {
          renderRunbarForCurrent();
          setLog(`Блок «${def.label}» · ${nodeValue(node)}. Потяни его, чтобы переместить, или нажми ×, чтобы удалить.`, 'info');
        } else {
          setLog(`Блок «${def.label}» сейчас ${statusLabel(node.status || 'idle')}. Дождись окончания или останови выполнение.`, 'info');
        }
        return;
      }
      renderRunbarForCurrent();
      setLog(`Блок «${def.label}» перемещён в точку ${Math.round(node.x)}, ${Math.round(node.y)}. Связи перестроены.`, 'info');
    }

    function endPaletteDrag(event, cancelled) {
      if (!paletteDrag || event.pointerId !== paletteDrag.pointerId) return;
      const drag = paletteDrag;
      paletteDrag = null;
      try { drag.btn.releasePointerCapture(drag.pointerId); } catch (error) { /* ignore */ }
      drag.btn.classList.remove('is-drag-source');
      if (drag.ghost) drag.ghost.remove();
      document.body.classList.remove('cl-palette-dragging');
      if (flowEl) flowEl.classList.remove('is-drop-target');
      if (!drag.moved) return;
      suppressPaletteClickUntil = Date.now() + 350;
      if (cancelled) return;
      const rect = flowEl ? flowEl.getBoundingClientRect() : null;
      const inside = rect && event.clientX >= rect.left && event.clientX <= rect.right && event.clientY >= rect.top && event.clientY <= rect.bottom;
      if (!inside) {
        const def = NODE_DEFS[drag.type];
        if (!runActive) setLog(`Блок «${def.label}» не добавлен: отпусти его на холсте.`, 'info');
        return;
      }
      const x = event.clientX - rect.left - NODE_W / 2;
      const y = event.clientY - rect.top - 32;
      addNode(drag.type, { x, y });
    }

    function onPalettePointerDown(event) {
      if (event.pointerType === 'mouse' && event.button !== 0) return;
      const target = event.target instanceof Element ? event.target : null;
      const btn = target && target.closest('[data-cmd-pal-type]');
      if (!btn || btn.disabled) return;
      paletteDrag = {
        pointerId: event.pointerId,
        btn,
        type: btn.dataset.cmdPalType,
        startClientX: event.clientX,
        startClientY: event.clientY,
        moved: false,
        ghost: null,
      };
      try { btn.setPointerCapture(event.pointerId); } catch (error) { /* ignore */ }
    }

    function onPalettePointerMove(event) {
      if (!paletteDrag || event.pointerId !== paletteDrag.pointerId) return;
      const dx = event.clientX - paletteDrag.startClientX;
      const dy = event.clientY - paletteDrag.startClientY;
      if (!paletteDrag.moved && Math.hypot(dx, dy) < 5) return;
      if (!paletteDrag.moved) {
        paletteDrag.moved = true;
        const def = NODE_DEFS[paletteDrag.type];
        const ghost = document.createElement('div');
        ghost.className = `cl-drag-ghost type-${paletteDrag.type}`;
        ghost.innerHTML = `<svg class="ic" aria-hidden="true"><use href="#${def.icon}"></use></svg><span>${escHtml(def.label)}</span>`;
        document.body.appendChild(ghost);
        paletteDrag.ghost = ghost;
        paletteDrag.btn.classList.add('is-drag-source');
        document.body.classList.add('cl-palette-dragging');
      }
      if (paletteDrag.ghost) {
        paletteDrag.ghost.style.left = `${event.clientX}px`;
        paletteDrag.ghost.style.top = `${event.clientY}px`;
      }
      if (flowEl) {
        const rect = flowEl.getBoundingClientRect();
        const inside = event.clientX >= rect.left && event.clientX <= rect.right && event.clientY >= rect.top && event.clientY <= rect.bottom;
        flowEl.classList.toggle('is-drop-target', inside);
      }
      if (event.cancelable) event.preventDefault();
    }

    renderPalette();
    renderCmds();
    setRunButton(false);
    const firstCommand = selectedCommand();
    if (firstCommand) {
      setLog(`Пример «${firstCommand.name}» · ${pluralRu(firstCommand.nodes.length, 'блок', 'блока', 'блоков')}. Тяни блоки по холсту, добавляй новые из палитры и нажимай «Запустить».`, 'info');
    }

    if (searchInput) {
      searchInput.addEventListener('input', () => {
        searchQuery = searchInput.value;
        renderCmdList();
      });
    }
    if (newBtn) {
      newBtn.addEventListener('click', () => {
        if (runActive) stopRun({ bar: false });
        const old = selectedCommand();
        if (old) resetStatuses(old);
        const name = `Своя команда ${newCounter++}`;
        const id = `custom-${newCounter}-${Date.now().toString(36)}`;
        const nodes = [makeNode('start'), makeNode('msg'), makeNode('notify')];
        const positions = defaultPositions(nodes.length);
        nodes.forEach((node, index) => {
          node.x = positions[index].x;
          node.y = positions[index].y;
        });
        commands.unshift({ id, name, enabled: true, nodes });
        selectedId = id;
        searchQuery = '';
        if (searchInput) searchInput.value = '';
        renderCmds();
        setLog(`Создана команда «${name}» с тремя блоками. Переименуй её в поле «Команда» или добавь новые блоки.`, 'info');
        showToast('Своя команда добавлена в список.');
        if (nameInput) {
          nameInput.focus();
          nameInput.select();
        }
      });
    }
    if (listEl) {
      listEl.addEventListener('click', (event) => {
        if (!(event.target instanceof Element)) return;
        const item = event.target.closest('.cl-item');
        if (!item) return;
        const id = item.dataset.cmdId;
        const command = commands.find((entry) => entry.id === id);
        if (!command) return;
        if (event.target.closest('.cl-toggle')) {
          if (runActive && runCmdId === id) stopRun({ bar: false });
          command.enabled = !command.enabled;
          renderCmdList();
          const current = selectedCommand();
          const text = `Команда «${command.name}» ${command.enabled ? 'включена' : 'выключена'}.${command.enabled ? ' Теперь её можно запустить.' : ' В выключенном виде она не выполняется.'}`;
          if (!runActive) {
            if (current && current.id === command.id) {
              setLog(text, command.enabled ? 'info' : 'error');
            } else {
              pushLog(text, command.enabled ? 'info' : 'error');
            }
            renderRunbarForCurrent();
          } else {
            pushLog(text, 'info');
          }
          showToast(`Команда «${shortText(command.name, 32)}» ${command.enabled ? 'включена' : 'выключена'}.`);
          return;
        }
        if (event.target.closest('.cl-pick')) {
          selectCommand(id);
          const picked = listEl.querySelector(`.cl-item[data-cmd-id="${id}"] .cl-pick`);
          if (picked) picked.focus({ preventScroll: true });
        }
      });
    }

    if (nameInput) {
      nameInput.addEventListener('focus', () => { nameBefore = nameInput.value; });
      nameInput.addEventListener('input', () => {
        const current = selectedCommand();
        if (!current) return;
        current.name = nameInput.value;
        renderCmdList();
        if (flowEl) flowEl.setAttribute('aria-label', `Схема команды «${current.name || 'Без названия'}»: ${pluralRu(current.nodes.length, 'блок', 'блока', 'блоков')}. Блоки можно перетаскивать.`);
        if (!runActive) renderRunbarForCurrent();
      });
      nameInput.addEventListener('change', () => {
        const current = selectedCommand();
        if (!current) return;
        const before = nameBefore == null ? current.name : nameBefore;
        let next = nameInput.value.replace(/\s+/g, ' ').trim();
        if (!next) next = 'Без названия';
        nameInput.value = next;
        const changed = next !== before;
        current.name = next;
        renderCmdList();
        if (flowEl) flowEl.setAttribute('aria-label', `Схема команды «${next}»: ${pluralRu(current.nodes.length, 'блок', 'блока', 'блоков')}. Блоки можно перетаскивать.`);
        if (changed) {
          const text = `Команда переименована: «${before || 'Без названия'}» → «${next}».`;
          if (!runActive) {
            renderRunbarForCurrent();
            setLog(text, 'info');
          } else {
            pushLog(text, 'info');
          }
          showToast(`Команда переименована в «${shortText(next, 36)}».`);
        }
        nameBefore = next;
      });
      nameInput.addEventListener('keydown', (event) => {
        if (event.key === 'Enter') {
          event.preventDefault();
          nameInput.blur();
        }
      });
    }

    if (layoutBtn) {
      layoutBtn.addEventListener('click', () => {
        if (runActive) stopRun({ bar: false });
        const current = selectedCommand();
        if (!current) return;
        current.nodes.forEach((node) => { node.status = 'idle'; });
        const positions = defaultPositions(current.nodes.length);
        current.nodes.forEach((node, index) => {
          node.x = positions[index].x;
          node.y = positions[index].y;
          const el = nodesEl && nodesEl.querySelector(`[data-cmd-node-id="${node.id}"]`);
          if (el) {
            el.style.left = `${node.x}px`;
            el.style.top = `${node.y}px`;
          }
        });
        refreshStatuses();
        renderRunbarForCurrent();
        if (current.nodes.length) {
          setLog(`Блоки выровнены по схеме: ${pluralRu(current.nodes.length, 'блок', 'блока', 'блоков')} в порядке цепочки.`, 'info');
        } else {
          setLog('В команде пока нет блоков — сначала добавь хотя бы один из палитры.', 'info');
        }
        showToast('Блоки выровнены.');
      });
    }
    if (runBtn) {
      runBtn.addEventListener('click', () => {
        if (runActive) {
          stopRun({ markStopped: true });
          showToast('Выполнение остановлено.');
          return;
        }
        startRun(selectedCommand());
      });
    }

    if (paletteEl) {
      paletteEl.addEventListener('pointerdown', onPalettePointerDown);
      paletteEl.addEventListener('click', (event) => {
        if (Date.now() < suppressPaletteClickUntil) {
          event.preventDefault();
          return;
        }
        const target = event.target instanceof Element ? event.target : null;
        const btn = target && target.closest('[data-cmd-pal-type]');
        if (!btn || btn.disabled) return;
        addNode(btn.dataset.cmdPalType);
      });
    }
    if (nodesEl) {
      nodesEl.addEventListener('pointerdown', onNodePointerDown);
      nodesEl.addEventListener('click', (event) => {
        const target = event.target instanceof Element ? event.target : null;
        if (!target) return;
        const del = target.closest('.cl-node-del');
        if (del) {
          const nodeEl = del.closest('.cl-node');
          if (nodeEl) {
            event.preventDefault();
            event.stopPropagation();
            removeNode(nodeEl.dataset.cmdNodeId);
          }
          return;
        }
        if (target.closest('.cl-node')) event.stopPropagation();
      });
      nodesEl.addEventListener('keydown', (event) => {
        const target = event.target instanceof Element ? event.target : null;
        if (!target || target.closest('.cl-node-del')) return;
        const nodeEl = target.closest('.cl-node');
        if (!nodeEl) return;
        const current = selectedCommand();
        if (!current) return;
        const node = current.nodes.find((item) => item.id === nodeEl.dataset.cmdNodeId);
        if (!node) return;
        if (event.key === 'Delete' || event.key === 'Backspace') {
          event.preventDefault();
          removeNode(node.id);
          return;
        }
        const step = event.shiftKey ? 24 : 8;
        let dx = 0;
        let dy = 0;
        if (event.key === 'ArrowLeft') dx = -step;
        else if (event.key === 'ArrowRight') dx = step;
        else if (event.key === 'ArrowUp') dy = -step;
        else if (event.key === 'ArrowDown') dy = step;
        else return;
        event.preventDefault();
        if (runActive) stopRun({ bar: false });
        node.status = 'idle';
        moveNodeBy(node, nodeEl, dx, dy);
        renderRunbarForCurrent();
        const def = nodeDef(node);
        setLog(`Блок «${def.label}» сдвинут: ${node.x}, ${node.y}.`, 'info');
      });
    }
    window.addEventListener('pointermove', onNodePointerMove, { passive: false });
    window.addEventListener('pointerup', onNodePointerEnd);
    window.addEventListener('pointercancel', onNodePointerEnd);
    window.addEventListener('pointermove', onPalettePointerMove, { passive: false });
    window.addEventListener('pointerup', (event) => endPaletteDrag(event, false));
    window.addEventListener('pointercancel', (event) => endPaletteDrag(event, true));

    renderLog();
  }

  /* ── Voice lab ──────────────────────────────────────────── */
  const voiceLab = $('[data-voice-lab]');
  if (voiceLab) {
    const VD_VOICES = [
      { name: 'Kseniya', ver: 'v5', key: 'sil-kseniya', sample: 'assets/voices/kseniya.mp3', phrase: 'Привет! Я Астра.', gender: 'f', pitch: 1.03, defaultFav: true, wave: [76, 79, 95, 46, 26, 20, 18, 15, 14, 15, 15, 15, 14, 15, 16, 35, 97, 100, 67, 39, 52, 30, 22, 16] },
      { name: 'Aidar', ver: 'v5', key: 'sil-aidar', sample: 'assets/voices/aidar.mp3', phrase: 'Привет! Я Астра.', gender: 'm', pitch: 0.86, wave: [93, 100, 89, 73, 27, 27, 17, 13, 12, 13, 12, 13, 13, 13, 31, 84, 89, 94, 40, 45, 52, 27, 15, 13] },
      { name: 'Eugene', ver: 'v5', key: 'sil-eugene', sample: 'assets/voices/eugene.mp3', phrase: 'Привет! Я Астра.', gender: 'm', pitch: 0.9, wave: [43, 82, 96, 49, 13, 11, 11, 11, 11, 11, 11, 11, 11, 11, 11, 24, 66, 100, 93, 34, 32, 29, 12, 10] },
      { name: 'Зара', ver: 'v5', key: 'sil-zara', sample: 'assets/voices/zara.mp3', phrase: 'Привет! Я Астра.', gender: 'f', pitch: 1.0, defaultFav: true, wave: [16, 59, 93, 76, 76, 92, 30, 22, 63, 100, 96, 82, 67, 44, 42, 17, 57, 70, 67, 33, 14, 11, 11, 10] },
      { name: 'Айгуль', ver: 'v5', key: 'sil-aigul', sample: 'assets/voices/aigul.mp3', phrase: 'Привет! Я Астра.', gender: 'f', pitch: 1.02, wave: [21, 61, 94, 85, 71, 100, 70, 18, 13, 43, 81, 100, 92, 63, 77, 51, 17, 48, 60, 46, 18, 11, 11, 11] },
      { name: 'Альфия', ver: 'v5', key: 'sil-alfia', sample: 'assets/voices/alfia.mp3', phrase: 'Привет! Я Астра.', gender: 'f', pitch: 1.06, wave: [15, 40, 90, 76, 78, 100, 36, 18, 15, 62, 100, 95, 87, 68, 43, 23, 21, 46, 57, 36, 15, 11, 10, 10] },
      { name: 'Дмитрий', ver: 'v4', key: 'sil-dmitriy', sample: 'assets/voices/dmitriy.mp3', phrase: 'Привет! Я Астра.', gender: 'm', pitch: 0.82, wave: [21, 53, 72, 67, 80, 100, 27, 26, 19, 80, 94, 80, 76, 68, 70, 14, 63, 50, 56, 34, 16, 12, 11, 11] },
      { name: 'Вика', ver: 'v4', key: 'sil-vika', sample: 'assets/voices/vika.mp3', phrase: 'Привет! Я Астра.', gender: 'f', pitch: 1.09, defaultFav: true, wave: [15, 56, 90, 92, 74, 100, 59, 27, 53, 76, 96, 99, 87, 54, 37, 16, 38, 49, 49, 38, 20, 12, 11, 10] },
    ];
    const VD_FAV_KEY = 'astra_voice_favs';
    const gridEl = $('[data-vd-grid]', voiceLab);
    const moreWrap = $('[data-vd-more]', voiceLab);
    const moreList = $('[data-vd-more-list]', voiceLab);
    const emptyEl = $('[data-vd-empty]', voiceLab);
    const countEl = $('[data-vd-fav-count]', voiceLab);
    const stateEl = $('[data-vd-state]', voiceLab);
    const statusEl = $('[data-vd-status]', voiceLab);
    const sayBtn = $('[data-vd-say]', voiceLab);
    const sayForm = $('[data-vd-form]', voiceLab);
    const phraseInput = $('#vdPhrase', voiceLab);
    const waveEl = $('[data-vd-wave]', voiceLab);
    const progressEl = $('[data-vd-progress]', voiceLab);
    const rateInput = $('[data-vd-range]', voiceLab);
    const rateOut = $('[data-vd-rate]', voiceLab);
    const livelyCb = $('[data-vd-lively]', voiceLab);
    const fillerCb = $('[data-vd-filler]', voiceLab);
    const styleEl = $('[data-vd-style]', voiceLab);
    const audio = new Audio();
    audio.preload = 'auto';
    let speechToken = 0;
    let rafId = 0;
    let playState = null;
    let favs = loadFavorites();
    let activeVoice = null;

    function metaOf(name) { return VD_VOICES.find((v) => v.name === name) || null; }
    function favList() { return VD_VOICES.filter((v) => favs.has(v.name)); }
    function activeMeta() { return metaOf(activeVoice) || favList()[0] || null; }
    function clamp(n, min, max) { return Math.max(min, Math.min(max, n)); }
    function fmtRate(value) {
      const n = Number(value);
      return `${n > 0 ? '+' : ''}${n}%`;
    }
    function playbackRate() {
      return clamp(1 + (rateInput ? Number(rateInput.value) : 0) / 100, 0.5, 2);
    }
    function shortText(text, max = 40) {
      const value = String(text || '').replace(/\s+/g, ' ').trim();
      return value.length > max ? `${value.slice(0, max - 1)}…` : value;
    }
    function normalizePhrase(text) {
      return String(text || '').toLowerCase().replace(/ё/g, 'е').replace(/[^a-zа-я0-9]+/gi, ' ').trim();
    }
    function styleSummary() {
      const rate = rateInput ? Number(rateInput.value) : 0;
      const bits = [rate === 0 ? 'скорость 0%' : `скорость ${fmtRate(rate)}`];
      bits.push(livelyCb && livelyCb.checked ? 'живой тон' : 'спокойный тон');
      bits.push(fillerCb && fillerCb.checked ? 'с «секунду, сэр»' : 'без фирменной фразы');
      return bits.join(', ');
    }
    function updateStyleUI() {
      if (rateOut && rateInput) rateOut.textContent = fmtRate(rateInput.value);
      if (styleEl) styleEl.textContent = `Стиль: ${styleSummary()}.`;
    }
    function loadFavorites() {
      try {
        const raw = JSON.parse(localStorage.getItem(VD_FAV_KEY) || 'null');
        if (Array.isArray(raw)) {
          return new Set(VD_VOICES.filter((v) => raw.includes(v.key) || raw.includes(v.name)).map((v) => v.name));
        }
      } catch (e) { /* localStorage может быть недоступен */ }
      return new Set(VD_VOICES.filter((v) => v.defaultFav).map((v) => v.name));
    }
    function saveFavorites() {
      try { localStorage.setItem(VD_FAV_KEY, JSON.stringify(favList().map((v) => v.key))); } catch (e) { /* ignore */ }
    }

    function renderWave(meta, progress = 0) {
      if (!waveEl) return;
      const wave = meta && meta.wave ? meta.wave : [];
      waveEl.innerHTML = wave.map((h) => `<i style="--h:${h}"></i>`).join('');
      setWaveProgress(progress, false);
    }
    function setWaveProgress(progress, live) {
      const p = clamp(Number.isFinite(progress) ? progress : 0, 0, 1);
      if (progressEl) progressEl.style.width = `${(p * 100).toFixed(1)}%`;
      if (!waveEl) return;
      const bars = waveEl.children;
      const activeCount = Math.ceil(p * bars.length);
      for (let i = 0; i < bars.length; i++) {
        bars[i].classList.toggle('is-played', i < activeCount);
        bars[i].classList.toggle('is-current', !!live && p > 0 && p < 1 && i === Math.min(activeCount - 1, bars.length - 1));
      }
    }
    function audioProgress() {
      const duration = Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : 0;
      return duration ? clamp(audio.currentTime / duration, 0, 1) : 0;
    }
    function speechProgress(state) {
      if (!state) return 0;
      return clamp((performance.now() - state.startedAt) / state.durationMs, 0, 0.96);
    }
    function startProgressLoop(token) {
      cancelAnimationFrame(rafId);
      const tick = () => {
        if (!playState || playState.token !== token || playState.paused) return;
        const p = playState.kind === 'speech' ? speechProgress(playState) : audioProgress();
        setWaveProgress(p, true);
        rafId = requestAnimationFrame(tick);
      };
      rafId = requestAnimationFrame(tick);
    }
    function cancelSpeech() {
      if (!('speechSynthesis' in window)) return;
      try { window.speechSynthesis.cancel(); } catch (e) { /* ignore */ }
    }
    function resetAudio() {
      try { audio.pause(); audio.currentTime = 0; } catch (e) { /* ignore */ }
    }
    function syncTransportUI() {
      const state = playState;
      const playing = !!(state && !state.paused);
      voiceLab.classList.toggle('is-speaking', playing);
      const audioName = state && state.kind !== 'speech' ? state.name : '';
      $$('.vd-voice', voiceLab).forEach((article) => {
        const name = article.dataset.vdVoice;
        const playingThis = playing && audioName === name;
        article.classList.toggle('is-playing', playingThis);
        const hear = $('[data-vd-hear]', article);
        if (hear) {
          hear.setAttribute('aria-label', playingThis ? `Пауза: образец голоса ${name}` : `Послушать образец голоса ${name}`);
          hear.title = playingThis ? 'Пауза' : 'Послушать образец';
        }
      });
      if (sayBtn) sayBtn.textContent = playing && state && state.trigger === 'say' ? 'Остановить' : 'Сказать';
      if (stateEl) {
        const mode = state && state.speech ? 'голос браузера' : 'silero';
        stateEl.textContent = playing ? `играет · ${mode}` : (state && state.paused ? `пауза · ${mode}` : 'готов · локальный синтез');
      }
    }
    function applyActiveUI() {
      $$('.vd-voice', voiceLab).forEach((article) => {
        const on = article.dataset.vdVoice === activeVoice;
        article.classList.toggle('is-active', on);
        const pick = $('.vd-pick', article);
        if (pick) pick.setAttribute('aria-pressed', String(on));
      });
    }
    function bindCards() {
      if (!gridEl) return;
      $$('.vd-voice', gridEl).forEach((article) => {
        const name = article.dataset.vdVoice;
        const pick = $('.vd-pick', article);
        const fav = $('[data-vd-fav]', article);
        const hear = $('[data-vd-hear]', article);
        pick?.addEventListener('click', () => {
          if (name === activeVoice && !playState) {
            showToast(`Голос ${name} уже выбран. Нажми ▶, чтобы послушать.`);
            return;
          }
          selectVoice(name, { toast: true });
        });
        fav?.addEventListener('click', () => removeFavorite(name));
        hear?.addEventListener('click', () => toggleSample(name));
      });
      $$('[data-vd-add]', moreList || voiceLab).forEach((btn) => {
        btn.addEventListener('click', () => addFavorite(btn.dataset.vdAdd));
      });
    }
    function focusCard(name) {
      if (!gridEl) return;
      const safe = window.CSS && CSS.escape ? CSS.escape(name) : String(name).replace(/["\\]/g, '\\$&');
      const target = gridEl.querySelector(`.vd-voice[data-vd-voice="${safe}"] .vd-pick`);
      if (target) target.focus({ preventScroll: true });
    }
    function renderFavorites() {
      const list = favList();
      if (!activeVoice || !favs.has(activeVoice)) activeVoice = list[0] ? list[0].name : null;
      if (gridEl) {
        gridEl.hidden = list.length === 0;
        gridEl.innerHTML = list.map((meta) => `
          <article class="vd-voice${meta.name === activeVoice ? ' is-active' : ''}" data-vd-voice="${escHtml(meta.name)}" data-vd-key="${escHtml(meta.key)}" data-vd-ver="${escHtml(meta.ver)}">
            <button class="vd-pick" type="button" aria-pressed="${meta.name === activeVoice}">
              <b>${escHtml(meta.name)}</b><small>silero · ${escHtml(meta.ver)}</small>
            </button>
            <button class="vd-fav is-on" type="button" data-vd-fav aria-pressed="true" aria-label="Убрать ${escHtml(meta.name)} из избранного" title="Убрать из избранного">
              <svg class="ic" aria-hidden="true"><use href="#i-star"></use></svg>
            </button>
            <button class="vd-hear" type="button" data-vd-hear aria-label="Послушать образец голоса ${escHtml(meta.name)}" title="Послушать образец">
              <svg class="ic ic-play" aria-hidden="true"><use href="#i-play"></use></svg>
              <svg class="ic ic-pause" aria-hidden="true"><use href="#i-pause"></use></svg>
            </button>
          </article>`).join('');
      }
      if (emptyEl) emptyEl.hidden = list.length !== 0;
      if (countEl) countEl.textContent = `${list.length} из 35 · избранные`;
      if (moreWrap && moreList) {
        const rest = VD_VOICES.filter((v) => !favs.has(v.name));
        moreWrap.hidden = rest.length === 0;
        moreList.innerHTML = rest.map((meta) => `<button class="vd-add" type="button" data-vd-add="${escHtml(meta.name)}" aria-label="Добавить голос ${escHtml(meta.name)} в избранное">${escHtml(meta.name)}</button>`).join('');
      }
      bindCards();
      applyActiveUI();
      if (sayBtn) sayBtn.disabled = list.length === 0;
    }
    function updateStatusForActive() {
      const meta = activeMeta();
      if (statusEl) {
        statusEl.textContent = meta
          ? `Выбран голос ${meta.name} (${meta.ver}). Нажми ▶, чтобы послушать образец.`
          : 'Избранных пока нет — добавь голос из библиотеки ниже.';
      }
      if (sayBtn) sayBtn.disabled = !meta;
    }
    function stopPlayback(options = {}) {
      speechToken += 1;
      cancelAnimationFrame(rafId);
      if (playState && playState.safetyTimer) window.clearTimeout(playState.safetyTimer);
      cancelSpeech();
      resetAudio();
      playState = null;
      syncTransportUI();
      setWaveProgress(0, false);
      if (statusEl && options.message) statusEl.textContent = options.message;
      if (options.toast) showToast(options.toast);
    }
    function selectVoice(name, options = {}) {
      const meta = metaOf(name);
      if (!meta) return;
      if (playState) stopPlayback({ silent: true });
      activeVoice = name;
      applyActiveUI();
      renderWave(meta, 0);
      if (statusEl && options.status !== false) {
        statusEl.textContent = `Выбран голос ${name} (${meta.ver}). Нажми ▶, чтобы послушать образец.`;
      }
      if (options.toast) showToast(`Выбран голос ${name} (${meta.ver}).`);
    }
    function addFavorite(name) {
      const meta = metaOf(name);
      if (!meta || favs.has(name)) return;
      if (playState) stopPlayback({ silent: true });
      favs.add(name);
      saveFavorites();
      if (!activeVoice) activeVoice = name;
      renderFavorites();
      renderWave(activeMeta(), 0);
      updateStatusForActive();
      showToast(`Голос ${name} добавлен в избранное.`);
      focusCard(name);
    }
    function removeFavorite(name) {
      const meta = metaOf(name);
      if (!meta || !favs.has(name)) return;
      if (playState) stopPlayback({ silent: true });
      favs.delete(name);
      saveFavorites();
      if (activeVoice === name) activeVoice = null;
      renderFavorites();
      renderWave(activeMeta(), 0);
      updateStatusForActive();
      showToast(`Голос ${name} убран из избранного.`);
      if (gridEl && gridEl.querySelector('.vd-voice .vd-pick')) {
        gridEl.querySelector('.vd-voice .vd-pick').focus({ preventScroll: true });
      } else if (moreList && moreList.querySelector('.vd-add')) {
        moreList.querySelector('.vd-add').focus({ preventScroll: true });
      }
    }

    function startSamplePlayback(meta, options = {}) {
      const kind = options.kind || 'sample';
      const trigger = options.trigger || (kind === 'say' ? 'say' : 'sample');
      const phrase = options.phrase || meta.phrase;
      speechToken += 1;
      const token = speechToken;
      cancelAnimationFrame(rafId);
      if (playState && playState.safetyTimer) window.clearTimeout(playState.safetyTimer);
      cancelSpeech();
      resetAudio();
      playState = { token, kind, trigger, name: meta.name, phrase, paused: false, speech: false };
      activeVoice = meta.name;
      applyActiveUI();
      renderWave(meta, 0);
      audio.src = meta.sample;
      try {
        audio.currentTime = 0;
        audio.playbackRate = playbackRate();
        audio.preservesPitch = true;
        audio.mozPreservesPitch = true;
        audio.webkitPreservesPitch = true;
      } catch (e) { /* ignore */ }
      syncTransportUI();
      const failed = (message) => {
        if (!playState || playState.token !== token) return;
        stopPlayback({ message, toast: message });
      };
      let promise;
      try { promise = audio.play(); } catch (err) { failed(`Не удалось включить образец ${meta.name}.`); return; }
      if (promise && typeof promise.catch === 'function') {
        promise.catch((err) => {
          if (!playState || playState.token !== token) return;
          if (err && err.name === 'AbortError') return;
          const message = err && err.name === 'NotAllowedError'
            ? 'Браузер не разрешил звук — нажми ▶ ещё раз.'
            : `Не удалось включить образец ${meta.name}.`;
          failed(message);
        });
      }
      startProgressLoop(token);
    }

    function toggleSample(name) {
      const meta = metaOf(name);
      if (!meta) return;
      if (playState && !playState.speech && playState.name === name) {
        if (!playState.paused) {
          audio.pause();
          playState.paused = true;
          cancelAnimationFrame(rafId);
          const progress = audioProgress();
          syncTransportUI();
          setWaveProgress(progress, false);
          if (statusEl) statusEl.textContent = `Пауза · ${name} (${meta.ver}). Нажми ▶, чтобы продолжить.`;
          return;
        }
        playState.paused = false;
        if (playState.trigger === 'say') playState.trigger = 'sample';
        activeVoice = name;
        applyActiveUI();
        try { audio.playbackRate = playbackRate(); } catch (e) { /* ignore */ }
        syncTransportUI();
        const token = playState.token;
        let promise;
        try { promise = audio.play(); } catch (err) {
          stopPlayback({ message: `Не удалось продолжить образец ${name}.`, toast: `Не удалось продолжить образец ${name}.` });
          return;
        }
        if (promise && typeof promise.catch === 'function') {
          promise.catch((err) => {
            if (!playState || playState.token !== token || (err && err.name === 'AbortError')) return;
            stopPlayback({ message: `Не удалось продолжить образец ${name}.`, toast: `Не удалось продолжить образец ${name}.` });
          });
        }
        setWaveProgress(audioProgress(), true);
        startProgressLoop(token);
        if (statusEl) statusEl.textContent = `Образец ${name} (${meta.ver}) · «${meta.phrase}».`;
        return;
      }
      if (playState) stopPlayback({ silent: true });
      activeVoice = name;
      applyActiveUI();
      renderWave(meta, 0);
      startSamplePlayback(meta, { kind: 'sample', trigger: 'sample', phrase: meta.phrase });
      if (statusEl) statusEl.textContent = `Образец ${name} (${meta.ver}) · «${meta.phrase}».`;
    }

    function pickSpeechVoice(meta) {
      if (!('speechSynthesis' in window) || typeof window.speechSynthesis.getVoices !== 'function') return null;
      const all = window.speechSynthesis.getVoices() || [];
      const ru = all.filter((v) => /^ru(?:[-_]|$)/i.test(String(v.lang || '')));
      if (!ru.length) return null;
      const femaleHint = /(milena|irina|katya|alena|svetlana|elena|female|женск|натал|любов|мария|татьян)/i;
      const maleHint = /(dmitry|dmitri|pavel|yuri|artem|maxim|male|мужск|александр|владимир)/i;
      const preferred = meta.gender === 'm' ? maleHint : femaleHint;
      const matched = ru.find((v) => preferred.test(v.name || '') || preferred.test(v.voiceURI || ''));
      if (matched) return matched;
      const idx = VD_VOICES.findIndex((v) => v.name === meta.name);
      return ru[(idx < 0 ? 0 : idx) % ru.length];
    }
    function finishSpeech(token, phrase, meta) {
      if (speechToken !== token || !playState || playState.token !== token) return;
      if (playState.safetyTimer) window.clearTimeout(playState.safetyTimer);
      cancelAnimationFrame(rafId);
      playState = null;
      syncTransportUI();
      setWaveProgress(1, false);
      if (statusEl) statusEl.textContent = `Фраза «${shortText(phrase, 36)}» озвучена голосом браузера: ${meta.name} (${meta.ver}), ${styleSummary()}.`;
      showToast('Фраза озвучена.');
    }
    function failSpeech(token, message) {
      if (speechToken !== token || !playState || playState.token !== token) return;
      if (playState.safetyTimer) window.clearTimeout(playState.safetyTimer);
      stopPlayback({ message, toast: 'Синтез фразы недоступен — послушай образец кнопкой ▶.' });
    }
    function speakWithBrowser(phrase, meta) {
      if (!('speechSynthesis' in window) || typeof SpeechSynthesisUtterance === 'undefined') {
        const message = 'Системный синтез фразы недоступен в этом браузере. Образцы голосов можно послушать кнопкой ▶.';
        if (statusEl) statusEl.textContent = message;
        showToast('Синтез произвольной фразы недоступен — послушай образец кнопкой ▶.');
        return false;
      }
      speechToken += 1;
      const token = speechToken;
      cancelAnimationFrame(rafId);
      if (playState && playState.safetyTimer) window.clearTimeout(playState.safetyTimer);
      cancelSpeech();
      resetAudio();
      const spokenText = (fillerCb && fillerCb.checked ? 'Секунду, сэр. ' : '') + phrase;
      const rate = playbackRate();
      const pitch = clamp((meta.pitch || 1) + (livelyCb && livelyCb.checked ? 0.08 : 0), 0.5, 2);
      const durationMs = clamp((spokenText.length * 82) / rate, 1000, 20000);
      playState = { token, kind: 'speech', trigger: 'say', name: meta.name, phrase, paused: false, speech: true, startedAt: performance.now(), durationMs, safetyTimer: 0, utterance: null };
      activeVoice = meta.name;
      applyActiveUI();
      renderWave(meta, 0);
      syncTransportUI();
      if (statusEl) statusEl.textContent = `Озвучка браузера: «${shortText(phrase, 36)}» · стиль ${meta.name} (${meta.ver}), ${styleSummary()}.`;
      let utterance;
      try {
        utterance = new SpeechSynthesisUtterance(spokenText);
      } catch (err) {
        failSpeech(token, 'Системный синтез фразы недоступен в этом браузере. Образцы голосов можно послушать кнопкой ▶.');
        return false;
      }
      utterance.lang = 'ru-RU';
      utterance.rate = clamp(rate, 0.5, 2);
      utterance.pitch = pitch;
      utterance.volume = 1;
      const sysVoice = pickSpeechVoice(meta);
      if (sysVoice) utterance.voice = sysVoice;
      utterance.onend = () => {
        if (speechToken !== token || !playState || playState.token !== token) return;
        finishSpeech(token, phrase, meta);
      };
      utterance.onerror = (event) => {
        if (speechToken !== token || !playState || playState.token !== token) return;
        const reason = event && event.error ? String(event.error) : '';
        if (reason === 'interrupted' || reason === 'canceled') return;
        failSpeech(token, 'Не удалось озвучить фразу: системный синтез браузера не ответил. Образец можно послушать кнопкой ▶.');
      };
      playState.utterance = utterance;
      const armSafety = (delay) => {
        if (playState && playState.safetyTimer) window.clearTimeout(playState.safetyTimer);
        if (!playState || playState.token !== token) return;
        playState.safetyTimer = window.setTimeout(() => {
          if (speechToken !== token || !playState || playState.token !== token) return;
          failSpeech(token, 'Системный синтез не ответил. Образец голоса можно послушать кнопкой ▶.');
        }, delay);
      };
      utterance.onstart = () => {
        if (speechToken !== token || !playState || playState.token !== token) return;
        armSafety(durationMs + 8000);
      };
      armSafety(durationMs + 8000);
      try {
        window.speechSynthesis.speak(utterance);
      } catch (err) {
        failSpeech(token, 'Не удалось запустить системный синтез фразы.');
        return false;
      }
      startProgressLoop(token);
      return true;
    }

    audio.addEventListener('loadedmetadata', () => {
      if (!playState || playState.speech) return;
      try {
        audio.playbackRate = playbackRate();
        audio.preservesPitch = true;
      } catch (e) { /* ignore */ }
    });
    audio.addEventListener('ended', () => {
      if (!playState || playState.speech) return;
      const state = playState;
      const meta = metaOf(state.name) || activeMeta();
      cancelAnimationFrame(rafId);
      playState = null;
      try { audio.currentTime = 0; } catch (e) { /* ignore */ }
      syncTransportUI();
      setWaveProgress(1, false);
      if (!meta) return;
      if (state.trigger === 'say') {
        if (statusEl) statusEl.textContent = `Фраза «${shortText(state.phrase, 36)}» озвучена: ${meta.name} (${meta.ver}), ${styleSummary()}.`;
        showToast('Фраза озвучена.');
      } else {
        if (statusEl) statusEl.textContent = `Образец ${meta.name} (${meta.ver}) прослушан · «${meta.phrase}».`;
        showToast(`Образец ${meta.name} прослушан.`);
      }
    });
    audio.addEventListener('error', () => {
      if (!playState || playState.speech) return;
      const name = playState.name;
      stopPlayback({
        message: `Не удалось загрузить образец ${name}. Проверь соединение и нажми ▶ ещё раз.`,
        toast: `Образец ${name} недоступен.`,
      });
    });

    function handleSaySubmit(event) {
      event.preventDefault();
      const state = playState;
      if (state && state.trigger === 'say' && !state.paused) {
        const meta = activeMeta();
        stopPlayback({
          message: meta ? `Остановлено. Выбран голос ${meta.name} (${meta.ver}).` : 'Остановлено.',
          toast: 'Синтез остановлен.',
        });
        return;
      }
      if (playState) stopPlayback({ silent: true });
      const meta = activeMeta();
      if (!meta) {
        if (statusEl) statusEl.textContent = 'Сначала добавь голос в избранное, затем нажми «Сказать».';
        showToast('Нет избранного голоса — добавь его из библиотеки.');
        return;
      }
      const phrase = phraseInput ? phraseInput.value.trim() : '';
      if (!phrase) {
        if (statusEl) statusEl.textContent = 'Введи фразу для проверки — пустую строку озвучивать нечем.';
        showToast('Введи фразу для проверки.');
        if (phraseInput) phraseInput.focus();
        return;
      }
      const bundled = normalizePhrase(phrase) === normalizePhrase(meta.phrase);
      const withFiller = !!(fillerCb && fillerCb.checked);
      if (bundled && !withFiller) {
        startSamplePlayback(meta, { kind: 'say', trigger: 'say', phrase });
        if (statusEl) statusEl.textContent = `Фраза «${shortText(phrase, 36)}»: ${meta.name} (${meta.ver}), ${styleSummary()}.`;
        return;
      }
      speakWithBrowser(phrase, meta);
    }

    if (sayForm) sayForm.addEventListener('submit', handleSaySubmit);
    if (rateInput) {
      rateInput.addEventListener('input', () => {
        updateStyleUI();
        if (playState && !playState.speech && !playState.paused) {
          try { audio.playbackRate = playbackRate(); } catch (e) { /* ignore */ }
        }
      });
      rateInput.addEventListener('change', () => {
        const suffix = playState
          ? (playState.speech ? ' — применится к следующей фразе.' : ' — применена к образцу.')
          : '.';
        showToast(`Скорость речи: ${fmtRate(rateInput.value)}${suffix}`);
      });
    }
    if (livelyCb) {
      livelyCb.addEventListener('change', () => {
        updateStyleUI();
        showToast(livelyCb.checked ? 'Живой тон включён: фраза зазвучит выразительнее.' : 'Живой тон выключен: тон спокойнее.');
      });
    }
    if (fillerCb) {
      fillerCb.addEventListener('change', () => {
        updateStyleUI();
        showToast(fillerCb.checked ? 'Фирменная фраза «секунду, сэр» включена — добавится при синтезе фразы.' : 'Фирменная фраза «секунду, сэр» выключена.');
      });
    }

    updateStyleUI();
    if ('speechSynthesis' in window && typeof window.speechSynthesis.getVoices === 'function') {
      try { window.speechSynthesis.getVoices(); } catch (e) { /* ignore */ }
    }
    renderFavorites();
    renderWave(activeMeta(), 0);
    updateStatusForActive();
    syncTransportUI();
  }

  /* ── Settings lab ───────────────────────────────────────── */
  const settingsLab = $('[data-settings-lab]');
  if (settingsLab) {
    const stateEl = $('[data-sd-state]', settingsLab);
    const sheet = $('[data-sd-sheet]', settingsLab);
    const groups = $$('.sd-o-group', settingsLab);
    const links = $$('.sd-o-link', settingsLab);
    const linksCb = $('[data-sd-for="links"]', settingsLab);
    const speechSelect = $('[data-sd-speech]', settingsLab);
    const islandVisible = $('[data-sd-island="visible"]', settingsLab);
    const islandCapsule = $('.sd-island-capsule', settingsLab);
    const islandNote = $('[data-sd-island-note]', settingsLab);
    const themeButtons = $$('[data-sd-scheme]', settingsLab);
    const themeHint = $('[data-sd-theme-hint]', settingsLab);
    const SD_SPEECH_LABELS = { local: 'на этом компьютере', cloud: 'в облаке', off: 'выключено' };
    let sdTheme = 'dark';
    let sdFlashTimer = 0;

    function setBlockValue(blockName, value) {
      const block = $(`[data-sd-block="${blockName}"]`, settingsLab);
      if (!block) return;
      const val = $('[data-sd-block-val]', block);
      if (val) val.textContent = value;
    }
    function updateSettings() {
      if (linksCb) setBlockValue('open-links', linksCb.checked ? 'включено' : 'выключено');
      if (speechSelect) setBlockValue('speech-mode', SD_SPEECH_LABELS[speechSelect.value] || SD_SPEECH_LABELS.local);
      if (islandVisible) {
        const visible = islandVisible.checked;
        setBlockValue('island-view', visible ? 'на виду' : 'скрыт');
        if (islandNote) islandNote.textContent = visible ? 'Островок виден на рабочем столе.' : 'Островок скрыт.';
        if (islandCapsule) islandCapsule.classList.toggle('is-hidden', !visible);
      }
      setBlockValue('theme', sdTheme === 'light' ? 'светлая' : 'тёмная');
    }
    function markSettingsChanged(message) {
      if (stateEl) {
        stateEl.textContent = 'применяется сразу · демо';
        stateEl.classList.add('is-ok');
      }
      if (message) showToast(message);
    }
    function setGroupOpen(group, open, opts = {}) {
      group.classList.toggle('is-open', open);
      const toggle = $('[data-sd-group-toggle]', group);
      if (toggle) toggle.setAttribute('aria-expanded', String(open));
      if (open) {
        groups.forEach((item) => item.classList.toggle('is-current', item === group));
      } else if (group.classList.contains('is-current')) {
        group.classList.remove('is-current');
      }
      if (!opts.silent) {
        const title = toggle ? toggle.querySelector('span')?.textContent.trim() : 'Группа';
        showToast(open ? `Группа «${title}» развёрнута — пункты видны.` : `Группа «${title}» свёрнута — пункты скрыты, как в приложении.`);
      }
    }
    function jumpSettings(id, opts = {}) {
      const target = document.getElementById('sd-' + id);
      if (!target) return;
      const link = links.find((item) => item.dataset.sdTarget === id);
      links.forEach((item) => item.classList.toggle('is-active', item === link));
      if (link) {
        const group = link.closest('.sd-o-group');
        if (group) {
          if (!group.classList.contains('is-open')) setGroupOpen(group, true, { silent: true });
          else groups.forEach((item) => item.classList.toggle('is-current', item === group));
        }
      }
      if (opts.scrollPage) {
        settingsLab.scrollIntoView({ behavior: reduceMotion ? 'auto' : 'smooth', block: 'center' });
      }
      if (sheet) {
        const sheetRect = sheet.getBoundingClientRect();
        const targetRect = target.getBoundingClientRect();
        const top = Math.max(0, targetRect.top - sheetRect.top + sheet.scrollTop - 10);
        sheet.scrollTo({ top, behavior: reduceMotion ? 'auto' : 'smooth' });
      }
      window.clearTimeout(sdFlashTimer);
      const block = target.closest('.sd-block');
      if (block) {
        block.classList.remove('is-flash');
        void block.offsetWidth;
        block.classList.add('is-flash');
        sdFlashTimer = window.setTimeout(() => block.classList.remove('is-flash'), 1200);
      }
      const title = block ? block.querySelector('.sd-block-head b')?.textContent.trim() : target.textContent.trim();
      showToast(`Настройки → «${title || 'раздел'}». Пример сразу откликается на настройки.`);
    }

    groups.forEach((group) => {
      const toggle = $('[data-sd-group-toggle]', group);
      if (!toggle) return;
      toggle.addEventListener('click', () => {
        const willOpen = !group.classList.contains('is-open');
        setGroupOpen(group, willOpen);
      });
    });
    links.forEach((link) => {
      link.addEventListener('click', () => jumpSettings(link.dataset.sdTarget));
    });
    $$('[data-settings-jump]').forEach((card) => {
      card.addEventListener('click', () => jumpSettings(card.dataset.settingsJump, { scrollPage: true }));
    });
    if (linksCb) {
      linksCb.addEventListener('change', () => {
        updateSettings();
        markSettingsChanged(linksCb.checked
          ? 'Открытие ссылок включено: Астра перейдёт в браузер после открытия ссылки.'
          : 'Открытие ссылок выключено: браузер не будет переключаться.');
      });
    }
    if (speechSelect) {
      speechSelect.addEventListener('change', () => {
        updateSettings();
        const mode = speechSelect.value;
        markSettingsChanged(mode === 'cloud'
          ? 'Распознавание речи: через облачный сервис. Понадобится подключение.'
          : mode === 'off'
            ? 'Распознавание речи выключено.'
            : 'Распознавание речи: на этом компьютере. Работает без подключения.');
      });
    }
    if (islandVisible) {
      islandVisible.addEventListener('change', () => {
        updateSettings();
        markSettingsChanged(islandVisible.checked
          ? 'Островок снова виден на рабочем столе.'
          : 'Островок скрыт с экрана.');
      });
    }
    themeButtons.forEach((btn) => {
      btn.addEventListener('click', () => {
        sdTheme = btn.dataset.sdScheme === 'light' ? 'light' : 'dark';
        themeButtons.forEach((item) => {
          const on = item === btn;
          item.classList.toggle('is-active', on);
          item.setAttribute('aria-pressed', String(on));
        });
        settingsLab.classList.toggle('is-light', sdTheme === 'light');
        if (themeHint) {
          themeHint.textContent = sdTheme === 'light'
            ? 'Светлая тема включена только в этом примере.'
            : 'Тёмная тема возвращена. Нажми «Светлая», чтобы перекрасить пример настроек.';
        }
        updateSettings();
        markSettingsChanged(sdTheme === 'light'
          ? 'Светлая базовая тема: пример настроек перекрасился, как в приложении.'
          : 'Тёмная базовая тема возвращена.');
      });
    });
    updateSettings();
  }

  /* ── Widgets board ──────────────────────────────────────── */
  const board = $('[data-widget-board]');
  if (board) {
    const WEATHER_DAYS = ['Сб', 'Вс', 'Пн'];
    const WEATHER = [
      { city: 'Москва', temp: '+18°', sky: 'Ясно — погода радует.', days: ['+19°', '+16°', '+21°'], note: 'Ясно' },
      { city: 'Санкт-Петербург', temp: '+14°', sky: 'Облачно, возможен дождь.', days: ['+13°', '+12°', '+15°'], note: 'Облачно' },
      { city: 'Сочи', temp: '+24°', sky: 'Солнечно, море рядом.', days: ['+25°', '+24°', '+26°'], note: 'Солнечно' },
    ];
    const TRACKS = [
      { title: 'Midnight Drive', artist: 'The Midnight', duration: 221, pos: 90 },
      { title: 'Slow Orbit', artist: 'Local Demo', duration: 245, pos: 0 },
      { title: 'Paper Sky', artist: 'Local Demo', duration: 192, pos: 42 },
    ];
    const PAIRS = [
      { pair: 'USD/RUB', rate: '74,95 ₽', delta: '↓ 0,48%', dir: 'down' },
      { pair: 'EUR/RUB', rate: '86,40 ₽', delta: '↑ 0,21%', dir: 'up' },
      { pair: 'CNY/RUB', rate: '10,32 ₽', delta: '↓ 0,12%', dir: 'down' },
    ];
    const SYS_PROFILES = [
      { cpu: 26, ram: 74, gpu: 37, note: 'Работаем в спокойном темпе.' },
      { cpu: 58, ram: 66, gpu: 71, note: 'Идёт рендер и синтез речи.' },
      { cpu: 91, ram: 82, gpu: 88, note: 'Пик нагрузки — но всё под контролем.' },
    ];
    const TASK_NOTES = [
      'Пока ничего не отмечено — начни с одной задачи.',
      'Есть начало — продолжай в том же духе.',
      'Хорошее начало — так держать.',
      'Почти всё готово — остался один пункт.',
      'Всё готово — можно выдохнуть.',
    ];
    const weatherEl = $('[data-wg="weather"]', board);
    const playerEl = $('[data-wg="player"]', board);
    const tasksEl = $('[data-wg="tasks"]', board);
    const currencyEl = $('[data-wg="currency"]', board);
    const systemEl = $('[data-wg="system"]', board);
    const calendarEl = $('[data-wg="calendar"]', board);

    let cityIndex = 0;
    let dayIndex = 0;
    let pairIndex = 0;
    let sysIndex = 0;
    let trackIndex = 0;
    let trackPos = TRACKS[0].pos;
    let playing = false;
    let playTimer = 0;

    function fmtTime(seconds) {
      const s = Math.max(0, Math.round(seconds));
      return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
    }
    function renderWeather() {
      if (!weatherEl) return;
      const data = WEATHER[cityIndex];
      const temp = $('[data-wg-temp]', weatherEl);
      const sky = $('[data-wg-sky]', weatherEl);
      const cityBtn = $('[data-wg-city]', weatherEl);
      if (temp) temp.textContent = data.temp;
      if (sky) sky.textContent = data.sky;
      if (cityBtn) {
        cityBtn.textContent = data.city;
        cityBtn.setAttribute('aria-label', `Сменить город в примере. Сейчас: ${data.city}`);
      }
      $$('[data-wg-day]', weatherEl).forEach((btn, index) => {
        const on = index === dayIndex;
        btn.classList.toggle('is-active', on);
        btn.setAttribute('aria-pressed', String(on));
        btn.innerHTML = `${WEATHER_DAYS[index]} <b>${data.days[index]}</b>`;
      });
    }
    function renderPlayer() {
      if (!playerEl) return;
      const track = TRACKS[trackIndex];
      const title = $('[data-wg-title]', playerEl);
      const artist = $('[data-wg-artist]', playerEl);
      const time = $('[data-wg-time]', playerEl);
      const fill = $('[data-wg-fill]', playerEl);
      const playBtn = $('[data-wg-play]', playerEl);
      if (title) title.textContent = track.title;
      if (artist) artist.textContent = track.artist;
      if (time) time.textContent = `${fmtTime(trackPos)} / ${fmtTime(track.duration)}`;
      if (fill) fill.style.width = `${Math.max(0, Math.min(100, (trackPos / track.duration) * 100))}%`;
      playerEl.classList.toggle('is-playing', playing);
      if (playBtn) {
        playBtn.setAttribute('aria-pressed', String(playing));
        playBtn.setAttribute('aria-label', playing ? 'Пауза' : 'Играть');
        playBtn.setAttribute('title', playing ? 'Пауза' : 'Играть');
        const use = playBtn.querySelector('use');
        if (use) use.setAttribute('href', playing ? '#i-pause' : '#i-play');
      }
    }
    function stopPlayerTimer() {
      window.clearInterval(playTimer);
      playTimer = 0;
    }
    function startPlayerTimer() {
      stopPlayerTimer();
      playTimer = window.setInterval(() => {
        if (!playing) return;
        trackPos += 1;
        const track = TRACKS[trackIndex];
        if (trackPos >= track.duration) {
          trackIndex = (trackIndex + 1) % TRACKS.length;
          trackPos = 0;
          renderPlayer();
          showToast(`Трек сменился: ${TRACKS[trackIndex].title} — ${TRACKS[trackIndex].artist}.`);
        } else {
          renderPlayer();
        }
      }, 1000);
    }
    function renderTasks() {
      if (!tasksEl) return;
      const tasks = $$('.wg-task', tasksEl);
      const done = tasks.filter((task) => task.classList.contains('is-done')).length;
      tasks.forEach((task) => {
        const on = task.classList.contains('is-done');
        task.setAttribute('aria-pressed', String(on));
      });
      const count = $('[data-wg-tasks-count]', tasksEl);
      if (count) count.textContent = `${done} из ${tasks.length}`;
      const note = $('[data-wg-tasks-note]', tasksEl);
      if (note) note.textContent = TASK_NOTES[Math.min(done, TASK_NOTES.length - 1)];
    }
    function renderCurrency() {
      if (!currencyEl) return;
      const data = PAIRS[pairIndex];
      const pair = $('[data-wg-pair]', currencyEl);
      const rate = $('[data-wg-rate]', currencyEl);
      const delta = $('[data-wg-delta]', currencyEl);
      if (pair) pair.textContent = data.pair;
      if (rate) rate.textContent = data.rate;
      if (delta) {
        delta.textContent = data.delta;
        delta.classList.toggle('is-up', data.dir === 'up');
        delta.classList.toggle('is-down', data.dir === 'down');
      }
    }
    function renderSystem() {
      if (!systemEl) return;
      const profile = SYS_PROFILES[sysIndex];
      ['cpu', 'ram', 'gpu'].forEach((key) => {
        const bar = $(`[data-wg-sys-bar="${key}"]`, systemEl);
        const val = $(`[data-wg-sys-val="${key}"]`, systemEl);
        if (bar) bar.style.width = profile[key] + '%';
        if (val) val.textContent = profile[key] + '%';
      });
      const note = $('[data-wg-sys-note]', systemEl);
      if (note) note.textContent = profile.note;
    }
    function renderCalendar() {
      if (!calendarEl) return;
      const active = $$('.wg-event', calendarEl).find((btn) => btn.classList.contains('is-active'));
      const status = $('[data-wg-cal-status]', calendarEl);
      if (status) status.textContent = active ? `Выбрано · ${active.dataset.wgEvent}` : 'Сегодня';
    }
    function flashWidget(el) {
      if (!el) return;
      el.classList.remove('is-flash');
      void el.offsetWidth;
      el.classList.add('is-flash');
      window.setTimeout(() => el.classList.remove('is-flash'), 1050);
    }

    renderWeather();
    renderPlayer();
    renderTasks();
    renderCurrency();
    renderSystem();
    renderCalendar();

    if (weatherEl) {
      const cityBtn = $('[data-wg-city]', weatherEl);
      if (cityBtn) {
        cityBtn.addEventListener('click', () => {
          cityIndex = (cityIndex + 1) % WEATHER.length;
          dayIndex = 0;
          renderWeather();
          showToast(`Погода: ${WEATHER[cityIndex].city}, ${WEATHER[cityIndex].temp}. ${WEATHER[cityIndex].sky}`);
        });
      }
      $$('[data-wg-day]', weatherEl).forEach((btn) => {
        btn.addEventListener('click', () => {
          dayIndex = Number(btn.dataset.wgDay);
          renderWeather();
          const city = WEATHER[cityIndex];
          showToast(`Прогноз в ${city.city} на ${WEATHER_DAYS[dayIndex]}: ${city.days[dayIndex]}, ${city.note.toLowerCase()}.`);
        });
      });
    }
    if (playerEl) {
      const togglePlay = () => {
        playing = !playing;
        if (playing) startPlayerTimer(); else stopPlayerTimer();
        renderPlayer();
        showToast(playing ? `Играет ${TRACKS[trackIndex].title} — ${TRACKS[trackIndex].artist}.` : 'Пауза. Трек остался на месте.');
      };
      const nextTrack = () => {
        trackIndex = (trackIndex + 1) % TRACKS.length;
        trackPos = 0;
        renderPlayer();
        showToast(`Трек: ${TRACKS[trackIndex].title} — ${TRACKS[trackIndex].artist}.` + (playing ? ' Играет дальше.' : ' Нажми ▶, чтобы играть.'));
      };
      const playBtn = $('[data-wg-play]', playerEl);
      if (playBtn) playBtn.addEventListener('click', togglePlay);
      $$('[data-wg-next]', playerEl).forEach((btn) => btn.addEventListener('click', nextTrack));
      const seekBtn = $('[data-wg-seek]', playerEl);
      if (seekBtn) {
        seekBtn.addEventListener('click', (event) => {
          const rect = seekBtn.getBoundingClientRect();
          const frac = Math.max(0, Math.min(1, (event.clientX - rect.left) / Math.max(1, rect.width)));
          const track = TRACKS[trackIndex];
          trackPos = Math.round(frac * track.duration);
          renderPlayer();
          showToast(`Перемотка: ${track.title} на ${fmtTime(trackPos)} из ${fmtTime(track.duration)}.`);
        });
      }
    }
    if (tasksEl) {
      tasksEl.addEventListener('click', (event) => {
        if (!(event.target instanceof Element)) return;
        const task = event.target.closest('.wg-task');
        if (!task) return;
        task.classList.toggle('is-done');
        renderTasks();
        const title = task.querySelector('span')?.textContent.trim() || 'задача';
        const done = task.classList.contains('is-done');
        showToast(done ? `Задача выполнена: «${shortText(title, 44)}».` : `Задача возвращена в список: «${shortText(title, 44)}».`);
      });
    }
    if (currencyEl) {
      const pairBtn = $('[data-wg-pair]', currencyEl);
      if (pairBtn) {
        pairBtn.addEventListener('click', () => {
          pairIndex = (pairIndex + 1) % PAIRS.length;
          renderCurrency();
          showToast(`Валюты: ${PAIRS[pairIndex].pair} — ${PAIRS[pairIndex].rate}, ${PAIRS[pairIndex].delta}.`);
        });
      }
    }
    if (systemEl) {
      const loadBtn = $('[data-wg-load]', systemEl);
      if (loadBtn) {
        loadBtn.addEventListener('click', () => {
          sysIndex = (sysIndex + 1) % SYS_PROFILES.length;
          renderSystem();
          const p = SYS_PROFILES[sysIndex];
          showToast(`Система: CPU ${p.cpu}%, RAM ${p.ram}%, GPU ${p.gpu}%. ${p.note}`);
        });
      }
    }
    if (calendarEl) {
      calendarEl.addEventListener('click', (event) => {
        if (!(event.target instanceof Element)) return;
        const btn = event.target.closest('.wg-event');
        if (!btn) return;
        const was = btn.classList.contains('is-active');
        $$('.wg-event', calendarEl).forEach((item) => {
          item.classList.toggle('is-active', item === btn && !was);
          item.setAttribute('aria-pressed', String(item === btn && !was));
        });
        renderCalendar();
        const title = btn.querySelector('span')?.textContent.trim();
        if (was) showToast('Событие снято с выбора. Календарь снова показывает «Сегодня».');
        else showToast(`Календарь: «${title}» в ${btn.dataset.wgEvent} — выбрано в примере.`);
      });
    }
    document.addEventListener('click', (event) => {
      if (!(event.target instanceof Element)) return;
      const typeBtn = event.target.closest('[data-widget-type]');
      if (!typeBtn) return;
      const type = typeBtn.dataset.widgetType;
      const typeButtons = $$('[data-widget-type]');
      typeButtons.forEach((b) => {
        const on = b === typeBtn;
        b.classList.toggle('is-active', on);
        b.setAttribute('aria-pressed', String(on));
      });
      const map = {
        'Погода': weatherEl,
        'Валюты': currencyEl,
        'Музыка': playerEl,
        'Календарь': calendarEl,
        'Задачи': tasksEl,
        'Система': systemEl,
      };
      const widget = map[type];
      if (widget) {
        flashWidget(widget);
        try { widget.scrollIntoView({ block: 'nearest', behavior: reduceMotion ? 'auto' : 'smooth' }); } catch (error) { /* ignore */ }
        showToast(`«${type}» — этот виджет есть на демо-доске, подсветил его.`);
      } else {
        showToast(`«${type}» — такой тип тоже есть в библиотеке. На демо-доске показаны шесть примеров, остальные появятся в приложении.`);
      }
    });

    const resetBtn = $('[data-board-reset]');
    if (resetBtn) {
      resetBtn.addEventListener('click', () => {
        playing = false;
        stopPlayerTimer();
        cityIndex = 0;
        dayIndex = 0;
        pairIndex = 0;
        sysIndex = 0;
        trackIndex = 0;
        trackPos = TRACKS[0].pos;
        const initialTasks = [true, false, false, true];
        $$('.wg-task', board).forEach((task, index) => task.classList.toggle('is-done', Boolean(initialTasks[index])));
        $$('.wg-event', board).forEach((btn) => {
          btn.classList.remove('is-active');
          btn.setAttribute('aria-pressed', 'false');
        });
        $$('[data-widget-type]').forEach((btn) => {
          btn.classList.remove('is-active');
          btn.setAttribute('aria-pressed', 'false');
        });
        renderWeather();
        renderPlayer();
        renderTasks();
        renderCurrency();
        renderSystem();
        renderCalendar();
        $$('.wg', board).forEach((widget, index) => {
          window.setTimeout(() => flashWidget(widget), index * 45);
        });
        showToast('Виджеты возвращены к исходным значениям — можно менять снова.');
      });
    }
  }

  /* ── Settings cards, launch tiles, empty workshop ───────── */
  $$('[data-ws-tile]').forEach((tile) => {
    tile.addEventListener('click', () => {
      const on = tile.getAttribute('aria-pressed') !== 'true';
      tile.setAttribute('aria-pressed', String(on));
      tile.classList.toggle('is-pressed', on);
      const note = $('small', tile);
      if (note) note.textContent = on ? 'скоро' : 'скоро';
      const name = tile.dataset.wsTile;
      showToast(on
        ? `«${name}» — скоро. Место в мастерской уже готово, но раздела пока нет.`
        : `«${name}» — отметка снята. Раздел всё ещё в планах.`);
    });
  });
  $$('.copy-btn[data-copy]').forEach((button) => {
    const onClick = () => {
      const value = button.dataset.copy || '';
      showToast(/^https?:\/\//i.test(value)
        ? `Ссылка «${value}» скопирована.`
        : `Команда «${value}» скопирована.`);
    };
    button.addEventListener('click', () => window.setTimeout(onClick, 60));
  });

  /* ── Everything in the demo surfaces reacts: any static element without
     its own control gets a short visual flash + toast, so nothing looks dead. */
  const DEMO_CLICK_HOSTS = '.app-demo, .lab-window, .board-frame, .look-window, .look-stage, .look-controls, .wmini, .vmini, .char-stage, .flow, .bento-card, .island-features, .widget-types, .settings-cards, .workshop-inner, .provider-strip';
  document.addEventListener('click', (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    if (target.closest('button, a, input, select, textarea, label, summary, [role="button"], img[role="button"], [data-demo-tap], [data-demo-empty], [data-demo-tag], [data-flow-node], [data-flow-link], [data-ai-persona], [data-provider], [data-look-reply], [data-wip]')) return;
    const host = target.closest(DEMO_CLICK_HOSTS);
    if (!host) return;
    target.classList.remove('demo-tapped');
    void target.offsetWidth;
    target.classList.add('demo-tapped');
    window.setTimeout(() => target.classList.remove('demo-tapped'), 860);
    const text = (target.textContent || '').replace(/\s+/g, ' ').trim();
    if (text) showToast(`${shortText(text, 54)} — элемент упрощённого примера.`, 1800);
    else showToast('Элемент примера отмечен — клик учтён.', 1600);
  });
})();


/* ── Backdrop parallax (from astra.minice.ai) ─────────────────── */
(() => {
  const hover = window.matchMedia('(hover: hover) and (pointer: fine)');
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
  const layers = Array.from(document.querySelectorAll('.glass-backdrop__depth'));
  if (!layers.length) return;

  const DEPTH = [4, 9, 16];
  const state = { tx: 0, ty: 0, x: 0, y: 0, raf: 0 };

  const tick = () => {
    state.x += (state.tx - state.x) * 0.075;
    state.y += (state.ty - state.y) * 0.075;
    for (const layer of layers) {
      const depth = DEPTH[Number(layer.dataset.depth)] || 0;
      layer.style.transform = `translate3d(${(-state.x * depth).toFixed(2)}px, ${(-state.y * depth).toFixed(2)}px, 0)`;
    }
    state.raf = Math.abs(state.tx - state.x) > 0.002 || Math.abs(state.ty - state.y) > 0.002
      ? requestAnimationFrame(tick)
      : 0;
  };

  const onMove = (event) => {
    if (event.pointerType !== 'mouse' && event.pointerType !== 'pen') return;
    state.tx = (event.clientX / window.innerWidth) * 2 - 1;
    state.ty = (event.clientY / window.innerHeight) * 2 - 1;
    if (!state.raf) state.raf = requestAnimationFrame(tick);
  };

  const reset = () => {
    window.removeEventListener('pointermove', onMove);
    cancelAnimationFrame(state.raf);
    state.raf = 0;
    state.x = state.y = state.tx = state.ty = 0;
    for (const layer of layers) layer.style.transform = '';
  };

  const sync = () => {
    reset();
    if (hover.matches && !reduced.matches) window.addEventListener('pointermove', onMove, { passive: true });
  };

  sync();
  hover.addEventListener('change', sync);
  reduced.addEventListener('change', sync);
})();
