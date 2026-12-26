#!/usr/bin/env python3
"""Встроенные чатовые инструменты Agent Manager для Астры.

Подключаются к /api/mcp/assistant/tools и /api/mcp/assistant/call под
префиксом mcp__astra_agents__. Благодаря этому voice.py автоматически
получает их в общем каталоге MCP-инструментов и может вызывать без
отдельной правки маршрутизации чата.
"""
from __future__ import annotations

import json
import os
import re

import agent_manager as am
import astra_permissions as perm_mod

PREFIX = "mcp__astra_agents__"
TOOL_LIST = PREFIX + "list"
TOOL_START = PREFIX + "start"
TOOL_SESSION = PREFIX + "session"
TOOL_PERMISSION_MODE = PREFIX + "permission_mode"

AGENT_ALIASES = {
    "opencode": ("opencode", "open code", "open-code", "опенкод", "опен код",
                 "опенкода", "опенкоде", "опенкодом"),
    "codex": ("codex", "кодекс", "кодекса", "кодексе", "кодексом"),
    "claude": ("claude", "claude code", "claude-code", "клод", "клода",
               "клоде", "клодом", "клод код"),
    "gemini": ("gemini", "gemini cli", "джемини", "гемини", "джемини cli"),
    "mock": ("mock", "мок", "мок-агент", "демо-агент", "demo"),
}

MODEL_ALIASES = {
    "deepseek": ("deepseek", "deep seek", "дипсик", "дипсика", "дипсике",
                 "дипсиком", "дип сик"),
    "claude": ("claude", "клод", "клода", "sonnet", "opus", "haiku"),
    "gpt": ("gpt", "гпт", "openai", "чатгпт", "chatgpt"),
    "gemini": ("gemini", "джемини", "гемини"),
    "qwen": ("qwen", "квен", "квэн"),
    "llama": ("llama", "лама", "ллама"),
    "mistral": ("mistral", "мистраль"),
    "free": ("free", "бесплатная", "бесплатную", "бесплатно"),
}

_NOISE_WORDS = {
    "модель", "модели", "моделью", "провайдер", "провайдера", "провайдере",
    "через", "из", "в", "во", "на", "у", "с", "и", "или", "для", "агент",
    "агента", "агентам", "агенте", "запусти", "запустить", "заставь",
    "попроси", "сделать", "сделай", "model", "provider", "agent", "from",
    "with", "the", "via", "use", "using",
}


def _norm(value) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower().replace("ё", "е"))


def _arg_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "да", "on", "вкл")


def _requested_workdir(manager, args):
    """Возвращает (абсолютный_путь_или_None, создать_ли, текст_ошибки_или_None)."""
    raw = None
    for key in ("cwd", "workdir", "working_dir", "working_directory",
                "work_folder", "working_folder", "folder", "directory"):
        value = args.get(key)
        if value is not None and str(value).strip():
            raw = str(value).strip()
            break
    if raw is None:
        return None, False, None
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
        raw = raw[1:-1].strip()
    if not raw:
        return None, False, None
    create = _arg_bool(args.get("create_cwd") if "create_cwd" in args
                       else args.get("create_dir") if "create_dir" in args
                       else args.get("mkdir"))
    normalized = manager.normalize_workdir(raw)
    existed = os.path.exists(normalized)
    try:
        resolved = manager.resolve_workdir(normalized, create=create)
    except am.AgentError as exc:
        message = exc.message
        if exc.status == 400 and not create and "не найдена" in message:
            message += (" Если пользователь просит создать проект в новой папке, повтори "
                        "вызов с create_cwd=true (внутри разрешённых папок) или уточни путь.")
        return None, False, message
    return resolved, bool(create and not existed), None


def _agent_tokens():
    out = set()
    for aid, aliases in AGENT_ALIASES.items():
        out.add(_norm(aid))
        out.update(_norm(a) for a in aliases)
    return out


def _resolve_agent(manager, raw_id):
    text = _norm(raw_id)
    if not text:
        return None, []
    ids = list(manager.adapters.keys())
    if text in ids:
        return text, ids
    matches = []
    for aid in ids:
        adapter = manager.adapters[aid]
        names = {_norm(aid), _norm(adapter.name)}
        names.update(_norm(a) for a in AGENT_ALIASES.get(aid, ()))
        for name in names:
            if not name:
                continue
            if text == name or (len(text) >= 3 and (text in name or name in text)):
                matches.append(aid)
                break
    if len(matches) == 1:
        return matches[0], ids
    return None, matches or ids


def _expand_model_terms(query):
    low = _norm(query)
    terms = set()
    for canonical, aliases in MODEL_ALIASES.items():
        if any(_norm(a) in low for a in aliases):
            terms.add(canonical)
    agent_noise = _agent_tokens()
    for token in re.findall(r"[a-zа-я0-9][a-zа-я0-9._:@+\-/]*", low):
        token = token.strip("._-/")
        if len(token) < 2:
            continue
        if token in _NOISE_WORDS or token in agent_noise:
            continue
        terms.add(token)
    return low, terms


def _search_agent_candidates(agent, query):
    """Найти варианты provider/model в агенте по неформальному запросу."""
    low, terms = _expand_model_terms(query)
    if not low:
        return []
    exact = []
    scored = []
    for opt in agent.get("provider_options") or []:
        pid = str(opt.get("id") or "").strip()
        label = str(opt.get("label") or pid).strip()
        models = [str(m) for m in (opt.get("models") or []) if str(m).strip()]
        model_list = models if models else [""]
        for model in model_list:
            full = f"{pid}/{model}" if model else pid
            hay = _norm(f" {pid} {label} {model} {full} ")
            candidate = {
                "agent_id": agent.get("id"),
                "agent_name": agent.get("name"),
                "provider": pid,
                "provider_label": label,
                "model": model,
                "full": full,
            }
            model_low = _norm(model)
            full_low = _norm(full)
            provider_low = _norm(pid)
            if low in (model_low, full_low, provider_low) or (
                    len(low) >= 3 and low in hay):
                exact.append(candidate)
                continue
            score = sum(1 for term in terms if term and term in hay)
            if score > 0:
                scored.append((score, candidate))
    if exact:
        # Уникальные варианты (модель может повторяться у разных провайдеров).
        seen = set()
        out = []
        for c in exact:
            key = (c["provider"], c["model"])
            if key not in seen:
                seen.add(key)
                out.append(c)
        return out
    if not scored:
        return []
    max_score = max(s for s, _ in scored)
    best = [c for s, c in scored if s == max_score]
    seen = set()
    out = []
    for c in best:
        key = (c["provider"], c["model"])
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out


