#!/usr/bin/env python3
"""Astra Agent Manager: диспетчер внешних CLI-агентов.

Модуль не заменяет Codex / Claude Code / OpenCode / Gemini, а запускает их
как дочерние процессы (PTY на Linux, ConPTY через pywinpty на Windows при
наличии, pipe-fallback), нормализует их вывод в AgentEvent и хранит историю
сессий локально.

Пользовательские агенты добавляются через agents.local.json, agents.d/*.json
или записью с "adapter": "generic" в agents.json. Парсеры конкретных CLI
живут в адаптерах ниже; всё остальное (запуск, безопасность, история, UI API)
от них не зависит.
"""
from __future__ import annotations

import atexit
import codecs
import errno
import json
import os
import platform
import re
import select
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent

try:
    import astra_permissions as perm_mod
except ImportError:  # запуск тестов/CLI из каталога new без родителя в sys.path
    import sys as _sys
    _parent = str(ROOT.parent)
    if _parent not in _sys.path:
        _sys.path.insert(0, _parent)
    import astra_permissions as perm_mod

try:  # POSIX PTY
    import pty as _pty
    import termios as _termios
    import fcntl as _fcntl
    import struct as _struct
except Exception:  # pragma: no cover - Windows
    _pty = _termios = _fcntl = _struct = None

try:  # optional Windows ConPTY support
    import winpty as _winpty  # type: ignore
except Exception:  # pragma: no cover
    _winpty = None

EVENT_TYPES = (
    "session_started",
    "session_status_changed",
    "output",
    "tool_call",
    "file_change",
    "permission_request",
    "permission_mode_changed",
    "error",
    "session_finished",
    "session_cancelled",
)
SESSION_STATUSES = (
    "idle", "starting", "running", "waiting_permission",
    "error", "done", "cancelled",
)
ACTIVE_STATUSES = {"starting", "running", "waiting_permission"}
FINAL_STATUSES = {"done", "error", "cancelled"}
MAX_MEMORY_EVENTS = 4000
MAX_API_EVENTS = 2000
MAX_RAW_TAIL = 400_000

