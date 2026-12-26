(() => {
  'use strict';

  /* открыт как файл — APIs недоступны, подсказываем сервер */
  if (location.protocol === 'file:') {
    const bar = document.createElement('div');
    bar.textContent = 'Открыто как файл — чат, ИИ и голос не работают. Открой через http://127.0.0.1:8899/';
    bar.style.cssText = 'position:fixed;left:50%;top:14px;transform:translateX(-50%);z-index:999;max-width:92vw;text-align:center;background:#2b1d1d;color:#ffb3b5;border:1px solid rgba(229,72,77,.4);padding:10px 16px;border-radius:10px;font:600 13px Inter,system-ui;cursor:pointer;box-shadow:0 12px 30px rgba(0,0,0,.4)';
    bar.title = 'Перейти на сервер';
    bar.addEventListener('click', () => { location.href = 'http://127.0.0.1:8899/'; });
    const mount = () => document.body?.appendChild(bar);
    if (document.body) mount();
    else document.addEventListener('DOMContentLoaded', mount);
  }

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

  const navItems = $$('[data-nav]');
  const panels = $$('[data-panel]');
  const forms = $$('form.composer');
  const toastEl = $('#toast');
  const prompt = $('#prompt');
  const chatThread = $('#chatThread');
  const homeContent = $('.home-content');
  const homeDashboard = $('.home-dashboard');
  const homeComposer = $('.home-composer');
  const bottomComposer = $('#composer');
  const playToggle = $('#playToggle');
  const sidebar = $('#sidebar');
  const railToggle = $('#railToggle');
  const sidebarNew = $('#sidebarNew');
  const chatHistory = $('#chatHistory');
  const CHAT_KEY = 'astra.chats.v1';
  const MAX_CHATS = 100;
  const MAX_MESSAGES = 200;
  let chatStore = { chats: [] };
  let activeChatId = null;
  let chatScrollTop = 0;

  let toastTimer = 0;
  let playing = true;
  let sidebarOpen = false;
  let homePlayerArt = '';
  let homePlayer = null;
  const failedPlayerArt = new Set();
  const playerArtFailedAt = new Map();
  const PLAYER_ART_RETRY_MS = 15000;
  const playerArtBlocked = (url) => {
    const art = String(url || '');
    if (!art || !failedPlayerArt.has(art)) return false;
    const at = playerArtFailedAt.get(art) || 0;
    if (Date.now() - at < PLAYER_ART_RETRY_MS) return true;
    failedPlayerArt.delete(art);
    playerArtFailedAt.delete(art);
    return false;
  };
  const markPlayerArtFailed = (art) => {
    const key = String(art || '');
    if (!key) return;
    failedPlayerArt.add(key);
    playerArtFailedAt.set(key, Date.now());
  };
  document.addEventListener('error', (event) => {
    const img = event.target;
    if (!(img instanceof HTMLImageElement)
        || !img.classList.contains('wb-player-art-img')) return;
    const box = img.closest('.wb-player-art');
    if (!box || box.querySelector('.wb-player-art-img') !== img) return;
    markPlayerArtFailed(img.dataset.art);
    img.remove();
    box.dataset.art = '';
    box.classList.remove('has-art');
  }, true);

  const VIEW_ROUTES = {
    chat: '/home',
    commands: '/comands',
    ai: '/ai',
    agents: '/agents',
    voice: '/voice',
    workshop: '/workshop',
    companion: '/companion',
    settings: '/settings',
  };
  const ROUTE_VIEWS = {
    '/': 'chat',
    '/home': 'chat',
    '/comands': 'commands',
    '/commands': 'commands',
    '/ai': 'ai',
    '/agents': 'agents',
    '/voice': 'voice',
    '/workshop': 'workshop',
    '/companion': 'companion',
    '/settings/companion': 'companion',
    '/settings': 'settings',
  };
  const VIEW_TITLES = {
    chat: 'Астра',
    commands: 'Команды — Астра',
    ai: 'ИИ — Астра',
    agents: 'AI Agents — Астра',
    voice: 'Голос — Астра',
    workshop: 'Мастерская — Астра',
    companion: 'Моделька — Астра',
    settings: 'Настройки — Астра',
  };
  const SUB_ROUTE_CONFIG = {
    ai: {
      defaultTab: 'base',
      tabsSel: '.seg-tab', panesSel: '.seg-body',
      tabKey: 'seg', paneKey: 'segBody',
      classes: ['seg-in-right', 'seg-in-left'],
      tabs: { base: '/ai/base', persona: '/ai/persona' },
    },
    voice: {
      defaultTab: 'tts',
      tabsSel: '.subview-tab', panesSel: '.subview-pane',
      tabKey: 'sub', paneKey: 'subPane',
      classes: ['sub-in-down', 'sub-in-up'],
      tabs: { tts: '/voice/tts', wake: '/voice/wake' },
    },
    settings: {
      defaultTab: 'commands',
      tabsSel: '.subview-tab', panesSel: '.subview-pane',
      tabKey: 'sub', paneKey: 'subPane',
      classes: ['sub-in-down', 'sub-in-up'],
      tabs: {
        profile: '/settings/profile',
        commands: '/settings/commands',
        speech: '/settings/speech',
        appearance: '/settings/appearance',
      },
    },
  };

  function toast(text) {
    if (!toastEl) return;
    toastEl.textContent = text;
    toastEl.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastEl.classList.remove('show'), 2200);
  }

  /* ── кастомное подтверждение действий ────────────────────────── */
  const confirmEl = $('#astraConfirm');
  const confirmTitleEl = $('#astraConfirmTitle');
  const confirmTextEl = $('#astraConfirmText');
  const confirmOkBtn = confirmEl?.querySelector('[data-confirm-ok]');
  const confirmCancelBtn = confirmEl?.querySelector('[data-confirm-cancel]');
  const confirmIcon = confirmEl?.querySelector('.astra-confirm-icon');
  const confirmIconUse = confirmIcon?.querySelector('use');
  let confirmResolver = null;
  let confirmLastFocus = null;

  function closeAppConfirm(result = false) {
    if (!confirmEl || confirmEl.hidden) return;
    const resolve = confirmResolver;
    confirmResolver = null;
    confirmEl.hidden = true;
    if (confirmLastFocus && document.contains(confirmLastFocus)
        && typeof confirmLastFocus.focus === 'function') {
      try { confirmLastFocus.focus({ preventScroll: true }); } catch (e) { /* ignore */ }
    }
    confirmLastFocus = null;
    if (resolve) resolve(Boolean(result));
  }

  function appConfirm(options = {}) {
    if (!confirmEl) return Promise.resolve(false);
    if (confirmResolver) closeAppConfirm(false);
    const opts = options && typeof options === 'object' ? options : {};
    const title = String(opts.title || 'Подтвердить действие?');
    const text = String(opts.text || '');
    const danger = opts.danger !== false;
    confirmTitleEl.textContent = title;
    confirmTextEl.textContent = text;
    confirmTextEl.hidden = !text;
    confirmOkBtn.textContent = String(opts.confirmLabel || 'Подтвердить');
    confirmCancelBtn.textContent = String(opts.cancelLabel || 'Отмена');
    confirmOkBtn.classList.toggle('is-danger', danger);
    confirmOkBtn.classList.toggle('is-primary', !danger);
    confirmIcon?.classList.toggle('is-danger', danger);
    confirmIconUse?.setAttribute('href', '#' + String(opts.icon || (danger ? 'i-trash' : 'i-check')));
    confirmLastFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    confirmEl.hidden = false;
    try { confirmCancelBtn.focus({ preventScroll: true }); } catch (e) { /* ignore */ }
    return new Promise((resolve) => { confirmResolver = resolve; });
  }

  window.astraConfirm = appConfirm;
  window.astraToast = toast;

  confirmEl?.addEventListener('click', (event) => {
    if (event.target === confirmEl) closeAppConfirm(false);
  });
  confirmCancelBtn?.addEventListener('click', () => closeAppConfirm(false));
  confirmOkBtn?.addEventListener('click', () => closeAppConfirm(true));
  confirmEl?.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      closeAppConfirm(false);
      return;
    }
    if (event.key === 'Tab') {
      const buttons = [confirmCancelBtn, confirmOkBtn].filter(Boolean);
      if (!buttons.length) return;
      event.preventDefault();
      event.stopPropagation();
      const index = buttons.indexOf(document.activeElement);
      const next = (index + (event.shiftKey ? -1 : 1) + buttons.length) % buttons.length;
      buttons[next].focus();
      return;
    }
    if ((event.key === 'Enter' || event.key === ' ') && !event.repeat) {
      if (document.activeElement === confirmCancelBtn) {
        event.preventDefault();
        event.stopPropagation();
        closeAppConfirm(false);
        return;
      }
      if (document.activeElement === confirmOkBtn) {
        event.preventDefault();
        event.stopPropagation();
        closeAppConfirm(true);
        return;
      }
    }
    event.stopPropagation();
  });


  /* ── история чатов: localStorage ─────────────────────────────── */
  const chatEsc = (s) => String(s).replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c] || c
  ));

  function chatUid(prefix = 'c') {
    return prefix + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
  }

  function makeChatTitle(text) {
    const t = String(text || '').replace(/\s+/g, ' ').trim();
    if (!t) return 'Новый чат';
    return t.length > 46 ? t.slice(0, 46).trimEnd() + '…' : t;
  }

  function relativeTime(ts) {
    const t = Number(ts) || 0;
    const diff = Date.now() - t;
    if (!t || diff < 60000) return 'только что';
    if (diff < 3600000) return Math.floor(diff / 60000) + ' мин назад';
    if (diff < 86400000) return Math.floor(diff / 3600000) + ' ч назад';
    if (diff < 172800000) return 'вчера';
    try {
      return new Date(t).toLocaleDateString('ru-RU', { day: 'numeric', month: 'short' });
    } catch (e) {
      return new Date(t).toLocaleDateString();
    }
  }

  function normalizeChat(raw) {
    if (!raw || !Array.isArray(raw.messages)) return null;
    const messages = raw.messages
      .filter((m) => m && (m.role === 'user' || m.role === 'assistant')
        && typeof m.text === 'string')
      .map((m) => ({
        id: String(m.id || chatUid('m')),
        role: m.role,
        text: m.text,
        at: Number(m.at) || Date.now(),
        pending: !!m.pending,
      }));
    // Незавершённый ответ после перезагрузки уже не придёт.
    messages.forEach((m) => {
      if (m.pending) {
        m.pending = false;
        m.text = 'Ответ не был получен: страница перезагрузилась.';
      }
    });
    const firstUser = messages.find((m) => m.role === 'user');
    return {
      id: String(raw.id || chatUid()),
      title: String(raw.title || makeChatTitle(firstUser && firstUser.text || '')),
      createdAt: Number(raw.createdAt) || Date.now(),
      updatedAt: Number(raw.updatedAt) || Date.now(),
      messages,
    };
  }

  function loadChatStore() {
    try {
      const raw = JSON.parse(localStorage.getItem(CHAT_KEY) || 'null');
      const chats = raw && Array.isArray(raw.chats) ? raw.chats : [];
      chatStore = { chats: chats.map(normalizeChat).filter(Boolean).slice(0, MAX_CHATS) };
    } catch (e) {
      chatStore = { chats: [] };
    }
  }

  function saveChatStore() {
    try {
      localStorage.setItem(CHAT_KEY, JSON.stringify({ chats: chatStore.chats }));
    } catch (e) { /* localStorage может быть недоступен */ }
  }

  function getChat(id) {
    return chatStore.chats.find((c) => c.id === id) || null;
  }

  function touchChat(chat) {
    chat.updatedAt = Date.now();
    const idx = chatStore.chats.indexOf(chat);
    if (idx > 0) {
      chatStore.chats.splice(idx, 1);
      chatStore.chats.unshift(chat);
    }
    saveChatStore();
    renderChatList();
  }

  function createChat(text) {
    const now = Date.now();
    const chat = {
      id: chatUid(),
      title: makeChatTitle(text),
      createdAt: now,
      updatedAt: now,
      messages: [],
    };
    chatStore.chats.unshift(chat);
    if (chatStore.chats.length > MAX_CHATS) chatStore.chats.length = MAX_CHATS;
    saveChatStore();
    return chat;
  }

  function addChatMessage(chat, role, text, pending = false) {
    const msg = {
      id: chatUid('m'),
      role,
      text,
      at: Date.now(),
      pending: !!pending,
    };
    chat.messages.push(msg);
    if (chat.messages.length > MAX_MESSAGES) {
      chat.messages.splice(0, chat.messages.length - MAX_MESSAGES);
    }
    touchChat(chat);
    return msg;
  }

  function renderChatList() {
    if (!chatHistory) return;
    const chats = [...chatStore.chats].sort((a, b) => b.updatedAt - a.updatedAt);
    if (!chats.length) {
      chatHistory.innerHTML = '<div class="history-empty">Пока нет чатов. Задай первый вопрос на главной.</div>';
      return;
    }
    chatHistory.innerHTML = chats.map((c) => `
      <div class="history-item${c.id === activeChatId ? ' is-active' : ''}" data-chat-id="${chatEsc(c.id)}">
        <button class="history-open" type="button" title="${chatEsc(c.title)}">
          <span class="history-title">${chatEsc(c.title)}</span>
          <span class="history-time">${chatEsc(relativeTime(c.updatedAt))}</span>
        </button>
        <button class="history-delete" type="button" data-chat-delete="${chatEsc(c.id)}"
                title="Удалить чат" aria-label="Удалить чат «${chatEsc(c.title)}»">
          <svg class="icon"><use href="#i-trash"></use></svg>
        </button>
      </div>`).join('');
  }

  function deleteChat(id) {
    const chat = getChat(id);
    if (!chat) return;
    const idx = chatStore.chats.indexOf(chat);
    if (idx < 0) return;
    chatStore.chats.splice(idx, 1);
    saveChatStore();
    const wasActive = activeChatId === id;
    if (wasActive) {
      activeChatId = null;
      chatThread?.replaceChildren();
      if (document.body.dataset.view === 'chat') setChatState('home');
    }
    renderChatList();
    toast('Чат удалён');
  }

  const TOOL_UI = Object.freeze({
    run_bash: 'Терминал',
    open_app: 'Открываю приложение',
    open_url: 'Открываю ссылку',
    close_app: 'Закрываю окно',
    list_apps: 'Смотрю окна',
    get_time: 'Время',
    timer: 'Таймер',
    get_weather: 'Погода',
    install_package: 'Установка',
    web_search: 'Веб-поиск',
    read_file: 'Читаю файл',
    remember: 'Память',
    forget: 'Память',
    media_control: 'Медиа',
    system_status: 'Система',
    volume: 'Громкость',
    app_volume: 'Громкость',
    type_dictation: 'Ввод текста',
    briefing: 'Сводка',
    screen: 'Смотрю экран',
    clipboard: 'Буфер обмена',
    search_docs: 'Ищу по файлам',
  });
  const toolLabel = (name) => TOOL_UI[name] || name || 'инструмент';

  function buildTurnProgress(bubble) {
    const box = document.createElement('div');
    box.className = 'turn-progress';
    box.setAttribute('aria-live', 'polite');
    const head = document.createElement('div');
    head.className = 'turn-progress-head';
    const spinner = document.createElement('span');
    spinner.className = 'turn-spinner';
    spinner.setAttribute('aria-hidden', 'true');
    const activity = document.createElement('span');
    activity.className = 'turn-activity';
    activity.textContent = 'Думает…';
    const tool = document.createElement('span');
    tool.className = 'turn-tool';
    tool.hidden = true;
    head.append(spinner, activity, tool);
    const thought = document.createElement('div');
    thought.className = 'turn-thought';
    thought.hidden = true;
    box.append(head, thought);
    bubble.append(box);
  }

  function updateTurnProgress(bubble, data) {
    if (!bubble || !bubble.isConnected) return;
    const box = bubble.querySelector('.turn-progress');
    if (!box) return;
    const activity = box.querySelector('.turn-activity');
    const tool = box.querySelector('.turn-tool');
    const thought = box.querySelector('.turn-thought');
    const phase = String(data.phase || 'thinking');
    const name = String(data.tool || '');
    if (activity) {
      activity.textContent = String(data.activity || '')
        || (phase === 'tool' ? 'Выполняю инструмент' : 'Думает…');
    }
    if (tool) {
      if (phase === 'tool' && name) {
        tool.hidden = false;
        tool.textContent = toolLabel(name);
      } else {
        tool.hidden = true;
        tool.textContent = '';
      }
    }
    const text = String(data.thinking || '').trim();
    if (thought) {
      thought.hidden = !text;
      if (text) {
        thought.textContent = text;
        // Показываем последние четыре строки, а не начало рассуждения.
        thought.scrollTop = thought.scrollHeight;
      } else {
        thought.textContent = '';
      }
    }
    if (chatThread) {
      const nearBottom = chatThread.scrollHeight - chatThread.scrollTop
        - chatThread.clientHeight < 180;
      if (nearBottom) chatThread.scrollTop = chatThread.scrollHeight;
    }
  }

  function startChatProgress(reqId, bubble) {
    if (!reqId || !bubble) return () => {};
    let stopped = false;
    let timer = 0;
    const tick = async () => {
      if (stopped) return;
      const data = await hwApi(
        '/api/chat/progress?id=' + encodeURIComponent(reqId));
      if (stopped) return;
      if (data && data.ok && data.active) updateTurnProgress(bubble, data);
      timer = setTimeout(tick, 260);
    };
    tick();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }

  /* ── безопасный лёгкий Markdown для ответов ассистента ─────────── */
  function renderInlineMarkdown(value) {
    const stash = [];
    const keep = (html) => {
      stash.push(html);
      return '\u0000' + (stash.length - 1) + '\u0000';
    };
    let s = chatEsc(String(value || ''));
    // `код` — до ссылок, чтобы URL внутри кода не стал ссылкой.
    s = s.replace(/`([^`\n]+)`/g, (_, code) => keep('<code>' + code + '</code>'));
    // [подпись](https://…)
    s = s.replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g, (_, label, url) =>
      keep('<a href="' + url + '" target="_blank" rel="noopener noreferrer">' + label + '</a>'));
    // Голые ссылки, но без завершающей пунктуации.
    s = s.replace(/https?:\/\/[^\s<>"']+/g, (raw) => {
      let url = raw;
      let tail = '';
      while (/[.,;:!?]$/.test(url)) {
        tail = url.slice(-1) + tail;
        url = url.slice(0, -1);
      }
      while (url.endsWith(')') &&
             (url.match(/\(/g) || []).length < (url.match(/\)/g) || []).length) {
        tail = ')' + tail;
        url = url.slice(0, -1);
      }
      return keep('<a href="' + url + '" target="_blank" rel="noopener noreferrer">'
        + url + '</a>') + tail;
    });
    s = s.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/__([^_\n]+)__/g, '<strong>$1</strong>');
    s = s.replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s).,!?:;]|$)/g, '$1<em>$2</em>');
    s = s.replace(/\u0000(\d+)\u0000/g, (_, idx) => stash[Number(idx)] || '');
    return s;
  }

  function renderAssistantHtml(value) {
    const raw = String(value || '').replace(/\r\n?/g, '\n');
    const lines = raw.split('\n');
    let html = '';
    let paragraph = [];
    let list = '';
    let inCode = false;
    let codeLines = [];
    const flushParagraph = () => {
      if (paragraph.length) {
        html += '<p>' + paragraph.map(renderInlineMarkdown).join('<br>') + '</p>';
        paragraph = [];
      }
    };
    const closeList = () => {
      if (list) {
        html += '</' + list + '>';
        list = '';
      }
    };
    const flushCode = () => {
      if (!inCode) return;
      html += '<pre><code>' + chatEsc(codeLines.join('\n')) + '</code></pre>';
      inCode = false;
      codeLines = [];
    };
    for (const line of lines) {
      const trimmed = line.trim();
      if (inCode) {
        if (/^```/.test(trimmed)) flushCode();
        else codeLines.push(line);
        continue;
      }
      if (/^```/.test(trimmed)) {
        flushParagraph();
        closeList();
        inCode = true;
        codeLines = [];
        continue;
      }
      if (!trimmed) {
        flushParagraph();
        closeList();
        continue;
      }
      let m = trimmed.match(/^(\d+)[.)]\s+(.*)$/);
      if (m) {
        flushParagraph();
        if (list !== 'ol') {
          closeList();
          html += '<ol>';
          list = 'ol';
        }
        html += '<li>' + renderInlineMarkdown(m[2]) + '</li>';
        continue;
      }
      m = trimmed.match(/^[-*•]\s+(.*)$/);
      if (m) {
        flushParagraph();
        if (list !== 'ul') {
          closeList();
          html += '<ul>';
          list = 'ul';
        }
        html += '<li>' + renderInlineMarkdown(m[1]) + '</li>';
        continue;
      }
      m = trimmed.match(/^#{1,6}\s+(.*)$/);
      if (m) {
        flushParagraph();
        closeList();
        html += '<div class="md-heading">' + renderInlineMarkdown(m[1]) + '</div>';
        continue;
      }
      closeList();
      paragraph.push(line.replace(/\s+$/, ''));
    }
    flushParagraph();
    closeList();
    flushCode();
    return html || chatEsc(raw);
  }

  function fillBubble(bubble, role, text) {
    if (!bubble) return;
    if (role === 'assistant') bubble.innerHTML = renderAssistantHtml(text);
    else bubble.textContent = text;
  }

  function makeBubble(role, text, pending = false, msgId = '') {
    const bubble = document.createElement('article');
    bubble.className = 'bubble ' + role + (pending ? ' is-pending' : '');
    if (pending) buildTurnProgress(bubble);
    else fillBubble(bubble, role, text);
    if (msgId) bubble.dataset.msgId = msgId;
    return bubble;
  }

  function renderChatMessages(chat) {
    if (!chatThread) return;
    chatThread.replaceChildren();
    chat.messages.forEach((m) => {
      chatThread.appendChild(makeBubble(m.role, m.pending ? '…' : m.text, m.pending, m.id));
    });
  }

  function scrollThreadBottom(smooth = true) {
    if (!chatThread) return;
    chatThread.scrollTo({ top: chatThread.scrollHeight, behavior: smooth ? 'smooth' : 'auto' });
  }

  function openChat(id) {
    const chat = getChat(id);
    if (!chat) return;
    activeChatId = chat.id;
    renderChatMessages(chat);
    renderChatList();
    showThread();
    setSidebar(false);
    requestAnimationFrame(() => scrollThreadBottom(false));
  }

  function showHome(focus = false) {
    activeChatId = null;
    chatScrollTop = 0;
    chatThread?.replaceChildren();
    renderChatList();
    syncRoute('chat');
    setView('chat', { state: 'home' });
    if (focus) prompt?.focus({ preventScroll: true });
  }

  // Возврат на «Главную» после другой вкладки: показываем то, что было
  // открыто — последний диалог, а если на главной уже начат новый диалог
  // (activeChatId пуст), остаёмся на нём. Новый диалог сбрасывается только
  // явными кнопками «Новый диалог»/«Новый чат».
  function restoreChatView(focus = false) {
    const chat = activeChatId ? getChat(activeChatId) : null;
    setView('chat');
    if (chat) {
      activeChatId = chat.id;
      if (chatThread && !chatThread.children.length) {
        renderChatMessages(chat);
      }
      setChatState('thread');
      renderChatList();
      requestAnimationFrame(() => {
        if (!chatThread) return;
        chatThread.scrollTop = chatScrollTop > 0
          ? chatScrollTop : chatThread.scrollHeight;
      });
      return;
    }
    activeChatId = null;
    if (chatThread && chatThread.children.length) chatThread.replaceChildren();
    setChatState('home');
    renderChatList();
    if (focus) prompt?.focus({ preventScroll: true });
  }

  function beginTurn(text) {
    let chat = null;
    if (document.body.dataset.chatState === 'thread' && activeChatId) {
      chat = getChat(activeChatId);
    }
    if (!chat) {
      chat = createChat(text);
      activeChatId = chat.id;
    }
    addChatMessage(chat, 'user', text);
    const pendingMsg = addChatMessage(chat, 'assistant', '…', true);
    renderChatMessages(chat);
    renderChatList();
    showThread();
    requestAnimationFrame(() => scrollThreadBottom(true));
    return { chat, pendingMsg };
  }

  loadChatStore();
  renderChatList();

  function setSidebar(open) {
    sidebarOpen = open;
    sidebar?.classList.toggle('open', open);
    sidebar?.setAttribute('aria-hidden', String(!open));
    railToggle?.classList.toggle('active', open);
    if (railToggle) railToggle.title = open ? 'Скрыть панель' : 'Показать панель';
    if (sidebar && 'inert' in sidebar) sidebar.inert = !open;
    if (open) renderChatList();
  }

  function measureComposerRise() {
    if (!homeContent || !homeComposer || !bottomComposer) return 0;
    const homeTop = homeComposer.getBoundingClientRect().top;
    const bottomGap = 10;
    const targetTop = window.innerHeight - bottomGap - bottomComposer.offsetHeight;
    return Math.round(homeTop - targetTop);
  }

  function updateComposerRise() {
    if (!bottomComposer) return;
    bottomComposer.style.setProperty('--composer-rise', `${measureComposerRise()}px`);
  }

  function setChatState(state) {
    updateComposerRise();
    document.body.dataset.chatState = state;
    const isHome = state === 'home';
    if (homeContent) {
      homeContent.inert = !isHome;
      homeContent.setAttribute('aria-hidden', String(!isHome));
    }
    if (homeDashboard) {
      homeDashboard.inert = !isHome;
      homeDashboard.setAttribute('aria-hidden', String(!isHome));
    }
    if (chatThread) {
      chatThread.inert = isHome;
      chatThread.setAttribute('aria-hidden', String(isHome));
    }
    if (!isHome && typeof window.__closeWidgetEditor === 'function') {
      window.__closeWidgetEditor();
    }
    if (isHome) {
      homeContent?.scrollTo({ top: 0, behavior: 'smooth' });
    }
  }

  function routeFromPath(pathname) {
    const path = String(pathname || '/').replace(/\/+$/, '') || '/';
    if (ROUTE_VIEWS[path]) {
      const view = ROUTE_VIEWS[path];
      const cfg = SUB_ROUTE_CONFIG[view];
      const tab = cfg ? cfg.defaultTab : null;
      return { view, tab, path: cfg ? cfg.tabs[tab] : VIEW_ROUTES[view] };
    }
    const parts = path.split('/').filter(Boolean);
    if (parts.length === 2 && SUB_ROUTE_CONFIG[parts[0]]) {
      const view = parts[0];
      const cfg = SUB_ROUTE_CONFIG[view];
      const tab = cfg.tabs[parts[1]] ? parts[1] : cfg.defaultTab;
      return { view, tab, path: cfg.tabs[tab] };
    }
    return null;
  }

  function routePathFor(view, tab = null) {
    const cfg = SUB_ROUTE_CONFIG[view];
    if (!cfg) return VIEW_ROUTES[view];
    const safeTab = cfg.tabs[tab] ? tab : cfg.defaultTab;
    return cfg.tabs[safeTab];
  }

  function syncRoute(view, mode = 'push', tab = null) {
    if (location.protocol === 'file:') return;
    const cfg = SUB_ROUTE_CONFIG[view];
    const safeTab = cfg ? (cfg.tabs[tab] ? tab : cfg.defaultTab) : null;
    const path = cfg ? routePathFor(view, safeTab) : VIEW_ROUTES[view];
    if (!path || location.pathname === path) return;
    const state = cfg ? { view, tab: safeTab } : { view };
    if (mode === 'replace') history.replaceState(state, '', path);
    else history.pushState(state, '', path);
  }

  function syncTabRoute(view, tab) {
    const cfg = SUB_ROUTE_CONFIG[view];
    if (!cfg || !cfg.tabs[tab]) return;
    syncRoute(view, 'push', tab);
  }

  function navigateToView(view, options = {}) {
    if (!VIEW_ROUTES[view]) return;
    const cfg = SUB_ROUTE_CONFIG[view];
    const tab = cfg ? (cfg.tabs[options.tab] ? options.tab : cfg.defaultTab) : null;
    if (options.push !== false) {
      syncRoute(view, options.replace ? 'replace' : 'push', tab);
    }
    if (view === 'chat') {
      restoreChatView(!!options.focus);
      return;
    }
    setView(view);
    if (cfg) selectViewTab(view, tab, { animate: options.animateTabs !== false });
    if (view === 'ai') loadAiTab();
    if (view === 'voice') loadVoiceTab();
    if (view === 'settings') loadSettingsTab();
    if (view === 'commands') window.__cmdReloadAiProviders?.();
  }

  function applyRouteFromLocation(options = {}) {
    if (location.protocol === 'file:') {
      navigateToView('chat', { push: false });
      return;
    }
    const cleanPath = String(location.pathname || '/').replace(/\/+$/, '') || '/';
    if (cleanPath === '/step/1' || cleanPath === '/step/2') {
      if (location.pathname !== cleanPath) {
        history.replaceState({ view: 'chat' }, '', cleanPath);
      }
      navigateToView('chat', { push: false, animateTabs: options.animateTabs !== false });
      return;
    }
    const match = routeFromPath(location.pathname);
    if (!match) {
      history.replaceState({ view: 'chat' }, '', VIEW_ROUTES.chat);
      navigateToView('chat', { push: false });
      return;
    }
    if (location.pathname !== match.path) {
      const state = match.tab ? { view: match.view, tab: match.tab } : { view: match.view };
      history.replaceState(state, '', match.path);
    }
    navigateToView(match.view, {
      push: false,
      tab: match.tab,
      animateTabs: options.animateTabs !== false,
    });
  }

  function setView(view, options = {}) {
    const prevView = document.body.dataset.view;
    if (prevView === 'chat' && view !== 'chat' && chatThread
        && document.body.dataset.chatState === 'thread') {
      chatScrollTop = chatThread.scrollTop;
    }
    closeAllCustomSelects();
    if (sidebarOpen) setSidebar(false);
    if (view !== 'chat' && typeof window.__closeWidgetEditor === 'function') {
      window.__closeWidgetEditor();
    }
    document.body.dataset.view = view;
    panels.forEach((panel) => {
      panel.classList.toggle('active', panel.dataset.panel === view);
    });
    if (typeof window.__syncThumbs === 'function') {
      window.__syncThumbs();
      requestAnimationFrame(() => window.__syncThumbs());
    }
    navItems.forEach((item) => {
      const active = item.dataset.nav === view;
      item.classList.toggle('active', active);
      if (active) item.setAttribute('aria-current', 'page');
      else item.removeAttribute('aria-current');
    });
    document.title = VIEW_TITLES[view] || 'Астра';
    try {
      window.dispatchEvent(new CustomEvent('astra:agents-view', {
        detail: { active: view === 'agents', view, prevView: prevView || '' },
      }));
    } catch (e) { /* ignore */ }
    if (view === 'chat' && options.state) {
      setChatState(options.state);
      if (options.state === 'thread') {
        chatThread?.scrollTo({ top: 0 });
      }
    }
    if (view === 'dashboard') {
      $('.dash-view')?.scrollTo({ top: 0 });
    }
    if (view === 'commands') {
      requestAnimationFrame(() => updateConnectors());
    }
    if (view === 'companion') {
      requestAnimationFrame(() => syncCompanionOutlineFromScroll());
    }
  }

  function showThread() {
    syncRoute('chat');
    setView('chat', { state: 'thread' });
  }

  navItems.forEach((item) => {
    item.addEventListener('click', () => {
      const view = item.dataset.nav;
      if (!VIEW_ROUTES[view]) {
        const label = item.textContent.trim();
        toast(`«${label}» пока не подключены`);
        return;
      }
      navigateToView(view);
    });
  });

  railToggle?.addEventListener('click', () => setSidebar(!sidebarOpen));
  $('#sidebarClose')?.addEventListener('click', () => setSidebar(false));
  $('#newChat')?.addEventListener('click', () => {
    setSidebar(false);
    showHome(true);
    toast('Новый диалог');
  });
  sidebarNew?.addEventListener('click', () => {
    setSidebar(false);
    showHome(true);
    toast('Новый чат');
  });
  chatHistory?.addEventListener('click', (event) => {
    const del = event.target.closest('[data-chat-delete]');
    if (del) {
      event.preventDefault();
      event.stopPropagation();
      deleteChat(del.dataset.chatDelete);
      return;
    }
    const item = event.target.closest('.history-item[data-chat-id]');
    if (!item) return;
    openChat(item.dataset.chatId);
  });

  /* ── home widgets: real data, polled every 5s ─────────────────── */
  const HW_BASES = ['', 'http://127.0.0.1:8899'];
  const hwApi = async (path, method = 'GET', body) => {
    for (const base of HW_BASES) {
      try {
        const opts = { method, cache: 'no-store' };
        if (body !== undefined) {
          opts.headers = { 'Content-Type': 'application/json' };
          opts.body = JSON.stringify(body);
        }
        const r = await fetch(base + path, opts);
        if (r.ok) return await r.json();
      } catch (e) { /* try next base */ }
    }
    return null;
  };

  const $hw = (id) => document.getElementById(id);
  const fmtGb = (n) => (Math.abs(n - Math.round(n)) < 0.05 ? String(Math.round(n)) : n.toFixed(1));
  const fmtTime = (s) => {
    s = Math.max(0, Math.round(s || 0));
    return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
  };
  const WMO_RU = {
    0: 'Ясно', 1: 'Малооблачно', 2: 'Облачно', 3: 'Пасмурно', 45: 'Туман', 48: 'Изморозь',
    51: 'Морось', 53: 'Морось', 55: 'Сильная морось', 56: 'Ледяная морось', 57: 'Ледяная морось',
    61: 'Дождь', 63: 'Дождь', 65: 'Сильный дождь', 66: 'Ледяной дождь', 67: 'Ледяной дождь',
    71: 'Снег', 73: 'Снег', 75: 'Сильный снег', 77: 'Снежные зёрна',
    80: 'Ливень', 81: 'Ливень', 82: 'Сильный ливень', 85: 'Снегопад', 86: 'Сильный снегопад',
    95: 'Гроза', 96: 'Гроза с градом', 99: 'Гроза с градом',
  };
  const wmoIcon = (code) => (code <= 0 ? '#i-sun' : code === 1 ? '#i-weather' : '#i-cloud');

  const updateHomeArt = (url) => {
    const box = document.querySelector('.hw-art');
    if (!box) return;
    const art = (url && !playerArtBlocked(url)) ? String(url) : '';
    const current = box.querySelector('.hw-art-img');
    if (!art) {
      if (current) current.remove();
      box.dataset.art = '';
      box.classList.remove('has-art');
      return;
    }
    if (current && current.dataset.art === art && box.dataset.art === art) {
      box.classList.add('has-art');
      return;
    }
    // Новый элемент на каждую смену обложки: старый error/load не должен
    // применяться к новому треку, а браузер обязан перезапросить картинку.
    if (current) current.remove();
    const img = document.createElement('img');
    img.className = 'hw-art-img';
    img.alt = '';
    img.decoding = 'async';
    img.dataset.art = art;
    img.addEventListener('load', () => {
      if (failedPlayerArt.has(art)) {
        failedPlayerArt.delete(art);
        playerArtFailedAt.delete(art);
      }
    });
    img.addEventListener('error', () => {
      if (box.querySelector('.hw-art-img') !== img) return;
      markPlayerArtFailed(art);
      img.remove();
      box.dataset.art = '';
      box.classList.remove('has-art');
    });
    box.dataset.art = art;
    box.classList.add('has-art');
    box.appendChild(img);
    img.src = art;
  };

  const renderPlayer = (p) => {
    homePlayer = p || null;
    if (!p) return;
    const has = p.available !== false && !!p.title;
    const title = $hw('hwTrackTitle');
    if (title) title.textContent = has ? p.title : 'Ничего не играет';
    homePlayerArt = has && p.art_url ? String(p.art_url) : '';
    updateHomeArt(homePlayerArt);
    const artist = $hw('hwTrackArtist');
    if (artist) artist.textContent = has ? (p.artist || '') : '';
    const src = $hw('hwTrackSrc');
    if (src) src.textContent = has ? (p.source || '') : '';
    const pos = $hw('hwPos');
    const len = $hw('hwLen');
    const seek = $hw('hwSeek');
    if (has && p.length) {
      const cur = Math.min(p.position || 0, p.length);
      if (pos) pos.textContent = fmtTime(cur);
      if (len) len.textContent = fmtTime(p.length);
      if (seek) seek.style.width = (cur / p.length * 100).toFixed(1) + '%';
    } else {
      if (pos) pos.textContent = '--:--';
      if (len) len.textContent = '--:--';
      if (seek) seek.style.width = '0%';
    }
    const idle = p.available === false;
    const play = $hw('homePlay');
    if (play) {
      const use = play.querySelector('use');
      if (use) use.setAttribute('href', p.playing ? '#i-pause' : '#i-play');
      play.disabled = idle;
      play.title = p.playing ? 'Пауза' : 'Воспроизвести';
    }
    ['hwPrev', 'hwNext'].forEach((id) => {
      const el = $hw(id);
      if (el) el.disabled = idle;
    });
    const card = $hw('hwPlayer');
    if (card) card.classList.toggle('is-idle', idle);
  };

  const renderWidgets = (d) => {
    if (d.weather) {
      const temp = $hw('hwTemp');
      if (temp) temp.textContent = Math.round(d.weather.temp) + '°C';
      const desc = $hw('hwDesc');
      if (desc) desc.textContent = WMO_RU[d.weather.code] || '—';
      const use = $hw('hwWeatherUse');
      const href = wmoIcon(d.weather.code);
      if (use && use.getAttribute('href') !== href) use.setAttribute('href', href);
    }
    if (d.rates && d.rates.usd) {
      const val = $hw('hwCurValue');
      if (val) val.textContent = d.rates.usd.toFixed(2).replace('.', ',') + ' ₽';
      if (d.rates.change != null) {
        const chg = $hw('hwCurChange');
        if (chg) {
          const up = d.rates.change >= 0;
          chg.textContent = (up ? '↑' : '↓')
            + Math.abs(d.rates.change).toFixed(2).replace('.', ',') + '%';
          chg.style.color = up ? '#3fb950' : '#e5484d';
        }
      }
    }
    if (d.ram) {
      const val = $hw('statRamVal');
      if (val) {
        val.innerHTML = d.ram.pct + '% <i>(' + fmtGb(d.ram.used) + '/'
          + fmtGb(d.ram.total) + ' ГБ)</i>';
      }
      const bar = $hw('statRamBar');
      if (bar) bar.style.width = d.ram.pct + '%';
    }
    if (d.cpu) {
      const val = $hw('statCpuVal');
      if (val) {
        val.innerHTML = Math.round(d.cpu.pct) + '%'
          + (d.cpu.temp != null ? ' <i>' + d.cpu.temp + '°</i>' : '');
      }
      const bar = $hw('statCpuBar');
      if (bar) bar.style.width = Math.round(d.cpu.pct) + '%';
    }
    const vramRow = $hw('statVramRow');
    if (vramRow) {
      if (d.vram) {
        vramRow.style.display = '';
        const val = $hw('statVramVal');
        if (val) {
          val.innerHTML = d.vram.pct + '% <i>(' + fmtGb(d.vram.used) + '/'
            + fmtGb(d.vram.total) + ' ГБ)</i>';
        }
        const bar = $hw('statVramBar');
        if (bar) bar.style.width = d.vram.pct + '%';
      } else {
        vramRow.style.display = 'none';
      }
    }
    if (d.player) renderPlayer(d.player);

    /* статус голосового ассистента (чип внизу справа) */
    if (d.jarvis) {
      const chip = $hw('jarvisChip');
      const label = $hw('jarvisChipText');
      const title = $hw('homeTitleText');
      const mode = d.jarvis.mode || 'offline';
      const name = String(d.jarvis.name || 'Астра');
      const female = String(d.jarvis.gender || '').toLowerCase() === 'female';
      if (title) title.textContent = `${female ? 'твоя' : 'твой'} ${name}`;
      const NAMES = {
        waiting: `${name}: жду`,
        listening: `${name}: слушаю`,
        thinking: `${name}: думаю`,
        speaking: `${name}: говорит`,
        offline: `Запустить ${name}`,
      };
      if (chip) {
        chip.dataset.mode = mode;
        chip.title = mode === 'offline'
          ? `Запустить ${name}`
          : `Клик — открыть микрофон ${name} (голосовая команда)`;
      }
      if (label) label.textContent = NAMES[mode] || (name + ': ' + mode);
      const stop = $hw('jarvisStop');
      if (stop) {
        stop.hidden = mode === 'offline';
        stop.title = 'Остановить ассистента';
      }
      const restart = $hw('jarvisRestart');
      if (restart) {
        restart.hidden = mode === 'offline';
        restart.title = `Перезапустить ${name}`;
      }
    }
    if (typeof window.__wbRefreshLive === 'function') window.__wbRefreshLive();
  };

  const refreshWidgets = async () => {
    const data = await hwApi('/api/widgets');
    if (data && !data.error) {
      window.__hwData = data;
      renderWidgets(data);
    }
  };
  // Плеер обновляем отдельным лёгким запросом: смена трека и обложки не
  // должна ждать медленные виджеты и не зависит от их перерисовки.
  const refreshPlayer = async () => {
    const player = await hwApi('/api/player');
    if (!player || player.error) return;
    if (!window.__hwData) window.__hwData = {};
    window.__hwData.player = player;
    renderPlayer(player);
    if (typeof window.__wbRefreshLive === 'function') window.__wbRefreshLive();
  };
  refreshWidgets();
  setInterval(refreshWidgets, 5000);
  refreshPlayer();
  setInterval(refreshPlayer, 2000);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) {
      refreshWidgets();
      refreshPlayer();
    }
  });
  window.addEventListener('focus', () => { refreshPlayer(); });

  const hwControl = async (cmd) => {
    await hwApi('/api/player/' + cmd, 'POST');
    refreshWidgets();
    refreshPlayer();
  };
  $hw('homePlay')?.addEventListener('click', () => hwControl('toggle'));
  $hw('hwPrev')?.addEventListener('click', () => hwControl('previous'));
  $hw('hwNext')?.addEventListener('click', () => hwControl('next'));

  const stopAssistant = async () => {
    toast('Останавливаю ассистента…');
    const res = await pultApi('/assistant-stop', 'POST', {});
    toast(res && res.ok ? (res.msg || 'Ассистент остановлен')
      : 'Не вышло: ' + ((res && res.error) || ''));
    setTimeout(() => {
      refreshWidgets();
      const view = document.body.dataset.view;
      if (view === 'voice') loadVoiceTab();
      else if (view === 'ai') refreshVoiceLive();
    }, 1200);
  };
  $hw('jarvisStop')?.addEventListener('click', stopAssistant);

  const restartAssistant = async () => {
    const buttons = [$hw('jarvisRestart'), document.getElementById('vRestart')].filter(Boolean);
    if (buttons.some((btn) => btn.disabled)) return;
    buttons.forEach((btn) => { btn.disabled = true; });
    toast('Перезапускаю ассистента…');
    const res = await pultApi('/assistant-restart', 'POST', {});
    toast(res && res.ok ? (res.msg || 'Ассистент перезапущен')
      : 'Не вышло: ' + ((res && res.error) || ''));
    setTimeout(() => {
      buttons.forEach((btn) => { btn.disabled = false; });
      refreshWidgets();
      const view = document.body.dataset.view;
      if (view === 'voice') loadVoiceTab();
      else if (view === 'ai') refreshVoiceLive();
    }, 5000);
  };
  $hw('jarvisRestart')?.addEventListener('click', restartAssistant);

  /* чип статуса: клик — микрофон (запущен) или запуск (выключен) */
  $hw('jarvisChip')?.addEventListener('click', async () => {
    const mode = (window.__hwData && window.__hwData.jarvis
      ? window.__hwData.jarvis.mode : 'offline') || 'offline';
    if (mode === 'offline') {
      const res = await hwApi('/api/jarvis/launch', 'POST');
      if (res && res.ok) {
        toast(res.already ? 'Ассистент уже запущен' : 'Запускаю ассистента…');
      } else {
        toast('Не удалось запустить: ' + ((res && res.reason) || 'сервер недоступен'));
      }
    } else {
      const res = await hwApi('/api/jarvis/mic', 'POST');
      toast(res && res.ok ? 'Ассистент слушает — говори' : 'Микрофон не открылся');
    }
    refreshWidgets();
    setTimeout(refreshWidgets, 1200);
  });

  /* диктовка: кнопка микрофона в композере → текст в поле (без озвучки) */
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  $$('.composer-btn[title="Голосовой ввод"]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const input = btn.closest('form')?.querySelector('input');
      if (!input) return;
      if (!SR) {
        toast('Диктовка не поддерживается этим браузером');
        return;
      }
      if (btn.classList.contains('is-rec')) return;
      const rec = new SR();
      const base = input.value ? input.value + ' ' : '';
      rec.lang = 'ru-RU';
      rec.interimResults = true;
      rec.maxAlternatives = 1;
      rec.onresult = (event) => {
        let txt = '';
        for (let i = event.resultIndex; i < event.results.length; i += 1) {
          txt += event.results[i][0].transcript;
        }
        input.value = base + txt;
      };
      rec.onend = () => {
        btn.classList.remove('is-rec');
        toast('Диктовка окончена');
      };
      rec.onerror = (event) => {
        btn.classList.remove('is-rec');
        toast('Диктовка: ' + (event.error === 'not-allowed'
          ? 'нет доступа к микрофону' : event.error));
      };
      try {
        rec.start();
        btn.classList.add('is-rec');
        toast('Говорите…');
      } catch (e) {
        toast('Диктовка уже идёт');
      }
    });
  });


  /* Пока идёт любой запрос к ассистенту, компаньон печатает: avatar.js
     следит за data-assistant-busy на body. Счётчик нужен, если запросы
     случайно пересекутся. */
  let assistantWorkCount = 0;
  function markAssistantWorkStart() {
    assistantWorkCount += 1;
    document.body.dataset.assistantBusy = '1';
    let finished = false;
    return () => {
      if (finished) return;
      finished = true;
      assistantWorkCount = Math.max(0, assistantWorkCount - 1);
      if (!assistantWorkCount) delete document.body.dataset.assistantBusy;
    };
  }

  forms.forEach((form) => {
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      const input = form.querySelector('input');
      const text = input?.value.trim() ?? '';
      if (!text) return;

      const progressId = chatUid('r');
      const { chat, pendingMsg } = beginTurn(text);
      input.value = '';
      const pendingBubble = chatThread?.querySelector(
        `[data-msg-id="${pendingMsg.id}"]`);
      const stopProgress = startChatProgress(progressId, pendingBubble);
      const finishAssistantWork = markAssistantWorkStart();

      hwApi('/api/chat', 'POST', {
        text, progress_id: progressId,
      }).then((res) => {
        let reply;
        if (res && res.ok && res.reply) {
          reply = res.reply;
        } else if (res && res.ok && res.code) {
          reply = 'Ассистент не смог ответить: сбой обращения к LLM (см. лог).';
        } else if (res && res.ok) {
          reply = 'Готово.';
        } else if (!res) {
          reply = 'Сервер недоступен — запусти python3 server.py.';
        } else if (res.reason === 'offline') {
          reply = 'Ассистент выключен. Нажми «Запустить» внизу справа.';
        } else if (res.reason === 'busy') {
          reply = 'Ассистент занят другим запросом, повтори чуть позже.';
        } else if (res.reason === 'restarted') {
          reply = 'Ассистент перезапустился — повтори запрос.';
        } else if (res.reason === 'timeout') {
          reply = 'Ассистент не ответил за 3 минуты.';
        } else {
          reply = 'Ошибка: ' + res.reason;
        }

        const replyMessages = Array.isArray(res?.messages)
          ? res.messages.map((part) => String(part ?? '').trim()).filter(Boolean)
          : [];
        const parts = replyMessages.length ? replyMessages : [reply];
        const [firstReply, ...restReplies] = parts;
        pendingMsg.text = firstReply;
        pendingMsg.pending = false;
        const extraMessages = restReplies.map((part) => addChatMessage(chat, 'assistant', part));
        touchChat(chat);

        if (activeChatId === chat.id && chatThread) {
          const bubble = chatThread.querySelector(`[data-msg-id="${pendingMsg.id}"]`);
          if (bubble) {
            fillBubble(bubble, 'assistant', firstReply);
            bubble.classList.remove('is-pending');
          }
          extraMessages.forEach((msg) => {
            chatThread.appendChild(makeBubble('assistant', msg.text, false, msg.id));
          });
          const lastBubble = extraMessages.length
            ? chatThread.querySelector(`[data-msg-id="${extraMessages[extraMessages.length - 1].id}"]`)
            : bubble;
          lastBubble?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        }
      }).finally(() => {
        stopProgress();
        finishAssistantWork();
      });
    });
  });

  /* ── вкладки ИИ и Голос: готовые API jarvis_web через прокси ──── */
  const pultApi = async (sub, method = 'GET', body) => {
    try {
      const opts = { method, cache: 'no-store' };
      if (body !== undefined) {
        opts.headers = { 'Content-Type': 'application/json' };
        opts.body = JSON.stringify(body);
      }
      const r = await fetch('/api/pult' + sub, opts);
      return await r.json();
    } catch (e) {
      return { ok: false, error: 'сервер недоступен' };
    }
  };
  const pval = (id) => {
    const el = document.getElementById(id);
    return el ? String(el.value || '') : '';
  };
  const pchk = (id) => {
    const el = document.getElementById(id);
    return !!(el && el.checked);
  };

  /* ── выпадающие списки в стиле интерфейса ─────────────────────
     Нативный <select> оставляем источником значения для pval()/change,
     но прячем: его раскрытый список рисует ОС и он выбивается из темы.
     Вместо него — кнопка и отдельное меню, прикреплённое к body, чтобы
     карточки с overflow:hidden его не обрезали. */
  const customSelectStates = new Set();
  const customSelectByElement = new WeakMap();

  function customSelectLabel(select) {
    let label = null;
    document.querySelectorAll('label[for]').forEach((item) => {
      if (item.htmlFor === select.id) label = item;
    });
    if (!label) label = select.closest('label');
    const title = label?.querySelector('.field-label')?.textContent
      || select.getAttribute('aria-label') || label?.textContent || 'Выбор';
    return { label, title: title.trim() };
  }

  const selectOptionLabel = (option) => (option
    ? (option.dataset.label || option.textContent || '') : '');
  const selectOptionNote = (option) => (option && option.dataset.note) || '';

  function paintSelectNote(el, text) {
    if (!el) return;
    el.textContent = text || '';
    el.hidden = !text;
    el.classList.toggle('is-missing', text === '(отсутствует)');
    el.classList.toggle('is-idle', text === '(не запущен)');
  }

  function syncCustomSelect(select) {
    const st = customSelectByElement.get(select);
    if (!st) return;
    const index = select.selectedIndex;
    const option = select.options[index];
    st.valueEl.textContent = selectOptionLabel(option);
    paintSelectNote(st.valueNote, selectOptionNote(option));
    st.trigger.disabled = select.disabled;
    st.trigger.setAttribute('aria-disabled', String(select.disabled));
    st.options.forEach((btn, i) => {
      const on = i === index;
      const opt = select.options[i];
      btn.setAttribute('aria-selected', String(on));
      btn.classList.toggle('is-selected', on);
      const labelEl = btn.querySelector('.ui-select-option-label');
      if (labelEl) labelEl.textContent = selectOptionLabel(opt);
      paintSelectNote(btn.querySelector('.ui-select-note'),
        selectOptionNote(opt));
    });
    st.trigger.setAttribute(
      'aria-activedescendant',
      index >= 0 && st.options[index] ? st.options[index].id : '');
  }

  function closeCustomSelect(st, focusTrigger = false) {
    if (!st || st.menu.hidden) return;
    st.menu.hidden = true;
    st.trigger.setAttribute('aria-expanded', 'false');
    st.wrap.classList.remove('is-open');
    st.active = -1;
    if (focusTrigger) st.trigger.focus({ preventScroll: true });
  }

  function closeAllCustomSelects() {
    customSelectStates.forEach((st) => closeCustomSelect(st));
  }

  function positionCustomMenu(st) {
    const rect = st.trigger.getBoundingClientRect();
    const width = Math.round(rect.width);
    const menuHeight = st.menu.offsetHeight;
    const below = window.innerHeight - rect.bottom - 8;
    const above = rect.top - 8;
    const openUp = menuHeight > below && above > below;
    const left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8));
    st.menu.style.width = `${width}px`;
    st.menu.style.left = `${Math.round(left)}px`;
    st.menu.classList.toggle('is-up', openUp);
    st.menu.style.top = openUp
      ? `${Math.round(Math.max(8, rect.top - menuHeight - 6))}px`
      : `${Math.round(rect.bottom + 6)}px`;
  }

  function setCustomActive(st, index) {
    if (!st.options.length) return;
    const count = st.options.length;
    st.active = ((index % count) + count) % count;
    st.options.forEach((btn, i) => {
      btn.classList.toggle('is-active', i === st.active);
    });
    const active = st.options[st.active];
    if (!active) return;
    st.trigger.setAttribute('aria-activedescendant', active.id);
    active.focus({ preventScroll: true });
    active.scrollIntoView({ block: 'nearest' });
  }

  function openCustomSelect(st) {
    if (!st || st.trigger.disabled) return;
    customSelectStates.forEach((other) => {
      if (other !== st) closeCustomSelect(other);
    });
    st.menu.hidden = false;
    st.trigger.setAttribute('aria-expanded', 'true');
    st.wrap.classList.add('is-open');
    positionCustomMenu(st);
    setCustomActive(st, Math.max(0, st.select.selectedIndex));
  }

  function chooseCustomOption(st, index) {
    if (!st || index < 0 || index >= st.select.options.length) return;
    st.select.selectedIndex = index;
    syncCustomSelect(st.select);
    closeCustomSelect(st, true);
    st.select.dispatchEvent(new Event('change', { bubbles: true }));
  }

  function enhanceSelect(select) {
    if (!select || select.dataset.customSelect === '1') return;
    select.dataset.customSelect = '1';
    const wrap = document.createElement('div');
    wrap.className = 'ui-select';
    select.parentNode.insertBefore(wrap, select);
    wrap.appendChild(select);
    select.classList.add('ui-select-native');
    select.tabIndex = -1;
    select.setAttribute('aria-hidden', 'true');

    const trigger = document.createElement('button');
    trigger.type = 'button';
    trigger.className = 'panel-select ui-select-trigger';
    trigger.id = `${select.id || 'select'}-trigger`;
    trigger.setAttribute('role', 'combobox');
    trigger.setAttribute('aria-haspopup', 'listbox');
    trigger.setAttribute('aria-expanded', 'false');
    trigger.innerHTML = '<span class="ui-select-value">'
      + '<span class="ui-select-value-label"></span>'
      + '<span class="ui-select-note ui-select-value-note" hidden></span>'
      + '</span>'
      + '<svg class="icon ui-select-chevron" aria-hidden="true">'
      + '<use href="#i-chevron-down"></use></svg>';

    const menu = document.createElement('div');
    menu.className = 'ui-select-menu';
    menu.id = `${trigger.id}-menu`;
    menu.setAttribute('role', 'listbox');
    menu.hidden = true;
    trigger.setAttribute('aria-controls', menu.id);

    const options = [...select.options].map((option, index) => {
      if (!option.dataset.label) option.dataset.label = option.textContent;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'ui-select-option';
      btn.id = `${menu.id}-opt-${index}`;
      btn.dataset.value = option.value;
      btn.setAttribute('role', 'option');
      btn.setAttribute('aria-selected', 'false');
      const main = document.createElement('span');
      main.className = 'ui-select-option-main';
      const text = document.createElement('span');
      text.className = 'ui-select-option-label';
      text.textContent = option.dataset.label;
      const note = document.createElement('span');
      note.className = 'ui-select-note';
      note.hidden = true;
      main.append(text, note);
      btn.appendChild(main);
      menu.appendChild(btn);
      return btn;
    });
    wrap.appendChild(trigger);
    document.body.appendChild(menu);

    const labelInfo = customSelectLabel(select);
    if (labelInfo.label) labelInfo.label.htmlFor = trigger.id;
    trigger.setAttribute(
      'aria-label',
      select.getAttribute('aria-label') || labelInfo.title || 'Выбор');
    if (select.title) trigger.title = select.title;

    const st = {
      select, wrap, trigger, menu, options,
      valueEl: trigger.querySelector('.ui-select-value-label'),
      valueNote: trigger.querySelector('.ui-select-value-note'),
      active: -1,
    };
    customSelectStates.add(st);
    customSelectByElement.set(select, st);

    trigger.addEventListener('click', (event) => {
      event.preventDefault();
      event.stopPropagation();
      if (st.menu.hidden) openCustomSelect(st);
      else closeCustomSelect(st, true);
    });
    trigger.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' || event.key === 'Tab') {
        closeCustomSelect(st);
        return;
      }
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp'
          || event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        if (st.menu.hidden) openCustomSelect(st);
        else setCustomActive(st, st.active + (event.key === 'ArrowUp' ? -1 : 1));
      }
    });
    menu.addEventListener('click', (event) => {
      const btn = event.target.closest('.ui-select-option');
      if (!btn) return;
      event.preventDefault();
      chooseCustomOption(st, st.options.indexOf(btn));
    });
    menu.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' || event.key === 'Tab') {
        event.preventDefault();
        closeCustomSelect(st, true);
        return;
      }
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        setCustomActive(st, st.active + (event.key === 'ArrowDown' ? 1 : -1));
        return;
      }
      if (event.key === 'Home' || event.key === 'End') {
        event.preventDefault();
        setCustomActive(st, event.key === 'Home' ? 0 : st.options.length - 1);
        return;
      }
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        chooseCustomOption(st, st.active);
      }
    });
    select.addEventListener('change', () => syncCustomSelect(select));
    syncCustomSelect(select);
  }

  function initCustomSelects() {
    document.querySelectorAll('select.panel-select').forEach(enhanceSelect);
    document.addEventListener('pointerdown', (event) => {
      customSelectStates.forEach((st) => {
        if (!st.wrap.contains(event.target) && !st.menu.contains(event.target)) {
          closeCustomSelect(st);
        }
      });
    });
    window.addEventListener('resize', closeAllCustomSelects);
    document.addEventListener('scroll', (event) => {
      if (event.target instanceof Node
          && [...customSelectStates].some((st) => st.menu.contains(event.target))) {
        return;
      }
      closeAllCustomSelects();
    }, true);
  }

  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c] || c
  ));
  const KIND_RU = {
    fact: 'факт', preference: 'предпочтение', skill: 'умение', summary: 'сводка',
  };
  const MODE_RU = {
    waiting: 'жду', listening: 'слушаю', thinking: 'думаю',
    speaking: 'говорит', offline: 'выключен',
  };
  const isPultDown = (res) => !res || res.error === 'pult-down'
    || String(res.error || '').includes('пульт недоступен');

  /* ── ИИ ── */
  const renderMemory = (mem) => {
    const counts = document.getElementById('memCounts');
    const list = document.getElementById('memList');
    if (!mem || mem.ok === false) {
      if (counts) counts.textContent = 'нет связи';
      if (list) list.innerHTML = '<li class="mem-empty">память недоступна</li>';
      return;
    }
    const c = mem.counts || {};
    const parts = Object.keys(c).filter((k) => c[k])
      .map((k) => `${KIND_RU[k] || k} ${c[k]}`);
    if (counts) counts.textContent = parts.join(' · ') || 'пусто';
    const items = mem.items || [];
    if (!list) return;
    if (!items.length) {
      list.innerHTML = '<li class="mem-empty">записей нет</li>';
      return;
    }
    list.innerHTML = items.slice(0, 40).map((it) => `
      <li data-mem-id="${Number(it.id) || 0}">
        <span class="mem-kind">${esc(KIND_RU[it.kind] || it.kind || '')}</span>
        <span class="mem-text">${esc(it.text)}</span>
        <button class="mem-del" type="button" title="Забыть" aria-label="Забыть">
          <svg class="icon"><use href="#i-trash"></use></svg>
        </button>
      </li>`).join('');
  };

  const renderDiag = (diag) => {
    const meta = document.getElementById('diagMeta');
    const box = document.getElementById('diagList');
    if (!box) return;
    if (!diag || diag.ok === false) {
      if (meta) meta.textContent = '—';
      box.innerHTML = '<div class="mem-empty">диагностика недоступна</div>';
      return;
    }
    if (meta) {
      meta.textContent = diag.updated
        ? new Date(diag.updated * 1000).toLocaleTimeString('ru-RU')
        : '—';
    }
    const rows = [];
    const counters = diag.counters || {};
    Object.keys(counters).slice(0, 8).forEach((k) => {
      const v = counters[k];
      let val = v;
      if (v && typeof v === 'object') val = v.avg ?? v.mean ?? JSON.stringify(v);
      rows.push(`<div><b>${esc(k)}</b>: ${
        typeof val === 'number' ? val.toFixed(1) : esc(String(val))}</div>`);
    });
    (diag.last_errors || []).slice(-5).forEach((e) => {
      const msg = typeof e === 'string' ? e : (e.msg || e.text || JSON.stringify(e));
      rows.push(`<div class="diag-err">⚠ ${esc(msg)}</div>`);
    });
    box.innerHTML = rows.length
      ? rows.join('')
      : '<div class="mem-empty">метрик и ошибок пока нет</div>';
  };

  /* ── личность: шаблоны через память ассистента (можно создавать свои) ── */
  const PERSONA_KEY = 'astra_personas_v1';
  const PERSONA_DEFAULTS = [
    {
      key: 'butler',
      name: 'Дворецкий',
      desc: 'Официальный, вежливый ассистент: обращение «сэр», лаконичные ответы по делу.',
      text: 'Официальный вежливый ассистент — отвечай лаконично, с обращением «сэр» без запятой перед ним.',
    },
    {
      key: 'neutral',
      name: 'Нейтральный',
      desc: 'Просто по делу: без «сэр» и лишних вежливостей, но с естественной реакцией на реплику.',
      text: 'Личность нейтральная — отвечай по делу и естественно, без обращения «сэр» и лишних вежливых вставок.',
    },
    {
      key: 'mentor',
      name: 'Наставник',
      desc: 'Развернуто объясняет, приводит примеры и в конце проверяет понимание.',
      text: 'Личность наставника — объясняй развернуто, с примерами, в конце коротко проверяй понимание.',
    },
  ];

  const OLD_NEUTRAL_TEXT = 'Личность нейтральная — отвечай просто по делу, без обращений и вежливых вставок.';

  const getPersonas = () => {
    try {
      const raw = JSON.parse(localStorage.getItem(PERSONA_KEY) || 'null');
      if (Array.isArray(raw)) {
        const def = PERSONA_DEFAULTS.find((p) => p.key === 'neutral');
        let changed = false;
        const list = raw.map((p) => {
          if (p && p.key === 'neutral' && p.text === OLD_NEUTRAL_TEXT) {
            changed = true;
            return { ...p, desc: def.desc, text: def.text };
          }
          return p;
        });
        if (changed) localStorage.setItem(PERSONA_KEY, JSON.stringify(list));
        return list;
      }
    } catch (e) { /* ignore */ }
    return PERSONA_DEFAULTS.map((p) => ({ ...p }));
  };
  const savePersonas = (list) => {
    try { localStorage.setItem(PERSONA_KEY, JSON.stringify(list)); } catch (e) { /* ignore */ }
  };
  const personaMarker = (p) => `[личность:${p.key}] ${p.text}`;

  const renderPersonas = (items) => {
    const box = document.getElementById('personaList');
    if (!box) return;
    const list = items || [];
    const personas = getPersonas();
    if (!personas.length) {
      box.innerHTML = '<div class="mem-empty">личностей нет — создайте свою</div>';
      return;
    }
    box.innerHTML = personas.map((p) => {
      const active = list.some((it) => String(it.text || '')
        .includes(`[личность:${p.key}]`));
      return `
        <div class="persona-card${active ? ' active' : ''}" data-persona="${esc(p.key)}"
             role="button" tabindex="0">
          <div class="pc-name">${esc(p.name)}</div>
          <div class="pc-desc">${esc(p.desc)}</div>
          <div class="pc-foot">
            ${active
              ? '<span class="pc-badge">АКТИВЕН</span>'
              : '<button class="panel-btn pc-apply" type="button">ПРИМЕНИТЬ</button>'}
            <span class="pc-actions">
              <button class="pc-edit" type="button" title="Изменить" aria-label="Изменить">
                <svg class="icon"><use href="#i-compose"></use></svg>
              </button>
              <button class="pc-del" type="button" title="Удалить" aria-label="Удалить">
                <svg class="icon"><use href="#i-trash"></use></svg>
              </button>
            </span>
          </div>
        </div>`;
    }).join('');
  };

  const refreshMemory = async () => {
    const mem = await pultApi('/memory');
    renderMemory(mem);
    renderPersonas((mem && mem.items) || []);
    return mem;
  };

  const applyPersona = async (key) => {
    const p = getPersonas().find((x) => x.key === key);
    if (!p) return;
    const full = personaMarker(p);
    const mem = await pultApi('/memory');
    const items = (mem && mem.items) || [];
    const stale = items.filter((it) => {
      const t = String(it.text || '');
      return t.includes('[личность:')
        && (!t.includes(`[личность:${key}]`) || t !== full);
    });
    for (const it of stale) {
      await pultApi('/memory', 'POST', { action: 'delete', id: Number(it.id) });
    }
    const same = items.some((it) => String(it.text || '') === full);
    if (same) return;                  // уже активна — ничего не делаем
    const res = await pultApi('/memory', 'POST', {
      action: 'save', text: full, kind: 'preference',
    });
    if (res && res.ok) {
      toast(`Личность «${p.name}» применена`);
      await refreshMemory();
    } else {
      toast('Не вышло: ' + ((res && res.error) || ''));
    }
  };

  const deletePersona = async (key) => {
    const p = getPersonas().find((x) => x.key === key);
    if (!p) return;
    if (!window.confirm(`Удалить личность «${p.name}»?`)) return;
    savePersonas(getPersonas().filter((x) => x.key !== key));
    const mem = await pultApi('/memory');
    const items = (mem && mem.items) || [];
    for (const it of items) {
      if (String(it.text || '').includes(`[личность:${key}]`)) {
        await pultApi('/memory', 'POST', { action: 'delete', id: Number(it.id) });
      }
    }
    toast(`Личность «${p.name}» удалена`);
    await refreshMemory();
  };

  /* форма создания и правки личности */
  let editingPersona = '';
  const openPersonaForm = (key) => {
    const form = document.getElementById('personaForm');
    if (!form) return;
    editingPersona = key || '';
    const p = key ? getPersonas().find((x) => x.key === key) : null;
    const setVal = (id, val) => {
      const el = document.getElementById(id);
      if (el) el.value = val;
    };
    setVal('personaName', p ? p.name : '');
    setVal('personaDesc', p ? p.desc : '');
    setVal('personaText', p ? p.text : '');
    const title = document.getElementById('personaFormTitle');
    if (title) title.textContent = p ? 'Изменить личность' : 'Новая личность';
    form.hidden = false;
    form.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    const name = document.getElementById('personaName');
    if (name) name.focus({ preventScroll: true });
  };
  const closePersonaForm = () => {
    const form = document.getElementById('personaForm');
    if (form) form.hidden = true;
    editingPersona = '';
  };

  const savePersonaForm = async () => {
    const name = pval('personaName').trim();
    const desc = pval('personaDesc').trim();
    const text = pval('personaText').trim();
    if (!name) { toast('Нужно название личности'); return; }
    if (!text) { toast('Опишите, как ассистент должен отвечать'); return; }
    const wasEdit = !!editingPersona;
    const list = getPersonas();
    let key = editingPersona;
    if (wasEdit) {
      const p = list.find((x) => x.key === key);
      if (p) { p.name = name; p.desc = desc; p.text = text; }
    } else {
      key = `p${Date.now().toString(36)}`;
      list.push({ key, name, desc, text });
    }
    savePersonas(list);
    closePersonaForm();
    toast(wasEdit ? 'Личность обновлена' : 'Личность создана');
    const mem = await refreshMemory();
    const items = (mem && mem.items) || [];
    if (items.some((it) => String(it.text || '').includes(`[личность:${key}]`))) {
      await applyPersona(key);        // активную личность перезаписываем новым текстом
    }
  };

  document.getElementById('personaList')?.addEventListener('click', (e) => {
    const card = e.target.closest('[data-persona]');
    if (!card) return;
    const key = card.dataset.persona;
    if (e.target.closest('.pc-del')) { deletePersona(key); return; }
    if (e.target.closest('.pc-edit')) { openPersonaForm(key); return; }
    applyPersona(key);                 // клик в любом месте карточки — применить
  });
  document.getElementById('personaList')?.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    const card = e.target.closest('[data-persona]');
    if (!card || e.target.closest('button')) return;
    e.preventDefault();
    applyPersona(card.dataset.persona);
  });
  document.getElementById('personaAdd')?.addEventListener('click', () => openPersonaForm(''));
  document.getElementById('personaCancel')?.addEventListener('click', closePersonaForm);
  document.getElementById('personaSave')?.addEventListener('click', savePersonaForm);

  /* ── вид интерфейса: базовая тема + стили поверх неё ────────── */
  const APPEARANCE_KEY = 'astra_appearance_v1';
  const COLOR_SCHEME_KEY = 'astra_color_scheme_v1';
  const COLOR_THEME_KEY = 'astra_color_theme_v1';
  const COLOR_SCHEMES = [
    {
      key: 'dark',
      name: 'Тёмная',
      desc: 'Глубокий тёмный фон, светлый текст и контрастные панели.',
    },
    {
      key: 'light',
      name: 'Светлая',
      desc: 'Светлый фон, тёмный текст и мягкие светлые поверхности.',
    },
  ];
  const COLOR_THEME_META = {
    obsidian: { dark: '#151517', light: '#edf0f6' },
    warm: { dark: '#120e0a', light: '#f4ede3' },
    cool: { dark: '#08101a', light: '#e9f1f8' },
    lime: { dark: '#0d1208', light: '#f1f5e3' },
  };
  const COLOR_THEMES = [
    {
      key: 'obsidian',
      name: 'Обсидиан',
      desc: 'Графит и прохладный свет — исходная палитра.',
    },
    {
      key: 'warm',
      name: 'Тёплая',
      desc: 'Янтарь, песочные панели и мягкие коричневые тени.',
    },
    {
      key: 'cool',
      name: 'Холодная',
      desc: 'Ледяной синий, стальные панели и чистые светлые акценты.',
    },
    {
      key: 'lime',
      name: 'Салатовый с жёлтым',
      desc: 'Свежий салатовый фон с яркими жёлтыми акцентами.',
    },
  ];
  const COLOR_SCHEME_KEYS = new Set(COLOR_SCHEMES.map((item) => item.key));
  const COLOR_THEME_KEYS = new Set(COLOR_THEMES.map((item) => item.key));
  const normalizeColorScheme = (value) => (
    COLOR_SCHEME_KEYS.has(String(value || '')) ? String(value) : 'dark');
  const normalizeColorTheme = (value) => (
    COLOR_THEME_KEYS.has(String(value || '')) ? String(value) : 'obsidian');
  const getColorScheme = () => {
    try {
      return normalizeColorScheme(localStorage.getItem(COLOR_SCHEME_KEY));
    } catch (e) {
      return normalizeColorScheme(document.documentElement.dataset.colorScheme);
    }
  };
  const getColorTheme = () => {
    try {
      return normalizeColorTheme(localStorage.getItem(COLOR_THEME_KEY));
    } catch (e) {
      return normalizeColorTheme(document.documentElement.dataset.colorTheme);
    }
  };
  const colorSchemeLabel = (key) => {
    const item = COLOR_SCHEMES.find((x) => x.key === key);
    return item ? item.name : COLOR_SCHEMES[0].name;
  };
  const colorThemeLabel = (key) => {
    const item = COLOR_THEMES.find((x) => x.key === key);
    return item ? item.name : COLOR_THEMES[0].name;
  };
  const schemePreview = (key) => `
    <span class="scheme-preview scheme-preview-${key}" aria-hidden="true">
      <span class="sp-side"></span>
      <span class="sp-main">
        <span class="sp-bar"></span>
        <span class="sp-row"><span class="sp-chip"></span><span class="sp-chip short"></span></span>
      </span>
    </span>`;
  const renderColorScheme = () => {
    const box = document.getElementById('schemeList');
    if (!box) return;
    const current = getColorScheme();
    box.innerHTML = COLOR_SCHEMES.map((item) => {
      const active = item.key === current;
      return `
        <button class="scheme-card${active ? ' active' : ''}" type="button"
                data-color-scheme="${item.key}" aria-pressed="${active}">
          ${schemePreview(item.key)}
          <span class="scheme-copy">
            <b>${esc(item.name)}</b>
            <span>${esc(item.desc)}</span>
          </span>
          <span class="scheme-mark" aria-hidden="true">${active ? '<svg class="icon"><use href="#i-check"></use></svg>' : ''}</span>
        </button>`;
    }).join('');
    const summary = document.getElementById('schemeFoldValue');
    if (summary) summary.textContent = colorSchemeLabel(current);
  };
  const palettePreview = (key) => `
    <span class="palette-preview palette-${key}" aria-hidden="true">
      <span class="pp-panel"></span>
      <span class="pp-accent"></span>
      <span class="pp-extra"></span>
    </span>`;
  const renderColorTheme = () => {
    const box = document.getElementById('paletteList');
    if (!box) return;
    const current = getColorTheme();
    box.innerHTML = COLOR_THEMES.map((item) => {
      const active = item.key === current;
      return `
        <button class="scheme-card palette-card${active ? ' active' : ''}" type="button"
                data-color-theme="${item.key}" aria-pressed="${active}">
          ${palettePreview(item.key)}
          <span class="scheme-copy">
            <b>${esc(item.name)}</b>
            <span>${esc(item.desc)}</span>
          </span>
          <span class="scheme-mark" aria-hidden="true">${active ? '<svg class="icon"><use href="#i-check"></use></svg>' : ''}</span>
        </button>`;
    }).join('');
    const summary = document.getElementById('paletteFoldValue');
    if (summary) summary.textContent = colorThemeLabel(current);
  };
  const APPEARANCES = [
    {
      key: 'default',
      name: 'По умолчанию',
      desc: 'Плотные матовые панели и мягкий фон без стекла.',
    },
    {
      key: 'glass',
      name: 'Стеклянный',
      desc: 'Прозрачные панели с заметным размытием и лёгкими бликами.',
    },
    {
      key: 'translucent',
      name: 'Полупрозрачный',
      desc: 'Панели пропускают фон, сохраняя контраст текста.',
    },
    {
      key: 'frosted',
      name: 'Матовое стекло',
      desc: 'Плотная матовая дымка, сильное размытие и мягкие края.',
    },
  ];
  const APPEARANCE_KEYS = new Set(APPEARANCES.map((item) => item.key));
  const normalizeAppearance = (value) => (
    APPEARANCE_KEYS.has(String(value || '')) ? String(value) : 'default');
  const BACKGROUND_KEY = 'astra_background_v1';
  const BACKGROUNDS = [
    {
      key: 'sketch',
      name: 'Скетч на стекле',
      desc: 'Контурные рисунки и мягкая стеклянная дымка — прежний фон.',
    },
    {
      key: 'smoke',
      name: 'Дым',
      desc: 'Абстрактные клубы серого дыма.',
      credit: { text: 'Изображение от pngtree.com', url: 'https://pngtree.com/' },
    },
    {
      key: 'blue',
      name: 'Синий',
      desc: 'Тёмно-синий фон с мягким голубым сиянием.',
    },
    {
      key: 'graphite',
      name: 'Графит',
      desc: 'Глубокий тёмно-серый градиент с мягкой дымкой.',
    },
  ];
  const BACKGROUND_KEYS = new Set(BACKGROUNDS.map((item) => item.key));
  const normalizeBackground = (value) => (
    BACKGROUND_KEYS.has(String(value || '')) ? String(value) : 'sketch');
  const getBackground = () => {
    try {
      return normalizeBackground(localStorage.getItem(BACKGROUND_KEY));
    } catch (e) {
      return normalizeBackground(document.documentElement.dataset.background);
    }
  };
  const backgroundLabel = (key) => {
    const item = BACKGROUNDS.find((x) => x.key === key);
    return item ? item.name : BACKGROUNDS[0].name;
  };
  const renderBackground = () => {
    const box = document.getElementById('backgroundList');
    if (!box) return;
    const current = getBackground();
    box.innerHTML = BACKGROUNDS.map((item) => {
      const active = item.key === current;
      const credit = item.credit
        ? `<a class="background-credit" href="${esc(item.credit.url)}" target="_blank" rel="noopener noreferrer">${esc(item.credit.text)}</a>`
        : '';
      return `
        <div class="background-option">
          <button class="appearance-card background-card${active ? ' active' : ''}" type="button"
                  data-background="${item.key}" aria-pressed="${active}">
            <span class="background-preview bg-preview-${item.key}" aria-hidden="true"></span>
            <span class="ac-name">${esc(item.name)}</span>
            <span class="ac-desc">${esc(item.desc)}</span>
            <span class="ac-foot">
              ${active
                ? '<span class="pc-badge">ВЫБРАН</span>'
                : '<span class="pc-hint">выбрать</span>'}
            </span>
          </button>
          ${credit}
        </div>`;
    }).join('');
    const summary = document.getElementById('backgroundFoldValue');
    if (summary) summary.textContent = backgroundLabel(current);
  };
  const getAppearance = () => {
    try {
      return normalizeAppearance(localStorage.getItem(APPEARANCE_KEY));
    } catch (e) {
      return normalizeAppearance(document.documentElement.dataset.appearance);
    }
  };
  const appearanceLabel = (key) => {
    const item = APPEARANCES.find((x) => x.key === key);
    return item ? item.name : APPEARANCES[0].name;
  };
  const appearancePreview = (key) => `
    <span class="appearance-preview preview-${key}" aria-hidden="true">
      <span class="ap-orb"></span>
      <span class="ap-frame">
        <span class="ap-side"></span>
        <span class="ap-main">
          <span class="ap-top"></span>
          <span class="ap-tile"></span>
          <span class="ap-tile short"></span>
        </span>
      </span>
    </span>`;
  const TIMER_APPEARANCE_KEY = 'astra_timer_appearance_v1';
  const TIMER_APPEARANCES = [
    {
      key: 'default',
      name: 'Обычный',
      desc: 'Плотная матовая карточка без стеклянных бликов.',
    },
    {
      key: 'glass',
      name: 'Стекло',
      desc: 'Прозрачная карточка с бликами и лёгким свечением.',
    },
    {
      key: 'translucent',
      name: 'Полупрозрачный',
      desc: 'Сквозь карточку просвечивает рабочий стол.',
    },
    {
      key: 'frosted',
      name: 'Матовое стекло',
      desc: 'Плотная матовая дымка с мягкими краями.',
    },
  ];
  const getTimerAppearance = () => {
    try {
      const stored = localStorage.getItem(TIMER_APPEARANCE_KEY);
      if (APPEARANCE_KEYS.has(String(stored || ''))) return String(stored);
    } catch (e) { /* ignore */ }
    // Пока отдельный стиль таймера не выбран, он следует стилю интерфейса.
    return getAppearance();
  };
  const timerAppearanceLabel = (key) => {
    const item = TIMER_APPEARANCES.find((x) => x.key === key);
    return item ? item.name : TIMER_APPEARANCES[0].name;
  };
  const timerAppearancePreview = (key) => `
    <span class="appearance-preview timer-preview preview-${key}" aria-hidden="true">
      <span class="ap-orb"></span>
      <span class="ap-frame timer-preview-frame">
        <span class="timer-preview-copy">
          <span class="tpf-title">Таймер</span>
          <span class="tpf-digits">12:34</span>
          <span class="tpf-pill"></span>
        </span>
      </span>
    </span>`;
  const TOPBAR_STYLE_KEY = 'astra_topbar_style_v1';
  const TOPBAR_STYLES = [
    {
      key: 'capsule',
      name: 'Капсульный',
      desc: 'Общая капсула и мягкая подсветка активной вкладки.',
    },
    {
      key: 'line',
      name: 'Линейный',
      desc: 'Названия вкладок и плавная полоска под активной.',
    },
  ];
  const TOPBAR_STYLE_KEYS = new Set(TOPBAR_STYLES.map((item) => item.key));
  const normalizeTopbarStyle = (value) => (
    TOPBAR_STYLE_KEYS.has(String(value || '')) ? String(value) : 'capsule');
  const getTopbarStyle = () => {
    try {
      return normalizeTopbarStyle(localStorage.getItem(TOPBAR_STYLE_KEY));
    } catch (e) {
      return normalizeTopbarStyle(document.documentElement.dataset.topbar);
    }
  };
  const topbarStyleLabel = (key) => {
    const item = TOPBAR_STYLES.find((x) => x.key === key);
    return item ? item.name : TOPBAR_STYLES[0].name;
  };
  const topbarStylePreview = (key) => `
    <span class="topbar-preview topbar-preview-${key}" aria-hidden="true">
      <span class="tp-shell">
        <span class="tp-tab active"></span>
        <span class="tp-tab"></span>
        <span class="tp-tab"></span>
      </span>
    </span>`;
  const syncAppearanceState = () => {
    const state = document.getElementById('appearanceState');
    if (!state) return;
    state.textContent = `${colorSchemeLabel(getColorScheme()).toLowerCase()} · ${colorThemeLabel(getColorTheme()).toLowerCase()} · ${backgroundLabel(getBackground()).toLowerCase()} · ${appearanceLabel(getAppearance()).toLowerCase()} · ${topbarStyleLabel(getTopbarStyle()).toLowerCase()}`;
  };
  const renderTopbarStyle = () => {
    const box = document.getElementById('topbarStyleList');
    if (!box) return;
    const current = getTopbarStyle();
    box.innerHTML = TOPBAR_STYLES.map((item) => {
      const active = item.key === current;
      return `
        <button class="scheme-card topbar-style-card${active ? ' active' : ''}" type="button"
                data-topbar-style="${item.key}" aria-pressed="${active}">
          ${topbarStylePreview(item.key)}
          <span class="scheme-copy">
            <b>${esc(item.name)}</b>
            <span>${esc(item.desc)}</span>
          </span>
          <span class="scheme-mark" aria-hidden="true">${active ? '<svg class="icon"><use href="#i-check"></use></svg>' : ''}</span>
        </button>`;
    }).join('');
    const summary = document.getElementById('topbarFoldValue');
    if (summary) summary.textContent = topbarStyleLabel(current);
    syncAppearanceState();
  };
  const renderTimerAppearance = () => {
    const box = document.getElementById('timerAppearanceList');
    if (!box) return;
    const current = getTimerAppearance();
    document.documentElement.dataset.timerAppearance = current;
    box.innerHTML = TIMER_APPEARANCES.map((item) => {
      const active = item.key === current;
      return `
        <button class="appearance-card timer-appearance-card${active ? ' active' : ''}" type="button"
                data-timer-appearance="${item.key}" aria-pressed="${active}">
          ${timerAppearancePreview(item.key)}
          <span class="ac-name">${esc(item.name)}</span>
          <span class="ac-desc">${esc(item.desc)}</span>
          <span class="ac-foot">
            ${active
              ? '<span class="pc-badge">ВЫБРАН</span>'
              : '<span class="pc-hint">выбрать</span>'}
          </span>
        </button>`;
    }).join('');
    const summary = document.getElementById('timerAppearanceFoldValue');
    if (summary) summary.textContent = timerAppearanceLabel(current);
  };
  const renderAppearance = () => {
    const box = document.getElementById('appearanceList');
    if (!box) return;
    const current = getAppearance();
    box.innerHTML = APPEARANCES.map((item) => {
      const active = item.key === current;
      return `
        <button class="appearance-card${active ? ' active' : ''}" type="button"
                data-appearance="${item.key}" aria-pressed="${active}">
          ${appearancePreview(item.key)}
          <span class="ac-name">${esc(item.name)}</span>
          <span class="ac-desc">${esc(item.desc)}</span>
          <span class="ac-foot">
            ${active
              ? '<span class="pc-badge">ВЫБРАН</span>'
              : '<span class="pc-hint">выбрать</span>'}
          </span>
        </button>`;
    }).join('');
    const summary = document.getElementById('appearanceFoldValue');
    if (summary) summary.textContent = appearanceLabel(current);
    renderBackground();
    renderTimerAppearance();
    syncAppearanceState();
  };

  /* ── настройки верхнего островка таймеров (Настройки → Вид → Островок) ── */
  const ISLAND_DEFAULTS = {
    position: 'top', edge_gap: 8, cross_offset: 0, scale: 1,
    idle_width: 252, idle_height: 40, expanded_width: 372, max_width: 720,
    expanded_height: 88, font_scale: 1, corner_scale: 1, hover_pad: 10,
    hover_opacity: 0.06, show_date: true, show_seconds: false,
    media_enabled: true, enabled: true, appear_on_track: false,
  };
  const ISLAND_LIMITS = {
    edge_gap: [0, 400], cross_offset: [-3000, 3000], scale: [0.6, 2],
    idle_width: [120, 900], idle_height: [28, 180],
    expanded_width: [240, 1400], max_width: [240, 1800],
    expanded_height: [48, 260], font_scale: [0.7, 1.6],
    corner_scale: [0, 1], hover_pad: [0, 120],
    hover_opacity: [0, 1],
  };
  const ISLAND_BOOL_FIELDS = [
    'show_date', 'show_seconds', 'media_enabled', 'enabled', 'appear_on_track',
  ];
  const ISLAND_PERCENT_FIELDS = new Set([
    'scale', 'font_scale', 'corner_scale', 'hover_opacity',
  ]);
  const ISLAND_POSITION_NAMES = {
    top: 'сверху', bottom: 'снизу', left: 'слева', right: 'справа',
  };
  let islandConfig = normalizeIslandConfig(null);
  let islandSaveTimer = 0;
  let islandSaveRevision = 0;

  function clampIslandNumber(key, value) {
    const limits = ISLAND_LIMITS[key] || [0, 1e9];
    const number = Number(value);
    if (!Number.isFinite(number)) return ISLAND_DEFAULTS[key];
    return Math.min(limits[1], Math.max(limits[0], number));
  }
  function normalizeIslandConfig(value) {
    const data = (value && typeof value === 'object') ? value : {};
    const result = {};
    const pos = String(data.position || ISLAND_DEFAULTS.position).toLowerCase();
    result.position = Object.prototype.hasOwnProperty.call(ISLAND_POSITION_NAMES, pos)
      ? pos : ISLAND_DEFAULTS.position;
    for (const key of Object.keys(ISLAND_LIMITS)) {
      result[key] = clampIslandNumber(
        key, data[key] !== undefined ? data[key] : ISLAND_DEFAULTS[key]);
    }
    for (const key of ISLAND_BOOL_FIELDS) {
      result[key] = typeof data[key] === 'boolean'
        ? data[key] : ISLAND_DEFAULTS[key];
    }
    if (result.max_width < result.expanded_width) {
      result.max_width = result.expanded_width;
    }
    // Появление по треку работает только вместе с показом самого трека.
    if (!result.media_enabled) result.appear_on_track = false;
    return result;
  }
  function islandUiValue(key, configValue) {
    const raw = ISLAND_PERCENT_FIELDS.has(key)
      ? Number(configValue) * 100 : Number(configValue);
    return Math.round(raw * 10) / 10;
  }
  function updateIslandEdgeHint() {
    const hint = document.getElementById('islandEdgeGapHint');
    if (!hint) return;
    const pos = islandConfig.position;
    if (pos === 'top') {
      hint.textContent = 'от линии рабочих столов (верхней панели) до островка';
    } else if (pos === 'bottom') {
      hint.textContent = 'от нижнего края экрана до островка';
    } else if (pos === 'left') {
      hint.textContent = 'от левого края экрана до островка';
    } else {
      hint.textContent = 'от правого края экрана до островка';
    }
  }
  function updateIslandPositionButtons() {
    document.querySelectorAll('[data-island-position]').forEach((btn) => {
      const active = btn.dataset.islandPosition === islandConfig.position;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
    updateIslandEdgeHint();
  }
  function updateIslandControl(key) {
    const value = islandUiValue(key, islandConfig[key]);
    document.querySelectorAll(
      `[data-island-range="${key}"], [data-island-number="${key}"]`,
    ).forEach((input) => {
      input.value = String(value);
    });
  }
  function updateIslandVisibilityControls() {
    document.querySelectorAll('[data-island-toggle]').forEach((input) => {
      const key = input.dataset.islandToggle;
      if (!ISLAND_BOOL_FIELDS.includes(key)) return;
      input.checked = Boolean(islandConfig[key]);
    });
    const hiddenOptions = document.getElementById('islandHiddenOptions');
    if (hiddenOptions) hiddenOptions.hidden = Boolean(islandConfig.enabled);
  }
  function applyIslandConfigToControls() {
    for (const key of Object.keys(ISLAND_LIMITS)) updateIslandControl(key);
    updateIslandVisibilityControls();
    updateIslandPositionButtons();
    updateIslandPreview();
  }
  function updateIslandPreview() {
    const pill = document.getElementById('islandPreviewPill');
    const screen = document.getElementById('islandPreviewScreen');
    const off = document.getElementById('islandPreviewOff');
    const hint = document.getElementById('islandPreviewHint');
    if (!pill || !screen) return;
    const W = 240, H = 128;
    const cfg = islandConfig;
    const eff = Number(cfg.scale) || 1;
    const vertical = cfg.position === 'left' || cfg.position === 'right';
    const hiddenFromScreen = !cfg.enabled;
    const trackOnly = hiddenFromScreen && cfg.appear_on_track && cfg.media_enabled;
    // У боковых краёв островок вертикальный: длинная сторона — вдоль края.
    const longPx = Math.max(22, Math.min(
      vertical ? H - 14 : W - 14, Number(cfg.idle_width) * eff * 0.34));
    const thickPx = Math.max(9, Math.min(
      vertical ? W - 16 : H - 16, Number(cfg.idle_height) * eff * 0.34));
    const pillW = vertical ? thickPx : longPx;
    const pillH = vertical ? longPx : thickPx;
    const barH = 6;
    const gap = Math.max(0, Number(cfg.edge_gap) * eff * 0.22);
    const cross = Number(cfg.cross_offset) * eff * 0.075;
    const lowX = 7, lowY = 7;
    const highX = Math.max(lowX, W - 7 - pillW);
    const highY = Math.max(lowY, H - 7 - pillH);
    const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
    const centerX = (W - pillW) / 2 + cross;
    const centerY = (H - pillH) / 2 + cross;
    let left, top;
    if (cfg.position === 'bottom') {
      left = clamp(centerX, lowX, highX);
      top = clamp(highY - gap, lowY, highY);
    } else if (cfg.position === 'left') {
      left = clamp(lowX + gap, lowX, highX);
      top = clamp(centerY, lowY, highY);
    } else if (cfg.position === 'right') {
      left = clamp(highX - gap, lowX, highX);
      top = clamp(centerY, lowY, highY);
    } else {
      left = clamp(centerX, lowX, highX);
      top = clamp(lowY + barH + gap, lowY, highY);
    }
    pill.classList.toggle('is-vertical', vertical);
    pill.textContent = cfg.show_seconds ? '12:34:56' : '12:34';
    pill.style.left = `${Math.round(left)}px`;
    pill.style.top = `${Math.round(top)}px`;
    pill.style.width = `${Math.round(pillW)}px`;
    pill.style.height = `${Math.round(pillH)}px`;
    pill.style.borderRadius = `${Math.max(0, Math.min(pillW, pillH) / 2 * Number(cfg.corner_scale || 0))}px`;
    pill.style.fontSize = `${Math.max(5, Math.min(10, thickPx * 0.4))}px`;
    screen.classList.toggle('is-off', hiddenFromScreen);
    if (off) {
      off.hidden = !hiddenFromScreen;
      off.textContent = trackOnly
        ? 'появится, когда заиграет трек'
        : 'островок убран с экрана';
    }
    if (hint) {
      hint.textContent = hiddenFromScreen
        ? (trackOnly
            ? 'убран с экрана · появляется при воспроизведении трека'
            : 'убран с экрана · не показывается')
        : `${ISLAND_POSITION_NAMES[cfg.position]} · отступ ${Math.round(cfg.edge_gap)} px`
          + (vertical ? ' · вертикально' : '');
    }
    const foldValue = document.getElementById('islandFoldValue');
    if (foldValue) {
      foldValue.textContent = hiddenFromScreen
        ? (trackOnly ? 'убран · при треке' : 'убран с экрана')
        : `${ISLAND_POSITION_NAMES[cfg.position]} · ${Math.round(Number(cfg.idle_width))}×${Math.round(Number(cfg.idle_height))}`;
    }
  }
  function setIslandConfigValue(key, rawValue) {
    let value = Number(rawValue);
    if (!Number.isFinite(value)) {
      updateIslandControl(key);
      return;
    }
    if (ISLAND_PERCENT_FIELDS.has(key)) value /= 100;
    value = clampIslandNumber(key, value);
    if (key === 'max_width' && value < islandConfig.expanded_width) {
      value = islandConfig.expanded_width;
    }
    islandConfig[key] = value;
    if (key === 'expanded_width' && islandConfig.max_width < value) {
      islandConfig.max_width = value;
      updateIslandControl('max_width');
    }
    updateIslandControl(key);
    updateIslandPreview();
    scheduleIslandSave();
  }
  function applyIslandFromServer(config) {
    islandConfig = normalizeIslandConfig(config);
    applyIslandConfigToControls();
  }
  async function loadIslandSettings() {
    try {
      const response = await fetch('/api/settings/island', { cache: 'no-store' });
      const body = await response.json();
      if (!response.ok || !body?.ok || !body.island) {
        toast('Не удалось загрузить настройки островка');
        return;
      }
      applyIslandFromServer(body.island);
    } catch (e) {
      toast('Не удалось загрузить настройки островка');
    }
  }
  async function saveIslandSettings() {
    const revision = ++islandSaveRevision;
    const payload = normalizeIslandConfig(islandConfig);
    try {
      const response = await fetch('/api/settings/island', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        cache: 'no-store',
        body: JSON.stringify(payload),
      });
      const body = await response.json();
      if (!response.ok || !body?.ok || !body.island) {
        if (revision === islandSaveRevision) {
          toast('Не сохранено: ' + (body?.error || 'ошибка сохранения'));
        }
        return;
      }
      if (revision !== islandSaveRevision) return;
      applyIslandFromServer(body.island);
    } catch (e) {
      if (revision === islandSaveRevision) {
        toast('Не сохранено: ошибка сохранения');
      }
    }
  }
  function scheduleIslandSave() {
    clearTimeout(islandSaveTimer);
    islandSaveTimer = setTimeout(() => { void saveIslandSettings(); }, 180);
  }
  function bindIslandSettingsControls() {
    document.getElementById('islandPositionList')?.addEventListener('click', (event) => {
      const btn = event.target.closest('[data-island-position]');
      if (!btn) return;
      const pos = String(btn.dataset.islandPosition || '');
      if (!Object.prototype.hasOwnProperty.call(ISLAND_POSITION_NAMES, pos)) return;
      if (islandConfig.position === pos) return;
      islandConfig.position = pos;
      updateIslandPositionButtons();
      updateIslandPreview();
      scheduleIslandSave();
    });
    document.querySelectorAll('[data-island-range]').forEach((input) => {
      const key = input.dataset.islandRange;
      if (!ISLAND_LIMITS[key]) return;
      input.addEventListener('input', () => {
        setIslandConfigValue(key, input.value);
      });
    });
    document.querySelectorAll('[data-island-number]').forEach((input) => {
      const key = input.dataset.islandNumber;
      if (!ISLAND_LIMITS[key]) return;
      input.addEventListener('change', () => {
        setIslandConfigValue(key, input.value);
      });
      input.addEventListener('keydown', (event) => {
        if (event.key !== 'Enter') return;
        event.preventDefault();
        input.blur();
      });
    });
    document.querySelectorAll('[data-island-toggle]').forEach((input) => {
      const key = input.dataset.islandToggle;
      if (!ISLAND_BOOL_FIELDS.includes(key)) return;
      input.addEventListener('change', () => {
        const checked = Boolean(input.checked);
        islandConfig[key] = checked;
        if (key === 'appear_on_track' && checked) {
          // Без карточки трека островку нечего показывать при воспроизведении.
          islandConfig.media_enabled = true;
        } else if (key === 'media_enabled' && !checked) {
          islandConfig.appear_on_track = false;
        }
        updateIslandVisibilityControls();
        updateIslandPreview();
        scheduleIslandSave();
      });
    });
    document.getElementById('islandReset')?.addEventListener('click', () => {
      clearTimeout(islandSaveTimer);
      islandConfig = normalizeIslandConfig(ISLAND_DEFAULTS);
      applyIslandConfigToControls();
      void saveIslandSettings();
      toast('Настройки островка сброшены');
    });
    window.addEventListener('resize', updateIslandPreview);
  }
  bindIslandSettingsControls();
  const syncColorSchemeMeta = (scheme) => {
    const root = document.documentElement;
    const base = normalizeColorScheme(scheme);
    const theme = getColorTheme();
    root.dataset.colorScheme = base;
    root.style.colorScheme = base;
    const colorMeta = document.querySelector('meta[name="color-scheme"]');
    if (colorMeta) colorMeta.content = base;
    const themeMeta = document.querySelector('meta[name="theme-color"]');
    if (themeMeta) themeMeta.content = COLOR_THEME_META[theme][base];
  };
  let themeRevision = 0;
  const syncThemeToServer = () => {
    themeRevision += 1;
    try {
      fetch('/api/settings/theme', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        cache: 'no-store',
        body: JSON.stringify({
          color_scheme: getColorScheme(),
          color_theme: getColorTheme(),
          background: getBackground(),
          appearance: getAppearance(),
          timer_appearance: getTimerAppearance(),
        }),
      }).catch(() => {});
    } catch (e) { /* ignore */ }
  };
  const applyServerTheme = (theme) => {
    if (!theme || typeof theme !== 'object') return;
    const scheme = normalizeColorScheme(theme.color_scheme);
    const palette = normalizeColorTheme(theme.color_theme);
    const background = normalizeBackground(theme.background);
    const appearance = normalizeAppearance(theme.appearance);
    const timerAppearance = normalizeAppearance(
      theme.timer_appearance || appearance);
    try {
      localStorage.setItem(COLOR_SCHEME_KEY, scheme);
      localStorage.setItem(COLOR_THEME_KEY, palette);
      localStorage.setItem(BACKGROUND_KEY, background);
      localStorage.setItem(APPEARANCE_KEY, appearance);
      localStorage.setItem(TIMER_APPEARANCE_KEY, timerAppearance);
    } catch (e) { /* ignore */ }
    applyColorScheme(scheme, false);
    applyColorTheme(palette, false);
    applyBackground(background, false);
    applyAppearance(appearance, false);
    applyTimerAppearance(timerAppearance, false);
  };
  const loadThemeFromServer = async () => {
    // Тема с сервера — общая для всех вкладок и окна таймера. Загрузка
    // страницы в другом браузере не должна перезаписывать её локальными
    // значениями по умолчанию: POST отправляется только при явном выборе.
    const startedRevision = themeRevision;
    try {
      const response = await fetch('/api/settings/theme', {
        cache: 'no-store',
      });
      const body = await response.json();
      if (!response.ok || !body?.ok || !body.theme) return;
      if (themeRevision !== startedRevision) return;
      if (body.persisted) {
        applyServerTheme(body.theme);
        return;
      }
      let hasLocalChoice = false;
      try {
        hasLocalChoice = [
          COLOR_SCHEME_KEY, COLOR_THEME_KEY,
          BACKGROUND_KEY, APPEARANCE_KEY, TIMER_APPEARANCE_KEY,
        ].some((key) => localStorage.getItem(key) !== null);
      } catch (e) { /* ignore */ }
      if (hasLocalChoice) syncThemeToServer();
    } catch (e) { /* ignore */ }
  };
  const applyColorScheme = (value, save = false) => {
    const scheme = normalizeColorScheme(value);
    syncColorSchemeMeta(scheme);
    if (save) {
      try { localStorage.setItem(COLOR_SCHEME_KEY, scheme); } catch (e) { /* ignore */ }
      syncThemeToServer();
    }
    renderColorScheme();
    renderAppearance();
  };
  const applyColorTheme = (value, save = false) => {
    const theme = normalizeColorTheme(value);
    document.documentElement.dataset.colorTheme = theme;
    if (save) {
      try { localStorage.setItem(COLOR_THEME_KEY, theme); } catch (e) { /* ignore */ }
      syncThemeToServer();
    }
    syncColorSchemeMeta(getColorScheme());
    renderColorTheme();
    renderAppearance();
  };
  const applyAppearance = (value, save = false) => {
    const mode = normalizeAppearance(value);
    document.documentElement.dataset.appearance = mode;
    if (save) {
      try { localStorage.setItem(APPEARANCE_KEY, mode); } catch (e) { /* ignore */ }
      syncThemeToServer();
    }
    renderAppearance();
  };
  const applyBackground = (value, save = false) => {
    const mode = normalizeBackground(value);
    document.documentElement.dataset.background = mode;
    if (save) {
      try { localStorage.setItem(BACKGROUND_KEY, mode); } catch (e) { /* ignore */ }
      syncThemeToServer();
    }
    renderBackground();
    renderAppearance();
  };
  const applyTimerAppearance = (value, save = false) => {
    const mode = normalizeAppearance(value);
    document.documentElement.dataset.timerAppearance = mode;
    if (save) {
      try { localStorage.setItem(TIMER_APPEARANCE_KEY, mode); } catch (e) { /* ignore */ }
      syncThemeToServer();
    }
    renderTimerAppearance();
  };
  const applyTopbarStyle = (value, save = false) => {
    const style = normalizeTopbarStyle(value);
    document.documentElement.dataset.topbar = style;
    if (save) {
      try { localStorage.setItem(TOPBAR_STYLE_KEY, style); } catch (e) { /* ignore */ }
    }
    renderTopbarStyle();
    if (typeof window.__syncThumbs === 'function') {
      window.__syncThumbs();
      requestAnimationFrame(() => window.__syncThumbs());
    }
  };
  /* 3D-компаньон на главной: вкладка «Настройки → Моделька».
     Модель, скорость анимаций и тон кожи хранятся локально;
     avatar.js читает их при загрузке и получает событие при изменении. */
  const COMPANION_ENABLED_KEY = 'astra_companion_enabled_v1';
  const COMPANION_MODEL_KEY = 'astra_companion_model_v1';
  const COMPANION_SPEED_KEY = 'astra_companion_speed_v1';
  const COMPANION_SKIN_KEY = 'astra_companion_skin_v1';
  const COMPANION_MODELS = {
    astra: { label: 'Образ 1' },
    astra2: { label: 'Образ 2' },
    astra3: { label: 'Образ 3' },
    astra4: { label: 'Образ 4' },
    astra5: { label: 'Образ 5' },
  };
  const COMPANION_DEFAULTS = {
    model: 'astra',
    speed: 1,
    skin: '#f8c8b8',
  };
  const COMPANION_SPEED_MIN = 0.5;
  const COMPANION_SPEED_MAX = 2;
  const companionStorage = {
    read(key, fallback) {
      try {
        const raw = localStorage.getItem(key);
        return raw == null ? fallback : raw;
      } catch (e) { return fallback; }
    },
    write(key, value) {
      try { localStorage.setItem(key, String(value)); } catch (e) { /* ignore */ }
    },
  };
  const clampCompanion = (v, a, b) => Math.min(b, Math.max(a, v));
  const normalizeCompanionModel = (v) => (
    Object.prototype.hasOwnProperty.call(COMPANION_MODELS, v) ? v : 'astra'
  );
  const normalizeCompanionSpeed = (v) => {
    const n = Number(v);
    return Number.isFinite(n)
      ? Math.round(clampCompanion(n, COMPANION_SPEED_MIN, COMPANION_SPEED_MAX) * 100) / 100
      : COMPANION_DEFAULTS.speed;
  };
  const normalizeCompanionSkin = (v) => {
    let s = String(v || '').trim().toLowerCase();
    if (/^#[0-9a-f]{3}$/.test(s)) {
      s = '#' + s[1] + s[1] + s[2] + s[2] + s[3] + s[3];
    }
    return /^#[0-9a-f]{6}$/.test(s) ? s : COMPANION_DEFAULTS.skin;
  };
  const normalizeCompanionBool = (v, fallback) => {
    if (v === true || v === false) return v;
    if (v === '1' || v === 'on' || v === 1) return true;
    if (v === '0' || v === 'off' || v === 0) return false;
    return fallback;
  };
  const readCompanionFlag = (key, fallback) => {
    const raw = companionStorage.read(key, null);
    return raw == null ? fallback : normalizeCompanionBool(raw, fallback);
  };
  const getCompanionEnabled = () => readCompanionFlag(COMPANION_ENABLED_KEY, true);
  const getCompanionModel = () => normalizeCompanionModel(
    companionStorage.read(COMPANION_MODEL_KEY, COMPANION_DEFAULTS.model));
  const getCompanionSpeed = () => normalizeCompanionSpeed(
    companionStorage.read(COMPANION_SPEED_KEY, COMPANION_DEFAULTS.speed));
  const getCompanionSkin = () => normalizeCompanionSkin(
    companionStorage.read(COMPANION_SKIN_KEY, COMPANION_DEFAULTS.skin));

  const formatCompanionSpeed = (speed) => {
    const rounded = Math.round(normalizeCompanionSpeed(speed) * 100) / 100;
    return `${rounded.toFixed(2).replace(/0$/, '')}×`;
  };
  const notifyCompanionSettings = (key = '') => {
    try {
      window.dispatchEvent(new CustomEvent('astra:companion-settings', { detail: { key } }));
    } catch (e) { /* ignore */ }
  };

  const renderCompanionSettings = () => {
    const enabled = getCompanionEnabled();
    const model = getCompanionModel();
    const speed = getCompanionSpeed();
    const skin = getCompanionSkin();
    const modelLabel = (COMPANION_MODELS[model] || COMPANION_MODELS.astra).label;

    const sw = document.getElementById('settingsCompanionToggle');
    if (sw) sw.checked = enabled;
    const overview = document.getElementById('companionOverview');
    if (overview) {
      overview.textContent = `${modelLabel} · ${formatCompanionSpeed(speed)} · ${enabled ? 'включена' : 'выключена'}`;
    }
    document.querySelectorAll('[data-companion-model]').forEach((card) => {
      const active = card.dataset.companionModel === model;
      card.classList.toggle('active', active);
      card.setAttribute('aria-checked', String(active));
    });

    const speedInput = document.getElementById('companionSpeed');
    if (speedInput && Number(speedInput.value) !== speed) speedInput.value = String(speed);
    const speedOutput = document.getElementById('companionSpeedValue');
    if (speedOutput) speedOutput.textContent = formatCompanionSpeed(speed);

    const colorInput = document.getElementById('companionSkinColor');
    if (colorInput && colorInput.value !== skin) colorInput.value = skin;
    const swatch = document.getElementById('companionSkinSwatch');
    if (swatch) swatch.style.setProperty('--skin-color', skin);
    const hex = document.getElementById('companionSkinValue');
    if (hex) hex.textContent = skin.toUpperCase();
    const resetSkin = document.getElementById('companionSkinReset');
    if (resetSkin) resetSkin.disabled = skin === COMPANION_DEFAULTS.skin;
    document.querySelectorAll('#companionSkinPresets [data-skin]').forEach((btn) => {
      const active = normalizeCompanionSkin(btn.dataset.skin) === skin;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-pressed', String(active));
    });

  };

  const applyCompanionEnabled = (value, save = false) => {
    const on = normalizeCompanionBool(value, true);
    document.documentElement.dataset.companion = on ? 'on' : 'off';
    if (save) companionStorage.write(COMPANION_ENABLED_KEY, on ? '1' : '0');
    renderCompanionSettings();
    return on;
  };

  const setCompanionModel = (value, options = {}) => {
    const model = normalizeCompanionModel(value);
    companionStorage.write(COMPANION_MODEL_KEY, model);
    renderCompanionSettings();
    notifyCompanionSettings(COMPANION_MODEL_KEY);
    if (options.toast !== false) {
      toast(`Моделька: ${(COMPANION_MODELS[model] || COMPANION_MODELS.astra).label.toLowerCase()}`);
    }
  };
  const setCompanionSpeed = (value, options = {}) => {
    const speed = normalizeCompanionSpeed(value);
    companionStorage.write(COMPANION_SPEED_KEY, String(speed));
    renderCompanionSettings();
    notifyCompanionSettings(COMPANION_SPEED_KEY);
    if (options.toast) toast(`Скорость анимаций: ${formatCompanionSpeed(speed)}`);
  };
  const setCompanionSkin = (value, options = {}) => {
    const skin = normalizeCompanionSkin(value);
    companionStorage.write(COMPANION_SKIN_KEY, skin);
    renderCompanionSettings();
    notifyCompanionSettings(COMPANION_SKIN_KEY);
    if (options.toast) toast('Цвет кожи обновлён');
  };

  document.getElementById('settingsCompanionToggle')
    ?.addEventListener('change', (event) => {
      const on = applyCompanionEnabled(!!event.currentTarget.checked, true);
      toast(on ? '3D-компаньон включён' : '3D-компаньон выключен');
    });
  document.getElementById('companionModelList')?.addEventListener('click', (event) => {
    const card = event.target.closest('[data-companion-model]');
    if (!card) return;
    const next = normalizeCompanionModel(card.dataset.companionModel);
    if (next === getCompanionModel()) return;
    setCompanionModel(next);
  });
  const companionSpeedInput = document.getElementById('companionSpeed');
  companionSpeedInput?.addEventListener('input', () => {
    setCompanionSpeed(companionSpeedInput.value);
  });
  companionSpeedInput?.addEventListener('change', () => {
    setCompanionSpeed(companionSpeedInput.value, { toast: true });
  });
  const companionColorInput = document.getElementById('companionSkinColor');
  companionColorInput?.addEventListener('input', () => {
    setCompanionSkin(companionColorInput.value);
  });
  companionColorInput?.addEventListener('change', () => {
    setCompanionSkin(companionColorInput.value, { toast: true });
  });
  document.getElementById('companionSkinPresets')?.addEventListener('click', (event) => {
    const btn = event.target.closest('[data-skin]');
    if (!btn) return;
    const skin = normalizeCompanionSkin(btn.dataset.skin);
    if (skin === getCompanionSkin()) return;
    setCompanionSkin(skin, { toast: true });
  });
  document.getElementById('companionSkinReset')?.addEventListener('click', () => {
    if (getCompanionSkin() === COMPANION_DEFAULTS.skin) return;
    setCompanionSkin(COMPANION_DEFAULTS.skin, { toast: true });
  });
  document.getElementById('companionResetAll')?.addEventListener('click', () => {
    companionStorage.write(COMPANION_MODEL_KEY, COMPANION_DEFAULTS.model);
    companionStorage.write(COMPANION_SPEED_KEY, String(COMPANION_DEFAULTS.speed));
    companionStorage.write(COMPANION_SKIN_KEY, COMPANION_DEFAULTS.skin);
    renderCompanionSettings();
    notifyCompanionSettings('reset');
    toast('Настройки модельки сброшены');
  });
  /* ── оглавление вкладки «Моделька» ── */
  const companionView = document.querySelector('.view.companion-view');
  const companionOutline = companionView?.querySelector('.companion-outline');
  const companionOutlineLinks = companionOutline
    ? $$('.companion-outline-link', companionOutline) : [];
  let companionOutlineSpyTimer = 0;
  let companionOutlineSpyLocked = false;

  function setCompanionOutlineCurrent(link) {
    if (!link) return;
    companionOutlineLinks.forEach((item) => item.classList.toggle('active', item === link));
  }

  function scrollToCompanionTarget(targetId, behavior = 'smooth') {
    const target = document.getElementById(targetId);
    if (!target) return false;
    const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    target.scrollIntoView({ behavior: reduce ? 'auto' : behavior, block: 'start' });
    return true;
  }

  function syncCompanionOutlineFromScroll() {
    if (!companionView || !companionOutlineLinks.length) return;
    if (document.body.dataset.view !== 'companion' || companionOutlineSpyLocked) return;
    const viewTop = companionView.getBoundingClientRect().top;
    const threshold = viewTop + 184;
    let active = companionOutlineLinks[0];
    for (const link of companionOutlineLinks) {
      const target = document.getElementById(link.dataset.companionTarget);
      if (!target) continue;
      if (target.getBoundingClientRect().top <= threshold) active = link;
      else break;
    }
    if (companionView.scrollTop + companionView.clientHeight >= companionView.scrollHeight - 3) {
      active = companionOutlineLinks[companionOutlineLinks.length - 1];
    }
    setCompanionOutlineCurrent(active);
  }

  function setupCompanionOutline() {
    if (!companionView || !companionOutline) return;
    const unlockSpy = () => { companionOutlineSpyLocked = false; };
    companionOutlineLinks.forEach((link) => {
      link.addEventListener('click', () => {
        companionOutlineSpyLocked = true;
        clearTimeout(companionOutlineSpyTimer);
        setCompanionOutlineCurrent(link);
        scrollToCompanionTarget(link.dataset.companionTarget, 'smooth');
      });
    });
    companionView.addEventListener('scroll', () => {
      if (companionOutlineSpyLocked) return;
      clearTimeout(companionOutlineSpyTimer);
      companionOutlineSpyTimer = setTimeout(syncCompanionOutlineFromScroll, 90);
    }, { passive: true });
    companionView.addEventListener('wheel', unlockSpy, { passive: true });
    companionView.addEventListener('touchstart', unlockSpy, { passive: true });
    companionView.addEventListener('touchmove', unlockSpy, { passive: true });
    companionView.addEventListener('pointerdown', (event) => {
      if (!event.target.closest('.companion-outline')) unlockSpy();
    }, true);
    companionView.addEventListener('keydown', (event) => {
      if (['ArrowDown', 'ArrowUp', 'PageDown', 'PageUp', 'Home', 'End', ' '].includes(event.key)) unlockSpy();
    });
  }
  setupCompanionOutline();

  /* ── Мастерская: вкладки MCP и Магазин ───────────────────────── */
  const mcpView = document.querySelector('.view.workshop-view');
  if (mcpView) {
    const MCP_BUILTIN_KEY = 'astra.mcp.builtins.v1';
    const MCP_TRANSPORTS = {
      stdio: {
        label: 'stdio',
        targetLabel: 'Команда запуска',
        placeholder: 'npx -y @modelcontextprotocol/server-filesystem ~/Документы',
        hint: 'Команда запускается на этом компьютере как MCP-сервер по stdio.',
      },
      http: {
        label: 'HTTP',
        targetLabel: 'URL сервера',
        placeholder: 'http://127.0.0.1:3001/mcp',
        hint: 'Streamable HTTP: подключение к MCP-серверу по URL.',
      },
      sse: {
        label: 'SSE',
        targetLabel: 'URL потока',
        placeholder: 'http://127.0.0.1:3001/sse',
        hint: 'Устаревший транспорт MCP через Server-Sent Events.',
      },
    };
    const MCP_BUILTINS = [
      {
        id: 'commands',
        name: 'Команды Астры',
        desc: 'Офлайн-команды: список, подбор по фразе и запуск сценариев.',
        icon: 'i-commands',
        tone: 'green',
        transport: 'локальный мост',
        endpoint: 'http://127.0.0.1:8899/api/commands',
        note: 'Локальный мост приложения к редактору команд Астры. Сценарии выполняются на этом компьютере.',
        tools: [
          { name: 'commands_list', desc: 'Список команд и их блоков' },
          { name: 'commands_match', desc: 'Подбор команды по фразе-триггеру' },
          { name: 'commands_run', desc: 'Запуск команды по id или названию' },
        ],
      },
      {
        id: 'system',
        name: 'Система и плеер',
        desc: 'Показатели компьютера, погода, курсы и управление плеером.',
        icon: 'i-cpu',
        tone: 'blue',
        transport: 'локальный мост',
        endpoint: 'http://127.0.0.1:8899/api/widgets',
        note: 'Локальный мост приложения: данные виджетов и команды плееру на этом компьютере.',
        tools: [
          { name: 'widgets_snapshot', desc: 'CPU, память, погода, валюты и статус плеера' },
          { name: 'player_state', desc: 'Текущий трек и состояние плеера' },
          { name: 'player_command', desc: 'Управление плеером: play, pause, next, prev' },
        ],
      },
      {
        id: 'timers',
        name: 'Таймеры и голос',
        desc: 'Активные таймеры, уровень микрофона и состояние танца.',
        icon: 'i-timer',
        tone: 'amber',
        transport: 'локальный мост',
        endpoint: 'http://127.0.0.1:8899/api/timers',
        note: 'Локальный мост приложения к таймерам, голосовому уровню и анимации модельки.',
        tools: [
          { name: 'timers_list', desc: 'Список запущенных таймеров' },
          { name: 'voice_level', desc: 'Текущий уровень микрофона' },
          { name: 'dance_state', desc: 'Запущен ли танец модельки' },
        ],
      },
      {
        id: 'settings',
        name: 'Настройки Астры',
        desc: 'Команды, тема, островок и распознавание речи — только чтение.',
        icon: 'i-settings',
        tone: 'violet',
        transport: 'локальный мост',
        endpoint: 'http://127.0.0.1:8899/api/settings/commands',
        note: 'Локальный мост приложения к текущим параметрам. Изменения вносятся в разделе «Настройки».',
        tools: [
          { name: 'command_settings', desc: 'Открытие ссылок и рабочие столы' },
          { name: 'theme_settings', desc: 'Базовая тема и схема оформления' },
          { name: 'island_settings', desc: 'Положение и вид островка' },
          { name: 'speech_settings', desc: 'Распознаватель речи и модель Whisper' },
        ],
      },
    ];
    const MCP_BUILTIN_BY_ID = Object.fromEntries(MCP_BUILTINS.map((server) => [server.id, server]));
    const mcpIcon = (name) => `<svg class="icon" aria-hidden="true"><use href="#${name}"></use></svg>`;
    const mcpPlural = (count, one, few, many) => {
      const n = Math.abs(Number(count) || 0);
      const n10 = n % 10;
      const n100 = n % 100;
      if (n10 === 1 && n100 !== 11) return one;
      if (n10 >= 2 && n10 <= 4 && (n100 < 12 || n100 > 14)) return few;
      return many;
    };
    const mcpTransportOf = (entry) => (
      Object.prototype.hasOwnProperty.call(MCP_TRANSPORTS, entry) ? entry : null
    );
    const mcpBusyIcon = '<span class="mcp-spinner" aria-hidden="true"></span>';

    const mcpServersEl = document.getElementById('mcpServers');
    const mcpServicesEl = document.getElementById('mcpServices');
    const mcpServicesEmpty = document.getElementById('mcpServicesEmpty');
    const mcpServicesEmptyText = document.getElementById('mcpServicesEmptyText');
    const mcpServicesReset = document.getElementById('mcpServicesReset');
    const mcpServiceSearch = document.getElementById('mcpServiceSearch');
    const mcpServiceSearchClear = document.getElementById('mcpServiceSearchClear');
    const mcpServiceFilters = document.getElementById('mcpServiceFilters');
    const mcpMaster = document.getElementById('mcpMasterToggle');
    const mcpAddForm = document.getElementById('mcpAddForm');
    const mcpAddName = document.getElementById('mcpAddName');
    const mcpAddTransport = document.getElementById('mcpAddTransport');
    const mcpAddTarget = document.getElementById('mcpAddTarget');
    const mcpAddTargetLabel = document.getElementById('mcpAddTargetLabel');
    const mcpFormHint = document.getElementById('mcpFormHint');
    const mcpAddSubmit = mcpAddForm?.querySelector('.mcp-add-submit');
    const storeServicesEl = document.getElementById('storeServices');
    const storeEmpty = document.getElementById('storeEmpty');
    const storeEmptyText = document.getElementById('storeEmptyText');
    const storeReset = document.getElementById('storeReset');
    const storeSearch = document.getElementById('storeSearch');
    const storeSearchClear = document.getElementById('storeSearchClear');
    const storeFilters = document.getElementById('storeFilters');
    const storeCount = document.getElementById('storeCount');

    let mcpState = { enabled: true, installed: {}, custom: [], preinstalled: [], catalogCount: 25 };
    let mcpCatalog = [];
    let mcpCatalogById = {};
    let mcpPreinstalled = [];
    let mcpCatalogCount = 25;
    let mcpLoaded = false;
    let mcpLoadError = '';
    let mcpMasterBusy = false;
    let mcpAddBusy = false;
    const mcpBusy = new Set();
    const mcpSaving = new Set();
    const mcpChecks = {};
    const mcpExpanded = new Set();
    let mcpServiceQuery = '';
    let mcpServiceFilter = 'all';
    let mcpBuiltins = Object.fromEntries(MCP_BUILTINS.map((server) => [server.id, true]));
    try {
      const savedBuiltins = JSON.parse(localStorage.getItem(MCP_BUILTIN_KEY) || 'null');
      if (savedBuiltins && typeof savedBuiltins === 'object') {
        MCP_BUILTINS.forEach((server) => {
          if (typeof savedBuiltins[server.id] === 'boolean') mcpBuiltins[server.id] = savedBuiltins[server.id];
        });
      }
    } catch (e) { /* локальные мосты по умолчанию включены */ }

    let storeQuery = '';
    let storeFilter = 'all';
    const storeExpanded = new Set();
    const storeBusy = new Map();

    function mcpSaveBuiltins() {
      try {
        localStorage.setItem(MCP_BUILTIN_KEY, JSON.stringify(mcpBuiltins));
      } catch (e) { /* некритично */ }
    }

    async function mcpApi(path, options = {}) {
      const init = { cache: 'no-store', method: options.method || 'GET', headers: { ...(options.headers || {}) } };
      if (options.body !== undefined) {
        init.headers['Content-Type'] = 'application/json';
        init.body = JSON.stringify(options.body);
      }
      let response;
      try {
        response = await fetch(path, init);
      } catch (e) {
        throw new Error('Нет связи с сервером Астры');
      }
      let data = null;
      try { data = await response.json(); } catch (e) { data = null; }
      if (!response.ok || !data || data.ok === false) {
        const message = (data && (data.error || data.message)) || `Ошибка сервера (${response.status})`;
        throw new Error(message);
      }
      return data;
    }

    function mcpCatalogOf(sid) {
      return mcpCatalogById[sid] || null;
    }

    function mcpServiceIconId(sid, service = null) {
      const item = service || mcpCatalogOf(sid);
      return (item && item.icon) || `ib-${sid}`;
    }

    function mcpInstalledState(sid) {
      return mcpState.installed && Object.prototype.hasOwnProperty.call(mcpState.installed, sid)
        ? mcpState.installed[sid] : null;
    }

    function mcpIsInstalled(sid) {
      return !!mcpInstalledState(sid);
    }

    function mcpIsPreinstalled(sid) {
      return mcpPreinstalled.includes(sid) || !!(mcpInstalledState(sid) && mcpInstalledState(sid).preinstalled);
    }

    function mcpEmitState() {
      try {
        window.dispatchEvent(new CustomEvent('astra:mcp-state', {
          detail: { state: mcpState, catalog: mcpCatalog },
        }));
      } catch (e) { /* некритично */ }
    }

    function mcpApplyState(data) {
      if (!data || typeof data !== 'object') return;
      mcpState = {
        enabled: data.enabled !== false,
        installed: data.installed && typeof data.installed === 'object' ? data.installed : {},
        custom: Array.isArray(data.custom) ? data.custom : [],
        preinstalled: Array.isArray(data.preinstalled) ? data.preinstalled : mcpPreinstalled,
        catalogCount: Number(data.catalogCount) || mcpCatalogCount,
      };
      if (Array.isArray(data.preinstalled)) mcpPreinstalled = data.preinstalled.slice();
      if (Number(data.catalogCount)) mcpCatalogCount = Number(data.catalogCount);
      mcpEmitState();
    }

    function mcpApplyCatalog(data) {
      mcpCatalog = Array.isArray(data.services) ? data.services : [];
      mcpCatalogById = Object.fromEntries(mcpCatalog.map((service) => [service.id, service]));
      mcpPreinstalled = Array.isArray(data.preinstalled) ? data.preinstalled.slice() : [];
      mcpCatalogCount = mcpCatalog.length || 25;
      mcpEmitState();
    }

    async function mcpLoadAll() {
      mcpLoaded = false;
      mcpLoadError = '';
      mcpRenderAll();
      try {
        const [catalogData, stateData] = await Promise.all([
          mcpApi('/api/mcp/catalog'),
          mcpApi('/api/mcp/state'),
        ]);
        mcpApplyCatalog(catalogData);
        mcpApplyState(stateData);
        mcpLoaded = true;
      } catch (err) {
        mcpLoadError = (err && err.message) || 'Не удалось загрузить MCP';
        mcpLoaded = false;
      }
      mcpRenderAll();
    }

    function mcpMissingText(sid, missing) {
      if (!Array.isArray(missing) || !missing.length) return '';
      const service = mcpCatalogOf(sid);
      const labels = missing.map((key) => {
        const field = (service?.fields || []).find((f) => f.key === key);
        return field ? field.label : key;
      });
      return `Заполни: ${labels.join(', ')}`;
    }

    function mcpStatusInfo(item, busy = false) {
      if (busy) {
        return { key: 'busy', label: 'проверяем…', cls: 'is-busy', detail: 'Подключаемся к MCP-серверу…' };
      }
      const enabled = !!(item && item.enabled);
      const status = item && item.status;
      const detail = (item && item.detail) || '';
      if (!mcpState.enabled) {
        if (enabled) return { key: 'paused', label: 'пауза', cls: 'is-warn', detail: 'MCP выключен общим переключателем' };
        return { key: 'off', label: 'выключен', cls: 'is-muted', detail: 'MCP выключен общим переключателем' };
      }
      if (!enabled) {
        return { key: 'off', label: 'выключен', cls: 'is-muted', detail: item?.installed === false ? 'Сервис не установлен' : 'Сервис выключен' };
      }
      if (status === 'connected') {
        return { key: 'connected', label: 'подключён', cls: 'is-ok', detail: detail || 'MCP-сервер работает' };
      }
      if (status === 'needs_auth') {
        return { key: 'needs_auth', label: 'нужен доступ', cls: 'is-warn', detail: detail || 'Нужна авторизация' };
      }
      if (status === 'error') {
        return { key: 'error', label: 'ошибка', cls: 'is-err', detail: detail || 'Не удалось подключиться' };
      }
      return { key: 'off', label: 'выключен', cls: 'is-muted', detail: detail || 'Сервис выключен' };
    }

    function mcpToolRows(tools) {
      if (!Array.isArray(tools) || !tools.length) {
        return '<p class="mcp-details-note">Инструменты появятся после успешного запуска MCP-сервера.</p>';
      }
      return `<ul class="mcp-tool-list">${tools.map((tool) => {
        const desc = tool.description || tool.title || '';
        return `<li><code>${esc(tool.name || '')}</code><span>${esc(desc)}</span></li>`;
      }).join('')}</ul>`;
    }

    function mcpBuiltinCard(server) {
      const serverOn = mcpBuiltins[server.id] !== false;
      const active = mcpState.enabled && serverOn;
      const open = mcpExpanded.has(server.id);
      const offBadge = !serverOn
        ? '<span class="mcp-badge mcp-badge-off">выключен</span>'
        : (mcpState.enabled ? '' : '<span class="mcp-badge mcp-badge-off">пауза</span>');
      return `<article class="mcp-server mcp-server-builtin${active ? ' is-enabled' : ' is-off'}${open ? ' is-open' : ''}" data-mcp-server="${esc(server.id)}" data-tone="${server.tone}">
        <div class="mcp-server-main">
          <span class="mcp-server-icon" aria-hidden="true">${mcpIcon(server.icon)}</span>
          <div class="mcp-server-copy">
            <div class="mcp-server-title-row">
              <h3 class="mcp-server-name">${esc(server.name)}</h3>
              <span class="mcp-badge">встроенный</span>
              ${offBadge}
            </div>
            <p class="mcp-server-desc">${esc(server.desc)}</p>
            <div class="mcp-server-meta">
              <span>${mcpIcon('i-nodes')}<span>${server.tools.length} ${mcpPlural(server.tools.length, 'инструмент', 'инструмента', 'инструментов')}</span></span>
              <span>${mcpIcon('i-server')}<span>${esc(server.transport)}</span></span>
            </div>
          </div>
          <div class="mcp-server-actions">
            <label class="mcp-switch" title="${serverOn ? 'Выключить мост' : 'Включить мост'}">
              <input type="checkbox" data-mcp-toggle="${esc(server.id)}" aria-label="Мост ${esc(server.name)}" ${serverOn ? 'checked' : ''} ${mcpState.enabled ? '' : 'disabled'}>
              <span class="mcp-switch-track" aria-hidden="true"></span>
            </label>
            <button class="mcp-icon-btn mcp-expand" type="button" data-mcp-expand="${esc(server.id)}" aria-expanded="${open}" aria-controls="mcpDetails-${esc(server.id)}" title="${open ? 'Свернуть' : 'Показать инструменты'}">${mcpIcon('i-chevron-down')}</button>
          </div>
        </div>
        <div class="mcp-server-details" id="mcpDetails-${esc(server.id)}" aria-hidden="${open ? 'false' : 'true'}"${open ? '' : ' inert'}>
          <div class="mcp-server-details-inner">
            <div class="mcp-server-details-body">
              <div class="mcp-endpoint">
                <span>Локальная точка входа</span>
                <code>${esc(server.endpoint)}</code>
                <button class="mcp-copy-btn" type="button" data-mcp-copy="${esc(server.endpoint)}" title="Скопировать адрес">Копировать</button>
              </div>
              <div class="mcp-tools">
                <span class="mcp-tools-label">Инструменты</span>
                <ul class="mcp-tool-list">
                  ${server.tools.map((tool) => `<li><code>${esc(tool.name)}</code><span>${esc(tool.desc)}</span></li>`).join('')}
                </ul>
              </div>
              <p class="mcp-details-note">${esc(server.note)}${active ? '' : ' Сейчас мост выключен.'}</p>
            </div>
          </div>
        </div>
      </article>`;
    }

    function mcpCustomCard(server) {
      const busy = mcpBusy.has(server.id);
      const open = mcpExpanded.has(server.id);
      const cfg = MCP_TRANSPORTS[server.transport] || MCP_TRANSPORTS.stdio;
      const st = mcpStatusInfo(server, busy);
      const active = mcpState.enabled && server.enabled;
      const tools = Array.isArray(server.tools) ? server.tools : [];
      return `<article class="mcp-server mcp-server-custom${active ? ' is-enabled' : ' is-off'}${open ? ' is-open' : ''}${busy ? ' is-busy' : ''}" data-mcp-server="${esc(server.id)}" data-tone="custom">
        <div class="mcp-server-main">
          <span class="mcp-server-icon" aria-hidden="true">${mcpIcon('i-mcp')}</span>
          <div class="mcp-server-copy">
            <div class="mcp-server-title-row">
              <h3 class="mcp-server-name">${esc(server.name)}</h3>
              <span class="mcp-badge mcp-badge-custom">свой</span>
              <span class="mcp-badge ${st.cls}">${st.label}</span>
            </div>
            <p class="mcp-server-desc">Пользовательский сервер · ${esc(cfg.label)}-подключение</p>
            <p class="mcp-service-state ${st.cls}"><i aria-hidden="true"></i><span>${esc(st.detail)}</span></p>
            <div class="mcp-server-meta">
              <span>${mcpIcon('i-link')}<span>${esc(cfg.label)}</span></span>
              <span>${mcpIcon('i-nodes')}<span>${tools.length} ${mcpPlural(tools.length, 'инструмент', 'инструмента', 'инструментов')}</span></span>
            </div>
          </div>
          <div class="mcp-server-actions">
            <label class="mcp-switch" title="${server.enabled ? 'Выключить сервер' : 'Включить сервер'}">
              <input type="checkbox" data-mcp-toggle="${esc(server.id)}" aria-label="Сервер ${esc(server.name)}" ${server.enabled ? 'checked' : ''} ${mcpState.enabled && !busy ? '' : 'disabled'}>
              <span class="mcp-switch-track" aria-hidden="true"></span>
            </label>
            <button class="mcp-icon-btn mcp-delete" type="button" data-mcp-delete="${esc(server.id)}" title="Удалить сервер" aria-label="Удалить сервер ${esc(server.name)}" ${busy ? 'disabled' : ''}>${mcpIcon('i-trash')}</button>
            <button class="mcp-icon-btn mcp-expand" type="button" data-mcp-expand="${esc(server.id)}" aria-expanded="${open}" aria-controls="mcpDetails-${esc(server.id)}" title="${open ? 'Свернуть' : 'Показать инструменты и параметры'}">${mcpIcon('i-chevron-down')}</button>
          </div>
        </div>
        <div class="mcp-server-details" id="mcpDetails-${esc(server.id)}" aria-hidden="${open ? 'false' : 'true'}"${open ? '' : ' inert'}>
          <div class="mcp-server-details-inner">
            <div class="mcp-server-details-body">
              <div class="mcp-conn-summary ${st.cls}">
                <i aria-hidden="true"></i>
                <div><strong>${st.label}</strong><span>${esc(st.detail)}</span></div>
              </div>
              <div class="mcp-endpoint">
                <span>${esc(cfg.targetLabel)}</span>
                <code>${esc(server.target)}</code>
                <button class="mcp-copy-btn" type="button" data-mcp-copy="${esc(server.target)}" title="Скопировать">Копировать</button>
              </div>
              <div class="mcp-tools">
                <span class="mcp-tools-label">Инструменты MCP${tools.length ? ` · ${tools.length}` : ''}</span>
                ${mcpToolRows(tools)}
              </div>
              <p class="mcp-details-note">Сервер запускается и останавливается автоматически. Настройки хранятся на сервере Астры.</p>
            </div>
          </div>
        </div>
      </article>`;
    }

    function mcpAuthField(field, cred, sid) {
      const key = field.key;
      const saved = !!cred.saved;
      const value = field.secret ? '' : (cred.value || '');
      const placeholder = field.secret && saved
        ? 'Сохранено — оставь пустым, чтобы не менять'
        : (field.placeholder || '');
      const inputType = field.secret ? 'password' : 'text';
      const fieldId = `mcpField-${sid}-${key}`;
      const inputMode = field.inputMode ? ` inputmode="${esc(field.inputMode)}"` : '';
      return `<div class="mcp-auth-field">
        <div class="mcp-auth-label">
          <label for="${esc(fieldId)}">${esc(field.label)}${field.required ? ' *' : ''}</label>
          ${saved ? `<span class="mcp-auth-saved">${field.secret ? 'сохранено' : 'заполнено'}</span>` : ''}
        </div>
        <div class="mcp-auth-input-wrap${saved && field.secret ? ' has-forget' : ''}">
          <input id="${esc(fieldId)}" class="mcp-auth-input" type="${inputType}" name="${esc(key)}" data-mcp-field="${esc(key)}" value="${esc(value)}" placeholder="${esc(placeholder)}"${inputMode} autocomplete="off" spellcheck="false">
          ${saved && field.secret ? `<button class="mcp-auth-forget" type="button" data-mcp-forget="${esc(key)}" title="Удалить сохранённое значение">Забыть</button>` : ''}
        </div>
        ${field.help ? `<small class="mcp-auth-help">${esc(field.help)}</small>` : ''}
      </div>`;
    }

    function mcpCheckMarkup(check) {
      if (!check) return '';
      const info = check.status === 'connected'
        ? { label: 'Подключение работает', cls: 'is-ok' }
        : check.status === 'needs_auth'
          ? { label: 'Нужна авторизация', cls: 'is-warn' }
          : check.status === 'error'
            ? { label: 'Не удалось подключиться', cls: 'is-err' }
            : { label: 'Проверка завершена', cls: '' };
      return `<span class="mcp-auth-result ${info.cls}"><strong>${info.label}</strong>${check.detail ? ` · ${esc(check.detail)}` : ''}</span>`;
    }

    function mcpTelegramLogin(service, serviceState, sid) {
      if (!service || service.login !== 'telegram_code') return '';
      const enabled = serviceState.enabled === true && mcpState.enabled;
      const disabled = enabled ? '' : 'disabled';
      const hint = enabled
        ? 'Сначала сохрани API ID, API Hash и телефон, затем запроси код и войди.'
        : 'Включи сервис переключателем выше, чтобы запросить код и войти в аккаунт.';
      return `<div class="mcp-tg-login" data-mcp-tg-login="${esc(sid)}">
        <div class="mcp-tg-login-head">
          <span class="mcp-tools-label">Вход в аккаунт</span>
          <small>${esc(hint)}</small>
        </div>
        <div class="mcp-tg-login-step">
          <button class="panel-btn mcp-tg-login-btn" type="button" data-mcp-tg-action="request" ${disabled}>Запросить код</button>
          <span class="mcp-tg-login-note">Код придёт в приложение Telegram или по SMS.</span>
        </div>
        <div class="mcp-tg-login-fields">
          <input class="mcp-auth-input" type="text" inputmode="numeric" autocomplete="one-time-code" data-mcp-tg-code placeholder="Код из Telegram" aria-label="Код из Telegram" ${disabled}>
          <input class="mcp-auth-input" type="password" autocomplete="off" data-mcp-tg-password placeholder="Пароль 2FA (если включён)" aria-label="Пароль двухэтапной аутентификации" ${disabled}>
        </div>
        <div class="mcp-tg-login-actions">
          <button class="panel-btn primary mcp-tg-login-btn" type="button" data-mcp-tg-action="signin" ${disabled}>Войти</button>
          <button class="panel-btn mcp-tg-login-btn mcp-tg-login-reset" type="button" data-mcp-tg-action="reset" ${disabled}>Сбросить вход</button>
        </div>
        <span class="mcp-auth-result mcp-tg-login-result" data-mcp-tg-result aria-live="polite"></span>
      </div>`;
    }

    function mcpTgToolMessage(data) {
      const text = String((data && data.text) || '').trim();
      if (!text) return '';
      try {
        const parsed = JSON.parse(text);
        if (parsed && typeof parsed === 'object') {
          if (parsed.detail) return String(parsed.detail);
          if (parsed.account) {
            const acc = parsed.account;
            return `Аккаунт: ${acc.name || acc.username || acc.id || 'Telegram'}`;
          }
        }
      } catch (e) { /* не JSON — показываем текст как есть */ }
      return text.length > 300 ? `${text.slice(0, 300)}…` : text;
    }

    function mcpTgSetBusy(box, busy) {
      if (!box) return;
      box.classList.toggle('is-busy', !!busy);
      box.querySelectorAll('button, input').forEach((el) => {
        if (busy) {
          el.dataset.tgWasDisabled = el.disabled ? '1' : '0';
          el.disabled = true;
        } else {
          el.disabled = el.dataset.tgWasDisabled === '1';
          delete el.dataset.tgWasDisabled;
        }
      });
    }

    function mcpTgResultBox(box, text, cls = '') {
      const result = box?.querySelector('[data-mcp-tg-result]');
      if (!result) return;
      result.className = `mcp-auth-result mcp-tg-login-result${cls ? ` ${cls}` : ''}`;
      result.textContent = text || '';
    }

    async function mcpTelegramLoginAction(btn) {
      const box = btn.closest('[data-mcp-tg-login]');
      const sid = box?.dataset.mcpTgLogin;
      const action = btn.dataset.mcpTgAction;
      if (!box || !sid || box.classList.contains('is-busy')) return;
      const codeInput = box.querySelector('[data-mcp-tg-code]');
      const passInput = box.querySelector('[data-mcp-tg-password]');
      const code = codeInput ? String(codeInput.value || '').trim() : '';
      const password = passInput ? String(passInput.value || '') : '';
      if (action === 'signin' && !code && !password) {
        mcpTgResultBox(box, 'Введи код из Telegram (и пароль 2FA, если он включён).', 'is-err');
        codeInput?.focus({ preventScroll: true });
        return;
      }
      if (action === 'reset') {
        let approved = true;
        try { approved = window.confirm('Сбросить локальную сессию Telegram на этом компьютере? Другие сеансы Telegram не затрагиваются.'); } catch (e) { approved = true; }
        if (!approved) return;
      }
      const tool = action === 'request' ? 'request_code' : action === 'signin' ? 'sign_in' : 'reset_session';
      const args = action === 'signin'
        ? { ...(code ? { code } : {}), ...(password ? { password } : {}) }
        : {};
      mcpTgSetBusy(box, true);
      mcpTgResultBox(box, action === 'request' ? 'Отправляем код…' : action === 'signin' ? 'Проверяем вход…' : 'Сбрасываем сессию…', '');
      try {
        const data = await mcpApi('/api/mcp/tool', { method: 'POST', body: { service: sid, tool, arguments: args } });
        const message = mcpTgToolMessage(data) || (action === 'request' ? 'Код отправлен.' : action === 'signin' ? 'Вход выполнен.' : 'Сессия сброшена.');
        if (action === 'signin') {
          let check = null;
          try {
            const tested = await mcpApi('/api/mcp/service/test', { method: 'POST', body: { id: sid } });
            if (tested.state) mcpApplyState(tested.state);
            if (tested.check) { mcpChecks[sid] = tested.check; check = tested.check; }
          } catch (e) { /* статус обновится при следующей проверке */ }
          mcpTgSetBusy(box, false);
          mcpRenderAll();
          const service = mcpCatalogOf(sid);
          if (check && check.status === 'connected') toast(`Аккаунт Telegram подключён · ${service?.name || sid}`);
          else if (check && check.status === 'needs_auth') toast('Вход выполнен, но аккаунт ещё не авторизован');
          else toast('Вход выполнен · проверь подключение');
        } else if (action === 'reset') {
          try {
            const tested = await mcpApi('/api/mcp/service/test', { method: 'POST', body: { id: sid } });
            if (tested.state) mcpApplyState(tested.state);
            if (tested.check) mcpChecks[sid] = tested.check;
          } catch (e) { /* статус обновится при следующей проверке */ }
          mcpTgSetBusy(box, false);
          mcpRenderAll();
          toast('Сессия Telegram сброшена');
        } else {
          mcpTgSetBusy(box, false);
          mcpTgResultBox(box, message, 'is-ok');
          codeInput?.focus({ preventScroll: true });
        }
      } catch (err) {
        mcpTgSetBusy(box, false);
        mcpTgResultBox(box, (err && err.message) || 'Не удалось выполнить действие', 'is-err');
        if (action === 'signin' && passInput && !passInput.value) passInput.focus({ preventScroll: true });
      }
    }

    function mcpAuthForm(service, serviceState, sid) {
      const fields = service.fields || [];
      const creds = serviceState.credentials || {};
      const saving = mcpSaving.has(sid);
      const result = mcpCheckMarkup(mcpChecks[sid]);
      if (!fields.length) {
        return `<div class="mcp-auth-empty">
          <span class="mcp-auth-empty-icon" aria-hidden="true">${mcpIcon('i-check')}</span>
          <div class="mcp-auth-empty-copy"><strong>Ключи не нужны</strong><span>Сервис работает сразу после включения — авторизация не требуется.</span></div>
          <button class="panel-btn primary mcp-auth-save" type="button" data-mcp-save="${esc(sid)}" ${saving ? 'disabled' : ''}>${saving ? 'Проверяем…' : 'Проверить подключение'}</button>
          <span class="mcp-auth-result ${result ? '' : 'is-empty'}" data-mcp-result="${esc(sid)}" aria-live="polite">${result}</span>
        </div>`;
      }
      const requiredCount = fields.filter((field) => field.required).length;
      return `<form class="mcp-auth" data-mcp-auth-form="${esc(sid)}" autocomplete="off" novalidate>
        <div class="mcp-auth-head">
          <span class="mcp-tools-label">Доступы · ${esc(service.auth || 'авторизация')}</span>
          <small>${requiredCount ? 'Обязательные поля отмечены *' : 'Все поля необязательны'}</small>
        </div>
        <div class="mcp-auth-fields">
          ${fields.map((field) => mcpAuthField(field, creds[field.key] || {}, sid)).join('')}
        </div>
        <div class="mcp-auth-actions">
          <button class="panel-btn primary mcp-auth-save" type="submit" data-mcp-save="${esc(sid)}" ${saving ? 'disabled' : ''}>${saving ? 'Проверяем…' : 'Сохранить и проверить'}</button>
          <span class="mcp-auth-result" data-mcp-result="${esc(sid)}" aria-live="polite">${result}</span>
        </div>
        ${mcpTelegramLogin(service, serviceState, sid)}
      </form>`;
    }

    function mcpServiceCard(sid, serviceState) {
      const stored = mcpCatalogOf(sid);
      const service = stored || {
        id: sid, name: sid, category: '', desc: '', auth: '', fields: [], tools: [],
      };
      const busy = mcpBusy.has(sid);
      const enabled = serviceState.enabled === true;
      const active = enabled && mcpState.enabled;
      const open = mcpExpanded.has(sid);
      const st = mcpStatusInfo(serviceState, busy);
      const liveTools = Array.isArray(serviceState.tools) && serviceState.tools.length
        ? serviceState.tools : (service.tools || []);
      const toolCount = liveTools.length || (service.tools || []).length;
      const missingText = mcpMissingText(sid, serviceState.missing);
      const badge = mcpIsPreinstalled(sid)
        ? '<span class="mcp-badge">предустановлен</span>'
        : '<span class="mcp-badge">из магазина</span>';
      return `<article class="mcp-service${active ? ' is-enabled' : ' is-off'}${open ? ' is-open' : ''}${busy ? ' is-busy' : ''}" data-mcp-service="${esc(sid)}">
        <div class="mcp-service-main">
          <span class="mcp-service-icon" aria-hidden="true"><svg class="icon brand-icon" aria-hidden="true"><use href="#${esc(mcpServiceIconId(sid, service))}"></use></svg></span>
          <div class="mcp-service-copy">
            <div class="mcp-service-title-row">
              <h3 class="mcp-service-name">${esc(service.name)}</h3>
              ${badge}
              <span class="mcp-badge ${st.cls}">${st.label}</span>
            </div>
            <p class="mcp-service-desc">${esc(service.desc)}</p>
            <p class="mcp-service-state ${st.cls}"><i aria-hidden="true"></i><span>${esc(st.detail)}</span></p>
            <div class="mcp-service-meta">
              ${service.category ? `<span>${esc(service.category)}</span>` : ''}
              <span>${mcpIcon('i-nodes')}<span>${toolCount} ${mcpPlural(toolCount, 'инструмент', 'инструмента', 'инструментов')}</span></span>
              <span>${mcpIcon('i-keyboard')}<span>${esc(service.auth || 'без ключа')}</span></span>
            </div>
          </div>
          <div class="mcp-service-actions">
            <label class="mcp-switch" title="${enabled ? 'Выключить сервис' : 'Включить сервис'}">
              <input type="checkbox" data-mcp-service-toggle="${esc(sid)}" aria-label="${esc(service.name)}: доступ Астры через MCP" ${enabled ? 'checked' : ''} ${mcpState.enabled && !busy ? '' : 'disabled'}>
              <span class="mcp-switch-track" aria-hidden="true"></span>
            </label>
            <button class="mcp-icon-btn mcp-expand" type="button" data-mcp-service-expand="${esc(sid)}" aria-expanded="${open}" aria-controls="mcpServiceDetails-${esc(sid)}" aria-label="Подробнее о сервисе ${esc(service.name)}" title="${open ? 'Свернуть' : 'Доступы и инструменты'}">${mcpIcon('i-chevron-down')}</button>
          </div>
        </div>
        <div class="mcp-service-details" id="mcpServiceDetails-${esc(sid)}" aria-hidden="${open ? 'false' : 'true'}"${open ? '' : ' inert'}>
          <div class="mcp-service-details-inner">
            <div class="mcp-service-details-body">
              <div class="mcp-conn-summary ${st.cls}">
                <i aria-hidden="true"></i>
                <div><strong>${st.label}</strong><span>${esc(st.detail)}</span>${missingText ? `<small>${esc(missingText)}</small>` : ''}</div>
              </div>
              <div class="mcp-tools">
                <span class="mcp-tools-label">Инструменты MCP${toolCount ? ` · ${toolCount}` : ''}</span>
                ${mcpToolRows(liveTools)}
              </div>
              ${mcpAuthForm(service, serviceState, sid)}
            </div>
          </div>
        </div>
      </article>`;
    }

    function mcpServiceMatches(service, query) {
      if (!query) return true;
      const tools = (service.tools || []).map((tool) => `${tool.name || ''} ${tool.title || ''} ${tool.description || ''}`).join(' ');
      return [service.name, service.category, service.desc, service.auth, ...(service.fields || []).map((f) => f.label), tools]
        .join(' ')
        .toLowerCase()
        .includes(query);
    }

    function mcpLoadingMarkup(text) {
      return `<div class="mcp-loading"><span class="mcp-spinner" aria-hidden="true"></span><span>${esc(text)}</span></div>`;
    }

    function mcpErrorMarkup(text) {
      return `<div class="mcp-load-error">
        <span>${esc(text)}</span>
        <button class="panel-btn" type="button" data-mcp-reload>Повторить</button>
      </div>`;
    }

    function mcpRenderServices() {
      if (!mcpServicesEl) return;
      if (!mcpLoaded) {
        mcpServicesEl.innerHTML = mcpLoadError
          ? mcpErrorMarkup(`Не удалось загрузить MCP: ${mcpLoadError}`)
          : mcpLoadingMarkup('Загружаем MCP-сервисы…');
        mcpServicesEl.classList.add('is-state');
        if (mcpServicesEmpty) mcpServicesEmpty.hidden = true;
        return;
      }
      mcpServicesEl.classList.remove('is-state');
      const query = mcpServiceQuery.trim().toLowerCase();
      const installedIds = Object.keys(mcpState.installed || {});
      const visible = installedIds.filter((sid) => {
        const item = mcpState.installed[sid];
        if (!item) return false;
        if (mcpServiceFilter === 'on' && item.enabled !== true) return false;
        return mcpServiceMatches(mcpCatalogOf(sid) || { name: sid }, query) || sid.toLowerCase().includes(query);
      });
      mcpServicesEl.innerHTML = visible.map((sid) => mcpServiceCard(sid, mcpState.installed[sid])).join('');
      const empty = visible.length === 0;
      if (mcpServicesEmpty) mcpServicesEmpty.hidden = !empty;
      if (empty && mcpServicesEmptyText) {
        if (!installedIds.length) {
          mcpServicesEmptyText.textContent = 'Установленных сервисов пока нет. Открой вкладку «Магазин» и скачай нужные.';
        } else if (mcpServiceFilter === 'on' && !query) {
          mcpServicesEmptyText.textContent = 'Нет включённых сервисов. Включи нужные в фильтре «Все» или скачай новые в «Магазине».';
        } else {
          mcpServicesEmptyText.textContent = 'Сервисы не найдены. Попробуй изменить запрос или сбросить фильтр.';
        }
      }
      if (mcpServicesReset) {
        mcpServicesReset.hidden = !(mcpServiceFilter !== 'all' || Boolean(query));
      }
    }

    function mcpRender() {
      const installedEntries = Object.entries(mcpState.installed || {});
      const installedCount = installedEntries.length;
      const enabledServices = installedEntries.filter(([, item]) => item && item.enabled === true);
      const activeBuiltins = MCP_BUILTINS.filter((server) => mcpBuiltins[server.id] !== false);
      const activeCustom = (mcpState.custom || []).filter((server) => server.enabled === true);
      const connectedServices = enabledServices.filter(([, item]) => item.status === 'connected');
      const totalServers = MCP_BUILTINS.length + installedCount + (mcpState.custom || []).length;
      const activeServers = mcpState.enabled
        ? activeBuiltins.length + enabledServices.length + activeCustom.length : 0;
      const activeTools = mcpState.enabled
        ? activeBuiltins.reduce((sum, server) => sum + server.tools.length, 0)
          + enabledServices.reduce((sum, [sid, item]) => {
            const count = (item.tools && item.tools.length) || ((mcpCatalogOf(sid)?.tools) || []).length;
            return sum + count;
          }, 0)
          + activeCustom.reduce((sum, server) => sum + ((server.tools && server.tools.length) || 0), 0)
        : 0;

      if (mcpMaster) {
        mcpMaster.checked = mcpState.enabled;
        mcpMaster.disabled = mcpMasterBusy;
      }
      const hero = document.getElementById('mcpHero');
      hero?.classList.toggle('is-paused', !mcpState.enabled);
      hero?.classList.toggle('is-loading', !mcpLoaded);
      const statusText = document.getElementById('mcpStatusText');
      if (statusText) statusText.textContent = mcpMasterBusy ? 'Переключаем…' : (mcpState.enabled ? 'MCP включён' : 'MCP выключен');

      const statServers = document.getElementById('mcpStatServers');
      if (statServers) statServers.textContent = String(activeServers);
      const statServersHint = document.getElementById('mcpStatServersHint');
      if (statServersHint) {
        statServersHint.textContent = !mcpLoaded
          ? 'загружаем…'
          : (mcpState.enabled ? `всего ${totalServers} ${mcpPlural(totalServers, 'сервер', 'сервера', 'серверов')}` : 'MCP выключен');
      }
      const statTools = document.getElementById('mcpStatTools');
      if (statTools) statTools.textContent = String(activeTools);
      const statServices = document.getElementById('mcpStatServices');
      if (statServices) statServices.textContent = String(mcpState.enabled ? enabledServices.length : 0);
      const statServicesHint = document.getElementById('mcpStatServicesHint');
      if (statServicesHint) {
        statServicesHint.textContent = !mcpLoaded
          ? 'загружаем…'
          : (mcpState.enabled
            ? `${connectedServices.length} на связи · ${installedCount} из ${mcpCatalogCount} установлено`
            : `установлено ${installedCount} из ${mcpCatalogCount}`);
      }
      const statCustom = document.getElementById('mcpStatCustom');
      if (statCustom) statCustom.textContent = String((mcpState.custom || []).length);
      const statCustomHint = document.getElementById('mcpStatCustomHint');
      if (statCustomHint) {
        const customCount = (mcpState.custom || []).length;
        statCustomHint.textContent = customCount
          ? (mcpState.enabled ? `${activeCustom.length} ${mcpPlural(activeCustom.length, 'включён', 'включено', 'включено')}` : 'MCP выключен')
          : 'можно добавить';
      }
      const serviceCount = document.getElementById('mcpServiceCount');
      if (serviceCount) {
        serviceCount.textContent = !mcpLoaded
          ? 'загрузка…'
          : (!mcpState.enabled
            ? 'MCP выключен'
            : `${enabledServices.length} из ${installedCount} ${mcpPlural(enabledServices.length, 'включён', 'включено', 'включено')}`);
      }
      const serverCount = document.getElementById('mcpServerCount');
      if (serverCount) {
        const localServers = MCP_BUILTINS.length + (mcpState.custom || []).length;
        serverCount.textContent = `${localServers} ${mcpPlural(localServers, 'сервер', 'сервера', 'серверов')}`;
      }
      const badge = document.getElementById('workshopMcpBadge');
      if (badge) {
        badge.textContent = String(activeServers);
        badge.title = mcpLoaded ? `Активных MCP-серверов: ${activeServers}` : 'Загрузка MCP';
      }
      if (mcpServersEl) {
        mcpServersEl.innerHTML = MCP_BUILTINS.map(mcpBuiltinCard).join('')
          + (mcpState.custom || []).map(mcpCustomCard).join('');
      }
      mcpRenderServices();
    }

    function mcpSyncTransport() {
      if (!mcpAddTransport) return;
      const cfg = MCP_TRANSPORTS[mcpAddTransport.value] || MCP_TRANSPORTS.stdio;
      if (mcpAddTargetLabel) mcpAddTargetLabel.textContent = cfg.targetLabel;
      if (mcpAddTarget) {
        mcpAddTarget.placeholder = cfg.placeholder;
        mcpAddTarget.removeAttribute('aria-invalid');
      }
      if (mcpFormHint) {
        mcpFormHint.textContent = cfg.hint;
        mcpFormHint.classList.remove('is-error');
      }
    }

    function mcpShowFormError(message) {
      if (mcpFormHint) {
        mcpFormHint.textContent = message;
        mcpFormHint.classList.add('is-error');
      }
    }

    function mcpRestoreFormHint() {
      if (!mcpFormHint || !mcpFormHint.classList.contains('is-error')) return;
      mcpSyncTransport();
    }

    async function mcpCopyText(text) {
      try {
        if (navigator.clipboard?.writeText) {
          await navigator.clipboard.writeText(text);
          toast('Скопировано');
          return;
        }
        throw new Error('clipboard unavailable');
      } catch (e) {
        try {
          const helper = document.createElement('textarea');
          helper.value = text;
          helper.setAttribute('readonly', '');
          helper.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0';
          document.body.appendChild(helper);
          helper.select();
          const ok = document.execCommand('copy');
          helper.remove();
          toast(ok ? 'Скопировано' : 'Не удалось скопировать');
        } catch (err) {
          toast('Не удалось скопировать');
        }
      }
    }

    function mcpToggleDetails(card, willOpen) {
      if (!card) return;
      card.classList.toggle('is-open', willOpen);
      const id = card.dataset.mcpService || card.dataset.mcpServer || card.dataset.storeId;
      if (id && (card.dataset.storeId || card.classList.contains('mcp-service'))) {
        if (willOpen) mcpExpanded.add(id);
        else mcpExpanded.delete(id);
      }
      const expand = card.querySelector('[data-mcp-service-expand], [data-mcp-expand]');
      const details = card.querySelector('.mcp-service-details, .mcp-server-details');
      if (expand) {
        expand.setAttribute('aria-expanded', String(willOpen));
        expand.title = willOpen ? 'Свернуть' : (card.classList.contains('mcp-service') ? 'Доступы и инструменты' : 'Показать инструменты');
      }
      if (details) {
        details.setAttribute('aria-hidden', String(!willOpen));
        details.toggleAttribute('inert', !willOpen);
      }
    }

    function mcpSetFormBusy(sid, busy) {
      const card = mcpServicesEl?.querySelector(`[data-mcp-service="${sid}"]`);
      if (!card) return;
      card.querySelectorAll('[data-mcp-save]').forEach((btn) => {
        if (busy) {
          btn.dataset.label = btn.textContent;
          btn.textContent = 'Проверяем…';
          btn.disabled = true;
        } else {
          if (btn.dataset.label) btn.textContent = btn.dataset.label;
          btn.disabled = false;
        }
      });
      card.querySelectorAll('.mcp-auth-input, .mcp-auth-forget').forEach((el) => { el.disabled = busy; });
    }

    function mcpShowInlineResult(sid, check) {
      const box = mcpServicesEl?.querySelector(`[data-mcp-result="${sid}"]`);
      if (box) box.innerHTML = mcpCheckMarkup(check);
    }

    function mcpShowInlineError(sid, message) {
      const box = mcpServicesEl?.querySelector(`[data-mcp-result="${sid}"]`);
      if (box) box.innerHTML = `<span class="mcp-auth-result is-err"><strong>Ошибка</strong> · ${esc(message)}</span>`;
    }

    function mcpSetServiceFilter(value) {
      mcpServiceFilter = value === 'on' ? 'on' : 'all';
      mcpServiceFilters?.querySelectorAll('[data-mcp-filter]').forEach((btn) => {
        const active = (btn.dataset.mcpFilter === 'on' ? 'on' : 'all') === mcpServiceFilter;
        btn.classList.toggle('is-active', active);
        btn.setAttribute('aria-pressed', String(active));
      });
    }

    function mcpOpenFromStore(sid) {
      if (!mcpIsInstalled(sid)) return;
      mcpExpanded.add(sid);
      mcpServiceQuery = '';
      if (mcpServiceSearch) mcpServiceSearch.value = '';
      if (mcpServiceSearchClear) mcpServiceSearchClear.hidden = true;
      mcpSetServiceFilter('all');
      mcpRenderServices();
      selectWorkshopTab('mcp');
      requestAnimationFrame(() => {
        const card = mcpServicesEl?.querySelector(`[data-mcp-service="${sid}"]`);
        if (!card) return;
        card.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        card.querySelector('[data-mcp-service-toggle]')?.focus({ preventScroll: true });
      });
    }

    /* ── магазин ───────────────────────────────────────────────── */
    function storeMatches(service, query) {
      if (!query) return true;
      const tools = (service.tools || []).map((tool) => `${tool.title || ''} ${tool.description || ''}`).join(' ');
      return [service.name, service.category, service.desc, service.auth, ...(service.fields || []).map((f) => f.label), tools]
        .join(' ')
        .toLowerCase()
        .includes(query);
    }

    function storeStateLine(sid) {
      const item = mcpInstalledState(sid);
      if (!item) return { cls: 'is-muted', text: 'Доступен для скачивания' };
      const st = mcpStatusInfo(item, storeBusy.has(sid));
      const detail = ['connected', 'needs_auth', 'error', 'busy'].includes(st.key) && st.detail ? ` · ${st.detail}` : '';
      return { cls: st.cls, text: `В MCP: ${st.label}${detail}` };
    }

    function storeCard(service) {
      const sid = service.id;
      const installed = mcpIsInstalled(sid);
      const preinstalled = installed && mcpIsPreinstalled(sid);
      const busy = storeBusy.get(sid) || '';
      const open = storeExpanded.has(sid);
      const tools = service.tools || [];
      const toolLabel = `${tools.length} ${mcpPlural(tools.length, 'инструмент', 'инструмента', 'инструментов')}`;
      const stateLine = storeStateLine(sid);
      const badge = preinstalled
        ? '<span class="mcp-badge mcp-badge-pre">предустановлен</span>'
        : (installed ? '<span class="mcp-badge mcp-badge-ok">скачано</span>' : '');
      const action = installed
        ? `<button class="store-action is-installed" type="button" data-store-open="${esc(sid)}" ${busy ? 'disabled' : ''}>${busy === 'uninstall' ? `${mcpBusyIcon}<span>Удаляем…</span>` : `${mcpIcon('i-mcp')}<span>В MCP</span>`}</button>`
        : `<button class="store-action" type="button" data-store-install="${esc(sid)}" ${busy ? 'disabled' : ''}>${busy === 'install' ? `${mcpBusyIcon}<span>Скачиваем…</span>` : `${mcpIcon('i-download')}<span>Скачать</span>`}</button>`;
      const removeBlock = installed && !preinstalled
        ? `<div class="store-details-actions">
            <button class="panel-btn danger mcp-remove-btn" type="button" data-store-remove="${esc(sid)}" ${busy ? 'disabled' : ''}>${busy === 'uninstall' ? 'Удаляем…' : 'Удалить сервис'}</button>
            <span>Сохранённые доступы тоже будут удалены.</span>
          </div>`
        : (preinstalled ? '<p class="mcp-details-note">Предустановленные сервисы (Gmail, Telegram Боты, Telegram Аккаунт и Discord) нельзя удалить из магазина.</p>' : '');
      return `<article class="mcp-service store-service${installed ? ' is-installed' : ''}${preinstalled ? ' is-preinstalled' : ''}${open ? ' is-open' : ''}${busy ? ' is-busy' : ''}" data-store-id="${esc(sid)}">
        <div class="mcp-service-main">
          <span class="mcp-service-icon" aria-hidden="true"><svg class="icon brand-icon" aria-hidden="true"><use href="#${esc(mcpServiceIconId(sid, service))}"></use></svg></span>
          <div class="mcp-service-copy">
            <div class="mcp-service-title-row">
              <h3 class="mcp-service-name">${esc(service.name)}</h3>
              ${badge}
            </div>
            <p class="mcp-service-desc">${esc(service.desc)}</p>
            <p class="mcp-service-state ${stateLine.cls}"><i aria-hidden="true"></i><span>${esc(stateLine.text)}</span></p>
            <div class="mcp-service-meta">
              ${service.category ? `<span>${esc(service.category)}</span>` : ''}
              <span>${mcpIcon('i-nodes')}<span>${toolLabel}</span></span>
              <span>${mcpIcon('i-keyboard')}<span>${esc(service.auth || 'без ключа')}</span></span>
            </div>
          </div>
          <div class="mcp-service-actions store-service-actions">
            ${action}
            <button class="mcp-icon-btn mcp-expand" type="button" data-store-expand="${esc(sid)}" aria-expanded="${open}" aria-controls="storeDetails-${esc(sid)}" aria-label="Подробнее о сервисе ${esc(service.name)}" title="${open ? 'Свернуть' : 'Что умеет сервис'}">${mcpIcon('i-chevron-down')}</button>
          </div>
        </div>
        <div class="mcp-service-details" id="storeDetails-${esc(sid)}" aria-hidden="${open ? 'false' : 'true'}"${open ? '' : ' inert'}>
          <div class="mcp-service-details-inner">
            <div class="mcp-service-details-body">
              <div class="mcp-tools">
                <span class="mcp-tools-label">Что сможет Астра · ${esc(service.auth || 'без ключа')}</span>
                ${mcpToolRows(tools)}
              </div>
              <p class="mcp-details-note">${installed
                ? 'Сервис установлен. Открой вкладку MCP, чтобы включить его и настроить доступы.'
                : 'Нажми «Скачать» — MCP-сервер установится и появится во вкладке MCP. Доступы настраиваются там же.'}</p>
              ${removeBlock}
            </div>
          </div>
        </div>
      </article>`;
    }

    function storeRenderServices() {
      if (!storeServicesEl) return;
      if (!mcpLoaded) {
        storeServicesEl.innerHTML = mcpLoadError
          ? mcpErrorMarkup(`Не удалось загрузить каталог: ${mcpLoadError}`)
          : mcpLoadingMarkup('Загружаем каталог магазина…');
        storeServicesEl.classList.add('is-state');
        if (storeEmpty) storeEmpty.hidden = true;
        return;
      }
      storeServicesEl.classList.remove('is-state');
      const query = storeQuery.trim().toLowerCase();
      const visible = mcpCatalog.filter((service) => {
        const installed = mcpIsInstalled(service.id);
        if (storeFilter === 'installed' && !installed) return false;
        if (storeFilter === 'available' && installed) return false;
        return storeMatches(service, query);
      });
      storeServicesEl.innerHTML = visible.map(storeCard).join('');
      const empty = visible.length === 0;
      if (storeEmpty) storeEmpty.hidden = !empty;
      if (empty && storeEmptyText) {
        storeEmptyText.textContent = !mcpCatalog.length
          ? 'Каталог магазина пуст.'
          : (storeFilter === 'installed' && !query
            ? 'Пока ничего не скачано. Выбери сервис в фильтре «Все» и нажми «Скачать».'
            : storeFilter === 'available' && !query
              ? 'Все сервисы из каталога уже установлены.'
              : 'Сервисы не найдены. Попробуй изменить запрос или сбросить фильтр.');
      }
      if (storeReset) storeReset.hidden = !(storeFilter !== 'all' || Boolean(query));
    }

    function storeSetFilter(value) {
      storeFilter = ['available', 'installed'].includes(value) ? value : 'all';
      storeFilters?.querySelectorAll('[data-store-filter]').forEach((btn) => {
        const active = (btn.dataset.storeFilter || 'all') === storeFilter;
        btn.classList.toggle('is-active', active);
        btn.setAttribute('aria-pressed', String(active));
      });
    }

    function storeRender() {
      const installedCount = Object.keys(mcpState.installed || {}).length;
      const total = mcpCatalog.length || mcpCatalogCount || 26;
      const toolsTotal = mcpCatalog.reduce((sum, service) => sum + ((service.tools || []).length), 0);
      const statTotal = document.getElementById('storeStatTotal');
      if (statTotal) statTotal.textContent = String(total);
      const statInstalled = document.getElementById('storeStatInstalled');
      if (statInstalled) statInstalled.textContent = String(installedCount);
      const statTools = document.getElementById('storeStatTools');
      if (statTools) statTools.textContent = String(toolsTotal);
      if (storeCount) {
        storeCount.textContent = mcpLoaded
          ? `Установлено ${installedCount} из ${total}`
          : 'загрузка…';
      }
      const storeBadge = document.getElementById('workshopStoreBadge');
      if (storeBadge) {
        storeBadge.textContent = `${installedCount}/${total}`;
        storeBadge.title = `Установлено сервисов: ${installedCount} из ${total}`;
      }
      storeRenderServices();
    }

    function mcpRenderAll() {
      mcpRender();
      storeRender();
    }

    /* ── события MCP ───────────────────────────────────────────── */
    mcpMaster?.addEventListener('change', async () => {
      if (mcpMasterBusy) return;
      const next = !!mcpMaster.checked;
      mcpMasterBusy = true;
      mcpMaster.disabled = true;
      const statusText = document.getElementById('mcpStatusText');
      if (statusText) statusText.textContent = 'Переключаем…';
      try {
        const data = await mcpApi('/api/mcp/master', { method: 'POST', body: { enabled: next } });
        mcpApplyState(data);
        Object.keys(mcpChecks).forEach((key) => delete mcpChecks[key]);
        toast(next ? 'MCP включён' : 'MCP выключен');
      } catch (err) {
        mcpMaster.checked = !next;
        toast(err.message || 'Не удалось переключить MCP');
      } finally {
        mcpMasterBusy = false;
        mcpMaster.disabled = false;
        mcpRenderAll();
      }
    });

    mcpAddTransport?.addEventListener('change', mcpSyncTransport);
    [mcpAddName, mcpAddTarget].forEach((input) => {
      input?.addEventListener('input', () => {
        input.removeAttribute('aria-invalid');
        mcpRestoreFormHint();
      });
    });

    mcpAddForm?.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (!mcpAddName || !mcpAddTransport || !mcpAddTarget || mcpAddBusy) return;
      const name = mcpAddName.value.replace(/\s+/g, ' ').trim();
      const transport = mcpTransportOf(mcpAddTransport.value) || 'stdio';
      const target = mcpAddTarget.value.trim();
      mcpAddName.removeAttribute('aria-invalid');
      mcpAddTarget.removeAttribute('aria-invalid');
      if ((mcpState.custom || []).length >= 24) {
        mcpShowFormError('Достигнут лимит: не больше 24 своих серверов.');
        return;
      }
      if (!name) {
        mcpAddName.setAttribute('aria-invalid', 'true');
        mcpShowFormError('Укажи название сервера.');
        mcpAddName.focus();
        return;
      }
      const lowerName = name.toLowerCase();
      const nameTaken = MCP_BUILTINS.some((server) => server.name.toLowerCase() === lowerName)
        || mcpCatalog.some((service) => String(service.name || '').toLowerCase() === lowerName)
        || (mcpState.custom || []).some((server) => String(server.name || '').toLowerCase() === lowerName);
      if (nameTaken) {
        mcpAddName.setAttribute('aria-invalid', 'true');
        mcpShowFormError('Сервер с таким названием уже есть.');
        mcpAddName.focus();
        return;
      }
      if (!target) {
        mcpAddTarget.setAttribute('aria-invalid', 'true');
        mcpShowFormError(`Укажи ${transport === 'stdio' ? 'команду запуска' : 'URL сервера'}.`);
        mcpAddTarget.focus();
        return;
      }
      if (transport !== 'stdio' && !/^https?:\/\/\S+$/i.test(target)) {
        mcpAddTarget.setAttribute('aria-invalid', 'true');
        mcpShowFormError('URL должен начинаться с http:// или https://');
        mcpAddTarget.focus();
        return;
      }
      mcpAddBusy = true;
      if (mcpAddSubmit) {
        mcpAddSubmit.disabled = true;
        const label = mcpAddSubmit.querySelector('span');
        if (label) label.textContent = 'Добавляем…';
      }
      try {
        const data = await mcpApi('/api/mcp/custom/add', { method: 'POST', body: { name, transport, target } });
        if (data.state) mcpApplyState(data.state);
        const server = data.server;
        if (server && server.id) mcpExpanded.add(server.id);
        mcpAddForm.reset();
        mcpSyncTransport();
        mcpRenderAll();
        toast(`Сервер «${name}» добавлен`);
        requestAnimationFrame(() => {
          const id = server && server.id;
          const card = id ? mcpServersEl?.querySelector(`[data-mcp-server="${id}"]`) : null;
          card?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
          if (id) mcpServersEl?.querySelector(`[data-mcp-toggle="${id}"]`)?.focus({ preventScroll: true });
        });
      } catch (err) {
        const message = err.message || 'Не удалось добавить сервер';
        if (/назван/i.test(message)) mcpAddName.setAttribute('aria-invalid', 'true');
        if (/URL|Команда|команда/i.test(message)) mcpAddTarget.setAttribute('aria-invalid', 'true');
        mcpShowFormError(message);
        toast(message);
      } finally {
        mcpAddBusy = false;
        if (mcpAddSubmit) {
          mcpAddSubmit.disabled = false;
          const label = mcpAddSubmit.querySelector('span');
          if (label) label.textContent = 'Добавить сервер';
        }
      }
    });

    mcpServersEl?.addEventListener('change', async (event) => {
      const toggle = event.target.closest('input[data-mcp-toggle]');
      if (!toggle) return;
      const id = toggle.dataset.mcpToggle;
      if (Object.prototype.hasOwnProperty.call(MCP_BUILTIN_BY_ID, id)) {
        mcpBuiltins[id] = toggle.checked;
        mcpSaveBuiltins();
        mcpRenderAll();
        toast(`${toggle.checked ? 'Мост включён' : 'Мост выключен'} · ${MCP_BUILTIN_BY_ID[id].name}`);
        mcpServersEl.querySelector(`input[data-mcp-toggle="${id}"]`)?.focus({ preventScroll: true });
        return;
      }
      const server = (mcpState.custom || []).find((entry) => entry.id === id);
      if (!server || mcpBusy.has(id)) {
        if (mcpBusy.has(id)) mcpRenderAll();
        return;
      }
      const next = !!toggle.checked;
      mcpBusy.add(id);
      mcpRenderAll();
      try {
        const data = await mcpApi('/api/mcp/custom/toggle', { method: 'POST', body: { id, enabled: next } });
        if (data.state) mcpApplyState(data.state);
        const updated = (mcpState.custom || []).find((entry) => entry.id === id) || data.server;
        mcpBusy.delete(id);
        mcpRenderAll();
        const label = updated ? `${next ? 'Сервер включён' : 'Сервер выключен'} · ${updated.name}` : 'Сервер обновлён';
        toast(label);
        if (updated && next && updated.status === 'error') toast(`Ошибка сервера «${updated.name}»: ${updated.detail || 'не удалось подключиться'}`);
        mcpServersEl.querySelector(`input[data-mcp-toggle="${id}"]`)?.focus({ preventScroll: true });
      } catch (err) {
        mcpBusy.delete(id);
        mcpRenderAll();
        toast(err.message || 'Не удалось переключить сервер');
        mcpServersEl.querySelector(`input[data-mcp-toggle="${id}"]`)?.focus({ preventScroll: true });
      }
    });

    mcpServicesEl?.addEventListener('change', async (event) => {
      const toggle = event.target.closest('input[data-mcp-service-toggle]');
      if (!toggle) return;
      const id = toggle.dataset.mcpServiceToggle;
      if (!mcpIsInstalled(id) || mcpBusy.has(id)) {
        if (mcpBusy.has(id)) mcpRenderServices();
        return;
      }
      const next = !!toggle.checked;
      mcpBusy.add(id);
      delete mcpChecks[id];
      mcpRenderAll();
      try {
        const data = await mcpApi('/api/mcp/service/toggle', { method: 'POST', body: { id, enabled: next } });
        if (data.state) mcpApplyState(data.state);
        else if (data.service) mcpState.installed[id] = data.service;
        mcpBusy.delete(id);
        mcpRenderAll();
        const item = mcpInstalledState(id);
        const service = mcpCatalogOf(id);
        const name = service?.name || id;
        if (!next) toast(`Сервис выключен · ${name}`);
        else if (item && item.status === 'connected') toast(`Сервис подключён · ${name}`);
        else if (item && item.status === 'needs_auth') toast(`Сервис включён · нужна авторизация: ${name}`);
        else toast(`Сервис включён, но не подключился · ${name}`);
        requestAnimationFrame(() => {
          mcpServicesEl?.querySelector(`input[data-mcp-service-toggle="${id}"]`)?.focus({ preventScroll: true });
        });
      } catch (err) {
        mcpBusy.delete(id);
        mcpRenderAll();
        toast(err.message || 'Не удалось переключить сервис');
        requestAnimationFrame(() => {
          mcpServicesEl?.querySelector(`input[data-mcp-service-toggle="${id}"]`)?.focus({ preventScroll: true });
        });
      }
    });

    mcpServicesEl?.addEventListener('submit', async (event) => {
      const form = event.target.closest('form[data-mcp-auth-form]');
      if (!form) return;
      event.preventDefault();
      const sid = form.dataset.mcpAuthForm;
      if (!sid || mcpSaving.has(sid)) return;
      const card = form.closest('[data-mcp-service]');
      if (!card) return;
      const fields = Array.from(form.querySelectorAll('[data-mcp-field]'));
      const values = {};
      const clear = [];
      fields.forEach((input) => {
        const key = input.dataset.mcpField;
        const text = String(input.value || '').trim();
        const fieldDef = (mcpCatalogOf(sid)?.fields || []).find((f) => f.key === key);
        if (text) values[key] = text;
        else if (fieldDef && !fieldDef.secret && mcpInstalledState(sid)?.credentials?.[key]?.saved) clear.push(key);
      });
      mcpSaving.add(sid);
      delete mcpChecks[sid];
      mcpSetFormBusy(sid, true);
      try {
        const data = await mcpApi('/api/mcp/service/credentials', {
          method: 'POST', body: { id: sid, values, clear },
        });
        if (data.state) mcpApplyState(data.state);
        else if (data.service && mcpInstalledState(sid)) mcpState.installed[sid] = data.service;
        mcpSaving.delete(sid);
        if (data.check) mcpChecks[sid] = data.check;
        mcpRenderAll();
        const check = data.check || {};
        if (check.status === 'connected') toast('Доступы сохранены · подключение работает');
        else if (check.status === 'needs_auth') toast('Доступы сохранены · нужна авторизация');
        else if (check.status === 'error') toast('Доступы сохранены · не удалось подключиться');
        else toast('Доступы сохранены');
      } catch (err) {
        mcpSaving.delete(sid);
        mcpSetFormBusy(sid, false);
        mcpShowInlineError(sid, err.message || 'Не удалось сохранить доступы');
        toast(err.message || 'Не удалось сохранить доступы');
      }
    });

    mcpServicesEl?.addEventListener('keydown', (event) => {
      if (event.key !== 'Enter') return;
      const input = event.target.closest('[data-mcp-tg-code], [data-mcp-tg-password]');
      if (!input) return;
      event.preventDefault();
      const box = input.closest('[data-mcp-tg-login]');
      box?.querySelector('[data-mcp-tg-action="signin"]')?.click();
    });

    mcpServicesEl?.addEventListener('click', async (event) => {
      const expand = event.target.closest('[data-mcp-service-expand]');
      if (expand) {
        const id = expand.dataset.mcpServiceExpand;
        const card = expand.closest('.mcp-service');
        if (!card || !id) return;
        const willOpen = !mcpExpanded.has(id);
        mcpToggleDetails(card, willOpen);
        return;
      }
      const tgAction = event.target.closest('[data-mcp-tg-action]');
      if (tgAction) {
        await mcpTelegramLoginAction(tgAction);
        return;
      }
      const forget = event.target.closest('[data-mcp-forget]');
      if (forget) {
        const form = forget.closest('form[data-mcp-auth-form]');
        const sid = form?.dataset.mcpAuthForm;
        const key = forget.dataset.mcpForget;
        if (!sid || !key || mcpSaving.has(sid)) return;
        mcpSaving.add(sid);
        delete mcpChecks[sid];
        mcpSetFormBusy(sid, true);
        try {
          const data = await mcpApi('/api/mcp/service/credentials', {
            method: 'POST', body: { id: sid, values: {}, clear: [key] },
          });
          if (data.state) mcpApplyState(data.state);
          else if (data.service && mcpInstalledState(sid)) mcpState.installed[sid] = data.service;
          mcpSaving.delete(sid);
          if (data.check) mcpChecks[sid] = data.check;
          mcpRenderAll();
          toast('Сохранённое значение удалено');
        } catch (err) {
          mcpSaving.delete(sid);
          mcpSetFormBusy(sid, false);
          mcpShowInlineError(sid, err.message || 'Не удалось удалить значение');
          toast(err.message || 'Не удалось удалить значение');
        }
        return;
      }
      const save = event.target.closest('[data-mcp-save]');
      if (save && !save.closest('form[data-mcp-auth-form]')) {
        const sid = save.dataset.mcpSave;
        if (!sid || mcpSaving.has(sid)) return;
        mcpSaving.add(sid);
        delete mcpChecks[sid];
        mcpSetFormBusy(sid, true);
        try {
          const data = await mcpApi('/api/mcp/service/credentials', {
            method: 'POST', body: { id: sid, values: {}, clear: [] },
          });
          if (data.state) mcpApplyState(data.state);
          else if (data.service && mcpInstalledState(sid)) mcpState.installed[sid] = data.service;
          mcpSaving.delete(sid);
          if (data.check) mcpChecks[sid] = data.check;
          mcpRenderAll();
          const check = data.check || {};
          if (check.status === 'connected') toast('Подключение работает');
          else if (check.status === 'needs_auth') toast('Нужна авторизация');
          else if (check.status === 'error') toast('Не удалось подключиться');
          else toast('Проверка завершена');
        } catch (err) {
          mcpSaving.delete(sid);
          mcpSetFormBusy(sid, false);
          mcpShowInlineError(sid, err.message || 'Не удалось проверить подключение');
          toast(err.message || 'Не удалось проверить подключение');
        }
        return;
      }
    });

    mcpServersEl?.addEventListener('click', async (event) => {
      const expand = event.target.closest('[data-mcp-expand]');
      if (expand) {
        const id = expand.dataset.mcpExpand;
        const card = expand.closest('.mcp-server');
        if (!card || !id) return;
        const willOpen = !mcpExpanded.has(id);
        if (card.classList.contains('mcp-server-custom')) {
          if (willOpen) mcpExpanded.add(id);
          else mcpExpanded.delete(id);
        }
        card.classList.toggle('is-open', willOpen);
        expand.setAttribute('aria-expanded', String(willOpen));
        expand.title = willOpen ? 'Свернуть' : (card.classList.contains('mcp-server-custom') ? 'Показать инструменты и параметры' : 'Показать инструменты');
        const details = card.querySelector('.mcp-server-details');
        if (details) {
          details.setAttribute('aria-hidden', String(!willOpen));
          details.toggleAttribute('inert', !willOpen);
        }
        return;
      }
      const copy = event.target.closest('[data-mcp-copy]');
      if (copy) {
        mcpCopyText(copy.dataset.mcpCopy || '');
        return;
      }
      const remove = event.target.closest('[data-mcp-delete]');
      if (remove) {
        const id = remove.dataset.mcpDelete;
        if (!id || mcpBusy.has(id)) return;
        const server = (mcpState.custom || []).find((entry) => entry.id === id);
        if (!server) return;
        mcpBusy.add(id);
        mcpRenderAll();
        try {
          const data = await mcpApi('/api/mcp/custom/delete', { method: 'POST', body: { id } });
          if (data.state) mcpApplyState(data.state);
          mcpBusy.delete(id);
          mcpExpanded.delete(id);
          mcpRenderAll();
          toast(`Сервер «${server.name}» удалён`);
          mcpAddName?.focus({ preventScroll: true });
        } catch (err) {
          mcpBusy.delete(id);
          mcpRenderAll();
          toast(err.message || 'Не удалось удалить сервер');
        }
      }
    });

    mcpServiceSearch?.addEventListener('input', () => {
      mcpServiceQuery = mcpServiceSearch.value || '';
      if (mcpServiceSearchClear) mcpServiceSearchClear.hidden = !mcpServiceQuery;
      mcpRenderServices();
    });

    mcpServiceSearchClear?.addEventListener('click', () => {
      if (!mcpServiceSearch) return;
      mcpServiceSearch.value = '';
      mcpServiceQuery = '';
      if (mcpServiceSearchClear) mcpServiceSearchClear.hidden = true;
      mcpRenderServices();
      mcpServiceSearch.focus({ preventScroll: true });
    });

    mcpServiceFilters?.addEventListener('click', (event) => {
      const btn = event.target.closest('[data-mcp-filter]');
      if (!btn) return;
      const next = btn.dataset.mcpFilter === 'on' ? 'on' : 'all';
      if (next === mcpServiceFilter) return;
      mcpSetServiceFilter(next);
      mcpRenderServices();
    });

    mcpServicesReset?.addEventListener('click', () => {
      mcpSetServiceFilter('all');
      mcpServiceQuery = '';
      if (mcpServiceSearch) mcpServiceSearch.value = '';
      if (mcpServiceSearchClear) mcpServiceSearchClear.hidden = true;
      mcpRenderServices();
      mcpServiceSearch?.focus({ preventScroll: true });
    });

    /* ── события магазина ─────────────────────────────────────── */
    storeSearch?.addEventListener('input', () => {
      storeQuery = storeSearch.value || '';
      if (storeSearchClear) storeSearchClear.hidden = !storeQuery;
      storeRenderServices();
    });

    storeSearchClear?.addEventListener('click', () => {
      if (!storeSearch) return;
      storeSearch.value = '';
      storeQuery = '';
      if (storeSearchClear) storeSearchClear.hidden = true;
      storeRenderServices();
      storeSearch.focus({ preventScroll: true });
    });

    storeFilters?.addEventListener('click', (event) => {
      const btn = event.target.closest('[data-store-filter]');
      if (!btn) return;
      const next = btn.dataset.storeFilter || 'all';
      if (next === storeFilter) return;
      storeSetFilter(next);
      storeRenderServices();
    });

    storeReset?.addEventListener('click', () => {
      storeSetFilter('all');
      storeQuery = '';
      if (storeSearch) storeSearch.value = '';
      if (storeSearchClear) storeSearchClear.hidden = true;
      storeRenderServices();
      storeSearch?.focus({ preventScroll: true });
    });

    async function storeInstall(sid) {
      if (mcpIsInstalled(sid) || storeBusy.has(sid)) return;
      const service = mcpCatalogOf(sid);
      const name = service?.name || sid;
      storeBusy.set(sid, 'install');
      storeRender();
      try {
        const data = await mcpApi('/api/mcp/store/install', { method: 'POST', body: { id: sid } });
        if (data.state) mcpApplyState(data.state);
        storeBusy.delete(sid);
        delete mcpChecks[sid];
        mcpRenderAll();
        toast(data.already ? `Сервис «${name}» уже установлен` : `Сервис «${name}» скачан · доступен во вкладке MCP`);
        const box = document.getElementById('storeServices');
        box?.querySelector(`[data-store-open="${sid}"]`)?.focus({ preventScroll: true });
      } catch (err) {
        storeBusy.delete(sid);
        storeRender();
        toast(err.message || `Не удалось скачать «${name}»`);
      }
    }

    async function storeUninstall(sid) {
      if (!mcpIsInstalled(sid) || storeBusy.has(sid)) return;
      const service = mcpCatalogOf(sid);
      const name = service?.name || sid;
      if (mcpIsPreinstalled(sid)) return;
      let approved = true;
      try {
        approved = window.confirm(`Удалить сервис «${name}»? Сохранённые доступы также будут удалены.`);
      } catch (e) { approved = true; }
      if (!approved) return;
      storeBusy.set(sid, 'uninstall');
      storeRender();
      try {
        const data = await mcpApi('/api/mcp/store/uninstall', { method: 'POST', body: { id: sid } });
        if (data.state) mcpApplyState(data.state);
        storeBusy.delete(sid);
        mcpExpanded.delete(sid);
        delete mcpChecks[sid];
        mcpRenderAll();
        toast(`Сервис «${name}» удалён`);
      } catch (err) {
        storeBusy.delete(sid);
        storeRender();
        toast(err.message || `Не удалось удалить «${name}»`);
      }
    }

    storeServicesEl?.addEventListener('click', (event) => {
      const expand = event.target.closest('[data-store-expand]');
      if (expand) {
        const sid = expand.dataset.storeExpand;
        const card = expand.closest('.store-service');
        if (!sid || !card) return;
        const willOpen = !storeExpanded.has(sid);
        if (willOpen) storeExpanded.add(sid);
        else storeExpanded.delete(sid);
        card.classList.toggle('is-open', willOpen);
        expand.setAttribute('aria-expanded', String(willOpen));
        expand.title = willOpen ? 'Свернуть' : 'Что умеет сервис';
        const details = card.querySelector('.mcp-service-details');
        if (details) {
          details.setAttribute('aria-hidden', String(!willOpen));
          details.toggleAttribute('inert', !willOpen);
        }
        return;
      }
      const open = event.target.closest('[data-store-open]');
      if (open) {
        mcpOpenFromStore(open.dataset.storeOpen);
        return;
      }
      const install = event.target.closest('[data-store-install]');
      if (install) {
        storeInstall(install.dataset.storeInstall);
        return;
      }
      const remove = event.target.closest('[data-store-remove]');
      if (remove) {
        storeUninstall(remove.dataset.storeRemove);
      }
    });

    mcpView.addEventListener('click', (event) => {
      const retry = event.target.closest('[data-mcp-reload]');
      if (retry) mcpLoadAll();
    });

    storeSetFilter('all');
    mcpSyncTransport();
    mcpLoadAll();
  }

  const workshopTabs = $$('.workshop-outline [data-workshop-tab]');
  const workshopPanes = $$('.workshop-pane[data-workshop-pane]');
  function selectWorkshopTab(tab, options = {}) {
    if (!workshopTabs.length) return;
    const safeTab = workshopTabs.some((btn) => btn.dataset.workshopTab === tab)
      ? tab : workshopTabs[0].dataset.workshopTab;
    workshopTabs.forEach((btn) => {
      const active = btn.dataset.workshopTab === safeTab;
      btn.setAttribute('aria-selected', String(active));
      btn.tabIndex = active ? 0 : -1;
      btn.closest('.settings-outline-group')?.classList.toggle('is-current', active);
    });
    workshopPanes.forEach((pane) => {
      pane.hidden = pane.dataset.workshopPane !== safeTab;
    });
    if (options.focus) {
      workshopTabs.find((btn) => btn.dataset.workshopTab === safeTab)?.focus({ preventScroll: true });
    }
  }
  workshopTabs.forEach((btn, index) => {
    btn.addEventListener('click', () => selectWorkshopTab(btn.dataset.workshopTab));
    btn.addEventListener('keydown', (event) => {
      if (!['ArrowDown', 'ArrowRight', 'ArrowUp', 'ArrowLeft', 'Home', 'End'].includes(event.key)) return;
      event.preventDefault();
      let next = index;
      if (event.key === 'ArrowDown' || event.key === 'ArrowRight') next = (index + 1) % workshopTabs.length;
      else if (event.key === 'ArrowUp' || event.key === 'ArrowLeft') next = (index - 1 + workshopTabs.length) % workshopTabs.length;
      else if (event.key === 'Home') next = 0;
      else if (event.key === 'End') next = workshopTabs.length - 1;
      selectWorkshopTab(workshopTabs[next].dataset.workshopTab, { focus: true });
    });
  });
  selectWorkshopTab('mcp');

  document.getElementById('schemeList')?.addEventListener('click', (event) => {
    const card = event.target.closest('[data-color-scheme]');
    if (!card) return;
    const scheme = normalizeColorScheme(card.dataset.colorScheme);
    const changed = scheme !== getColorScheme();
    applyColorScheme(scheme, true);
    toast(changed ? `Основа: ${colorSchemeLabel(scheme).toLowerCase()}` : 'Эта основа уже выбрана');
  });
  document.getElementById('paletteList')?.addEventListener('click', (event) => {
    const card = event.target.closest('[data-color-theme]');
    if (!card) return;
    const theme = normalizeColorTheme(card.dataset.colorTheme);
    const changed = theme !== getColorTheme();
    applyColorTheme(theme, true);
    toast(changed ? `Тема: ${colorThemeLabel(theme).toLowerCase()}` : 'Эта цветовая тема уже выбрана');
  });
  document.getElementById('backgroundList')?.addEventListener('click', (event) => {
    const card = event.target.closest('[data-background]');
    if (!card) return;
    const background = normalizeBackground(card.dataset.background);
    const changed = background !== getBackground();
    applyBackground(background, true);
    toast(changed ? `Фон: ${backgroundLabel(background).toLowerCase()}` : 'Этот фон уже выбран');
  });
  document.getElementById('appearanceList')?.addEventListener('click', (event) => {
    const card = event.target.closest('[data-appearance]');
    if (!card) return;
    const mode = normalizeAppearance(card.dataset.appearance);
    const changed = mode !== getAppearance();
    applyAppearance(mode, true);
    toast(changed ? `Вид: ${appearanceLabel(mode)}` : 'Этот вид уже выбран');
  });
  document.getElementById('timerAppearanceList')?.addEventListener('click', (event) => {
    const card = event.target.closest('[data-timer-appearance]');
    if (!card) return;
    const mode = normalizeAppearance(card.dataset.timerAppearance);
    const changed = mode !== getTimerAppearance();
    applyTimerAppearance(mode, true);
    toast(changed ? `Таймер: ${timerAppearanceLabel(mode).toLowerCase()}` : 'Этот вид таймера уже выбран');
  });
  document.getElementById('topbarStyleList')?.addEventListener('click', (event) => {
    const card = event.target.closest('[data-topbar-style]');
    if (!card) return;
    const style = normalizeTopbarStyle(card.dataset.topbarStyle);
    const changed = style !== getTopbarStyle();
    applyTopbarStyle(style, true);
    toast(changed ? `Верхняя панель: ${topbarStyleLabel(style).toLowerCase()}` : 'Этот вид панели уже выбран');
  });

  /* плавный ползунок для табов (несколько независимых групп на странице) */
  const setupThumb = (boxSel, itemSel, thumbClass, vertical, measure) => {
    const boxes = $$(boxSel);
    if (!boxes.length) return () => {};
    const places = boxes.map((box) => {
      const thumb = document.createElement('span');
      thumb.className = thumbClass;
      box.prepend(thumb);
      let placed = false;
      const place = () => {
        const act = box.querySelector(`${itemSel}.active`);
        if (!act) return;
        const size = vertical ? act.offsetHeight : act.offsetWidth;
        if (!size) return;
        if (!placed) {
          placed = true;
          thumb.style.transition = 'none';
        }
        if (vertical) {
          thumb.style.top = `${act.offsetTop}px`;
          thumb.style.height = `${act.offsetHeight}px`;
        } else {
          const boxMetrics = measure
            ? measure(act, act.offsetLeft, act.offsetWidth)
            : { left: act.offsetLeft, width: act.offsetWidth };
          thumb.style.left = `${boxMetrics.left}px`;
          thumb.style.width = `${boxMetrics.width}px`;
        }
        if (thumb.style.transition === 'none') {
          void thumb.offsetWidth;
          requestAnimationFrame(() => { thumb.style.transition = ''; });
        }
      };
      place();
      return place;
    });
    return () => places.forEach((place) => place());
  };
  const placeSegThumb = setupThumb('.seg-tabs', '.seg-tab', 'seg-thumb', false);
  const placeSubThumb = setupThumb('.subview-nav', '.subview-tab', 'subview-thumb', true);
  const placeNavThumb = setupThumb('.nav', '.nav-item', 'nav-underline', false, (act, left, width) => {
    const bar = Math.min(48, Math.max(16, width * 0.66));
    return { left: left + (width - bar) / 2, width: bar };
  });
  window.addEventListener('resize', () => { placeSegThumb(); placeSubThumb(); placeNavThumb(); });

  const activateTabs = (scope, tabsSel, panesSel, key, paneKey, classes, val, opts = {}) => {
    const tabs = $$(tabsSel, scope);
    const panes = $$(panesSel, scope);
    const tab = tabs.find((t) => t.dataset[key] === val);
    if (!tab) return false;
    const idx = tabs.indexOf(tab);
    const oldIdx = tabs.findIndex((t) => t.classList.contains('active'));
    tabs.forEach((t) => {
      const on = t === tab;
      t.classList.toggle('active', on);
      t.setAttribute('aria-selected', String(on));
    });
    panes.forEach((p) => {
      const show = p.dataset[paneKey] === val;
      p.hidden = !show;
      p.classList.remove(...classes);
      if (show && idx !== oldIdx && opts.animate !== false) {
        void p.offsetWidth;
        p.classList.add(classes[idx > oldIdx ? 0 : 1]);
      }
    });
    return true;
  };
  const wireTabs = ({ scopeSel, tabsSel, panesSel, key, paneKey, classes, place, onSelect }) => {
    const scopes = scopeSel ? $$(scopeSel) : [document];
    scopes.forEach((scope) => {
      const tabs = $$(tabsSel, scope);
      tabs.forEach((tab) => {
        tab.addEventListener('click', () => {
          const val = tab.dataset[key];
          activateTabs(scope, tabsSel, panesSel, key, paneKey, classes, val);
          if (place) place();
          if (onSelect) onSelect(val, { tab, scope });
        });
      });
    });
  };
  const selectViewTab = (view, tab, opts = {}) => {
    const cfg = SUB_ROUTE_CONFIG[view];
    if (!cfg) return false;
    if (view === 'settings') {
      return showSettingsGroup(tab, { behavior: opts.animate === false ? 'auto' : 'smooth' });
    }
    const panel = document.querySelector(`[data-panel="${view}"]`);
    if (!panel) return false;
    const scope = view === 'ai' ? panel : (panel.querySelector('.subview-layout') || panel);
    const safeTab = cfg.tabs[tab] ? tab : cfg.defaultTab;
    const ok = activateTabs(
      scope, cfg.tabsSel, cfg.panesSel, cfg.tabKey, cfg.paneKey, cfg.classes, safeTab,
      { animate: opts.animate !== false },
    );
    if (ok && typeof window.__syncThumbs === 'function') {
      window.__syncThumbs();
      requestAnimationFrame(() => window.__syncThumbs());
    }
    return ok;
  };
  wireTabs({
    tabsSel: '.seg-tab', panesSel: '.seg-body', key: 'seg', paneKey: 'segBody',
    classes: ['seg-in-right', 'seg-in-left'], place: placeSegThumb,
    onSelect: (val) => syncTabRoute('ai', val),
  });
  wireTabs({
    scopeSel: '.subview-layout',
    tabsSel: '.subview-tab', panesSel: '.subview-pane', key: 'sub', paneKey: 'subPane',
    classes: ['sub-in-down', 'sub-in-up'], place: placeSubThumb,
    onSelect: (val, { scope }) => {
      const view = scope.closest('[data-panel]')?.dataset.panel;
      if (view && SUB_ROUTE_CONFIG[view]) syncTabRoute(view, val);
    },
  });
  window.__syncThumbs = () => { placeSegThumb(); placeSubThumb(); placeNavThumb(); };

  /* Локальные провайдеры: доступность и установленные модели */
  const LOCAL_LLM_PROVIDERS = new Set(['ollama_local', 'lmstudio']);
  const AI_MODELS_KEY = 'astra_llm_models_v1';
  let localLlmStatus = null;
  let aiKeyBaseline = '';
  let activeAiProvider = '';
  let savedAiModels = {};
  try {
    const raw = JSON.parse(localStorage.getItem(AI_MODELS_KEY) || '{}');
    if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
      for (const [provider, model] of Object.entries(raw)) {
        if (typeof model === 'string' && model.trim()) {
          savedAiModels[provider] = model.trim();
        }
      }
    }
  } catch (e) { savedAiModels = {}; }

  const persistAiModels = () => {
    try { localStorage.setItem(AI_MODELS_KEY, JSON.stringify(savedAiModels)); }
    catch (e) { /* localStorage может быть недоступен */ }
  };

  const rememberAiModel = (provider, model) => {
    if (!provider) return;
    const value = String(model || '').trim();
    if (value) savedAiModels[provider] = value;
    else delete savedAiModels[provider];
    persistAiModels();
  };

  const savedAiModel = (provider) => savedAiModels[provider] || '';

  const syncAiKeySave = () => {
    const input = document.getElementById('aiKey');
    const actions = document.getElementById('aiKeyActions');
    const local = LOCAL_LLM_PROVIDERS.has(pval('aiProvider'));
    if (actions) {
      actions.hidden = local || !input || input.value === aiKeyBaseline;
    }
  };

  const localProviderInfo = (provider) => {
    const list = localLlmStatus && localLlmStatus.providers;
    return (list && list[provider]) || null;
  };

  const providerModels = (provider) => {
    const info = localProviderInfo(provider);
    return info && Array.isArray(info.models) ? info.models : [];
  };

  const syncAiKeyField = (provider) => {
    const local = LOCAL_LLM_PROVIDERS.has(provider);
    const field = document.getElementById('aiKeyField');
    const input = document.getElementById('aiKey');
    const check = document.getElementById('aiKeyCheck');
    if (field) field.hidden = local;
    if (check) check.hidden = local;
    if (input) {
      input.disabled = local;
      if (local) input.value = '';
    }
    if (local) aiKeyBaseline = '';
    syncAiKeySave();
  };

  const applyLocalLlmStatus = (status) => {
    if (!status || status.ok === false) return;
    localLlmStatus = status;
    const select = document.getElementById('aiProvider');
    if (select) {
      for (const opt of select.options) {
        const info = status.providers && status.providers[opt.value];
        if (!info) continue;
        opt.dataset.note = info.note || '';
        const base = opt.dataset.label || opt.textContent;
        opt.dataset.label = base;
        opt.textContent = info.note ? `${base} ${info.note}` : base;
      }
      if (customSelectByElement.has(select)) syncCustomSelect(select);
    }
    const list = document.getElementById('aiModelList');
    if (list) {
      list.innerHTML = '';
      const seen = new Set();
      for (const provider of LOCAL_LLM_PROVIDERS) {
        for (const model of providerModels(provider)) {
          if (seen.has(model)) continue;
          seen.add(model);
          const opt = document.createElement('option');
          opt.value = model;
          list.appendChild(opt);
        }
      }
    }
  };

  const refreshLocalLlm = async () => {
    const status = await pultApi('/local-llms');
    applyLocalLlmStatus(status);
  };

  const loadAiTab = async () => {
    const prof = await pultApi('/settings');
    if (!prof || prof.ok === false) {
      const msg = isPultDown(prof) ? 'запускаю пульт…' : ((prof && prof.error) || 'нет связи');
      const counts = document.getElementById('memCounts');
      const list = document.getElementById('memList');
      const diag = document.getElementById('diagList');
      if (counts) counts.textContent = '…';
      if (list) list.innerHTML = `<li class="mem-empty">${esc(msg)}</li>`;
      if (diag) diag.innerHTML = `<div class="mem-empty">${esc(msg)}</div>`;
      if (isPultDown(prof)) setTimeout(loadAiTab, 7000);
      return;
    }
    // Карточка «Ассистент» живёт здесь же: статус процесса и лог
    const [status, live, log] = await Promise.all([
      pultApi('/assistant-status'), pultApi('/live'), pultApi('/assistant-log'),
    ]);
    renderVoiceStatus(status, live);
    renderLog(log);
    const set = (id, v) => {
      const el = document.getElementById(id);
      if (el) {
        el.value = v;
        if (customSelectByElement.has(el)) syncCustomSelect(el);
      }
    };
    const chk = (id, v) => {
      const el = document.getElementById(id);
      if (el) el.checked = !!v;
    };
    const provider = prof.llm_provider || 'ollama';
    activeAiProvider = provider;
    if (prof.llm_model) rememberAiModel(provider, prof.llm_model);
    set('aiProvider', provider);
    set('aiModel', String(prof.llm_model || savedAiModel(provider) || ''));
    set('aiHistory', prof.history ?? 10);
    chk('aiMemory', prof.memory);
    chk('aiTools', prof.tools);
    syncAiKeyField(provider);
    const key = LOCAL_LLM_PROVIDERS.has(provider)
      ? null
      : await pultApi('/llm-key?provider=' + encodeURIComponent(provider));
    const kf = document.getElementById('aiKey');
    const keyDirty = !!kf && kf.value !== aiKeyBaseline;
    if (!keyDirty && kf && key && key.ok !== false) kf.value = key.key || '';
    if (!keyDirty) aiKeyBaseline = kf ? kf.value : '';
    syncAiKeySave();
    refreshLocalLlm();
    renderDiag(await pultApi('/diagnostics'));
    refreshMemory();
    placeSegThumb();
  };

  /* ── Голос ── */
  const renderVoiceStatus = (status, live) => {
    const el = document.getElementById('vStatus');
    const sub = document.getElementById('vSub');
    if (el) {
      if (!status || status.ok === false) el.textContent = 'нет связи';
      else if (status.running) el.textContent = `pid ${status.pid}`;
      else el.textContent = 'не запущен';
    }
    if (sub) {
      const mode = live && live.ok !== false ? (live.mode || 'offline') : 'offline';
      sub.textContent = 'режим: ' + (MODE_RU[mode] || mode);
    }
  };

  const renderLog = (log) => {
    const pre = document.getElementById('vLog');
    if (!pre) return;
    if (!log || log.ok === false || !log.lines || !log.lines.length) {
      pre.textContent = 'лог пуст';
      return;
    }
    pre.textContent = log.lines.slice(-16).join('\n');
    pre.scrollTop = pre.scrollHeight;
  };

  const wakeWords = () => {
    const inp = document.getElementById('vWake');
    if (!inp) return [];
    return inp.value.split(',').map((w) => w.trim()).filter(Boolean);
  };

  const setWakeWords = (words, save = false) => {
    const uniq = [];
    const seen = new Set();
    for (const w of words) {
      const key = w.toLowerCase();
      if (!seen.has(key)) { seen.add(key); uniq.push(w); }
    }
    const inp = document.getElementById('vWake');
    if (inp) inp.value = uniq.join(', ');
    renderWakeChips();
    if (save) saveVoiceSettings();
  };

  const renderWakeChips = () => {
    const box = document.getElementById('vWakeChips');
    if (!box) return;
    const words = wakeWords();
    box.innerHTML = words.length
      ? words.map((w) => (
        `<span class="wake-chip">${esc(w)}`
        + `<button class="wake-chip-x" type="button" data-wake="${esc(w)}" `
        + `aria-label="Удалить ${esc(w)}" title="Удалить">×</button></span>`
      )).join('')
      : '<span class="wake-chip wake-chip-empty">пусто — ассистент реагирует на любую речь</span>';
  };

  const addWakeWord = () => {
    const inp = document.getElementById('vWakeAdd');
    const raw = (inp && inp.value || '').trim();
    if (!raw) return;
    const before = wakeWords();
    const known = new Set(before.map((w) => w.toLowerCase()));
    const parts = raw.split(',').map((w) => w.trim()).filter(Boolean);
    const fresh = parts.filter((w) => !known.has(w.toLowerCase()));
    if (fresh.length) setWakeWords([...before, ...fresh], true);
    if (inp) { inp.value = ''; inp.focus(); }
  };

  document.getElementById('vWakeAddBtn')?.addEventListener('click', addWakeWord);
  document.getElementById('vWakeAdd')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); addWakeWord(); }
  });
  document.getElementById('vWakeChips')?.addEventListener('click', (e) => {
    const btn = e.target.closest('.wake-chip-x');
    if (!btn) return;
    e.preventDefault();
    e.stopPropagation();
    setWakeWords(wakeWords().filter((w) => w !== btn.dataset.wake), true);
  });

  let lastVoices = [];
  let currentVoice = '';
  const FAV_KEY = 'astra_voice_favs';
  const favSet = () => {
    try {
      const raw = JSON.parse(localStorage.getItem(FAV_KEY) || '[]');
      return new Set(Array.isArray(raw) ? raw : []);
    } catch (e) {
      return new Set();
    }
  };
  const isFav = (k) => favSet().has(k);
  const toggleFav = (k) => {
    const set = favSet();
    if (set.has(k)) set.delete(k);
    else set.add(k);
    try { localStorage.setItem(FAV_KEY, JSON.stringify([...set])); } catch (e) { /* ignore */ }
  };
  const voiceDesc = (v) => {
    const k = String(v.key || '');
    let engine;
    if (k.startsWith('sil-')) engine = 'silero — локальный синтез';
    else if (k === 'gtts') engine = 'Google TTS — через сеть';
    else if (k.startsWith('ru-RU-')) engine = 'edge-tts — через сеть';
    else if (k.startsWith('ru-')) engine = 'piper — локальный синтез';
    else engine = 'синтез речи';
    return engine + (v.has_sample ? ' · образец есть' : '');
  };
  const renderVoices = (voices, current) => {
    const list = document.getElementById('vVoices');
    const meta = document.getElementById('vVoicesMeta');
    if (!list) return;
    if (!voices || voices.ok === false || !voices.voices) {
      list.innerHTML = '<div class="mem-empty">список голосов недоступен</div>';
      return;
    }
    lastVoices = voices.voices;
    currentVoice = current || '';
    if (meta) meta.textContent = `${lastVoices.length} голосов`;
    list.innerHTML = lastVoices.map((v) => `
      <div class="voice-card${v.key === currentVoice ? ' active' : ''}"
           data-voice-key="${esc(v.key)}" role="button" tabindex="0">
        <div class="vc-name">${esc(v.label)}</div>
        <div class="vc-desc">${esc(voiceDesc(v))}</div>
        <div class="pc-foot">
          ${v.key === currentVoice
            ? '<span class="pc-badge">ВЫБРАН</span>'
            : '<span class="pc-hint">выбрать</span>'}
          <span class="vc-actions">
            <button class="voice-fav${isFav(v.key) ? ' is-fav' : ''}" type="button"
                    title="В избранное" aria-label="В избранное"
                    aria-pressed="${isFav(v.key)}">
              <svg class="icon"><use href="#i-heart"></use></svg>
            </button>
            <button class="voice-play" type="button" data-sample="${esc(v.sample || '')}"
                    title="Прослушать" aria-label="Прослушать">
              <svg class="icon"><use href="#i-play"></use></svg>
            </button>
          </span>
        </div>
      </div>`).join('');
  };

  let voiceProfileLoaded = false;
  const loadVoiceTab = async () => {
    voiceProfileLoaded = false;
    const [prof, status, live, log, voices] = await Promise.all([
      pultApi('/settings'), pultApi('/assistant-status'), pultApi('/live'),
      pultApi('/assistant-log'), pultApi('/voices'),
    ]);
    if (isPultDown(status) || isPultDown(prof)) {
      const sub = document.getElementById('vSub');
      if (sub) sub.textContent = 'запускаю пульт…';
      toast('Запускаю пульт ассистента…');
      setTimeout(loadVoiceTab, 7000);
      return;
    }
    renderVoiceStatus(status, live);
    renderLog(log);
    renderVoices(voices, (prof && prof.voice) || '');
    if (!voices || voices.ok === false || !voices.voices) {
      setTimeout(() => {
        if (document.body.dataset.view === 'voice') loadVoiceTab();
      }, 3000);
    }
    if (prof && prof.ok !== false) {
      const set = (id, v) => {
        const el = document.getElementById(id);
        if (el) {
          el.value = v;
          if (customSelectByElement.has(el)) syncCustomSelect(el);
        }
      };
      const chk = (id, v) => {
        const el = document.getElementById(id);
        if (el) el.checked = !!v;
      };
      set('vWake', prof.wake || '');
      set('vWakeGender', prof.wake_gender === 'female' ? 'female' : 'male');
      renderWakeChips();
      set('vRate', Number(prof.rate) || 0);
      const rv = document.getElementById('vRateVal');
      const rate = Number(prof.rate) || 0;
      if (rv) rv.textContent = (rate > 0 ? '+' : '') + rate + '%';
      chk('vNoWake', prof.no_wake);
      chk('vLively', prof.lively);
      chk('vFiller', prof.filler);
      voiceProfileLoaded = true;
    }
    placeSubThumb();
  };

  let settingsProfileLoaded = false;
  let settingsSpeechLoaded = false;
  let settingsUserProfileLoaded = false;

  /* ── профиль пользователя: имя, дата рождения, «о себе» ───────────── */
  const PROFILE_STORAGE = {
    name: 'astra_user_name_v1',
    birthday: 'astra_user_birthday_v1',
    about: 'astra_user_about_v1',
  };
  const normalizeProfileName = (value) => String(value || '')
    .replace(/\s+/g, ' ').trim().slice(0, 32);
  const normalizeProfileBirthday = (value) => {
    const text = String(value || '').trim();
    if (!/^\d{4}-\d{2}-\d{2}$/.test(text)) return '';
    const [y, m, d] = text.split('-').map(Number);
    const dt = new Date(Date.UTC(y, m - 1, d));
    if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== m - 1 || dt.getUTCDate() !== d) return '';
    if (y < 1900) return '';
    return text;
  };
  const localProfileTodayIso = () => {
    const d = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  };
  const normalizeProfileAbout = (value) => String(value || '')
    .replace(/\r\n?/g, '\n')
    .split('\n').map((line) => line.replace(/[ \t]+$/g, '')).join('\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim()
    .slice(0, 500);
  const readProfileFromStorage = () => {
    const read = (key) => {
      try { return String(localStorage.getItem(key) || ''); } catch (e) { return ''; }
    };
    return {
      name: normalizeProfileName(read(PROFILE_STORAGE.name)),
      birth_date: normalizeProfileBirthday(read(PROFILE_STORAGE.birthday)),
      about: normalizeProfileAbout(read(PROFILE_STORAGE.about)),
    };
  };
  const writeProfileToStorage = (profile) => {
    try {
      localStorage.setItem(PROFILE_STORAGE.name, profile.name || '');
      localStorage.setItem(PROFILE_STORAGE.birthday, profile.birth_date || '');
      localStorage.setItem(PROFILE_STORAGE.about, profile.about || '');
    } catch (e) { /* ignore */ }
  };
  let currentUserProfile = readProfileFromStorage();
  const renderProfileName = (value) => {
    const name = normalizeProfileName(value);
    const greeting = document.getElementById('homeGreeting');
    const profile = document.getElementById('profileName');
    if (greeting) greeting.textContent = name ? `Привет, ${name}!` : 'Привет, Саша!';
    if (profile) profile.textContent = name || 'Саша';
    return name;
  };
  const syncSettingsProfileFields = (profile) => {
    const nameEl = document.getElementById('settingsProfileName');
    const birthdayEl = document.getElementById('settingsProfileBirthday');
    const aboutEl = document.getElementById('settingsProfileAbout');
    const summary = document.getElementById('settingsProfileSummary');
    if (nameEl) nameEl.value = profile.name || '';
    if (birthdayEl) {
      birthdayEl.max = localProfileTodayIso();
      birthdayEl.value = profile.birth_date || '';
    }
    if (aboutEl) aboutEl.value = profile.about || '';
    if (summary) {
      summary.textContent = profile.name
        || ((profile.birth_date || profile.about) ? 'заполнен' : 'не заполнен');
    }
  };
  const applyUserProfile = (profile, options = {}) => {
    const merged = {
      name: normalizeProfileName(profile && profile.name),
      birth_date: normalizeProfileBirthday(profile && profile.birth_date),
      about: normalizeProfileAbout(profile && profile.about),
    };
    currentUserProfile = merged;
    writeProfileToStorage(merged);
    renderProfileName(merged.name);
    if (options.fields !== false) syncSettingsProfileFields(merged);
    return merged;
  };
  const postUserProfile = (profile) => hwApi('/api/profile', 'POST', {
    name: normalizeProfileName(profile && profile.name),
    birth_date: normalizeProfileBirthday(profile && profile.birth_date),
    about: normalizeProfileAbout(profile && profile.about),
  });
  const applyServerUserProfile = (data) => {
    if (!data || data.ok === false || !data.profile) return null;
    let profile = data.profile;
    if (!data.has_profile) {
      const local = currentUserProfile;
      if (local.name || local.birth_date || local.about) {
        profile = {
          name: local.name,
          birth_date: local.birth_date,
          about: local.about,
        };
        void postUserProfile(profile).then((res) => {
          if (res && res.ok && res.profile) applyUserProfile(res.profile);
        });
      }
    }
    return applyUserProfile(profile);
  };
  const loadUserProfile = async () => {
    const data = await hwApi('/api/profile');
    if (!data || data.ok === false || !data.profile) return null;
    return applyServerUserProfile(data);
  };
  const setSettingsSelect = (id, value) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.value = value;
    if (customSelectByElement.has(el)) syncCustomSelect(el);
  };
  const applySettingsCommandsState = (on) => {
    const sw = document.getElementById('settingsSwitchUrlWorkspace');
    const meta = document.getElementById('settingsCommandsState');
    if (sw) sw.checked = !!on;
    if (meta) meta.textContent = on ? 'включено' : 'выключено';
  };
  /* ── оглавление настроек: одна длинная страница и раскрывающиеся группы ── */
  const settingsView = document.querySelector('.view.settings-view');
  const settingsOutline = settingsView?.querySelector('.settings-outline');
  const settingsOutlineGroups = settingsOutline
    ? $$('.settings-outline-group', settingsOutline) : [];
  const settingsOutlineLinks = settingsOutline
    ? $$('.settings-outline-link', settingsOutline) : [];
  let settingsOutlineSpyTimer = 0;
  let settingsOutlineSpyMutedUntil = 0;

  function setSettingsOutlineOpen(group, open) {
    if (!group) return;
    const on = !!open;
    group.classList.toggle('is-open', on);
    const toggle = group.querySelector('.settings-outline-toggle');
    const children = group.querySelector('.settings-outline-children');
    if (toggle) toggle.setAttribute('aria-expanded', String(on));
    if (children) {
      children.inert = !on;
      children.setAttribute('aria-hidden', String(!on));
    }
  }

  function setSettingsOutlineCurrent(link) {
    if (!link) return;
    settingsOutlineLinks.forEach((item) => item.classList.toggle('active', item === link));
    settingsOutlineGroups.forEach((group) => group.classList.toggle('is-current', group.contains(link)));
  }

  function settingsRouteTab(tab) {
    const cfg = SUB_ROUTE_CONFIG.settings;
    if (!cfg) return 'commands';
    return cfg.tabs[tab] ? tab : cfg.defaultTab;
  }

  function replaceSettingsRoute(groupKey) {
    if (location.protocol === 'file:' || document.body.dataset.view !== 'settings') return;
    const cfg = SUB_ROUTE_CONFIG.settings;
    const path = cfg && cfg.tabs[groupKey];
    if (!path || location.pathname === path) return;
    history.replaceState({ view: 'settings', tab: groupKey }, '', path);
  }

  function scrollToSettingsAnchor(targetId, behavior = 'smooth') {
    const target = document.getElementById(targetId);
    if (!target) return false;
    const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    target.scrollIntoView({ behavior: reduce ? 'auto' : behavior, block: 'start' });
    return true;
  }

  function exposeSettingsGroup(groupKey) {
    settingsOutlineGroups.forEach((group) => {
      setSettingsOutlineOpen(group, group.dataset.outlineGroup === groupKey);
    });
    const group = settingsOutline?.querySelector(`[data-outline-group="${groupKey}"]`);
    if (group) {
      const first = group.querySelector('.settings-outline-link');
      if (first) setSettingsOutlineCurrent(first);
    }
  }

  function showSettingsGroup(tab, { behavior = 'smooth' } = {}) {
    if (!settingsOutline || !settingsView) return false;
    const groupKey = settingsRouteTab(tab);
    const section = settingsView.querySelector(`.settings-group[data-settings-group="${groupKey}"]`);
    if (!section) return false;
    exposeSettingsGroup(groupKey);
    if (behavior === 'smooth') settingsOutlineSpyMutedUntil = performance.now() + 800;
    const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    if (groupKey === 'commands' || groupKey === 'profile') {
      settingsView.scrollTo({ top: 0, behavior: reduce ? 'auto' : behavior });
    } else {
      section.scrollIntoView({ behavior: reduce ? 'auto' : behavior, block: 'start' });
    }
    return true;
  }

  function syncSettingsOutlineFromScroll() {
    if (!settingsView || !settingsOutlineLinks.length) return;
    if (document.body.dataset.view !== 'settings') return;
    const now = performance.now();
    if (now < settingsOutlineSpyMutedUntil) {
      clearTimeout(settingsOutlineSpyTimer);
      settingsOutlineSpyTimer = setTimeout(syncSettingsOutlineFromScroll, 170);
      return;
    }
    const viewTop = settingsView.getBoundingClientRect().top;
    const threshold = viewTop + 184;
    let active = settingsOutlineLinks[0];
    for (const link of settingsOutlineLinks) {
      const target = document.getElementById(link.dataset.settingsTarget);
      if (!target) continue;
      if (target.getBoundingClientRect().top <= threshold) active = link;
      else break;
    }
    if (settingsView.scrollTop + settingsView.clientHeight >= settingsView.scrollHeight - 3) {
      active = settingsOutlineLinks[settingsOutlineLinks.length - 1];
    }
    setSettingsOutlineCurrent(active);
    const group = active.closest('.settings-outline-group');
    if (group) replaceSettingsRoute(group.dataset.outlineGroup);
  }

  function setupSettingsOutline() {
    settingsOutlineGroups.forEach((group) => {
      const toggle = group.querySelector('.settings-outline-toggle');
      if (!toggle) return;
      setSettingsOutlineOpen(group, group.classList.contains('is-open'));
      toggle.addEventListener('click', () => {
        const willOpen = !group.classList.contains('is-open');
        const wasCurrent = group.classList.contains('is-current');
        settingsOutlineGroups.forEach((other) => {
          if (other !== group) setSettingsOutlineOpen(other, false);
          other.classList.toggle('is-current', other === group);
        });
        setSettingsOutlineOpen(group, willOpen);
        if (willOpen && !wasCurrent) {
          settingsOutlineLinks.forEach((link) => link.classList.remove('active'));
        }
      });
    });
    settingsOutlineLinks.forEach((link) => {
      link.addEventListener('click', () => {
        const group = link.closest('.settings-outline-group');
        if (group) setSettingsOutlineOpen(group, true);
        setSettingsOutlineCurrent(link);
        settingsOutlineSpyMutedUntil = performance.now() + 800;
        scrollToSettingsAnchor(link.dataset.settingsTarget, 'smooth');
        if (group) replaceSettingsRoute(group.dataset.outlineGroup);
      });
    });
    settingsView?.addEventListener('scroll', syncSettingsOutlineFromScroll, { passive: true });
    if (settingsView && settingsOutline) syncSettingsOutlineFromScroll();
  }
  setupSettingsOutline();
  const speechEngineLabel = (engine) => (
    engine === 'google' ? 'Google Cloud' : 'Whisper — локально');
  const syncSpeechFoldSummaries = () => {
    const engine = pval('settingsSttEngine') === 'google' ? 'google' : 'whisper';
    const rawModel = pval('settingsSttModel');
    const model = ['base', 'small', 'medium'].includes(rawModel) ? rawModel : 'small';
    const engineValue = document.getElementById('settingsSpeechEngineValue');
    if (engineValue) engineValue.textContent = speechEngineLabel(engine);
    const whisperValue = document.getElementById('settingsWhisperValue');
    if (whisperValue) {
      whisperValue.textContent = `${model}${pchk('settingsSttFast') ? ' · быстрый разбор' : ''}`;
    }
    const aecValue = document.getElementById('settingsAecValue');
    if (aecValue) aecValue.textContent = pchk('settingsAec') ? 'включено' : 'выключено';
  };
  const syncSettingsGoogleSttField = (engine) => {
    const google = engine === 'google';
    const field = document.getElementById('settingsGoogleSttField');
    const actions = document.getElementById('settingsGoogleSttActions');
    const input = document.getElementById('settingsGoogleSttKey');
    if (field) field.hidden = !google;
    if (input) {
      input.disabled = !google;
      if (!google) input.value = '';
      input.placeholder = 'Введите значение';
    }
    if (actions) actions.hidden = !google || !input || !input.value.trim();
    const eye = document.getElementById('settingsGoogleSttKeyEye');
    if (eye && !google) {
      if (input) input.type = 'password';
      eye.title = 'Показать значение';
      eye.setAttribute('aria-label', 'Показать значение');
      const use = eye.querySelector('use');
      if (use) use.setAttribute('href', '#i-eye');
    }
  };
  const applySettingsSpeechState = (prof) => {
    const engine = prof && prof.stt_engine === 'google' ? 'google' : 'whisper';
    const rawModel = prof && prof.stt_model;
    const model = ['base', 'small', 'medium'].includes(rawModel) ? rawModel : 'small';
    setSettingsSelect('settingsSttEngine', engine);
    setSettingsSelect('settingsSttModel', model);
    const fast = document.getElementById('settingsSttFast');
    if (fast) fast.checked = !prof || prof.stt_fast !== false;
    const aec = document.getElementById('settingsAec');
    if (aec) aec.checked = !prof || prof.aec !== false;
    syncSettingsGoogleSttField(engine);
    syncSpeechFoldSummaries();
  };
  const loadSettingsTab = async () => {
    settingsProfileLoaded = false;
    settingsSpeechLoaded = false;
    settingsUserProfileLoaded = false;
    const [prof, speech, userProf] = await Promise.all([
      hwApi('/api/settings/commands'),
      hwApi('/api/settings/speech'),
      hwApi('/api/profile'),
    ]);
    let failed = false;
    const meta = document.getElementById('settingsCommandsState');
    if (!prof || prof.ok === false) {
      if (meta) meta.textContent = 'нет связи';
      failed = true;
    } else {
      applySettingsCommandsState(prof.switch_url_workspace !== false);
      settingsProfileLoaded = true;
    }
    if (!speech || speech.ok === false) {
      failed = true;
    } else {
      applySettingsSpeechState(speech);
      settingsSpeechLoaded = true;
    }
    if (!userProf || userProf.ok === false) {
      const summary = document.getElementById('settingsProfileSummary');
      if (summary) summary.textContent = 'нет связи';
      failed = true;
    } else {
      applyServerUserProfile(userProf);
      settingsUserProfileLoaded = true;
    }
    if (failed) toast('Не удалось загрузить настройки');
    placeSubThumb();
  };
  const saveSettingsSpeech = async (extra = null, message = '') => {
    if (!settingsSpeechLoaded) return null;
    const body = {
      stt_engine: pval('settingsSttEngine') === 'google' ? 'google' : 'whisper',
      stt_model: pval('settingsSttModel') || 'small',
      stt_fast: pchk('settingsSttFast'),
      aec: pchk('settingsAec'),
      ...(extra || {}),
    };
    const res = await hwApi('/api/settings/speech', 'POST', body);
    if (res && res.ok) {
      if (res.settings) applySettingsSpeechState(res.settings);
      if (message) toast(message);
      return res;
    }
    toast('Не сохранено: ' + ((res && res.error) || 'нет связи'));
    return null;
  };

  document.getElementById('settingsSwitchUrlWorkspace')
    ?.addEventListener('change', async (event) => {
      const input = event.currentTarget;
      const next = !!input.checked;
      const meta = document.getElementById('settingsCommandsState');
      input.disabled = true;
      if (meta) meta.textContent = 'сохраняю…';
      const res = await hwApi('/api/settings/commands', 'POST', {
        switch_url_workspace: next,
      });
      input.disabled = false;
      if (res && res.ok) {
        const saved = (res.settings
          && typeof res.settings.switch_url_workspace === 'boolean')
          ? !!res.settings.switch_url_workspace : next;
        applySettingsCommandsState(saved);
        toast(saved
          ? 'Буду переключаться на рабочий стол ссылки'
          : 'Останусь на текущем рабочем столе');
      } else {
        applySettingsCommandsState(!next);
        toast('Не сохранено: ' + ((res && res.error) || 'нет связи'));
      }
    });

  document.getElementById('settingsProfileSave')?.addEventListener('click', async () => {
    const nameEl = document.getElementById('settingsProfileName');
    const birthdayEl = document.getElementById('settingsProfileBirthday');
    const aboutEl = document.getElementById('settingsProfileAbout');
    const btn = document.getElementById('settingsProfileSave');
    const stateEl = document.getElementById('settingsProfileState');
    const name = normalizeProfileName(nameEl && nameEl.value);
    if (!name || !/[\p{L}\p{N}]/u.test(name)) {
      toast('Напиши, пожалуйста, имя — хотя бы одну букву');
      nameEl?.focus();
      return;
    }
    const rawBirthday = String((birthdayEl && birthdayEl.value) || '').trim();
    const birthday = normalizeProfileBirthday(rawBirthday);
    if (rawBirthday && !birthday) {
      toast('Укажи настоящую дату рождения или оставь поле пустым');
      birthdayEl?.focus();
      return;
    }
    if (birthday && birthday > localProfileTodayIso()) {
      toast('Дата рождения не может быть в будущем');
      birthdayEl?.focus();
      return;
    }
    const about = normalizeProfileAbout(aboutEl && aboutEl.value);
    if (btn) btn.disabled = true;
    if (stateEl) stateEl.textContent = 'сохраняю…';
    const res = await postUserProfile({ name, birth_date: birthday, about });
    if (btn) btn.disabled = false;
    if (res && res.ok) {
      applyUserProfile(res.profile || { name, birth_date: birthday, about });
      if (stateEl) stateEl.textContent = 'сохранено';
      toast('Профиль сохранён');
    } else {
      if (stateEl) stateEl.textContent = 'не сохранено';
      toast('Не сохранено: ' + ((res && res.error) || 'нет связи'));
    }
  });

  document.querySelector('.view.settings-view')?.addEventListener('change', (e) => {
    const t = e.target;
    if (!t || !t.closest('#settingsSttEngine, #settingsSttModel, #settingsSttFast, #settingsAec')) return;
    if (t.id === 'settingsSttEngine') {
      syncSettingsGoogleSttField(t.value === 'google' ? 'google' : 'whisper');
    }
    syncSpeechFoldSummaries();
    saveSettingsSpeech(null, 'Сохранено');
  });
  document.getElementById('settingsGoogleSttKeySave')?.addEventListener('click', async () => {
    const input = document.getElementById('settingsGoogleSttKey');
    const btn = document.getElementById('settingsGoogleSttKeySave');
    const key = (input && input.value || '').trim();
    if (!key) {
      toast('Поле пустое — введите новое значение');
      return;
    }
    if (btn) btn.disabled = true;
    const res = await hwApi('/api/settings/speech', 'POST', {
      google_stt_api_key: key,
    });
    if (btn) btn.disabled = false;
    if (res && res.ok) {
      if (input) input.value = '';
      if (res.settings) applySettingsSpeechState(res.settings);
      settingsSpeechLoaded = true;
      toast('Сохранено');
    } else {
      toast('Не сохранено: ' + ((res && res.error) || 'нет связи'));
    }
  });
  document.getElementById('settingsGoogleSttKey')?.addEventListener('input', () => {
    const input = document.getElementById('settingsGoogleSttKey');
    const actions = document.getElementById('settingsGoogleSttActions');
    const google = pval('settingsSttEngine') === 'google';
    if (actions) actions.hidden = !google || !input || !input.value.trim();
  });
  document.getElementById('settingsGoogleSttKeyEye')?.addEventListener('click', (e) => {
    e.preventDefault();
    e.stopPropagation();
    const inp = document.getElementById('settingsGoogleSttKey');
    if (!inp) return;
    const show = inp.type === 'password';
    inp.type = show ? 'text' : 'password';
    const btn = e.currentTarget;
    btn.title = show ? 'Скрыть значение' : 'Показать значение';
    btn.setAttribute('aria-label', btn.title);
    const use = btn.querySelector('use');
    if (use) use.setAttribute('href', show ? '#i-eye-off' : '#i-eye');
  });
  document.getElementById('settingsGoogleSttKey')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      document.getElementById('settingsGoogleSttKeySave')?.click();
    }
  });

  const refreshVoiceLive = async () => {
    const view = document.body.dataset.view;
    if (view !== 'voice' && view !== 'ai') return;
    const [status, live, log] = await Promise.all([
      pultApi('/assistant-status'), pultApi('/live'), pultApi('/assistant-log'),
    ]);
    renderVoiceStatus(status, live);
    renderLog(log);
    if (!lastVoices.length) {
      const voices = await pultApi('/voices');
      renderVoices(voices, currentVoice);
    }
  };

  /* обработчики ИИ */
  const saveAiSettings = async (withKey = false) => {
    const provider = pval('aiProvider');
    const model = (pval('aiModel') || '').trim();
    activeAiProvider = provider;
    rememberAiModel(provider, model);
    const body = {
      llm_provider: provider,
      llm_model: model,
      history: Number(pval('aiHistory')) || 0,
      memory: pchk('aiMemory'),
      tools: pchk('aiTools'),
    };
    if (withKey) body.llm_api_key = pval('aiKey').trim();
    const res = await pultApi('/settings', 'POST', body);
    if (res && res.ok) {
      toast('Сохранено');
      loadAiTab();
    } else {
      toast('Не сохранено: ' + ((res && res.error) || 'нет связи'));
    }
  };
  const saveAiKey = async () => {
    const input = document.getElementById('aiKey');
    const key = (input && input.value || '').trim();
    const res = await pultApi('/settings', 'POST', {
      llm_provider: pval('aiProvider'),
      llm_api_key: key,
    });
    if (res && res.ok) {
      if (input) input.value = key;
      aiKeyBaseline = key;
      syncAiKeySave();
      toast('Сохранено');
    } else {
      toast('Не сохранено: ' + ((res && res.error) || 'нет связи'));
    }
  };
  let aiSaveTimer = null;
  document.querySelector('[data-seg-body="base"]')?.addEventListener('change', (e) => {
    if (e.target && e.target.id === 'aiProvider') {
      const previous = activeAiProvider;
      const m = document.getElementById('aiModel');
      if (previous && previous !== e.target.value && m) {
        rememberAiModel(previous, m.value);
      }
      const provider = e.target.value;
      activeAiProvider = provider;
      if (m) m.value = savedAiModel(provider);
      syncAiKeyField(provider);
    }
    if (e.target && e.target.id === 'aiModel') {
      rememberAiModel(activeAiProvider || pval('aiProvider'), e.target.value);
    }
    if (e.target && e.target.id === 'aiKey') {
      syncAiKeySave();
      return;
    }
    clearTimeout(aiSaveTimer);
    aiSaveTimer = setTimeout(() => saveAiSettings(), 450);
  });
  document.getElementById('aiModel')?.addEventListener('input', (e) => {
    rememberAiModel(activeAiProvider || pval('aiProvider'), e.target.value);
  });
  document.getElementById('aiModel')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      e.target.blur();
    }
  });
  document.getElementById('aiKey')?.addEventListener('input', syncAiKeySave);
  document.getElementById('aiKeySave')?.addEventListener('click', saveAiKey);
  document.getElementById('aiKeyEye')?.addEventListener('click', (e) => {
    e.preventDefault();
    e.stopPropagation();
    const inp = document.getElementById('aiKey');
    if (!inp) return;
    const show = inp.type === 'password';
    inp.type = show ? 'text' : 'password';
    const btn = e.currentTarget;
    btn.title = show ? 'Скрыть значение' : 'Показать значение';
    btn.setAttribute('aria-label', btn.title);
    const use = btn.querySelector('use');
    if (use) use.setAttribute('href', show ? '#i-eye-off' : '#i-eye');
  });
  document.getElementById('aiKeyCheck')?.addEventListener('click', () => {
    toast('Проверяю…');
    loadAiTab();
  });

  const addMemory = async () => {
    const input = document.getElementById('memInput');
    const text = (input && input.value || '').trim();
    if (!text) return;
    const res = await pultApi('/memory', 'POST', { action: 'save', text });
    if (res && res.ok) {
      if (input) input.value = '';
      toast(res.msg || 'Запомнил');
      await refreshMemory();
    } else {
      toast('Не вышло: ' + ((res && res.error) || ''));
    }
  };
  document.getElementById('memAdd')?.addEventListener('click', addMemory);
  document.getElementById('memInput')?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') addMemory();
  });
  document.getElementById('memList')?.addEventListener('click', async (e) => {
    const btn = e.target.closest('.mem-del');
    if (!btn) return;
    const li = btn.closest('li[data-mem-id]');
    if (!li) return;
    const res = await pultApi('/memory', 'POST', {
      action: 'delete', id: Number(li.dataset.memId),
    });
    if (res && res.ok) {
      toast('Забыл');
      await refreshMemory();
    } else {
      toast('Не вышло: ' + ((res && res.error) || ''));
    }
  });

  /* обработчики Голос */
  const saveVoiceSettings = async () => {
    if (!voiceProfileLoaded) return;
    const res = await pultApi('/settings', 'POST', {
      rate: Number(pval('vRate')) || 0,
      wake: pval('vWake'),
      wake_gender: pval('vWakeGender') || 'male',
      no_wake: pchk('vNoWake'),
      lively: pchk('vLively'),
      filler: pchk('vFiller'),
    });
    if (res && res.ok) {
      toast('Сохранено');
      refreshWidgets();
      loadVoiceTab();
    } else {
      toast('Не сохранено: ' + ((res && res.error) || 'нет связи'));
    }
  };
  let vSaveTimer = null;
  document.querySelector('.view.voice-view')?.addEventListener('change', (e) => {
    if (!e.target.closest('#vWake, #vWakeGender, #vNoWake, #vLively, #vFiller, #vRate')) return;
    clearTimeout(vSaveTimer);
    vSaveTimer = setTimeout(saveVoiceSettings, 400);
  });
  document.getElementById('vRate')?.addEventListener('input', (e) => {
    const v = Number(e.target.value) || 0;
    const lab = document.getElementById('vRateVal');
    if (lab) lab.textContent = (v > 0 ? '+' : '') + v + '%';
  });
  document.getElementById('vSay')?.addEventListener('click', async () => {
    const text = pval('vSayText').trim() || 'Сэр, все системы в норме.';
    const res = await pultApi('/say', 'POST', { text, voice: currentVoice });
    toast(res && res.ok ? (res.msg || 'Говорю') : 'Не вышло: ' + ((res && res.error) || ''));
  });
  document.getElementById('vVoices')?.addEventListener('click', async (e) => {
    const fav = e.target.closest('.voice-fav');
    if (fav) {
      e.stopPropagation();
      const holder = fav.closest('[data-voice-key]');
      const key = holder ? holder.dataset.voiceKey : '';
      if (key) toggleFav(key);
      const on = fav.classList.toggle('is-fav');
      fav.setAttribute('aria-pressed', String(on));
      return;
    }
    const play = e.target.closest('.voice-play');
    if (play) {
      e.stopPropagation();
      const holder = play.closest('[data-voice-key]');
      const key = holder ? holder.dataset.voiceKey : '';
      const sample = play.dataset.sample;
      const res = sample
        ? await pultApi('/play', 'POST', { sample })
        : await pultApi('/say', 'POST', { voice: key, text: 'Сэр, это проверка голоса.' });
      if (!res || res.ok === false) {
        toast('Не вышло: ' + ((res && res.error) || ''));
      }
      return;
    }
    const card = e.target.closest('.voice-card');
    if (!card) return;
    const key = card.dataset.voiceKey;
    if (key === currentVoice) return;
    const res = await pultApi('/settings', 'POST', { voice: key });
    if (res && res.ok) {
      toast('Голос применён');
      renderVoices({ ok: true, voices: lastVoices }, key);
    } else {
      toast('Не вышло: ' + ((res && res.error) || ''));
    }
  });
  document.getElementById('vWake')?.addEventListener('input', renderWakeChips);

  document.getElementById('vStart')?.addEventListener('click', async () => {
    const res = await hwApi('/api/jarvis/launch', 'POST');
    toast(res && res.ok
      ? (res.already ? 'Ассистент уже запущен' : 'Запускаю ассистента…')
      : 'Не удалось запустить');
    setTimeout(loadVoiceTab, 3000);
  });
  document.getElementById('vListen')?.addEventListener('click', async () => {
    const res = await pultApi('/force-listen', 'POST', {});
    toast(res && res.ok ? (res.msg || 'Слушаю') : 'Не вышло: ' + ((res && res.error) || ''));
    setTimeout(refreshVoiceLive, 1200);
  });
  document.getElementById('vRestart')?.addEventListener('click', restartAssistant);
  document.getElementById('vStop')?.addEventListener('click', stopAssistant);
  document.getElementById('vStopVoice')?.addEventListener('click', stopAssistant);

  setInterval(refreshVoiceLive, 5000);

  const taskCard = $('.tasks-card');
  if (taskCard) {
    const taskItems = $$('.task', taskCard);
    const taskMeta = $('.card-meta', taskCard);
    const taskProgress = $('.tasks-progress span', taskCard);

    const syncTasks = () => {
      const total = taskItems.length;
      const done = taskItems.filter((task) => task.classList.contains('done')).length;
      if (taskMeta) taskMeta.textContent = `${done} из ${total}`;
      if (taskProgress) taskProgress.style.width = `${total ? (done / total) * 100 : 0}%`;
    };

    taskItems.forEach((task) => {
      const check = $('.task-check', task);
      if (!check) return;
      check.addEventListener('click', () => {
        const done = task.classList.toggle('done');
        check.setAttribute('aria-checked', String(done));
        syncTasks();
      });
    });
    syncTasks();
  }

  document.addEventListener('click', (event) => {
    if (!sidebarOpen) return;
    if (sidebar?.contains(event.target) || railToggle?.contains(event.target)) return;
    setSidebar(false);
  });

  /* ── редактор команд: настоящие схемы и локальный движок ─────── */
  const CMD_BOARD_W = 1500;
  const CMD_BOARD_H = 900;
  const CMD_NODE_W = 208;
  const CMD_NODE_H = 112;
  const CMD_WORLD_PAD = 120;
  const CMD_GROUPS_STORE = 'astra_cmd_groups_collapsed_v1';
  const commandName = $('#commandName');
  const commandSearch = $('#commandSearch');
  const commandGroups = $('#commandGroups');
  const workflowBoard = $('#workflowBoard');
  const workflowViewport = $('#workflowViewport');
  const workflowLinks = $('#workflowLinks');
  const flowLinkLayer = $('#flowLinkLayer');
  const flowTempLink = $('#flowTempLink');
  const flowNodeLayer = $('#flowNodeLayer');
  const flowEmpty = $('#flowEmpty');
  const commandsCanvas = $('#commandsCanvas');
  const nodeMenu = $('#nodeMenu');
  const nodesButton = $('#cmdNodes');
  const commandInspector = $('#commandInspector');
  const commandRunLog = $('#commandRunLog');
  const cmdGraphInfo = $('#cmdGraphInfo');
  const commandsToolbar = $('#commandsToolbar');
  const cmdTrashZone = $('#cmdTrashZone');

  const cmdField = (key, label, type = 'text', extra = {}) => ({ key, label, type, ...extra });
  const CMD_OUT = [{ port: 'out', label: 'Далее' }];

  /* ИИ-провайдеры для блока «ИИ-запрос»: список и доступность с сервера */
  const AI_PROVIDER_FALLBACK = [
    ['ollama', 'Ollama Cloud'],
    ['groq', 'Groq API'],
    ['openrouter', 'OpenRouter'],
    ['ollama_local', 'Ollama (локально)'],
    ['lmstudio', 'LM Studio (локально)'],
  ];
  let cmdAiProviders = null;
  let cmdAiProvidersLoading = null;

  function cmdAiProviderName(id) {
    const key = String(id || '').trim();
    if (!key) return 'как в настройках';
    const live = cmdAiProviders && Array.isArray(cmdAiProviders.providers)
      ? cmdAiProviders.providers.find((item) => item.id === key) : null;
    if (live && live.label) return String(live.label);
    const fallback = AI_PROVIDER_FALLBACK.find(([pid]) => pid === key);
    return fallback ? fallback[1] : key;
  }

  function cmdAiProviderOptions() {
    const active = cmdAiProviders && cmdAiProviders.active ? cmdAiProviders.active : null;
    const autoLabel = ['Как в настройках ассистента'];
    if (active && active.provider) {
      autoLabel.push(`— ${active.label || cmdAiProviderName(active.provider)}`);
      if (active.model) autoLabel.push(`· ${active.model}`);
    }
    const options = [['', autoLabel.join(' ')]];
    const live = cmdAiProviders && Array.isArray(cmdAiProviders.providers)
      ? cmdAiProviders.providers : [];
    if (live.length) {
      live.forEach((item) => {
        const label = String(item.label || item.id || '');
        const suffix = item.available
          ? ' — доступен'
          : (item.reason ? ` — ${item.reason}` : '');
        options.push([String(item.id), `${label}${suffix}`]);
      });
    } else {
      AI_PROVIDER_FALLBACK.forEach(([pid, label]) => options.push([pid, label]));
    }
    return options;
  }

  function cmdAiModelOptions(providerId) {
    const active = cmdAiProviders && cmdAiProviders.active ? cmdAiProviders.active : {};
    const pid = String(providerId || '').trim() || String(active.provider || '');
    const live = cmdAiProviders && Array.isArray(cmdAiProviders.providers)
      ? cmdAiProviders.providers.find((item) => item.id === pid) : null;
    const out = [];
    const add = (value) => {
      const v = String(value || '').trim();
      if (v && !out.includes(v)) out.push(v);
    };
    if (active && active.provider === pid && active.model) add(active.model);
    if (live && live.default_model && !live.local) add(live.default_model);
    if (live && Array.isArray(live.models)) live.models.forEach(add);
    if (!live && !out.length && pid === 'ollama_local') add('llama3.2');
    if (!live && !out.length && pid === 'lmstudio') add('local-model');
    return out;
  }

  function cmdRefreshAiModelDatalist() {
    if (!commandInspector || !cmdDraft) return;
    const list = commandInspector.querySelector('#cmd-dl-model');
    if (!list) return;
    const node = (cmdDraft.nodes || []).find((n) => n.id === cmdSelectedNodeId);
    if (!node || node.type !== 'ai_prompt') return;
    const models = cmdAiModelOptions(node.config?.provider || '');
    list.innerHTML = models.map((model) => (
      `<option value="${esc(String(model))}"></option>`
    )).join('');
  }

  function cmdLoadAiProviders(force = false) {
    if (cmdAiProvidersLoading && !force) return cmdAiProvidersLoading;
    let request = null;
    request = hwApi('/api/ai/providers' + (force ? '?refresh=1' : ''))
      .then((res) => {
        if (!res || res.ok === false || !Array.isArray(res.providers)) return cmdAiProviders;
        cmdAiProviders = res;
        if (!cmdDraft || !cmdSelectedNodeId || !commandInspector) return cmdAiProviders;
        const node = (cmdDraft.nodes || []).find((n) => n.id === cmdSelectedNodeId);
        if (!node || node.type !== 'ai_prompt') return cmdAiProviders;
        const providerField = commandInspector.querySelector('[data-cmd-field="provider"]');
        if (providerField) {
          const current = providerField.value;
          providerField.innerHTML = cmdAiProviderOptions().map(([value, label]) => (
            `<option value="${esc(String(value))}"${String(value) === current ? ' selected' : ''}>${esc(String(label))}</option>`
          )).join('');
          providerField.value = current;
        }
        cmdRefreshAiModelDatalist();
        return cmdAiProviders;
      })
      .catch(() => cmdAiProviders)
      .finally(() => {
        if (cmdAiProvidersLoading === request) cmdAiProvidersLoading = null;
      });
    cmdAiProvidersLoading = request;
    return request;
  }
  window.__cmdReloadAiProviders = () => cmdLoadAiProviders();
  const CMD_OP_SIGN = {
    equals: '=', not_equals: '≠', contains: '⊃', not_contains: '⊅',
    starts_with: 'начин.', ends_with: 'заканч.', matches: '~',
    empty: 'пусто', not_empty: 'не пусто', truthy: 'истина',
    gt: '>', gte: '≥', lt: '<', lte: '≤',
  };
  const CMD_OP_OPTIONS = [
    ['equals', 'равно (=)'], ['not_equals', 'не равно (≠)'],
    ['contains', 'содержит'], ['not_contains', 'не содержит'],
    ['starts_with', 'начинается с'], ['ends_with', 'заканчивается на'],
    ['matches', 'подходит под regex'], ['empty', 'пустое'],
    ['not_empty', 'не пустое'], ['truthy', 'истинно (не 0 / не пусто)'],
    ['gt', 'больше (>)'], ['gte', 'больше или равно (≥)'],
    ['lt', 'меньше (<)'], ['lte', 'меньше или равно (≤)'],
  ];

  const CMD_BLOCKS = {
    start: {
      label: 'Старт / Триггер', icon: 'i-spark', group: 'События', accent: 'trigger',
      desc: 'Точка входа команды. Работает по фразам (офлайн: без ИИ и без интернета), глобальной горячей клавише, расписанию (каждый день в заданное время и/или с интервалом) и при старте Астры. {query} в фигурных скобках ловит аргумент из фразы, дальше его можно вставить как {{query}}.',
      outputs: CMD_OUT,
      defaults: { phrases: '', hotkey: '', schedule_time: '', schedule_interval: '', startup: '' },
      fields: [
        cmdField('phrases', 'Фразы запуска — по одной в строке', 'textarea', {
          placeholder: 'открой ютуб и найди {query}\nнайди на ютубе {query}',
          hint: 'Фраза без скобок должна совпасть целиком. С {query} можно передать текст из запроса.',
        }),
        cmdField('hotkey', 'Горячая клавиша (глобально)', 'hotkey', {
          placeholder: 'Нажми сочетание, например Ctrl+Alt+X',
          hint: 'Нажми сочетание прямо в поле — оно сработает в любой программе. Backspace, Delete или Esc очищают. Без модификатора можно только F-клавиши и мультимедиа.',
        }),
        cmdField('schedule_time', 'Каждый день в (ЧЧ:ММ)', 'time', {
          hint: 'Местное время. Пусто — без ежедневного запуска.',
        }),
        cmdField('schedule_interval', 'Интервал, минут', 'number', {
          min: 0, max: 1440, step: 1, placeholder: '0 — выкл.',
          hint: 'Запуск каждые N минут, пока сервер Астры работает. 0 или пусто — выключено.',
        }),
        cmdField('startup', 'Запускать при старте Астры', 'select', {
          options: [['', 'Нет'], ['1', 'Да']],
        }),
      ],
    },
    log: {
      label: 'Сообщение', icon: 'i-text', group: 'Основное', accent: 'system',
      desc: 'Добавляет текст в ответ ассистента и в журнал выполнения. Понимает переменные и фильтры.',
      outputs: CMD_OUT, defaults: { text: 'Готово!' },
      fields: [cmdField('text', 'Текст', 'textarea', { placeholder: 'Готово, {{query}}' })],
    },
    notify: {
      label: 'Уведомление', icon: 'i-bell', group: 'Основное', accent: 'system',
      desc: 'Показывает системное уведомление на рабочем столе (notify-send). В чат не пишется — для ответа в чат добавьте отдельный блок «Сообщение».',
      outputs: CMD_OUT, defaults: { title: 'Астра', text: 'Готово!' },
      fields: [
        cmdField('title', 'Заголовок', 'text', { placeholder: 'Астра' }),
        cmdField('text', 'Текст', 'textarea', { placeholder: 'Что показать' }),
      ],
    },
    condition: {
      label: 'Условие', icon: 'i-nodes', group: 'Логика', accent: 'logic',
      desc: 'Сравнивает два значения и выбирает ветку «Да» или «Нет». Для чисел работают >, <, ≥, ≤; время в формате ЧЧ:ММ или ЧЧ:ММ:СС тоже сравнивается как время суток (например, 23:30 больше 22:00).',
      outputs: [{ port: 'true', label: 'Да' }, { port: 'false', label: 'Нет' }],
      defaults: { left: '', op: 'not_empty', right: '' },
      fields: [
        cmdField('left', 'Левое значение', 'text', { placeholder: '{{query}}' }),
        cmdField('op', 'Сравнение', 'select', { options: CMD_OP_OPTIONS }),
        cmdField('right', 'Правое значение', 'text', { placeholder: 'значение для сравнения' }),
      ],
    },
    repeat: {
      label: 'Повторить', icon: 'i-restart', group: 'Логика', accent: 'logic',
      desc: 'Цикл: выполняет ветку «Повторить» N раз, затем уходит в «Готово». Верните конец тела цикла обратно на вход этого блока. Номер итерации — {{i}}.',
      outputs: [{ port: 'body', label: 'Повторить' }, { port: 'done', label: 'Готово' }],
      defaults: { count: '3' },
      fields: [cmdField('count', 'Сколько раз (1–1000)', 'number', { min: 1, max: 1000, step: 1 })],
    },
    delay: {
      label: 'Пауза', icon: 'i-timer', group: 'Логика', accent: 'logic',
      desc: 'Ждёт указанное число секунд и передаёт выполнение дальше. Максимум 300 секунд.',
      outputs: CMD_OUT, defaults: { seconds: '1' },
      fields: [cmdField('seconds', 'Секунды', 'number', { min: 0, max: 300, step: 0.1 })],
    },
    run_command: {
      label: 'Вызвать команду', icon: 'i-commands', group: 'Логика', accent: 'logic',
      desc: 'Запускает другую сохранённую команду как подпрограмму. Аргументы — JSON-объект; его значения станут переменными вложенной команды. Ответ попадёт в {{result}}.',
      outputs: CMD_OUT, defaults: { command: '', args: '' },
      fields: [
        cmdField('command', 'Команда (название или id)', 'text', { placeholder: 'Например: Сделать скриншот' }),
        cmdField('args', 'Аргументы, JSON-объект', 'textarea', { placeholder: '{"query": "{{query}}"}' }),
      ],
    },
    end: {
      label: 'Конец', icon: 'i-check', group: 'Логика', accent: 'end',
      desc: 'Останавливает выполнение схемы. Можно указать итоговый текст.',
      outputs: [], defaults: { note: '' },
      fields: [cmdField('note', 'Итоговый текст (необязательно)', 'textarea', { placeholder: 'Команда завершена' })],
    },

    open_url: {
      label: 'Открыть ссылку', icon: 'i-link', group: 'Система', accent: 'system',
      desc: 'Открывает URL в браузере по умолчанию через xdg-open. Если не указать https://, добавит его само для доменов.',
      outputs: CMD_OUT, defaults: { url: 'https://' },
      fields: [cmdField('url', 'URL', 'text', { placeholder: 'https://example.com/?q={{query|urlencode}}' })],
    },
    open_app: {
      label: 'Открыть приложение', icon: 'i-grid', group: 'Система', accent: 'system',
      desc: 'Запускает приложение в Hyprland (hyprctl dispatch exec). Можно писать «браузер», «терминал», «файлы», «калькулятор» или системное имя команды.',
      outputs: CMD_OUT, defaults: { app: '' },
      fields: [cmdField('app', 'Приложение или команда', 'text', { placeholder: 'браузер или firefox' })],
    },
    close_app: {
      label: 'Закрыть окно', icon: 'i-x', group: 'Система', accent: 'system',
      desc: 'Находит открытое окно по части названия или класса и закрывает его.',
      outputs: CMD_OUT, defaults: { app: '' },
      fields: [cmdField('app', 'Часть названия окна', 'text', { placeholder: 'Например: YouTube' })],
    },
    focus_window: {
      label: 'Фокус на окне', icon: 'i-eye', group: 'Система', accent: 'system',
      desc: 'Переключает фокус на окно, в названии или классе которого есть указанный текст.',
      outputs: CMD_OUT, defaults: { window: '' },
      fields: [cmdField('window', 'Часть названия окна', 'text', { placeholder: 'Например: Chrome' })],
    },
    type_text: {
      label: 'Напечатать текст', icon: 'i-keyboard', group: 'Система', accent: 'system',
      desc: 'Вводит текст в активное поле через wtype (виртуальная клавиатура Wayland).',
      outputs: CMD_OUT, defaults: { text: '' },
      fields: [cmdField('text', 'Текст', 'textarea', { placeholder: 'Текст для ввода' })],
    },
    key_press: {
      label: 'Нажать клавиши', icon: 'i-keyboard', group: 'Система', accent: 'system',
      desc: 'Отправляет сочетание клавиш в активное окно через wtype. Например: ctrl+l, alt+Tab, ctrl+shift+t, Return.',
      outputs: CMD_OUT, defaults: { keys: '' },
      fields: [cmdField('keys', 'Клавиши через +', 'text', { placeholder: 'ctrl+l' })],
    },
    run_shell: {
      label: 'Команда терминала', icon: 'i-cpu', group: 'Система', accent: 'system',
      desc: 'Выполняет bash-команду локально. stdout, stderr и код возврата остаются в {{stdout}}, {{stderr}}, {{exit_code}}.',
      outputs: CMD_OUT, defaults: { command: '', cwd: '', timeout: '20' },
      fields: [
        cmdField('command', 'Команда bash', 'textarea', { placeholder: 'echo "Привет, {{query}}"' }),
        cmdField('cwd', 'Рабочая папка (необязательно)', 'text', { placeholder: '~/Documents' }),
        cmdField('timeout', 'Таймаут, сек (до 300)', 'number', { min: 0.5, max: 300, step: 1 }),
      ],
    },
    clipboard: {
      label: 'Буфер обмена', icon: 'i-paperclip', group: 'Система', accent: 'system',
      desc: 'set — положить текст в буфер (wl-copy), get — прочитать из буфера (wl-paste). Значение сохраняется в {{clipboard}}.',
      outputs: CMD_OUT, defaults: { action: 'set', text: '' },
      fields: [
        cmdField('action', 'Действие', 'select', { options: [['set', 'Положить в буфер'], ['get', 'Прочитать буфер']] }),
        cmdField('text', 'Текст для буфера (для set)', 'textarea', { placeholder: '{{query}}' }),
      ],
    },
    screenshot: {
      label: 'Скриншот', icon: 'i-expand', group: 'Система', accent: 'system',
      desc: 'Делает снимок экрана через grim и сохраняет по пути. Путь снимка попадёт в {{screenshot}}.',
      outputs: CMD_OUT, defaults: { path: '~/Pictures/Astra/screenshot-{{date}}-{{time}}.png' },
      fields: [cmdField('path', 'Куда сохранить', 'text', { placeholder: '~/Pictures/Astra/shot.png' })],
    },
    workspace: {
      label: 'Рабочий стол', icon: 'i-desktop', group: 'Система', accent: 'system',
      desc: 'Переключает активный рабочий стол Hyprland по номеру.',
      outputs: CMD_OUT, defaults: { workspace: '1' },
      fields: [cmdField('workspace', 'Номер рабочего стола', 'number', { min: 1, max: 20, step: 1 })],
    },
    system_action: {
      label: 'Системное действие', icon: 'i-power', group: 'Система', accent: 'system',
      desc: 'Выполняет действие с компьютером: блокировка экрана, спящий режим, гибернация, выключение, перезагрузка или выход из сеанса. Блокировка срабатывает сразу, остальные действия — через задержку из поля ниже, чтобы Астра успела ответить.',
      outputs: CMD_OUT, defaults: { action: 'lock', delay: '1' },
      fields: [
        cmdField('action', 'Действие', 'select', {
          options: [
            ['lock', 'Заблокировать экран'],
            ['suspend', 'Спящий режим'],
            ['hibernate', 'Гибернация'],
            ['shutdown', 'Выключить компьютер'],
            ['reboot', 'Перезагрузить компьютер'],
            ['logout', 'Выйти из сеанса'],
          ],
        }),
        cmdField('delay', 'Задержка перед действием, сек (0–300)', 'number', {
          min: 0, max: 300, step: 1,
          hint: 'Для выключения, перезагрузки, сна, гибернации и выхода. Блокировка выполняется сразу; 0 — без задержки.',
        }),
      ],
    },
    system_time: {
      label: 'Системное время', icon: 'i-timer', group: 'Система', accent: 'system',
      desc: 'Читает системные часы в момент выполнения и сохраняет время в переменную (по умолчанию {{time_now}}). Дополнительно обновляет {{date}}, {{time}}, {{time_hour}} (0–23), {{time_minute}}, {{time_minutes}} (минут с начала суток), {{time_weekday}} (1 — понедельник … 7 — воскресенье), {{time_weekday_name}}, {{time_date}}, {{time_timestamp}} и {{time_period}} (ночь/утро/день/вечер). В условиях время можно сравнивать напрямую: {{time_now}} больше 22:00, а {{time_hour}} — как число.',
      outputs: CMD_OUT, defaults: { var: 'time_now', format: '%H:%M:%S' },
      fields: [
        cmdField('format', 'Формат времени', 'select', {
          options: [
            ['%H:%M:%S', 'Время (14:35:02)'],
            ['%H:%M', 'Часы и минуты (14:35)'],
            ['%d.%m.%Y %H:%M:%S', 'Дата и время (24.12.2026 14:35:02)'],
            ['%Y-%m-%d', 'Дата (2026-12-24)'],
            ['%d.%m.%Y', 'Дата по-русски (24.12.2026)'],
            ['%H:%M %d.%m.%Y', 'Время и дата (14:35 24.12.2026)'],
            ['unix', 'Unix timestamp'],
          ],
        }),
        cmdField('var', 'Сохранить в переменную', 'text', {
          placeholder: 'time_now',
          hint: 'Например, {{time_now}}. Помощники time_hour, time_minutes, time_weekday и другие обновляются всегда.',
        }),
      ],
    },

    volume: {
      label: 'Громкость', icon: 'i-headphones', group: 'Медиа', accent: 'media',
      desc: 'Управляет громкостью системы через pactl: задать процент, прибавить/убавить, выключить или прочитать.',
      outputs: CMD_OUT, defaults: { action: 'set', value: '50' },
      fields: [
        cmdField('action', 'Действие', 'select', { options: [['set', 'Установить'], ['up', 'Прибавить'], ['down', 'Убавить'], ['mute', 'Выключить звук'], ['unmute', 'Включить звук'], ['get', 'Показать громкость']] }),
        cmdField('value', 'Значение, % (для set / up / down)', 'text', { placeholder: '50' }),
      ],
    },
    media: {
      label: 'Медиа', icon: 'i-music', group: 'Медиа', accent: 'media',
      desc: 'Управляет активным плеером через playerctl: пауза/воспроизведение, следующий/предыдущий трек, стоп.',
      outputs: CMD_OUT, defaults: { action: 'play-pause' },
      fields: [cmdField('action', 'Действие', 'select', { options: [['play-pause', 'Пауза / играть'], ['play', 'Играть'], ['pause', 'Пауза'], ['next', 'Следующий трек'], ['previous', 'Предыдущий трек'], ['stop', 'Стоп']] })],
    },
    brightness: {
      label: 'Яркость', icon: 'i-sun', group: 'Медиа', accent: 'media',
      desc: 'Управляет яркостью экрана через brightnessctl: установить процент, прибавить или убавить.',
      outputs: CMD_OUT, defaults: { action: 'set', value: '50' },
      fields: [
        cmdField('action', 'Действие', 'select', { options: [['set', 'Установить'], ['up', 'Прибавить'], ['down', 'Убавить'], ['get', 'Показать яркость']] }),
        cmdField('value', 'Значение, %', 'text', { placeholder: '50' }),
      ],
    },

    set_variable: {
      label: 'Переменная', icon: 'i-text', group: 'Данные', accent: 'data',
      desc: 'Создаёт или меняет переменную. Потом её значение доступно как {{имя}}. В значении можно использовать другие переменные.',
      outputs: CMD_OUT, defaults: { name: 'my_var', value: '' },
      fields: [
        cmdField('name', 'Имя переменной', 'text', { placeholder: 'my_var' }),
        cmdField('value', 'Значение', 'textarea', { placeholder: 'Например: {{query}}' }),
      ],
    },
    text_transform: {
      label: 'Преобразовать текст', icon: 'i-text', group: 'Данные', accent: 'data',
      desc: 'Меняет регистр, обрезает пробелы, кодирует URL, заменяет по строке/регулярке, считает длину или достаёт поле из JSON. Результат сохраняется в переменную.',
      outputs: CMD_OUT, defaults: { op: 'trim', text: '', find: '', replace: '', path: '', var: 'text_result' },
      fields: [
        cmdField('op', 'Операция', 'select', { options: [['trim', 'Обрезать пробелы'], ['upper', 'ВЕРХНИЙ РЕГИСТР'], ['lower', 'нижний регистр'], ['urlencode', 'URL-кодировать'], ['replace', 'Заменить текст'], ['regex_replace', 'Заменить по regex'], ['length', 'Длина текста'], ['json_get', 'Достать из JSON']] }),
        cmdField('text', 'Исходный текст', 'textarea', { placeholder: '{{query}}' }),
        cmdField('find', 'Найти (для replace / regex)', 'text', { placeholder: 'что заменить' }),
        cmdField('replace', 'Заменить на', 'text', { placeholder: 'на что заменить' }),
        cmdField('path', 'Путь в JSON (для json_get)', 'text', { placeholder: 'data.items.0.name' }),
        cmdField('var', 'Сохранить результат в переменную', 'text', { placeholder: 'text_result' }),
      ],
    },
    file_read: {
      label: 'Прочитать файл', icon: 'i-upload', group: 'Данные', accent: 'data',
      desc: 'Читает текстовый файл (до 2 МБ). Содержимое сохраняется в переменную.',
      outputs: CMD_OUT, defaults: { path: '', var: 'file_content' },
      fields: [
        cmdField('path', 'Путь к файлу', 'text', { placeholder: '~/Documents/note.txt' }),
        cmdField('var', 'Переменная для содержимого', 'text', { placeholder: 'file_content' }),
      ],
    },
    file_write: {
      label: 'Записать файл', icon: 'i-download', group: 'Данные', accent: 'data',
      desc: 'Создаёт папки и записывает файл целиком (UTF-8). Путь файла попадёт в {{file}}.',
      outputs: CMD_OUT, defaults: { path: '', content: '' },
      fields: [
        cmdField('path', 'Путь к файлу', 'text', { placeholder: '~/Documents/Astra/note.txt' }),
        cmdField('content', 'Содержимое', 'textarea', { placeholder: 'Текст файла, можно с {{переменными}}' }),
      ],
    },
    file_append: {
      label: 'Дописать файл', icon: 'i-plus', group: 'Данные', accent: 'data',
      desc: 'Добавляет текст в конец файла, создавая папки и файл при необходимости. Удобно для заметок.',
      outputs: CMD_OUT, defaults: { path: '', content: '' },
      fields: [
        cmdField('path', 'Путь к файлу', 'text', { placeholder: '~/Documents/Astra/notes.md' }),
        cmdField('content', 'Что дописать', 'textarea', { placeholder: '\n## {{date}} {{time}}\n{{query}}\n' }),
      ],
    },
    http_request: {
      label: 'HTTP-запрос', icon: 'i-link', group: 'Данные', accent: 'data',
      desc: 'Локальный HTTP-запрос (GET/POST/PUT/PATCH/DELETE). Ответ попадёт в {{http_body}}, статус — в {{http_status}}. Подходит для локальных API и вебхуков.',
      outputs: CMD_OUT, defaults: { method: 'GET', url: '', headers: '', body: '', timeout: '15' },
      fields: [
        cmdField('method', 'Метод', 'select', { options: [['GET', 'GET'], ['POST', 'POST'], ['PUT', 'PUT'], ['PATCH', 'PATCH'], ['DELETE', 'DELETE']] }),
        cmdField('url', 'URL', 'text', { placeholder: 'http://127.0.0.1:8899/api/commands/list' }),
        cmdField('headers', 'Заголовки, JSON (необязательно)', 'textarea', { placeholder: '{"Authorization": "Bearer ..."}' }),
        cmdField('body', 'Тело запроса (необязательно)', 'textarea', { placeholder: '{"key": "value"}' }),
        cmdField('timeout', 'Таймаут, сек', 'number', { min: 1, max: 120, step: 1 }),
      ],
    },
    ai_prompt: {
      label: 'ИИ-запрос', icon: 'i-ai', group: 'ИИ', accent: 'ai',
      desc: 'Спрашивает выбранного ИИ-провайдера: Ollama Cloud, Groq API, OpenRouter, локальные Ollama или LM Studio. Если провайдер не выбран — используются настройки ассистента. Ответ сохраняется в переменную, а провайдер и модель — в {{ai_provider}} и {{ai_model}}.',
      outputs: CMD_OUT,
      defaults: { provider: '', model: '', system: '', prompt: '', timeout: '90', var: 'ai' },
      fields: [
        cmdField('provider', 'ИИ-провайдер', 'select', {
          options: () => cmdAiProviderOptions(),
          hint: 'Доступность и список моделей подтягиваются из настроек и ключей Астры. Пусто — как в настройках ассистента.',
        }),
        cmdField('model', 'Модель', 'datalist', {
          placeholder: 'Пусто — модель по умолчанию у провайдера',
          options: (config) => cmdAiModelOptions(config?.provider || ''),
          hint: 'Выбери модель из списка доступных или впиши название вручную.',
        }),
        cmdField('system', 'Системная роль (необязательно)', 'textarea', { placeholder: 'Отвечай кратко' }),
        cmdField('prompt', 'Запрос к модели', 'textarea', { placeholder: 'Придумай название для {{query}}' }),
        cmdField('timeout', 'Таймаут ответа, сек', 'number', { min: 1, max: 300, step: 1 }),
        cmdField('var', 'Сохранить ответ в переменную', 'text', { placeholder: 'ai' }),
      ],
    },
    agent_task: {
      label: 'Дать задачу агенту', icon: 'i-ai', group: 'ИИ', accent: 'ai',
      desc: 'Запускает задачу внешнему CLI-агенту через Agent Manager (OpenCode, Codex, Claude Code, Gemini или Mock). Сессия появляется во вкладке «AI Agents», где виден ход выполнения. Задача понимает переменные, например {{query}}. Агент запускается в фоне; ID сессии сохраняется в переменную.',
      outputs: CMD_OUT,
      defaults: {
        agent: 'opencode', provider: '', model: '', prompt: '',
        cwd: '', create_cwd: '0', permission_mode: '', var: 'agent_session',
      },
      fields: [
        cmdField('agent', 'Агент (ID)', 'text', {
          placeholder: 'opencode',
          hint: 'ID из вкладки AI Agents: opencode, codex, claude, gemini, mock или свой агент из agents.json.',
        }),
        cmdField('prompt', 'Задача агенту', 'textarea', {
          placeholder: 'Сделай сайт для продажи вантусов в текущей папке',
          hint: 'Подробный текст задачи. Можно использовать переменные: {{query}}.',
        }),
        cmdField('cwd', 'Рабочая папка (необязательно)', 'text', {
          placeholder: '~/AstraSandbox/мой-проект',
          hint: 'Пусто — папка по умолчанию из Agent Manager. Можно указать ~/… или путь относительно домашней папки.',
        }),
        cmdField('create_cwd', 'Если папки нет', 'select', {
          options: [['0', 'Не создавать'], ['1', 'Создать в разрешённой папке']],
        }),
        cmdField('provider', 'Провайдер (необязательно)', 'text', {
          placeholder: 'opencode',
          hint: 'Пусто — выбор, сохранённый для агента во вкладке AI Agents.',
        }),
        cmdField('model', 'Модель (необязательно)', 'text', {
          placeholder: 'deepseek-v4.1-flash-free',
          hint: 'Пусто — модель по умолчанию для выбранного провайдера.',
        }),
        cmdField('permission_mode', 'Режим разрешений', 'select', {
          options: [
            ['', 'Как в настройках агента'],
            ['ask', 'Спрашивать (ask)'],
            ['deny_delete', 'Без удаления (deny_delete)'],
            ['confirm_all', 'Всё с подтверждением (confirm_all)'],
            ['allow_all', 'Разрешать всё (allow_all)'],
          ],
          hint: 'allow_all снимает подтверждения агента — используй только осознанно.',
        }),
        cmdField('var', 'Переменная для ID сессии', 'text', {
          placeholder: 'agent_session',
          hint: 'ID сессии попадёт в {{agent_session}}, {{agent_session_id}}, статус — в {{agent_session_status}}.',
        }),
      ],
    },
  };

  const CMD_MENU_ORDER = ['События', 'Основное', 'Логика', 'Система', 'Медиа', 'Данные', 'MCP', 'ИИ'];

  /* ── MCP-блоки: по одному блоку на каждый установленный MCP ──── */
  let cmdMcpCatalog = [];
  let cmdMcpCatalogById = {};
  let cmdMcpState = { enabled: true, installed: {}, custom: [] };
  const cmdMcpActiveTypes = new Set();
  const cmdMcpKnownDefs = new Map();
  let cmdMcpSignature = '';
  let cmdMcpRefreshPromise = null;

  function cmdMcpBrandIcon(serviceId, fallback = 'i-mcp', preferred = '') {
    const icon = String(preferred || `ib-${String(serviceId || '')}`);
    return document.getElementById(icon) ? icon : fallback;
  }

  function cmdIconClass(name) {
    return String(name || '').startsWith('ib-') ? 'icon brand-icon' : 'icon';
  }

  function cmdMcpToolField(tools, emptyHint) {
    const list = Array.isArray(tools) ? tools : [];
    if (!list.length) {
      return cmdField('tool', 'Имя инструмента', 'text', {
        placeholder: 'tool_name',
        hint: emptyHint || 'Включи MCP-сервер в Мастерской — список инструментов появится после подключения.',
      });
    }
    const options = list.map((tool) => {
      const name = String(tool?.name || '');
      const title = String(tool?.title || '').trim();
      return [name, title && title !== name ? `${title} — ${name}` : name];
    });
    return cmdField('tool', 'Инструмент', 'select', {
      options,
      hint: 'Инструмент выбранного MCP-сервера.',
    });
  }

  function cmdMcpDefBase(serviceId, serviceName, tools, icon, description) {
    return {
      label: serviceName,
      icon,
      group: 'MCP',
      accent: 'mcp',
      desc: description,
      outputs: CMD_OUT,
      defaults: {
        service: serviceId,
        serviceName,
        tool: (tools[0] && tools[0].name) || '',
        args: '{}',
        var: 'mcp_result',
      },
      fields: [
        cmdMcpToolField(tools),
        cmdField('args', 'Аргументы, JSON-объект', 'textarea', {
          placeholder: '{"query": "{{query}}"}',
          hint: 'JSON-объект с аргументами инструмента. Понимает переменные: {"query": "{{query}}"}.',
        }),
        cmdField('var', 'Сохранить ответ в переменную', 'text', {
          placeholder: 'mcp_result',
          hint: 'Ответ MCP-инструмента попадёт в {{mcp_result}} и будет доступен следующим блокам.',
        }),
      ],
      mcpMeta: { kind: 'service', id: serviceId },
      mcpTools: tools.map((tool) => ({
        name: tool.name,
        title: tool.title || tool.name,
        description: tool.description || '',
        inputSchema: tool.inputSchema || { type: 'object', properties: {} },
      })),
    };
  }

  function cmdMcpServiceDef(service) {
    const tools = Array.isArray(service.tools) ? service.tools : [];
    return cmdMcpDefBase(
      service.id,
      service.name,
      tools,
      cmdMcpBrandIcon(service.id, 'i-mcp', service.icon),
      `MCP-сервис «${service.name}» (${service.category || 'MCP'}). Вызывает выбранный инструмент и сохраняет ответ в переменную. Сервис должен быть установлен и включён во вкладке MCP.`,
    );
  }

  function cmdMcpCustomType(id) {
    const safe = String(id || '').replace(/^custom-/, '').replace(/[^A-Za-z0-9_]/g, '_');
    return `mcp_custom_${safe}`;
  }

  function cmdMcpCustomDef(item) {
    const tools = Array.isArray(item.tools) ? item.tools : [];
    const def = cmdMcpDefBase(
      item.id,
      String(item.name || 'Свой MCP'),
      tools,
      'i-mcp',
      `Свой MCP-сервер «${item.name || 'Свой MCP'}» (${item.transport || 'stdio'}). Вызывает инструмент сервера и сохраняет ответ в переменную. Сервер должен быть включён и подключён в Мастерской.`,
    );
    def.mcpMeta = { kind: 'custom', id: item.id };
    return def;
  }

  function cmdMcpBuildDefs() {
    const defs = new Map();
    const installed = cmdMcpState && cmdMcpState.installed && typeof cmdMcpState.installed === 'object'
      ? cmdMcpState.installed : {};
    Object.keys(installed).forEach((sid) => {
      const service = cmdMcpCatalogById[sid];
      if (!service) return;
      defs.set(`mcp_${sid}`, cmdMcpServiceDef(service));
    });
    const custom = Array.isArray(cmdMcpState && cmdMcpState.custom) ? cmdMcpState.custom : [];
    custom.forEach((item) => {
      if (!item || !item.id) return;
      defs.set(cmdMcpCustomType(item.id), cmdMcpCustomDef(item));
    });
    return defs;
  }

  function cmdMcpApplySnapshot() {
    const sig = JSON.stringify({
      enabled: !!cmdMcpState.enabled,
      installed: Object.keys(cmdMcpState.installed || {}).map((sid) => {
        const service = cmdMcpCatalogById[sid];
        return [sid, service?.name || '', (service?.tools || []).map((tool) => [
          tool.name, tool.title || '', tool.description || '', tool.inputSchema || null,
        ])];
      }),
      custom: (cmdMcpState.custom || []).map((item) => [
        item.id, item.name || '', item.transport || '', !!item.enabled, item.status || '',
        (item.tools || []).map((tool) => [
          tool.name, tool.title || '', tool.description || '', tool.inputSchema || null,
        ]),
      ]),
    });
    if (sig === cmdMcpSignature) return;
    const next = cmdMcpBuildDefs();
    cmdMcpActiveTypes.forEach((type) => { delete CMD_BLOCKS[type]; });
    cmdMcpActiveTypes.clear();
    next.forEach((def, type) => {
      CMD_BLOCKS[type] = def;
      cmdMcpActiveTypes.add(type);
      cmdMcpKnownDefs.set(type, def);
    });
    cmdMcpSignature = sig;
    if (nodeMenu) cmdBuildNodeMenu();
    if (cmdDraft && cmdSelectedNodeId && commandInspector && !commandInspector.hidden) {
      const selected = cmdDraft.nodes.find((item) => item.id === cmdSelectedNodeId);
      if (selected && String(selected.type || '').startsWith('mcp_')
          && !commandInspector.contains(document.activeElement)) {
        cmdRenderInspector();
      }
    }
  }

  function cmdMcpApplyData(catalog, state) {
    if (Array.isArray(catalog)) {
      cmdMcpCatalog = catalog;
      cmdMcpCatalogById = Object.fromEntries(catalog.map((service) => [service.id, service]));
    }
    if (state && typeof state === 'object') {
      cmdMcpState = {
        enabled: state.enabled !== false,
        installed: state.installed && typeof state.installed === 'object' ? state.installed : {},
        custom: Array.isArray(state.custom) ? state.custom : [],
      };
    }
    cmdMcpApplySnapshot();
  }

  function cmdMcpRefresh() {
    if (cmdMcpRefreshPromise) return cmdMcpRefreshPromise;
    cmdMcpRefreshPromise = (async () => {
      try {
        const [catalogData, stateData] = await Promise.all([
          hwApi('/api/mcp/catalog'),
          hwApi('/api/mcp/state'),
        ]);
        if (catalogData && catalogData.ok !== false && Array.isArray(catalogData.services)) {
          cmdMcpApplyData(catalogData.services, null);
        }
        if (stateData && stateData.ok !== false) {
          cmdMcpApplyData(null, stateData);
        }
      } catch (err) {
        console.warn('[mcp blocks]', err);
      } finally {
        cmdMcpRefreshPromise = null;
      }
    })();
    return cmdMcpRefreshPromise;
  }

  window.addEventListener('astra:mcp-state', (event) => {
    const detail = event.detail || {};
    cmdMcpApplyData(detail.catalog || null, detail.state || null);
  });

  let cmdList = [];
  let cmdDraft = null;
  let cmdSelectedNodeId = null;
  let cmdSelectedEdgeId = null;
  let cmdHistory = [];
  let cmdHistoryIndex = -1;
  let cmdSaveTimer = 0;
  let cmdSaveChain = Promise.resolve();
  let cmdRunBusy = false;
  let cmdFlashStatus = new Map();
  let cmdPendingSource = null;
  let cmdConnect = null;
  let cmdDrag = null;
  let cmdZoom = 0.82;
  let cmdAutoFit = true;
  let cmdCollapsedGroups = new Set();
  try {
    const savedGroups = JSON.parse(localStorage.getItem(CMD_GROUPS_STORE) || '[]');
    if (Array.isArray(savedGroups)) cmdCollapsedGroups = new Set(savedGroups.map(String));
  } catch (e) { /* ignore */ }

  const cmdClone = (value) => JSON.parse(JSON.stringify(value));
  const cmdNewId = (prefix) => `${prefix}_${Date.now().toString(36)}${Math.random().toString(36).slice(2, 7)}`;
  const cmdClamp = (value, min, max) => Math.min(max, Math.max(min, value));
  const cmdS = (value) => String(value ?? '').replace(/\s+/g, ' ').trim();

  function cmdMcpFallbackDef(node) {
    const c = node?.config || {};
    const type = String(node?.type || '');
    const serviceId = String(c.service || '');
    const service = cmdMcpCatalogById[serviceId];
    if (service) {
      return {
        ...cmdMcpServiceDef(service),
        desc: `MCP-сервис «${service.name}» сейчас не установлен. Скачай его в Мастерской — блок снова появится в меню, а команда заработает после включения.`,
      };
    }
    const custom = type.startsWith('mcp_custom_') || serviceId.startsWith('custom-');
    const name = String(c.serviceName || (custom ? 'Свой MCP' : serviceId || 'MCP'));
    return {
      label: name,
      icon: custom ? 'i-mcp' : cmdMcpBrandIcon(serviceId, 'i-mcp', service?.icon),
      group: 'MCP',
      accent: 'mcp',
      desc: 'MCP-блок. Сервис сейчас не установлен или не добавлен — скачай или добавь его в Мастерской; команда заработает после включения.',
      outputs: CMD_OUT,
      defaults: {
        service: serviceId,
        serviceName: name,
        tool: String(c.tool || ''),
        args: '{}',
        var: 'mcp_result',
      },
      fields: [
        cmdField('service', 'ID MCP-сервиса', 'text', { placeholder: 'gmail' }),
        cmdField('tool', 'Имя инструмента', 'text', { placeholder: 'search_messages' }),
        cmdField('args', 'Аргументы, JSON-объект', 'textarea', { placeholder: '{"query": "{{query}}"}' }),
        cmdField('var', 'Сохранить ответ в переменную', 'text', { placeholder: 'mcp_result' }),
      ],
      mcpMeta: { kind: custom ? 'custom' : 'service', id: serviceId },
      mcpTools: [],
    };
  }

  function cmdBlockDef(node) {
    const type = String(node?.type || '');
    if (CMD_BLOCKS[type]) return CMD_BLOCKS[type];
    const known = cmdMcpKnownDefs.get(type);
    if (known) {
      return {
        ...known,
        desc: 'Этот MCP-сервис сейчас не установлен или удалён. Скачай или добавь его в Мастерской — блок снова появится в меню, а команда заработает после включения.',
      };
    }
    if (type.startsWith('mcp_')) return cmdMcpFallbackDef(node);
    return {
      label: node?.type || 'Блок', icon: 'i-cube', group: 'Другое', accent: 'system',
      desc: 'Тип блока не распознан этим редактором.', outputs: CMD_OUT, fields: [], defaults: {},
    };
  }

  function cmdBlockOutputs(node) {
    const def = cmdBlockDef(node);
    return def.outputs === undefined ? CMD_OUT : def.outputs;
  }

  function cmdPortLabel(node, port) {
    const out = cmdBlockOutputs(node).find((item) => item.port === port);
    return out ? out.label : port;
  }

  function cmdNodeSummary(node) {
    const c = node.config || {};
    const s = cmdS;
    if (String(node?.type || '').startsWith('mcp_')) {
      const tool = s(c.tool) || 'выбери инструмент';
      return `${tool} → {{${s(c.var) || 'mcp_result'}}}`;
    }
    switch (node.type) {
      case 'start': {
        const parts = [];
        const list = String(c.phrases || '').split(/\r?\n/).map((x) => x.trim()).filter(Boolean);
        if (list.length) parts.push(list.length > 1 ? `${list[0]} + ещё ${list.length - 1}` : list[0]);
        if (String(c.hotkey || '').trim()) parts.push(`клавиша ${String(c.hotkey).trim()}`);
        if (String(c.schedule_time || '').trim()) parts.push(`в ${String(c.schedule_time).trim()}`);
        if (Number(c.schedule_interval || 0) > 0) parts.push(`каждые ${Number(c.schedule_interval)} мин`);
        if (String(c.startup || '') === '1') parts.push('при старте');
        return parts.length ? parts.join(' · ') : 'Триггеры не заданы';
      }
      case 'log': return s(c.text) || 'Текст сообщения';
      case 'notify': return s(c.text) || s(c.title) || 'Уведомление';
      case 'condition': return `${s(c.left) || '…'} ${CMD_OP_SIGN[c.op] || '='} ${s(c.right)}`.trim();
      case 'repeat': return `${s(c.count) || '3'} раз(а) · итерация {{i}}`;
      case 'delay': return `Пауза ${s(c.seconds) || '1'} с`;
      case 'run_command': return s(c.command) || 'Выберите команду';
      case 'end': return s(c.note) || 'Завершить';
      case 'open_url': return s(c.url) || 'URL не указан';
      case 'open_app': return s(c.app) || 'Приложение не указано';
      case 'close_app': return s(c.app) || 'Окно не указано';
      case 'focus_window': return s(c.window) || 'Окно не указано';
      case 'type_text': return s(c.text) || 'Текст не указан';
      case 'key_press': return s(c.keys) || 'Клавиши не указаны';
      case 'run_shell': return s(c.command) || 'Команда не указана';
      case 'clipboard': return `${s(c.action) || 'set'}: ${s(c.text) || 'буфер обмена'}`;
      case 'screenshot': return s(c.path) || '~/Pictures/Astra/…';
      case 'workspace': return `Рабочий стол ${s(c.workspace) || '1'}`;
      case 'system_action': {
        const labels = {
          lock: 'Заблокировать экран', suspend: 'Спящий режим', hibernate: 'Гибернация',
          shutdown: 'Выключить компьютер', reboot: 'Перезагрузить компьютер', logout: 'Выйти из сеанса',
        };
        const act = s(c.action) || 'lock';
        const delay = Number(s(c.delay) || '0');
        return `${labels[act] || act}${act !== 'lock' && delay > 0 ? ` через ${delay} с` : ''}`;
      }
      case 'system_time': {
        const fmt = s(c.format) || '%H:%M:%S';
        return `${s(c.var) || 'time_now'} ← ${fmt === 'unix' ? 'Unix-время' : fmt}`;
      }
      case 'volume': {
        const act = s(c.action) || 'set';
        return `Громкость: ${act}${['set', 'up', 'down'].includes(act) ? ' · ' + (s(c.value) || '50') : ''}`;
      }
      case 'media': return `Медиа: ${s(c.action) || 'play-pause'}`;
      case 'brightness': {
        const act = s(c.action) || 'set';
        return `Яркость: ${act}${['set', 'up', 'down'].includes(act) ? ' ' + (s(c.value) || '50') : ''}`;
      }
      case 'set_variable': return `${s(c.name) || '…'} = ${s(c.value) || 'пусто'}`;
      case 'text_transform': return `${s(c.op) || 'trim'}: ${s(c.text) || '…'}`;
      case 'file_read': return s(c.path) || 'Путь не указан';
      case 'file_write':
      case 'file_append': return s(c.path) || 'Путь не указан';
      case 'http_request': return `${s(c.method) || 'GET'} ${s(c.url) || 'URL'}`;
      case 'ai_prompt': {
        const provider = s(c.provider) ? cmdAiProviderName(s(c.provider)) : 'как в настройках';
        const model = s(c.model);
        const task = s(c.prompt) || 'запрос';
        const text = `${provider}${model ? ` / ${model}` : ''}: ${task}`;
        return text.length > 100 ? `${text.slice(0, 100)}…` : text;
      }
      case 'agent_task': {
        const agent = s(c.agent) || 'opencode';
        const task = s(c.prompt) || 'задача не указана';
        return `${agent}: ${task.length > 90 ? `${task.slice(0, 90)}…` : task}`;
      }
      default: return s(c.text) || cmdBlockDef(node).label;
    }
  }

  function cmdNodeHtml(node) {
    const def = cmdBlockDef(node);
    const outputs = cmdBlockOutputs(node);
    const multi = outputs.length > 1;
    const summary = cmdNodeSummary(node);
    const status = cmdFlashStatus.get(node.id);
    const badge = status
      ? `<span class="flow-node-state${status === 'ok' ? '' : ' error'}">${status === 'ok' ? 'выполнен' : 'ошибка'}</span>`
      : '';
    const outHtml = outputs.map((out, index) => {
      const top = outputs.length === 1 ? 50 : (index === 0 ? 42 : 72);
      const label = multi
        ? `<span class="flow-port-label ${esc(out.port)}" style="top:${top}%">${esc(out.label)}</span>`
        : '';
      return `${label}<button class="flow-port out" type="button" data-direction="out" data-node-id="${esc(node.id)}" data-port="${esc(out.port)}" style="top:${top}%" title="Выход: ${esc(out.label)} — потяните к входу другого блока" aria-label="Выход: ${esc(out.label)}"></button>`;
    }).join('');
    const inHtml = node.type === 'start' ? '' : `<button class="flow-port in" type="button" data-direction="in" data-node-id="${esc(node.id)}" data-port="in" style="top:50%" title="Вход блока" aria-label="Вход блока"></button>`;
    const classes = [
      'flow-node', `node-${def.accent || 'system'}`,
      multi ? 'has-multi' : '',
      cmdSelectedNodeId === node.id ? 'selected' : '',
      status ? `is-${status}` : '',
    ].filter(Boolean).join(' ');
    return `<article class="${classes}" data-node-id="${esc(node.id)}" data-node-type="${esc(node.type)}" style="left:${Math.round(Number(node.x) || 0)}px;top:${Math.round(Number(node.y) || 0)}px" tabindex="0" title="${esc(summary)}">
      <div class="flow-node-head">
        <span class="flow-node-icon"><svg class="${cmdIconClass(def.icon || 'i-cube')}"><use href="#${esc(def.icon || 'i-cube')}"></use></svg></span>
        <span class="flow-node-title">${esc(def.label)}</span>
      </div>
      <div class="flow-node-main">${esc(summary)}</div>
      ${badge}${inHtml}${outHtml}
    </article>`;
  }

  function cmdCurve(p1, p2) {
    const dx = Math.max(46, Math.min(190, Math.abs(p2.x - p1.x) * 0.55));
    return `M ${p1.x.toFixed(1)} ${p1.y.toFixed(1)} C ${(p1.x + dx).toFixed(1)} ${p1.y.toFixed(1)}, ${(p2.x - dx).toFixed(1)} ${p2.y.toFixed(1)}, ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`;
  }

  function cmdPortPoint(node, direction, port) {
    const rect = workflowBoard.getBoundingClientRect();
    const scale = rect.width ? rect.width / CMD_BOARD_W : (cmdZoom || 1);
    const nx = Number(node.x) || 0;
    const ny = Number(node.y) || 0;
    const nodeEl = [...(flowNodeLayer?.querySelectorAll('.flow-node') || [])].find((el) => el.dataset.nodeId === node.id);
    if (nodeEl && scale > 0) {
      const portEl = [...nodeEl.querySelectorAll('.flow-port')].find((el) => el.dataset.direction === direction && (el.dataset.port || '') === port);
      if (portEl) {
        const r = portEl.getBoundingClientRect();
        if (r.width || r.height) {
          return {
            x: (r.left + r.width / 2 - rect.left) / scale,
            y: (r.top + r.height / 2 - rect.top) / scale,
          };
        }
      }
      return {
        x: nx + (direction === 'out' ? nodeEl.offsetWidth : 0),
        y: ny + 38,
      };
    }
    return { x: nx + (direction === 'out' ? CMD_NODE_W : 0), y: ny + 38 };
  }

  function cmdLinkMeta(port) {
    if (port === 'true') return { cls: 'flow-link flow-link-success', marker: 'flow-arrow-success' };
    if (port === 'false') return { cls: 'flow-link flow-link-alt', marker: 'flow-arrow-alt' };
    if (port === 'body') return { cls: 'flow-link flow-link-body', marker: 'flow-arrow-body' };
    if (port === 'done') return { cls: 'flow-link flow-link-done', marker: 'flow-arrow-done' };
    return { cls: 'flow-link', marker: 'flow-arrow' };
  }

  function updateConnectors() {
    if (!cmdDraft || !flowLinkLayer || !workflowBoard || !flowTempLink) return;
    if (!workflowBoard.offsetWidth) return;
    const ns = 'http://www.w3.org/2000/svg';
    while (flowLinkLayer.firstChild) flowLinkLayer.removeChild(flowLinkLayer.firstChild);
    (cmdDraft.edges || []).forEach((edge) => {
      const from = cmdDraft.nodes.find((n) => n.id === edge.from);
      const to = cmdDraft.nodes.find((n) => n.id === edge.to);
      if (!from || !to) return;
      const port = edge.fromPort || 'out';
      const p1 = cmdPortPoint(from, 'out', port);
      const p2 = cmdPortPoint(to, 'in', 'in');
      const d = cmdCurve(p1, p2);
      const meta = cmdLinkMeta(port);
      const path = document.createElementNS(ns, 'path');
      path.setAttribute('d', d);
      path.setAttribute('class', `${meta.cls}${cmdSelectedEdgeId === edge.id ? ' selected' : ''}`);
      path.setAttribute('marker-end', `url(#${meta.marker})`);
      path.dataset.edgeId = edge.id;
      const hit = document.createElementNS(ns, 'path');
      hit.setAttribute('d', d);
      hit.setAttribute('class', 'flow-link-hit');
      hit.dataset.edgeId = edge.id;
      const title = document.createElementNS(ns, 'title');
      title.textContent = `${cmdPortLabel(from, port)} → ${cmdBlockDef(to).label}. Нажмите, чтобы выделить связь`;
      hit.appendChild(title);
      flowLinkLayer.appendChild(path);
      flowLinkLayer.appendChild(hit);
    });
    if (cmdPendingSource && cmdConnect && cmdDraft) {
      const source = cmdDraft.nodes.find((n) => n.id === cmdPendingSource.nodeId);
      if (source) {
        const p1 = cmdPortPoint(source, 'out', cmdPendingSource.port);
        const rect = workflowBoard.getBoundingClientRect();
        const scale = rect.width ? rect.width / CMD_BOARD_W : (cmdZoom || 1);
        const p2 = {
          x: (cmdConnect.lastX - rect.left) / scale,
          y: (cmdConnect.lastY - rect.top) / scale,
        };
        flowTempLink.setAttribute('d', cmdCurve(p1, p2));
        flowTempLink.style.display = '';
      } else {
        flowTempLink.style.display = 'none';
      }
    } else {
      flowTempLink.style.display = 'none';
    }
  }

  function cmdUpdateGraphInfo() {
    if (!cmdGraphInfo) return;
    cmdGraphInfo.textContent = cmdDraft
      ? `${(cmdDraft.nodes || []).length} блоков · ${(cmdDraft.edges || []).length} связей`
      : '';
  }

  function cmdUpdateHistoryButtons() {
    const undo = $('#cmdUndo');
    const redo = $('#cmdRedo');
    if (undo) undo.disabled = cmdHistoryIndex <= 0;
    if (redo) redo.disabled = cmdHistoryIndex < 0 || cmdHistoryIndex >= cmdHistory.length - 1;
  }

  function cmdUpdateNodeSelection() {
    flowNodeLayer?.querySelectorAll('.flow-node').forEach((el) => {
      el.classList.toggle('selected', el.dataset.nodeId === cmdSelectedNodeId);
    });
  }

  function cmdUpdatePortState() {
    const pending = !!cmdPendingSource;
    workflowBoard?.classList.toggle('is-connecting', pending);
    flowNodeLayer?.querySelectorAll('.flow-port').forEach((port) => {
      const on = pending
        && port.dataset.direction === 'out'
        && port.dataset.nodeId === cmdPendingSource.nodeId
        && port.dataset.port === cmdPendingSource.port;
      port.classList.toggle('is-pending', on);
    });
    if (!pending && flowTempLink) flowTempLink.style.display = 'none';
  }

  function cmdRenderGraph() {
    if (!flowNodeLayer) return;
    if (!cmdDraft) {
      flowNodeLayer.innerHTML = '';
      flowLinkLayer?.replaceChildren();
      if (flowTempLink) flowTempLink.style.display = 'none';
      if (flowEmpty) { flowEmpty.hidden = true; flowEmpty.textContent = ''; }
      cmdUpdateGraphInfo();
      cmdUpdateHistoryButtons();
      cmdUpdatePortState();
      return;
    }
    flowNodeLayer.innerHTML = (cmdDraft.nodes || []).map(cmdNodeHtml).join('');
    if (flowEmpty) {
      flowEmpty.hidden = (cmdDraft.nodes || []).length > 0;
      flowEmpty.textContent = 'В команде пока нет блоков — нажмите «Блоки» и добавьте первый.';
    }
    updateConnectors();
    cmdUpdatePortState();
    cmdUpdateGraphInfo();
    cmdUpdateHistoryButtons();
  }

  function cmdUpdateNodeElement(node) {
    if (!node || !flowNodeLayer) return;
    const el = [...flowNodeLayer.querySelectorAll('.flow-node')].find((item) => item.dataset.nodeId === node.id);
    if (!el) return;
    const tmp = document.createElement('div');
    tmp.innerHTML = cmdNodeHtml(node);
    const fresh = tmp.firstElementChild;
    if (fresh) {
      el.replaceWith(fresh);
      updateConnectors();
    }
  }

  const CMD_HOTKEY_CODES = {
    Space: 'space', Enter: 'Return', NumpadEnter: 'KP_Enter', Tab: 'Tab',
    Backspace: 'BackSpace', Delete: 'Delete', Escape: 'Escape',
    ArrowLeft: 'Left', ArrowRight: 'Right', ArrowUp: 'Up', ArrowDown: 'Down',
    Home: 'Home', End: 'End', PageUp: 'Page_Up', PageDown: 'Page_Down', Insert: 'Insert',
    Minus: 'minus', Equal: 'equal', Comma: 'comma', Period: 'period', Slash: 'slash',
    Backslash: 'backslash', Semicolon: 'semicolon', Quote: 'apostrophe', Backquote: 'grave',
    BracketLeft: 'bracketleft', BracketRight: 'bracketright',
    NumpadAdd: 'KP_Add', NumpadSubtract: 'KP_Subtract', NumpadMultiply: 'KP_Multiply',
    NumpadDivide: 'KP_Divide', NumpadDecimal: 'KP_Decimal',
    PrintScreen: 'Print', ContextMenu: 'Menu', Pause: 'Pause',
    CapsLock: 'Caps_Lock', NumLock: 'Num_Lock', ScrollLock: 'Scroll_Lock',
  };

  function cmdHotkeyKeyFromEvent(event) {
    const code = event.code || '';
    if (/^Key[A-Z]$/.test(code)) return code.slice(3);
    if (/^Digit[0-9]$/.test(code)) return code.slice(5);
    if (/^F([1-9]|1[0-9]|2[0-4])$/.test(code)) return code;
    if (/^Numpad[0-9]$/.test(code)) return `KP_${code.slice(6)}`;
    if (CMD_HOTKEY_CODES[code]) return CMD_HOTKEY_CODES[code];
    return '';
  }

  function cmdFieldHtml(field, value, config = {}) {
    const val = value === undefined || value === null ? (field.default ?? '') : value;
    const placeholder = field.placeholder ? ` placeholder="${esc(field.placeholder)}"` : '';
    const fieldOptions = () => {
      const raw = typeof field.options === 'function'
        ? field.options(config || {})
        : (field.options || []);
      return Array.isArray(raw) ? raw : [];
    };
    let control = '';
    if (field.type === 'textarea') {
      control = `<textarea class="ci-textarea" rows="3" data-cmd-field="${esc(field.key)}" spellcheck="false" autocomplete="off"${placeholder}>${esc(String(val))}</textarea>`;
    } else if (field.type === 'select') {
      let optionList = fieldOptions();
      const hasValue = optionList.some((opt) => String(Array.isArray(opt) ? opt[0] : opt) === String(val));
      if (val !== '' && val !== undefined && val !== null && !hasValue) {
        optionList = [[String(val), String(val)], ...optionList];
      }
      const options = optionList.map((opt) => {
        const v = Array.isArray(opt) ? opt[0] : opt;
        const label = Array.isArray(opt) ? opt[1] : opt;
        return `<option value="${esc(String(v))}"${String(val) === String(v) ? ' selected' : ''}>${esc(String(label))}</option>`;
      }).join('');
      control = `<select class="ci-select" data-cmd-field="${esc(field.key)}">${options}</select>`;
    } else if (field.type === 'datalist') {
      const listId = `cmd-dl-${String(field.key || 'list').replace(/[^\w-]/g, '')}`;
      const options = fieldOptions().map((opt) => {
        const v = Array.isArray(opt) ? opt[0] : opt;
        return `<option value="${esc(String(v))}"></option>`;
      }).join('');
      control = `<input class="ci-input" type="text" data-cmd-field="${esc(field.key)}" value="${esc(String(val))}" autocomplete="off" spellcheck="false" list="${listId}"${placeholder}><datalist id="${listId}">${options}</datalist>`;
    } else if (field.type === 'hotkey') {
      control = `<input class="ci-input ci-hotkey" type="text" data-cmd-field="${esc(field.key)}" data-hotkey-capture="1" value="${esc(String(val))}" autocomplete="off" spellcheck="false" readonly${placeholder}>`;
    } else {
      const type = field.type === 'number' ? 'number' : field.type === 'time' ? 'time' : 'text';
      const extra = type === 'number'
        ? `${field.min !== undefined ? ` min="${esc(String(field.min))}"` : ''}${field.max !== undefined ? ` max="${esc(String(field.max))}"` : ''}${field.step !== undefined ? ` step="${esc(String(field.step))}"` : ''}`
        : '';
      control = `<input class="ci-input" type="${type}" data-cmd-field="${esc(field.key)}" value="${esc(String(val))}" autocomplete="off"${placeholder}${extra}>`;
    }
    return `<label class="ci-field">
      <span class="ci-field-label">${esc(field.label)}</span>
      ${control}
      ${field.hint ? `<span class="ci-field-hint">${esc(field.hint)}</span>` : ''}
    </label>`;
  }

  function cmdMcpSchemaHtml(schema) {
    const safe = schema && typeof schema === 'object' ? schema : {};
    const props = safe.properties && typeof safe.properties === 'object' ? safe.properties : {};
    const required = new Set(Array.isArray(safe.required) ? safe.required.map(String) : []);
    const entries = Object.entries(props);
    if (!entries.length) {
      return '<p class="ci-mcp-empty">Параметров нет — оставь аргументы как <code>{}</code>.</p>';
    }
    return `<ul class="ci-mcp-params">${entries.map(([key, prop]) => {
      const p = prop && typeof prop === 'object' ? prop : {};
      let type = String(p.type || 'any');
      if (type === 'array' && p.items && typeof p.items === 'object') {
        type = `array<${String(p.items.type || 'any')}>`;
      }
      const desc = String(p.description || '').trim();
      return `<li><div class="ci-mcp-param-head"><code>${esc(key)}</code>${required.has(key) ? '<span class="ci-mcp-req">обязательный</span>' : '<span class="ci-mcp-opt">необязательно</span>'}<span class="ci-mcp-type">${esc(type)}</span></div>${desc ? `<div class="ci-mcp-param-desc">${esc(desc)}</div>` : ''}</li>`;
    }).join('')}</ul>`;
  }

  function cmdMcpStatusNote(meta) {
    if (!meta || !meta.id) return { text: '', warn: false };
    if (meta.kind === 'service') {
      const info = cmdMcpState.installed && cmdMcpState.installed[meta.id];
      if (!info) return { text: 'Сервис не установлен — скачай его в Мастерской.', warn: true };
      if (!cmdMcpState.enabled) return { text: 'MCP выключен общим переключателем.', warn: true };
      if (!info.enabled) return { text: 'Сервис выключен во вкладке MCP — включи его перед запуском команды.', warn: true };
      if (info.status === 'needs_auth') return { text: info.detail || 'Нужен доступ: заполни ключи во вкладке MCP.', warn: true };
      if (info.status === 'error') return { text: info.detail || 'Ошибка подключения MCP-сервера.', warn: true };
      if (info.status === 'connected') return { text: info.detail || 'MCP-сервер подключён.', warn: false };
      return { text: info.detail || '', warn: false };
    }
    const item = (cmdMcpState.custom || []).find((entry) => entry.id === meta.id);
    if (!item) return { text: 'Свой MCP-сервер не найден в Мастерской.', warn: true };
    if (!cmdMcpState.enabled) return { text: 'MCP выключен общим переключателем.', warn: true };
    if (!item.enabled) return { text: 'Свой MCP-сервер выключен в Мастерской.', warn: true };
    if (item.status === 'error') return { text: item.detail || 'Ошибка подключения своего MCP-сервера.', warn: true };
    return { text: item.detail || '', warn: false };
  }

  function cmdMcpInfoHtml(node, def) {
    const meta = def && def.mcpMeta;
    if (!meta) return '';
    const c = node.config || {};
    const tools = Array.isArray(def.mcpTools) ? def.mcpTools : [];
    const toolName = String(c.tool || '').trim();
    const tool = tools.find((entry) => entry.name === toolName);
    const status = cmdMcpStatusNote(meta);
    const statusHtml = status.text
      ? `<div class="ci-mcp-status${status.warn ? ' is-warn' : ''}">${esc(status.text)}</div>` : '';
    if (!tool) {
      return `<div class="ci-mcp-info">${statusHtml}<p class="ci-mcp-empty">${tools.length
        ? 'Выбери инструмент в поле выше — здесь появятся его описание и параметры.'
        : 'Инструменты появятся после подключения MCP-сервера в Мастерской.'}</p></div>`;
    }
    return `<div class="ci-mcp-info">
      ${statusHtml}
      <div class="ci-mcp-tool"><b>${esc(tool.title || tool.name)}</b><code>${esc(tool.name)}</code></div>
      ${tool.description ? `<p class="ci-mcp-desc">${esc(tool.description)}</p>` : ''}
      <div class="ci-mcp-params-title">Параметры инструмента</div>
      ${cmdMcpSchemaHtml(tool.inputSchema)}
    </div>`;
  }

  function cmdRenderInspector() {
    if (!commandInspector) return;
    if (cmdDraft && cmdSelectedEdgeId) {
      const edge = (cmdDraft.edges || []).find((item) => item.id === cmdSelectedEdgeId);
      if (edge) {
        const from = (cmdDraft.nodes || []).find((n) => n.id === edge.from);
        const to = (cmdDraft.nodes || []).find((n) => n.id === edge.to);
        const fromLabel = from ? cmdBlockDef(from).label : edge.from;
        const toLabel = to ? cmdBlockDef(to).label : edge.to;
        const port = edge.fromPort || 'out';
        const portLabel = from ? cmdPortLabel(from, port) : port;
        commandInspector.hidden = false;
        commandInspector.innerHTML = `<div class="ci-head">
          <span class="ci-icon"><svg class="icon"><use href="#i-link"></use></svg></span>
          <div class="ci-titles"><div class="ci-title">Связь</div><div class="ci-sub">${esc(fromLabel)} → ${esc(toLabel)}</div></div>
          <button class="ci-close" type="button" data-ci-close title="Закрыть" aria-label="Закрыть"><svg class="icon"><use href="#i-x"></use></svg></button>
        </div>
        <div class="ci-desc">Выход <b>«${esc(portLabel)}»</b> блока «${esc(fromLabel)}» ведёт во вход блока «${esc(toLabel)}».</div>
        <div class="ci-note">Связь можно выделить кликом. Нажмите <code>Delete</code> или кнопку ниже, чтобы удалить её. Чтобы заменить — потяните новую связь из того же выхода.</div>
        <div class="ci-actions"><button class="ci-delete" type="button" data-ci-delete-edge="${esc(edge.id)}"><svg class="icon"><use href="#i-trash"></use></svg><span>Удалить связь</span></button></div>`;
        return;
      }
      cmdSelectedEdgeId = null;
    }
    const node = cmdDraft && (cmdDraft.nodes || []).find((n) => n.id === cmdSelectedNodeId);
    if (!node) {
      commandInspector.hidden = true;
      commandInspector.innerHTML = '';
      return;
    }
    const def = cmdBlockDef(node);
    if (!node.config || typeof node.config !== 'object') node.config = {};
    Object.entries(def.defaults || {}).forEach(([key, val]) => {
      if (node.config[key] === undefined) node.config[key] = val;
    });
    commandInspector.hidden = false;
    commandInspector.innerHTML = `<div class="ci-head">
      <span class="ci-icon"><svg class="${cmdIconClass(def.icon || 'i-cube')}"><use href="#${esc(def.icon || 'i-cube')}"></use></svg></span>
      <div class="ci-titles"><div class="ci-title">${esc(def.label || node.type)}</div><div class="ci-sub">${esc(def.group || 'Блок')} · ${esc(node.type)}</div></div>
      <button class="ci-close" type="button" data-ci-close title="Закрыть" aria-label="Закрыть"><svg class="icon"><use href="#i-x"></use></svg></button>
    </div>
    ${def.desc ? `<div class="ci-desc">${esc(def.desc)}</div>` : ''}
    <div class="ci-fields">${(def.fields || []).map((field) => cmdFieldHtml(field, node.config[field.key], node.config)).join('')}</div>
    ${cmdMcpInfoHtml(node, def)}
    <div class="ci-note">Вставляйте переменные: <code>{{name}}</code>, <code>{{query}}</code>. Фильтры: <code>{{name|urlencode}}</code>, <code>|upper</code>, <code>|lower</code>, <code>|trim</code>, <code>|json</code>. Встроенные: <code>{{date}}</code>, <code>{{time}}</code>, <code>{{time_hour}}</code>, <code>{{time_minutes}}</code>, <code>{{time_weekday}}</code>, <code>{{time_period}}</code>, <code>{{timestamp}}</code>.</div>
    <div class="ci-actions"><button class="ci-delete" type="button" data-ci-delete-node="${esc(node.id)}"><svg class="icon"><use href="#i-trash"></use></svg><span>Удалить блок</span></button></div>`;
  }

  function cmdSelectNode(id) {
    if (cmdSelectedNodeId === id && !cmdSelectedEdgeId) {
      if (commandInspector?.hidden) cmdRenderInspector();
      return;
    }
    cmdSelectedNodeId = id;
    cmdSelectedEdgeId = null;
    cmdPendingSource = null;
    cmdConnect = null;
    cmdUpdatePortState();
    cmdUpdateNodeSelection();
    updateConnectors();
    cmdRenderInspector();
  }

  function cmdSelectEdge(id) {
    if (!id) return;
    cmdSelectedNodeId = null;
    cmdSelectedEdgeId = id;
    cmdPendingSource = null;
    cmdConnect = null;
    cmdUpdatePortState();
    cmdUpdateNodeSelection();
    updateConnectors();
    cmdRenderInspector();
  }

  function cmdClearSelection() {
    cmdSelectedNodeId = null;
    cmdSelectedEdgeId = null;
    cmdPendingSource = null;
    cmdConnect = null;
    if (flowTempLink) flowTempLink.style.display = 'none';
    cmdUpdatePortState();
    cmdUpdateNodeSelection();
    updateConnectors();
    cmdRenderInspector();
  }

  function cmdSnapshot() {
    return JSON.stringify({ nodes: cmdDraft.nodes || [], edges: cmdDraft.edges || [] });
  }

  function cmdResetHistory() {
    cmdHistory = cmdDraft ? [cmdSnapshot()] : [];
    cmdHistoryIndex = cmdHistory.length ? 0 : -1;
    cmdUpdateHistoryButtons();
  }

  function cmdPushHistory() {
    if (!cmdDraft) return;
    const snap = cmdSnapshot();
    if (cmdHistory[cmdHistoryIndex] === snap) {
      cmdUpdateHistoryButtons();
      return;
    }
    cmdHistory = cmdHistory.slice(0, cmdHistoryIndex + 1);
    cmdHistory.push(snap);
    if (cmdHistory.length > 60) cmdHistory.shift();
    cmdHistoryIndex = cmdHistory.length - 1;
    cmdUpdateHistoryButtons();
  }

  function cmdRestoreSnapshot(snap) {
    if (!cmdDraft) return;
    try {
      const data = JSON.parse(snap);
      cmdDraft.nodes = Array.isArray(data.nodes) ? data.nodes : [];
      cmdDraft.edges = Array.isArray(data.edges) ? data.edges : [];
    } catch (e) { return; }
    if (cmdSelectedNodeId && !cmdDraft.nodes.some((n) => n.id === cmdSelectedNodeId)) cmdSelectedNodeId = null;
    if (cmdSelectedEdgeId && !cmdDraft.edges.some((e) => e.id === cmdSelectedEdgeId)) cmdSelectedEdgeId = null;
    cmdPendingSource = null;
    cmdConnect = null;
    cmdFlashStatus.clear();
    cmdRenderGraph();
    cmdRenderInspector();
    cmdQueueSave();
  }

  function cmdUndo() {
    if (cmdHistoryIndex <= 0) return;
    cmdHistoryIndex -= 1;
    cmdUpdateHistoryButtons();
    cmdRestoreSnapshot(cmdHistory[cmdHistoryIndex]);
    toast('Действие отменено');
  }

  function cmdRedo() {
    if (cmdHistoryIndex >= cmdHistory.length - 1) return;
    cmdHistoryIndex += 1;
    cmdUpdateHistoryButtons();
    cmdRestoreSnapshot(cmdHistory[cmdHistoryIndex]);
    toast('Действие повторено');
  }

  function cmdCommandTriggers(cmd) {
    const out = [];
    ((cmd && cmd.nodes) || []).forEach((node) => {
      if (node.type !== 'start') return;
      String((node.config || {}).phrases || '').split(/\r?\n/).forEach((line) => {
        const phrase = line.trim();
        if (phrase && !out.includes(phrase)) out.push(phrase);
      });
    });
    return out;
  }

  function cmdRenderList() {
    if (!commandGroups) return;
    const query = (commandSearch?.value || '').trim().toLowerCase();
    const groups = new Map();
    cmdList.forEach((cmd) => {
      const haystack = [cmd.name, cmd.group, cmd.description, ...cmdCommandTriggers(cmd)].join(' ').toLowerCase();
      if (query && !haystack.includes(query)) return;
      const group = cmd.group || 'Без группы';
      if (!groups.has(group)) groups.set(group, []);
      groups.get(group).push(cmd);
    });
    if (!groups.size) {
      commandGroups.innerHTML = `<div class="commands-empty">${query ? 'Команды не найдены' : 'Команд пока нет — нажмите «+», чтобы создать'}</div>`;
      return;
    }
    const order = [...groups.keys()].sort((a, b) => {
      if (a === 'Без группы') return 1;
      if (b === 'Без группы') return -1;
      return a.localeCompare(b, 'ru');
    });
    commandGroups.innerHTML = order.map((group) => {
      const items = groups.get(group);
      const collapsed = cmdCollapsedGroups.has(group);
      const rows = items.map((cmd) => {
        const active = cmdDraft && cmdDraft.id === cmd.id;
        const trig = cmdCommandTriggers(cmd).length;
        const blocks = (cmd.nodes || []).length;
        return `<div class="command-item${active ? ' active' : ''}" data-command-id="${esc(cmd.id)}">
          <button class="command-select" type="button" data-command-id="${esc(cmd.id)}" title="${esc(cmd.description || cmd.name || '')}">
            <span class="command-name">${esc(cmd.name || 'Без названия')}</span>
            <span class="command-meta">${trig} триг. / ${blocks} блок.</span>
          </button>
          <button class="cmd-toggle${cmd.enabled ? ' active' : ''}" type="button" role="switch" aria-checked="${cmd.enabled ? 'true' : 'false'}" title="${cmd.enabled ? 'Выключить команду' : 'Включить команду'}" aria-label="${cmd.enabled ? 'Выключить' : 'Включить'} команду «${esc(cmd.name || '')}»"><span></span></button>
        </div>`;
      }).join('');
      return `<section class="command-group${collapsed ? ' collapsed' : ''}" data-group="${esc(group)}">
        <button class="command-group-head" type="button" aria-expanded="${collapsed ? 'false' : 'true'}">
          <svg class="icon group-chevron"><use href="#i-chevron-down"></use></svg>
          <span>${esc(group)}</span>
          <span class="group-count">${items.length}</span>
        </button>
        <div class="command-list">${rows}</div>
      </section>`;
    }).join('');
  }

  function cmdSaveCommand(cmd) {
    if (!cmd) return Promise.resolve(null);
    const snapshot = cmdClone(cmd);
    cmdSaveChain = cmdSaveChain.then(async () => {
      const res = await hwApi('/api/commands/save', 'POST', { command: snapshot });
      if (!res || !res.ok) {
        toast('Не удалось сохранить команду');
        return null;
      }
      if (res.command && res.command.updatedAt && cmd.id === snapshot.id) cmd.updatedAt = res.command.updatedAt;
      const hk = res.hotkeys || {};
      const hkError = hk.errors && hk.errors[snapshot.id];
      if (hkError) {
        toast(`Хоткей не назначен: ${hkError}`);
      } else if (hk.ok === false && (snapshot.nodes || []).some((n) => n.type === 'start' && String(n.config?.hotkey || '').trim())) {
        toast(`Хоткей не назначен: ${hk.error || 'Hyprland недоступен'}`);
      }
      return res;
    }).catch((err) => {
      console.error('[commands save]', err);
      return null;
    });
    return cmdSaveChain;
  }

  function cmdQueueSave() {
    if (!cmdDraft) return;
    clearTimeout(cmdSaveTimer);
    const cmd = cmdDraft;
    cmdSaveTimer = setTimeout(() => {
      cmdSaveTimer = 0;
      cmdSaveCommand(cmd);
    }, 320);
  }

  function cmdCommitAndSave() {
    if (!cmdDraft) return;
    if (cmdSaveTimer) {
      clearTimeout(cmdSaveTimer);
      cmdSaveTimer = 0;
    }
    cmdSaveCommand(cmdDraft);
  }

  function cmdWorldBounds() {
    const nodes = cmdDraft?.nodes || [];
    let minX = 0;
    let minY = 0;
    let maxX = CMD_BOARD_W;
    let maxY = CMD_BOARD_H;
    nodes.forEach((node) => {
      const x = Number(node?.x) || 0;
      const y = Number(node?.y) || 0;
      if (x < 0) minX = Math.min(minX, x - CMD_WORLD_PAD);
      if (y < 0) minY = Math.min(minY, y - CMD_WORLD_PAD);
      if (x + CMD_NODE_W > CMD_BOARD_W) maxX = Math.max(maxX, x + CMD_NODE_W + CMD_WORLD_PAD);
      if (y + CMD_NODE_H > CMD_BOARD_H) maxY = Math.max(maxY, y + CMD_NODE_H + CMD_WORLD_PAD);
    });
    return { minX, minY, maxX, maxY, width: maxX - minX, height: maxY - minY };
  }

  function cmdUpdateViewport() {
    if (!workflowViewport || !workflowBoard) return;
    const scale = Math.max(0.3, Math.min(1.4, cmdZoom || 0.82));
    const bounds = cmdWorldBounds();
    workflowViewport.style.width = `${Math.round(bounds.width * scale)}px`;
    workflowViewport.style.height = `${Math.round(bounds.height * scale)}px`;
    workflowBoard.style.width = `${CMD_BOARD_W}px`;
    workflowBoard.style.height = `${CMD_BOARD_H}px`;
    // Если блоки ушли левее/выше нуля, сдвигаем поле так, чтобы они
    // оставались доступны прокруткой, а не обрезались невидимой рамкой.
    workflowBoard.style.left = `${Math.round(-bounds.minX * scale)}px`;
    workflowBoard.style.top = `${Math.round(-bounds.minY * scale)}px`;
    workflowBoard.style.transform = `scale(${scale})`;
    requestAnimationFrame(updateConnectors);
  }

  function cmdFitView() {
    if (!commandsCanvas) return;
    const cw = commandsCanvas.clientWidth;
    const ch = commandsCanvas.clientHeight;
    if (cw > 80 && ch > 80) {
      const bounds = cmdWorldBounds();
      cmdZoom = Math.max(0.4, Math.min(1.02, (cw - 28) / bounds.width, (ch - 28) / bounds.height));
    } else {
      cmdZoom = 0.82;
    }
    cmdAutoFit = true;
    cmdUpdateViewport();
  }

  function cmdSetZoom(value) {
    cmdZoom = cmdClamp(value, 0.4, 1.4);
    cmdAutoFit = false;
    cmdUpdateViewport();
  }

  function cmdClearEditor() {
    cmdDraft = null;
    cmdDrag = null;
    cmdSetTrashReady(false);
    cmdSelectedNodeId = null;
    cmdSelectedEdgeId = null;
    cmdPendingSource = null;
    cmdConnect = null;
    cmdHistory = [];
    cmdHistoryIndex = -1;
    cmdFlashStatus.clear();
    if (commandName) commandName.value = '';
    cmdRenderGraph();
    if (flowEmpty) {
      flowEmpty.hidden = false;
      flowEmpty.textContent = 'Нет команд — создайте новую кнопкой «+» в списке слева.';
    }
    cmdRenderInspector();
    if (commandRunLog) commandRunLog.hidden = true;
    if (nodeMenu) nodeMenu.hidden = true;
    nodesButton?.setAttribute('aria-expanded', 'false');
  }

  function cmdSelectCommand(id, { fit = true } = {}) {
    const next = cmdList.find((cmd) => cmd.id === id);
    if (!next) return;
    if (cmdDraft && cmdDraft.id !== id) cmdCommitAndSave();
    cmdDraft = next;
    if (!Array.isArray(cmdDraft.nodes)) cmdDraft.nodes = [];
    if (!Array.isArray(cmdDraft.edges)) cmdDraft.edges = [];
    cmdSelectedNodeId = null;
    cmdSelectedEdgeId = null;
    cmdPendingSource = null;
    cmdConnect = null;
    cmdDrag = null;
    cmdSetTrashReady(false);
    cmdFlashStatus.clear();
    if (commandName) commandName.value = cmdDraft.name || '';
    if (commandRunLog) commandRunLog.hidden = true;
    if (nodeMenu) nodeMenu.hidden = true;
    nodesButton?.setAttribute('aria-expanded', 'false');
    cmdResetHistory();
    cmdRenderGraph();
    cmdRenderInspector();
    cmdRenderList();
    if (fit) cmdFitView();
    else cmdUpdateViewport();
    requestAnimationFrame(() => {
      if (cmdAutoFit) cmdFitView();
      updateConnectors();
    });
  }

  function cmdNextNodeSpot() {
    const nodes = cmdDraft?.nodes || [];
    const collides = (x, y) => nodes.some((n) => (
      Math.abs((Number(n.x) || 0) - x) < CMD_NODE_W + 18
      && Math.abs((Number(n.y) || 0) - y) < 104
    ));
    const inside = (x, y) => x >= 16 && y >= 16 && x + CMD_NODE_W <= CMD_BOARD_W - 16 && y + 104 <= CMD_BOARD_H - 16;
    const candidates = [];
    const selected = nodes.find((n) => n.id === cmdSelectedNodeId);
    if (selected) {
      const sx = Number(selected.x) || 0;
      const sy = Number(selected.y) || 0;
      candidates.push({ x: sx + 260, y: sy }, { x: sx, y: sy + 132 }, { x: sx - 260, y: sy });
    }
    for (let row = 0; row < 7; row += 1) {
      for (let col = 0; col < 6; col += 1) {
        candidates.push({ x: 46 + col * 242, y: 44 + row * 120 });
      }
    }
    const found = candidates.find((p) => inside(p.x, p.y) && !collides(p.x, p.y));
    if (found) return { x: Math.round(found.x), y: Math.round(found.y) };
    const last = nodes[nodes.length - 1];
    return {
      x: cmdClamp(Math.round((Number(last?.x) || 40) + 34), 8, CMD_BOARD_W - CMD_NODE_W - 8),
      y: cmdClamp(Math.round((Number(last?.y) || 40) + 34), 8, CMD_BOARD_H - 112),
    };
  }

  function cmdAddNode(type, at = null) {
    if (!cmdDraft) { toast('Сначала создайте или выберите команду'); return; }
    const def = CMD_BLOCKS[type];
    if (!def) return;
    const spot = at && Number.isFinite(Number(at.x)) && Number.isFinite(Number(at.y))
      ? { x: Math.round(Number(at.x)), y: Math.round(Number(at.y)) }
      : cmdNextNodeSpot();
    const node = {
      id: cmdNewId('n'), type, x: spot.x, y: spot.y,
      config: cmdClone(def.defaults || {}),
    };
    if (!Array.isArray(cmdDraft.nodes)) cmdDraft.nodes = [];
    cmdDraft.nodes.push(node);
    cmdFlashStatus.clear();
    cmdSelectedNodeId = node.id;
    cmdSelectedEdgeId = null;
    cmdPendingSource = null;
    cmdConnect = null;
    cmdPushHistory();
    cmdRenderGraph();
    cmdRenderInspector();
    cmdRenderList();
    cmdUpdateViewport();
    cmdQueueSave();
    if (nodeMenu) nodeMenu.hidden = true;
    nodesButton?.setAttribute('aria-expanded', 'false');
    toast(`Блок «${def.label}» добавлен`);
  }

  function cmdAddEdge(from, port, to) {
    if (!cmdDraft) return;
    if (!from || !to) return;
    if (from === to) { toast('Нельзя соединить блок с самим собой'); return; }
    const fromPort = port || 'out';
    const existing = cmdDraft.edges.findIndex((edge) => edge.from === from && (edge.fromPort || 'out') === fromPort);
    const replaced = existing >= 0;
    if (replaced) cmdDraft.edges.splice(existing, 1);
    const edge = { id: cmdNewId('e'), from, fromPort, to, toPort: 'in' };
    cmdDraft.edges.push(edge);
    cmdFlashStatus.clear();
    cmdPendingSource = null;
    cmdConnect = null;
    cmdSelectedNodeId = null;
    cmdSelectedEdgeId = edge.id;
    cmdPushHistory();
    cmdRenderGraph();
    cmdRenderInspector();
    cmdUpdatePortState();
    cmdQueueSave();
    toast(replaced ? 'Связь заменена' : 'Связь создана');
  }

  function cmdDeleteEdge(id) {
    if (!cmdDraft || !id) return;
    const before = cmdDraft.edges.length;
    cmdDraft.edges = cmdDraft.edges.filter((edge) => edge.id !== id);
    if (cmdDraft.edges.length === before) return;
    if (cmdSelectedEdgeId === id) cmdSelectedEdgeId = null;
    cmdPendingSource = null;
    cmdConnect = null;
    cmdFlashStatus.clear();
    cmdPushHistory();
    cmdRenderGraph();
    cmdRenderInspector();
    cmdQueueSave();
    toast('Связь удалена');
  }

  function cmdDeleteNode(id) {
    if (!cmdDraft || !id) return;
    const node = cmdDraft.nodes.find((n) => n.id === id);
    if (!node) return;
    cmdDraft.nodes = cmdDraft.nodes.filter((n) => n.id !== id);
    cmdDraft.edges = cmdDraft.edges.filter((edge) => edge.from !== id && edge.to !== id);
    if (cmdPendingSource?.nodeId === id) cmdPendingSource = null;
    if (cmdSelectedNodeId === id) cmdSelectedNodeId = null;
    if (cmdSelectedEdgeId && !cmdDraft.edges.some((edge) => edge.id === cmdSelectedEdgeId)) cmdSelectedEdgeId = null;
    cmdConnect = null;
    cmdFlashStatus.delete(id);
    cmdPushHistory();
    cmdRenderGraph();
    cmdRenderInspector();
    cmdRenderList();
    cmdQueueSave();
    toast('Блок удалён');
  }

  function cmdAutoLayout() {
    if (!cmdDraft || !cmdDraft.nodes.length) { toast('В команде нет блоков'); return; }
    const nodes = cmdDraft.nodes;
    const edges = cmdDraft.edges || [];
    const ids = new Set(nodes.map((n) => n.id));
    const start = nodes.find((n) => n.type === 'start')
      || nodes.find((n) => !edges.some((e) => e.to === n.id))
      || nodes[0];
    const depth = new Map([[start.id, 0]]);
    const queue = [start.id];
    let guard = 0;
    while (queue.length && guard < 2000) {
      guard += 1;
      const id = queue.shift();
      const d = depth.get(id) || 0;
      edges.forEach((edge) => {
        if (edge.from !== id || !ids.has(edge.to)) return;
        if (!depth.has(edge.to)) {
          depth.set(edge.to, d + 1);
          queue.push(edge.to);
        }
      });
    }
    let maxDepth = Math.max(0, ...depth.values());
    nodes.forEach((node) => {
      if (!depth.has(node.id)) {
        maxDepth += 1;
        depth.set(node.id, maxDepth);
      }
    });
    const layers = new Map();
    nodes.forEach((node) => {
      const d = depth.get(node.id);
      if (!layers.has(d)) layers.set(d, []);
      layers.get(d).push(node);
    });
    const sorted = [...layers.keys()].sort((a, b) => a - b);
    const maxLayer = Math.max(...sorted.map((d) => layers.get(d).length));
    const lastDepth = sorted[sorted.length - 1] || 0;
    const gx = Math.max(168, Math.min(256, Math.floor((CMD_BOARD_W - CMD_NODE_W - 84) / Math.max(1, lastDepth))));
    const gy = Math.min(132, Math.max(92, Math.floor((CMD_BOARD_H - 96) / Math.max(1, maxLayer))));
    sorted.forEach((d, di) => {
      const layer = layers.get(d);
      layer.sort((a, b) => (Number(a.y) || 0) - (Number(b.y) || 0));
      const startY = Math.max(36, Math.round((CMD_BOARD_H - 86 - (layer.length - 1) * gy) / 2));
      layer.forEach((node, index) => {
        node.x = Math.round(42 + di * gx);
        node.y = Math.round(cmdClamp(startY + index * gy, 18, CMD_BOARD_H - 110));
      });
    });
    cmdSelectedNodeId = null;
    cmdSelectedEdgeId = null;
    cmdFlashStatus.clear();
    cmdPushHistory();
    cmdRenderGraph();
    cmdRenderInspector();
    cmdQueueSave();
    toast('Блоки расставлены');
  }

  async function cmdRunActive() {
    if (!cmdDraft || cmdRunBusy) return;
    cmdRunBusy = true;
    const btn = $('#cmdRun');
    const label = btn?.querySelector('span');
    const oldLabel = label?.textContent || 'Запустить';
    if (btn) { btn.classList.add('is-running'); btn.disabled = true; }
    if (label) label.textContent = 'Выполняю…';
    try {
      if (cmdSaveTimer) {
        clearTimeout(cmdSaveTimer);
        cmdSaveTimer = 0;
      }
      await cmdSaveCommand(cmdDraft);
      const res = await hwApi('/api/commands/run', 'POST', { id: cmdDraft.id });
      if (!res) {
        toast('Сервер команд недоступен');
        return;
      }
      cmdShowRunResult(res);
      cmdFlashStatus = new Map();
      (res.steps || []).forEach((step) => {
        if (step && step.node) cmdFlashStatus.set(step.node, step.status === 'error' ? 'error' : 'ok');
      });
      cmdRenderGraph();
      cmdUpdateNodeSelection();
      toast(res.ok ? 'Команда выполнена' : `Ошибка: ${res.error || res.reply || 'не выполнено'}`);
    } finally {
      cmdRunBusy = false;
      if (btn) { btn.classList.remove('is-running'); btn.disabled = false; }
      if (label) label.textContent = oldLabel;
    }
  }

  function cmdShowRunResult(res) {
    const body = $('#cmdRunBody');
    const title = $('#cmdRunTitle');
    if (!commandRunLog || !body || !title) return;
    const ok = !!res.ok;
    commandRunLog.hidden = false;
    commandRunLog.classList.toggle('is-error', !ok);
    title.textContent = `${ok ? 'Готово' : 'Ошибка'} · ${res.command_name || cmdDraft?.name || 'Команда'}${res.duration_ms !== undefined ? ` · ${res.duration_ms} мс` : ''}`;
    const steps = Array.isArray(res.steps) ? res.steps : [];
    const reply = res.reply || res.error || (ok ? 'Готово.' : 'Не выполнено.');
    body.innerHTML = `<div class="crl-reply">${esc(reply)}</div>${steps.map((step, index) => `<div class="crl-step${step.status === 'error' ? ' is-error' : ''}">
      <span class="crl-num">${index + 1}</span>
      <span class="crl-type" title="${esc(step.title || step.type || '')}">${esc(step.title || step.type || 'Блок')}</span>
      <span class="crl-out" title="${esc(step.output || '')}">${esc(step.output || '')}</span>
      <span class="crl-ms">${esc(String(step.ms ?? 0))} мс</span>
    </div>`).join('')}`;
    body.scrollTop = 0;
  }

  function cmdBuildNodeMenu() {
    if (!nodeMenu) return;
    const grouped = new Map();
    Object.entries(CMD_BLOCKS).forEach(([type, def]) => {
      if (!grouped.has(def.group)) grouped.set(def.group, []);
      grouped.get(def.group).push([type, def]);
    });
    const groups = [...grouped.keys()].sort((a, b) => {
      const ia = CMD_MENU_ORDER.indexOf(a);
      const ib = CMD_MENU_ORDER.indexOf(b);
      return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
    });
    const total = Object.keys(CMD_BLOCKS).length;
    nodeMenu.innerHTML = `<div class="node-menu-title"><span>Добавить блок</span><span>${total} типов</span></div>${groups.map((group) => `<div class="node-menu-group">
      <div class="node-menu-cat">${esc(group)}</div>
      <div class="node-menu-grid">${grouped.get(group).map(([type, def]) => `<button class="node-menu-item" type="button" data-add-node="${esc(type)}" title="${esc(def.desc || def.label)}">
        <svg class="${cmdIconClass(def.icon || 'i-cube')}"><use href="#${esc(def.icon || 'i-cube')}"></use></svg><span>${esc(def.label)}</span>
      </button>`).join('')}</div>
    </div>`).join('')}`;
  }

  async function cmdNewCommand() {
    if (cmdDraft) cmdCommitAndSave();
    const now = Date.now();
    const cmd = {
      id: cmdNewId('cmd'),
      name: 'Новая команда',
      description: '',
      group: 'Без группы',
      enabled: true,
      nodes: [{ id: cmdNewId('n'), type: 'start', x: 80, y: 170, config: { phrases: '' } }],
      edges: [],
      createdAt: now,
      updatedAt: now,
    };
    const res = await hwApi('/api/commands/save', 'POST', { command: cmd });
    if (!res || !res.ok || !res.command) {
      toast('Не удалось создать команду');
      return;
    }
    cmdList.push(res.command);
    cmdRenderList();
    cmdSelectCommand(res.command.id);
    requestAnimationFrame(() => {
      commandName?.focus();
      commandName?.select?.();
    });
    toast('Новая команда создана');
  }

  async function cmdDeleteActive() {
    if (!cmdDraft) return;
    const name = cmdDraft.name || 'Без названия';
    const approved = await appConfirm({
      title: `Удалить команду «${name}»?`,
      text: 'Команда исчезнет из списка и перестанет запускаться. Это действие нельзя отменить.',
      confirmLabel: 'Удалить',
      cancelLabel: 'Отмена',
      danger: true,
      icon: 'i-trash',
    });
    if (!approved || !cmdDraft) return;
    const id = cmdDraft.id;
    const index = cmdList.findIndex((cmd) => cmd.id === id);
    if (cmdSaveTimer) { clearTimeout(cmdSaveTimer); cmdSaveTimer = 0; }
    // Дожидаемся уже начатых сохранений, чтобы отложенный POST не вернул
    // удалённую команду обратно на сервере.
    try { await cmdSaveChain; } catch (e) { /* ошибку уже показал cmdSaveCommand */ }
    const res = await hwApi('/api/commands/delete', 'POST', { id });
    if (!res || !res.ok) {
      toast('Не удалось удалить команду');
      return;
    }
    cmdList = Array.isArray(res.commands)
      ? res.commands
      : cmdList.filter((cmd) => cmd.id !== id);
    cmdDraft = null;
    cmdRenderList();
    if (cmdList.length) {
      const next = cmdList[Math.min(Math.max(0, index), cmdList.length - 1)];
      cmdSelectCommand(next.id);
    } else {
      cmdClearEditor();
    }
    toast('Команда удалена');
  }

  function cmdExportCommands() {
    if (cmdDraft) cmdQueueSave();
    const payload = { version: 1, exportedAt: new Date().toISOString(), commands: cmdList };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'astra-commands.json';
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1500);
    toast(`Экспортировано команд: ${cmdList.length}`);
  }

  async function cmdImportFile(file) {
    if (!file) return;
    try {
      const text = await file.text();
      const parsed = JSON.parse(text);
      const incoming = Array.isArray(parsed) ? parsed : (parsed && parsed.commands);
      if (!Array.isArray(incoming)) {
        toast('В файле нет списка commands');
        return;
      }
      if (cmdDraft) {
        if (cmdSaveTimer) { clearTimeout(cmdSaveTimer); cmdSaveTimer = 0; }
        await cmdSaveCommand(cmdDraft);
      }
      const res = await hwApi('/api/commands/import', 'POST', { commands: incoming, mode: 'merge' });
      if (!res || !res.ok) {
        toast(`Не удалось импортировать: ${(res && res.error) || 'ошибка сервера'}`);
        return;
      }
      const prevId = cmdDraft?.id || null;
      cmdDraft = null;
      cmdSelectedNodeId = null;
      cmdSelectedEdgeId = null;
      cmdFlashStatus.clear();
      cmdList = Array.isArray(res.commands) ? res.commands : [];
      const target = cmdList.find((cmd) => cmd.id === prevId) || cmdList.find((cmd) => cmd.enabled) || cmdList[0];
      if (target) cmdSelectCommand(target.id);
      else cmdClearEditor();
      cmdRenderList();
      toast(`Импортировано. Всего команд: ${cmdList.length}`);
    } catch (err) {
      toast(`Некорректный JSON: ${err.message || err}`);
    }
  }

  /* ── события списка и шапки ─────────────────────────────────── */
  commandGroups?.addEventListener('click', (event) => {
    const toggle = event.target.closest('.cmd-toggle');
    if (toggle) {
      event.stopPropagation();
      const item = toggle.closest('.command-item');
      const cmd = cmdList.find((c) => c.id === item?.dataset.commandId);
      if (!cmd) return;
      cmd.enabled = !cmd.enabled;
      cmdSaveCommand(cmd);
      cmdRenderList();
      toast(cmd.enabled ? `Команда «${cmd.name}» включена` : `Команда «${cmd.name}» выключена`);
      return;
    }
    const head = event.target.closest('.command-group-head');
    if (head) {
      const group = head.closest('.command-group')?.dataset.group;
      if (!group) return;
      if (cmdCollapsedGroups.has(group)) cmdCollapsedGroups.delete(group);
      else cmdCollapsedGroups.add(group);
      try { localStorage.setItem(CMD_GROUPS_STORE, JSON.stringify([...cmdCollapsedGroups])); } catch (e) { /* ignore */ }
      cmdRenderList();
      return;
    }
    const select = event.target.closest('.command-select');
    if (select) {
      const id = select.closest('.command-item')?.dataset.commandId;
      if (id && (!cmdDraft || cmdDraft.id !== id)) cmdSelectCommand(id);
    }
  });

  commandSearch?.addEventListener('input', cmdRenderList);

  commandName?.addEventListener('input', () => {
    if (!cmdDraft) return;
    cmdDraft.name = commandName.value.trim() || 'Без названия';
    cmdRenderList();
    cmdQueueSave();
  });
  commandName?.addEventListener('blur', () => {
    if (!cmdDraft) return;
    if (!commandName.value.trim()) {
      cmdDraft.name = 'Без названия';
      commandName.value = cmdDraft.name;
      cmdRenderList();
      cmdQueueSave();
    }
  });

  $('#cmdNew')?.addEventListener('click', cmdNewCommand);
  $('#cmdDelete')?.addEventListener('click', cmdDeleteActive);
  $('#cmdRun')?.addEventListener('click', cmdRunActive);
  $('#cmdRunClose')?.addEventListener('click', () => { if (commandRunLog) commandRunLog.hidden = true; });
  $('#cmdAutoLayout')?.addEventListener('click', cmdAutoLayout);
  $('#cmdUndo')?.addEventListener('click', cmdUndo);
  $('#cmdRedo')?.addEventListener('click', cmdRedo);

  $('#cmdExport')?.addEventListener('click', cmdExportCommands);
  $('#cmdImport')?.addEventListener('click', () => { $('#cmdImportFile')?.click(); });
  $('#cmdImportFile')?.addEventListener('change', (event) => {
    const input = event.target;
    const file = input.files && input.files[0];
    input.value = '';
    cmdImportFile(file);
  });

  $('#cmdCollapseGroups')?.addEventListener('click', () => {
    const groups = [...new Set(cmdList.map((cmd) => cmd.group || 'Без группы'))];
    if (groups.length && groups.every((group) => cmdCollapsedGroups.has(group))) cmdCollapsedGroups.clear();
    else groups.forEach((group) => cmdCollapsedGroups.add(group));
    try { localStorage.setItem(CMD_GROUPS_STORE, JSON.stringify([...cmdCollapsedGroups])); } catch (e) { /* ignore */ }
    cmdRenderList();
  });

  $('#cmdExpand')?.addEventListener('click', () => {
    const shell = $('.commands-shell');
    const button = $('#cmdExpand');
    const label = $('#cmdExpandLabel');
    if (!shell || !button) return;
    const expanded = shell.classList.toggle('expanded');
    button.classList.toggle('active', expanded);
    button.setAttribute('aria-pressed', String(expanded));
    if (label) label.textContent = expanded ? 'Свернуть' : 'Развернуть';
    requestAnimationFrame(() => {
      if (cmdAutoFit) cmdFitView();
      updateConnectors();
    });
    toast(expanded ? 'Редактор развёрнут' : 'Редактор свёрнут');
  });

  /* ── меню блоков ────────────────────────────────────────────── */
  cmdBuildNodeMenu();
  nodesButton?.addEventListener('click', (event) => {
    event.stopPropagation();
    if (!nodeMenu) return;
    const show = nodeMenu.hidden;
    nodeMenu.hidden = !show;
    nodesButton.setAttribute('aria-expanded', String(show));
    if (show) cmdMcpRefresh();
  });
  let cmdPaletteDrag = null;
  let cmdPaletteClickBlocked = false;

  function cmdPaletteDropPoint(clientX, clientY) {
    if (!commandsCanvas || !workflowBoard) return null;
    const target = document.elementFromPoint(clientX, clientY);
    if (!target || !commandsCanvas.contains(target) || target.closest('.canvas-zoom')) return null;
    const rect = workflowBoard.getBoundingClientRect();
    const scale = rect.width ? rect.width / CMD_BOARD_W : (cmdZoom || 1);
    if (!(scale > 0)) return null;
    return {
      x: Math.round((clientX - rect.left) / scale - CMD_NODE_W / 2),
      y: Math.round((clientY - rect.top) / scale - 42),
    };
  }

  function cmdPaletteGhost(type) {
    const def = CMD_BLOCKS[type];
    if (!def) return null;
    const ghost = document.createElement('div');
    ghost.className = `cmd-palette-ghost node-${def.accent || 'system'}`;
    ghost.innerHTML = `<svg class="${cmdIconClass(def.icon || 'i-cube')}"><use href="#${esc(def.icon || 'i-cube')}"></use></svg><span>${esc(def.label)}</span>`;
    document.body.appendChild(ghost);
    return ghost;
  }

  function cmdMovePaletteGhost(drag, x, y) {
    if (!drag?.ghost) return;
    drag.ghost.style.left = `${Math.round(x)}px`;
    drag.ghost.style.top = `${Math.round(y)}px`;
    drag.ghost.classList.toggle('is-droppable', Boolean(cmdPaletteDropPoint(x, y)));
  }

  function cmdEndPaletteDrag(event, cancelled = false) {
    const drag = cmdPaletteDrag;
    if (!drag || (event && event.pointerId !== drag.pointerId)) return;
    // Точку drop считаем до снятия класса: пока меню скрыто через CSS,
    // под курсором находится именно поле блоков.
    const point = (!cancelled && drag.dragging && event)
      ? cmdPaletteDropPoint(event.clientX, event.clientY)
      : null;
    cmdPaletteDrag = null;
    drag.button?.classList.remove('is-dragging');
    drag.ghost?.remove();
    document.body.classList.remove('cmd-palette-dragging');
    try {
      if (drag.button?.hasPointerCapture?.(drag.pointerId)) drag.button.releasePointerCapture(drag.pointerId);
    } catch (e) { /* ignore */ }
    if (!drag.dragging || cancelled) return;
    // После переноса гасим следующий click, чтобы блок не добавился дважды.
    cmdPaletteClickBlocked = true;
    setTimeout(() => { cmdPaletteClickBlocked = false; }, 0);
    if (point) cmdAddNode(drag.type, point);
  }

  nodeMenu?.addEventListener('pointerdown', (event) => {
    if (event.button !== 0 || !cmdDraft) return;
    const button = event.target.closest('[data-add-node]');
    if (!button) return;
    cmdPaletteDrag = {
      pointerId: event.pointerId, type: button.dataset.addNode, button,
      startX: event.clientX, startY: event.clientY,
      dragging: false, ghost: null,
    };
    try { button.setPointerCapture(event.pointerId); } catch (e) { /* ignore */ }
  });
  window.addEventListener('pointermove', (event) => {
    const drag = cmdPaletteDrag;
    if (!drag || event.pointerId !== drag.pointerId) return;
    const dx = event.clientX - drag.startX;
    const dy = event.clientY - drag.startY;
    if (!drag.dragging && Math.abs(dx) + Math.abs(dy) < 5) return;
    if (!drag.dragging) {
      drag.dragging = true;
      drag.button.classList.add('is-dragging');
      document.body.classList.add('cmd-palette-dragging');
      drag.ghost = cmdPaletteGhost(drag.type);
    }
    event.preventDefault();
    cmdMovePaletteGhost(drag, event.clientX, event.clientY);
  }, { passive: false });
  window.addEventListener('pointerup', (event) => cmdEndPaletteDrag(event));
  window.addEventListener('pointercancel', (event) => cmdEndPaletteDrag(event, true));
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && cmdPaletteDrag) cmdEndPaletteDrag(null, true);
  });

  nodeMenu?.addEventListener('click', (event) => {
    if (cmdPaletteClickBlocked) {
      cmdPaletteClickBlocked = false;
      event.preventDefault();
      return;
    }
    const button = event.target.closest('[data-add-node]');
    if (button) cmdAddNode(button.dataset.addNode);
  });
  document.addEventListener('pointerdown', (event) => {
    if (!nodeMenu || nodeMenu.hidden) return;
    if (nodeMenu.contains(event.target) || nodesButton?.contains(event.target)) return;
    nodeMenu.hidden = true;
    nodesButton?.setAttribute('aria-expanded', 'false');
  });

  /* ── инспектор ──────────────────────────────────────────────── */
  commandInspector?.addEventListener('input', (event) => {
    const field = event.target.closest('[data-cmd-field]');
    if (!field || !cmdDraft || !cmdSelectedNodeId) return;
    const node = cmdDraft.nodes.find((n) => n.id === cmdSelectedNodeId);
    if (!node) return;
    if (!node.config || typeof node.config !== 'object') node.config = {};
    node.config[field.dataset.cmdField] = field.value;
    cmdFlashStatus.delete(node.id);
    if (node.type === 'ai_prompt' && field.dataset.cmdField === 'provider') {
      cmdRefreshAiModelDatalist();
    }
    cmdUpdateNodeElement(node);
    cmdQueueSave();
  });
  commandInspector?.addEventListener('keydown', (event) => {
    const field = event.target?.closest?.('[data-hotkey-capture]');
    if (!field) return;
    event.preventDefault();
    event.stopPropagation();
    const plain = !event.ctrlKey && !event.altKey && !event.metaKey && !event.shiftKey;
    if (plain && ['Backspace', 'Delete', 'Escape'].includes(event.key)) {
      if (field.value) {
        field.value = '';
        field.dispatchEvent(new Event('input', { bubbles: true }));
        field.dispatchEvent(new Event('change', { bubbles: true }));
      }
      return;
    }
    if (['Control', 'Alt', 'Shift', 'Meta', 'OS'].includes(event.key)) return;
    const key = cmdHotkeyKeyFromEvent(event);
    if (!key) return;
    const mods = [];
    if (event.metaKey) mods.push('Super');
    if (event.ctrlKey) mods.push('Ctrl');
    if (event.altKey) mods.push('Alt');
    if (event.shiftKey) mods.push('Shift');
    if (!mods.length && !/^(F([1-9]|1[0-9]|2[0-4])|Print|Menu|Pause|XF86)/.test(key)) {
      toast('Добавьте модификатор: Ctrl, Alt, Super или Shift');
      return;
    }
    field.value = [...mods, key].join('+');
    field.dispatchEvent(new Event('input', { bubbles: true }));
    field.dispatchEvent(new Event('change', { bubbles: true }));
  });
  commandInspector?.addEventListener('change', (event) => {
    const field = event.target.closest('[data-cmd-field]');
    if (!field) return;
    cmdPushHistory();
    if (field.dataset.cmdField === 'tool' && cmdDraft && cmdSelectedNodeId) {
      const node = cmdDraft.nodes.find((item) => item.id === cmdSelectedNodeId);
      if (node && String(node.type || '').startsWith('mcp_')) cmdRenderInspector();
    }
  });
  commandInspector?.addEventListener('click', (event) => {
    if (event.target.closest('[data-ci-close]')) { cmdClearSelection(); return; }
    const delEdge = event.target.closest('[data-ci-delete-edge]');
    if (delEdge) { cmdDeleteEdge(delEdge.dataset.ciDeleteEdge); return; }
    const delNode = event.target.closest('[data-ci-delete-node]');
    if (delNode) cmdDeleteNode(delNode.dataset.ciDeleteNode);
  });

  /* ── перетаскивание блоков ──────────────────────────────────── */
  function cmdTrashPoint(clientX, clientY) {
    if (!commandsToolbar) return false;
    const rect = commandsToolbar.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0
      && clientX >= rect.left && clientX <= rect.right
      && clientY >= rect.top && clientY <= rect.bottom;
  }

  function cmdSetTrashReady(active) {
    const ready = Boolean(active);
    commandsToolbar?.classList.toggle('is-trash-ready', ready);
    cmdTrashZone?.setAttribute('aria-hidden', String(!ready));
  }

  flowNodeLayer?.addEventListener('pointerdown', (event) => {
    if (event.button !== 0 || !cmdDraft) return;
    if (event.target.closest('.flow-port')) return;
    const nodeEl = event.target.closest('.flow-node');
    if (!nodeEl) return;
    const node = cmdDraft.nodes.find((n) => n.id === nodeEl.dataset.nodeId);
    if (!node) return;
    cmdSelectNode(node.id);
    nodeEl.focus?.({ preventScroll: true });
    const rect = workflowBoard.getBoundingClientRect();
    const scale = rect.width ? rect.width / CMD_BOARD_W : (cmdZoom || 1);
    cmdSetTrashReady(false);
    cmdDrag = {
      nodeId: node.id, nodeEl, pointerId: event.pointerId,
      startX: event.clientX, startY: event.clientY,
      origX: Number(node.x) || 0, origY: Number(node.y) || 0,
      scale: scale || 1, moved: false, overTrash: false,
    };
    try { nodeEl.setPointerCapture(event.pointerId); } catch (e) { /* ignore */ }
    nodeEl.classList.add('dragging');
    event.preventDefault();
  });

  flowNodeLayer?.addEventListener('pointermove', (event) => {
    if (!cmdDrag || event.pointerId !== cmdDrag.pointerId || !cmdDraft) return;
    const dx = (event.clientX - cmdDrag.startX) / cmdDrag.scale;
    const dy = (event.clientY - cmdDrag.startY) / cmdDrag.scale;
    if (!cmdDrag.moved && Math.abs(dx) + Math.abs(dy) < 2) return;
    cmdDrag.moved = true;
    const overTrash = cmdTrashPoint(event.clientX, event.clientY);
    if (overTrash !== cmdDrag.overTrash) {
      cmdDrag.overTrash = overTrash;
      cmdSetTrashReady(overTrash);
      cmdDrag.nodeEl.classList.toggle('is-trash-target', overTrash);
    }
    const node = cmdDraft.nodes.find((n) => n.id === cmdDrag.nodeId);
    if (!node) return;
    node.x = Math.round(cmdDrag.origX + dx);
    node.y = Math.round(cmdDrag.origY + dy);
    cmdDrag.nodeEl.style.left = `${node.x}px`;
    cmdDrag.nodeEl.style.top = `${node.y}px`;
    updateConnectors();
  });

  function cmdFinishNodeDrag(event) {
    if (!cmdDrag || (event && event.pointerId !== cmdDrag.pointerId)) return;
    const drag = cmdDrag;
    cmdDrag = null;
    cmdSetTrashReady(false);
    drag.nodeEl.classList.remove('dragging', 'is-trash-target');
    const releasedOnTrash = Boolean(drag.moved && event?.type === 'pointerup'
      && cmdTrashPoint(event.clientX, event.clientY));
    try {
      if (drag.nodeEl.hasPointerCapture?.(drag.pointerId)) drag.nodeEl.releasePointerCapture(drag.pointerId);
    } catch (e) { /* ignore */ }
    if (releasedOnTrash) {
      cmdDeleteNode(drag.nodeId);
      return;
    }
    if (event?.type === 'pointercancel') {
      const node = cmdDraft?.nodes?.find((n) => n.id === drag.nodeId);
      if (node) {
        node.x = drag.origX;
        node.y = drag.origY;
        drag.nodeEl.style.left = `${node.x}px`;
        drag.nodeEl.style.top = `${node.y}px`;
        updateConnectors();
      }
      return;
    }
    if (drag.moved) {
      cmdAutoFit = false;
      cmdUpdateViewport();
      cmdPushHistory();
      cmdQueueSave();
    }
  }
  flowNodeLayer?.addEventListener('pointerup', cmdFinishNodeDrag);
  flowNodeLayer?.addEventListener('pointercancel', cmdFinishNodeDrag);

  flowNodeLayer?.addEventListener('keydown', (event) => {
    const nodeEl = event.target.closest('.flow-node');
    if (!nodeEl) return;
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      cmdSelectNode(nodeEl.dataset.nodeId);
    }
  });

  /* ── связи: потянуть / кликнуть выход, затем вход ───────────── */
  commandsCanvas?.addEventListener('pointerdown', (event) => {
    if (event.button !== 0) return;
    if (event.target.closest('.canvas-zoom')) return;
    const portEl = event.target.closest('.flow-port');
    if (!portEl) {
      if (event.target.closest('.flow-node') || event.target.closest('.flow-link-hit')) return;
      if (cmdPendingSource || cmdConnect) {
        cmdPendingSource = null;
        cmdConnect = null;
        if (flowTempLink) flowTempLink.style.display = 'none';
        cmdUpdatePortState();
        return;
      }
      if (cmdSelectedNodeId || cmdSelectedEdgeId) cmdClearSelection();
      return;
    }
    if (!cmdDraft) return;
    const direction = portEl.dataset.direction;
    const nodeId = portEl.dataset.nodeId;
    const port = portEl.dataset.port || 'in';
    if (direction === 'in') {
      event.preventDefault();
      event.stopPropagation();
      if (cmdPendingSource) {
        const source = { ...cmdPendingSource };
        cmdPendingSource = null;
        cmdConnect = null;
        if (source.nodeId === nodeId) toast('Нельзя соединить блок с самим собой');
        else cmdAddEdge(source.nodeId, source.port, nodeId);
        cmdUpdatePortState();
      }
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    cmdPendingSource = { nodeId, port };
    cmdConnect = {
      pointerId: event.pointerId, source: { nodeId, port },
      startX: event.clientX, startY: event.clientY,
      lastX: event.clientX, lastY: event.clientY, moved: false,
    };
    try { portEl.setPointerCapture(event.pointerId); } catch (e) { /* ignore */ }
    cmdUpdatePortState();
  });

  workflowBoard?.addEventListener('pointermove', (event) => {
    if (!cmdConnect || event.pointerId !== cmdConnect.pointerId) return;
    const dx = event.clientX - cmdConnect.startX;
    const dy = event.clientY - cmdConnect.startY;
    if (Math.abs(dx) + Math.abs(dy) > 5) cmdConnect.moved = true;
    cmdConnect.lastX = event.clientX;
    cmdConnect.lastY = event.clientY;
    updateConnectors();
  });

  function cmdFinishConnect(event) {
    if (!cmdConnect || (event && event.pointerId !== cmdConnect.pointerId)) return;
    const connection = cmdConnect;
    const source = { ...connection.source };
    const moved = connection.moved;
    cmdConnect = null;
    if (flowTempLink) flowTempLink.style.display = 'none';
    const target = event
      ? document.elementFromPoint(event.clientX, event.clientY)?.closest?.('.flow-port[data-direction="in"]')
      : null;
    if (target && workflowBoard.contains(target)) {
      const targetNode = target.dataset.nodeId;
      cmdPendingSource = null;
      if (targetNode === source.nodeId) toast('Нельзя соединить блок с самим собой');
      else cmdAddEdge(source.nodeId, source.port, targetNode);
    } else if (moved) {
      cmdPendingSource = null;
    }
    cmdUpdatePortState();
  }
  workflowBoard?.addEventListener('pointerup', cmdFinishConnect);
  workflowBoard?.addEventListener('pointercancel', cmdFinishConnect);

  workflowLinks?.addEventListener('pointerdown', (event) => {
    const hit = event.target instanceof Element ? event.target.closest('.flow-link-hit') : null;
    if (!hit) return;
    event.stopPropagation();
    cmdSelectEdge(hit.dataset.edgeId);
  });

  /* ── масштаб, клавиши ───────────────────────────────────────── */
  $('#zoomIn')?.addEventListener('click', () => cmdSetZoom((cmdZoom || 0.82) + 0.1));
  $('#zoomOut')?.addEventListener('click', () => cmdSetZoom((cmdZoom || 0.82) - 0.1));
  $('#zoomFit')?.addEventListener('click', cmdFitView);

  document.addEventListener('keydown', (event) => {
    if (document.body.dataset.view !== 'commands') return;
    const active = document.activeElement;
    const typing = active && (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA' || active.tagName === 'SELECT' || active.isContentEditable);
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'z' && !typing) {
      event.preventDefault();
      if (event.shiftKey) cmdRedo();
      else cmdUndo();
      return;
    }
    if (event.key === 'Escape') {
      if (cmdConnect || cmdPendingSource) {
        cmdConnect = null;
        cmdPendingSource = null;
        if (flowTempLink) flowTempLink.style.display = 'none';
        cmdUpdatePortState();
        return;
      }
      if (nodeMenu && !nodeMenu.hidden) {
        nodeMenu.hidden = true;
        nodesButton?.setAttribute('aria-expanded', 'false');
        return;
      }
      if (cmdSelectedNodeId || cmdSelectedEdgeId) cmdClearSelection();
      return;
    }
    if (typing) return;
    if ((event.key === 'Delete' || event.key === 'Backspace') && (cmdSelectedNodeId || cmdSelectedEdgeId)) {
      event.preventDefault();
      if (cmdSelectedEdgeId) cmdDeleteEdge(cmdSelectedEdgeId);
      else cmdDeleteNode(cmdSelectedNodeId);
    }
  });

  /* ── загрузка с сервера и адаптивный масштаб ────────────────── */
  async function cmdInit() {
    cmdUpdateViewport();
    void cmdMcpRefresh();
    void cmdLoadAiProviders();
    try {
      const res = await hwApi('/api/commands');
      if (res && res.ok && Array.isArray(res.commands)) cmdList = res.commands;
    } catch (err) {
      console.error('[commands init]', err);
    }
    cmdRenderList();
    if (cmdList.length) {
      const first = cmdList.find((cmd) => cmd.enabled) || cmdList[0];
      cmdSelectCommand(first.id);
    } else {
      cmdClearEditor();
    }
  }

  let cmdResizeRaf = 0;
  if (commandsCanvas && 'ResizeObserver' in window) {
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(cmdResizeRaf);
      cmdResizeRaf = requestAnimationFrame(() => {
        if (document.body.dataset.view === 'commands' && cmdAutoFit && commandsCanvas.clientWidth > 80) {
          cmdFitView();
        } else {
          updateConnectors();
        }
      });
    });
    observer.observe(commandsCanvas);
  }
  window.addEventListener('resize', () => {
    if (cmdAutoFit && document.body.dataset.view === 'commands') cmdFitView();
    else updateConnectors();
  });

  cmdInit();

  /* ── главная: настраиваемая сетка виджетов ───────────────────── */
  const WB_STORAGE_KEY = 'astra_home_widgets_v1';
  const WB_COLS = 48;              // мелкая сетка: 48 колонок (шаг в 4 раза меньше)
  const WB_SUB = 4;                // прежняя клетка = 4×4 мелких
  const WB_GAP = 12;
  const WB_ROW_STEP = 74 / WB_SUB; // 18,5px — шаг по вертикали в 4 раза меньше
  const WB_MIN_W = 2 * WB_SUB;     // 8
  const WB_MIN_H = 2 * WB_SUB;     // 8
  const WB_MAX_H = 14 * WB_SUB;    // 56
  const WB_SAVE_VERSION = 3;
  const WB_CATEGORY_LABELS = {
    main: 'Главное',
    productivity: 'Продуктивность',
    system: 'Система',
    other: 'Другое',
  };
  const WB_TYPES = {
    weather: { title: 'Погода', desc: 'Сейчас и прогноз на 3 дня', icon: 'i-weather', category: 'main', w: 16, h: 16 },
    currency: { title: 'Валюты', desc: 'USD/RUB и BTC/RUB', icon: 'i-dollar', category: 'main', w: 12, h: 12 },
    player: { title: 'Музыка', desc: 'Текущий трек и управление', icon: 'i-music', category: 'main', w: 16, h: 16 },
    clock: { title: 'Часы', desc: 'Время и дата', icon: 'i-timer', category: 'main', w: 12, h: 12 },
    calendar: { title: 'Календарь', desc: 'События на сегодня', icon: 'i-calendar', category: 'productivity', w: 12, h: 16 },
    reminders: { title: 'Напоминания', desc: 'Ближайшие напоминания', icon: 'i-bell', category: 'productivity', w: 12, h: 16 },
    tasks: { title: 'Задачи', desc: 'Чек-лист на день', icon: 'i-checklist', category: 'productivity', w: 16, h: 20 },
    notes: { title: 'Заметки', desc: 'Быстрая заметка', icon: 'i-text', category: 'productivity', w: 16, h: 16 },
    mail: { title: 'Почта', desc: 'Последние письма', icon: 'i-folder', category: 'productivity', w: 16, h: 20 },
    focus: { title: 'Фокус', desc: 'Таймер концентрации', icon: 'i-eye', category: 'productivity', w: 12, h: 16 },
    system: { title: 'Система', desc: 'CPU, RAM и GPU', icon: 'i-system', category: 'system', w: 12, h: 16 },
    network: { title: 'Сеть', desc: 'Пинг и скорость', icon: 'i-link', category: 'system', w: 12, h: 12 },
    disk: { title: 'Диск', desc: 'Занято и свободно', icon: 'i-download', category: 'system', w: 12, h: 12 },
    optimization: { title: 'Оптимизация', desc: 'Сколько можно освободить', icon: 'i-sparkles', category: 'system', w: 12, h: 16 },
    quote: { title: 'Цитата', desc: 'Мысль дня', icon: 'i-smile', category: 'other', w: 12, h: 12 },
    news: { title: 'Новости', desc: 'Короткая сводка', icon: 'i-search', category: 'other', w: 16, h: 20 },
  };
  const WB_TASKS = [
    { text: 'Ответить в чате Telegram', done: true },
    { text: 'Доделать первый экран лендинга', done: false },
    { text: 'Отредактировать VRM-модель', done: false },
    { text: 'Проверить сборку проекта', done: true },
  ];
  const WB_LIVE_TYPES = new Set(['weather', 'currency', 'system', 'player']);

  const wbCanvasWrap = $('#widgetsCanvasWrap');
  const wbCanvas = $('#widgetsCanvas');
  const wbDrawer = $('#widgetsDrawer');
  const wbLibraryList = $('#widgetsLibraryList');
  const wbHomeBtn = $('#homeWidgetsBtn');
  const wbHint = $('#widgetsHint');
  let wbWidgets = [];
  let wbEditing = false;
  let wbDrag = null;
  let wbLibDrag = null;
  let wbLibSuppressClick = false;
  let wbLibFrame = 0;
  let wbZ = 100;
  let wbNoteTimer = 0;
  let wbWasCompact = false;

  function wbEsc(value) {
    return String(value ?? '').replace(/[&<>"']/g, (ch) => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]
    ));
  }
  const wbIcon = (name) => `<svg class="icon" aria-hidden="true"><use href="#${name}"></use></svg>`;
  const wbRead = (selector) => $(selector)?.textContent?.trim() || '';
  const wbNumber = (selector, fallback) => {
    const match = wbRead(selector).match(/\d+/);
    return match ? Number(match[0]) : fallback;
  };
  const wbClamp = (value, min, max) => Math.min(max, Math.max(min, value));
  const wbIsCompact = () => window.matchMedia('(max-width: 1100px)').matches;

  // Стандартная главная — чистая, без виджетов: карточки появляются
  // только после того, как пользователь сам перетащит их из панели.
  const WB_LEGACY_DEFAULT = {
    'wb-weather': [0, 0, 4, 3],
    'wb-player': [4, 0, 4, 3],
    'wb-tasks': [8, 0, 4, 3],
    'wb-currency': [0, 3, 3, 3],
    'wb-system': [3, 3, 3, 3],
    'wb-calendar': [6, 3, 3, 3],
    'wb-reminders': [9, 3, 3, 3],
    'wb-notes': [0, 6, 4, 3],
    'wb-mail': [4, 6, 4, 3],
    'wb-optimization': [8, 6, 4, 3],
  };

  function wbDefaultWidgets() {
    return [];
  }

  function wbIsLegacyDefault(widgets) {
    return widgets.length === Object.keys(WB_LEGACY_DEFAULT).length
      && widgets.every((widget) => {
        const layout = WB_LEGACY_DEFAULT[widget.id];
        return layout && widget.x === layout[0] && widget.y === layout[1]
          && widget.w === layout[2] && widget.h === layout[3];
      });
  }

  function wbLoad() {
    try {
      const saved = JSON.parse(localStorage.getItem(WB_STORAGE_KEY) || 'null');
      if (saved && Array.isArray(saved.widgets)) {
        const version = Number(saved.version) || 1;
        const raw = saved.widgets.filter((widget) => widget && WB_TYPES[widget.type]);
        // Старую стандартную доску из 10 карточек не тащим на чистую главную.
        if (version < 2 && wbIsLegacyDefault(raw)) return [];
        // Раскладки до версии 3 хранили координаты в старой сетке 12×N —
        // переводим их в мелкую сетку без изменения размера на экране.
        const scale = version < WB_SAVE_VERSION ? WB_SUB : 1;
        return raw.map((widget, index) => {
          const x = wbClamp(Math.round((Number(widget.x) || 0) * scale), 0, WB_COLS - WB_MIN_W);
          const rawW = Number(widget.w) || WB_TYPES[widget.type].w / scale;
          const rawH = Number(widget.h) || WB_TYPES[widget.type].h / scale;
          return {
            id: String(widget.id || `wb-${widget.type}-${index}`),
            type: widget.type,
            x,
            y: Math.max(0, Math.round((Number(widget.y) || 0) * scale)),
            w: wbClamp(Math.round(rawW * scale), WB_MIN_W, WB_COLS - x),
            h: wbClamp(Math.round(rawH * scale), WB_MIN_H, WB_MAX_H),
            text: typeof widget.text === 'string' ? widget.text : '',
            showTitle: widget.showTitle !== false,
          };
        });
      }
    } catch {}
    return wbDefaultWidgets();
  }

  function wbSave() {
    try {
      localStorage.setItem(WB_STORAGE_KEY, JSON.stringify({ version: WB_SAVE_VERSION, widgets: wbWidgets }));
    } catch {}
  }

  function wbBoxParts(widget) {
    const left = (widget.x / WB_COLS * 100).toFixed(5);
    const width = (widget.w / WB_COLS * 100).toFixed(5);
    const unitGap = WB_GAP / WB_COLS;
    return {
      left: `calc(${left}% + ${(WB_GAP - widget.x * unitGap).toFixed(4)}px)`,
      width: `calc(${width}% - ${((widget.w + WB_COLS) * unitGap).toFixed(4)}px)`,
      top: `${(WB_GAP + widget.y * WB_ROW_STEP).toFixed(2)}px`,
      height: `${(widget.h * WB_ROW_STEP - WB_GAP).toFixed(2)}px`,
    };
  }

  function wbBox(widget) {
    const parts = wbBoxParts(widget);
    return `left:${parts.left};width:${parts.width};top:${parts.top};--wb-card-h:${parts.height}`;
  }

  function wbApplyBox(widget) {
    const el = wbCanvas?.querySelector(`[data-widget-id="${CSS.escape(widget.id)}"]`);
    if (!el) return;
    const parts = wbBoxParts(widget);
    el.style.left = parts.left;
    el.style.width = parts.width;
    el.style.top = parts.top;
    el.style.setProperty('--wb-card-h', parts.height);
    el.style.removeProperty('height');
  }

  function wbUpdateHeight() {
    if (!wbCanvas) return;
    if (wbIsCompact()) {
      wbCanvas.style.height = 'auto';
      return;
    }
    const bottom = Math.max(WB_MIN_H, ...wbWidgets.map((widget) => widget.y + widget.h));
    wbCanvas.style.height = `${WB_GAP + bottom * WB_ROW_STEP}px`;
  }

  function wbBar(name, icon, value) {
    const safe = wbClamp(Number(value) || 0, 0, 100);
    return `<div class="wb-bar-row">${wbIcon(icon)}<span class="wb-bar-name">${name}</span><span class="wb-bar-track"><b style="width:${safe}%"></b></span><span class="wb-bar-val">${safe}%</span></div>`;
  }

  function wbWidgetBody(widget) {
    const tasksDone = WB_TASKS.filter((task) => task.done).length;
    switch (widget.type) {
      case 'weather': {
        const temp = wbRead('#hwTemp') || '12°C';
        const desc = wbRead('#hwDesc') || 'Ясно';
        const icon = ($('#hwWeatherUse')?.getAttribute('href') || '#i-sun').replace(/^#/, '');
        return `<div class="wb-weather-top">
          <div><div class="wb-temp">${wbEsc(temp)}</div><div class="wb-desc">${wbEsc(desc)} · Москва</div></div>
          <div class="wb-weather-art">${wbIcon(icon)}</div>
        </div>
        <div class="wb-weather-note">Днём без осадков, вечером прохладно.</div>
        <div class="wb-forecast">
          <span class="wb-chip">Сб ${wbIcon('i-cloud')} +19°</span>
          <span class="wb-chip">Вс ${wbIcon('i-cloud')} +16°</span>
          <span class="wb-chip">Пн ${wbIcon('i-sun')} +21°</span>
        </div>`;
      }
      case 'currency': {
        const usd = wbRead('#hwCurValue') || '74,95 ₽';
        const change = wbRead('#hwCurChange') || '↓0,48%';
        const down = /[↓-]/.test(change);
        return `<div class="wb-money-grid">
          <div class="wb-money"><div class="wb-money-label">USD/RUB</div><div class="wb-money-value">${wbEsc(usd)}</div><div class="wb-money-change ${down ? 'down' : ''}">${wbEsc(change)}</div></div>
          <div class="wb-money"><div class="wb-money-label">BTC/RUB</div><div class="wb-money-value">6,86 млн ₽</div><div class="wb-money-change down">↓1,2%</div></div>
        </div>
        <div class="wb-note-line"><span>Курсы</span><b>обновлены сейчас</b></div>`;
      }
      case 'system': {
        const cpu = wbNumber('#statCpuVal', 24);
        const ram = wbNumber('#statRamVal', 68);
        const vram = wbNumber('#statVramVal', 37);
        return `<div class="wb-bars">${wbBar('ЦП', 'i-cpu', cpu)}${wbBar('ОЗУ', 'i-ram', ram)}${wbBar('VRAM', 'i-gpu', vram)}</div>
          <div class="wb-note-line"><span>Состояние</span><b>стабильно</b></div>`;
      }
      case 'player': {
        const title = wbRead('#hwTrackTitle') || 'Ничего не играет';
        const artist = wbRead('#hwTrackArtist') || '—';
        const src = wbRead('#hwTrackSrc');
        const idle = $('#hwPlayer')?.classList.contains('is-idle') || false;
        const playUse = ($('#homePlay use')?.getAttribute('href') || '#i-play').replace(/^#/, '');
        const playTitle = $('#homePlay')?.title || 'Воспроизвести';
        const seek = $('#hwSeek')?.style.width || '0%';
        const art = !idle && homePlayerArt && !playerArtBlocked(homePlayerArt)
          ? homePlayerArt : '';
        const artHtml = art
          ? `<img class="wb-player-art-img" src="${wbEsc(art)}" data-art="${wbEsc(art)}" alt="" decoding="async">`
          : '';
        return `<div class="wb-player-top">
          <div class="wb-player-art${art ? ' has-art' : ''}">${artHtml}${wbIcon('i-music')}</div>
          <div class="wb-player-title"><b>${wbEsc(title)}</b><span>${wbEsc(artist)}${src ? ` · ${wbEsc(src)}` : ''}</span></div>
        </div>
        <div class="wb-progress"><b style="width:${wbEsc(seek)}"></b></div>
        <div class="wb-player-controls">
          <button type="button" data-wb-player="prev" title="Предыдущий"${idle ? ' disabled' : ''}>${wbIcon('i-prev')}</button>
          <button type="button" class="wb-player-play" data-wb-player="play" title="${wbEsc(playTitle)}"${idle ? ' disabled' : ''}>${wbIcon(playUse)}</button>
          <button type="button" data-wb-player="next" title="Следующий"${idle ? ' disabled' : ''}>${wbIcon('i-next')}</button>
        </div>`;
      }
      case 'calendar':
        return `<div class="wb-note-line"><span>${wbEsc(wbToday(true))}</span><b>3 события</b></div>
          <div class="wb-list">
            <div class="wb-list-item"><span class="wb-event-dot"></span><span class="wb-time">10:30</span><span class="wb-list-copy"><b>Созвон с командой</b><span>Google Meet</span></span></div>
            <div class="wb-list-item"><span class="wb-event-dot"></span><span class="wb-time">14:00</span><span class="wb-list-copy"><b>Обзор макетов</b><span>Figma</span></span></div>
            <div class="wb-list-item"><span class="wb-event-dot"></span><span class="wb-time">19:00</span><span class="wb-list-copy"><b>Тренировка</b><span>зал</span></span></div>
          </div>`;
      case 'reminders':
        return `<div class="wb-list">
          <div class="wb-list-item"><span class="wb-time">08:30</span><span class="wb-list-copy"><b>Забрать посылку</b><span>пункт выдачи</span></span></div>
          <div class="wb-list-item"><span class="wb-time">19:00</span><span class="wb-list-copy"><b>Позвонить маме</b><span>напоминание</span></span></div>
          <div class="wb-list-item"><span class="wb-time">22:00</span><span class="wb-list-copy"><b>Выключить компьютер</b><span>вечерняя рутина</span></span></div>
        </div>`;
      case 'tasks':
        return `<div class="wb-progress-line"><b style="width:${Math.round(tasksDone / WB_TASKS.length * 100)}%"></b></div>
          <div class="wb-tasks">${WB_TASKS.map((task, index) => `<label class="wb-task${task.done ? ' done' : ''}"><input type="checkbox" data-wb-task="${index}"${task.done ? ' checked' : ''}><span>${wbEsc(task.text)}</span></label>`).join('')}</div>`;
      case 'notes':
        return `<textarea class="wb-notes" data-widget-note placeholder="Быстрая заметка…">${wbEsc(widget.text || '')}</textarea>`;
      case 'mail':
        return `<div class="wb-mail-item"><span class="wb-mail-avatar">N</span><span class="wb-list-copy"><b>Notion</b><span>Что нового в рабочем пространстве</span></span></div>
          <div class="wb-mail-item"><span class="wb-mail-avatar">F</span><span class="wb-list-copy"><b>Figma</b><span>Макет готов к просмотру</span></span></div>
          <div class="wb-mail-item"><span class="wb-mail-avatar">S</span><span class="wb-list-copy"><b>Spotify</b><span>Новые релизы недели</span></span></div>`;
      case 'optimization':
        return `<div class="wb-big">4,2<small>ГБ</small></div><div class="wb-muted">можно освободить, удалив временные файлы и кэш браузеров.</div><button class="wb-action" type="button" data-wb-action="optimize">Посмотреть</button>`;
      case 'clock':
        return `<div class="wb-clock"><div class="wb-clock-time" data-widget-clock-time>--:--</div><div class="wb-clock-date" data-widget-clock-date>Сегодня</div></div><div class="wb-note-line"><span>${wbEsc(wbToday(true))}</span><b>Москва</b></div>`;
      case 'network':
        return `<div class="wb-network"><div><b>12</b><span>пинг, мс</span></div><div><b>84</b><span>скачать, Мбит/с</span></div><div><b>24</b><span>отдать, Мбит/с</span></div></div><div class="wb-note-line"><span>Подключение</span><b>Wi-Fi · стабильно</b></div>`;
      case 'disk':
        return `<div class="wb-big">68<small>%</small></div><div class="wb-muted">424 ГБ из 1 ТБ занято</div><div class="wb-progress-line" style="margin-top:10px"><b style="width:68%"></b></div><div class="wb-note-line"><span>Свободно</span><b>576 ГБ</b></div>`;
      case 'focus':
        return `<div class="wb-focus-time">25:00</div><div class="wb-focus-ring">25</div><button class="wb-action" type="button" data-wb-action="focus">Начать фокус</button>`;
      case 'quote':
        return `<div class="wb-quote">«Делай сегодня то, что другие не хотят делать завтра.»<cite>— Мысль дня</cite></div>`;
      case 'news':
        return `<div class="wb-news"><div class="wb-news-item"><b>Новые инструменты для работы с ИИ</b><span>Технологии · 12 мин</span></div><div class="wb-news-item"><b>Как собрать удобное рабочее пространство</b><span>Продуктивность · 28 мин</span></div><div class="wb-news-item"><b>Коротко: главное к вечеру</b><span>Дайджест · 1 ч</span></div></div>`;
      default:
        return `<div class="wb-muted">Этот виджет пока пуст.</div>`;
    }
  }

  function wbWidgetMeta(widget) {
    const done = WB_TASKS.filter((task) => task.done).length;
    const meta = {
      weather: 'Москва', currency: 'онлайн', player: 'сейчас', calendar: '3 события',
      reminders: '2 сегодня', tasks: `${done} из ${WB_TASKS.length}`, notes: 'быстрая',
      mail: '3 новых', optimization: '4,2 ГБ', clock: 'сегодня', network: 'Wi-Fi',
      disk: '68%', focus: '25 мин', quote: 'день', news: 'сводка', system: 'live',
    };
    return meta[widget.type] || '';
  }

  function wbToday(capitalize) {
    const text = new Date().toLocaleDateString('ru-RU', { weekday: 'long', day: 'numeric', month: 'long' });
    return capitalize ? text.charAt(0).toUpperCase() + text.slice(1) : text;
  }

  function wbTitleToggleHtml(widget) {
    const visible = widget.showTitle !== false;
    return `<button class="wb-title-toggle" type="button" data-widget-title-toggle="${wbEsc(widget.id)}" aria-pressed="${visible}" title="${visible ? 'Скрыть название' : 'Показать название'}" aria-label="${visible ? 'Скрыть название виджета' : 'Показать название виджета'}">${wbIcon(visible ? 'i-eye' : 'i-eye-off')}</button>`;
  }

  function wbApplyTitleVisibility(el, widget) {
    if (!el) return;
    const visible = widget.showTitle !== false;
    el.classList.toggle('is-title-hidden', !visible);
    const btn = el.querySelector('[data-widget-title-toggle]');
    if (!btn) return;
    btn.setAttribute('aria-pressed', String(visible));
    btn.title = visible ? 'Скрыть название' : 'Показать название';
    btn.setAttribute('aria-label', visible ? 'Скрыть название виджета' : 'Показать название виджета');
    btn.innerHTML = wbIcon(visible ? 'i-eye' : 'i-eye-off');
  }

  function wbToggleTitle(id) {
    const widget = wbWidgets.find((item) => item.id === id);
    if (!widget) return;
    widget.showTitle = widget.showTitle === false;
    wbSave();
    const el = wbCanvas?.querySelector(`[data-widget-id="${CSS.escape(id)}"]`);
    wbApplyTitleVisibility(el, widget);
    const title = WB_TYPES[widget.type]?.title || 'Виджет';
    toast(widget.showTitle ? `Название «${title}» показано` : `Название «${title}» скрыто`);
  }

  function wbWidgetHtml(widget) {
    const def = WB_TYPES[widget.type];
    const compact = wbIsCompact();
    const titleHidden = widget.showTitle === false;
    return `<article class="wb-widget${titleHidden ? ' is-title-hidden' : ''}" data-widget-id="${wbEsc(widget.id)}" data-widget-type="${widget.type}"${compact ? '' : ` style="${wbBox(widget)}"`}>
      <div class="wb-content">
        <header class="wb-head">
          <span class="wb-icon">${wbIcon(def.icon)}</span>
          <span class="wb-title">${wbEsc(def.title)}</span>
          <span class="wb-meta">${wbEsc(wbWidgetMeta(widget))}</span>
          ${wbTitleToggleHtml(widget)}
          <button class="wb-remove" type="button" data-widget-remove="${wbEsc(widget.id)}" title="Убрать виджет" aria-label="Убрать виджет ${wbEsc(def.title)}">${wbIcon('i-x')}</button>
        </header>
        <div class="wb-body">${wbWidgetBody(widget)}</div>
      </div>
      ${['n', 'e', 's', 'w', 'ne', 'nw', 'se', 'sw'].map((dir) => `<span class="wb-resize wb-resize-${dir}" data-wb-resize="${dir}" aria-hidden="true"></span>`).join('')}
    </article>`;
  }

  function wbUpdateHints() {
    const compact = wbIsCompact();
    if (wbHint) {
      wbHint.textContent = compact
        ? 'Нажмите на карточку, чтобы добавить её на экран. На узком экране виджеты выстраиваются лентой, а кнопка с глазом скрывает название.'
        : 'Перетащите карточку в любое место экрана или нажмите на неё. На экране карточки двигают за любую часть, меняют размер за угол или грань, а кнопка с глазом скрывает название.';
    }
  }

  function wbRender() {
    if (!wbCanvas) return;
    const compact = wbIsCompact();
    wbWasCompact = compact;
    const list = compact
      ? [...wbWidgets].sort((a, b) => a.y - b.y || a.x - b.x)
      : wbWidgets;
    wbCanvas.classList.toggle('is-compact', compact);
    wbCanvas.innerHTML = list.length
      ? list.map(wbWidgetHtml).join('')
      : (wbEditing
        ? `<div class="wb-empty">${compact
          ? 'Нажмите на карточку в панели виджетов, чтобы добавить её на главный экран.'
          : 'Перетащите виджет из правой панели в любое место экрана.'}</div>`
        : '');
    wbUpdateHints();
    wbUpdateHeight();
    wbUpdateClock();
  }

  function wbRenderLibrary() {
    if (!wbLibraryList) return;
    const groups = ['main', 'productivity', 'system', 'other'];
    wbLibraryList.innerHTML = groups.map((group) => {
      const cards = Object.entries(WB_TYPES)
        .filter(([, def]) => def.category === group)
        .map(([type, def]) => `<button class="wb-lib-item" type="button" data-widget-add="${type}" title="Перетащите на экран или нажмите, чтобы добавить">
          <span class="wb-lib-grip" aria-hidden="true"></span>
          <span class="wb-lib-icon">${wbIcon(def.icon)}</span>
          <span class="wb-lib-copy"><b>${wbEsc(def.title)}</b><span>${wbEsc(def.desc)}</span></span>
          <span class="wb-lib-add" aria-hidden="true">+</span>
        </button>`).join('');
      if (!cards) return '';
      return `<section class="wb-lib-group"><h4>${WB_CATEGORY_LABELS[group]}</h4><div class="wb-lib-list">${cards}</div></section>`;
    }).join('');
  }

  function wbUpdateClock() {
    const now = new Date();
    const time = now.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
    const date = wbToday(false);
    wbCanvas?.querySelectorAll('[data-widget-clock-time]').forEach((node) => { node.textContent = time; });
    wbCanvas?.querySelectorAll('[data-widget-clock-date]').forEach((node) => { node.textContent = date; });
  }

  function wbEnsureVisible(el) {
    if (!el || !wbCanvasWrap || wbIsCompact()) return;
    const wrapRect = wbCanvasWrap.getBoundingClientRect();
    const rect = el.getBoundingClientRect();
    if (rect.bottom > wrapRect.bottom - 8) {
      wbCanvasWrap.scrollTo({ top: wbCanvasWrap.scrollTop + rect.bottom - wrapRect.bottom + 12, behavior: 'smooth' });
    } else if (rect.top < wrapRect.top + 8) {
      wbCanvasWrap.scrollTo({ top: Math.max(0, wbCanvasWrap.scrollTop + rect.top - wrapRect.top - 12), behavior: 'smooth' });
    }
  }

  function wbVisibleRows() {
    if (!wbCanvas || !wbCanvasWrap) return 48;
    const wrapRect = wbCanvasWrap.getBoundingClientRect();
    const canvasRect = wbCanvas.getBoundingClientRect();
    return Math.max(WB_MIN_H, Math.floor((wrapRect.bottom - canvasRect.top - WB_GAP) / WB_ROW_STEP));
  }

  function wbDropTarget(clientX, clientY, width, height) {
    if (!wbCanvas || !wbCanvasWrap || wbIsCompact()) return null;
    const wrapRect = wbCanvasWrap.getBoundingClientRect();
    const pad = 8;
    if (clientX < wrapRect.left - pad || clientX > wrapRect.right + pad
        || clientY < wrapRect.top - pad || clientY > wrapRect.bottom + pad) return null;
    const rect = wbCanvas.getBoundingClientRect();
    const stepX = (wbCanvas.clientWidth - WB_GAP) / WB_COLS;
    if (stepX <= 0) return null;
    const stepY = WB_ROW_STEP;
    const x = wbClamp(Math.round((clientX - rect.left - WB_GAP - (width * stepX - WB_GAP) / 2) / stepX), 0, WB_COLS - width);
    const maxY = Math.max(0, wbVisibleRows() - height);
    const y = wbClamp(Math.round((clientY - rect.top - WB_GAP - (height * stepY - WB_GAP) / 2) / stepY), 0, maxY);
    return { x, y };
  }

  function wbSetEditing(open, options = {}) {
    if (!wbDrawer) return;
    const next = Boolean(open);
    if (next) {
      if (document.body.dataset.view !== 'chat' && typeof navigateToView === 'function') navigateToView('chat');
      if (document.body.dataset.chatState !== 'home' && typeof showHome === 'function') showHome();
      if (sidebarOpen) setSidebar(false);
    } else {
      if (wbDrag) wbFinishDrag();
      if (wbLibDrag) wbEndLibDrag(false, 0, 0);
    }
    wbEditing = next;
    wbDrawer.classList.toggle('open', next);
    wbDrawer.setAttribute('aria-hidden', String(!next));
    if ('inert' in wbDrawer) wbDrawer.inert = !next;
    else if (next) wbDrawer.removeAttribute('inert');
    else wbDrawer.setAttribute('inert', '');
    document.body.classList.toggle('widgets-editing', next);
    wbHomeBtn?.classList.toggle('active', next);
    wbHomeBtn?.setAttribute('aria-expanded', String(next));
    wbRender();
    if (next) {
      requestAnimationFrame(() => {
        wbLibraryList?.querySelector('.wb-lib-item')?.focus({ preventScroll: true });
      });
    } else if (options.restoreFocus) {
      requestAnimationFrame(() => wbHomeBtn?.focus({ preventScroll: true }));
    }
  }

  function wbClose(options = {}) {
    wbSetEditing(false, { restoreFocus: options.restoreFocus !== false });
  }

  function wbFindSpot(width, height) {
    const fits = (x, y) => wbWidgets.every((widget) => (
      x + width <= widget.x || x >= widget.x + widget.w
      || y + height <= widget.y || y >= widget.y + widget.h
    ));
    // Сначала свободное место, не залезающее на левую рейку и верхнюю панель.
    for (let y = WB_SUB; y < 80 * WB_SUB; y += 1) {
      for (let x = WB_SUB; x <= WB_COLS - width; x += 1) {
        if (fits(x, y)) return { x, y };
      }
    }
    for (let y = 0; y < 80 * WB_SUB; y += 1) {
      for (let x = 0; x <= WB_COLS - width; x += 1) {
        if (fits(x, y)) return { x, y };
      }
    }
    return { x: 0, y: Math.max(0, ...wbWidgets.map((widget) => widget.y + widget.h)) };
  }

  function wbAdd(type, position) {
    const def = WB_TYPES[type];
    if (!def) return;
    const width = wbClamp(def.w || 16, WB_MIN_W, WB_COLS);
    const height = wbClamp(def.h || 16, WB_MIN_H, WB_MAX_H);
    let x;
    let y;
    if (position && Number.isFinite(Number(position.x)) && Number.isFinite(Number(position.y))) {
      x = wbClamp(Math.round(Number(position.x)), 0, WB_COLS - width);
      y = Math.max(0, Math.round(Number(position.y)));
    } else {
      const spot = wbFindSpot(width, height);
      x = spot.x;
      y = spot.y;
    }
    const id = `wb-${type}-${Date.now().toString(36)}-${Math.floor(Math.random() * 1000)}`;
    wbWidgets.push({
      id,
      type,
      x,
      y,
      w: width,
      h: height,
      text: '',
      showTitle: true,
    });
    wbSave();
    wbRender();
    toast(`Виджет «${def.title}» добавлен`);
    if (wbIsCompact()) wbSetEditing(false, { restoreFocus: false });
    requestAnimationFrame(() => {
      const el = wbCanvas?.querySelector(`[data-widget-id="${CSS.escape(id)}"]`);
      if (!el) return;
      if (wbIsCompact()) el.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
      else wbEnsureVisible(el);
    });
  }

  function wbRemove(id) {
    const widget = wbWidgets.find((item) => item.id === id);
    if (!widget) return;
    wbWidgets = wbWidgets.filter((item) => item.id !== id);
    wbSave();
    wbRender();
    toast(`Виджет «${WB_TYPES[widget.type].title}» убран`);
  }

  function wbClearSettle(el) {
    if (!el) return;
    if (el._wbSettleTimer) {
      clearTimeout(el._wbSettleTimer);
      el._wbSettleTimer = 0;
    }
    el.classList.remove('is-settling');
  }

  function wbSettleWidget(el) {
    if (!el) return;
    if (el._wbSettleTimer) clearTimeout(el._wbSettleTimer);
    el.classList.add('is-settling');
    el._wbSettleTimer = setTimeout(() => {
      el._wbSettleTimer = 0;
      el.classList.remove('is-settling');
    }, 240);
  }

  function wbFinishDrag() {
    if (!wbDrag) return;
    const drag = wbDrag;
    const widget = wbWidgets.find((item) => item.id === drag.id);
    drag.el?.classList.remove('is-dragging', 'is-resizing');
    if (drag.el) delete drag.el.dataset.wbResizeAxis;
    wbDrag = null;
    if (!widget) return;
    const changed = widget.x !== drag.start.x || widget.y !== drag.start.y
      || widget.w !== drag.start.w || widget.h !== drag.start.h;
    if (changed) {
      if (drag.mode === 'move') wbSettleWidget(drag.el);
      wbSave();
      wbUpdateHeight();
    }
  }

  function wbUpdatePlayerWidget(el) {
    const body = el.querySelector('.wb-body');
    if (!body) return;
    const top = body.querySelector('.wb-player-top');
    if (!top) {
      body.innerHTML = wbWidgetBody({ id: el.dataset.widgetId, type: 'player' });
      return;
    }
    const title = wbRead('#hwTrackTitle') || 'Ничего не играет';
    const artist = wbRead('#hwTrackArtist') || '—';
    const src = wbRead('#hwTrackSrc');
    const idle = $('#hwPlayer')?.classList.contains('is-idle') || false;
    const playUse = ($('#homePlay use')?.getAttribute('href') || '#i-play').replace(/^#/, '');
    const playTitle = $('#homePlay')?.title || 'Воспроизвести';
    const seek = $('#hwSeek')?.style.width || '0%';

    const titleNode = top.querySelector('.wb-player-title b');
    if (titleNode && titleNode.textContent !== title) titleNode.textContent = title;
    const subNode = top.querySelector('.wb-player-title span');
    const sub = artist + (src ? ` · ${src}` : '');
    if (subNode && subNode.textContent !== sub) subNode.textContent = sub;
    const progress = body.querySelector('.wb-progress b');
    if (progress && progress.style.width !== seek) progress.style.width = seek;

    const artBox = top.querySelector('.wb-player-art');
    if (artBox) {
      const art = !idle && homePlayerArt && !playerArtBlocked(homePlayerArt)
        ? homePlayerArt : '';
      let img = artBox.querySelector('.wb-player-art-img');
      if (!art) {
        if (img) img.remove();
        artBox.dataset.art = '';
        artBox.classList.remove('has-art');
      } else if (!img || img.dataset.art !== art) {
        // Свежий <img> на смену обложки: без старого src и старых ошибок.
        if (img) img.remove();
        img = document.createElement('img');
        img.className = 'wb-player-art-img';
        img.alt = '';
        img.decoding = 'async';
        img.dataset.art = art;
        artBox.dataset.art = art;
        artBox.classList.add('has-art');
        artBox.appendChild(img);
        img.src = art;
      } else {
        artBox.dataset.art = art;
        artBox.classList.add('has-art');
      }
    }

    const playBtn = body.querySelector('[data-wb-player="play"]');
    if (playBtn) {
      playBtn.disabled = idle;
      playBtn.title = playTitle;
      const use = playBtn.querySelector('use');
      if (use) use.setAttribute('href', '#' + playUse);
    }
    ['prev', 'next'].forEach((cmd) => {
      const btn = body.querySelector(`[data-wb-player="${cmd}"]`);
      if (btn) btn.disabled = idle;
    });
  }

  function wbRefreshLive() {
    if (!wbCanvas || !wbWidgets.length) return;
    const active = document.activeElement;
    wbCanvas.querySelectorAll('.wb-widget').forEach((el) => {
      const widget = wbWidgets.find((item) => item.id === el.dataset.widgetId);
      if (!widget || !WB_LIVE_TYPES.has(widget.type)) return;
      if (el.classList.contains('is-dragging') || el.classList.contains('is-resizing')) return;
      if (widget.type === 'player' && el.querySelector('.wb-player-top')) {
        // Обновляем плеер точечно, не пересоздавая кнопки: фокус на
        // кнопке паузы больше не замораживает смену обложки и трека.
        wbUpdatePlayerWidget(el);
        return;
      }
      if (active && el.contains(active)) return;
      const body = el.querySelector('.wb-body');
      if (body) body.innerHTML = wbWidgetBody(widget);
    });
  }

  function wbLibMiniHtml(def) {
    return `<span class="wb-lib-icon">${wbIcon(def.icon)}</span><span class="wb-lib-ghost-copy"><b>${wbEsc(def.title)}</b><span>${wbEsc(def.desc)}</span></span><span class="wb-lib-add" aria-hidden="true">+</span>`;
  }

  function wbCreateLibGhost(widgetType) {
    const def = WB_TYPES[widgetType];
    const ghost = document.createElement('div');
    ghost.className = 'wb-lib-ghost';
    ghost.setAttribute('aria-hidden', 'true');
    ghost.innerHTML = wbLibMiniHtml(def);
    document.body.appendChild(ghost);
    return ghost;
  }

  function wbCreateDropPreview(widgetType) {
    const def = WB_TYPES[widgetType];
    const preview = document.createElement('div');
    preview.className = 'wb-drop-preview';
    preview.setAttribute('aria-hidden', 'true');
    preview.innerHTML = `<div class="wb-drop-mini">${wbLibMiniHtml(def)}</div>`;

    // Настоящий виджет внутри превью: та же разметка, темы и адаптация,
    // чтобы при перетаскивании карточка плавно превращалась в готовый виджет.
    const tpl = document.createElement('template');
    tpl.innerHTML = wbWidgetHtml({ id: 'wb-lib-preview', type: widgetType, x: 0, y: 0, w: 8, h: 8, text: '' }).trim();
    const widget = tpl.content.firstElementChild;
    if (widget) {
      widget.className = 'wb-widget wb-lib-widget';
      widget.removeAttribute('style');
      widget.setAttribute('aria-hidden', 'true');
      widget.setAttribute('inert', '');
      preview.appendChild(widget);
    }

    wbCanvas?.appendChild(preview);
    wbUpdateClock();
    return preview;
  }

  function wbPositionLibGhost(event) {
    if (!wbLibDrag || !wbLibDrag.ghost) return;
    wbLibDrag.ghost.style.left = `${event.clientX}px`;
    wbLibDrag.ghost.style.top = `${event.clientY}px`;
  }

  function wbSetPreviewBox(preview, box) {
    preview.style.display = 'block';
    preview.style.left = `${box.left}px`;
    preview.style.top = `${box.top}px`;
    preview.style.width = `${box.width}px`;
    preview.style.height = `${box.height}px`;
  }

  function wbLibMiniBox(drag, clientX, clientY) {
    if (!wbCanvas) return null;
    const rect = wbCanvas.getBoundingClientRect();
    const width = drag.ghost?.offsetWidth || Math.min(252, window.innerWidth - 24);
    const height = drag.ghost?.offsetHeight || 54;
    return {
      left: clientX - rect.left - width / 2,
      top: clientY - rect.top - height / 2,
      width,
      height,
    };
  }

  function wbDropBox(drag, pos) {
    if (!wbCanvas) return null;
    const stepX = (wbCanvas.clientWidth - WB_GAP) / WB_COLS;
    return {
      left: WB_GAP + pos.x * stepX,
      top: WB_GAP + pos.y * WB_ROW_STEP,
      width: drag.w * stepX - WB_GAP,
      height: drag.h * WB_ROW_STEP - WB_GAP,
    };
  }

  function wbUpdateDropPreview(clientX, clientY) {
    const drag = wbLibDrag;
    if (!drag || !drag.preview) return;
    if (drag.previewHideTimer) {
      clearTimeout(drag.previewHideTimer);
      drag.previewHideTimer = 0;
    }
    const pos = wbDropTarget(clientX, clientY, drag.w, drag.h);
    drag.dropTarget = pos;

    if (!pos) {
      if (drag.previewActive) {
        drag.previewActive = false;
        const mini = wbLibMiniBox(drag, clientX, clientY);
        if (mini) wbSetPreviewBox(drag.preview, mini);
        drag.preview.classList.remove('is-widget');
        drag.ghost?.classList.remove('is-morphing');
        const preview = drag.preview;
        drag.previewHideTimer = setTimeout(() => {
          drag.previewHideTimer = 0;
          if (wbLibDrag === drag && !drag.dropTarget) preview.style.display = 'none';
        }, 300);
      }
      return;
    }

    const box = wbDropBox(drag, pos);
    if (!box) return;
    if (!drag.previewActive) {
      // Сначала показываем маленькую плитку в точке захвата, затем в
      // следующем кадре запускаем CSS-переход к размеру будущего виджета.
      drag.previewActive = true;
      drag.preview.classList.remove('is-widget');
      const mini = wbLibMiniBox(drag, clientX, clientY);
      if (mini) wbSetPreviewBox(drag.preview, mini);
      void drag.preview.offsetWidth;
      wbSetPreviewBox(drag.preview, box);
      drag.preview.classList.add('is-widget');
    } else {
      wbSetPreviewBox(drag.preview, box);
    }
    drag.ghost?.classList.add('is-morphing');
  }

  function wbLibDragLoop() {
    const drag = wbLibDrag;
    if (!drag || !drag.moved) {
      wbLibFrame = 0;
      return;
    }
    if (wbCanvasWrap) {
      const rect = wbCanvasWrap.getBoundingClientRect();
      const edge = 48;
      let dy = 0;
      if (drag.lastY < rect.top + edge) dy = -Math.ceil((rect.top + edge - drag.lastY) / 5);
      else if (drag.lastY > rect.bottom - edge) dy = Math.ceil((drag.lastY - (rect.bottom - edge)) / 5);
      if (dy && wbDropTarget(drag.lastX, drag.lastY, drag.w, drag.h)) {
        wbCanvasWrap.scrollTop += dy;
        wbUpdateDropPreview(drag.lastX, drag.lastY);
      }
    }
    wbLibFrame = requestAnimationFrame(wbLibDragLoop);
  }

  function wbBeginLibDrag() {
    const drag = wbLibDrag;
    if (!drag) return;
    drag.moved = true;
    drag.ghost = wbCreateLibGhost(drag.type);
    drag.preview = wbCreateDropPreview(drag.type);
    drag.previewActive = false;
    drag.previewHideTimer = 0;
    drag.item.classList.add('is-dragging');
    document.body.classList.add('wb-lib-dragging');
    wbPositionLibGhost({ clientX: drag.lastX, clientY: drag.lastY });
    wbUpdateDropPreview(drag.lastX, drag.lastY);
    if (!wbLibFrame) wbLibFrame = requestAnimationFrame(wbLibDragLoop);
  }

  function wbEndLibDrag(drop, clientX, clientY) {
    const drag = wbLibDrag;
    if (!drag) return;
    wbLibDrag = null;
    if (wbLibFrame) {
      cancelAnimationFrame(wbLibFrame);
      wbLibFrame = 0;
    }
    try {
      if (drag.item?.hasPointerCapture?.(drag.pointerId)) drag.item.releasePointerCapture(drag.pointerId);
    } catch {}
    drag.item?.classList.remove('is-dragging');
    drag.ghost?.remove();
    if (drag.previewHideTimer) clearTimeout(drag.previewHideTimer);
    drag.preview?.remove();
    document.body.classList.remove('wb-lib-dragging');
    if (drag.moved) {
      wbLibSuppressClick = true;
      setTimeout(() => { wbLibSuppressClick = false; }, 0);
    }
    if (drop && drag.moved) {
      const pos = wbDropTarget(clientX, clientY, drag.w, drag.h);
      if (pos) wbAdd(drag.type, pos);
    }
  }

  function wbInitWidgets() {
    wbWidgets = wbLoad();
    wbRenderLibrary();
    wbHomeBtn?.setAttribute('aria-expanded', 'false');
    wbHomeBtn?.addEventListener('click', () => {
      if (wbEditing) wbClose();
      else wbSetEditing(true);
    });
    $('#widgetsDone')?.addEventListener('click', () => wbClose());
    $('#widgetsReset')?.addEventListener('click', () => {
      if (!wbWidgets.length) { toast('На главной пока нет виджетов'); return; }
      if (!window.confirm('Убрать все виджеты с главного экрана?')) return;
      wbWidgets = [];
      wbSave();
      wbRender();
      wbCanvasWrap?.scrollTo({ top: 0, behavior: 'smooth' });
      toast('Виджеты убраны с главной');
    });

    wbLibraryList?.addEventListener('click', (event) => {
      const item = event.target.closest('[data-widget-add]');
      if (!item) return;
      if (wbLibSuppressClick) {
        wbLibSuppressClick = false;
        return;
      }
      wbAdd(item.dataset.widgetAdd);
    });
    wbLibraryList?.addEventListener('pointerdown', (event) => {
      if (!wbEditing || wbIsCompact() || event.button !== 0) return;
      const item = event.target.closest('.wb-lib-item');
      if (!item) return;
      const def = WB_TYPES[item.dataset.widgetAdd];
      if (!def) return;
      wbLibDrag = {
        type: item.dataset.widgetAdd,
        item,
        pointerId: event.pointerId,
        startX: event.clientX,
        startY: event.clientY,
        lastX: event.clientX,
        lastY: event.clientY,
        moved: false,
        w: wbClamp(def.w || 16, WB_MIN_W, WB_COLS),
        h: wbClamp(def.h || 16, WB_MIN_H, WB_MAX_H),
        ghost: null,
        preview: null,
        previewActive: false,
        previewHideTimer: 0,
        dropTarget: null,
      };
      try {
        item.setPointerCapture(event.pointerId);
      } catch {}
    });

    wbCanvas?.addEventListener('click', (event) => {
      const titleToggle = event.target.closest('[data-widget-title-toggle]');
      if (titleToggle) { wbToggleTitle(titleToggle.dataset.widgetTitleToggle); return; }
      const remove = event.target.closest('[data-widget-remove]');
      if (remove) { wbRemove(remove.dataset.widgetRemove); return; }
      const player = event.target.closest('[data-wb-player]');
      if (player) {
        const target = player.dataset.wbPlayer === 'prev' ? $('#hwPrev')
          : player.dataset.wbPlayer === 'next' ? $('#hwNext') : $('#homePlay');
        if (target) target.click();
        return;
      }
      const action = event.target.closest('[data-wb-action]');
      if (action) {
        if (action.dataset.wbAction === 'optimize') toast('Оптимизация: можно освободить 4,2 ГБ');
        if (action.dataset.wbAction === 'focus') toast('Фокус на 25 минут запущен');
      }
    });
    wbCanvas?.addEventListener('change', (event) => {
      const checkbox = event.target.closest('[data-wb-task]');
      if (checkbox) checkbox.closest('.wb-task')?.classList.toggle('done', checkbox.checked);
    });
    wbCanvas?.addEventListener('input', (event) => {
      const notes = event.target.closest('[data-widget-note]');
      if (!notes) return;
      const widget = wbWidgets.find((item) => item.id === notes.closest('.wb-widget')?.dataset.widgetId);
      if (!widget) return;
      widget.text = notes.value;
      clearTimeout(wbNoteTimer);
      wbNoteTimer = setTimeout(wbSave, 300);
    });

    wbCanvas?.addEventListener('pointerdown', (event) => {
      if (!wbEditing || event.button !== 0 || wbIsCompact()) return;
      const el = event.target.closest('.wb-widget');
      if (!el) return;
      const resize = event.target.closest('[data-wb-resize]');
      // Тянуть карточку можно за любую её часть; исключение — только
      // интерактивные элементы, которым нужен обычный клик или ввод.
      if (!resize && event.target.closest('button, input, textarea, select, a, label, [contenteditable="true"]')) return;
      const widget = wbWidgets.find((item) => item.id === el.dataset.widgetId);
      if (!widget || !wbCanvas) return;
      const stepX = (wbCanvas.clientWidth - WB_GAP) / WB_COLS;
      const dir = resize?.dataset.wbResize || '';
      wbDrag = {
        id: widget.id,
        el,
        mode: resize ? 'resize' : 'move',
        dir,
        pointerId: event.pointerId,
        start: { x: widget.x, y: widget.y, w: widget.w, h: widget.h },
        startX: event.clientX,
        startY: event.clientY,
        stepX,
        stepY: WB_ROW_STEP,
      };
      wbClearSettle(el);
      el.style.zIndex = String(++wbZ);
      if (resize) {
        const axis = dir === 'n' || dir === 's' ? 'ns'
          : dir === 'e' || dir === 'w' ? 'ew'
            : dir === 'ne' || dir === 'sw' ? 'nesw' : 'nwse';
        el.dataset.wbResizeAxis = axis;
      } else {
        delete el.dataset.wbResizeAxis;
      }
      el.classList.add(resize ? 'is-resizing' : 'is-dragging');
      event.preventDefault();
    });

    document.addEventListener('pointermove', (event) => {
      if (wbLibDrag && event.pointerId === wbLibDrag.pointerId) {
        wbLibDrag.lastX = event.clientX;
        wbLibDrag.lastY = event.clientY;
        if (!wbLibDrag.moved
            && Math.hypot(event.clientX - wbLibDrag.startX, event.clientY - wbLibDrag.startY) >= 6) {
          wbBeginLibDrag();
        }
        if (wbLibDrag.moved) {
          wbPositionLibGhost(event);
          wbUpdateDropPreview(event.clientX, event.clientY);
          event.preventDefault();
        }
      }
      if (!wbDrag || event.pointerId !== wbDrag.pointerId) return;
      const widget = wbWidgets.find((item) => item.id === wbDrag.id);
      if (!widget) return;
      const dx = Math.round((event.clientX - wbDrag.startX) / wbDrag.stepX);
      const dy = Math.round((event.clientY - wbDrag.startY) / wbDrag.stepY);
      if (wbDrag.mode === 'move') {
        const maxY = Math.max(0, wbVisibleRows() - widget.h);
        widget.x = wbClamp(wbDrag.start.x + dx, 0, WB_COLS - widget.w);
        widget.y = wbClamp(wbDrag.start.y + dy, 0, maxY);
      } else {
        const start = wbDrag.start;
        const dir = wbDrag.dir || 'se';
        let x = start.x;
        let y = start.y;
        let w = start.w;
        let h = start.h;
        if (dir.includes('e')) {
          w = wbClamp(start.w + dx, WB_MIN_W, WB_COLS - start.x);
        } else if (dir.includes('w')) {
          const right = start.x + start.w;
          x = wbClamp(start.x + dx, 0, right - WB_MIN_W);
          w = right - x;
        }
        if (dir.includes('s')) {
          const maxH = Math.max(WB_MIN_H, Math.min(WB_MAX_H, wbVisibleRows() - start.y));
          h = wbClamp(start.h + dy, WB_MIN_H, maxH);
        } else if (dir.includes('n')) {
          const bottom = start.y + start.h;
          const lower = Math.max(0, bottom - WB_MAX_H);
          const upper = Math.max(lower, bottom - WB_MIN_H);
          y = wbClamp(start.y + dy, lower, upper);
          h = bottom - y;
        }
        widget.x = x;
        widget.y = y;
        widget.w = w;
        widget.h = h;
      }
      wbApplyBox(widget);
      wbUpdateHeight();
      event.preventDefault();
    });
    document.addEventListener('pointerup', (event) => {
      if (wbLibDrag && event.pointerId === wbLibDrag.pointerId) {
        const moved = wbLibDrag.moved;
        wbEndLibDrag(moved, event.clientX, event.clientY);
        return;
      }
      if (wbDrag && event.pointerId === wbDrag.pointerId) wbFinishDrag();
    });
    document.addEventListener('pointercancel', (event) => {
      if (wbLibDrag && event.pointerId === wbLibDrag.pointerId) {
        wbEndLibDrag(false, 0, 0);
        return;
      }
      if (wbDrag && event.pointerId === wbDrag.pointerId) wbFinishDrag();
    });
    document.addEventListener('keydown', (event) => {
      if (event.key !== 'Escape' || !wbEditing) return;
      const tag = event.target?.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || event.target?.isContentEditable) return;
      if (wbLibDrag) {
        wbEndLibDrag(false, 0, 0);
        return;
      }
      wbClose();
    });
    window.addEventListener('resize', () => {
      const compact = wbIsCompact();
      if (compact !== wbWasCompact) {
        if (wbLibDrag) wbEndLibDrag(false, 0, 0);
        if (wbDrag) wbFinishDrag();
        wbRender();
      }
    });
    setInterval(wbUpdateClock, 30000);

    window.__closeWidgetEditor = () => {
      if (wbEditing) wbClose({ restoreFocus: false });
    };
    window.__wbRefreshLive = wbRefreshLive;

    wbRenderLibrary();
    wbRender();
    refreshWidgets();
  }

  wbInitWidgets();

  applyColorScheme(getColorScheme());
  applyColorTheme(getColorTheme());
  applyBackground(getBackground());
  applyAppearance(getAppearance());
  applyTimerAppearance(getTimerAppearance());
  applyCompanionEnabled(getCompanionEnabled());
  void loadThemeFromServer();
  void loadIslandSettings();
  applyTopbarStyle(getTopbarStyle());
  initCustomSelects();
  setSidebar(false);
  setChatState('home');
  applyRouteFromLocation({ animateTabs: false });
  window.addEventListener('popstate', () => applyRouteFromLocation());
  void bottomComposer?.offsetHeight;
  document.body.classList.add('is-ready');

  /* ── профиль пользователя и мост для первого знакомства ────────── */
  const USER_NAME_KEY = PROFILE_STORAGE.name;
  const readUserName = () => currentUserProfile.name || '';
  const applyUserName = (value) => {
    const merged = applyUserProfile(
      { ...currentUserProfile, name: value }, { fields: false });
    return merged.name;
  };
  applyUserName(readUserName());
  syncSettingsProfileFields(currentUserProfile);
  void loadUserProfile();
  window.__astraOnboardingBridge = {
    getUserName: readUserName,
    getUserProfile() {
      return { ...currentUserProfile };
    },
    setUserName(value) {
      const merged = applyUserProfile(
        { ...currentUserProfile, name: value }, { fields: false });
      return merged.name;
    },
    setUserProfile(profile) {
      const src = profile && typeof profile === 'object' ? profile : {};
      const next = {
        name: 'name' in src ? src.name : currentUserProfile.name,
        birth_date: 'birth_date' in src ? src.birth_date : currentUserProfile.birth_date,
        about: 'about' in src ? src.about : currentUserProfile.about,
      };
      const merged = applyUserProfile(next);
      return postUserProfile(merged).then((res) => {
        if (res && res.ok && res.profile) applyUserProfile(res.profile);
        return res;
      });
    },
    getModelChoice() {
      return getCompanionEnabled() ? getCompanionModel() : 'none';
    },
    applyModelChoice(choice) {
      if (choice === 'none') {
        applyCompanionEnabled(false, true);
        return 'none';
      }
      const model = normalizeCompanionModel(choice);
      applyCompanionEnabled(true, true);
      if (model !== getCompanionModel()) {
        setCompanionModel(model, { toast: false });
      } else {
        renderCompanionSettings();
        notifyCompanionSettings(COMPANION_MODEL_KEY);
      }
      return model;
    },
  };

  let riseFrame = 0;
  window.addEventListener('resize', () => {
    cancelAnimationFrame(riseFrame);
    riseFrame = requestAnimationFrame(updateComposerRise);
  });
  document.fonts?.ready.then(updateComposerRise).catch(() => {});

  playToggle?.addEventListener('click', () => {
    playing = !playing;
    const use = playToggle.querySelector('use');
    use?.setAttribute('href', playing ? '#i-pause' : '#i-play');
    playToggle.setAttribute('aria-label', playing ? 'Пауза' : 'Воспроизвести');
  });
})();