def _format_choice(c):
    if c.get("model"):
        return f"{c['provider']}/{c['model']}"
    return f"{c['provider']} (модель по умолчанию)"


def _format_choices(candidates, limit=15):
    lines = []
    for c in candidates[:limit]:
        agent_part = f"[{c.get('agent_id')}] " if c.get("agent_id") else ""
        label = c.get("provider_label") or c.get("provider")
        choice = _format_choice(c)
        suffix = f" — {label}" if label and label != c.get("provider") else ""
        lines.append(f"  - {agent_part}{choice}{suffix}")
    if len(candidates) > limit:
        lines.append(f"  - … и ещё {len(candidates) - limit}")
    return "\n".join(lines)


def _format_provider_lines(agent, full=False, max_models=12):
    options = agent.get("provider_options") or []
    if not options:
        hint = agent.get("provider_hint") or "провайдеры не заданы в конфиге"
        return [f"    {hint}"]
    lines = []
    for opt in options:
        pid = str(opt.get("id") or "")
        label = str(opt.get("label") or pid)
        models = [str(m) for m in (opt.get("models") or []) if str(m).strip()]
        if not models:
            lines.append(f"    - {pid} ({label}): моделей нет в списке, используется модель по умолчанию")
            continue
        shown = models if full else models[:max_models]
        suffix = "" if full or len(models) <= len(shown) else f", … ещё {len(models) - len(shown)}"
        lines.append(
            f"    - {pid} ({label}): {len(models)} моделей; "
            + ", ".join(shown) + suffix
        )
    return lines


def _agent_row_text(agent, full=False):
    state = "установлен" if agent.get("installed") else "не установлен"
    if agent.get("blocked"):
        state += ", заблокирован"
    if agent.get("error") and not agent.get("installed"):
        state += f" ({agent.get('error')})"
    version = f", {agent.get('version')}" if agent.get("version") else ""
    selection = agent.get("provider") or agent.get("model")
    if agent.get("provider") or agent.get("model"):
        selection_text = f"{agent.get('provider') or '—'}/{agent.get('model') or '(по умолчанию)'}"
    else:
        selection_text = "не выбрано"
    lines = [f"- {agent.get('name')} (id: {agent.get('id')}) — {state}{version}"]
    lines.append(
        f"  Текущий выбор: {selection_text}; режим по умолчанию: "
        f"{agent.get('permission_mode_label') or perm_mod.mode_label(agent.get('permission_mode'))} "
        f"({agent.get('permission_mode') or 'ask'})."
    )
    lines.append(f"  Рабочая папка по умолчанию: {agent.get('default_cwd') or '—'}.")
    lines.append("  Провайдеры и модели:")
    lines.extend(_format_provider_lines(agent, full=full))
    if agent.get("provider_hint"):
        lines.append(f"  Подсказка: {agent.get('provider_hint')}")
    return "\n".join(lines)