ANSI_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
SECRET_KEY_RE = re.compile(r"(?i)(key|token|secret|password|passwd|credential|auth)")
SECRET_REF_RE = re.compile(r"^\$\{(env|keyring):([^}]+)\}$")
PROVIDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@+-]{0,63}$")
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@#+\[\]-]{0,159}$")
PERMISSION_RAW_RE = re.compile(
    r"(?i)(permission|approval|allow|разреш|подтверд|одобр).*"
    r"(\?\s*$|\[[yYдД]/[nNнН]\]|\([yY]/[nN]\)|y/n|да/нет)"
)
FILE_RAW_RE = re.compile(
    r"(?i)^\s*(?:wrote|created|edited|updated|modified|deleted|"
    r"записал[а]?|создал[а]?|изменил[а]?|обновил[а]?|удалил[а]?)\s+"
    r"(?:file\s+|файл\s+)?[`\"']?([^\s`\"']+)"
)
AUTH_FAILURE_RE = re.compile(
    r"(?i)(?:not logged in|not authenticated|authentication[_ -]?failed|"
    r"no[_ -]?credential|provider\.auth|no api key|missing api key|"
    r"invalid (?:x-)?api[ _-]?key|api key (?:is )?(?:invalid|missing|expired|not set)|"
    r"login required|please (?:run )?/?login|"
    r"run [`'\"][a-z0-9_-]+(?:\s+[a-z0-9_-]+)?\s+login[`'\"]|"
    r"\b(?:codex|claude|opencode|gemini)\s+login\b|unauthorized|\b401\b|"
    r"sign in to continue|войдите (?:в|на)|не выполнен вход|не авторизован|требуется авторизация)"
)
QUOTA_FAILURE_RE = re.compile(
    r"(?i)(?:provider\.quota|insufficient[_ -]?quota|quota (?:exceeded|exhausted)|"
    r"usage credits?|credit balance|out of credits|exceeded your current quota|"
    r"payment required|billing (?:limit|issue)|subscription (?:required|expired)|"
    r"status[=: ]*402\b|http 402\b|\b402 payment required\b|"
    r"закончил[а-я]* (?:кредиты|квот)|квота (?:исчерпана|превышена)|"
    r"недостаточно средств|пополните баланс)"
)
RATE_LIMIT_RE = re.compile(
    r"(?i)(?:rate[_ -]?limit(?:ed|ing)?|too many requests|resource[_ -]?exhausted|"
    r"hit (?:your )?(?:usage )?limit|usage limit|limit (?:reached|exceeded)|"
    r"overloaded|temporarily unavailable|try again later|\b429\b|\b529\b|"
    r"превышен лимит|слишком много запросов|лимит (?:исчерпан|превышен))"
)
REDACTION_PATTERNS = (
    (re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{10,}\b"), "[REDACTED]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"), "[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"), "[REDACTED]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"), "[REDACTED]"),
    (re.compile(
        r"(?i)(\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|"
        r"secret|password|passwd)\b\s*[:=]\s*[\"']?)([^\s\"']{6,})"
    ), r"\1[REDACTED]"),
)


class AgentError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = str(message)
        self.status = int(status or 400)


def redact_text(text, extra_secrets=()):
    if not isinstance(text, str):
        return text
    result = text
    for secret in sorted({str(s) for s in extra_secrets if s and len(str(s)) >= 6},
                         key=len, reverse=True):
        result = result.replace(secret, "[REDACTED]")
    for pattern, repl in REDACTION_PATTERNS:
        result = pattern.sub(repl, result)
    return result


def redact_obj(value, extra_secrets=()):
    if isinstance(value, str):
        return redact_text(value, extra_secrets)
    if isinstance(value, list):
        return [redact_obj(v, extra_secrets) for v in value]
    if isinstance(value, tuple):
        return [redact_obj(v, extra_secrets) for v in value]
    if isinstance(value, dict):
        return {k: redact_obj(v, extra_secrets) for k, v in value.items()}
    return value


def strip_ansi(text):
    text = ANSI_RE.sub("", str(text or ""))
    return text.replace("\x00", "")


def _auth_failure_message(agent_id, agent_name):
    ident = f"{agent_id or ''} {agent_name or ''}".lower()
    if "codex" in ident:
        return ("Codex CLI не авторизован. Выполните «codex login» в терминале "
                "или задайте CODEX_API_KEY, затем повторите запуск.")
    if "claude" in ident:
        return ("Claude Code не авторизован. Запустите «claude» и выполните /login "
                "(или задайте ANTHROPIC_API_KEY), затем повторите запуск.")
    if "opencode" in ident:
        return ("OpenCode не авторизован. Выполните «opencode auth login», проверьте "
                "провайдеров командой «opencode auth list» и повторите запуск.")
    if "gemini" in ident:
        return ("Gemini CLI не авторизован. Запустите «gemini» и войдите в Google-аккаунт "
                "или задайте GEMINI_API_KEY, затем повторите запуск.")
    label = str(agent_name or agent_id or "CLI-агент").strip()
    return (f"{label} не авторизован. Войдите в CLI в терминале или задайте API-ключ "
            "через переменную окружения/OS keychain и повторите запуск.")


def classify_agent_failure(agent_id, agent_name, blob):
    """Распознаёт типовые сбои CLI (авторизация, квота, лимит) по тексту вывода.

    Возвращает (code, понятное сообщение) либо (None, "") для неизвестной ошибки.
    """
    text = str(blob or "")
    if not text.strip():
        return None, ""
    ident = f"{agent_id or ''} {agent_name or ''}".lower()
    label = str(agent_name or agent_id or "CLI-агент").strip()
    if AUTH_FAILURE_RE.search(text):
        return "auth_required", _auth_failure_message(agent_id, agent_name)
    if QUOTA_FAILURE_RE.search(text):
        if "opencode" in ident:
            return ("quota_exceeded",
                    "OpenCode: закончились кредиты или квота провайдера. Пополните баланс/подписку "
                    "у выбранного провайдера или выберите другого провайдера/модель и повторите запуск.")
        return ("quota_exceeded",
                f"{label}: закончились кредиты или квота провайдера. Пополните баланс/подписку "
                "или выберите другого провайдера/модель и повторите запуск.")
    if RATE_LIMIT_RE.search(text):
        return ("rate_limited",
                f"{label}: превышен лимит запросов или временно недоступна квота провайдера. "
                "Подождите немного или проверьте лимиты тарифа и повторите запуск.")
    return None, ""


def _now():
    return time.time()


def _deep_merge(base, extra):
    if not isinstance(base, dict) or not isinstance(extra, dict):
        return extra
    merged = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _cmd_key(value):
    base = os.path.basename(str(value or "").strip()).lower()
    for suffix in (".exe", ".cmd", ".bat", ".ps1"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break
    return base


def _expand_token(value, root=ROOT):
    text = str(value or "")
    return (text
            .replace("${python}", sys.executable)
            .replace("${app_dir}", str(root))
            .replace("${home}", os.path.expanduser("~"))
            .replace("${python_exe}", sys.executable))


def _is_within(path, root):
    try:
        p = os.path.normcase(os.path.realpath(path))
        r = os.path.normcase(os.path.realpath(root))
        return os.path.commonpath([p, r]) == r
    except Exception:
        return False


def _record_process_matches(path, root):
    return path == root or _is_within(path, root)


def _config_secret_errors(config):
    errors = []
    env = config.get("env") if isinstance(config, dict) else None
    if isinstance(env, dict):
        for key, value in env.items():
            if not isinstance(value, str) or not value.strip():
                continue
            if SECRET_KEY_RE.search(str(key)) and not SECRET_REF_RE.match(value.strip()):
                errors.append(
                    f"env {key}: секреты нельзя хранить в agents.json открытым текстом; "
                    f"используйте ${{env:{key}}} или ${{keyring:service:account}}"
                )
    return errors


def find_secret(service, account):
    """Best-effort чтение секрета из keychain ОС. Возвращает None, если недоступно."""
    try:
        import keyring  # type: ignore
        value = keyring.get_password(str(service), str(account))
        if value:
            return str(value)
    except Exception:
        pass
    if sys.platform.startswith("linux") and shutil.which("secret-tool"):
        try:
            cp = subprocess.run(
                ["secret-tool", "lookup", "service", str(service), "account", str(account)],
                capture_output=True, text=True, timeout=4, stdin=subprocess.DEVNULL,
            )
            if cp.returncode == 0 and cp.stdout.strip():
                return cp.stdout.strip()
        except Exception:
            pass
    return None


def keychain_available():
    try:
        import keyring  # type: ignore  # noqa: F401
        return True
    except Exception:
        pass
    return bool(sys.platform.startswith("linux") and shutil.which("secret-tool"))


class SecurityPolicy:
    def __init__(self, raw, data_dir=None, root=ROOT):
        raw = raw if isinstance(raw, dict) else {}
        self.root = Path(root)
        self.allowed_commands = {
            _cmd_key(c) for c in (raw.get("allowed_commands") or []) if str(c).strip()
        }
        self.denied_commands = {
            _cmd_key(c) for c in (raw.get("denied_commands") or []) if str(c).strip()
        }
        self.denied_args = [
            str(p).strip().lower() for p in (raw.get("denied_args") or []) if str(p).strip()
        ]
        self.allowed_workdirs = [
            self._resolve_dir_token(x) for x in (raw.get("allowed_workdirs") or [])
            if str(x).strip()
        ]
        self.denied_workdirs = [
            self._resolve_dir_token(x) for x in (raw.get("denied_workdirs") or [])
            if str(x).strip()
        ]
        if data_dir:
            self.denied_workdirs.append(os.path.realpath(str(data_dir)))
        try:
            self.max_sessions = max(1, int(raw.get("max_sessions", 8)))
        except Exception:
            self.max_sessions = 8

    def _resolve_dir_token(self, value):
        text = _expand_token(value, self.root)
        text = os.path.expandvars(os.path.expanduser(text))
        if not os.path.isabs(text):
            # Например, C:/Windows на Linux — не делаем из него путь внутри проекта.
            if re.match(r"^[A-Za-z]:[\\/]", text):
                return text
            text = os.path.join(str(self.root), text)
        return os.path.realpath(text)

    def command_keys(self, command, resolved=None):
        keys = {_cmd_key(command)}
        if resolved:
            keys.add(_cmd_key(resolved))
        return {k for k in keys if k}

    def check_command(self, command, resolved=None):
        keys = self.command_keys(command, resolved)
        denied = keys & self.denied_commands
        if denied:
            raise AgentError(
                f"Команда {sorted(denied)[0]!r} запрещена политикой безопасности", 403
            )
        if self.allowed_commands and not (keys & self.allowed_commands):
            raise AgentError(
                f"Команда {sorted(keys)[0]!r} не входит в allowlist. "
                f"Добавьте её в security.allowed_commands в agents.json", 403
            )

    def check_args(self, argv, exempt_flags=None):
        exempt = {str(f).strip().lower() for f in (exempt_flags or []) if str(f).strip()}
        for arg in list(argv)[1:]:
            low = str(arg).strip().lower()
            if low in exempt:
                continue
            for pattern in self.denied_args:
                if pattern.endswith("*"):
                    if low.startswith(pattern[:-1]):
                        raise AgentError(
                            f"Опасный аргумент {str(arg)!r} запрещён политикой безопасности", 403
                        )
                elif low == pattern or low.startswith(pattern + "="):
                    raise AgentError(
                        f"Опасный аргумент {str(arg)!r} запрещён политикой безопасности", 403
                    )

    def validate_cwd(self, cwd, create=False):
        text = os.path.expandvars(os.path.expanduser(str(cwd or "~").strip() or "~"))
        if not os.path.isabs(text):
            raise AgentError("Рабочая папка должна быть абсолютным путём", 400)
        real = os.path.realpath(text)
        for denied in self.denied_workdirs:
            if not denied:
                continue
            if _record_process_matches(real, denied):
                raise AgentError(f"Рабочая папка запрещена политикой безопасности: {real}", 403)
        if self.allowed_workdirs and not any(
            _record_process_matches(real, allowed) for allowed in self.allowed_workdirs
        ):
            raise AgentError(
                f"Рабочая папка вне разрешённых: {real}. "
                f"Разрешены: {', '.join(self.allowed_workdirs)}", 403
            )
        if os.path.exists(real):
            if not os.path.isdir(real):
                raise AgentError(f"Рабочая папка не является каталогом: {real}", 400)
            return real
        if not create:
            raise AgentError(
                f"Рабочая папка не найдена: {real}. "
                "Если нужна новая папка внутри разрешённой области, включите create_cwd.",
                400,
            )
        try:
            os.makedirs(real, exist_ok=True)
        except OSError as exc:
            raise AgentError(f"Не удалось создать рабочую папку {real}: {exc}", 400) from exc
        if not os.path.isdir(real):
            raise AgentError(f"Рабочая папка не является каталогом: {real}", 400)
        return os.path.realpath(real)


@dataclass
class AgentEvent:
    type: str
    session_id: str
    data: dict = field(default_factory=dict)
    ts: float = field(default_factory=_now)

    def __post_init__(self):
        if self.type not in EVENT_TYPES:
            raise ValueError(f"Неизвестный тип AgentEvent: {self.type}")
        if not isinstance(self.data, dict):
            self.data = {"value": self.data}


class AgentAdapter:
    adapter_type = "generic"

    def __init__(self, config, root=ROOT):
        self.config = dict(config or {})
        self.id = str(self.config.get("id") or "").strip()
        self.name = str(self.config.get("name") or self.id or "Agent")
        self.root = Path(root)
        self.command = str(self.config.get("command") or "").strip()
        self.enabled = bool(self.config.get("enabled", True))
        self.supports_resume = bool(
            self.config.get("supports_resume",
                           bool(self.config.get("resume_args") or self.config.get("continue_args")))
        )
        self.use_pty = bool(self.config.get("use_pty", True))
        self.event_format = str(self.config.get("event_format") or "ndjson").lower()

    # ── install / version ────────────────────────────────────────────
    def config_errors(self):
        errors = []
        if not self.command:
            errors.append("в agents.json не указана command")
        errors.extend(_config_secret_errors(self.config))
        return errors

    def version_argv(self):
        args = self.config.get("version_args")
        if not isinstance(args, list):
            args = ["--version"]
        return [self.expand_tokens(a) for a in args]

    def resolve_command(self):
        return self.expand_tokens(self.command)

    def expand_tokens(self, value, cwd=None):
        text = _expand_token(value, self.root)
        if cwd:
            text = text.replace("{cwd}", str(cwd))
        return os.path.expanduser(text)

    def default_cwd(self):
        raw = self.config.get("cwd") or "~"
        text = self.expand_tokens(raw)
        text = os.path.expandvars(os.path.expanduser(str(text)))
        if not os.path.isabs(text):
            text = os.path.join(str(self.root), text)
        return os.path.realpath(text)

    # ── provider / model ─────────────────────────────────────────────
    def default_provider(self):
        return str(self.config.get("default_provider") or "").strip()

    def default_model(self):
        return str(self.config.get("default_model") or "").strip()

    def validate_provider_selection(self, provider, model):
        return provider, model

    @staticmethod
    def _looks_like_secret(value):
        return any(pattern.search(value) for pattern, _repl in REDACTION_PATTERNS)

    def validate_selection(self, provider, model):
        p = str(provider if provider is not None else "").strip()
        m = str(model if model is not None else "").strip()
        if p and (not PROVIDER_RE.fullmatch(p) or self._looks_like_secret(p)):
            raise AgentError(
                "Некорректный провайдер: допустимы буквы, цифры и . _ : @ + - (до 64 символов); "
                "секреты и токены вводить нельзя",
                400,
            )
        if m and (not MODEL_RE.fullmatch(m) or self._looks_like_secret(m)):
            raise AgentError(
                "Некорректная модель: допустимы буквы, цифры и . _ : / @ # + - [ ] (до 160 символов); "
                "секреты и токены вводить нельзя",
                400,
            )
        return self.validate_provider_selection(p, m)

    def selection_flags(self, provider, model, resume=False):
        """Флаги CLI для выбранных провайдера и модели (переопределяется адаптерами)."""
        flags = []
        provider_flag = self.config.get("provider_flag")
        if provider and isinstance(provider_flag, str) and provider_flag.strip():
            flags += [provider_flag.strip(), provider]
        model_flag = self.config.get("model_flag")
        if model and isinstance(model_flag, str) and model_flag.strip():
            flags += [model_flag.strip(), model]
        return flags

    def apply_provider_env(self, env, provider):
        """Применяет env-переключатели провайдера. Возвращает список изменённых ключей."""
        return []

    def _static_provider_options(self):
        raw = self.config.get("provider_options")
        options = []
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, dict):
                    opt_id = str(item.get("id") or "").strip()
                    label = str(item.get("label") or opt_id).strip()
                    raw_models = item.get("models") if isinstance(item.get("models"), list) else []
                elif isinstance(item, str):
                    opt_id = item.strip()
                    label = opt_id
                    raw_models = []
                else:
                    continue
                if not opt_id or not PROVIDER_RE.fullmatch(opt_id):
                    continue
                models = []
                for value in raw_models:
                    text = str(value or "").strip()
                    if text and MODEL_RE.fullmatch(text) and text not in models:
                        models.append(text)
                options.append({"id": opt_id, "label": label[:120] or opt_id, "models": models})
        return options

    @staticmethod
    def _copy_provider_options(options):
        return [{"id": o["id"], "label": o["label"], "models": list(o["models"])}
                for o in options or [] if isinstance(o, dict) and o.get("id")]

    def _merge_provider_options(self, *groups):
        labels_cfg = self.config.get("provider_labels")
        labels_cfg = labels_cfg if isinstance(labels_cfg, dict) else {}
        merged = {}
        order = []
        for group in groups:
            for opt in group or []:
                if not isinstance(opt, dict):
                    continue
                pid = str(opt.get("id") or "").strip()
                if not pid or not PROVIDER_RE.fullmatch(pid):
                    continue
                if pid not in merged:
                    label = labels_cfg.get(pid) or opt.get("label") or pid
                    merged[pid] = {"id": pid, "label": str(label)[:120], "models": []}
                    order.append(pid)
                for model in opt.get("models") or []:
                    text = str(model or "").strip()
                    if (text and MODEL_RE.fullmatch(text)
                            and text not in merged[pid]["models"]):
                        merged[pid]["models"].append(text)
        return [merged[pid] for pid in order]

    def _parse_models_output(self, output):
        providers = {}
        order = []
        for raw_line in str(output or "").splitlines():
            line = strip_ansi(raw_line).strip()
            if not line or "/" not in line:
                continue
            line = redact_text(line)
            if "[REDACTED]" in line:
                continue
            pid, _, model = line.partition("/")
            pid, model = pid.strip(), model.strip()
            if not pid or not model:
                continue
            if not PROVIDER_RE.fullmatch(pid) or not MODEL_RE.fullmatch(model):
                continue
            if pid not in providers:
                providers[pid] = []
                order.append(pid)
            if model not in providers[pid]:
                providers[pid].append(model)
        return [{"id": pid, "label": pid, "models": providers[pid]} for pid in order]

    def _discover_provider_options(self):
        args = self.config.get("list_models_args")
        if not isinstance(args, list) or not args:
            return []
        now = _now()
        try:
            ttl = max(5.0, float(self.config.get("models_cache_ttl") or 60))
        except Exception:
            ttl = 60.0
        cached = getattr(self, "_provider_options_cache", None)
        if cached and now - cached[0] < ttl:
            return self._copy_provider_options(cached[1])
        options = []
        try:
            command = self.resolve_command()
            exe = command
            if not (os.path.isabs(exe) or os.sep in exe or (os.altsep and os.altsep in exe)):
                exe = shutil.which(command) or command
            env, _secrets, _keys = self.build_env()
            cwd = self.default_cwd()
            if not os.path.isdir(cwd):
                cwd = str(self.root) if os.path.isdir(str(self.root)) else None
            try:
                timeout = max(1.0, min(30.0, float(self.config.get("list_models_timeout") or 15)))
            except Exception:
                timeout = 15.0
            cp = subprocess.run(
                [exe] + [self.expand_tokens(str(a), cwd) for a in args],
                cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                text=True, timeout=timeout,
            )
            if cp.returncode == 0:
                options = self._parse_models_output(cp.stdout or "")
        except Exception:
            options = []
        merged = self._merge_provider_options(options)
        if merged:
            self._provider_options_cache = (now, self._copy_provider_options(merged))
        else:
            # Неудачный/пустой ответ кэшируем ненадолго, чтобы повторный
            # запрос мог подхватить список после прогрева CLI.
            retry_in = min(10.0, max(1.0, ttl / 2.0))
            self._provider_options_cache = (now - ttl + retry_in, [])
        return self._copy_provider_options(self._provider_options_cache[1])

    def invalidate_provider_options_cache(self):
        self._provider_options_cache = None

    def provider_options(self, include_dynamic=False):
        static = self._static_provider_options()
        if include_dynamic and self.config.get("list_models_args"):
            dynamic = self._discover_provider_options()
            return self._merge_provider_options(static, dynamic)
        return self._merge_provider_options(static)

    def resolve_executable(self, policy):
        if not self.enabled:
            raise AgentError("Агент выключен в agents.json", 403)
        errors = self.config_errors()
        if errors:
            raise AgentError("; ".join(errors), 403)
        command = self.resolve_command()
        candidate = command
        if not (os.path.isabs(candidate) or os.sep in candidate or
                (os.altsep and os.altsep in candidate)):
            candidate = shutil.which(command) or command
        if not candidate or not os.path.exists(candidate):
            hint = self.config.get("install_hint") or ""
            raise AgentError(
                f"CLI {command!r} не найден в PATH. {hint}".strip(), 400
            )
        if not os.access(candidate, os.X_OK) and os.name != "nt":
            hint = self.config.get("install_hint") or ""
            raise AgentError(f"Файл {candidate!r} не исполняемый. {hint}".strip(), 400)
        policy.check_command(command, candidate)
        return candidate

    def detect(self, policy):
        result = {
            "id": self.id,
            "name": self.name,
            "adapter": self.adapter_type,
            "description": self.config.get("description") or "",
            "icon": self.config.get("icon") or "i-agents",
            "color": self.config.get("color") or "#9aa4b2",
            "enabled": self.enabled,
            "installed": False,
            "blocked": False,
            "version": "",
            "path": "",
            "error": "",
            "command": self.command,
            "command_preview": "",
            "default_cwd": self.default_cwd(),
            "install_hint": self.config.get("install_hint") or "",
            "install_command": self.config.get("install_command") or "",
            "install_url": self.config.get("install_url") or "",
            "supports_resume": self.supports_resume,
            "use_pty": self.use_pty,
            "event_format": self.event_format,
            "env_keys": sorted((self.config.get("env") or {}).keys())
            if isinstance(self.config.get("env"), dict) else [],
            "default_provider": self.default_provider(),
            "default_model": self.default_model(),
            "provider": self.default_provider(),
            "model": self.default_model(),
            "provider_options": self.provider_options(include_dynamic=False),
            "provider_hint": self.config.get("provider_hint") or "",
            "detected_at": _now(),
        }
        try:
            result["command_preview"] = self.preview_command()
        except Exception as exc:
            result["command_preview"] = f"(недоступно: {exc})"
        if not self.enabled:
            result["error"] = "Агент выключен в agents.json"
            return result
        errors = self.config_errors()
        if errors:
            result["blocked"] = True
            result["error"] = "; ".join(errors)
            return result
        try:
            resolved = self.resolve_executable(policy)
        except AgentError as exc:
            result["blocked"] = exc.status == 403
            result["error"] = exc.message
            return result
        result["installed"] = True
        result["path"] = resolved
        try:
            env, _secrets, _keys = self.build_env()
        except AgentError as exc:
            result["blocked"] = exc.status == 403
            result["error"] = exc.message
            return result
        try:
            cp = subprocess.run(
                [resolved] + self.version_argv(),
                cwd=self.default_cwd() if os.path.isdir(self.default_cwd()) else os.path.expanduser("~"),
                env=env, stdin=subprocess.DEVNULL, capture_output=True,
                text=True, timeout=6,
            )
            raw = (cp.stdout or "") + ("\n" + cp.stderr if cp.stderr else "")
            lines = [line.strip() for line in raw.splitlines() if line.strip()]
            version = lines[0] if lines else ""
            if len(version) > 160:
                version = version[:160]
            result["version"] = redact_text(version)
        except subprocess.TimeoutExpired:
            result["version"] = "версия не ответила вовремя"
        except Exception as exc:
            result["version"] = f"версия неизвестна ({type(exc).__name__})"
        return result

    # ── command / env ────────────────────────────────────────────────
    def _render_args(self, template, prompt, cwd, resume_id=None):
        out = []
        for raw in template or []:
            text = str(raw)
            if "{resume_id}" in text:
                if not resume_id:
                    continue
                text = text.replace("{resume_id}", str(resume_id))
            if "{prompt}" in text:
                if prompt is None:
                    continue
                text = text.replace("{prompt}", str(prompt))
            if "{cwd}" in text:
                text = text.replace("{cwd}", str(cwd))
            out.append(self.expand_tokens(text, cwd))
        return out

    def permission_mode_flags(self, mode, resume=False):
        """Флаги CLI для режима разрешений (только при явном выборе режима)."""
        m = perm_mod.normalize_mode(mode, None)
        if not m or m == "ask":
            return []
        mapping = self.config.get("permission_mode_args")
        if isinstance(mapping, dict):
            raw = mapping.get(m)
            if isinstance(raw, list):
                return [self.expand_tokens(str(a)) for a in raw if str(a).strip()]
        return []

    def apply_permission_mode(self, argv, mode, resume=False):
        flags = self.permission_mode_flags(mode, resume=resume)
        out = list(argv)
        if flags:
            out.extend(flags)
        return out

    def build_command(self, prompt, cwd, resume_id=None, continue_last=False,
                      provider=None, model=None, permission_mode=None):
        selected_provider = self.default_provider() if provider is None else provider
        selected_model = self.default_model() if model is None else model
        selected_provider, selected_model = self.validate_selection(
            selected_provider, selected_model)
        template = self.config.get("args")
        template = list(template) if isinstance(template, list) else []
        prompt_template = self.config.get("prompt_args")
        prompt_template = list(prompt_template) if isinstance(prompt_template, list) else ["{prompt}"]
        use_resume_template = False
        if resume_id or continue_last:
            if resume_id and isinstance(self.config.get("resume_args"), list):
                template = list(self.config["resume_args"])
                use_resume_template = True
            elif isinstance(self.config.get("continue_args"), list):
                template = list(self.config["continue_args"])
                use_resume_template = True
            elif isinstance(self.config.get("resume_args"), list):
                template = list(self.config["resume_args"])
                use_resume_template = True
            else:
                raise AgentError(f"{self.name}: адаптер не поддерживает продолжение сессии", 400)
        selection = list(self.selection_flags(
            selected_provider, selected_model, resume=use_resume_template))
        template_resume = resume_id if use_resume_template else None
        prompt_idx = next(
            (i for i, raw in enumerate(template) if "{prompt}" in str(raw)), None)
        has_prompt = prompt_idx is not None
        if has_prompt:
            rendered = self._render_args(template[:prompt_idx], prompt, cwd, template_resume)
            rendered.extend(selection)
            rendered.extend(self._render_args(template[prompt_idx:], prompt, cwd, template_resume))
        else:
            rendered = self._render_args(template, prompt, cwd, template_resume)
            rendered.extend(selection)
        if use_resume_template:
            if not has_prompt:
                rendered.extend(self._render_args(prompt_template, prompt, cwd, None))
        else:
            rendered.extend(self._render_args(prompt_template, prompt, cwd, None))
        command = self.resolve_command()
        argv = [command] + rendered
        if permission_mode:
            if not perm_mod.normalize_mode(permission_mode, None):
                raise AgentError("Неизвестный режим разрешений", 400)
            argv = self.apply_permission_mode(argv, permission_mode, resume=use_resume_template)
        return argv

    def preview_command(self, prompt="…", cwd=None, provider=None, model=None,
                        permission_mode=None):
        cwd = cwd or self.default_cwd()
        argv = self.build_command(prompt, cwd, provider=provider, model=model,
                                  permission_mode=permission_mode)
        return redact_text(self.display_command(argv))

    @staticmethod
    def display_command(argv):
        if os.name == "nt":
            return subprocess.list2cmdline(list(argv))
        return shlex.join([str(a) for a in argv])

    def build_env(self, provider=None):
        base_errors = _config_secret_errors(self.config)
        if base_errors:
            raise AgentError("; ".join(base_errors), 403)
        env = os.environ.copy()
        env.setdefault("TERM", "xterm-256color")
        env.setdefault("PYTHONUNBUFFERED", "1")
        secrets = set()
        for key, value in os.environ.items():
            if SECRET_KEY_RE.search(key) and value and len(value) >= 6:
                secrets.add(value)
        env_spec = self.config.get("env")
        if isinstance(env_spec, dict):
            for key, raw in env_spec.items():
                key = str(key)
                if not isinstance(raw, str) or not raw.strip():
                    continue
                ref = SECRET_REF_RE.match(raw.strip())
                if ref:
                    kind, target = ref.group(1), ref.group(2)
                    if kind == "env":
                        val = os.environ.get(target)
                    else:
                        service, _, account = target.partition(":")
                        val = find_secret(service, account) if account else None
                    if val is None:
                        continue
                    env[key] = val
                    if len(val) >= 6:
                        secrets.add(val)
                else:
                    if SECRET_KEY_RE.search(key):
                        raise AgentError(
                            f"env {key}: секреты нельзя хранить в agents.json открытым текстом", 403
                        )
                    env[key] = raw
                    if len(raw) >= 6:
                        secrets.add(raw)
        provider_keys = self.apply_provider_env(env, provider) or []
        env_keys = set(provider_keys)
        if isinstance(env_spec, dict):
            env_keys.update(str(k) for k in env_spec.keys())
        return env, secrets, sorted(env_keys)

    def format_permission_response(self, decision, request_id, context=None):
        allow = decision in ("allow", "allowed", "yes", "approve", "y")
        if allow:
            return str(self.config.get("permission_allow") or "y\n")
        return str(self.config.get("permission_deny") or "n\n")

    # ── output parsing ───────────────────────────────────────────────
    def parse_output_line(self, line, session_id, context, stream="pty"):
        raw = strip_ansi(line).rstrip("\r\n")
        if not raw.strip():
            return []
        parsed = None
        if self.event_format in ("ndjson", "json", "auto"):
            stripped = raw.strip()
            if stripped.startswith("{") or stripped.startswith("["):
                try:
                    parsed = json.loads(stripped)
                except Exception:
                    parsed = None
        if parsed is not None:
            events = self.normalize_json(parsed, session_id, context)
            if events is not None:
                return events
        return self.normalize_raw(raw, session_id, context, stream=stream)

    def normalize_json(self, obj, session_id, context):
        if isinstance(obj, list):
            events = []
            for item in obj:
                events.extend(self._normalize_dict(item, session_id, context)
                              if isinstance(item, dict)
                              else self._raw_output(str(item), session_id, context))
            return events
        if isinstance(obj, dict):
            return self._normalize_dict(obj, session_id, context)
        return self._raw_output(str(obj), session_id, context)

    def _capture_session_id(self, obj, context):
        if not isinstance(obj, dict):
            return
        for key in ("session_id", "sessionId", "sessionID", "thread_id", "threadId",
                    "conversation_id", "conversationId"):
            value = obj.get(key)
            if isinstance(value, str) and value.strip() and len(value.strip()) < 240:
                context["provider_session_id"] = value.strip()
                return

    @staticmethod
    def _extract_text(value):
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            parts = []
            for item in value:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict):
                    if isinstance(item.get("text"), str):
                        parts.append(item["text"])
                    elif item.get("type") == "text" and isinstance(item.get("content"), str):
                        parts.append(item["content"])
            return "\n".join(p for p in parts if p)
        if isinstance(value, dict):
            for key in ("text", "message", "content", "result", "error"):
                if key in value:
                    text = AgentAdapter._extract_text(value[key])
                    if text:
                        return text
            try:
                return json.dumps(value, ensure_ascii=False)
            except Exception:
                return str(value)
        return "" if value is None else str(value)

    @staticmethod
    def _ev(event_type, session_id, **data):
        return AgentEvent(event_type, session_id, data)

    def _output(self, text, session_id, context, kind="stdout", stream="pty"):
        if text is None:
            return []
        return [self._ev("output", session_id, text=str(text), stream=stream, kind=kind)]

    def _raw_output(self, text, session_id, context):
        clean = strip_ansi(str(text or "")).rstrip("\r\n")
        if not clean.strip():
            return []
        return [self._ev("output", session_id, text=clean, stream="pipe", kind="raw")]

    def _tool_call(self, session_id, tool_id=None, name="tool", input_data=None,
                   status="running", output=None, exit_code=None, **extra):
        data = {
            "id": str(tool_id or f"tool-{uuid.uuid4().hex[:10]}"),
            "name": str(name or "tool"),
            "input": input_data if input_data is not None else {},
            "status": str(status or "running"),
        }
        if output is not None:
            data["output"] = output if isinstance(output, str) else self._extract_text(output)
        if exit_code is not None:
            data["exit_code"] = exit_code
        for key, value in extra.items():
            if value is not None:
                data[key] = value
        return self._ev("tool_call", session_id, **data)

    def _file_change(self, session_id, changes=None, status="completed", **extra):
        normalized = []
        if isinstance(changes, dict):
            changes = [changes]
        for item in changes or []:
            if isinstance(item, str):
                normalized.append({"path": item, "kind": "update"})
            elif isinstance(item, dict):
                path = item.get("path") or item.get("file") or item.get("target") or ""
                if path:
                    normalized.append({
                        "path": str(path),
                        "kind": str(item.get("kind") or item.get("type") or "update"),
                    })
        data = {"changes": normalized, "status": str(status or "completed")}
        for key, value in extra.items():
            if value is not None:
                data[key] = value
        return self._ev("file_change", session_id, **data)

    def _permission(self, session_id, request_id=None, tool="cli", description="",
                    input_data=None):
        data = {
            "request_id": str(request_id or f"perm-{uuid.uuid4().hex[:10]}"),
            "tool": str(tool or "cli"),
            "description": str(description or "CLI запрашивает разрешение"),
            "input": input_data if input_data is not None else {},
        }
        return self._ev("permission_request", session_id, **data)

    def _content_blocks(self, blocks, session_id, context):
        events = []
        if not isinstance(blocks, list):
            return events
        for block in blocks:
            if isinstance(block, str):
                events.extend(self._output(block, session_id, context))
                continue
            if not isinstance(block, dict):
                continue
            btype = str(block.get("type") or "").lower()
            if btype in ("text", "output_text"):
                text = block.get("text") or block.get("content") or ""
                if text:
                    events.extend(self._output(text, session_id, context,
                                               kind="output" if btype != "text" else "stdout"))
            elif btype in ("thinking", "reasoning"):
                text = block.get("thinking") or block.get("text") or block.get("summary") or ""
                if text:
                    events.extend(self._output(text, session_id, context,
                                               kind="reasoning"))
            elif btype in ("tool_use", "tool_call", "tool"):
                name = str(block.get("name") or block.get("tool") or "tool")
                tool_id = block.get("id") or block.get("call_id") or block.get("callID")
                context.setdefault("tool_names", {})[str(tool_id or "")] = name
                events.append(self._tool_call(
                    session_id, tool_id=tool_id, name=name,
                    input_data=block.get("input") or block.get("arguments") or {},
                    status="running",
                ))
            elif btype == "tool_result":
                tool_id = block.get("tool_use_id") or block.get("tool_use_id") or block.get("id")
                name = context.get("tool_names", {}).get(str(tool_id or ""), "tool")
                is_error = bool(block.get("is_error"))
                content = block.get("content")
                events.append(self._tool_call(
                    session_id, tool_id=tool_id, name=name, input_data={},
                    status="failed" if is_error else "completed",
                    output=self._extract_text(content),
                ))
        return events

    def _normalize_dict(self, obj, session_id, context):
        self._capture_session_id(obj, context)
        typ = str(obj.get("type") or obj.get("event") or "").strip().lower()
        subtype = str(obj.get("subtype") or obj.get("sub_type") or "").lower()
        blob = f"{typ} {subtype}"

        if typ in ("error", "fatal") or subtype == "error":
            message = self._extract_text(
                obj.get("message") or obj.get("error") or obj.get("text") or obj
            )
            return [self._ev("error", session_id, message=message or "Ошибка CLI",
                             code=obj.get("code"))]

        if typ == "session":
            return []

        if any(word in blob for word in ("permission", "approval", "can_use_tool")):
            request = obj.get("request") if isinstance(obj.get("request"), dict) else {}
            request_id = (obj.get("request_id") or obj.get("requestId") or obj.get("id")
                          or request.get("request_id") or request.get("id"))
            tool = (obj.get("tool") or obj.get("tool_name") or obj.get("name")
                    or request.get("tool_name") or request.get("tool") or "cli")
            description = (obj.get("description") or obj.get("prompt") or obj.get("message")
                           or f"CLI запрашивает разрешение: {tool}")
            input_data = (obj.get("input") or obj.get("arguments")
                          or request.get("input") or request.get("arguments") or {})
            return [self._permission(session_id, request_id=request_id, tool=tool,
                                     description=description, input_data=input_data)]

        if typ in ("output", "stdout", "stderr"):
            text = obj.get("text")
            if text is None:
                text = obj.get("content") if isinstance(obj.get("content"), str) else ""
            if text == "" and not obj.get("text"):
                return []
            kind = obj.get("kind") or ("stderr" if typ == "stderr" else "stdout")
            return self._output(text, session_id, context, kind=str(kind),
                                stream=str(obj.get("stream") or "pty"))

        if typ in ("tool_call", "tool_use", "function_call"):
            name = (obj.get("name") or obj.get("tool") or obj.get("tool_name")
                    or obj.get("function", {}).get("name") if isinstance(obj.get("function"), dict)
                    else obj.get("name") or obj.get("tool") or obj.get("tool_name") or "tool")
            tool_id = obj.get("id") or obj.get("call_id") or obj.get("callID")
            context.setdefault("tool_names", {})[str(tool_id or "")] = str(name)
            status = obj.get("status") or "running"
            return [self._tool_call(
                session_id, tool_id=tool_id, name=name,
                input_data=obj.get("input") or obj.get("arguments") or {},
                status=status, output=obj.get("output"),
                exit_code=obj.get("exit_code"),
            )]

        if typ in ("file_change", "file_edit", "file_changes", "patch", "apply_patch"):
            changes = obj.get("changes") or obj.get("files") or obj.get("paths")
            if not changes and obj.get("path"):
                changes = [{"path": obj.get("path"), "kind": obj.get("kind") or "update"}]
            return [self._file_change(session_id, changes=changes,
                                      status=obj.get("status") or "completed",
                                      diff=obj.get("diff"))]

        if typ in ("text", "message", "assistant_text", "delta", "response"):
            text = obj.get("text") or obj.get("content") or obj.get("delta") or obj.get("message")
            if isinstance(text, list):
                return self._content_blocks(text, session_id, context)
            if text:
                return self._output(text, session_id, context, kind="stdout")
            return []

        if typ in ("result", "done", "finished", "complete"):
            text = obj.get("result") if isinstance(obj.get("result"), str) else obj.get("text")
            if text:
                return self._output(text, session_id, context, kind="result")
            return []

        if isinstance(obj.get("content"), list):
            events = self._content_blocks(obj["content"], session_id, context)
            if events:
                return events
        message = obj.get("message")
        if isinstance(message, dict) and isinstance(message.get("content"), list):
            events = self._content_blocks(message["content"], session_id, context)
            if events:
                return events

        # Неизвестный JSON не теряем: отдаём компактной строкой в output.
        try:
            compact = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        except Exception:
            compact = str(obj)
        return self._raw_output(compact, session_id, context)

    def normalize_raw(self, raw, session_id, context, stream="pty"):
        clean = strip_ansi(raw).rstrip("\r\n")
        events = []
        if PERMISSION_RAW_RE.search(clean) and not context.get("raw_permission_active"):
            context["raw_permission_active"] = True
            events.append(self._permission(
                session_id, request_id=f"raw-{uuid.uuid4().hex[:10]}",
                tool="cli", description=clean.strip(), input_data={"prompt": clean.strip()},
            ))
        match = FILE_RAW_RE.match(clean)
        if match:
            events.append(self._file_change(
                session_id, changes=[{"path": match.group(1), "kind": "update"}],
                status="completed",
            ))
        events.append(self._ev(
            "output", session_id, text=clean,
            stream="stderr" if stream == "stderr" else stream, kind="raw",
        ))
        return events


class CodexAdapter(AgentAdapter):
    adapter_type = "codex"

    def validate_provider_selection(self, provider, model):
        p = provider.strip()
        if p and p.lower() in ("ollama", "lmstudio"):
            p = p.lower()
        return p, model

    def selection_flags(self, provider, model, resume=False):
        p = str(provider or "").strip()
        flags = []
        if p and p.lower() != "openai":
            low = p.lower()
            if low in ("ollama", "lmstudio"):
                if resume:
                    flags += ["-c", f"model_provider={low}"]
                else:
                    flags += ["--oss", "--local-provider", low]
            else:
                # Провайдер из ~/.codex/config.toml (model_provider = "<id>").
                flags += ["-c", f"model_provider={p}"]
        if model:
            flags += ["--model", model]
        return flags

    def permission_mode_flags(self, mode, resume=False):
        m = perm_mod.normalize_mode(mode, None)
        if m == "allow_all":
            return ["--dangerously-bypass-approvals-and-sandbox"]
        return super().permission_mode_flags(mode, resume=resume)

    def apply_permission_mode(self, argv, mode, resume=False):
        m = perm_mod.normalize_mode(mode, None)
        if m != "allow_all":
            return super().apply_permission_mode(argv, mode, resume=resume)
        out = [argv[0]]
        skip_next = False
        for arg in list(argv[1:]):
            if skip_next:
                skip_next = False
                continue
            low = str(arg).strip().lower()
            if low in ("--sandbox", "-s"):
                skip_next = True
                continue
            if low.startswith("--sandbox="):
                continue
            out.append(arg)
        out.append("--dangerously-bypass-approvals-and-sandbox")
        return out

    def _normalize_dict(self, obj, session_id, context):
        self._capture_session_id(obj, context)
        typ = str(obj.get("type") or obj.get("event") or "").strip().lower()
        if typ == "thread.started":
            context["provider_session_id"] = obj.get("thread_id") or context.get("provider_session_id")
            return []
        if typ.startswith("item."):
            item = obj.get("item") if isinstance(obj.get("item"), dict) else {}
            itype = str(item.get("type") or "").lower()
            completed = typ == "item.completed"
            if itype == "agent_message":
                text = item.get("text") or self._extract_text(item.get("content"))
                if text:
                    seen = context.setdefault("codex_messages", set())
                    key = f"{item.get('id') or ''}:{text}"
                    if key not in seen:
                        seen.add(key)
                        return self._output(text, session_id, context, kind="stdout")
                return []
            if itype == "reasoning":
                text = item.get("text") or self._extract_text(item.get("summary") or item.get("content"))
                if text:
                    return self._output(text, session_id, context, kind="reasoning")
                return []
            if itype in ("command_execution", "local_shell_call"):
                command = item.get("command") or item.get("command_line") or item.get("cmd") or ""
                exit_code = item.get("exit_code")
                status = ("completed" if completed else "running")
                if exit_code not in (None, 0):
                    status = "failed"
                return [self._tool_call(
                    session_id, tool_id=item.get("id"), name="shell",
                    input_data={"command": command}, status=status,
                    output=item.get("aggregated_output") if completed else None,
                    exit_code=exit_code,
                )]
            if itype in ("file_change", "patch"):
                return [self._file_change(
                    session_id, changes=item.get("changes") or item.get("paths"),
                    status="completed" if completed else "running",
                    diff=item.get("diff"),
                )]
            if itype in ("mcp_tool_call", "web_search", "plan_update", "todo_list"):
                name = str(item.get("tool") or item.get("name") or itype)
                return [self._tool_call(
                    session_id, tool_id=item.get("id"), name=name,
                    input_data=item.get("arguments") or item.get("query") or item.get("input") or {},
                    status="completed" if completed else "running",
                    output=item.get("result") if completed else None,
                )]
            if itype == "error":
                return [self._ev("error", session_id,
                                 message=self._extract_text(item.get("message") or item))]
            # Неизвестный item сохраняем как output, чтобы не терять данные.
            return self._output(json.dumps(item, ensure_ascii=False), session_id, context,
                                kind="json")
        if typ == "turn.completed":
            context["usage"] = obj.get("usage") or context.get("usage")
            return []
        if typ in ("turn.failed", "error"):
            return [self._ev("error", session_id,
                             message=self._extract_text(obj.get("error") or obj.get("message")
                                                        or obj))]
        return super()._normalize_dict(obj, session_id, context)


class ClaudeCodeAdapter(AgentAdapter):
    adapter_type = "claude"
    PROVIDER_ENV = {
        "bedrock": "CLAUDE_CODE_USE_BEDROCK",
        "vertex": "CLAUDE_CODE_USE_VERTEX",
        "foundry": "CLAUDE_CODE_USE_FOUNDRY",
    }

    def validate_provider_selection(self, provider, model):
        p = provider.strip().lower()
        if p and p != "anthropic" and p not in self.PROVIDER_ENV:
            raise AgentError(
                "Claude Code: неизвестный провайдер. Доступны: anthropic, bedrock, vertex, foundry.",
                400,
            )
        return p, model

    def apply_provider_env(self, env, provider):
        p = str(provider or "").strip().lower()
        if p in ("", "anthropic"):
            changed = []
            if p == "anthropic":
                for key in self.PROVIDER_ENV.values():
                    if key in env:
                        env.pop(key, None)
                        changed.append(key)
            return changed
        key = self.PROVIDER_ENV.get(p)
        if not key:
            raise AgentError(
                "Claude Code: неизвестный провайдер. Доступны: anthropic, bedrock, vertex, foundry.",
                400,
            )
        env[key] = "1"
        return [key]

    def selection_flags(self, provider, model, resume=False):
        return ["--model", model] if model else []

    def permission_mode_flags(self, mode, resume=False):
        m = perm_mod.normalize_mode(mode, None)
        if m == "allow_all":
            return ["--dangerously-skip-permissions"]
        return super().permission_mode_flags(mode, resume=resume)

    def apply_permission_mode(self, argv, mode, resume=False):
        m = perm_mod.normalize_mode(mode, None)
        if m == "allow_all":
            out = []
            skip_next = False
            for arg in list(argv):
                if skip_next:
                    skip_next = False
                    continue
                low = str(arg).strip().lower()
                if low == "--permission-mode":
                    skip_next = True
                    continue
                if low.startswith("--permission-mode="):
                    continue
                out.append(arg)
            out.append("--dangerously-skip-permissions")
            return out
        return super().apply_permission_mode(argv, mode, resume=resume)

    def _normalize_dict(self, obj, session_id, context):
        self._capture_session_id(obj, context)
        typ = str(obj.get("type") or "").strip().lower()
        subtype = str(obj.get("subtype") or "").strip().lower()
        if typ == "system":
            if subtype == "init":
                context["claude_model"] = obj.get("model")
                return []
            if "permission" in subtype or "approval" in subtype:
                return super()._normalize_dict(obj, session_id, context)
            return []
        if typ == "assistant":
            message = obj.get("message") if isinstance(obj.get("message"), dict) else {}
            if message.get("error"):
                context["claude_error"] = str(message.get("error"))
            if obj.get("error"):
                context["claude_error"] = str(obj.get("error"))
            blocks = message.get("content")
            if isinstance(blocks, list):
                events = self._content_blocks(blocks, session_id, context)
                if any(ev.type == "output" and ev.data.get("text") for ev in events):
                    context["claude_saw_text"] = True
                return events
            text = message.get("content") or obj.get("text")
            if text:
                context["claude_saw_text"] = True
                return self._output(text, session_id, context)
            return []
        if typ == "user":
            message = obj.get("message") if isinstance(obj.get("message"), dict) else {}
            blocks = message.get("content")
            if isinstance(blocks, list):
                events = self._content_blocks(blocks, session_id, context)
                # В user-сообщении нас интересуют только tool_result, а не эхо промпта.
                return [ev for ev in events if ev.type in ("tool_call", "file_change")]
            return []
        if typ == "result":
            if obj.get("session_id"):
                context["provider_session_id"] = str(obj.get("session_id"))
            context["claude_result"] = obj
            if obj.get("is_error") or str(subtype) in ("error", "failed"):
                message = self._extract_text(
                    obj.get("result") or obj.get("error") or obj.get("message") or obj)
                payload = {"message": message or "Ошибка Claude Code"}
                error_code = (obj.get("api_error") or context.get("claude_error")
                              or obj.get("terminal_reason"))
                if error_code:
                    payload["code"] = str(error_code)
                if obj.get("api_error"):
                    payload["api_error"] = str(obj.get("api_error"))
                if obj.get("terminal_reason"):
                    payload["terminal_reason"] = str(obj.get("terminal_reason"))
                return [self._ev("error", session_id, **payload)]
            if not context.get("claude_saw_text"):
                text = obj.get("result")
                if isinstance(text, str) and text.strip():
                    context["claude_saw_text"] = True
                    return self._output(text, session_id, context, kind="result")
            return []
        if typ == "control_request":
            request = obj.get("request") if isinstance(obj.get("request"), dict) else {}
            req_sub = str(request.get("subtype") or "").lower()
            if "permission" in req_sub or "approval" in req_sub or req_sub == "can_use_tool":
                return [self._permission(
                    session_id,
                    request_id=obj.get("request_id") or request.get("tool_use_id"),
                    tool=request.get("tool_name") or request.get("tool") or "cli",
                    description=request.get("description") or "Claude Code запрашивает разрешение",
                    input_data=request.get("input") or {},
                )]
            return []
        if typ == "stream_event":
            # Потоковые дельты не дублируем, если CLI уже присылает полные сообщения.
            return []
        if typ == "system" or typ in ("control_response",):
            return []
        return super()._normalize_dict(obj, session_id, context)


class OpenCodeAdapter(AgentAdapter):
    adapter_type = "opencode"

    def validate_provider_selection(self, provider, model):
        p = provider.strip()
        m = model.strip()
        if p and not m:
            raise AgentError(
                f"OpenCode: укажите модель для провайдера «{p}» или очистите провайдера, "
                "чтобы использовать модель OpenCode по умолчанию.",
                400,
            )
        if not p and m and "/" not in m:
            raise AgentError(
                "OpenCode: укажите провайдера отдельно или модель в формате provider/model.",
                400,
            )
        return p, m

    def selection_flags(self, provider, model, resume=False):
        if not model:
            return []
        p = str(provider or "").strip()
        if p:
            full = model if model.startswith(p + "/") else f"{p}/{model}"
        else:
            full = model
        return ["--model", full]

    def permission_mode_flags(self, mode, resume=False):
        m = perm_mod.normalize_mode(mode, None)
        if m == "allow_all":
            return ["--auto"]
        return super().permission_mode_flags(mode, resume=resume)

    @staticmethod
    def _status(value):
        low = str(value or "").strip().lower()
        if low in ("completed", "complete", "done", "success", "succeeded"):
            return "completed"
        if low in ("error", "failed", "failure"):
            return "failed"
        if low in ("cancelled", "canceled", "aborted"):
            return "cancelled"
        return "running"

    def _normalize_dict(self, obj, session_id, context):
        self._capture_session_id(obj, context)
        typ = str(obj.get("type") or obj.get("event") or "").strip().lower()
        part = obj.get("part") if isinstance(obj.get("part"), dict) else {}
        ptype = str(part.get("type") or "").strip().lower()
        if typ == "error" or ptype == "error":
            err = obj.get("error") or part.get("error") or obj.get("message") or part.get("text")
            payload = {}
            if isinstance(err, dict):
                data_obj = err.get("data") if isinstance(err.get("data"), dict) else {}
                message = err.get("message") or data_obj.get("message")
                if not message:
                    message = self._extract_text(err)
                for key in ("type", "name", "code"):
                    value = err.get(key) or data_obj.get(key)
                    if isinstance(value, (str, int)) and str(value).strip():
                        payload["provider_error"] = str(value)
                        break
                status = err.get("status")
                if status is None:
                    status = data_obj.get("status") or data_obj.get("statusCode")
                if isinstance(status, (str, int)) and str(status).strip():
                    payload["status"] = status
            else:
                message = self._extract_text(err)
            payload["message"] = message or "Ошибка OpenCode"
            return [self._ev("error", session_id, **payload)]
        if ptype == "permission" or "permission" in typ or "approval" in typ:
            request_id = (obj.get("request_id") or part.get("id") or part.get("callID")
                          or part.get("callId") or obj.get("id"))
            tool = part.get("tool") or part.get("name") or obj.get("tool") or "cli"
            description = (part.get("description") or obj.get("description")
                           or obj.get("message") or f"OpenCode запрашивает разрешение: {tool}")
            input_data = part.get("input") or obj.get("input") or {}
            return [self._permission(session_id, request_id=request_id, tool=tool,
                                     description=description, input_data=input_data)]
        if ptype in ("text", "output") or typ in ("text", "assistant_text", "delta"):
            if part:
                text = part.get("text") or part.get("content") or ""
            else:
                text = obj.get("text") or obj.get("content") or obj.get("delta") or ""
                if isinstance(text, list):
                    return self._content_blocks(text, session_id, context)
            if text:
                return self._output(text, session_id, context, kind="stdout")
            return []
        if ptype == "reasoning" or typ == "reasoning":
            text = part.get("text") or obj.get("text") or ""
            if text:
                return self._output(text, session_id, context, kind="reasoning")
            return []
        if ptype in ("tool", "tool_call", "tool_use") or typ in ("tool", "tool_call", "tool_use"):
            state = part.get("state") if isinstance(part.get("state"), dict) else {}
            tool = (part.get("tool") or part.get("name") or obj.get("name")
                    or obj.get("tool") or "tool")
            tool_id = (part.get("callID") or part.get("callId") or part.get("id")
                       or obj.get("call_id") or obj.get("id"))
            input_data = (state.get("input") or part.get("input") or obj.get("input")
                          or obj.get("arguments") or {})
            status = self._status(state.get("status") or part.get("status") or obj.get("status"))
            output = state.get("output")
            if output is None:
                output = part.get("output") if part.get("output") is not None else obj.get("output")
            context.setdefault("tool_names", {})[str(tool_id or "")] = str(tool)
            return [self._tool_call(
                session_id, tool_id=tool_id, name=tool, input_data=input_data,
                status=status, output=output, title=state.get("title") or part.get("title"),
            )]
        if ptype in ("file", "file_change", "patch") or typ in ("file_change", "patch", "apply_patch"):
            changes = (part.get("changes") or part.get("files") or obj.get("changes")
                       or obj.get("files"))
            if not changes and (part.get("path") or obj.get("path")):
                changes = [{"path": part.get("path") or obj.get("path"),
                            "kind": part.get("kind") or obj.get("kind") or "update"}]
            return [self._file_change(session_id, changes=changes,
                                      status=self._status(part.get("status") or obj.get("status")),
                                      diff=part.get("diff") or obj.get("diff"))]
        if typ in ("step_start", "step-start", "step_finish", "step-finish",
                   "session", "session.id.updated", "session.updated", "session.status"):
            return []
        if typ == "message":
            blocks = obj.get("content")
            if isinstance(blocks, list):
                return self._content_blocks(blocks, session_id, context)
        return super()._normalize_dict(obj, session_id, context)


class GeminiCliAdapter(AgentAdapter):
    adapter_type = "gemini"

    def validate_provider_selection(self, provider, model):
        p = provider.strip().lower()
        if p and p not in ("google", "vertex"):
            raise AgentError(
                "Gemini CLI: неизвестный провайдер. Доступны: google, vertex.", 400)
        return p, model

    def apply_provider_env(self, env, provider):
        p = str(provider or "").strip().lower()
        key = "GOOGLE_GENAI_USE_VERTEXAI"
        if p == "vertex":
            env[key] = "true"
            return [key]
        if p == "google":
            env[key] = "false"
            return [key]
        return []

    def selection_flags(self, provider, model, resume=False):
        return ["--model", model] if model else []

    def permission_mode_flags(self, mode, resume=False):
        m = perm_mod.normalize_mode(mode, None)
        if m == "allow_all":
            return ["--yolo"]
        return super().permission_mode_flags(mode, resume=resume)

    def _normalize_dict(self, obj, session_id, context):
        self._capture_session_id(obj, context)
        if isinstance(obj.get("response"), str) and obj.get("response").strip():
            if obj.get("error"):
                return [self._ev("error", session_id,
                                 message=self._extract_text(obj.get("error")))]
            return self._output(obj["response"], session_id, context, kind="result")
        if isinstance(obj.get("candidates"), list):
            texts = []
            for candidate in obj["candidates"]:
                if not isinstance(candidate, dict):
                    continue
                content = candidate.get("content") or {}
                parts = content.get("parts") if isinstance(content, dict) else None
                for part in parts or []:
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        texts.append(part["text"])
            if texts:
                return self._output("\n".join(texts), session_id, context)
        if obj.get("error"):
            return [self._ev("error", session_id, message=self._extract_text(obj["error"]))]
        return super()._normalize_dict(obj, session_id, context)


class MockAdapter(AgentAdapter):
    adapter_type = "mock"

    def selection_flags(self, provider, model, resume=False):
        flags = []
        if provider:
            flags += ["--provider", provider]
        if model:
            flags += ["--model", model]
        return flags

    def _normalize_dict(self, obj, session_id, context):
        # Mock CLI говорит теми же именами, что и нормализованные события.
        typ = str(obj.get("type") or "").strip().lower()
        if typ == "file_change":
            return [self._file_change(
                session_id, changes=obj.get("changes") or obj.get("files"),
                status=obj.get("status") or "completed", diff=obj.get("diff"),
            )]
        return super()._normalize_dict(obj, session_id, context)


class GenericAdapter(AgentAdapter):
    adapter_type = "generic"


ADAPTER_CLASSES = {
    "codex": CodexAdapter,
    "claude": ClaudeCodeAdapter,
    "claude-code": ClaudeCodeAdapter,
    "opencode": OpenCodeAdapter,
    "gemini": GeminiCliAdapter,
    "mock": MockAdapter,
    "generic": GenericAdapter,
}


def build_adapter(config, root=ROOT):
    kind = str((config or {}).get("adapter") or "generic").strip().lower()
    cls = ADAPTER_CLASSES.get(kind, GenericAdapter)
    return cls(config, root=root)


class ProcessHandle:
    """Запуск дочернего процесса в PTY (или pipe-fallback) с потоковым чтением."""

    def __init__(self, argv, cwd, env, on_chunk, on_exit, use_pty=True, cols=120, rows=32):
        self.argv = [str(a) for a in argv]
        self.cwd = str(cwd)
        self.env = env
        self.on_chunk = on_chunk
        self.on_exit = on_exit
        self.use_pty = bool(use_pty)
        self.cols = int(cols)
        self.rows = int(rows)
        self.proc = None
        self.pid = None
        self.mode = None
        self.master_fd = None
        self._wpty = None
        self._stop_requested = False
        self._exit_notified = False
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._reader = None
        self._closed_fd = False

    def start(self):
        if self.use_pty and os.name == "posix" and _pty is not None:
            self._start_posix_pty()
        elif self.use_pty and os.name == "nt" and _winpty is not None:
            try:
                self._start_winpty()
            except Exception:
                self._start_pipe()
        else:
            self._start_pipe()

    def _spawn_argv(self):
        if os.name == "nt" and self.argv and self.argv[0].lower().endswith((".cmd", ".bat")):
            comspec = os.environ.get("COMSPEC") or "cmd.exe"
            return [comspec, "/d", "/s", "/c"] + self.argv
        return self.argv

    def _start_posix_pty(self):
        master, slave = _pty.openpty()
        try:
            winsize = _struct.pack("HHHH", self.rows, self.cols, 0, 0)
            _fcntl.ioctl(slave, _termios.TIOCSWINSZ, winsize)
            attrs = _termios.tcgetattr(slave)
            attrs[3] &= ~_termios.ECHO  # не дублировать stdin в вывод
            _termios.tcsetattr(slave, _termios.TCSANOW, attrs)
        except Exception:
            pass
        try:
            proc = subprocess.Popen(
                self._spawn_argv(), cwd=self.cwd, env=self.env,
                stdin=slave, stdout=slave, stderr=slave,
                close_fds=True, start_new_session=True,
            )
        except Exception:
            try:
                os.close(master)
            except Exception:
                pass
            try:
                os.close(slave)
            except Exception:
                pass
            raise
        try:
            os.close(slave)
        except Exception:
            pass
        try:
            os.set_blocking(master, False)
        except Exception:
            pass
        self.proc = proc
        self.pid = proc.pid
        self.master_fd = master
        self.mode = "posix-pty"
        self._reader = threading.Thread(target=self._read_posix_pty, name="agent-pty-reader",
                                        daemon=True)
        self._reader.start()

    def _read_posix_pty(self):
        fd = self.master_fd
        proc = self.proc
        try:
            while True:
                try:
                    ready, _, _ = select.select([fd], [], [], 0.1)
                except Exception:
                    break
                if ready:
                    try:
                        data = os.read(fd, 65536)
                    except BlockingIOError:
                        continue
                    except OSError as exc:
                        if exc.errno in (errno.EIO, errno.EBADF):
                            break
                        if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                            continue
                        break
                    if not data:
                        break
                    self._safe_chunk(data, "pty")
                elif proc.poll() is not None:
                    # Последняя попытка дочитать остаток после выхода процесса.
                    try:
                        data = os.read(fd, 65536)
                    except Exception:
                        data = b""
                    if data:
                        self._safe_chunk(data, "pty")
                        continue
                    break
        finally:
            self._close_master()
            try:
                rc = proc.wait()
            except Exception:
                rc = -1
            self._finish(rc)

    def _close_master(self):
        with self._lock:
            if self.master_fd is not None and not self._closed_fd:
                self._closed_fd = True
                try:
                    os.close(self.master_fd)
                except Exception:
                    pass

    def _start_winpty(self):
        # pywinpty 2.x: PtyProcess.spawn(argv, cwd=..., env=..., dimensions=...)
        try:
            from winpty import PtyProcess  # type: ignore
            wpty = PtyProcess.spawn(self._spawn_argv(), cwd=self.cwd, env=self.env,
                                    dimensions=(self.rows, self.cols))
        except Exception:
            raw = _winpty.PTY(self.cols, self.rows)
            cmdline = subprocess.list2cmdline(self._spawn_argv()[1:])
            raw.spawn(self._spawn_argv()[0], cmdline, cwd=self.cwd, env=self.env)
            wpty = raw
        self._wpty = wpty
        self.proc = wpty
        self.pid = getattr(wpty, "pid", None)
        self.mode = "winpty"
        self._reader = threading.Thread(target=self._read_winpty, name="agent-winpty-reader",
                                        daemon=True)
        self._reader.start()

    def _read_winpty(self):
        wpty = self._wpty
        rc = -1
        try:
            while True:
                alive = True
                try:
                    alive = bool(wpty.isalive())
                except Exception:
                    alive = False
                if not alive:
                    break
                try:
                    data = wpty.read(4096)
                except EOFError:
                    break
                except Exception:
                    break
                if not data:
                    continue
                if isinstance(data, str):
                    data = data.encode("utf-8", "replace")
                self._safe_chunk(data, "pty")
            try:
                rc = wpty.wait() or 0
            except Exception:
                rc = getattr(wpty, "exitstatus", -1)
        finally:
            self._finish(rc)

    def _start_pipe(self):
        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(
            self._spawn_argv(), cwd=self.cwd, env=self.env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            bufsize=0, close_fds=(os.name != "nt"), **kwargs,
        )
        self.proc = proc
        self.pid = proc.pid
        self.mode = "pipe"
        self._reader = threading.Thread(target=self._read_pipes, name="agent-pipe-reader",
                                        daemon=True)
        self._reader.start()

    def _read_pipes(self):
        proc = self.proc

        def pump(pipe, stream_name):
            while True:
                try:
                    data = pipe.read(65536)
                except Exception:
                    break
                if not data:
                    break
                self._safe_chunk(data, stream_name)
            try:
                pipe.close()
            except Exception:
                pass

        t_out = threading.Thread(target=pump, args=(proc.stdout, "stdout"), daemon=True)
        t_err = threading.Thread(target=pump, args=(proc.stderr, "stderr"), daemon=True)
        t_out.start()
        t_err.start()
        t_out.join()
        t_err.join()
        try:
            rc = proc.wait()
        except Exception:
            rc = -1
        self._finish(rc)

    def _safe_chunk(self, data, stream):
        if not data or self._exit_notified:
            return
        try:
            self.on_chunk(stream, data)
        except Exception:
            pass

    def _finish(self, rc):
        with self._lock:
            if self._exit_notified:
                return
            self._exit_notified = True
        try:
            self.on_exit(rc)
        except Exception:
            pass

    def write(self, data):
        if isinstance(data, str):
            data = data.encode("utf-8")
        with self._write_lock:
            if self.mode == "posix-pty":
                if self.master_fd is None or self.proc.poll() is not None:
                    raise AgentError("Процесс уже завершён", 409)
                try:
                    os.write(self.master_fd, data)
                except OSError as exc:
                    raise AgentError(f"Не удалось передать stdin: {exc}", 409)
            elif self.mode == "winpty":
                if self._wpty is None:
                    raise AgentError("Процесс уже завершён", 409)
                try:
                    self._wpty.write(data.decode("utf-8", "replace"))
                except Exception as exc:
                    raise AgentError(f"Не удалось передать stdin: {exc}", 409)
            else:
                if not self.proc or not self.proc.stdin or self.proc.poll() is not None:
                    raise AgentError("Процесс уже завершён", 409)
                try:
                    self.proc.stdin.write(data)
                    self.proc.stdin.flush()
                except Exception as exc:
                    raise AgentError(f"Не удалось передать stdin: {exc}", 409)

    def _terminate(self, force=False):
        with self._lock:
            proc = self.proc
            wpty = self._wpty
            pid = self.pid
        if wpty is not None:
            try:
                if force:
                    wpty.terminate(force=True)
                else:
                    wpty.terminate(force=False)
                return
            except Exception:
                pass
        if proc is None:
            return
        try:
            alive = proc.poll() is None
        except Exception:
            alive = False
        if not alive:
            return
        if os.name == "posix":
            sig = signal.SIGKILL if force else signal.SIGTERM
            try:
                os.killpg(pid, sig)
            except ProcessLookupError:
                pass
            except Exception:
                try:
                    if force:
                        proc.kill()
                    else:
                        proc.terminate()
                except Exception:
                    pass
        else:
            try:
                if force:
                    if pid:
                        subprocess.run(
                            ["taskkill", "/PID", str(pid), "/T", "/F"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        )
                    else:
                        proc.kill()
                else:
                    proc.terminate()
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def stop(self, grace=2.0):
        with self._lock:
            if self._stop_requested:
                return
            self._stop_requested = True
        self._terminate(force=False)

        def escalate():
            deadline = time.monotonic() + max(0.1, float(grace))
            while time.monotonic() < deadline:
                proc = self.proc
                try:
                    if proc is None or (hasattr(proc, "poll") and proc.poll() is not None):
                        return
                    if self._wpty is not None and not self._wpty.isalive():
                        return
                except Exception:
                    return
                time.sleep(0.05)
            self._terminate(force=True)

        threading.Thread(target=escalate, name="agent-stop-escalate", daemon=True).start()

    def wait(self, timeout=None):
        reader = self._reader
        if reader is not None and reader.is_alive():
            reader.join(timeout=timeout)
        return self.proc.poll() if self.proc is not None and hasattr(self.proc, "poll") else None


class AgentSession:
    def __init__(self, session_id, agent_id, agent_name, cwd, prompt,
                 command_display="", created_at=None, status="starting",
                 parent_id=None, provider_session_id=None, env_keys=None,
                 provider="", model="", permission_mode="ask", origin="ui"):
        now = created_at or _now()
        self.id = session_id
        self.agent_id = agent_id
        self.agent_name = agent_name
        self.cwd = cwd
        self.provider = str(provider or "")
        self.model = str(model or "")
        self.permission_mode = perm_mod.normalize_mode(permission_mode, "ask") or "ask"
        self.origin = str(origin or "ui").strip().lower() or "ui"
        self.prompt = prompt
        self.command_display = command_display
        self.status = status
        self.created_at = now
        self.started_at = None
        self.finished_at = None
        self.updated_at = now
        self.exit_code = None
        self.error = None
        self.pid = None
        self.parent_id = parent_id
        self.provider_session_id = provider_session_id
        self.env_keys = list(env_keys or [])
        self.events = []
        self.events_loaded = False
        self.next_seq = 1
        self.event_count = 0
        self.raw_log_size = 0
        self.handle = None
        self.context = {}
        self.line_buffer = ""
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.secrets = set()
        self.pending_permissions = {}
        self.cancel_requested = False
        self.cancel_reason = ""
        self.finalized = False
        self.prompt_redacted = ""
        self._meta_path = None
        self._events_path = None
        self._raw_path = None

    def is_active(self):
        return self.status in ACTIVE_STATUSES and not self.finalized


class AgentManager:
    def __init__(self, config_path=None, data_dir=None, root=ROOT):
        self.root = Path(root).resolve()
        self.config_path = Path(
            config_path
            or os.environ.get("ASTRA_AGENTS_CONFIG")
            or (self.root / "agents.json")
        )
        self.config_error = ""
        self.config = self._load_config(self.config_path)
        self.default_cwd = self._prepare_default_cwd()
        cfg_data_dir = self.config.get("data_dir") or "~/.astra_agents"
        self.data_dir = os.path.realpath(os.path.expanduser(os.path.expandvars(
            str(data_dir or os.environ.get("ASTRA_AGENTS_DATA_DIR") or cfg_data_dir)
        )))
        self.sessions_dir = os.path.join(self.data_dir, "sessions")
        os.makedirs(self.sessions_dir, exist_ok=True)
        self.security = SecurityPolicy(self.config.get("security"), data_dir=self.data_dir,
                                       root=self.root)
        if self.default_cwd and not any(
            _record_process_matches(self.default_cwd, allowed)
            for allowed in self.security.allowed_workdirs
        ):
            # Песочница из default_cwd явно задана владельцем конфига — разрешаем её,
            # сохраняя при этом все denied_workdirs и запрет data_dir.
            self.security.allowed_workdirs.append(self.default_cwd)
        self.stop_grace = 2.0
        self._lock = threading.RLock()
        self._detect_cache = {}
        self._detect_ttl = 8.0
        self._shutdown_done = False
        self.adapters = {}
        for raw in self.config.get("agents") or []:
            if not isinstance(raw, dict):
                continue
            agent_id = str(raw.get("id") or "").strip()
            if not agent_id or agent_id in self.adapters:
                continue
            adapter_cfg = dict(raw)
            if self.default_cwd and not adapter_cfg.get("cwd"):
                adapter_cfg["cwd"] = self.default_cwd
            adapter = build_adapter(adapter_cfg, root=self.root)
            self.adapters[agent_id] = adapter
        self.preferences_path = os.path.join(self.data_dir, "preferences.json")
        self.preferences = {}
        self._load_preferences()
        self.sessions = {}
        self._load_history()
        atexit.register(self.shutdown)

    # ── config / history ────────────────────────────────────────────
    def _prepare_default_cwd(self):
        raw = str(self.config.get("default_cwd") or "").strip()
        if not raw:
            return None
        text = os.path.expandvars(os.path.expanduser(_expand_token(raw, self.root)))
        if not os.path.isabs(text):
            if re.match(r"^[A-Za-z]:[\\/]", text):
                path = text
            else:
                path = os.path.join(str(self.root), text)
        else:
            path = text
        if not os.path.isabs(path):
            return None
        path = os.path.realpath(path)
        try:
            os.makedirs(path, exist_ok=True)
        except Exception:
            return None
        return path if os.path.isdir(path) else None

    def _load_config(self, path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                base = json.load(fh)
            if not isinstance(base, dict):
                raise ValueError("корень agents.json должен быть объектом")
        except Exception as exc:
            self.config_error = f"Не удалось прочитать {path}: {exc}"
            return {"agents": [], "security": {}, "data_dir": "~/.astra_agents"}
        base.setdefault("agents", [])
        base.setdefault("security", {})
        overlay_paths = []
        local = path.with_name("agents.local.json")
        if local.is_file():
            overlay_paths.append(local)
        extra_dir = path.with_name("agents.d")
        if extra_dir.is_dir():
            overlay_paths.extend(sorted(extra_dir.glob("*.json")))
        for overlay in overlay_paths:
            try:
                with open(overlay, "r", encoding="utf-8") as fh:
                    extra = json.load(fh)
                if isinstance(extra, dict):
                    base = self._merge_config(base, extra)
            except Exception:
                continue
        return base

    @staticmethod
    def _merge_config(base, extra):
        merged = dict(base)
        for key, value in extra.items():
            if key == "agents":
                continue
            if key == "security" and isinstance(value, dict):
                merged["security"] = {**dict(base.get("security") or {}), **value}
            else:
                merged[key] = value
        by_id = {}
        order = []
        for item in base.get("agents") or []:
            if isinstance(item, dict) and item.get("id"):
                by_id[item["id"]] = dict(item)
                order.append(item["id"])
        for item in extra.get("agents") or []:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            aid = str(item["id"])
            if aid in by_id:
                by_id[aid] = _deep_merge(by_id[aid], item)
            else:
                by_id[aid] = dict(item)
                order.append(aid)
        merged["agents"] = [by_id[aid] for aid in order]
        return merged

    # ── preferences (провайдер / модель) ─────────────────────────────
    def _load_preferences(self):
        self.preferences = {}
        try:
            with open(self.preferences_path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except Exception:
            return
        if not isinstance(raw, dict):
            return
        raw_agents = raw.get("agents") if isinstance(raw.get("agents"), dict) else raw
        for aid, item in raw_agents.items():
            adapter = self.adapters.get(str(aid))
            if not adapter or not isinstance(item, dict):
                continue
            if "provider" not in item and "model" not in item:
                continue
            try:
                p, m = adapter.validate_selection(
                    item.get("provider") if "provider" in item else adapter.default_provider(),
                    item.get("model") if "model" in item else adapter.default_model(),
                )
            except AgentError:
                continue
            self.preferences[adapter.id] = {"provider": p, "model": m}

    def _save_preferences_locked(self):
        payload = {
            "version": 1,
            "agents": {
                aid: {"provider": str(vals.get("provider") or ""),
                      "model": str(vals.get("model") or "")}
                for aid, vals in sorted(self.preferences.items())
                if aid in self.adapters and isinstance(vals, dict)
            },
        }
        tmp = self.preferences_path + ".tmp"
        try:
            os.makedirs(self.data_dir, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=1)
            os.replace(tmp, self.preferences_path)
        except Exception as exc:
            raise AgentError(f"Не удалось сохранить выбор провайдера/модели: {exc}", 500)

    def _selection_for(self, adapter, provider=None, model=None):
        saved = self.preferences.get(adapter.id)
        saved = saved if isinstance(saved, dict) else {}
        if provider is None:
            provider = saved["provider"] if "provider" in saved else adapter.default_provider()
        if model is None:
            model = saved["model"] if "model" in saved else adapter.default_model()
        return adapter.validate_selection(provider, model)

    def _agent_info_locked(self, adapter, force=False, selection=None):
        info = self._detect_adapter(adapter, force=force)
        if selection is None:
            try:
                selection = self._selection_for(adapter)
            except AgentError:
                selection = (adapter.default_provider(), adapter.default_model())
        provider, model = selection
        info["provider"] = provider
        info["model"] = model
        info["default_provider"] = adapter.default_provider()
        info["default_model"] = adapter.default_model()
        info["provider_hint"] = adapter.config.get("provider_hint") or ""
        try:
            info["provider_options"] = adapter.provider_options(
                include_dynamic=bool(info.get("installed") and not info.get("blocked")))
        except Exception:
            info["provider_options"] = adapter.provider_options(include_dynamic=False)
        try:
            info["command_preview"] = adapter.preview_command(
                provider=provider, model=model)
        except AgentError as exc:
            info["command_preview"] = f"(недоступно: {exc})"
        effective_mode = perm_mod.get_agent_mode(
            adapter.id, adapter.config.get("default_permission_mode") or "ask")
        info["permission_mode"] = effective_mode
        info["permission_mode_label"] = perm_mod.mode_label(effective_mode)
        info["permission_mode_override"] = perm_mod.load_settings().get("agents", {}).get(adapter.id) or ""
        previews = {}
        for mode in perm_mod.MODE_ORDER:
            try:
                previews[mode] = adapter.preview_command(
                    provider=provider, model=model, permission_mode=mode)
            except AgentError as exc:
                previews[mode] = f"(недоступно: {exc})"
        info["permission_previews"] = previews
        return info

    def set_agent_preferences(self, agent_id, provider=None, model=None, reset=False):
        agent_id = str(agent_id or "").strip()
        if not agent_id:
            raise AgentError("Не выбран агент", 400)
        with self._lock:
            adapter = self.adapters.get(agent_id)
            if not adapter:
                raise AgentError(f"Агент {agent_id!r} не найден в конфиге", 404)
            if reset:
                self.preferences.pop(adapter.id, None)
                self._save_preferences_locked()
            else:
                current = self._selection_for(adapter)
                next_provider = current[0] if provider is None else provider
                next_model = current[1] if model is None else model
                p, m = adapter.validate_selection(next_provider, next_model)
                self.preferences[adapter.id] = {"provider": p, "model": m}
                self._save_preferences_locked()
            selection = self._selection_for(adapter)
            info = self._agent_info_locked(adapter, force=False, selection=selection)
            info["active_sessions"] = sum(
                1 for s in self.sessions.values()
                if s.agent_id == adapter.id and s.is_active())
            info.pop("detected_at", None)
            return {"ok": True, "agent": info}

    def _session_paths(self, session_id):
        folder = os.path.join(self.sessions_dir, session_id)
        return folder, os.path.join(folder, "meta.json"), \
            os.path.join(folder, "events.jsonl"), os.path.join(folder, "raw.log")

    def _attach_paths(self, session):
        folder, meta_path, events_path, raw_path = self._session_paths(session.id)
        session._meta_path = meta_path
        session._events_path = events_path
        session._raw_path = raw_path
        os.makedirs(folder, exist_ok=True)

    def _load_history(self):
        try:
            entries = list(os.scandir(self.sessions_dir))
        except Exception:
            return
        entries.sort(key=lambda e: getattr(e, "name", ""), reverse=True)
        for entry in entries[:300]:
            if not entry.is_dir():
                continue
            meta_path = os.path.join(entry.path, "meta.json")
            if not os.path.isfile(meta_path):
                continue
            try:
                with open(meta_path, "r", encoding="utf-8") as fh:
                    meta = json.load(fh)
            except Exception:
                continue
            sid = str(meta.get("id") or entry.name)
            if not re.match(r"^[A-Za-z0-9_-]{1,80}$", sid):
                continue
            session = AgentSession(
                sid, str(meta.get("agent_id") or ""), str(meta.get("agent_name") or ""),
                str(meta.get("cwd") or ""), str(meta.get("prompt") or ""),
                command_display=str(meta.get("command_display") or ""),
                created_at=float(meta.get("created_at") or _now()),
                status=str(meta.get("status") or "done"),
                parent_id=meta.get("parent_id"),
                provider_session_id=meta.get("provider_session_id"),
                env_keys=meta.get("env_keys") or [],
                provider=meta.get("provider") or "",
                model=meta.get("model") or "",
                permission_mode=meta.get("permission_mode") or "ask",
                origin=meta.get("origin") or "ui",
            )
            self._attach_paths(session)
            for attr in ("started_at", "finished_at", "exit_code", "pid", "raw_log_size"):
                if attr in meta:
                    setattr(session, attr, meta.get(attr))
            session.updated_at = float(meta.get("updated_at") or session.created_at)
            session.error = meta.get("error")
            session.next_seq = max(1, int(meta.get("next_seq") or (int(meta.get("event_count") or 0) + 1) or 1))
            session.event_count = int(meta.get("event_count") or max(0, session.next_seq - 1))
            session.events_loaded = False
            if session.status in ACTIVE_STATUSES:
                # После перезапуска сервера старых дочерних процессов уже нет.
                session.status = "error"
                session.error = "Сессия прервана: сервер Astra был перезапущен"
                session.finished_at = _now()
                session.updated_at = session.finished_at
                session.finalized = True
                session.prompt_redacted = str(meta.get("prompt") or "")
                self._append_event_locked(session, AgentEvent(
                    "error", sid, {"message": session.error, "code": "server_restart"}
                ))
                self._append_event_locked(session, AgentEvent(
                    "session_finished", sid,
                    {"status": "error", "exit_code": None, "error": session.error}
                ))
                self._save_meta_locked(session)
            self.sessions[sid] = session

    def _save_meta_locked(self, session):
        if not session._meta_path:
            return
        meta = {
            "id": session.id,
            "agent_id": session.agent_id,
            "agent_name": session.agent_name,
            "cwd": session.cwd,
            "provider": session.provider,
            "model": session.model,
            "permission_mode": session.permission_mode,
            "origin": session.origin,
            "prompt": redact_text(session.prompt, session.secrets),
            "command_display": redact_text(session.command_display, session.secrets),
            "status": session.status,
            "created_at": session.created_at,
            "started_at": session.started_at,
            "finished_at": session.finished_at,
            "updated_at": session.updated_at,
            "exit_code": session.exit_code,
            "error": redact_text(session.error, session.secrets) if session.error else None,
            "pid": session.pid,
            "parent_id": session.parent_id,
            "provider_session_id": session.provider_session_id,
            "env_keys": session.env_keys,
            "event_count": max(session.event_count, session.next_seq - 1),
            "next_seq": session.next_seq,
            "raw_log_size": session.raw_log_size,
        }
        tmp = session._meta_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(meta, fh, ensure_ascii=False, indent=1)
            os.replace(tmp, session._meta_path)
        except Exception:
            pass

    def _load_events_locked(self, session):
        if session.events_loaded:
            return
        events = []
        if session._events_path and os.path.isfile(session._events_path):
            try:
                with open(session._events_path, "r", encoding="utf-8") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            item = json.loads(line)
                        except Exception:
                            continue
                        if isinstance(item, dict) and item.get("type") in EVENT_TYPES:
                            events.append(item)
            except Exception:
                pass
        events = events[-MAX_MEMORY_EVENTS:]
        session.events = events
        if events:
            session.next_seq = max(session.next_seq, max(int(e.get("seq") or 0) for e in events) + 1)
        session.events_loaded = True

    def _append_event_locked(self, session, event):
        seq = max(1, int(session.next_seq or 1))
        session.next_seq = seq + 1
        item = {
            "seq": seq,
            "type": event.type,
            "session_id": session.id,
            "ts": float(event.ts or _now()),
            "data": redact_obj(event.data or {}, session.secrets),
        }
        if session.events_loaded:
            session.events.append(item)
            if len(session.events) > MAX_MEMORY_EVENTS:
                del session.events[: len(session.events) - MAX_MEMORY_EVENTS]
        session.event_count = max(session.event_count, seq)
        session.updated_at = _now()
        if session._events_path:
            try:
                with open(session._events_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n")
            except Exception:
                pass
        if event.type == "permission_request":
            data = item["data"]
            req_id = str(data.get("request_id") or f"perm-{uuid.uuid4().hex[:10]}")
            data["request_id"] = req_id
            request = {
                "request_id": req_id,
                "tool": data.get("tool") or "cli",
                "description": data.get("description") or "CLI запрашивает разрешение",
                "input": data.get("input") or {},
                "created_at": item["ts"],
            }
            session.pending_permissions[req_id] = request
            if session.permission_mode in ("allow_all", "deny_delete"):
                if self._auto_respond_permission_locked(session, request):
                    return item
            if session.status != "waiting_permission" and session.is_active():
                session.status = "waiting_permission"
                session.updated_at = _now()
                self._append_event_locked(session, AgentEvent(
                    "session_status_changed", session.id,
                    {"status": "waiting_permission", "request_id": req_id}
                ))
        return item

    def _permission_policy_decision_locked(self, session, request):
        """Решение политики для запроса разрешения; None — оставить пользователю."""
        mode = perm_mod.normalize_mode(session.permission_mode, "ask") or "ask"
        if mode == "allow_all":
            return "allow", "allow_all"
        if mode == "deny_delete":
            if perm_mod.is_delete_request(
                request.get("tool"), request.get("description"), request.get("input")
            ):
                return "deny", "deny_delete"
            return "allow", "deny_delete_non_delete"
        return None, ""

    def _auto_respond_permission_locked(self, session, request):
        """Авто-ответ CLI по режиму разрешений. Вызывается под self._lock."""
        req_id = str(request.get("request_id") or "")
        decision, reason = self._permission_policy_decision_locked(session, request)
        if not decision or not req_id:
            return False
        adapter = self.adapters.get(session.agent_id)
        if not adapter or session.handle is None:
            return False
        data = adapter.format_permission_response(decision, req_id, session.context)
        try:
            session.handle.write(data)
        except Exception:
            return False
        session.pending_permissions.pop(req_id, None)
        if req_id.startswith("raw-"):
            session.context.pop("raw_permission_active", None)
        new_status = "waiting_permission" if session.pending_permissions else "running"
        if session.is_active() and session.status in ("waiting_permission", "running"):
            session.status = new_status
        session.updated_at = _now()
        self._append_event_locked(session, AgentEvent(
            "session_status_changed", session.id,
            {
                "status": session.status,
                "permission_request_id": req_id,
                "decision": decision,
                "auto": True,
                "reason": reason,
                "permission_mode": session.permission_mode,
            },
        ))
        return True

    def _auto_resolve_pending_locked(self, session):
        for req in list(session.pending_permissions.values()):
            self._auto_respond_permission_locked(session, req)
        if session.is_active() and session.status == "waiting_permission" \
                and not session.pending_permissions:
            session.status = "running"
            session.updated_at = _now()
            self._append_event_locked(session, AgentEvent(
                "session_status_changed", session.id,
                {"status": "running", "permission_mode": session.permission_mode}
            ))

    # ── agent info / detection ──────────────────────────────────────
    def _detect_adapter(self, adapter, force=False):
        now = _now()
        cached = self._detect_cache.get(adapter.id)
        if cached and not force and now - cached[0] < self._detect_ttl:
            return dict(cached[1])
        info = adapter.detect(self.security)
        self._detect_cache[adapter.id] = (now, info)
        return dict(info)

    def list_agents(self, force=False):
        with self._lock:
            active_by_agent = {}
            for session in self.sessions.values():
                if session.is_active():
                    active_by_agent[session.agent_id] = active_by_agent.get(session.agent_id, 0) + 1
            agents = []
            for adapter in self.adapters.values():
                info = self._agent_info_locked(adapter, force=force)
                info["active_sessions"] = active_by_agent.get(adapter.id, 0)
                info.pop("detected_at", None)
                agents.append(info)
            return {
                "ok": True,
                "agents": agents,
                "config_error": self.config_error,
                "config_path": str(self.config_path),
                "data_dir": self.data_dir,
                "default_cwd": self.default_cwd,
                "home_dir": os.path.realpath(os.path.expanduser("~")),
                "platform": platform.system(),
                "pty": bool((os.name == "posix" and _pty is not None) or
                            (os.name == "nt" and _winpty is not None)),
                "keychain": keychain_available(),
                "security": {
                    "allowed_commands": sorted(self.security.allowed_commands),
                    "denied_commands": sorted(self.security.denied_commands),
                    "denied_args": list(self.security.denied_args),
                    "allowed_workdirs": list(self.security.allowed_workdirs),
                    "denied_workdirs": list(self.security.denied_workdirs),
                    "max_sessions": self.security.max_sessions,
                },
                "permissions": perm_mod.snapshot(list(self.adapters.keys())),
                "permission_modes": perm_mod.modes_info(),
                "active_sessions": sum(1 for s in self.sessions.values() if s.is_active()),
                "max_sessions": self.security.max_sessions,
            }

    def check_agents(self, force=True):
        self._detect_cache.clear()
        for adapter in self.adapters.values():
            adapter.invalidate_provider_options_cache()
        return self.list_agents(force=True)

    # ── рабочая папка запуска ───────────────────────────────────────
    def normalize_workdir(self, cwd):
        """Разворачивает ~, переменные окружения и путь от домашней папки."""
        text = str(cwd if cwd is not None else "").strip()
        if not text:
            return None
        text = os.path.expandvars(os.path.expanduser(text))
        if not os.path.isabs(text):
            if re.match(r"^[A-Za-z]:[\\/]", text):
                return text
            text = os.path.join(os.path.realpath(os.path.expanduser("~")), text)
        return os.path.normpath(text)

    def resolve_workdir(self, cwd=None, create=False):
        target = self.normalize_workdir(cwd) if cwd is not None else None
        if target is None:
            target = self.default_cwd
        if not target:
            raise AgentError("Не задана рабочая папка и нет default_cwd в конфиге", 400)
        return self.security.validate_cwd(target, create=bool(create))

    # ── session summaries ───────────────────────────────────────────
    def _summary_locked(self, session):
        adapter = self.adapters.get(session.agent_id)
        supports_resume = bool(adapter and adapter.supports_resume)
        with self._lock:
            pending = list(session.pending_permissions.values()) if session.is_active() else []
        return {
            "id": session.id,
            "agent_id": session.agent_id,
            "agent_name": session.agent_name,
            "cwd": session.cwd,
            "provider": session.provider,
            "model": session.model,
            "permission_mode": session.permission_mode,
            "permission_mode_label": perm_mod.mode_label(session.permission_mode),
            "origin": session.origin,
            "prompt": redact_text(session.prompt, session.secrets),
            "status": session.status,
            "created_at": session.created_at,
            "started_at": session.started_at,
            "finished_at": session.finished_at,
            "updated_at": session.updated_at,
            "exit_code": session.exit_code,
            "error": redact_text(session.error, session.secrets) if session.error else None,
            "command_display": redact_text(session.command_display, session.secrets),
            "pid": session.pid,
            "parent_id": session.parent_id,
            "provider_session_id": session.provider_session_id,
            "pending_permissions": pending,
            "pending_permission_count": len(pending),
            "event_count": max(session.event_count, session.next_seq - 1),
            "raw_log_size": session.raw_log_size,
            "active": session.is_active(),
            "can_stop": session.is_active(),
            "can_restart": bool(adapter),
            "can_continue": supports_resume and session.status in FINAL_STATUSES,
            "supports_resume": supports_resume,
            "env_keys": list(session.env_keys),
        }

    def list_sessions(self, limit=50):
        with self._lock:
            items = sorted(self.sessions.values(), key=lambda s: s.updated_at, reverse=True)
            try:
                limit = max(1, min(200, int(limit)))
            except Exception:
                limit = 50
            return {
                "ok": True,
                "sessions": [self._summary_locked(s) for s in items[:limit]],
                "active_count": sum(1 for s in self.sessions.values() if s.is_active()),
                "max_sessions": self.security.max_sessions,
            }

    def _get_session_locked(self, session_id):
        sid = str(session_id or "").strip()
        if not re.match(r"^[A-Za-z0-9_-]{1,80}$", sid):
            raise AgentError("Некорректный ID сессии", 400)
        session = self.sessions.get(sid)
        if not session:
            raise AgentError("Сессия не найдена", 404)
        return session

    def session_detail(self, session_id):
        with self._lock:
            return {"ok": True, "session": self._summary_locked(self._get_session_locked(session_id))}

    def session_events(self, session_id, after=0, limit=500):
        with self._lock:
            session = self._get_session_locked(session_id)
            self._load_events_locked(session)
            try:
                after = max(0, int(after or 0))
                limit = max(1, min(MAX_API_EVENTS, int(limit or 500)))
            except Exception:
                after, limit = 0, 500
            filtered = [e for e in session.events if int(e.get("seq") or 0) > after]
            chunk = filtered[:limit]
            cursor = int(chunk[-1]["seq"]) if chunk else after
            return {
                "ok": True,
                "session": self._summary_locked(session),
                "events": chunk,
                "next_cursor": cursor,
                "has_more": len(filtered) > len(chunk),
            }

    # ── start / process events ──────────────────────────────────────
    def start_session(self, agent_id, prompt, cwd=None, resume_id=None,
                      continue_last=False, parent_id=None,
                      provider=None, model=None, persist_selection=True,
                      permission_mode=None, origin="ui", create_cwd=False):
        agent_id = str(agent_id or "").strip()
        prompt = str(prompt if prompt is not None else "")
        if not agent_id:
            raise AgentError("Не выбран агент", 400)
        if not prompt.strip():
            raise AgentError("Укажите задачу или промпт для агента", 400)
        if len(prompt) > 100_000:
            raise AgentError("Промпт слишком длинный (максимум 100 000 символов)", 413)
        origin_clean = str(origin or "ui").strip().lower()
        if origin_clean not in ("ui", "chat"):
            origin_clean = "ui"
        with self._lock:
            adapter = self.adapters.get(agent_id)
            if not adapter:
                raise AgentError(f"Агент {agent_id!r} не найден в конфиге", 404)
            if not adapter.enabled:
                raise AgentError("Агент выключен в agents.json", 400)
            if permission_mode is None or not str(permission_mode).strip():
                session_mode = perm_mod.get_agent_mode(
                    adapter.id, adapter.config.get("default_permission_mode") or "ask")
            else:
                session_mode = perm_mod.normalize_mode(permission_mode, None)
                if not session_mode:
                    raise AgentError(
                        "Неизвестный режим разрешений. Доступны: ask (с вопросом), "
                        "deny_delete (без удаления), confirm_all (всё с подтверждением), "
                        "allow_all (разрешать всё).",
                        400,
                    )
            selected_provider, selected_model = self._selection_for(adapter, provider, model)
            active_count = sum(1 for s in self.sessions.values() if s.is_active())
            if active_count >= self.security.max_sessions:
                raise AgentError(
                    f"Достигнут лимит параллельных сессий ({self.security.max_sessions})", 429
                )
            try:
                resolved = adapter.resolve_executable(self.security)
            except AgentError as exc:
                hint = adapter.config.get("install_hint") or ""
                message = exc.message
                if hint and hint not in message and exc.status != 403:
                    message = f"{message} {hint}"
                raise AgentError(message, exc.status)
            workdir = self.security.validate_cwd(
                cwd if cwd is not None else adapter.default_cwd(), create=bool(create_cwd))
            try:
                env, extra_secrets, env_keys = adapter.build_env(provider=selected_provider)
            except AgentError:
                raise
            # Сначала проверяем базовую команду без флагов режима: пользовательские
            # args и конфиг не могут протащить опасные флаги под видом режима.
            try:
                base_argv = adapter.build_command(
                    prompt, workdir, resume_id=resume_id,
                    continue_last=continue_last,
                    provider=selected_provider, model=selected_model,
                    permission_mode=None)
            except AgentError:
                raise
            base_argv[0] = resolved
            self.security.check_args(base_argv)
            wrapped_prompt = perm_mod.wrap_agent_prompt(prompt, session_mode)
            try:
                argv = adapter.build_command(
                    wrapped_prompt, workdir, resume_id=resume_id,
                    continue_last=continue_last,
                    provider=selected_provider, model=selected_model,
                    permission_mode=session_mode)
            except AgentError:
                raise
            argv[0] = resolved
            permission_flags = adapter.permission_mode_flags(session_mode)
            self.security.check_args(argv, exempt_flags=permission_flags)
            if persist_selection and (provider is not None or model is not None):
                new_prefs = {"provider": selected_provider, "model": selected_model}
                if self.preferences.get(adapter.id) != new_prefs:
                    self.preferences[adapter.id] = new_prefs
                    self._save_preferences_locked()
            command_display = redact_text(adapter.display_command(argv), extra_secrets)
            sid = "s_" + time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:8]
            session = AgentSession(
                sid, adapter.id, adapter.name, workdir, prompt,
                command_display=command_display, created_at=_now(), status="starting",
                parent_id=parent_id, provider_session_id=None, env_keys=env_keys,
                provider=selected_provider, model=selected_model,
                permission_mode=session_mode, origin=origin_clean,
            )
            session.secrets = set(extra_secrets)
            session.prompt_redacted = redact_text(prompt, extra_secrets)
            self._attach_paths(session)
            session.events_loaded = True
            try:
                open(session._raw_path, "a", encoding="utf-8").close()
                open(session._events_path, "a", encoding="utf-8").close()
            except Exception:
                pass
            self.sessions[sid] = session
            self._append_event_locked(session, AgentEvent(
                "session_started", sid,
                {
                    "agent_id": adapter.id,
                    "agent_name": adapter.name,
                    "cwd": workdir,
                    "provider": selected_provider,
                    "model": selected_model,
                    "permission_mode": session_mode,
                    "permission_mode_label": perm_mod.mode_label(session_mode),
                    "origin": origin_clean,
                    "command": command_display,
                    "env_keys": env_keys,
                },
            ))
            self._save_meta_locked(session)
            handle = ProcessHandle(
                argv, workdir, env,
                on_chunk=lambda stream, data, _sid=sid: self._on_process_chunk(_sid, stream, data),
                on_exit=lambda rc, _sid=sid: self._on_process_exit(_sid, rc),
                use_pty=adapter.use_pty,
            )
            session.handle = handle
            try:
                handle.start()
                session.pid = handle.pid
                session.started_at = _now()
                session.status = "running"
                session.updated_at = _now()
                self._append_event_locked(session, AgentEvent(
                    "session_status_changed", sid, {"status": "running", "pid": session.pid}
                ))
                self._save_meta_locked(session)
            except Exception as exc:
                session.status = "error"
                session.error = redact_text(f"Не удалось запустить процесс: {exc}", session.secrets)
                session.finalized = False
                self._append_event_locked(session, AgentEvent(
                    "error", sid, {"message": session.error, "code": "spawn_failed"}
                ))
                self._finalize_locked(session, "error", exit_code=None, error=session.error)
                self._save_meta_locked(session)
                raise AgentError(session.error, 500)
            return self._summary_locked(session)

    def _write_raw_locked(self, session, chunk):
        text = redact_text(chunk, session.secrets)
        if not text:
            return
        session.raw_log_size += len(text.encode("utf-8", "replace"))
        if session._raw_path:
            try:
                with open(session._raw_path, "a", encoding="utf-8") as fh:
                    fh.write(text)
            except Exception:
                pass

    def _on_process_chunk(self, session_id, stream, data):
        with self._lock:
            session = self.sessions.get(session_id)
            if not session or session.finalized:
                return
            try:
                text = session.decoder.decode(data)
            except Exception:
                text = data.decode("utf-8", "replace")
            if not text:
                return
            self._write_raw_locked(session, text)
            session.line_buffer += text
            while "\n" in session.line_buffer:
                line, session.line_buffer = session.line_buffer.split("\n", 1)
                self._process_line_locked(session, line, stream=stream)
            # Сырой интерактивный prompt без перевода строки (например [y/N]).
            if (session.line_buffer and len(session.line_buffer) > 8192) or (
                session.line_buffer and PERMISSION_RAW_RE.search(strip_ansi(session.line_buffer))
                and not session.context.get("raw_permission_active")
            ):
                line = session.line_buffer
                session.line_buffer = ""
                self._process_line_locked(session, line, stream=stream)

    def _process_line_locked(self, session, line, stream="pty"):
        if not line.strip():
            return
        adapter = self.adapters.get(session.agent_id)
        if not adapter:
            self._append_event_locked(session, AgentEvent(
                "output", session.id,
                {"text": strip_ansi(line).rstrip("\r"), "stream": stream, "kind": "raw"}
            ))
            return
        try:
            events = adapter.parse_output_line(strip_ansi(line).rstrip("\r"), session.id,
                                               session.context, stream=stream)
        except Exception as exc:
            events = [AgentEvent("output", session.id, {
                "text": strip_ansi(line).rstrip("\r"), "stream": stream, "kind": "raw"
            })]
            self._append_event_locked(session, AgentEvent(
                "error", session.id,
                {"message": f"Ошибка разбора вывода: {type(exc).__name__}", "code": "parse_error"}
            ))
        for event in events or []:
            self._append_event_locked(session, event)
        provider_id = session.context.get("provider_session_id")
        if provider_id and provider_id != session.provider_session_id:
            session.provider_session_id = str(provider_id)
            self._save_meta_locked(session)

    def _finalize_locked(self, session, status, exit_code=None, error=None):
        if session.finalized:
            return
        session.finalized = True
        session.status = status
        if exit_code is not None:
            session.exit_code = exit_code
        session.finished_at = _now()
        session.updated_at = session.finished_at
        if error:
            session.error = redact_text(error, session.secrets)
        session.pending_permissions.clear()
        if status == "cancelled":
            self._append_event_locked(session, AgentEvent(
                "session_cancelled", session.id,
                {"reason": session.cancel_reason or "user"}
            ))
        else:
            self._append_event_locked(session, AgentEvent(
                "session_finished", session.id,
                {"status": status, "exit_code": session.exit_code, "error": session.error}
            ))
        self._save_meta_locked(session)

    @staticmethod
    def _recent_failure_text(session, limit=120):
        parts = []
        events = session.events[-limit:] if isinstance(session.events, list) else []
        for ev in events:
            if not isinstance(ev, dict):
                continue
            data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
            typ = ev.get("type")
            if typ == "error":
                if data.get("message"):
                    parts.append(str(data.get("message")))
                for key in ("code", "status", "provider_error", "api_error",
                            "terminal_reason", "error_type"):
                    value = data.get(key)
                    if value not in (None, "") and not isinstance(value, (dict, list)):
                        parts.append(f"{key}={value}")
            elif typ == "output":
                text = str(data.get("text") or "")
                stream = str(data.get("stream") or "")
                kind = str(data.get("kind") or "")
                if (stream == "stderr" or kind in ("stderr", "raw")
                        or text.lstrip().lower().startswith(("error:", "fatal:", "ошибка:"))):
                    parts.append(text)
        return "\n".join(p for p in parts if p)

    @staticmethod
    def _last_failure_detail(session, limit=120):
        events = session.events[-limit:] if isinstance(session.events, list) else []
        for ev in reversed(events):
            if not isinstance(ev, dict) or ev.get("type") != "error":
                continue
            data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
            message = " ".join(str(data.get("message") or "").split())
            if message and not message.startswith("Процесс завершился с кодом"):
                return message[:320]
        for ev in reversed(events):
            if not isinstance(ev, dict) or ev.get("type") != "output":
                continue
            data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
            text = str(data.get("text") or "")
            stream = str(data.get("stream") or "")
            kind = str(data.get("kind") or "")
            if (stream == "stderr" or kind in ("stderr", "raw")
                    or text.lstrip().lower().startswith(("error:", "fatal:", "ошибка:"))):
                lines = [line.strip() for line in text.splitlines() if line.strip()]
                if lines:
                    line = lines[-1]
                    if len(line) > 320:
                        line = line[:317] + "…"
                    return line
        return ""

    def _friendly_exit_error(self, session, rc):
        blob = self._recent_failure_text(session)
        code, message = classify_agent_failure(session.agent_id, session.agent_name, blob)
        if code:
            if code in ("quota_exceeded", "rate_limited"):
                detail = redact_text(self._last_failure_detail(session), session.secrets)
                if detail and detail[:80].lower() not in message.lower():
                    message = f"{message} Ответ CLI: {detail}"
            return code, message
        base = f"Процесс завершился с кодом {rc}"
        detail = redact_text(self._last_failure_detail(session), session.secrets)
        if detail:
            base = f"{base}: {detail}"
        return "exit_code", base

    def _on_process_exit(self, session_id, rc):
        with self._lock:
            session = self.sessions.get(session_id)
            if not session:
                return
            if not session.finalized and session.line_buffer:
                line = session.line_buffer
                session.line_buffer = ""
                self._process_line_locked(session, line, stream="pty")
            if not session.finalized:
                if session.cancel_requested:
                    self._finalize_locked(session, "cancelled", exit_code=rc)
                elif rc == 0:
                    self._finalize_locked(session, "done", exit_code=rc)
                else:
                    code, message = self._friendly_exit_error(session, rc)
                    self._append_event_locked(session, AgentEvent(
                        "error", session.id,
                        {"message": message, "code": code, "exit_code": rc}
                    ))
                    self._finalize_locked(session, "error", exit_code=rc, error=message)
            else:
                if session.exit_code is None:
                    session.exit_code = rc
                session.updated_at = _now()
                self._save_meta_locked(session)

    # ── controls ────────────────────────────────────────────────────
    def stop_session(self, session_id, reason="user"):
        with self._lock:
            session = self._get_session_locked(session_id)
            if not session.is_active():
                return {"ok": True, "session": self._summary_locked(session)}
            session.cancel_requested = True
            session.cancel_reason = str(reason or "user")
            handle = session.handle
            self._finalize_locked(session, "cancelled", exit_code=None)
        if handle is not None:
            handle.stop(grace=self.stop_grace)
        with self._lock:
            return {"ok": True, "session": self._summary_locked(session)}

    def restart_session(self, session_id, cwd=None, create_cwd=False):
        with self._lock:
            parent = self._get_session_locked(session_id)
            prompt = parent.prompt
            agent_id = parent.agent_id
            parent_cwd = parent.cwd
            parent_id = parent.id
            provider, model = parent.provider, parent.model
            permission_mode = parent.permission_mode
            origin = parent.origin
        if cwd is None:
            use_cwd = self.resolve_workdir(parent_cwd)
        else:
            use_cwd = self.resolve_workdir(cwd, create=create_cwd)
        if parent.is_active():
            self.stop_session(session_id, reason="restart")
        return {
            "ok": True,
            "session": self.start_session(agent_id, prompt, cwd=use_cwd,
                                          resume_id=None, continue_last=False,
                                          parent_id=parent_id,
                                          provider=provider, model=model,
                                          persist_selection=False,
                                          permission_mode=permission_mode,
                                          origin=origin),
        }

    def continue_session(self, session_id, prompt=None, cwd=None, create_cwd=False):
        with self._lock:
            parent = self._get_session_locked(session_id)
            adapter = self.adapters.get(parent.agent_id)
            if not adapter:
                raise AgentError("Адаптер сессии больше не настроен", 400)
            if not adapter.supports_resume:
                raise AgentError(f"{adapter.name} не поддерживает продолжение сессий", 400)
            new_prompt = prompt if prompt is not None else parent.prompt
            if not str(new_prompt or "").strip():
                raise AgentError("Укажите новую задачу для продолжения сессии", 400)
            resume_id = parent.provider_session_id
            if not resume_id and not isinstance(adapter.config.get("continue_args"), list):
                raise AgentError(
                    "Не удалось определить ID сессии CLI для продолжения "
                    "(CLI не сообщил session_id)", 400
                )
            agent_id, parent_cwd, parent_id = parent.agent_id, parent.cwd, parent.id
            provider, model = parent.provider, parent.model
            permission_mode = parent.permission_mode
            origin = parent.origin
        use_cwd = (self.resolve_workdir(parent_cwd) if cwd is None
                   else self.resolve_workdir(cwd, create=create_cwd))
        return {
            "ok": True,
            "session": self.start_session(
                agent_id, str(new_prompt), cwd=use_cwd, resume_id=resume_id,
                continue_last=not bool(resume_id), parent_id=parent_id,
                provider=provider, model=model, persist_selection=False,
                permission_mode=permission_mode, origin=origin,
            ),
        }

    def send_input(self, session_id, text, enter=True):
        text = str(text if text is not None else "")
        if len(text) > 20_000:
            raise AgentError("Слишком длинный ввод (максимум 20 000 символов)", 413)
        with self._lock:
            session = self._get_session_locked(session_id)
            if not session.is_active() or session.handle is None:
                raise AgentError("Сессия не активна", 409)
            data = text
            if enter and not data.endswith("\n"):
                data += "\n"
            try:
                session.handle.write(data)
            except AgentError:
                raise
            except Exception as exc:
                raise AgentError(f"Не удалось передать stdin: {exc}", 409)
            if data:
                self._append_event_locked(session, AgentEvent(
                    "output", session.id,
                    {"text": redact_text(text, session.secrets), "stream": "stdin",
                     "kind": "stdin"}
                ))
                self._save_meta_locked(session)
            return {"ok": True, "session": self._summary_locked(session)}

    def respond_permission(self, session_id, request_id, decision):
        req = str(request_id or "").strip()
        dec = str(decision or "").strip().lower()
        if dec in ("yes", "allow", "allowed", "approve", "approved", "y", "1", "да", "разрешить"):
            dec = "allow"
        elif dec in ("no", "deny", "denied", "reject", "n", "0", "нет", "отклонить"):
            dec = "deny"
        else:
            raise AgentError("decision должен быть allow или deny", 400)
        if not req:
            raise AgentError("Не указан request_id", 400)
        with self._lock:
            session = self._get_session_locked(session_id)
            if not session.is_active() or session.handle is None:
                raise AgentError("Сессия не активна", 409)
            pending = session.pending_permissions.get(req)
            if not pending:
                raise AgentError("Запрос разрешения не найден или уже обработан", 404)
            adapter = self.adapters.get(session.agent_id)
            if not adapter:
                raise AgentError("Адаптер сессии не найден", 400)
            data = adapter.format_permission_response(dec, req, session.context)
            try:
                session.handle.write(data)
            except AgentError:
                raise
            except Exception as exc:
                raise AgentError(f"Не удалось ответить CLI: {exc}", 409)
            session.pending_permissions.pop(req, None)
            if req.startswith("raw-"):
                session.context.pop("raw_permission_active", None)
            new_status = "waiting_permission" if session.pending_permissions else "running"
            if session.status != new_status:
                session.status = new_status
            session.updated_at = _now()
            # Событие с решением добавляем всегда, даже если статус не изменился:
            # UI хранит решения по permission_request_id для нескольких запросов.
            self._append_event_locked(session, AgentEvent(
                "session_status_changed", session.id,
                {"status": session.status, "permission_request_id": req,
                 "decision": dec, "permission_mode": session.permission_mode}
            ))
            self._save_meta_locked(session)
            return {"ok": True, "decision": dec, "session": self._summary_locked(session)}

    def set_session_permission_mode(self, session_id, mode):
        """Сменить режим разрешений активной/исторической сессии.

        Для активной сессии новые запросы разрешений сразу обрабатываются по
        новому режиму; уже ожидающие запросы переоцениваются.
        """
        new_mode = perm_mod.normalize_mode(mode, None)
        if not new_mode:
            raise AgentError(
                "Неизвестный режим разрешений. Доступны: ask, deny_delete, "
                "confirm_all, allow_all.", 400
            )
        with self._lock:
            session = self._get_session_locked(session_id)
            if session.permission_mode == new_mode:
                return {"ok": True, "session": self._summary_locked(session)}
            session.permission_mode = new_mode
            session.updated_at = _now()
            self._append_event_locked(session, AgentEvent(
                "permission_mode_changed", session.id,
                {
                    "permission_mode": new_mode,
                    "permission_mode_label": perm_mod.mode_label(new_mode),
                },
            ))
            if session.is_active():
                self._auto_resolve_pending_locked(session)
            self._save_meta_locked(session)
            return {"ok": True, "session": self._summary_locked(session)}

    def permission_snapshot(self):
        with self._lock:
            return perm_mod.snapshot(list(self.adapters.keys()))

    def update_permission_settings(self, target, mode=None, agent_id=None, reset=False):
        t = str(target or "").strip().lower()
        try:
            if t in ("astra", "астра", "assistant", "ассистент"):
                if mode is None and not reset:
                    return {"ok": True, "target": "astra", "astra_mode": perm_mod.get_astra_mode(),
                            "label": perm_mod.mode_label(perm_mod.get_astra_mode())}
                new_mode = perm_mod.set_astra_mode(mode)
                return {"ok": True, "target": "astra", "astra_mode": new_mode,
                        "label": perm_mod.mode_label(new_mode)}
            if t in ("agents", "агенты", "default", "agents_default"):
                if mode is None and not reset:
                    m = perm_mod.get_agents_default_mode()
                    return {"ok": True, "target": "agents", "agents_default_mode": m,
                            "label": perm_mod.mode_label(m)}
                new_mode = perm_mod.set_agents_default_mode(mode)
                return {"ok": True, "target": "agents", "agents_default_mode": new_mode,
                        "label": perm_mod.mode_label(new_mode)}
            if t in ("agent", "агент"):
                aid = str(agent_id or "").strip()
                if not aid:
                    raise AgentError("Не указан агент", 400)
                if aid not in self.adapters:
                    raise AgentError(f"Агент {aid!r} не найден в конфиге", 404)
                if reset:
                    effective = perm_mod.set_agent_mode(aid, reset=True)
                    return {"ok": True, "target": "agent", "agent_id": aid,
                            "permission_mode": effective,
                            "label": perm_mod.mode_label(effective), "reset": True}
                if mode is None:
                    effective = perm_mod.get_agent_mode(
                        aid, self.adapters[aid].config.get("default_permission_mode") or "ask")
                    return {"ok": True, "target": "agent", "agent_id": aid,
                            "permission_mode": effective,
                            "label": perm_mod.mode_label(effective)}
                new_mode = perm_mod.set_agent_mode(aid, mode)
                return {"ok": True, "target": "agent", "agent_id": aid,
                        "permission_mode": new_mode,
                        "label": perm_mod.mode_label(new_mode)}
            raise AgentError("target должен быть astra, agents или agent", 400)
        except ValueError as exc:
            raise AgentError(str(exc), 400)

    def raw_log(self, session_id, tail_bytes=MAX_RAW_TAIL):
        with self._lock:
            session = self._get_session_locked(session_id)
            path = session._raw_path
            summary = self._summary_locked(session)
        try:
            size = os.path.getsize(path) if path and os.path.isfile(path) else 0
            tail_bytes = max(1024, min(MAX_RAW_TAIL, int(tail_bytes or MAX_RAW_TAIL)))
            truncated = size > tail_bytes
            if size:
                with open(path, "rb") as fh:
                    if truncated:
                        fh.seek(size - tail_bytes)
                    raw = fh.read(tail_bytes).decode("utf-8", "replace")
            else:
                raw = ""
        except Exception:
            size, truncated, raw = 0, False, ""
        return {
            "ok": True,
            "session_id": session_id,
            "raw_log": raw,
            "size": size,
            "truncated": truncated,
            "session": summary,
        }

    def shutdown(self):
        with self._lock:
            if self._shutdown_done:
                return
            self._shutdown_done = True
            handles = []
            for session in self.sessions.values():
                if session.is_active():
                    session.cancel_requested = True
                    session.cancel_reason = "server_shutdown"
                    handle = session.handle
                    self._finalize_locked(session, "cancelled", exit_code=None)
                    if handle is not None:
                        handles.append(handle)
        for handle in handles:
            try:
                handle.stop(grace=1.0)
            except Exception:
                pass
        deadline = time.monotonic() + 2.5
        for handle in handles:
            remaining = max(0.0, deadline - time.monotonic())
            try:
                handle.wait(timeout=remaining)
            except Exception:
                pass


# Удобные хелперы для server.py и тестов.
def create_manager(**kwargs):
    return AgentManager(**kwargs)


__all__ = [
    "AgentError", "AgentEvent", "AgentAdapter", "CodexAdapter", "ClaudeCodeAdapter",
    "OpenCodeAdapter", "GeminiCliAdapter", "MockAdapter", "GenericAdapter",
    "AgentManager", "AgentSession", "SecurityPolicy", "ProcessHandle",
    "EVENT_TYPES", "SESSION_STATUSES", "create_manager", "build_adapter",
    "redact_text", "keychain_available",
]
