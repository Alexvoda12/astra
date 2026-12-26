(() => {
  'use strict';

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const AGENT_KEY = 'astra.agents.selectedAgent.v1';
  const MAX_EVENTS = 3500;

  const els = {
    list: $('#agentsList'),
    count: $('#agentsCountBadge'),
    refresh: $('#agentsRefresh'),
    securityNote: $('#agentsSecurityNote'),
    modesCard: $('#agentsModesCard'),
    modesBadge: $('#agentsModesBadge'),
    astraMode: $('#astraPermissionMode'),
    agentsDefaultMode: $('#agentsDefaultPermissionMode'),
    modeWarning: $('#agentsModeWarning'),
    modesHint: $('#agentsModesHint'),
    activePill: $('#agentsActivePill'),
    activeText: $('#agentsActiveText'),
    launchCard: $('#agentsLaunchCard'),
    launchAgent: $('#agentsLaunchAgent'),
    form: $('#agentsForm'),
    cwd: $('#agentsCwd'),
    cwdHint: $('#agentsCwdHint'),
    provider: $('#agentsProvider'),
    model: $('#agentsModel'),
    providerOptions: $('#agentsProviderOptions'),
    modelOptions: $('#agentsModelOptions'),
    selectionHint: $('#agentsSelectionHint'),
    selectionReset: $('#agentsSelectionReset'),
    permissionMode: $('#agentsPermissionMode'),
    permissionHint: $('#agentsPermissionHint'),
    commandPreview: $('#agentsCommandPreview'),
    prompt: $('#agentsPrompt'),
    formHint: $('#agentsFormHint'),
    startBtn: $('#agentsStartBtn'),
    history: $('#agentsHistory'),
    historyRefresh: $('#agentsHistoryRefresh'),
    emptyState: $('#agentsEmptyState'),
    sessionWrap: $('#agentsSessionWrap'),
    sessionIcon: $('#agentsSessionIcon use'),
    sessionName: $('#agentsSessionName'),
    sessionPrompt: $('#agentsSessionPrompt'),
    sessionStatus: $('#agentsSessionStatus'),
    sessionCwd: $('#agentsSessionCwd'),
    sessionProvider: $('#agentsSessionProvider'),
    sessionPermissionMode: $('#agentsSessionPermissionMode'),
    sessionOrigin: $('#agentsSessionOrigin'),
    sessionPermissionWarning: $('#agentsSessionPermissionWarning'),
    sessionCommand: $('#agentsSessionCommand'),
    sessionId: $('#agentsSessionId'),
    sessionExit: $('#agentsSessionExit'),
    sessionError: $('#agentsSessionError'),
    sessionErrorText: $('#agentsSessionErrorText'),
    stopBtn: $('#agentsStopBtn'),
    restartBtn: $('#agentsRestartBtn'),
    continueBtn: $('#agentsContinueBtn'),
    logsBtn: $('#agentsLogsBtn'),
    downloadLink: $('#agentsDownloadLink'),
    continueForm: $('#agentsContinueForm'),
    continuePrompt: $('#agentsContinuePrompt'),
    continueCancel: $('#agentsContinueCancel'),
    stream: $('#agentsStream'),
    streamState: $('#agentsStreamState'),
    inputForm: $('#agentsInputForm'),
    input: $('#agentsInput'),
    permissions: $('#agentsPermissions'),
    permCount: $('#agentsPermCount'),
    tools: $('#agentsTools'),
    toolCount: $('#agentsToolCount'),
    files: $('#agentsFiles'),
    fileCount: $('#agentsFileCount'),
    logModal: $('#agentsLogModal'),
    logTitle: $('#agentsLogTitle'),
    logMeta: $('#agentsLogMeta'),
    logPre: $('#agentsLogPre'),
    logClose: $('#agentsLogClose'),
    logRefresh: $('#agentsLogRefresh'),
    logCopy: $('#agentsLogCopy'),
    logDownload: $('#agentsLogDownload'),
    logNote: $('#agentsLogNote'),
  };

  const state = {
    active: false,
    loaded: false,
    loadingAgents: false,
    agents: [],
    meta: null,
    selectedAgentId: null,
    formAgentId: null,
    cwdTouched: false,
    formHintOverride: '',
    selectionHintOverride: '',
    selectionSaveTokens: {},
    permissionModes: [],
    permissions: null,
    formPermissionMode: '',
    formPermissionTouched: false,
    formPermissionAgentId: null,
    sessionModeBusy: false,
    starting: false,
    sessions: [],
    sessionsLoaded: false,
    sessionsBusy: false,
    sessionsTimer: null,
    selectedSessionId: null,
    session: null,
    events: [],
    nextCursor: 0,
    eventsTimer: null,
    eventsBusyId: null,
    autoScroll: true,
    sessionLoadToken: 0,
    sessionLoading: false,
    continueOpen: false,
    busyActions: new Set(),
    busyPermissions: new Set(),
    activeCount: 0,
    maxSessions: 8,
    logSessionId: null,
    logTimer: null,
    logBusy: false,
  };

  const STATUS_LABELS = {
    idle: 'Ожидание',
    starting: 'Запуск',
    running: 'Выполняется',
    waiting_permission: 'Ждёт разрешения',
    error: 'Ошибка',
    done: 'Готово',
    cancelled: 'Остановлена',
  };
  const ACTIVE_STATUSES = new Set(['starting', 'running', 'waiting_permission']);
  const FALLBACK_MODES = [
    { id: 'ask', label: 'С вопросом', description: 'Опасные действия и запросы разрешений ждут явного подтверждения.', risk: 'normal' },
    { id: 'deny_delete', label: 'Без удаления', description: 'Обычные действия разрешены, но удаление файлов и команд удаления запрещено.', risk: 'elevated' },
    { id: 'confirm_all', label: 'Всё с подтверждением', description: 'Каждое действие или запрос разрешения требует подтверждения пользователя.', risk: 'safe' },
    { id: 'allow_all', label: 'Разрешать всё', description: 'Полный доступ без подтверждений. Опасно: только по явной команде пользователя.', risk: 'danger' },
  ];

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch] || ch));
  }

  function safeStatus(value) {
    const s = String(value || 'idle').toLowerCase();
    return STATUS_LABELS[s] ? s : 'idle';
  }

  function statusLabel(value) {
    return STATUS_LABELS[safeStatus(value)] || String(value || '');
  }

  function isActiveStatus(value) {
    return ACTIVE_STATUSES.has(String(value || ''));
  }

  function isSessionActive() {
    return Boolean(state.session && (state.session.active || isActiveStatus(state.session.status)));
  }

  function safeIcon(value) {
    const icon = String(value || '');
    return /^i-[a-z0-9-]+$/i.test(icon) ? icon : 'i-agents';
  }

  function safeColor(value) {
    const color = String(value || '');
    return /^#[0-9a-fA-F]{3,8}$/.test(color) ? color : '#9aa4b2';
  }

  function toast(text) {
    if (typeof window.astraToast === 'function') window.astraToast(text);
  }

  function confirmAction(options) {
    if (typeof window.astraConfirm === 'function') return window.astraConfirm(options);
    return Promise.resolve(window.confirm(`${options.title || ''}\n\n${options.text || ''}`));
  }

  // ── режимы разрешений ────────────────────────────────────────────
  function permissionModesList() {
    const fromState = Array.isArray(state.permissionModes) ? state.permissionModes : [];
    const fromMeta = (state.meta && Array.isArray(state.meta.permission_modes)) ? state.meta.permission_modes : [];
    const list = fromState.length ? fromState : fromMeta;
    return list.length ? list : FALLBACK_MODES;
  }

  function modeInfo(id) {
    const key = String(id || 'ask').trim() || 'ask';
    return permissionModesList().find((m) => m.id === key)
      || FALLBACK_MODES.find((m) => m.id === key)
      || { id: key, label: key, description: '', risk: 'normal' };
  }

  function modeLabel(id) {
    return modeInfo(id).label || String(id || 'ask');
  }

  function fillModeSelect(select, selected) {
    if (!select) return;
    const modes = permissionModesList();
    const key = modes.map((m) => m.id).join(',');
    if (select.dataset.modeKey !== key) {
      select.innerHTML = modes.map((m) =>
        `<option value="${esc(m.id)}" title="${esc(m.description || '')}">${esc(m.label || m.id)}</option>`).join('');
      select.dataset.modeKey = key;
    }
    const value = String(selected || 'ask');
    if (select.value !== value) select.value = value;
  }

  function modePermissionHint(mode) {
    const key = String(mode || 'ask');
    if (key === 'allow_all') {
      return 'Опасно: агент сможет выполнять действия без подтверждений. Катастрофические команды, запись в системные каталоги и доступ к секретам остаются заблокированными.';
    }
    if (key === 'deny_delete') {
      return 'Команды удаления файлов и каталогов будут запрещены; запросы разрешения на удаление отклоняются автоматически. Остальные действия — по политике CLI.';
    }
    if (key === 'confirm_all') {
      return 'Каждое изменяющее действие и запрос разрешения должны получить подтверждение: агент получит инструкцию спрашивать перед действиями, а запросы CLI будут ждать вашего решения.';
    }
    return 'Опасные действия и запросы разрешений CLI будут ждать вашего решения в карточке сессии.';
  }

  function updateFormPermissionHint(mode) {
    if (!els.permissionHint) return;
    const info = modeInfo(mode);
    els.permissionHint.textContent = modePermissionHint(mode);
    els.permissionHint.classList.toggle('is-warning', info.id === 'deny_delete' || info.id === 'allow_all');
    els.permissionHint.classList.toggle('is-danger', info.id === 'allow_all');
  }

  function currentFormPermissionMode(agent) {
    if (agent && state.formPermissionTouched && state.formPermissionAgentId === agent.id) {
      return state.formPermissionMode || 'ask';
    }
    return (agent && agent.permission_mode) || (state.permissions && state.permissions.agents_default_mode) || 'ask';
  }

  function updateCommandPreview(agent, mode) {
    if (!els.commandPreview) return;
    const previews = agent && agent.permission_previews && typeof agent.permission_previews === 'object'
      ? agent.permission_previews : null;
    const text = (previews && previews[mode]) || (agent && agent.command_preview) || '—';
    els.commandPreview.textContent = text;
  }

  function renderPermissionSettings() {
    if (!els.astraMode || !els.agentsDefaultMode) return;
    const snap = state.permissions || (state.meta && state.meta.permissions) || {};
    const astra = snap.astra_mode || 'ask';
    const def = snap.agents_default_mode || 'ask';
    fillModeSelect(els.astraMode, astra);
    fillModeSelect(els.agentsDefaultMode, def);
    const astraInfo = modeInfo(astra);
    const defInfo = modeInfo(def);
    if (els.modesBadge) {
      const risky = astra === 'allow_all' || def === 'allow_all';
      els.modesBadge.textContent = risky ? 'опасный режим' : 'настроено';
      els.modesBadge.classList.toggle('is-pending', risky);
    }
    const warnings = [];
    if (astra === 'allow_all') warnings.push('«Разрешать всё» для Астры снимает подтверждения в её чате');
    if (def === 'allow_all') warnings.push('«Разрешать всё» для новых агентов снимает подтверждения у запускаемых сессий');
    if (els.modeWarning) {
      els.modeWarning.hidden = !warnings.length;
      els.modeWarning.textContent = warnings.length ? `${warnings.join('. ')}. Опасно: используйте только по явной команде.` : '';
      els.modeWarning.classList.toggle('is-danger', warnings.length > 0);
    }
    if (els.modesHint) {
      const current = [];
      if (astraInfo.id === 'ask' && defInfo.id === 'ask') {
        els.modesHint.textContent = 'Режим Астры действует со следующего действия в чате. Режим агентов применяется к новым сессиям; у активной сессии его можно сменить в её карточке.';
      } else {
        els.modesHint.textContent = `Астра: ${astraInfo.label} · новые агенты: ${defInfo.label}. Режим Астры действует со следующего действия, режим агентов — для новых сессий; активную сессию можно переключить в её карточке.`;
      }
    }
  }

  function applyPermissionsSnapshot(snap, options = {}) {
    if (!snap || typeof snap !== 'object') return false;
    const prev = state.permissions || {};
    const prevKey = JSON.stringify(prev);
    const nextKey = JSON.stringify(snap);
    const changed = prevKey !== nextKey;
    state.permissions = snap;
    if (state.meta) state.meta.permissions = snap;
    let agentsChanged = false;
    const effective = snap.effective_agents && typeof snap.effective_agents === 'object' ? snap.effective_agents : {};
    const overrides = snap.agents && typeof snap.agents === 'object' ? snap.agents : {};
    for (const [aid, mode] of Object.entries(effective)) {
      const agent = state.agents.find((a) => a.id === aid);
      if (!agent) continue;
      const nextOverride = overrides[aid] || '';
      if (agent.permission_mode !== mode || agent.permission_mode_override !== nextOverride) {
        agent.permission_mode = mode;
        agent.permission_mode_label = modeLabel(mode);
        agent.permission_mode_override = nextOverride;
        agentsChanged = true;
      }
    }
    if (changed && options.render !== false) {
      renderPermissionSettings();
      if (agentsChanged) renderAgents();
      renderLaunch();
    }
    return changed;
  }

  async function changeGlobalPermission(which, value) {
    const target = which === 'astra' ? 'astra' : 'agents';
    const mode = String(value || 'ask');
    const select = which === 'astra' ? els.astraMode : els.agentsDefaultMode;
    if (!select) return;
    if (mode === 'allow_all') {
      const who = which === 'astra' ? 'Астры' : 'новых агентов по умолчанию';
      const ok = await confirmAction({
        title: `Включить режим «Разрешать всё» для ${who}?`,
        text: which === 'astra'
          ? 'Астра перестанет спрашивать подтверждения перед обычными и опасными действиями. Катастрофические команды, запись в системные каталоги и доступ к секретам остаются заблокированными.'
          : 'Запускаемые агенты будут автоматически получать разрешения без вопросов пользователя. Катастрофические команды и защита секретов остаются заблокированными.',
        confirmLabel: 'Включить',
        cancelLabel: 'Отмена',
        danger: true,
        icon: 'i-agents',
      });
      if (!ok) {
        renderPermissionSettings();
        return;
      }
    }
    select.disabled = true;
    try {
      const data = await api('/api/agents/permissions', {
        method: 'POST',
        body: JSON.stringify({ target, mode }),
      });
      if (data.permissions) applyPermissionsSnapshot(data.permissions, { render: false });
      toast(which === 'astra'
        ? `Режим Астры: «${modeLabel(mode)}»`
        : `Режим новых агентов: «${modeLabel(mode)}»`);
      await refreshAgents(false);
      renderPermissionSettings();
    } catch (err) {
      toast(`Не удалось изменить режим: ${err.message || err}`);
      renderPermissionSettings();
    } finally {
      select.disabled = false;
      renderPermissionSettings();
    }
  }

  function truncate(text, max = 4000) {
    const s = String(text == null ? '' : text);
    return s.length > max ? `${s.slice(0, max)}\n… (обрезано)` : s;
  }

  function formatTime(ts) {
    const n = Number(ts);
    if (!Number.isFinite(n) || n <= 0) return '';
    const d = new Date(n * 1000);
    const now = new Date();
    const pad = (v) => String(v).padStart(2, '0');
    const hhmm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
    if (d.toDateString() === now.toDateString()) return hhmm;
    return `${pad(d.getDate())}.${pad(d.getMonth() + 1)} ${hhmm}`;
  }

  function formatBytes(n) {
    const size = Number(n) || 0;
    if (size < 1024) return `${size} Б`;
    if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} КБ`;
    return `${(size / (1024 * 1024)).toFixed(2)} МБ`;
  }

  async function api(path, options = {}) {
    const init = { ...options };
    init.headers = { 'Content-Type': 'application/json', ...(options.headers || {}) };
    const res = await fetch(path, init);
    let data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (!res.ok || (data && data.ok === false)) {
      const message = (data && (data.error || data.message)) || `HTTP ${res.status}`;
      const err = new Error(message);
      err.status = res.status;
      throw err;
    }
    return data || {};
  }

  function currentAgent() {
    return state.agents.find((a) => a.id === state.selectedAgentId) || null;
  }

  function agentById(id) {
    return state.agents.find((a) => a.id === id) || null;
  }

  // ── провайдер / модель ───────────────────────────────────────────
  function formatSelection(provider, model) {
    const p = String(provider || '').trim();
    const m = String(model || '').trim();
    if (p && m) return `${p} / ${m}`;
    if (p) return p;
    if (m) return m;
    return 'по умолчанию CLI';
  }

  function agentProviderOptions(agent) {
    const raw = agent && Array.isArray(agent.provider_options) ? agent.provider_options : [];
    return raw
      .filter((p) => p && typeof p === 'object' && p.id)
      .map((p) => ({
        id: String(p.id),
        label: String(p.label || p.id),
        models: Array.isArray(p.models) ? p.models.map((m) => String(m)).filter(Boolean) : [],
      }));
  }

  function providerOptionFor(agent, id) {
    const key = String(id || '').trim();
    if (!key) return null;
    return agentProviderOptions(agent).find((p) => p.id === key) || null;
  }

  function syncSelectionDatalists(agent) {
    if (!els.providerOptions || !els.modelOptions) return;
    const options = agentProviderOptions(agent);
    els.providerOptions.innerHTML = options.map((p) =>
      `<option value="${esc(p.id)}">${esc(p.label)}</option>`).join('');
    const provider = String(els.provider?.value || '').trim();
    const exact = options.find((p) => p.id === provider);
    let models = [];
    if (exact) {
      models = exact.models;
    } else {
      const seen = new Set();
      for (const p of options) {
        for (const m of p.models) {
          if (!seen.has(m)) { seen.add(m); models.push(m); }
        }
      }
    }
    if (models.length > 400) models = models.slice(0, 400);
    els.modelOptions.innerHTML = models.map((m) => `<option value="${esc(m)}"></option>`).join('');
  }

  function updateSelectionHint(agent) {
    if (!els.selectionHint) return;
    const override = String(state.selectionHintOverride || '').trim();
    if (override) {
      els.selectionHint.textContent = override;
      els.selectionHint.classList.add('is-error');
      return;
    }
    els.selectionHint.classList.remove('is-error');
    let text = (agent && agent.provider_hint) || '';
    if (!agent) text = 'Выберите агента слева.';
    else if (!text) text = 'Выбор провайдера и модели сохраняется отдельно для каждого агента.';
    else text = `${text} Выбор сохраняется отдельно для каждого агента.`;
    els.selectionHint.textContent = text;
  }

  function isSelectionFocused() {
    return document.activeElement === els.provider || document.activeElement === els.model;
  }

  function syncSelectionInputs(agent, force = false) {
    if (!els.provider || !els.model) return;
    if (!agent) {
      state.formAgentId = null;
      if (document.activeElement !== els.provider) els.provider.value = '';
      if (document.activeElement !== els.model) els.model.value = '';
      syncSelectionDatalists(null);
      updateSelectionHint(null);
      return;
    }
    if (!force && state.formAgentId === agent.id && isSelectionFocused()) return;
    els.provider.value = String(agent.provider != null ? agent.provider : (agent.default_provider || ''));
    els.model.value = String(agent.model != null ? agent.model : (agent.default_model || ''));
    state.formAgentId = agent.id;
    syncSelectionDatalists(agent);
    updateSelectionHint(agent);
  }

  function applyAgentInfo(info, options = {}) {
    if (!info || !info.id) return;
    const idx = state.agents.findIndex((a) => a.id === info.id);
    if (idx >= 0) state.agents[idx] = { ...state.agents[idx], ...info };
    else state.agents.push(info);
    if (state.selectedAgentId === info.id && options.syncInputs && !isSelectionFocused()) {
      syncSelectionInputs(info, true);
    }
    renderAgents();
    renderLaunch();
  }

  async function saveAgentSelection(agentId, provider, model, options = {}) {
    const token = (state.selectionSaveTokens[agentId] || 0) + 1;
    state.selectionSaveTokens[agentId] = token;
    try {
      const data = await api('/api/agents/preferences', {
        method: 'POST',
        body: JSON.stringify({ agent_id: agentId, provider, model }),
      });
      if (state.selectionSaveTokens[agentId] !== token) return null;
      state.selectionHintOverride = '';
      const info = data.agent || null;
      if (info) {
        applyAgentInfo(info, {
          syncInputs: state.selectedAgentId === info.id && !isSelectionFocused(),
        });
      }
      return info;
    } catch (err) {
      if (state.selectionSaveTokens[agentId] === token) {
        if (state.selectedAgentId === agentId) {
          state.selectionHintOverride = err.message || String(err);
          updateSelectionHint(currentAgent());
        }
        if (!options.quiet) toast(`Не удалось сохранить выбор: ${err.message || err}`);
      }
      throw err;
    }
  }

  async function handleSelectionChange() {
    const agent = currentAgent();
    if (!agent || state.starting) return;
    const provider = String(els.provider?.value || '').trim();
    const model = String(els.model?.value || '').trim();
    const savedProvider = String(agent.provider != null ? agent.provider : (agent.default_provider || '')).trim();
    const savedModel = String(agent.model != null ? agent.model : (agent.default_model || '')).trim();
    state.selectionHintOverride = '';
    updateSelectionHint(agent);
    if (provider === savedProvider && model === savedModel) return;
    try {
      await saveAgentSelection(agent.id, provider, model);
    } catch (err) {
      // Ошибка уже показана в подсказке под полями.
    }
  }

  function onProviderChange() {
    const agent = currentAgent();
    if (!agent) return;
    const provider = String(els.provider?.value || '').trim();
    const model = String(els.model?.value || '').trim();
    const opt = providerOptionFor(agent, provider);
    if (opt && opt.models.length) {
      const all = agentProviderOptions(agent);
      const inProvider = opt.models.includes(model);
      const inOther = all.some((p) => p.id !== opt.id && p.models.includes(model));
      if (!inProvider && (!model || inOther) && els.model) {
        els.model.value = opt.models[0];
      }
    } else if (!provider && agent.adapter === 'opencode' && model && !model.includes('/')) {
      if (els.model) els.model.value = '';
    }
    syncSelectionDatalists(agent);
    void handleSelectionChange();
  }

  function onModelChange() {
    syncSelectionDatalists(currentAgent());
    void handleSelectionChange();
  }

  async function resetAgentSelection() {
    const agent = currentAgent();
    if (!agent || state.starting) return;
    state.selectionSaveTokens[agent.id] = (state.selectionSaveTokens[agent.id] || 0) + 1;
    try {
      const data = await api('/api/agents/preferences', {
        method: 'POST',
        body: JSON.stringify({ agent_id: agent.id, reset: true }),
      });
      state.selectionHintOverride = '';
      if (data.agent) {
        syncSelectionInputs(data.agent, true);
        applyAgentInfo(data.agent, { syncInputs: false });
      } else {
        syncSelectionInputs(agent, true);
        renderLaunch();
      }
      toast('Провайдер и модель сброшены к значениям по умолчанию');
    } catch (err) {
      state.selectionHintOverride = err.message || String(err);
      updateSelectionHint(currentAgent());
      toast(`Не удалось сбросить выбор: ${state.selectionHintOverride}`);
    }
  }

  // ── загрузка списка агентов ──────────────────────────────────────
  async function refreshAgents(force = false) {
    if (state.loadingAgents) return null;
    state.loadingAgents = true;
    if (force) setRefreshBusy(true);
    renderAgentsLoading(force ? 'Проверяю CLI…' : 'Загружаю агентов…');
    try {
      const data = force
        ? await api('/api/agents/check', { method: 'POST', body: '{}' })
        : await api('/api/agents');
      state.agents = Array.isArray(data.agents) ? data.agents : [];
      state.meta = data;
      if (Array.isArray(data.permission_modes) && data.permission_modes.length) {
        state.permissionModes = data.permission_modes;
      } else if (data.permissions && Array.isArray(data.permissions.modes) && data.permissions.modes.length) {
        state.permissionModes = data.permissions.modes;
      }
      if (data.permissions) state.permissions = data.permissions;
      state.maxSessions = Number(data.max_sessions) || state.maxSessions;
      if (typeof data.active_sessions === 'number') state.activeCount = data.active_sessions;
      ensureSelectedAgent();
      renderPermissionSettings();
      renderAgents();
      renderLaunch();
      renderSecurityNote();
      renderActivePill();
      return data;
    } catch (err) {
      state.agentsError = err.message || String(err);
      els.list.innerHTML = `<div class="agents-empty agents-error-box"><strong>Не удалось получить список агентов</strong><span>${esc(err.message)}</span><button class="agents-btn agents-btn-ghost" type="button" data-agents-retry>Повторить</button></div>`;
      els.count.textContent = '—';
      if (force) toast(`Ошибка проверки: ${err.message}`);
      return null;
    } finally {
      state.loadingAgents = false;
      if (force) setRefreshBusy(false);
    }
  }

  function setRefreshBusy(busy) {
    if (!els.refresh) return;
    els.refresh.disabled = busy;
    const label = els.refresh.querySelector('span');
    if (label) label.textContent = busy ? 'Проверяю…' : 'Проверить установку';
    els.refresh.classList.toggle('is-busy', busy);
  }

  function ensureSelectedAgent() {
    if (!state.agents.length) {
      state.selectedAgentId = null;
      state.formAgentId = null;
      return;
    }
    if (state.selectedAgentId && state.agents.some((a) => a.id === state.selectedAgentId)) {
      return;
    }
    let saved = '';
    try { saved = localStorage.getItem(AGENT_KEY) || ''; } catch (e) { saved = ''; }
    const bySaved = state.agents.find((a) => a.id === saved);
    const mock = state.agents.find((a) => a.id === 'mock' && a.installed && !a.blocked);
    const installed = state.agents.find((a) => a.installed && !a.blocked);
    const chosen = bySaved || mock || installed || state.agents[0];
    state.selectedAgentId = chosen ? chosen.id : null;
    state.formAgentId = null;
    state.selectionHintOverride = '';
    state.formPermissionTouched = false;
    state.formPermissionAgentId = chosen ? chosen.id : null;
    state.formPermissionMode = chosen ? (chosen.permission_mode || 'ask') : '';
    state.cwdTouched = false;
    state.formHintOverride = '';
    if (chosen && els.cwd) els.cwd.value = chosen.default_cwd || '';
  }

  function renderAgentsLoading(message) {
    if (state.agents.length) return;
    els.list.innerHTML = `<div class="agents-empty agents-loading"><span class="agents-spinner" aria-hidden="true"></span>${esc(message)}</div>`;
  }

  function renderAgents() {
    if (!state.agents.length) {
      els.list.innerHTML = `<div class="agents-empty">В agents.json пока нет агентов. Добавьте конфиг или проверьте файл.</div>`;
      els.count.textContent = '0';
      return;
    }
    const ready = state.agents.filter((a) => a.installed && !a.blocked && a.enabled).length;
    els.count.textContent = `${ready} / ${state.agents.length}`;
    els.list.innerHTML = state.agents.map((a) => {
      const installed = Boolean(a.installed && !a.blocked && a.enabled);
      const blocked = Boolean(a.blocked);
      const selected = a.id === state.selectedAgentId;
      const version = a.version ? String(a.version) : (installed ? 'установлен' : '');
      const selectionText = (a.provider || a.model) ? formatSelection(a.provider, a.model) : '';
      const modeText = a.permission_mode ? modeLabel(a.permission_mode) : '';
      const metaText = installed
        ? [version, selectionText, modeText].filter(Boolean).join(' · ')
        : (blocked ? 'заблокирован политикой' : (!a.enabled ? 'выключен' : 'не установлен'));
      const dotClass = installed ? 'is-ok' : (blocked ? 'is-blocked' : 'is-missing');
      const launchDisabled = !installed || state.starting;
      const tip = installed
        ? `Выбрать и запустить: ${a.name}`
        : (blocked ? (a.error || 'Заблокирован политикой безопасности') : 'CLI не установлен');
      return `
        <article class="agents-agent ${selected ? 'is-selected' : ''} ${installed ? '' : 'is-missing'} ${blocked ? 'is-blocked' : ''}" data-agent-card="${esc(a.id)}">
          <button class="agents-agent-main" type="button" data-agent-select="${esc(a.id)}" aria-pressed="${selected}">
            <span class="agents-agent-icon" style="--agent-color:${safeColor(a.color)}" aria-hidden="true">
              <svg class="icon"><use href="#${safeIcon(a.icon)}"></use></svg>
            </span>
            <span class="agents-agent-copy">
              <span class="agents-agent-name">${esc(a.name)}<i class="agents-install-dot ${dotClass}" aria-hidden="true"></i></span>
              <span class="agents-agent-meta" title="${esc(installed ? (a.path || '') : (a.error || ''))}">${esc(metaText)}</span>
            </span>
          </button>
          <div class="agents-agent-foot">
            ${installed
              ? `<span class="agents-agent-path" title="${esc(a.path || '')}">${breakablePath(a.path || a.command || '')}</span>`
              : `<span class="agents-agent-path agents-agent-missing-label">${esc(a.id)}</span>`}
            <button class="agents-agent-launch" type="button" data-agent-launch="${esc(a.id)}" ${launchDisabled ? 'disabled' : ''} title="${esc(tip)}">
              <svg class="icon" aria-hidden="true"><use href="#i-play"></use></svg><span>Запустить</span>
            </button>
          </div>
          ${!installed ? `
            <div class="agents-install-hint ${blocked ? 'is-blocked' : ''}">
              ${blocked
                ? `<p>${esc(a.error || 'Агент заблокирован. Проверьте env и adapter в agents.json.')}</p>`
                : `<p>${esc(a.install_hint || 'CLI не найден в PATH. Установите его и нажмите «Проверить установку».')}</p>
                   ${a.install_command ? `<code class="agents-install-cmd">${esc(a.install_command)}</code>` : ''}
                   ${a.install_url ? `<a class="agents-install-link" href="${esc(a.install_url)}" target="_blank" rel="noopener noreferrer">Документация и установка ↗</a>` : ''}`}
            </div>` : ''}
        </article>`;
    }).join('');
  }

  function renderSecurityNote() {
    if (!els.securityNote) return;
    const meta = state.meta;
    if (state.agentsError) {
      els.securityNote.textContent = `Ошибка подключения: ${state.agentsError}`;
      els.securityNote.classList.add('is-error');
      return;
    }
    if (meta && meta.config_error) {
      els.securityNote.textContent = `Ошибка конфига: ${meta.config_error}`;
      els.securityNote.classList.add('is-error');
      return;
    }
    els.securityNote.classList.remove('is-error');
    const sec = (meta && meta.security) || {};
    const allowed = (sec.allowed_workdirs || []).join(', ') || '—';
    const commands = (sec.allowed_commands || []).join(', ') || '—';
    const deniedArgs = (sec.denied_args || []).join(', ');
    els.securityNote.textContent = `Разрешённые папки: ${allowed}. Команды: ${commands}. Данные и raw-логи: ${meta && meta.data_dir ? meta.data_dir : '~/.astra_agents'}.`;
    els.securityNote.title = `Запрещённые аргументы: ${deniedArgs || '—'}. Запрещённые папки: ${(sec.denied_workdirs || []).join(', ') || '—'}`;
  }

  function renderActivePill() {
    if (!els.activeText) return;
    const fromList = state.sessions.filter((s) => s.active).length;
    const active = state.sessions.length ? fromList : (state.activeCount || 0);
    const max = state.maxSessions || 8;
    els.activeText.textContent = `Активных: ${active} из ${max}`;
    els.activePill.classList.toggle('is-live', active > 0);
  }

  // ── выбор агента и форма запуска ─────────────────────────────────
  function selectAgent(agentId, focusPrompt = false) {
    const agent = agentById(agentId);
    if (!agent) return;
    const changed = state.selectedAgentId !== agentId;
    state.selectedAgentId = agentId;
    state.formHintOverride = '';
    if (changed) {
      state.formAgentId = null;
      state.selectionHintOverride = '';
      state.formPermissionTouched = false;
      state.formPermissionAgentId = agent.id;
      state.formPermissionMode = agent.permission_mode || 'ask';
    }
    if (changed || !state.cwdTouched) {
      if (els.cwd) els.cwd.value = agent.default_cwd || '';
      state.cwdTouched = false;
    }
    try { localStorage.setItem(AGENT_KEY, agentId); } catch (e) { /* ignore */ }
    renderAgents();
    renderLaunch();
    if (focusPrompt) {
      if (!agent.installed || agent.blocked || !agent.enabled) {
        toast(agent.blocked ? (agent.error || 'Агент заблокирован') : 'CLI не установлен — смотрите инструкцию в карточке агента');
        els.launchCard?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        return;
      }
      els.launchCard?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      if (els.prompt) {
        els.prompt.focus({ preventScroll: true });
      }
    }
  }

  function breakablePath(value) {
    return esc(value || '').replace(/([\\/])/g, '$1<wbr>');
  }

  function defaultFormHint(agent) {
    if (!agent) return 'Выберите агента слева.';
    if (!agent.enabled) return 'Агент выключен в agents.json.';
    if (agent.blocked) return agent.error || 'Агент заблокирован политикой безопасности.';
    if (!agent.installed) return `CLI не установлен. ${agent.install_hint || ''}`.trim();
    return 'Перед запуском Астра покажет команду и рабочую папку и попросит подтверждение. Опасные флаги и системные директории запрещены.';
  }

  function normalizeCwd(value) {
    let text = String(value || '').trim().replace(/\\/g, '/');
    if (!text) return '';
    text = text.replace(/\/+$/, '');
    return (text || '/').toLowerCase();
  }

  function updateCwdHint(agent) {
    if (!els.cwd || !els.cwdHint) return;
    const value = (els.cwd.value || '').trim();
    const fallback = (agent && agent.default_cwd)
      || (state.meta && state.meta.default_cwd) || '';
    const home = (state.meta && state.meta.home_dir) || '';
    const effective = value || fallback;
    const valNorm = normalizeCwd(effective);
    const homeNorm = normalizeCwd(home);
    const sandboxNorm = normalizeCwd(fallback);
    const rawTrim = value.replace(/\/+$/, '') || value;
    let text = '';
    let warn = false;
    if (!value) {
      text = fallback
        ? `Пусто — будет использована папка по умолчанию: ${fallback}`
        : 'Укажите папку проекта.';
    } else if (valNorm === '/' || rawTrim === '~' || rawTrim === '~/' || (homeNorm && valNorm === homeNorm)) {
      warn = true;
      text = `Выбрана вся домашняя папка — агент сможет затронуть любые файлы в ней. Лучше создайте папку проекта или используйте песочницу${fallback ? ` ${fallback}` : ''}.`;
    } else if (sandboxNorm && valNorm === sandboxNorm) {
      text = 'Песочница по умолчанию: отдельная папка для безопасных экспериментов. Для реального проекта укажите путь к нему — вручную или попросите Астру в чате.';
    } else {
      text = 'Папка проекта: агент запустится в этой директории (с учётом ограничений самого CLI).';
    }
    els.cwdHint.textContent = text;
    els.cwdHint.classList.toggle('is-warning', warn);
  }

  function renderLaunch() {
    const agent = currentAgent();
    if (!agent) {
      if (els.launchAgent) els.launchAgent.textContent = '—';
      if (els.commandPreview) els.commandPreview.textContent = '—';
      if (els.startBtn) els.startBtn.disabled = true;
      if (els.prompt) els.prompt.disabled = true;
      if (els.cwd) els.cwd.disabled = true;
      if (els.provider) els.provider.disabled = true;
      if (els.model) els.model.disabled = true;
      if (els.selectionReset) els.selectionReset.disabled = true;
      if (els.permissionMode) {
        els.permissionMode.disabled = true;
        fillModeSelect(els.permissionMode, 'ask');
      }
      if (els.permissionHint) els.permissionHint.textContent = '';
      state.formAgentId = null;
      syncSelectionInputs(null);
      updateSelectionHint(null);
      if (els.formHint) els.formHint.textContent = defaultFormHint(null);
      updateCwdHint(null);
      return;
    }
    const available = Boolean(agent.installed && !agent.blocked && agent.enabled);
    if (els.launchAgent) {
      els.launchAgent.textContent = agent.name;
      els.launchAgent.style.setProperty('--agent-color', safeColor(agent.color));
    }
    if (els.commandPreview) els.commandPreview.textContent = agent.command_preview || '—';
    if (els.startBtn) {
      els.startBtn.disabled = !available || state.starting;
      const label = els.startBtn.querySelector('span');
      if (label) label.textContent = state.starting ? 'Запуск…' : 'Запустить';
    }
    if (els.prompt) els.prompt.disabled = !available || state.starting;
    if (els.cwd) els.cwd.disabled = state.starting;
    if (els.provider) els.provider.disabled = state.starting;
    if (els.model) els.model.disabled = state.starting;
    if (els.selectionReset) els.selectionReset.disabled = state.starting;
    if (els.permissionMode) {
      const formMode = currentFormPermissionMode(agent);
      fillModeSelect(els.permissionMode, formMode);
      els.permissionMode.disabled = state.starting || !available;
      updateFormPermissionHint(formMode);
      updateCommandPreview(agent, formMode);
    }
    if (state.formAgentId !== agent.id) syncSelectionInputs(agent, true);
    else {
      syncSelectionDatalists(agent);
      updateSelectionHint(agent);
    }
    if (!state.cwdTouched && document.activeElement !== els.cwd && els.cwd) {
      els.cwd.value = agent.default_cwd || '';
    }
    updateCwdHint(agent);
    if (els.formHint) {
      const text = state.formHintOverride || defaultFormHint(agent);
      els.formHint.textContent = text;
      els.formHint.classList.toggle('is-error', Boolean(state.formHintOverride));
    }
  }

  async function onSubmitLaunch(event) {
    event.preventDefault();
    if (state.starting) return;
    let agent = currentAgent();
    if (!agent) { toast('Выберите агента'); return; }
    if (!agent.installed || agent.blocked || !agent.enabled) {
      const msg = agent.blocked ? (agent.error || 'Агент заблокирован') : 'CLI не установлен — установите его по инструкции в карточке агента';
      state.formHintOverride = msg;
      renderLaunch();
      toast(msg);
      return;
    }
    const promptText = (els.prompt?.value || '').trim();
    if (!promptText) {
      state.formHintOverride = 'Введите задачу для агента — без промпта запуск невозможен.';
      renderLaunch();
      els.prompt?.focus();
      return;
    }
    const providerInput = String(els.provider?.value || '').trim();
    const modelInput = String(els.model?.value || '').trim();
    const savedProvider = String(agent.provider != null ? agent.provider : (agent.default_provider || '')).trim();
    const savedModel = String(agent.model != null ? agent.model : (agent.default_model || '')).trim();
    if (providerInput !== savedProvider || modelInput !== savedModel) {
      try {
        const updated = await saveAgentSelection(agent.id, providerInput, modelInput, { quiet: true });
        if (updated) agent = updated;
      } catch (err) {
        state.formHintOverride = err.message || 'Проверьте провайдера и модель';
        renderLaunch();
        toast(`Неверный выбор провайдера/модели: ${state.formHintOverride}`);
        return;
      }
    }
    const provider = agent.provider != null ? agent.provider : providerInput;
    const model = agent.model != null ? agent.model : modelInput;
    const permissionMode = currentFormPermissionMode(agent);
    const mode = modeInfo(permissionMode);
    const commandPreview = (agent.permission_previews && agent.permission_previews[permissionMode])
      || agent.command_preview || agent.command || '—';
    const cwd = (els.cwd?.value || '').trim() || agent.default_cwd || '~';
    const promptPreview = promptText.length > 260 ? `${promptText.slice(0, 260)}…` : promptText;
    const modeWarning = permissionMode === 'allow_all'
      ? '\n\nВнимание: режим «Разрешать всё» — агент будет действовать без подтверждений. Катастрофические команды, системные каталоги и секреты остаются заблокированными.'
      : '';
    const ok = await confirmAction({
      title: `Запустить ${agent.name}?`,
      text: `Рабочая папка: ${cwd}\nПровайдер / модель: ${formatSelection(provider, model)}\nРежим разрешений: «${mode.label}» (${permissionMode})\nКоманда: ${commandPreview}\nЗадача: ${promptPreview}${modeWarning}`,
      confirmLabel: 'Запустить',
      cancelLabel: 'Отмена',
      danger: permissionMode === 'allow_all',
      icon: 'i-play',
    });
    if (!ok) return;
    state.starting = true;
    state.formHintOverride = '';
    renderLaunch();
    renderAgents();
    try {
      const data = await api('/api/agents/sessions', {
        method: 'POST',
        body: JSON.stringify({
          agent_id: agent.id, prompt: promptText, cwd, provider, model,
          permission_mode: permissionMode,
        }),
      });
      const session = data.session;
      if (!session) throw new Error('Сервер не вернул сессию');
      if (els.prompt) els.prompt.value = '';
      toast('Сессия запущена');
      if (session) upsertSessionSummary(session);
      await refreshSessions({ silent: true });
      if (data.session && data.session.id) void selectSession(data.session.id);
      scheduleEventsPoll(150);
    } catch (err) {
      state.formHintOverride = err.message || String(err);
      toast(`Не удалось запустить: ${state.formHintOverride}`);
    } finally {
      state.starting = false;
      renderLaunch();
      renderAgents();
    }
  }

  // ── история сессий ───────────────────────────────────────────────
  function upsertSessionSummary(session) {
    if (!session || !session.id) return;
    const idx = state.sessions.findIndex((s) => s.id === session.id);
    if (idx >= 0) state.sessions[idx] = { ...state.sessions[idx], ...session };
    else state.sessions.unshift(session);
  }

  function sortedSessions() {
    return [...state.sessions].sort((a, b) => {
      const ua = Number(a.updated_at || a.created_at || 0);
      const ub = Number(b.updated_at || b.created_at || 0);
      return ub - ua;
    });
  }

  async function refreshSessions(options = {}) {
    const silent = options.silent !== false;
    if (state.sessionsBusy) return;
    state.sessionsBusy = true;
    let autoSelectId = null;
    let newChatSession = null;
    try {
      const data = await api('/api/agents/sessions?limit=50');
      const prevIds = new Set(state.sessions.map((s) => s.id));
      const wasLoaded = state.sessionsLoaded;
      state.sessions = Array.isArray(data.sessions) ? data.sessions : [];
      state.activeCount = Number(data.active_count) || 0;
      state.maxSessions = Number(data.max_sessions) || state.maxSessions;
      if (data.permissions) applyPermissionsSnapshot(data.permissions);
      // Новая сессия, запущенная Астрой из чата, открывается сама — процесс виден сразу.
      if (wasLoaded) {
        const freshChat = state.sessions.find((s) => s.origin === 'chat'
          && !prevIds.has(s.id));
        if (freshChat) newChatSession = freshChat;
      }
      if (state.selectedSessionId) {
        const fresh = state.sessions.find((s) => s.id === state.selectedSessionId);
        if (fresh) {
          const prevStatus = state.session?.status;
          state.session = { ...(state.session || {}), ...fresh };
          if (prevStatus && isActiveStatus(prevStatus) !== isActiveStatus(fresh.status)) {
            scheduleEventsPoll(50);
          }
        }
      }
      if (newChatSession) {
        autoSelectId = newChatSession.id;
      } else if (!state.selectedSessionId && state.sessions.length) {
        const first = state.sessions.find((s) => s.active) || state.sessions[0];
        autoSelectId = first.id;
      }
      renderActivePill();
      renderHistory();
      renderSession();
      if (newChatSession) {
        toast(`Астра запустила: ${newChatSession.agent_name || newChatSession.agent_id || 'агент'}`);
      }
      state.sessionsLoaded = true;
    } catch (err) {
      if (!silent) {
        els.history.innerHTML = `<div class="agents-empty agents-error-box"><span>${esc(err.message)}</span></div>`;
      }
    } finally {
      state.sessionsBusy = false;
    }
    if (autoSelectId) void selectSession(autoSelectId);
  }

  function renderHistory() {
    if (!els.history) return;
    const sessions = sortedSessions();
    if (!sessions.length) {
      els.history.innerHTML = '<div class="agents-empty">Пока нет сессий. Запустите первого агента — история сохранится локально.</div>';
      return;
    }
    els.history.innerHTML = sessions.map((s) => {
      const selected = s.id === state.selectedSessionId;
      const status = safeStatus(s.status);
      const promptText = String(s.prompt || 'Без промпта').replace(/\s+/g, ' ').trim();
      const pending = Number(s.pending_permission_count) || 0;
      return `
        <button class="agents-history-item ${selected ? 'is-selected' : ''}" type="button" data-session-id="${esc(s.id)}" title="${esc(promptText)}">
          <span class="agents-history-top">
            <span class="agents-history-agent">${esc(s.agent_name || s.agent_id || 'Агент')}</span>
            <span class="agents-history-status" data-status="${status}"><i aria-hidden="true"></i>${esc(statusLabel(status))}</span>
          </span>
          <span class="agents-history-prompt">${esc(promptText)}</span>
          <span class="agents-history-meta">
            <span>${esc(formatTime(s.updated_at || s.created_at))}</span>
            ${(s.provider || s.model) ? `<span class="agents-history-provider" title="Провайдер / модель">${esc(formatSelection(s.provider, s.model))}</span>` : ''}
            ${s.permission_mode ? `<span class="agents-history-badge agents-history-mode" data-mode="${esc(s.permission_mode)}" title="Режим разрешений">${esc(modeLabel(s.permission_mode))}</span>` : ''}
            ${s.origin === 'chat' ? '<span class="agents-history-badge agents-history-chat" title="Сессия запущена Астрой из чата">из чата</span>' : ''}
            ${pending ? `<span class="agents-history-pending">${pending} запрос${pending === 1 ? '' : 'ов'}</span>` : ''}
            ${s.parent_id ? '<span class="agents-history-badge">продолжение</span>' : ''}
            ${s.active ? '<span class="agents-history-live">live</span>' : ''}
          </span>
        </button>`;
    }).join('');
  }

  // ── выбранная сессия ─────────────────────────────────────────────
  function applySummary(session, options = {}) {
    if (!session || !session.id) return;
    const prev = state.session && state.session.id === session.id ? state.session : null;
    if (prev && isActiveStatus(prev.status) && !isActiveStatus(session.status)) {
      // После завершения активная сессия больше не опрашивается часто.
    }
    state.session = session;
    upsertSessionSummary(session);
    const rendered = options.render !== false;
    if (rendered) {
      renderActivePill();
      renderSession();
      renderHistory();
    }
  }

  function renderSession() {
    if (!els.sessionWrap) return;
    const selected = state.selectedSessionId;
    const s = state.session;
    if (!selected) {
      els.sessionWrap.hidden = true;
      els.emptyState.hidden = false;
      if (els.sessionError) els.sessionError.hidden = true;
      return;
    }
    els.emptyState.hidden = true;
    els.sessionWrap.hidden = false;
    if (!s) {
      els.sessionName.textContent = 'Загрузка сессии…';
      els.sessionPrompt.textContent = '';
      els.sessionStatus.textContent = 'Загрузка';
      els.sessionStatus.dataset.status = 'starting';
      els.sessionCwd.textContent = '—';
      if (els.sessionProvider) els.sessionProvider.textContent = '—';
      if (els.sessionPermissionMode) {
        fillModeSelect(els.sessionPermissionMode, 'ask');
        els.sessionPermissionMode.disabled = true;
      }
      if (els.sessionOrigin) {
        els.sessionOrigin.textContent = '—';
        els.sessionOrigin.classList.remove('is-chat');
      }
      if (els.sessionPermissionWarning) els.sessionPermissionWarning.hidden = true;
      els.sessionCommand.textContent = '—';
      els.sessionId.textContent = selected;
      els.sessionExit.textContent = '';
      if (els.sessionError) els.sessionError.hidden = true;
      if (els.sessionErrorText) els.sessionErrorText.textContent = '';
      setDisabled(els.stopBtn, true);
      setDisabled(els.restartBtn, true);
      if (els.continueBtn) els.continueBtn.hidden = true;
      setDisabled(els.logsBtn, false);
      els.streamState.textContent = 'загрузка…';
      els.stream.innerHTML = '<div class="agents-stream-empty"><span class="agents-spinner" aria-hidden="true"></span>Загружаю сессию…</div>';
      return;
    }
    const agent = agentById(s.agent_id);
    const status = safeStatus(s.status);
    const active = Boolean(s.active || isActiveStatus(status));
    const busy = state.busyActions.has(s.id);
    if (els.sessionIcon) {
      els.sessionIcon.setAttribute('href', `#${safeIcon(agent && agent.icon)}`);
      const wrap = els.sessionIcon.closest('.agents-session-icon');
      if (wrap) wrap.style.setProperty('--agent-color', safeColor(agent && agent.color));
    }
    els.sessionName.textContent = s.agent_name || (agent && agent.name) || s.agent_id || 'Сессия';
    els.sessionPrompt.textContent = s.prompt || 'Без промпта';
    els.sessionPrompt.title = s.prompt || '';
    els.sessionStatus.textContent = statusLabel(status);
    els.sessionStatus.dataset.status = status;
    els.sessionCwd.textContent = s.cwd || '—';
    els.sessionCwd.title = s.cwd || '';
    if (els.sessionProvider) {
      els.sessionProvider.textContent = formatSelection(s.provider, s.model);
      els.sessionProvider.title = (s.provider || s.model)
        ? `Провайдер: ${s.provider || 'по умолчанию'} · модель: ${s.model || 'по умолчанию'}`
        : 'Провайдер и модель не заданы — CLI использует значения по умолчанию';
    }
    const sessionMode = s.permission_mode || 'ask';
    const sessionModeInfo = modeInfo(sessionMode);
    if (els.sessionPermissionMode) {
      fillModeSelect(els.sessionPermissionMode, sessionMode);
      els.sessionPermissionMode.disabled = !active || busy || state.sessionModeBusy;
      els.sessionPermissionMode.title = active
        ? `Режим разрешений сессии: «${sessionModeInfo.label}». Можно сменить на ходу.`
        : `Режим разрешений завершённой сессии: «${sessionModeInfo.label}».`;
    }
    if (els.sessionOrigin) {
      const fromChat = s.origin === 'chat';
      els.sessionOrigin.textContent = fromChat ? 'из чата' : 'UI';
      els.sessionOrigin.classList.toggle('is-chat', fromChat);
      els.sessionOrigin.title = fromChat ? 'Сессию запустила Астра из чата' : 'Сессия запущена из панели AI Agents';
    }
    if (els.sessionPermissionWarning) {
      const risky = sessionMode === 'allow_all';
      els.sessionPermissionWarning.hidden = !risky;
      els.sessionPermissionWarning.textContent = risky
        ? 'Режим «Разрешать всё»: агент действует без подтверждений. Катастрофические команды и защита секретов остаются заблокированными.'
        : '';
      els.sessionPermissionWarning.classList.toggle('is-danger', risky);
    }
    els.sessionCommand.textContent = s.command_display || '—';
    els.sessionCommand.title = s.command_display || '';
    els.sessionId.textContent = s.id;
    els.sessionId.title = s.provider_session_id ? `ID сессии CLI: ${s.provider_session_id}` : s.id;

    let exitText = '';
    if (s.exit_code !== null && s.exit_code !== undefined) exitText = `код выхода: ${s.exit_code}`;
    if (s.finished_at) {
      const t = formatTime(s.finished_at);
      exitText = exitText ? `${exitText} · ${t}` : t;
    }
    const sessionError = s.error ? String(s.error) : '';
    els.sessionExit.textContent = exitText;
    els.sessionExit.classList.toggle('is-error', Boolean(sessionError) || status === 'error');
    els.sessionExit.title = sessionError ? (exitText ? `${exitText} · ${sessionError}` : sessionError) : exitText;
    if (els.sessionError) {
      els.sessionError.hidden = !sessionError;
      if (els.sessionErrorText) els.sessionErrorText.textContent = sessionError;
    }

    setDisabled(els.stopBtn, !active || busy);
    setDisabled(els.restartBtn, busy || s.can_restart === false);
    if (els.continueBtn) {
      els.continueBtn.hidden = !s.can_continue;
      els.continueBtn.disabled = busy;
    }
    setDisabled(els.logsBtn, false);
    if (els.downloadLink) {
      const href = `/api/agents/sessions/${encodeURIComponent(s.id)}/raw?download=1`;
      els.downloadLink.href = href;
      els.downloadLink.setAttribute('download', `astra-${s.id}.log`);
      els.downloadLink.hidden = !(Number(s.raw_log_size) > 0 || active);
    }
    if (!s.can_continue && state.continueOpen) closeContinueBar();
    if (els.continueBtn) els.continueBtn.setAttribute('aria-expanded', state.continueOpen ? 'true' : 'false');

    if (els.input) {
      els.input.disabled = !active || busy;
      els.input.placeholder = active ? 'Отправить текст в stdin сессии…' : 'Сессия завершена — stdin недоступен';
    }
    if (els.inputForm) {
      const btn = els.inputForm.querySelector('button[type="submit"]');
      if (btn) btn.disabled = !active || busy;
    }
    const eventCount = Math.max(Number(s.event_count) || 0, state.events.length);
    let streamState = `событий: ${eventCount}`;
    if (status === 'waiting_permission') streamState += ' · ждёт разрешения';
    else if (status === 'running') streamState += ' · потоковый вывод';
    else if (status === 'starting') streamState += ' · запуск';
    else streamState += ' · ' + statusLabel(status).toLowerCase();
    els.streamState.textContent = streamState;

    renderOutput();
    renderPermissions();
    renderTools();
    renderFiles();
  }

  function setDisabled(el, disabled) {
    if (!el) return;
    el.disabled = Boolean(disabled);
  }

  // ── разбор событий ───────────────────────────────────────────────
  function eventData(ev) {
    return ev && typeof ev.data === 'object' && ev.data ? ev.data : {};
  }

  function appendEvents(events) {
    if (!Array.isArray(events) || !events.length) return;
    const seen = new Set(state.events.map((e) => e.seq));
    let changed = false;
    for (const ev of events) {
      if (!ev || typeof ev !== 'object' || typeof ev.type !== 'string') continue;
      if (ev.seq != null && seen.has(ev.seq)) continue;
      state.events.push(ev);
      if (ev.seq != null) seen.add(ev.seq);
      changed = true;
    }
    if (!changed) return;
    state.events.sort((a, b) => Number(a.seq || 0) - Number(b.seq || 0));
    if (state.events.length > MAX_EVENTS) {
      state.events.splice(0, state.events.length - MAX_EVENTS);
    }
  }

  function outputClass(kind, stream) {
    const k = String(kind || '').toLowerCase();
    const st = String(stream || '').toLowerCase();
    if (k === 'reasoning' || k === 'thinking' || k === 'thought') return 'thought';
    if (k === 'result' || k === 'response') return 'result';
    if (k === 'stdin') return 'stdin';
    if (k === 'stderr' || st === 'stderr') return 'stderr';
    if (k === 'json') return 'json';
    if (k === 'raw') return 'raw';
    return 'stdout';
  }

  function outputTag(cls, stream) {
    if (cls === 'thought') return 'thought';
    if (cls === 'stdin') return 'stdin';
    if (cls === 'result') return 'result';
    if (cls === 'stderr') return 'stderr';
    if (cls === 'json') return 'json';
    if (cls === 'raw') return 'out';
    return 'stdout';
  }

  function renderOutput() {
    if (!els.stream) return;
    const lines = [];
    for (const ev of state.events) {
      const d = eventData(ev);
      if (ev.type === 'output') {
        const text = d.text == null ? '' : String(d.text);
        if (!text) continue;
        const cls = outputClass(d.kind, d.stream);
        lines.push(`<div class="agents-line is-${cls}"><span class="agents-line-tag">${esc(outputTag(cls, d.stream))}</span><span class="agents-line-text">${esc(text)}</span></div>`);
      } else if (ev.type === 'error') {
        const text = d.message || 'Ошибка CLI';
        lines.push(`<div class="agents-line is-error"><span class="agents-line-tag">error</span><span class="agents-line-text">${esc(text)}</span></div>`);
      } else if (ev.type === 'session_started') {
        const selection = (d.provider || d.model) ? ` · ${formatSelection(d.provider, d.model)}` : '';
        const modeText = d.permission_mode ? ` · режим: ${modeLabel(d.permission_mode)}` : '';
        const originText = d.origin === 'chat' ? ' · из чата' : '';
        const text = `Сессия запущена · ${d.agent_name || d.agent_id || 'агент'} · ${d.cwd || ''}${selection}${modeText}${originText}`;
        lines.push(`<div class="agents-line is-system"><span class="agents-line-tag">start</span><span class="agents-line-text">${esc(text)}</span></div>`);
      } else if (ev.type === 'permission_mode_changed') {
        const text = `Режим разрешений изменён: ${modeLabel(d.permission_mode)} (${d.permission_mode || '—'})`;
        lines.push(`<div class="agents-line is-system"><span class="agents-line-tag">mode</span><span class="agents-line-text">${esc(text)}</span></div>`);
      } else if (ev.type === 'session_finished') {
        const status = safeStatus(d.status);
        const code = d.exit_code === null || d.exit_code === undefined ? '' : ` · код ${d.exit_code}`;
        const error = d.error ? ` · ${d.error}` : '';
        const text = `Сессия завершена: ${statusLabel(status).toLowerCase()}${code}${error}`;
        lines.push(`<div class="agents-line is-system ${status === 'error' ? 'is-error' : ''}"><span class="agents-line-tag">finish</span><span class="agents-line-text">${esc(text)}</span></div>`);
      } else if (ev.type === 'session_cancelled') {
        const reason = d.reason === 'server_shutdown' ? 'сервер остановлен' : (d.reason === 'restart' ? 'перезапуск' : 'остановлена пользователем');
        lines.push(`<div class="agents-line is-system is-cancelled"><span class="agents-line-tag">stop</span><span class="agents-line-text">${esc(`Сессия остановлена (${reason})`)}</span></div>`);
      }
    }
    // Для очень длинных сессий держим в DOM последние строки, полный лог — в Open logs.
    const visible = lines.length > 700 ? lines.slice(lines.length - 700) : lines;
    if (!visible.length) {
      const active = isSessionActive();
      els.stream.innerHTML = `<div class="agents-stream-empty">${active ? '<span class="agents-spinner" aria-hidden="true"></span>Ожидаю события…' : 'Текстового вывода нет — смотрите вызовы инструментов и изменения файлов.'}</div>`;
      return;
    }
    els.stream.innerHTML = visible.join('');
    if (state.autoScroll) els.stream.scrollTop = els.stream.scrollHeight;
  }

  function formatToolInput(name, input) {
    if (input == null) return '';
    if (typeof input === 'string') return input;
    if (typeof input !== 'object') return String(input);
    if (typeof input.command === 'string' && input.command.trim()) {
      return `$ ${input.command}`;
    }
    try { return JSON.stringify(input, null, 2); } catch (e) { return String(input); }
  }

  function toolStatusLabel(status) {
    const s = String(status || 'running').toLowerCase();
    if (s === 'completed' || s === 'complete' || s === 'done' || s === 'success') return 'готово';
    if (s === 'failed' || s === 'error' || s === 'failure') return 'ошибка';
    if (s === 'cancelled' || s === 'canceled' || s === 'aborted') return 'отменено';
    return 'выполняется';
  }

  function safeToolStatus(status) {
    const s = String(status || 'running').toLowerCase();
    if (s === 'completed' || s === 'complete' || s === 'done' || s === 'success') return 'completed';
    if (s === 'failed' || s === 'error' || s === 'failure') return 'failed';
    if (s === 'cancelled' || s === 'canceled' || s === 'aborted') return 'cancelled';
    return 'running';
  }

  function renderTools() {
    if (!els.tools) return;
    const map = new Map();
    for (const ev of state.events) {
      if (ev.type !== 'tool_call') continue;
      const d = eventData(ev);
      const id = String(d.id || `${d.name || 'tool'}-${ev.seq}`);
      const prev = map.get(id);
      const nextInput = d.input && typeof d.input === 'object' && Object.keys(d.input).length
        ? d.input
        : (prev && prev.input ? prev.input : (d.input || {}));
      const nextOutput = d.output !== undefined && d.output !== null ? d.output : (prev ? prev.output : null);
      const nextStatus = d.status || (prev ? prev.status : 'running');
      map.set(id, {
        id,
        name: d.name || (prev && prev.name) || 'tool',
        input: nextInput,
        output: nextOutput,
        status: nextStatus,
        exit_code: d.exit_code !== undefined && d.exit_code !== null ? d.exit_code : (prev ? prev.exit_code : null),
        ts: ev.ts,
      });
    }
    const tools = [...map.values()].reverse();
    els.toolCount.textContent = String(tools.length);
    if (!tools.length) {
      els.tools.innerHTML = '<div class="agents-empty">Пока нет вызовов</div>';
      return;
    }
    const sessionActive = isSessionActive();
    els.tools.innerHTML = tools.slice(0, 40).map((t) => {
      const inputText = formatToolInput(t.name, t.input);
      const outputText = t.output == null ? '' : truncate(t.output, 2500);
      let st = safeToolStatus(t.status);
      let stLabel = toolStatusLabel(t.status);
      if (st === 'running' && !sessionActive) {
        st = 'cancelled';
        stLabel = 'прервано';
      }
      const exit = t.exit_code !== null && t.exit_code !== undefined ? ` · exit ${t.exit_code}` : '';
      return `
        <div class="agents-event-item is-${st}">
          <div class="agents-event-top">
            <span class="agents-event-name">${esc(t.name)}</span>
            <span class="agents-mini-status" data-status="${st}">${esc(stLabel)}${esc(exit)}</span>
          </div>
          ${inputText ? `<code class="agents-event-code">${esc(truncate(inputText, 1800))}</code>` : ''}
          ${outputText ? `<pre class="agents-event-out">${esc(outputText)}</pre>` : ''}
        </div>`;
    }).join('');
  }

  function renderFiles() {
    if (!els.files) return;
    const items = [];
    for (const ev of state.events) {
      if (ev.type !== 'file_change') continue;
      const d = eventData(ev);
      const changes = Array.isArray(d.changes) ? d.changes : [];
      items.push({ seq: ev.seq, changes, status: d.status || 'completed', diff: d.diff || '' });
    }
    items.reverse();
    els.fileCount.textContent = String(items.length);
    if (!items.length) {
      els.files.innerHTML = '<div class="agents-empty">Файлы не менялись</div>';
      return;
    }
    els.files.innerHTML = items.slice(0, 30).map((item) => {
      const st = safeToolStatus(item.status);
      const rows = item.changes.length ? item.changes : [{ path: '(изменения без списка файлов)', kind: item.status || 'update' }];
      return `
        <div class="agents-event-item agents-file-item">
          <div class="agents-event-top">
            <span class="agents-event-name">Изменения файлов</span>
            <span class="agents-mini-status" data-status="${st}">${esc(toolStatusLabel(item.status))}</span>
          </div>
          <div class="agents-file-list">
            ${rows.slice(0, 30).map((change) => `
              <div class="agents-file-row">
                <span class="agents-file-kind">${esc(change.kind || 'update')}</span>
                <code title="${esc(change.path || '')}">${esc(change.path || '—')}</code>
              </div>`).join('')}
          </div>
          ${item.diff ? `<pre class="agents-event-out">${esc(truncate(item.diff, 1600))}</pre>` : ''}
        </div>`;
    }).join('');
  }

  function renderPermissions() {
    if (!els.permissions) return;
    const s = state.session;
    const pendingMap = new Map();
    const pendingList = (s && Array.isArray(s.pending_permissions)) ? s.pending_permissions : [];
    for (const p of pendingList) {
      if (p && p.request_id) pendingMap.set(String(p.request_id), p);
    }
    const decisions = new Map();
    for (const ev of state.events) {
      if (ev.type !== 'session_status_changed') continue;
      const d = eventData(ev);
      if (d.permission_request_id && d.decision) decisions.set(String(d.permission_request_id), d);
    }
    const requests = new Map();
    for (const ev of state.events) {
      if (ev.type !== 'permission_request') continue;
      const d = eventData(ev);
      const id = String(d.request_id || `perm-${ev.seq}`);
      requests.set(id, {
        request_id: id,
        tool: d.tool || 'cli',
        description: d.description || 'CLI запрашивает разрешение',
        input: d.input || {},
        seq: Number(ev.seq) || 0,
      });
    }
    for (const [id, p] of pendingMap) {
      if (!requests.has(id)) {
        requests.set(id, {
          request_id: id,
          tool: p.tool || 'cli',
          description: p.description || 'CLI запрашивает разрешение',
          input: p.input || {},
          seq: -1,
        });
      }
    }
    const list = [...requests.values()].sort((a, b) => {
      const ap = pendingMap.has(a.request_id) ? 1 : 0;
      const bp = pendingMap.has(b.request_id) ? 1 : 0;
      if (ap !== bp) return bp - ap;
      return b.seq - a.seq;
    });
    const pendingCount = pendingMap.size;
    els.permCount.textContent = pendingCount ? `${pendingCount} ждёт` : String(list.length);
    els.permCount.classList.toggle('is-pending', pendingCount > 0);
    if (!list.length) {
      els.permissions.innerHTML = '<div class="agents-empty">Запросов нет</div>';
      return;
    }
    els.permissions.innerHTML = list.map((r) => {
      const pending = pendingMap.has(r.request_id);
      const decData = decisions.get(r.request_id);
      const decision = decData ? decData.decision : null;
      const auto = Boolean(decData && decData.auto);
      const status = pending ? 'pending' : (decision === 'allow' ? 'allowed' : (decision === 'deny' ? 'denied' : 'closed'));
      let label = pending ? 'ждёт ответа' : (decision === 'allow' ? 'разрешено' : (decision === 'deny' ? 'отклонено' : 'закрыто'));
      if (!pending && auto) label += ' авто';
      const autoTitle = auto && decData && decData.reason ? `Автоматически по режиму: ${decData.reason}` : '';
      const busy = state.busyPermissions.has(r.request_id);
      const inputText = formatToolInput(r.tool, r.input);
      return `
        <div class="agents-perm-item ${pending ? 'is-pending' : ''}">
          <div class="agents-event-top">
            <span class="agents-event-name">${esc(r.tool)}</span>
            <span class="agents-mini-status" data-status="${status}"${autoTitle ? ` title="${esc(autoTitle)}"` : ''}>${esc(label)}</span>
          </div>
          <p class="agents-perm-desc">${esc(r.description)}</p>
          ${inputText ? `<code class="agents-event-code">${esc(truncate(inputText, 1400))}</code>` : ''}
          ${pending ? `
            <div class="agents-perm-actions">
              <button class="agents-btn agents-btn-allow" type="button" data-perm-action="allow" data-request-id="${esc(r.request_id)}" ${busy ? 'disabled' : ''}>
                <svg class="icon" aria-hidden="true"><use href="#i-check"></use></svg><span>Разрешить</span>
              </button>
              <button class="agents-btn agents-btn-deny" type="button" data-perm-action="deny" data-request-id="${esc(r.request_id)}" ${busy ? 'disabled' : ''}>
                <svg class="icon" aria-hidden="true"><use href="#i-x"></use></svg><span>Отклонить</span>
              </button>
            </div>` : ''}
        </div>`;
    }).join('');
  }

  async function respondPermission(requestId, decision) {
    const id = state.selectedSessionId;
    if (!id || !requestId || state.busyPermissions.has(requestId)) return;
    state.busyPermissions.add(requestId);
    renderPermissions();
    try {
      const data = await api(`/api/agents/sessions/${encodeURIComponent(id)}/permission`, {
        method: 'POST',
        body: JSON.stringify({ request_id: requestId, decision }),
      });
      if (data.session) applySummary(data.session, { render: false });
      toast(decision === 'allow' ? 'Разрешение дано' : 'Запрос отклонён');
      renderSession();
      renderHistory();
      renderActivePill();
      scheduleEventsPoll(80);
    } catch (err) {
      toast(`Не удалось ответить: ${err.message}`);
      scheduleEventsPoll(200);
    } finally {
      state.busyPermissions.delete(requestId);
      renderPermissions();
    }
  }

  async function changeSessionPermissionMode(mode) {
    const s = state.session;
    const value = String(mode || 'ask');
    if (!s || !s.id || state.sessionModeBusy) return;
    if (value === (s.permission_mode || 'ask')) return;
    if (value === 'allow_all') {
      const ok = await confirmAction({
        title: 'Разрешить агенту всё в этой сессии?',
        text: `Сессия ${s.id} (${s.agent_name || s.agent_id || 'агент'}) переключится в режим «Разрешать всё». Текущие ожидающие запросы будут разрешены автоматически, новые действия — без подтверждений. Катастрофические команды и защита секретов остаются заблокированными.`,
        confirmLabel: 'Включить',
        cancelLabel: 'Отмена',
        danger: true,
        icon: 'i-agents',
      });
      if (!ok) {
        renderSession();
        return;
      }
    }
    state.sessionModeBusy = true;
    renderSession();
    try {
      const data = await api(`/api/agents/sessions/${encodeURIComponent(s.id)}/permission-mode`, {
        method: 'POST',
        body: JSON.stringify({ permission_mode: value }),
      });
      if (data.session) {
        applySummary(data.session, { render: false });
        upsertSessionSummary(data.session);
      }
      toast(`Режим сессии: «${modeLabel(value)}»`);
      renderSession();
      renderHistory();
      scheduleEventsPoll(80);
    } catch (err) {
      toast(`Не удалось сменить режим: ${err.message || err}`);
      renderSession();
    } finally {
      state.sessionModeBusy = false;
      renderSession();
    }
  }

  // ── выбор и загрузка сессии ──────────────────────────────────────
  async function selectSession(sessionId) {
    if (!sessionId) return;
    const id = String(sessionId);
    const changed = state.selectedSessionId !== id;
    state.selectedSessionId = id;
    state.sessionLoading = true;
    const token = ++state.sessionLoadToken;
    clearTimeout(state.eventsTimer);
    state.eventsTimer = null;
    if (changed) {
      state.events = [];
      state.nextCursor = 0;
      state.autoScroll = true;
      state.session = state.sessions.find((s) => s.id === id) || null;
      state.eventsBusyId = null;
      state.continueOpen = false;
      hideContinueBar();
      if (els.stream) els.stream.scrollTop = 0;
    }
    renderHistory();
    renderSession();
    try {
      const detail = await api(`/api/agents/sessions/${encodeURIComponent(id)}`);
      if (state.selectedSessionId !== id || token !== state.sessionLoadToken) return;
      if (detail.session) applySummary(detail.session, { render: false });
      // Загружаем события постранично, чтобы не потерять хвост длинной сессии.
      let cursor = 0;
      let pages = 0;
      const collected = [];
      let summary = state.session;
      while (pages < 6) {
        const data = await api(`/api/agents/sessions/${encodeURIComponent(id)}/events?after=${cursor}&limit=2000`);
        if (state.selectedSessionId !== id || token !== state.sessionLoadToken) return;
        if (data.session) summary = data.session;
        if (Array.isArray(data.events)) collected.push(...data.events);
        cursor = Number.isFinite(Number(data.next_cursor)) ? Number(data.next_cursor) : cursor;
        pages += 1;
        if (!data.has_more || !Array.isArray(data.events) || !data.events.length) break;
      }
      if (state.selectedSessionId !== id || token !== state.sessionLoadToken) return;
      if (summary) applySummary(summary, { render: false });
      state.events = [];
      appendEvents(collected);
      state.nextCursor = Math.max(cursor, state.events.reduce((m, e) => Math.max(m, Number(e.seq) || 0), 0));
      state.sessionLoading = false;
      renderActivePill();
      renderHistory();
      renderSession();
      scheduleEventsPoll(isSessionActive() ? 350 : 2500);
    } catch (err) {
      if (state.selectedSessionId !== id || token !== state.sessionLoadToken) return;
      state.sessionLoading = false;
      toast(`Не удалось открыть сессию: ${err.message}`);
      if (els.stream) els.stream.innerHTML = `<div class="agents-stream-empty">Не удалось загрузить сессию: ${esc(err.message)}</div>`;
      scheduleEventsPoll(2000);
    }
  }

  function scheduleEventsPoll(delay) {
    clearTimeout(state.eventsTimer);
    state.eventsTimer = null;
    if (!state.active || !state.selectedSessionId) return;
    if (state.sessionLoading) {
      state.eventsTimer = setTimeout(() => { state.eventsTimer = null; scheduleEventsPoll(200); }, 200);
      return;
    }
    const wait = Math.max(0, Number(delay) || 0);
    state.eventsTimer = setTimeout(() => { state.eventsTimer = null; void pollSelectedEvents(); }, wait);
  }

  async function pollSelectedEvents() {
    const id = state.selectedSessionId;
    if (!id || !state.active) return;
    if (state.sessionLoading) { scheduleEventsPoll(200); return; }
    if (state.eventsBusyId === id) {
      scheduleEventsPoll(300);
      return;
    }
    state.eventsBusyId = id;
    let more = false;
    try {
      const data = await api(`/api/agents/sessions/${encodeURIComponent(id)}/events?after=${state.nextCursor}&limit=1000`);
      if (state.selectedSessionId !== id) return;
      if (data.session) applySummary(data.session, { render: false });
      const incoming = Array.isArray(data.events) ? data.events : [];
      const hadEvents = incoming.length > 0;
      if (hadEvents) {
        appendEvents(incoming);
        const lastSeq = incoming.reduce((m, e) => Math.max(m, Number(e.seq) || 0), state.nextCursor);
        state.nextCursor = Math.max(state.nextCursor, Number(data.next_cursor) || lastSeq);
      }
      more = Boolean(data.has_more);
      renderActivePill();
      renderSession();
      if (hadEvents || !state.session) renderHistory();
    } catch (err) {
      // Тихо продолжаем опрос: сессия могла быть удалена или сервер перезапущен.
      if (state.selectedSessionId === id) {
        els.streamState.textContent = 'нет связи с сервером…';
      }
    } finally {
      if (state.eventsBusyId === id) state.eventsBusyId = null;
      if (state.selectedSessionId === id) {
        if (more) scheduleEventsPoll(20);
        else scheduleEventsPoll(isSessionActive() ? 450 : 2500);
      }
    }
  }

  // ── действия с сессией ───────────────────────────────────────────
  function selectOrToastError(err) {
    toast(err && err.message ? err.message : String(err));
  }

  async function stopSelected() {
    const s = state.session;
    if (!s || !s.id || state.busyActions.has(s.id)) return;
    const ok = await confirmAction({
      title: 'Остановить сессию?',
      text: `Процесс ${s.agent_name || s.agent_id} будет завершён. Уже созданные файлы останутся на месте.`,
      confirmLabel: 'Остановить',
      cancelLabel: 'Отмена',
      danger: true,
      icon: 'i-square',
    });
    if (!ok) return;
    state.busyActions.add(s.id);
    renderSession();
    try {
      const data = await api(`/api/agents/sessions/${encodeURIComponent(s.id)}/stop`, {
        method: 'POST', body: '{}',
      });
      if (data.session) applySummary(data.session, { render: false });
      toast('Сессия остановлена');
      renderSession();
      renderHistory();
      renderActivePill();
      scheduleEventsPoll(60);
      void refreshSessions({ silent: true });
    } catch (err) {
      selectOrToastError(err);
    } finally {
      state.busyActions.delete(s.id);
      renderSession();
    }
  }

  async function restartSelected() {
    const s = state.session;
    if (!s || !s.id || state.busyActions.has(s.id)) return;
    if (state.starting) return;
    const active = Boolean(s.active || isActiveStatus(s.status));
    const ok = await confirmAction({
      title: active ? 'Перезапустить сессию?' : 'Запустить сессию заново?',
      text: `${active ? 'Текущий процесс будет остановлен. ' : ''}Агент ${s.agent_name || s.agent_id} запустится с тем же промптом в папке ${s.cwd || '—'}. Провайдер / модель: ${formatSelection(s.provider, s.model)}.`,
      confirmLabel: active ? 'Перезапустить' : 'Запустить заново',
      cancelLabel: 'Отмена',
      danger: false,
      icon: 'i-restart',
    });
    if (!ok) return;
    state.busyActions.add(s.id);
    state.starting = true;
    renderSession();
    renderLaunch();
    try {
      const data = await api(`/api/agents/sessions/${encodeURIComponent(s.id)}/restart`, {
        method: 'POST', body: '{}',
      });
      if (!data.session) throw new Error('Сервер не вернул новую сессию');
      toast(active ? 'Сессия перезапущена' : 'Сессия запущена заново');
      upsertSessionSummary(data.session);
      await refreshSessions({ silent: true });
      void selectSession(data.session.id);
    } catch (err) {
      selectOrToastError(err);
    } finally {
      state.starting = false;
      state.busyActions.delete(s.id);
      renderSession();
      renderLaunch();
      renderAgents();
    }
  }

  function openContinueBar() {
    const s = state.session;
    if (!s || !s.can_continue) return;
    state.continueOpen = true;
    if (els.continueForm) els.continueForm.hidden = false;
    if (els.continueBtn) els.continueBtn.setAttribute('aria-expanded', 'true');
    if (els.continuePrompt) {
      els.continuePrompt.value = '';
      els.continuePrompt.focus({ preventScroll: false });
    }
  }

  function hideContinueBar() {
    if (els.continueForm) els.continueForm.hidden = true;
  }

  function closeContinueBar() {
    state.continueOpen = false;
    hideContinueBar();
    if (els.continueBtn) els.continueBtn.setAttribute('aria-expanded', 'false');
  }

  async function submitContinue(event) {
    event.preventDefault();
    const s = state.session;
    const promptText = (els.continuePrompt?.value || '').trim();
    if (!s || !s.id || state.starting) return;
    if (!promptText) {
      toast('Введите, что сделать дальше');
      els.continuePrompt?.focus();
      return;
    }
    const preview = promptText.length > 260 ? `${promptText.slice(0, 260)}…` : promptText;
    const ok = await confirmAction({
      title: 'Продолжить сессию?',
      text: `Агент: ${s.agent_name || s.agent_id}\nПапка: ${s.cwd || '—'}\nПровайдер / модель: ${formatSelection(s.provider, s.model)}\nПродолжение сессии ${s.provider_session_id || '(через CLI --last/--continue)'}\nЗадача: ${preview}`,
      confirmLabel: 'Продолжить',
      cancelLabel: 'Отмена',
      danger: false,
      icon: 'i-next',
    });
    if (!ok) return;
    state.starting = true;
    renderSession();
    try {
      const data = await api(`/api/agents/sessions/${encodeURIComponent(s.id)}/continue`, {
        method: 'POST',
        body: JSON.stringify({ prompt: promptText }),
      });
      if (!data.session) throw new Error('Сервер не вернул новую сессию');
      if (els.continuePrompt) els.continuePrompt.value = '';
      closeContinueBar();
      toast('Сессия продолжена');
      upsertSessionSummary(data.session);
      await refreshSessions({ silent: true });
      void selectSession(data.session.id);
    } catch (err) {
      selectOrToastError(err);
    } finally {
      state.starting = false;
      renderSession();
      renderLaunch();
    }
  }

  async function submitInput(event) {
    event.preventDefault();
    const s = state.session;
    const text = els.input?.value || '';
    if (!s || !s.id || !isSessionActive()) return;
    if (!text.trim()) return;
    try {
      const data = await api(`/api/agents/sessions/${encodeURIComponent(s.id)}/input`, {
        method: 'POST',
        body: JSON.stringify({ text, enter: true }),
      });
      if (els.input) els.input.value = '';
      if (data.session) applySummary(data.session, { render: true });
      scheduleEventsPoll(60);
    } catch (err) {
      selectOrToastError(err);
    }
  }

  // ── raw-логи ─────────────────────────────────────────────────────
  function rawUrl(sessionId, download = false, tail = 400000) {
    return `/api/agents/sessions/${encodeURIComponent(sessionId)}/raw?tail=${tail}${download ? '&download=1' : ''}`;
  }

  function updateLogLinks(sessionId) {
    if (!sessionId) return;
    const href = rawUrl(sessionId, true);
    if (els.logDownload) {
      els.logDownload.href = href;
      els.logDownload.setAttribute('download', `astra-${sessionId}.log`);
    }
  }

  async function loadRawLog(showError = false) {
    const id = state.logSessionId;
    if (!id || state.logBusy) return;
    state.logBusy = true;
    try {
      const data = await api(rawUrl(id, false));
      if (state.logSessionId !== id) return;
      const session = data.session || {};
      if (els.logTitle) els.logTitle.textContent = `Raw-лог · ${session.agent_name || session.agent_id || id}`;
      if (els.logMeta) {
        els.logMeta.textContent = `Сессия ${id} · ${formatBytes(data.size)}${session.status ? ` · ${statusLabel(session.status)}` : ''}`;
      }
      if (els.logNote) {
        els.logNote.textContent = data.truncated
          ? 'Показан последний фрагмент лога (файл большой). Полная версия доступна по кнопке «Скачать».'
          : 'Raw-вывод процесса с редактированием секретов. Файл хранится локально.';
      }
      if (els.logPre) {
        const stick = (els.logPre.scrollTop + els.logPre.clientHeight) >= (els.logPre.scrollHeight - 40);
        els.logPre.textContent = data.raw_log || '';
        if (stick || !els.logPre.dataset.loaded) els.logPre.scrollTop = els.logPre.scrollHeight;
        els.logPre.dataset.loaded = '1';
      }
      updateLogLinks(id);
    } catch (err) {
      if (showError) toast(`Не удалось открыть raw-лог: ${err.message}`);
      if (els.logPre && !els.logPre.dataset.loaded) {
        els.logPre.textContent = `Не удалось загрузить лог: ${err.message}`;
      }
    } finally {
      state.logBusy = false;
    }
  }

  function openLogs(sessionId) {
    const id = sessionId || (state.session && state.session.id) || state.selectedSessionId;
    if (!id) return;
    state.logSessionId = id;
    if (els.logPre) {
      els.logPre.textContent = 'Загружаю raw-лог…';
      delete els.logPre.dataset.loaded;
    }
    if (els.logTitle) els.logTitle.textContent = 'Raw-лог сессии';
    if (els.logMeta) els.logMeta.textContent = id;
    updateLogLinks(id);
    els.logModal.hidden = false;
    document.body.classList.add('agents-modal-open');
    void loadRawLog(true);
    clearInterval(state.logTimer);
    state.logTimer = setInterval(() => {
      if (els.logModal.hidden) return;
      const current = state.session && state.session.id === state.logSessionId ? state.session : null;
      if (!current || current.active || isActiveStatus(current.status)) void loadRawLog(false);
    }, 1200);
    requestAnimationFrame(() => { try { els.logClose?.focus({ preventScroll: true }); } catch (e) { /* ignore */ } });
  }

  function closeLogs() {
    if (!els.logModal || els.logModal.hidden) return;
    els.logModal.hidden = true;
    document.body.classList.remove('agents-modal-open');
    state.logSessionId = null;
    clearInterval(state.logTimer);
    state.logTimer = null;
  }

  async function copyLog() {
    const text = (els.logPre && els.logPre.textContent) || '';
    if (!text) { toast('Лог пуст'); return; }
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const area = document.createElement('textarea');
        area.value = text;
        area.style.position = 'fixed';
        area.style.opacity = '0';
        document.body.appendChild(area);
        area.select();
        try { document.execCommand('copy'); } finally { area.remove(); }
      }
      toast('Raw-лог скопирован');
    } catch (err) {
      toast('Не удалось скопировать — выделите текст лога вручную');
    }
  }

  // ── таймеры и видимость панели ───────────────────────────────────
  function startSessionsTimer() {
    clearInterval(state.sessionsTimer);
    state.sessionsTimer = setInterval(() => {
      if (!state.active || document.hidden) return;
      void refreshSessions({ silent: true });
    }, 3000);
  }

  function stopTimers() {
    clearInterval(state.sessionsTimer);
    state.sessionsTimer = null;
    clearTimeout(state.eventsTimer);
    state.eventsTimer = null;
  }

  async function loadInitial() {
    await refreshAgents(false);
    if (!state.active) return;
    await refreshSessions({ silent: false });
    startSessionsTimer();
    scheduleEventsPoll(300);
  }

  function setActive(active) {
    const next = Boolean(active);
    const was = state.active;
    state.active = next;
    if (next) {
      if (!state.loaded) {
        state.loaded = true;
        void loadInitial();
      } else {
        if (!state.sessionsTimer) startSessionsTimer();
        if (!was) void refreshSessions({ silent: true });
        scheduleEventsPoll(100);
      }
    } else {
      stopTimers();
      closeLogs();
    }
  }

  // ── обработчики ──────────────────────────────────────────────────
  function bindEvents() {
    els.refresh?.addEventListener('click', async () => {
      const data = await refreshAgents(true);
      if (data) {
        const ready = (data.agents || []).filter((a) => a.installed && !a.blocked && a.enabled).length;
        toast(`Проверка завершена: готово ${ready} из ${(data.agents || []).length}`);
        void refreshSessions({ silent: true });
      }
    });

    els.list?.addEventListener('click', (event) => {
      const retry = event.target.closest('[data-agents-retry]');
      if (retry) { void refreshAgents(false); return; }
      const launch = event.target.closest('[data-agent-launch]');
      if (launch && !launch.disabled) {
        event.stopPropagation();
        selectAgent(launch.dataset.agentLaunch, true);
        return;
      }
      const select = event.target.closest('[data-agent-select]');
      if (select) selectAgent(select.dataset.agentSelect, false);
    });

    els.cwd?.addEventListener('input', () => {
      state.cwdTouched = true;
      updateCwdHint(currentAgent());
    });
    els.provider?.addEventListener('input', () => {
      state.selectionHintOverride = '';
      updateSelectionHint(currentAgent());
      syncSelectionDatalists(currentAgent());
    });
    els.provider?.addEventListener('change', onProviderChange);
    els.model?.addEventListener('input', () => {
      state.selectionHintOverride = '';
      updateSelectionHint(currentAgent());
    });
    els.model?.addEventListener('change', onModelChange);
    els.selectionReset?.addEventListener('click', () => { void resetAgentSelection(); });
    els.permissionMode?.addEventListener('change', () => {
      state.formPermissionTouched = true;
      state.formPermissionAgentId = currentAgent() ? currentAgent().id : null;
      state.formPermissionMode = String(els.permissionMode.value || 'ask');
      renderLaunch();
    });
    els.astraMode?.addEventListener('change', () => {
      void changeGlobalPermission('astra', els.astraMode.value);
    });
    els.agentsDefaultMode?.addEventListener('change', () => {
      void changeGlobalPermission('agents', els.agentsDefaultMode.value);
    });
    els.sessionPermissionMode?.addEventListener('change', () => {
      void changeSessionPermissionMode(els.sessionPermissionMode.value);
    });
    els.prompt?.addEventListener('input', () => {
      if (state.formHintOverride) {
        state.formHintOverride = '';
        renderLaunch();
      }
    });
    els.form?.addEventListener('submit', onSubmitLaunch);

    els.history?.addEventListener('click', (event) => {
      const item = event.target.closest('[data-session-id]');
      if (item) void selectSession(item.dataset.sessionId);
    });
    els.historyRefresh?.addEventListener('click', async () => {
      await refreshSessions({ silent: false });
      toast('История обновлена');
    });

    els.stopBtn?.addEventListener('click', () => { void stopSelected(); });
    els.restartBtn?.addEventListener('click', () => { void restartSelected(); });
    els.continueBtn?.addEventListener('click', () => {
      if (state.continueOpen) closeContinueBar();
      else openContinueBar();
    });
    els.continueCancel?.addEventListener('click', closeContinueBar);
    els.continueForm?.addEventListener('submit', submitContinue);
    els.logsBtn?.addEventListener('click', () => openLogs());
    els.inputForm?.addEventListener('submit', submitInput);

    els.permissions?.addEventListener('click', (event) => {
      const btn = event.target.closest('[data-perm-action]');
      if (!btn || btn.disabled) return;
      void respondPermission(btn.dataset.requestId, btn.dataset.permAction);
    });

    els.stream?.addEventListener('scroll', () => {
      if (!els.stream) return;
      state.autoScroll = (els.stream.scrollTop + els.stream.clientHeight) >= (els.stream.scrollHeight - 28);
    }, { passive: true });

    els.logClose?.addEventListener('click', closeLogs);
    els.logModal?.addEventListener('click', (event) => {
      if (event.target === els.logModal) closeLogs();
    });
    els.logRefresh?.addEventListener('click', () => { void loadRawLog(true); });
    els.logCopy?.addEventListener('click', () => { void copyLog(); });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && els.logModal && !els.logModal.hidden) {
        event.preventDefault();
        closeLogs();
      }
    }, true);

    window.addEventListener('astra:agents-view', (event) => {
      setActive(Boolean(event.detail && event.detail.active));
    });
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && state.active) scheduleEventsPoll(80);
    });
  }

  function init() {
    if (!els.list || !els.form) return;
    bindEvents();
    const onAgentsView = document.body.dataset.view === 'agents'
      || location.pathname.replace(/\/+$/, '') === '/agents';
    setActive(onAgentsView);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else init();
})();