def _tool_list(manager, args):
    agent_raw = args.get("agent_id") or args.get("agent") or ""
    query = str(args.get("query") or args.get("model_query") or "").strip()
    full = bool(args.get("full"))
    force = bool(args.get("refresh"))
    data = manager.check_agents(force=True) if force else manager.list_agents(force=False)
    agents = data.get("agents") or []
    by_id = {a.get("id"): a for a in agents}
    selected = None
    if agent_raw:
        aid, matches = _resolve_agent(manager, agent_raw)
        if not aid:
            avail = ", ".join(f"{x.get('id')} ({x.get('name')})" for x in agents)
            if len(matches) > 1:
                amb = ", ".join(matches)
                text = (f"Уточните агента: «{agent_raw}» похоже сразу на нескольких: {amb}. "
                        f"Доступные агенты: {avail}.")
            else:
                text = f"Агент «{agent_raw}» не найден. Доступные агенты: {avail}."
            return {"ok": True, "service": "astra_agents", "tool": "list", "text": text,
                    "data": {"agents": [a.get("id") for a in agents]}}
        selected = by_id.get(aid)
    targets = [selected] if selected else agents
    matches = []
    if query:
        for agent in targets:
            matches.extend(_search_agent_candidates(agent, query))
    lines = []
    if selected:
        lines.append(f"Агенты Agent Manager — {selected.get('name')} (id: {selected.get('id')}):")
    else:
        lines.append("Агенты Agent Manager:")
    if not selected:
        for agent in targets:
            lines.append(_agent_row_text(agent, full=full))
    else:
        lines.append(_agent_row_text(selected, full=full))
    ambiguous = False
    if query:
        lines.append("")
        lines.append(f"Поиск по запросу «{query}»:")
        if not matches:
            lines.append(
                "  Совпадений не найдено. Не выдумывай модель: уточни у пользователя "
                "провайдера и модель из списка выше."
            )
        elif len(matches) == 1:
            lines.append(f"  Однозначное совпадение: {_format_choice(matches[0])}. "
                         "Можно запускать эту пару provider/model.")
        else:
            ambiguous = True
            lines.append(f"  НЕОДНОЗНАЧНО: найдено вариантов — {len(matches)}:")
            lines.append(_format_choices(matches))
            lines.append(
                "  Задай пользователю один конкретный уточняющий вопрос с этими вариантами "
                "и не запускай агента, пока он не выберет."
            )
    lines.append("")
    snap = manager.permission_snapshot()
    lines.append(
        "Режимы разрешений (permission_mode): "
        + "; ".join(f"{m['id']} — «{m['label']}»" for m in perm_mod.modes_info())
        + "."
    )
    lines.append(
        f"Сейчас: Астра — «{snap.get('astra_label')}», новые агенты по умолчанию — "
        f"«{snap.get('agents_default_label')}»."
    )
    security = data.get("security") or {}
    allowed_roots = security.get("allowed_workdirs") or []
    lines.append(
        f"Рабочие папки запуска: по умолчанию «{data.get('default_cwd') or '—'}». "
        "В start и session(restart/continue) можно передать cwd: абсолютный путь или ~/…; "
        f"относительный путь считается от домашней папки «{data.get('home_dir') or '~'}». "
        "Новую папку внутри разрешённых мест можно создать через create_cwd=true. "
        f"Разрешённые корни: {', '.join(allowed_roots) or '—'}; "
        "системные каталоги, секреты и папка данных агентов запрещены."
    )
    if not query:
        lines.append(
            "Чтобы запустить: сгенерируй подробный промпт и вызови start(agent_id, prompt, "
            "provider, model, permission_mode, cwd). Если пользователь указал рабочую папку "
            "или проект — обязательно передай её в cwd; если папки ещё нет и пользователь "
            "просит её создать — create_cwd=true. Если пользователь назвал модель неформально "
            "(например «дипсик»), передай query в start или сначала уточни вариант."
        )
    out_agents = []
    for agent in targets:
        item = {
            "id": agent.get("id"),
            "name": agent.get("name"),
            "installed": bool(agent.get("installed")),
            "blocked": bool(agent.get("blocked")),
            "version": agent.get("version") or "",
            "provider": agent.get("provider") or "",
            "model": agent.get("model") or "",
            "permission_mode": agent.get("permission_mode") or "ask",
            "permission_mode_label": agent.get("permission_mode_label") or "",
            "provider_options": agent.get("provider_options") or [],
            "provider_hint": agent.get("provider_hint") or "",
            "default_cwd": agent.get("default_cwd") or "",
        }
        out_agents.append(item)
    result_data = {
        "agents": out_agents,
        "query": query,
        "matches": matches,
        "ambiguous": ambiguous if query else None,
        "need_clarification": bool(query and len(matches) != 1),
        "permissions": snap,
        "default_cwd": data.get("default_cwd") or "",
        "home_dir": data.get("home_dir") or "",
        "allowed_workdirs": allowed_roots,
    }
    return {
        "ok": True,
        "service": "astra_agents",
        "tool": "list",
        "text": "\n".join(lines),
        "data": result_data,
    }


def _normalize_provider_model(agent, provider, model):
    provider = str(provider or "").strip()
    model = str(model or "").strip()
    options = agent.get("provider_options") or []
    by_id = {str(o.get("id") or "").strip().lower(): o for o in options}
    by_label = {_norm(o.get("label")): o for o in options if o.get("label")}
    if provider:
        low = provider.lower()
        if low in by_id:
            provider = by_id[low].get("id")
        elif _norm(provider) in by_label:
            provider = by_label[_norm(provider)].get("id")
    if provider and model and model.lower().startswith(provider.lower() + "/"):
        model = model[len(provider) + 1:]
    if not provider and model and "/" in model:
        prefix, rest = model.split("/", 1)
        if prefix.lower() in by_id:
            provider = by_id[prefix.lower()].get("id")
            model = rest
    return provider, model


def _need_clarification(agent, matches, question, available=None):
    lines = [f"Нужно уточнить: {question}"]
    if matches:
        lines.append("Варианты:")
        lines.append(_format_choices(matches, limit=20))
    if available:
        lines.append(available)
    lines.append("Задай пользователю этот вопрос и не запускай агента до его ответа.")
    return {
        "ok": True,
        "service": "astra_agents",
        "tool": "start",
        "need_clarification": True,
        "text": "\n".join(lines),
        "data": {
            "agent_id": agent.get("id"),
            "need_clarification": True,
            "matches": matches,
        },
    }


