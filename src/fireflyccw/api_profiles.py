"""Saved API connections, model catalogs and per-mode model selections."""

import copy
import json
import os
import re
import sys
import tempfile
import uuid
from pathlib import Path


def data_paths(environ=None):
    """Return the application root and writable data directory."""
    environ = os.environ if environ is None else environ
    override = environ.get("FIREFLY_DATA_DIR")
    if isinstance(override, str) and override.strip():
        application_root = Path(override).expanduser()
    else:
        source_root = Path(__file__).resolve().parents[2]
        if (source_root / "pyproject.toml").is_file():
            application_root = source_root
        elif os.name == "nt":
            application_root = Path(
                environ.get("APPDATA")
                or Path.home() / "AppData" / "Roaming"
            ) / "FireFlyCCW"
        elif sys.platform == "darwin":
            application_root = Path.home() / "Library" / "Application Support" / "FireFlyCCW"
        else:
            application_root = Path(
                environ.get("XDG_STATE_HOME")
                or Path.home() / ".local" / "state"
            ) / "FireFlyCCW"
    return application_root, application_root / ".fireflycw"


PROJECT_ROOT, DATA_ROOT = data_paths()
PROFILE_PATH = DATA_ROOT / "api-settings.json"
DEFAULT_URLS = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
    "antigravity": "agy",
    "codex": "codex",
}
DEFAULT_CONTEXT_WINDOW = 128000
MAX_CONTEXT_WINDOW = 100000000
DEFAULT_IMAGE_MODELS = ("gpt-image-2", "gpt-image-1.5", "gpt-image-1", "dall-e-3")
_FAST_MODEL_TIERS = (
    (0, re.compile(r"(?:^|[-_/.@])flash(?:$|[-_/.@0-9])", re.I)),
    (1, re.compile(r"(?:^|[-_/.@])mini(?:$|[-_/.@0-9])", re.I)),
    (2, re.compile(r"(?:^|[-_/.@])lite(?:$|[-_/.@0-9])", re.I)),
    (3, re.compile(r"(?:^|[-_/.@])haiku(?:$|[-_/.@0-9])", re.I)),
)
_NON_FAST_MODEL = re.compile(
    r"(?:^|[-_/.@])(xhigh|high|thinking|reasoner|pro|opus|embed|embedding|rerank|whisper|tts|audio|image|vision|dall|sora|veo)(?:$|[-_/.@0-9])",
    re.I,
)


def _fast_model_rank(model_id: str) -> int | None:
    if not isinstance(model_id, str) or not model_id.strip():
        return None
    if _NON_FAST_MODEL.search(model_id):
        return None
    for rank, pattern in _FAST_MODEL_TIERS:
        if pattern.search(model_id):
            return rank
    return None


def connection_id(values):
    prefix = values["FIREFLY_PROVIDER"].upper()
    return (prefix, values[f"{prefix}_BASE_URL"].rstrip("/"), values[f"{prefix}_API_KEY"])


