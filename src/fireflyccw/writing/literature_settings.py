"""Local literature preferences; credentials never enter frontend snapshots."""

import json
import os
import re
import tempfile
import threading
from pathlib import Path

from fireflyccw.api_profiles import DATA_ROOT, data_paths

LITERATURE_SETTINGS_PATH = DATA_ROOT / "literature-settings.json"
SOURCES = {"auto", "combined", "openalex", "semantic_scholar", "arxiv"}
DEFAULTS = {
    "version": 1,
    "enabled": True,
    "source": "auto",
    "openalex": {"api_key": ""},
    "semantic_scholar": {"api_key": ""},
    "crossref": {"mailto": ""},
    "easyscholar": {"secret_key": "", "auto_lookup": True},
}
_LOCKS_GUARD = threading.Lock()
_LOCKS = {}


def _path_lock(path):
    key = str(Path(path).expanduser().resolve())
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


def validate_key(value):
    if not isinstance(value, str) or any(ord(c) < 32 for c in value):
        raise ValueError("文献密钥必须为文本，且不能包含控制字符。")
    value = value.strip()
    if len(value) > 8192:
        raise ValueError("文献密钥最多 8192 字符。")
    return value


def validate_mailto(value):
    if not isinstance(value, str) or any(ord(c) < 32 for c in value):
        raise ValueError("请输入有效的 Crossref 联系邮箱。")
    value = value.strip()
    if value and (len(value) > 320 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value)):
        raise ValueError("请输入有效的 Crossref 联系邮箱。")
    return value


class LiteratureSettings:
    def __init__(self, path=None, environ=None):
        self.path = Path(path) if path is not None else data_paths(environ)[1] / "literature-settings.json"
        self.environ = os.environ if environ is None else environ
        self.data = self.updated(DEFAULTS, {})
        if self.path.exists():
            try:
                self.data = self.updated(DEFAULTS, json.loads(self.path.read_text(encoding="utf-8")))
            except (ValueError, TypeError):
                raise ValueError("本地文献配置无法读取，请检查 literature-settings.json。") from None
        else:
            source = self.environ.get("FIREFLY_LITERATURE_SOURCE", "")
            if isinstance(source, str) and source.strip().lower() in SOURCES:
                self.data["source"] = source.strip().lower()

    @staticmethod
    def updated(existing, payload):
        if not isinstance(payload, dict):
            raise ValueError("文献设置数据无效。")
        data = {**existing, **{name: dict(existing[name]) for name in
                              ("openalex", "semantic_scholar", "crossref")}}
        data["easyscholar"] = {**DEFAULTS["easyscholar"], **existing.get("easyscholar", {})}
        if "version" in payload and (type(payload["version"]) is not int or payload["version"] != 1):
            raise ValueError("文献配置版本无效。")
        if "enabled" in payload:
            if type(payload["enabled"]) is not bool:
                raise ValueError("文献检索开关必须为布尔值。")
            data["enabled"] = payload["enabled"]
        if "source" in payload:
            if not isinstance(payload["source"], str) or payload["source"] not in SOURCES:
                raise ValueError("文献源无效。")
            data["source"] = payload["source"]
        for provider in ("openalex", "semantic_scholar", "easyscholar"):
            if provider not in payload:
                continue
            form = payload[provider]
            if not isinstance(form, dict):
                raise ValueError("文献服务配置无效。")
            clear = form.get("clear_key", False)
            if type(clear) is not bool:
                raise ValueError("清除密钥标记必须为布尔值。")
            field = "secret_key" if provider == "easyscholar" else "api_key"
            key = validate_key(form.get(field, ""))
            if clear or key:
                data[provider][field] = "" if clear else key
            if provider == "easyscholar" and "auto_lookup" in form:
                if type(form["auto_lookup"]) is not bool:
                    raise ValueError("EasyScholar 自动查询开关必须为布尔值。")
                data[provider]["auto_lookup"] = form["auto_lookup"]
        if "crossref" in payload:
            form = payload["crossref"]
            if not isinstance(form, dict):
                raise ValueError("Crossref 配置无效。")
            if "mailto" in form:
                data["crossref"]["mailto"] = validate_mailto(form["mailto"])
        return data

    def effective_config(self, overrides=None):
        data = self.updated(self.data, {} if overrides is None else overrides)
        for provider in ("openalex", "semantic_scholar"):
            if not data[provider]["api_key"]:
                data[provider]["api_key"] = validate_key(self.environ.get(f"{provider.upper()}_API_KEY", ""))
        if not data["easyscholar"]["secret_key"]:
            data["easyscholar"]["secret_key"] = validate_key(self.environ.get("EASYSCHOLAR_SECRET_KEY", ""))
        if not data["crossref"]["mailto"]:
            try:
                data["crossref"]["mailto"] = validate_mailto(self.environ.get("CROSSREF_MAILTO", ""))
            except ValueError:
                pass
        return data

    def snapshot(self):
        config = self.effective_config()
        result = {field: config[field] for field in ("enabled", "source")}
        for provider in ("openalex", "semantic_scholar"):
            has_key = bool(config[provider]["api_key"])
            result[provider] = {
                "has_key": has_key,
                "key_source": "saved" if self.data[provider]["api_key"] else "env" if has_key else "none",
            }
        es_key = config["easyscholar"]["secret_key"]
        result["easyscholar"] = {
            "has_key": bool(es_key),
            "key_source": "saved" if self.data["easyscholar"]["secret_key"] else "env" if es_key else "none",
            "auto_lookup": bool(config["easyscholar"]["auto_lookup"]),
        }
        mailto = config["crossref"]["mailto"]
        result["crossref"] = {
            "mailto": mailto,
            "mailto_source": "saved" if self.data["crossref"]["mailto"] else "env" if mailto else "none",
        }
        return result

    def save(self, payload):
        with _path_lock(self.path):
            current = self.data
            if self.path.exists():
                try:
                    current = self.updated(DEFAULTS, json.loads(self.path.read_text(encoding="utf-8")))
                except (ValueError, TypeError):
                    raise ValueError("本地文献配置无法读取，请检查 literature-settings.json。") from None
            data = self.updated(current, payload)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, name = tempfile.mkstemp(prefix=".literature-settings-", dir=self.path.parent)
            temporary = Path(name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    json.dump(data, stream, ensure_ascii=False, indent=2)
                    stream.write("\n")
                os.replace(temporary, self.path)
            finally:
                temporary.unlink(missing_ok=True)
            self.data = data