def _resolve_start_selection(manager, agent, provider, model, query):
    provider = str(provider or "").strip()
    model = str(model or "").strip()
    query = str(query or "").strip()
    if provider or model:
        provider, model = _normalize_provider_model(agent, provider, model)
    options = agent.get("provider_options") or []
    by_id = {str(o.get("id") or "").strip().lower(): o for o in options}

    if query and not (provider and model):
        matches = _search_agent_candidates(agent, query)
        if provider:
            p_low = provider.lower()
            matches = [m for m in matches if str(m.get("provider") or "").lower() == p_low]
        if model:
            m_low = model.lower()
            matches = [m for m in matches if str(m.get("model") or "").lower() == m_low]
        if len(matches) == 1:
            choice = matches[0]
            return ("ok", choice.get("provider") or "", choice.get("model") or "")
        if not matches:
            return ("clarify", None, _need_clarification(
                agent, [],
                f"в агенте {agent.get('name')} не нашлось провайдера/модели по запросу «{query}».",
                "Назови провайдера и модель из списка list.",
            ))
        return ("clarify", matches, _need_clarification(
            agent, matches,
            f"в агенте {agent.get('name')} несколько вариантов по запросу «{query}». "
            "Какой именно провайдер и модель выбрать?",
        ))

    if not provider and not model:
        with manager._lock:
            saved = dict(manager.preferences.get(agent.get("id")) or {})
        if agent.get("id") == "opencode" and not saved and options:
            matches = []
            for opt in options:
                pid = str(opt.get("id") or "")
                label = str(opt.get("label") or pid)
                models = [str(m) for m in (opt.get("models") or []) if str(m).strip()]
                for m in (models or [""]):
                    matches.append({
                        "agent_id": agent.get("id"), "agent_name": agent.get("name"),
                        "provider": pid, "provider_label": label,
                        "model": m, "full": f"{pid}/{m}" if m else pid,
                    })
            return ("clarify", matches, _need_clarification(
                agent, matches[:30],
                "для OpenCode не выбран провайдер и модель. Какой вариант использовать?",
                "Если вариантов много, сначала назови провайдера, затем модель.",
            ))
        # Сохранённый выбор или дефолт адаптера.
        return ("ok", agent.get("provider") or "", agent.get("model") or "")

    if provider and not model:
        opt = by_id.get(provider.lower())
        if opt is not None:
            models = [str(m) for m in (opt.get("models") or []) if str(m).strip()]
            if agent.get("id") == "opencode" and models:
                matches = [{
                    "agent_id": agent.get("id"), "agent_name": agent.get("name"),
                    "provider": opt.get("id"), "provider_label": opt.get("label"),
                    "model": m, "full": f"{opt.get('id')}/{m}",
                } for m in models]
                return ("clarify", matches, _need_clarification(
                    agent, matches,
                    f"для провайдера «{opt.get('id')}» у OpenCode несколько моделей. "
                    "Какую модель выбрать?",
                ))
    if model and not provider:
        matches = _search_agent_candidates(agent, model)
        exact = [m for m in matches if str(m.get("model") or "").lower() == model.lower()]
        if len(exact) == 1:
            provider = exact[0].get("provider") or ""
            model = exact[0].get("model") or model
        elif len(exact) > 1:
            return ("clarify", exact, _need_clarification(
                agent, exact,
                f"модель «{model}» есть у нескольких провайдеров. У какого выбрать?",
            ))

    if agent.get("id") == "opencode" and options:
        if provider and provider.lower() not in by_id:
            avail = ", ".join(f"{o.get('id')} ({o.get('label')})" for o in options)
            return ("clarify", [], _need_clarification(
                agent, [],
                f"провайдер «{provider}» не найден в OpenCode.",
                f"Доступные провайдеры: {avail}.",
            ))
        if provider:
            opt = by_id[provider.lower()]
            models = [str(m) for m in (opt.get("models") or []) if str(m).strip()]
            if models and model.lower() not in {m.lower() for m in models}:
                near = _search_agent_candidates(agent, model) if model else []
                near = [m for m in near if str(m.get("provider") or "").lower() == provider.lower()]
                return ("clarify", near, _need_clarification(
                    agent, near,
                    f"модель «{model}» не найдена у провайдера {provider} в OpenCode.",
                    "Выбери модель из списка list или назови другого провайдера.",
                ))

    return ("ok", provider, model)


def _tool_start(manager, args):
    agent_raw = args.get("agent_id") or args.get("agent") or ""
    prompt = str(args.get("prompt") or args.get("task") or "").strip()
    provider = str(args.get("provider") or "").strip()
    model = str(args.get("model") or "").strip()
    query = str(args.get("query") or args.get("model_query") or "").strip()
    if not agent_raw:
        return {"ok": False, "error": "Не указан agent_id. Сначала вызови list и уточни агента."}
    aid, matches = _resolve_agent(manager, agent_raw)
    if not aid:
        return {"ok": False,
                "error": f"Агент «{agent_raw}» не найден. Доступны: {', '.join(manager.adapters.keys())}."}
    if not prompt:
        return {"ok": False, "error": "Не указан prompt — сгенерируй подробный текст задачи."}
    data = manager.list_agents(force=False)
    agent = next((a for a in data.get("agents") or [] if a.get("id") == aid), None)
    if not agent:
        return {"ok": False, "error": f"Агент {aid} не найден в списке Agent Manager."}
    if not agent.get("installed") or agent.get("blocked") or not agent.get("enabled", True):
        reason = agent.get("error") or "CLI не установлен"
        hint = agent.get("install_hint") or ""
        return {"ok": False,
                "error": f"Агент {agent.get('name')} недоступен: {reason}. {hint}".strip()}

    resolved = _resolve_start_selection(manager, agent, provider, model, query)
    if resolved[0] == "clarify":
        return resolved[2]
    _, sel_provider, sel_model = resolved

    raw_mode = args.get("permission_mode")
    if raw_mode is None or not str(raw_mode).strip():
        session_mode = agent.get("permission_mode") or perm_mod.get_agent_mode(aid)
    else:
        session_mode = perm_mod.normalize_mode(raw_mode, None)
        if not session_mode:
            return {"ok": False,
                    "error": "Неизвестный permission_mode. Доступны: ask, deny_delete, "
                             "confirm_all, allow_all."}
    req_mode = perm_mod.mode_info(session_mode)
    workdir, cwd_created, cwd_error = _requested_workdir(manager, args)
    if cwd_error:
        return {"ok": False, "error": cwd_error,
                "data": {"agent_id": agent.get("id"), "cwd": args.get("cwd")}}
    explicit_selection = bool(provider or model or query)
    try:
        summary = manager.start_session(
            aid, prompt, cwd=workdir, provider=sel_provider, model=sel_model,
            permission_mode=session_mode, origin="chat",
            persist_selection=explicit_selection,
        )
    except am.AgentError as exc:
        return {"ok": False, "error": exc.message}
    choice_text = (f"{sel_provider}/{sel_model}" if sel_provider or sel_model
                   else "выбор по умолчанию")
    mode_warning = ""
    if session_mode == "allow_all":
        mode_warning = (" Внимание: режим «Разрешать всё» снимает подтверждения для "
                        "действий агента; катастрофические команды и защита секретов "
                        "остаются заблокированными.")
    cwd_text = f"{summary.get('cwd')}" + (" (папка создана)" if cwd_created else "")
    lines = [
        f"Запущено: {summary.get('agent_name')} (agent_id: {summary.get('agent_id')}).",
        f"Провайдер / модель: {choice_text}.",
        f"Режим разрешений: «{req_mode.get('label')}» ({session_mode}).{mode_warning}",
        f"Рабочая папка: {cwd_text}.",
        f"Сессия: {summary.get('id')}, статус: {summary.get('status')}.",
        "Процесс идёт в фоне; поток выполнения, вызовы инструментов и изменения файлов "
        "видны во вкладке «AI Agents» (/agents).",
    ]
    if summary.get("origin") == "chat":
        lines.append("Сессия помечена как запущенная из чата — вкладка AI Agents "
                     "автоматически откроет её.")
    return {
        "ok": True,
        "service": "astra_agents",
        "tool": "start",
        "text": "\n".join(lines),
        "data": {
            "session_id": summary.get("id"),
            "status": summary.get("status"),
            "agent_id": summary.get("agent_id"),
            "provider": summary.get("provider"),
            "model": summary.get("model"),
            "permission_mode": summary.get("permission_mode"),
            "permission_mode_label": summary.get("permission_mode_label"),
            "cwd": summary.get("cwd"),
            "cwd_created": cwd_created,
            "origin": summary.get("origin"),
            "url": "/agents",
        },
    }