class ApiProfiles:
    def __init__(self, path=None, environ=None):
        self.path = Path(path) if path is not None else data_paths(environ)[1] / "api-settings.json"
        environ = os.environ if environ is None else environ
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                migrated = isinstance(data, dict) and data.get("version") in {1, 2}
                if migrated:
                    if data.get("version") == 1:
                        selections = data.pop("selections")
                        if not isinstance(selections, dict):
                            raise ValueError("Invalid selections")
                    else:
                        selection = data.pop("selection", None)
                        if selection is not None and not isinstance(selection, dict):
                            raise ValueError("Invalid selections")
                        selections = {"chat": selection, "writing": selection}
                    data["selections"] = {
                        "chat": selections.get("chat"),
                        "writing": selections.get("writing"),
                    }
                    if selections.get("companion") is not None:
                        data["selections"]["companion"] = selections["companion"]
                    if selections.get("code") is not None:
                        data["selections"]["code"] = selections["code"]
                    data["version"] = 3
                migrated_models = self.normalize_catalogs(data)
                self.validate(data)
            except (ValueError, KeyError, TypeError, AttributeError, IndexError) as error:
                raise ValueError("本地 API 配置无法读取，请检查 api-settings.json。") from error
            self.data = data
            if migrated or migrated_models:
                self.commit(data)
            return
        self.data = {"version": 3, "profiles": [], "selections": {"chat": None, "writing": None}}
        active = environ.get("FIREFLY_PROVIDER", "openai")
        for provider, default in DEFAULT_URLS.items():
            prefix = provider.upper()
            key = environ.get(f"{prefix}_API_KEY", "").strip()
            if not key:
                continue
            profile_id = uuid.uuid4().hex
            base = environ.get(f"{prefix}_BASE_URL", "").strip() or default
            values = {
                "FIREFLY_PROVIDER": provider, f"{prefix}_BASE_URL": base,
                f"{prefix}_API_KEY": key,
                "FIREFLY_OPENAI_SYSTEM_ROLE": environ.get("FIREFLY_OPENAI_SYSTEM_ROLE", "system"),
            }
            self.data["profiles"].append({
                "id": profile_id, "name": "原有 API" if provider == active else provider,
                "values": values, "models": [], "fetched_at": None,
            })
            if provider == active:
                model = (environ.get("FIREFLY_MODEL", "") or environ.get("FIREFLY_CHAT_MODEL", "")
                         or environ.get("FIREFLY_WRITING_MODEL", "")
                         or environ.get("FIREFLY_CODE_MODEL", ""))
                if model:
                    selection = {"profile_id": profile_id, "model": model}
                    self.data["selections"] = {"chat": selection, "writing": selection.copy()}
                if code_model := environ.get("FIREFLY_CODE_MODEL", ""):
                    self.data["selections"]["code"] = {"profile_id": profile_id, "model": code_model}
        self.commit(self.data)

    @classmethod
    def normalize_model(cls, model, *, source=None):
        if isinstance(model, str):
            model = {"id": model}
        if not isinstance(model, dict):
            raise ValueError("Invalid model catalog")
        model_id = model.get("id")
        if (not isinstance(model_id, str) or not model_id.strip() or len(model_id) > 8192
                or any(ord(char) < 32 for char in model_id)):
            raise ValueError("Invalid model ID")
        context = model.get("context_window")
        if context is not None and (
            isinstance(context, bool)
            or not isinstance(context, int)
            or not 1 <= context <= MAX_CONTEXT_WINDOW
        ):
            raise ValueError("Invalid context window")
        context_source = model.get("context_source") or source or (
            "unknown" if context is None else "manual"
        )
        if context_source not in {"api", "manual", "unknown"}:
            raise ValueError("Invalid context source")
        supports_vision = model.get("supports_vision")
        if supports_vision is not None and not isinstance(supports_vision, bool):
            raise ValueError("Invalid supports_vision")
        result = {
            "id": model_id.strip(),
            "context_window": context,
            "context_source": context_source,
        }
        if isinstance(supports_vision, bool):
            result["supports_vision"] = supports_vision
        outputs = model.get("output_modalities")
        if isinstance(outputs, (list, tuple)) and outputs:
            known = [kind for kind in ("text", "image", "audio", "video") if kind in outputs]
            if known:
                result["output_modalities"] = known
        source_name = model.get("image_source")
        if isinstance(source_name, str) and source_name.strip() and len(source_name) <= 64:
            result["image_source"] = source_name.strip()
        return result

    @classmethod
    def normalize_catalog(cls, models):
        if not isinstance(models, list):
            raise ValueError("模型列表无效。")
        normalized, seen = [], set()
        for model in models or []:
            item = cls.normalize_model(model)
            if item["id"] in seen:
                continue
            seen.add(item["id"])
            normalized.append(item)
        return sorted(normalized, key=lambda item: item["id"].lower())

    @classmethod
    def merge_catalog(cls, existing, incoming):
        old = {item["id"]: item for item in cls.normalize_catalog(existing or [])}
        incoming = cls.normalize_catalog(incoming)
        if not incoming:
            return list(old.values())
        merged = {}
        for item in incoming:
            previous = old.get(item["id"])
            outputs = item.get("output_modalities") or (previous or {}).get("output_modalities")
            image_source = item.get("image_source")
            incoming_vision = item.get("supports_vision")
            if previous and previous.get("context_source") == "manual":
                item = {
                    **previous,
                    **({"supports_vision": incoming_vision}
                       if isinstance(incoming_vision, bool) else {}),
                }
            elif previous and previous.get("context_window") and not item.get("context_window"):
                item = {
                    **previous,
                    **({"supports_vision": incoming_vision}
                       if isinstance(incoming_vision, bool) else {}),
                }
            elif (
                isinstance(previous, dict)
                and isinstance(previous.get("supports_vision"), bool)
                and not isinstance(incoming_vision, bool)
            ):
                item = {**item, "supports_vision": previous["supports_vision"]}
            if outputs:
                item["output_modalities"] = outputs
            if image_source:
                item["image_source"] = image_source
            merged[item["id"]] = item
        return sorted(merged.values(), key=lambda item: item["id"].lower())

    @classmethod
    def normalize_catalogs(cls, data):
        if not isinstance(data, dict):
            raise ValueError("Invalid profile format")
        profiles = data.get("profiles")
        if not isinstance(profiles, list):
            raise ValueError("Invalid profile format")
        migrated = False
        for profile in profiles:
            if not isinstance(profile, dict):
                raise ValueError("Invalid profile format")
            values = profile.get("values")
            if not isinstance(values, dict):
                raise ValueError("Invalid connection")
            if "models" in profile and not isinstance(profile["models"], list):
                raise ValueError("Invalid catalog")
            original = profile.get("models", [])
            normalized = cls.normalize_catalog(original)
            if normalized != original:
                profile["models"] = normalized
                migrated = True
        return migrated

    @classmethod
    def validate(cls, data):
        if (
            not isinstance(data, dict)
            or data.get("version") != 3
            or not isinstance(data.get("profiles"), list)
        ):
            raise ValueError("Invalid profile format")
        ids = set()
        for profile in data["profiles"]:
            if not isinstance(profile, dict):
                raise ValueError("Invalid profile format")
            if not isinstance(profile.get("id"), str) or profile["id"] in ids:
                raise ValueError("Invalid profile ID")
            ids.add(profile["id"])
            if not isinstance(profile.get("name"), str) or not profile["name"].strip():
                raise ValueError("Invalid profile name")
            values = profile.get("values")
            if not isinstance(values, dict) or not isinstance(values.get("FIREFLY_PROVIDER"), str):
                raise ValueError("Invalid connection")
            if values["FIREFLY_PROVIDER"] not in DEFAULT_URLS:
                raise ValueError("Invalid provider")
            try:
                connection = connection_id(values)
            except (KeyError, TypeError, AttributeError):
                raise ValueError("Invalid connection") from None
            if not all(isinstance(x, str) and x for x in connection):
                raise ValueError("Invalid connection")
            if not isinstance(profile.get("models"), list) or not all(
                isinstance(x, dict) and isinstance(x.get("id"), str)
                for x in profile["models"]
            ):
                raise ValueError("Invalid catalog")
            for model in profile["models"]:
                cls.normalize_model(model)
        selections = data.get("selections")
        if (
            not isinstance(selections, dict)
            or not {"chat", "writing"} <= set(selections)
            or not set(selections) <= {"chat", "writing", "code", "image", "companion", "fallback"}
        ):
            raise ValueError("Invalid selections")
        for selection in selections.values():
            if selection is not None and (
                not isinstance(selection, dict)
                or selection.get("profile_id") not in ids
                or not isinstance(selection.get("model"), str)
                or not selection["model"].strip()
            ):
                raise ValueError("Invalid selection")

    def commit(self, data):
        self.validate(data)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".api-settings-", dir=self.path.parent)
        temporary = Path(name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
            try:
                os.chmod(temporary, 0o600)
                os.chmod(self.path.parent, 0o700)
            except OSError:
                pass
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)
        self.data = copy.deepcopy(data)

    def profile(self, profile_id):
        return next((p for p in self.data["profiles"] if p["id"] == profile_id), None)

    def _vision_companion_fallback(self, selection):
        profile = self.profile(selection["profile_id"])
        entry = self.model_entry(selection["profile_id"], selection["model"])
        if not profile or entry.get("supports_vision") is not False:
            return selection
        candidates = [
            model for model in profile.get("models", [])
            if model.get("supports_vision") is True
        ]
        if not candidates:
            return selection
        best = sorted(
            candidates,
            key=lambda model: (
                _fast_model_rank(model["id"]) if _fast_model_rank(model["id"]) is not None else 99,
                model["id"].lower(),
            ),
        )[0]
        return {"profile_id": profile["id"], "model": best["id"]}

    def _model_selection(self, mode):
        selections = self.data["selections"]
        if mode == "companion":
            explicit = selections.get("companion")
            if explicit:
                return explicit
            fallback = selections.get("chat") or selections.get("writing")
            return self._vision_companion_fallback(fallback) if fallback else None
        if mode == "code":
            return selections.get("code") or selections.get("writing") or selections.get("chat")
        return selections.get(mode) or selections.get("chat") or selections.get("writing")

    def model_settings(self, mode="chat"):
        selection = self._model_selection(mode)
        if not selection:
            raise ValueError("请先选择 API 和模型。")
        profile = self.profile(selection["profile_id"])
        entry = self.model_entry(selection["profile_id"], selection["model"])
        result = {
            **profile["values"],
            "FIREFLY_MODEL": selection["model"],
            "FIREFLY_CONTEXT_WINDOW": str(
                entry.get("context_window") or DEFAULT_CONTEXT_WINDOW
            ),
        }
        if isinstance(entry.get("supports_vision"), bool):
            result["FIREFLY_SUPPORTS_VISION"] = "true" if entry["supports_vision"] else "false"
        return result

    def fallback_selection(self):
        return self.data["selections"].get("fallback")

    def fallback_model_settings(self, *, exclude_mode: str | None = None):
        selection = self.fallback_selection()
        if not selection:
            return None
        if exclude_mode:
            primary = self._model_selection(exclude_mode)
            if (
                primary
                and primary.get("profile_id") == selection.get("profile_id")
                and primary.get("model") == selection.get("model")
            ):
                return None
        profile = self.profile(selection["profile_id"])
        if not profile:
            return None
        entry = self.model_entry(selection["profile_id"], selection["model"])
        result = {
            **profile["values"],
            "FIREFLY_MODEL": selection["model"],
            "FIREFLY_CONTEXT_WINDOW": str(
                entry.get("context_window") or DEFAULT_CONTEXT_WINDOW
            ),
        }
        if isinstance(entry.get("supports_vision"), bool):
            result["FIREFLY_SUPPORTS_VISION"] = "true" if entry["supports_vision"] else "false"
        return result

    def fallback_label(self):
        selection = self.fallback_selection()
        if not selection:
            return ""
        profile = self.profile(selection["profile_id"])
        if not profile:
            return ""
        return f'{profile["name"]} · {selection["model"]}'

    def companion_selection(self):
        return self.data["selections"].get("companion")

    def effective_companion_selection(self):
        explicit = self.data["selections"].get("companion")
        if explicit:
            entry = self.model_entry(explicit["profile_id"], explicit["model"])
            supports_vision = entry.get("supports_vision")
            return explicit, False, supports_vision if isinstance(supports_vision, bool) else None
        fallback = (
            self.data["selections"].get("chat")
            or self.data["selections"].get("writing")
        )
        if not fallback:
            return None, False, None
        selection = self._vision_companion_fallback(fallback)
        entry = self.model_entry(selection["profile_id"], selection["model"])
        supports_vision = entry.get("supports_vision")
        return (
            selection,
            selection != fallback,
            supports_vision if isinstance(supports_vision, bool) else None,
        )

    def fast_translation_settings(self, mode="chat"):
        selection = self._model_selection(mode)
        if not selection:
            return None
        active_model = selection["model"]
        if _fast_model_rank(active_model) is not None:
            return None
        profile = self.profile(selection["profile_id"])
        if not profile:
            return None
        candidates = []
        for entry in profile.get("models", []):
            model_id = entry.get("id", "")
            if not model_id or model_id == active_model:
                continue
            rank = _fast_model_rank(model_id)
            if rank is not None:
                candidates.append((rank, model_id.lower(), entry))
        if not candidates:
            return None
        candidates.sort(key=lambda item: (item[0], item[1]))
        best = candidates[0][2]
        return {
            **profile["values"],
            "FIREFLY_MODEL": best["id"],
            "FIREFLY_CONTEXT_WINDOW": str(
                best.get("context_window") or DEFAULT_CONTEXT_WINDOW
            ),
        }

    def model_entry(self, profile_id, model_id):
        profile = self.profile(profile_id)
        if profile:
            for model in profile["models"]:
                if model["id"] == model_id:
                    return model
        return {"id": model_id, "context_window": None, "context_source": "unknown"}

    def model_context(self, mode="chat"):
        selection = self._model_selection(mode)
        if not selection:
            return None
        return self.model_entry(selection["profile_id"], selection["model"])["context_window"]

    def model_label(self, mode="chat"):
        selection = self._model_selection(mode)
        if not selection:
            return "选择模型"
        return f'{self.profile(selection["profile_id"])["name"]} · {selection["model"]}'

    def default_image_selection(self):
        ordered = []
        seen_ids = set()
        for mode in ("chat", "writing", "code"):
            sel = self.data["selections"].get(mode)
            if sel and sel["profile_id"] not in seen_ids:
                prof = self.profile(sel["profile_id"])
                if prof:
                    ordered.append(prof)
                    seen_ids.add(prof["id"])
        for prof in self.data["profiles"]:
            if prof["id"] not in seen_ids:
                ordered.append(prof)
                seen_ids.add(prof["id"])
        for preferred in DEFAULT_IMAGE_MODELS:
            for prof in ordered:
                if prof["values"].get("FIREFLY_PROVIDER") != "openai":
                    continue
                for entry in prof.get("models", []):
                    if entry.get("id", "").lower() == preferred:
                        return {"profile_id": prof["id"], "model": entry["id"]}
        for prof in ordered:
            if prof["values"].get("FIREFLY_PROVIDER") != "antigravity":
                continue
            for entry in prof.get("models", []):
                if entry.get("id", "").lower() == "nano-banana-2" or "image" in (entry.get("output_modalities") or ()):
                    return {"profile_id": prof["id"], "model": entry["id"]}
        return None

    def image_selection(self):
        return self.data["selections"].get("image") or self.default_image_selection()

    def image_model_settings(self):
        selection = self.image_selection()
        if not selection:
            return None
        profile = self.profile(selection["profile_id"])
        if not profile:
            return None
        return {
            **profile["values"],
            "FIREFLY_MODEL": selection["model"],
        }

    def snapshot(self):
        profiles = []
        for profile in self.data["profiles"]:
            values = profile["values"]
            provider = values["FIREFLY_PROVIDER"]
            profiles.append({
                "id": profile["id"], "name": profile["name"], "provider": provider,
                "base_url": values[f"{provider.upper()}_BASE_URL"],
                "has_key": True if provider in {"antigravity", "codex"} else bool(values[f"{provider.upper()}_API_KEY"]),
                "system_role": values.get("FIREFLY_OPENAI_SYSTEM_ROLE", "system"),
                "models": copy.deepcopy(profile["models"]), "fetched_at": profile.get("fetched_at"),
            })
        selections = copy.deepcopy(self.data["selections"])
        selections.setdefault("code", None)
        selections.setdefault("fallback", None)
        if "image" not in selections:
            default_image = self.default_image_selection()
            if default_image is not None:
                selections["image"] = default_image
        return {"profiles": profiles, "selections": selections}
