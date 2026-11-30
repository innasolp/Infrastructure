import json
import locale
import os
from pathlib import Path
from typing import Any, Optional

LOCALES_DIR = Path(__file__).resolve().parent / "locales"
FALLBACK_LANG = "en"

_cache: dict[str, dict[str, Any]] = {}
_active_lang: Optional[str] = None


def _normalize_lang(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    # Превращаем "ru_RU.UTF-8" или "en-US" в "ru" / "en"
    code = raw.strip().replace("-", "_").split(".")[0].split("_")[0].lower()
    return code or None


def _load_locale_file(lang: str) -> dict[str, Any]:
    if lang in _cache:
        return _cache[lang]

    path = LOCALES_DIR / f"{lang}.json"
    if not path.exists():
        _cache[lang] = {}
        return _cache[lang]

    with path.open("r", encoding="utf-8") as f:
        _cache[lang] = json.load(f)
    return _cache[lang]


def _lookup(data: dict[str, Any], key: str) -> Optional[str]:
    node: Any = data
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node if isinstance(node, str) else None


def init_i18n(configured_lang: Optional[str] = None) -> str:
    """Определяет и фиксирует язык сессии (env -> agents.json -> локаль ОС -> fallback)."""
    global _active_lang
    env_lang = _normalize_lang(os.environ.get("DELEGATOR_LANG"))
    cfg_lang = _normalize_lang(configured_lang)
    sys_lang = _normalize_lang(locale.getlocale()[0])

    for candidate in (env_lang, cfg_lang, sys_lang, FALLBACK_LANG):
        if candidate and (LOCALES_DIR / f"{candidate}.json").exists():
            _active_lang = candidate
            return candidate

    _active_lang = FALLBACK_LANG
    return FALLBACK_LANG


def get_lang() -> str:
    return _active_lang or init_i18n()


def t(key: str, **kwargs: Any) -> str:
    """Возвращает локализованную строку по ключу 'section.name' с подстановкой параметров."""
    lang = get_lang()
    template = _lookup(_load_locale_file(lang), key)
    if template is None and lang != FALLBACK_LANG:
        template = _lookup(_load_locale_file(FALLBACK_LANG), key)
    if template is None:
        return key

    if kwargs:
        try:
            return template.format(**kwargs)
        except KeyError:
            return template
    return template