def _session_brief(s, full=False):
    item = {
        "id": s.get("id"),
        "agent_id": s.get("agent_id"),
        "agent_name": s.get("agent_name"),
        "provider": s.get("provider") or "",
        "model": s.get("model") or "",
        "permission_mode": s.get("permission_mode") or "ask",
        "permission_mode_label": s.get("permission_mode_label") or "",
        "origin": s.get("origin") or "ui",
        "status": s.get("status"),
        "active": bool(s.get("active")),
        "cwd": s.get("cwd"),
        "pending_permission_count": s.get("pending_permission_count") or 0,
        "can_stop": bool(s.get("can_stop")),
        "can_restart": bool(s.get("can_restart")),
        "can_continue": bool(s.get("can_continue")),
        "error": s.get("error"),
        "created_at": s.get("created_at"),
        "updated_at": s.get("updated_at"),
        "prompt": (s.get("prompt") or "")[:500],
    }
    if full:
        item["pending_permissions"] = s.get("pending_permissions") or []
        item["exit_code"] = s.get("exit_code")
        item["provider_session_id"] = s.get("provider_session_id")
        item["parent_id"] = s.get("parent_id")
        item["command_display"] = s.get("command_display") or ""
    return item


def _find_session(manager, session_id=None, prefer_active=True):
    if session_id:
        return manager.session_detail(session_id).get("session")
    sessions = manager.list_sessions(limit=100).get("sessions") or []
    if not sessions:
        return None
    active = [s for s in sessions if s.get("active")]
    if prefer_active and active:
        return active[0]
    return sessions[0]


def _session_text_line(s):
    mode = s.get("permission_mode") or "ask"
    choice = (f"{s.get('provider')}/{s.get('model')}" if s.get("provider") or s.get("model")
              else "по умолчанию")
    origin = "из чата" if s.get("origin") == "chat" else "UI"
    pending = s.get("pending_permission_count") or 0
    pend = f", ждёт разрешений: {pending}" if pending else ""
    prompt = " ".join(str(s.get("prompt") or "").split())[:140]
    err = f", ошибка: {s.get('error')}" if s.get("error") else ""
    return (f"- {s.get('id')} · {s.get('agent_name')} [{s.get('status')}] · {choice} · "
            f"режим {mode} ({s.get('permission_mode_label') or perm_mod.mode_label(mode)}) · "
            f"{origin}{pend}{err}\n  {prompt}")


def _tool_session(manager, args):
    action = str(args.get("action") or "status").strip().lower()
    action = {
        "список": "list", "list_sessions": "list", "sessions": "list",
        "статус": "status", "detail": "status", "get": "status",
        "стоп": "stop", "остановить": "stop", "останови": "stop",
        "перезапуск": "restart", "перезапустить": "restart", "перезапусти": "restart",
        "продолжить": "continue", "продолжи": "continue", "continue_last": "continue",
        "ввод": "input", "stdin": "input", "send": "input",
        "разрешение": "permission", "permission": "permission",
        "ответ": "permission", "approve": "permission",
        "режим": "set_mode", "mode": "set_mode", "set_mode": "set_mode",
        "set_permission_mode": "set_mode",
    }.get(action, action)
    session_id = str(args.get("session_id") or args.get("id") or "").strip()

    if action == "list":
        limit = args.get("limit") or 10
        data = manager.list_sessions(limit=limit)
        sessions = data.get("sessions") or []
        if args.get("active_only"):
            sessions = [s for s in sessions if s.get("active")]
        if args.get("agent_id"):
            aid, _ = _resolve_agent(manager, args.get("agent_id"))
            if aid:
                sessions = [s for s in sessions if s.get("agent_id") == aid]
        lines = ["Сессии Agent Manager (последние сверху):"] if sessions else [
            "Сессий Agent Manager пока нет."]
        lines.extend(_session_text_line(s) for s in sessions)
        lines.append("Управление: session(action=status|stop|restart|continue|input|permission|set_mode, session_id=...).")
        return {"ok": True, "service": "astra_agents", "tool": "session",
                "text": "\n".join(lines),
                "data": {"sessions": [_session_brief(s) for s in sessions]}}

    try:
        session = _find_session(manager, session_id or None)
    except am.AgentError as exc:
        return {"ok": False, "error": exc.message}
    if not session:
        return {"ok": True, "service": "astra_agents", "tool": "session",
                "text": "Сессий Agent Manager пока нет.",
                "data": {"session": None}}

    sid = session.get("id")
    if action == "status":
        detail = manager.session_detail(sid).get("session")
        brief = _session_brief(detail, full=True)
        lines = [
            f"Сессия {sid}: {detail.get('agent_name')} ({detail.get('agent_id')}), статус: {detail.get('status')}.",
            f"Провайдер / модель: {detail.get('provider') or '—'}/{detail.get('model') or '(по умолчанию)'}.",
            f"Режим разрешений: «{detail.get('permission_mode_label') or perm_mod.mode_label(detail.get('permission_mode'))}» ({detail.get('permission_mode')}).",
            f"Рабочая папка: {detail.get('cwd') or '—'}; источник: {detail.get('origin') or 'ui'}.",
        ]
        if detail.get("error"):
            lines.append(f"Ошибка: {detail.get('error')}")
        pending = detail.get("pending_permissions") or []
        if pending:
            lines.append(f"Ожидают разрешения ({len(pending)}):")
            for req in pending[:5]:
                lines.append(
                    f"  - request_id={req.get('request_id')} · {req.get('tool')} · "
                    f"{req.get('description')}"
                )
        lines.append(f"Смотреть в UI: /agents (сессия {sid}).")
        return {"ok": True, "service": "astra_agents", "tool": "session",
                "text": "\n".join(lines), "data": {"session": brief}}

    if action == "stop":
        result = manager.stop_session(sid, reason="chat")
        s = result.get("session") or {}
        return {"ok": True, "service": "astra_agents", "tool": "session",
                "text": f"Сессия {sid} остановлена (статус: {s.get('status') if s else '—'}).",
                "data": {"session": _session_brief(s, full=True)}}

    if action == "restart":
        workdir, cwd_created, cwd_error = _requested_workdir(manager, args)
        if cwd_error:
            return {"ok": False, "error": cwd_error}
        try:
            result = manager.restart_session(sid, cwd=workdir)
        except am.AgentError as exc:
            return {"ok": False, "error": exc.message}
        s = result.get("session") or {}
        cwd_note = f" Рабочая папка: {s.get('cwd')}" + (" (создана)." if cwd_created else ".")
        return {"ok": True, "service": "astra_agents", "tool": "session",
                "text": (f"Сессия {sid} перезапущена как новая сессия {s.get('id')} "
                         f"с сохранением провайдера/модели и режима "
                         f"«{s.get('permission_mode_label')}».{cwd_note} Смотреть в /agents."),
                "data": {"session": _session_brief(s, full=True), "new_session_id": s.get("id"),
                         "cwd_created": cwd_created}}

    if action == "continue":
        prompt = args.get("prompt")
        if prompt is not None and not str(prompt).strip():
            prompt = None
        workdir, cwd_created, cwd_error = _requested_workdir(manager, args)
        if cwd_error:
            return {"ok": False, "error": cwd_error}
        try:
            result = manager.continue_session(sid, prompt, cwd=workdir)
        except am.AgentError as exc:
            return {"ok": False, "error": exc.message}
        s = result.get("session") or {}
        cwd_note = f" Рабочая папка: {s.get('cwd')}" + (" (создана)." if cwd_created else ".")
        return {"ok": True, "service": "astra_agents", "tool": "session",
                "text": (f"Продолжение сессии {sid} запущено как {s.get('id')} "
                         f"({s.get('agent_name')}, статус {s.get('status')}).{cwd_note} "
                         "Смотреть в /agents."),
                "data": {"session": _session_brief(s, full=True), "new_session_id": s.get("id"),
                         "cwd_created": cwd_created}}

    if action == "input":
        text = args.get("text")
        if text is None:
            text = args.get("input")
        if text is None or str(text) == "":
            return {"ok": False, "error": "Не указан text для stdin."}
        try:
            manager.send_input(sid, str(text), enter=bool(args.get("enter", True)))
        except am.AgentError as exc:
            return {"ok": False, "error": exc.message}
        return {"ok": True, "service": "astra_agents", "tool": "session",
                "text": f"Текст отправлен в stdin сессии {sid}.",
                "data": {"session_id": sid}}

    if action == "permission":
        decision = str(args.get("decision") or "").strip().lower()
        if decision in ("allow", "разрешить", "да", "yes", "approve"):
            decision = "allow"
        elif decision in ("deny", "отклонить", "нет", "no", "reject"):
            decision = "deny"
        else:
            return {"ok": False, "error": "Укажи decision=allow или deny."}
        pending = session.get("pending_permissions") or []
        req_id = str(args.get("request_id") or "").strip()
        if not req_id:
            if not pending:
                return {"ok": True, "service": "astra_agents", "tool": "session",
                        "text": f"В сессии {sid} нет ожидающих запросов разрешения.",
                        "data": {"session_id": sid, "pending": []}}
            if len(pending) > 1:
                lines = [f"В сессии {sid} несколько запросов разрешения — уточни, какой именно:"]
                for req in pending:
                    lines.append(
                        f"  - request_id={req.get('request_id')} · {req.get('tool')} · "
                        f"{req.get('description')}"
                    )
                return {"ok": True, "service": "astra_agents", "tool": "session",
                        "need_clarification": True, "text": "\n".join(lines),
                        "data": {"session_id": sid, "pending": pending}}
            req_id = str(pending[0].get("request_id") or "")
        try:
            result = manager.respond_permission(sid, req_id, decision)
        except am.AgentError as exc:
            return {"ok": False, "error": exc.message}
        s = result.get("session") or {}
        verb = "разрешён" if decision == "allow" else "отклонён"
        return {"ok": True, "service": "astra_agents", "tool": "session",
                "text": f"Запрос {req_id} в сессии {sid} {verb}.",
                "data": {"session": _session_brief(s, full=True), "decision": decision,
                         "request_id": req_id}}

    if action == "set_mode":
        mode = args.get("permission_mode") or args.get("mode")
        if not mode:
            return {"ok": False, "error": "Укажи permission_mode: ask, deny_delete, confirm_all или allow_all."}
        try:
            result = manager.set_session_permission_mode(sid, mode)
        except am.AgentError as exc:
            return {"ok": False, "error": exc.message}
        s = result.get("session") or {}
        return {"ok": True, "service": "astra_agents", "tool": "session",
                "text": (f"Режим разрешений сессии {sid} изменён на "
                         f"«{s.get('permission_mode_label')}» ({s.get('permission_mode')}). "
                         "Новые запросы будут обрабатываться по новому режиму."),
                "data": {"session": _session_brief(s, full=True)}}

    return {"ok": False,
            "error": f"Неизвестное действие session: {action}. Доступны: list, status, stop, "
                     "restart, continue, input, permission, set_mode."}


def _tool_permission_mode(manager, args):
    target = str(args.get("target") or "").strip()
    if not target:
        return {"ok": False, "error": "Укажи target: astra (режим самой Астры), agents (новые агенты по умолчанию) или agent (конкретный агент)."}
    mode = args.get("mode")
    if mode is not None:
        mode = perm_mod.normalize_mode(mode, None)
        if not mode:
            return {"ok": False,
                    "error": "Неизвестный режим. Доступны: ask («С вопросом»), deny_delete "
                             "(«Без удаления»), confirm_all («Всё с подтверждением»), "
                             "allow_all («Разрешать всё»)."}
    reset = bool(args.get("reset"))
    agent_id = args.get("agent_id")
    if target.strip().lower() in ("agent", "агент") and agent_id:
        aid, _ = _resolve_agent(manager, agent_id)
        if not aid:
            return {"ok": False,
                    "error": f"Агент «{agent_id}» не найден. Доступны: {', '.join(manager.adapters.keys())}."}
        agent_id = aid
    try:
        result = manager.update_permission_settings(
            target, mode=mode, agent_id=agent_id, reset=reset)
    except am.AgentError as exc:
        return {"ok": False, "error": exc.message}
    snap = manager.permission_snapshot()
    tgt = result.get("target")
    if mode is None and not reset:
        if tgt == "astra":
            text = (f"Режим самой Астры: «{snap.get('astra_label')}» "
                    f"({snap.get('astra_mode')}).")
        elif tgt == "agents":
            text = (f"Режим новых агентов по умолчанию: «{snap.get('agents_default_label')}» "
                    f"({snap.get('agents_default_mode')}).")
        else:
            aid = result.get("agent_id")
            text = (f"Режим агента {aid}: «{result.get('label')}» "
                    f"({result.get('permission_mode')}).")
    else:
        label = result.get("label") or perm_mod.mode_label(mode)
        actual = result.get("astra_mode") or result.get("agents_default_mode") or result.get("permission_mode")
        if tgt == "astra":
            text = (f"Режим самой Астры изменён на «{label}» ({actual}). "
                    "Он применяется со следующего действия Астры.")
        elif tgt == "agents":
            text = (f"Режим новых агентов по умолчанию изменён на «{label}» ({actual}). "
                    "Уже запущенные сессии сохраняют свой режим.")
        else:
            text = (f"Режим агента {result.get('agent_id')} изменён на «{label}» ({actual}). "
                    "Он будет использоваться при следующих запусках этого агента.")
        if mode == "allow_all":
            text += (" Внимание: «Разрешать всё» снимает подтверждения. Катастрофические "
                     "команды и защита файлов секретов остаются заблокированными.")
    return {
        "ok": True,
        "service": "astra_agents",
        "tool": "permission_mode",
        "text": text,
        "data": {"result": result, "permissions": snap},
    }


def tool_definitions(manager=None):
    modes = perm_mod.MODE_ORDER
    mode_desc = "; ".join(
        f"{m['id']} = «{m['label']}» ({m['description']})" for m in perm_mod.modes_info()
    )
    schemas = [
        {
            "type": "function",
            "function": {
                "name": TOOL_LIST,
                "description": (
                    "Agent Manager: получить список CLI-агентов (Codex, Claude Code, OpenCode, "
                    "Gemini, Mock), их установку, доступных провайдеров и моделей, текущий выбор, "
                    "режимы разрешений. ВСЕГДА вызывай этот инструмент перед запуском агента, "
                    "чтобы получить провайдеров/модели. Если пользователь назвал модель неформально "
                    "(«дипсик», «клод», «sonnet») — передай query; инструмент покажет совпадения и "
                    "признак неоднозначности. При неоднозначности задай пользователю один конкретный "
                    "уточняющий вопрос и не запускай агента без выбора."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "agent_id": {
                            "type": "string",
                            "description": "Агент: opencode, codex, claude, gemini, mock или алиас вроде «опенкод». Можно не указывать, чтобы увидеть всех.",
                        },
                        "query": {
                            "type": "string",
                            "description": "Неформальный запрос провайдера/модели: «дипсик», «deepseek flash», «sonnet». Вернёт совпадения и ambiguous=true, если выбор неоднозначен.",
                        },
                        "full": {
                            "type": "boolean",
                            "description": "Показать все модели провайдеров, а не первые 12.",
                        },
                        "refresh": {
                            "type": "boolean",
                            "description": "Принудительно проверить установку и заново получить динамический список моделей.",
                        },
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": TOOL_START,
                "description": (
                    "Agent Manager: запустить задачу внешнему CLI-агенту. Сгенерируй подробный "
                    "самостоятельный промпт (prompt) по просьбе пользователя. Перед вызовом получи "
                    "список провайдеров/моделей через list. Если пользователь назвал модель "
                    "неформально (например «дипсик из опенкода») — передай query; при нескольких "
                    "вариантах инструмент вернёт need_clarification с вопросом и вариантами: задай "
                    "этот вопрос пользователю и не запускай до ответа. Явный provider/model "
                    "проверяется по списку. permission_mode: " + mode_desc + ". Указывай allow_all "
                    "только если пользователь ЯВНО попросил «разреши всё / разрешение ему всё»; "
                    "deny_delete — если явно сказал «без удаления / не разрешать удаление»; "
                    "confirm_all — если «всё с подтверждением»; иначе не указывай или ask. "
                    "cwd — рабочая папка запуска агента. Если пользователь указал папку, каталог "
                    "или проект (например «сделай сайт в папке ~/projects/vantus»), обязательно "
                    "передай этот путь в cwd; можно использовать ~/… или путь относительно ~. "
                    "Если папки ещё нет, а пользователь просит создать проект в новой папке — "
                    "передай create_cwd=true (создаётся только внутри разрешённых папок). Если "
                    "пользователь не указал папку — не выдумывай её, оставь cwd пустым "
                    "(будет папка по умолчанию из list). "
                    "Сессия запускается в фоне и автоматически показывается во вкладке AI Agents."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "agent_id": {
                            "type": "string",
                            "description": "ID агента или алиас: opencode, codex, claude, gemini, mock.",
                        },
                        "prompt": {
                            "type": "string",
                            "description": "Полный подробный промпт задачи, сгенерированный Астрой.",
                        },
                        "provider": {
                            "type": "string",
                            "description": "Провайдер из list, например opencode, openai, anthropic.",
                        },
                        "model": {
                            "type": "string",
                            "description": "Модель из list, например deepseek-v4.1-flash-free.",
                        },
                        "query": {
                            "type": "string",
                            "description": "Неформальный запрос модели/провайдера, если точная пара ещё не выбрана: «дипсик». При неоднозначности вернёт need_clarification.",
                        },
                        "permission_mode": {
                            "type": "string",
                            "enum": list(modes),
                            "description": "Режим разрешений сессии: " + mode_desc,
                        },
                        "cwd": {
                            "type": "string",
                            "description": "Рабочая папка запуска агента: абсолютный путь, ~/… или путь относительно домашней папки. Если пользователь назвал папку/проект — передай её сюда. Не указывай, если пользователь не задавал папку (тогда используется папка по умолчанию).",
                        },
                        "create_cwd": {
                            "type": "boolean",
                            "description": "Создать папку из cwd, если её ещё нет (только внутри разрешённых корней; по умолчанию false).",
                        },
                    },
                    "required": ["agent_id", "prompt"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": TOOL_SESSION,
                "description": (
                    "Agent Manager: смотреть и менять работу запущенных агентов из чата. "
                    "action=list — последние сессии; status — состояние и ожидающие разрешения; "
                    "stop — остановить; restart — перезапустить с тем же выбором и режимом "
                    "(можно передать новый cwd и create_cwd); continue — продолжить сессию "
                    "(можно передать новый prompt и cwd/create_cwd); input — отправить "
                    "text в stdin; permission — ответить на запрос разрешения (decision=allow|deny, "
                    "request_id или единственный ожидающий); set_mode — сменить режим разрешений "
                    "сессии (permission_mode). Если session_id не указан, берётся активная/последняя "
                    "сессия. Вызывай permission/stop/restart только по явной просьбе пользователя; "
                    "не одобряй запросы разрешений самовольно."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["list", "status", "stop", "restart", "continue", "input",
                                     "permission", "set_mode"],
                            "description": "Действие над сессиями Agent Manager.",
                        },
                        "session_id": {
                            "type": "string",
                            "description": "ID сессии; можно не указывать для активной/последней.",
                        },
                        "prompt": {
                            "type": "string",
                            "description": "Новый промпт для action=continue (необязательно).",
                        },
                        "cwd": {
                            "type": "string",
                            "description": "Для restart/continue: новая рабочая папка запуска (абсолютный путь, ~/… или от ~). Без него сохраняется папка исходной сессии.",
                        },
                        "create_cwd": {
                            "type": "boolean",
                            "description": "Для restart/continue: создать папку cwd, если её нет (внутри разрешённых корней).",
                        },
                        "text": {
                            "type": "string",
                            "description": "Текст для action=input (stdin).",
                        },
                        "request_id": {
                            "type": "string",
                            "description": "ID запроса разрешения для action=permission.",
                        },
                        "decision": {
                            "type": "string",
                            "enum": ["allow", "deny"],
                            "description": "Решение для action=permission.",
                        },
                        "permission_mode": {
                            "type": "string",
                            "enum": list(modes),
                            "description": "Новый режим для action=set_mode: " + mode_desc,
                        },
                        "agent_id": {
                            "type": "string",
                            "description": "Фильтр по агенту для action=list.",
                        },
                        "active_only": {
                            "type": "boolean",
                            "description": "Для action=list показать только активные сессии.",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Для action=list — сколько сессий показать (по умолчанию 10).",
                        },
                    },
                    "required": ["action"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": TOOL_PERMISSION_MODE,
                "description": (
                    "Agent Manager: посмотреть или изменить режимы разрешений Астры и агентов. "
                    "target=astra — режим самой Астры в чате (её run_bash и действия); target=agents — "
                    "режим по умолчанию для новых сессий агентов; target=agent + agent_id — "
                    "персональный режим конкретного агента. Режимы: " + mode_desc + ". Вызывай "
                    "изменение только по явной просьбе пользователя (например «работай без удаления» "
                    "→ target=astra, mode=deny_delete; «запускай агентов с подтверждением» → "
                    "target=agents, mode=confirm_all; «разреши себе всё» → target=astra, "
                    "mode=allow_all). Без mode возвращает текущий режим."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "target": {
                            "type": "string",
                            "enum": ["astra", "agents", "agent"],
                            "description": "Кому задать режим: astra, agents (по умолчанию для новых агентов) или agent (конкретному агенту).",
                        },
                        "mode": {
                            "type": "string",
                            "enum": list(modes),
                            "description": "Режим: " + mode_desc,
                        },
                        "agent_id": {
                            "type": "string",
                            "description": "ID/алиас агента при target=agent.",
                        },
                        "reset": {
                            "type": "boolean",
                            "description": "Сбросить персональный режим агента (target=agent).",
                        },
                    },
                    "required": ["target"],
                },
            },
        },
    ]
    return schemas


def call_tool(manager, name, arguments=None):
    args = arguments if isinstance(arguments, dict) else {}
    try:
        if name == TOOL_LIST:
            return _tool_list(manager, args)
        if name == TOOL_START:
            return _tool_start(manager, args)
        if name == TOOL_SESSION:
            return _tool_session(manager, args)
        if name == TOOL_PERMISSION_MODE:
            return _tool_permission_mode(manager, args)
        return {"ok": False, "error": f"Неизвестный встроенный инструмент Agent Manager: {name}"}
    except am.AgentError as exc:
        return {"ok": False, "error": exc.message}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
