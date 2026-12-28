"""Configuration loading, .env resolution, and persistence."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import tomllib
from pathlib import Path
from typing import Any

from papers_studio.config.schema import MIN_CONTEXT_WINDOW, MIN_MAX_TOKENS, AppConfig, ModelProfile, ReaderPreferences, default_model_profiles


def _toml_value(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, str):
        return json.dumps(val, ensure_ascii=False)
    if isinstance(val, list):
        return "[" + ", ".join(_toml_value(item) for item in val) + "]"
    return json.dumps(str(val), ensure_ascii=False)


def _dump_toml(data: dict[str, Any]) -> str:
    lines: list[str] = []

    def _emit_table(prefix: list[str], table: dict[str, Any]) -> None:
        scalars = [(k, v) for k, v in table.items() if not isinstance(v, dict)]
        subtables = [(k, v) for k, v in table.items() if isinstance(v, dict)]
        if prefix and scalars:
            lines.append(f"[{'.'.join(prefix)}]")
        for k, v in scalars:
            lines.append(f"{k} = {_toml_value(v)}")
        if scalars:
            lines.append("")
        for k, v in subtables:
            _emit_table([*prefix, k], v)

    _emit_table([], data)
    return "\n".join(lines).rstrip() + "\n"

DEFAULT_HOME = Path("~/.PapersStudio").expanduser()
CONFIG_ENV_VAR = "PAPERS_STUDIO_CONFIG"
HOME_ENV_VAR = "PAPERS_STUDIO_HOME"


def _load_dotenv_file(path: Path) -> None:
    """Load key=value pairs into os.environ without overriding already-set variables."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ and value:
            os.environ[key] = value


class ConfigManager:
    """Thread-safe unified configuration manager."""

    def __init__(self, config_path: Path | None = None, home_dir: Path | None = None) -> None:
        env_home = os.environ.get(HOME_ENV_VAR)
        self.home_dir = Path(home_dir or env_home or DEFAULT_HOME).expanduser()
        env_cfg = os.environ.get(CONFIG_ENV_VAR)
        self.config_path = Path(config_path or env_cfg or (self.home_dir / "config.toml")).expanduser()
        self._lock = threading.RLock()
        self._config = self._load_or_init()

    def _load_or_init(self) -> AppConfig:
        self.home_dir.mkdir(parents=True, exist_ok=True)
        _load_dotenv_file(Path.cwd() / ".env")
        _load_dotenv_file(self.home_dir / ".env")

        if not self.config_path.exists():
            cfg = AppConfig(data_dir=str(self.home_dir / "data"))
            self._write_toml(cfg)
            return cfg

        raw = tomllib.loads(self.config_path.read_text(encoding="utf-8"))
        # Ensure built-in default profiles exist if user omitted them, while keeping user overrides.
        defaults = default_model_profiles()
        raw_models = raw.get("models", {})
        merged_models: dict[str, Any] = {k: v.model_dump() for k, v in defaults.items()}
        for k, v in raw_models.items():
            # Upgrade legacy profiles without reducing larger custom budgets.
            for key, minimum in (("context_window", MIN_CONTEXT_WINDOW), ("max_tokens", MIN_MAX_TOKENS)):
                if isinstance(v.get(key), int) and v[key] < minimum:
                    v[key] = minimum
            merged_models[k] = v
        raw["models"] = merged_models
        return AppConfig.model_validate(raw)

    def _write_toml(self, cfg: AppConfig) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        payload = cfg.model_dump(mode="json")
        file = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.config_path.parent, delete=False)
        staged = Path(file.name)
        try:
            with file:
                file.write(_dump_toml(payload))
            staged.replace(self.config_path)
        finally:
            staged.unlink(missing_ok=True)

    @property
    def config(self) -> AppConfig:
        with self._lock:
            return self._config

    @property
    def data_dir(self) -> Path:
        path = Path(self.config.data_dir).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        return path

    def reload(self) -> AppConfig:
        with self._lock:
            self._config = self._load_or_init()
            return self._config

    def save(self, new_config: AppConfig) -> AppConfig:
        with self._lock:
            self._write_toml(new_config)
            self._config = new_config
            return self._config

    def set_active_model(self, model_id: str) -> AppConfig:
        with self._lock:
            if model_id not in self._config.models:
                raise KeyError(f"Unknown model profile: {model_id}")
            updated = self._config.model_copy(update={"active_model": model_id})
            return self.save(updated)

    def upsert_model(self, profile: ModelProfile, *, set_active: bool = False) -> AppConfig:
        with self._lock:
            models = dict(self._config.models)
            models[profile.id] = profile
            updates: dict[str, Any] = {"models": models}
            if set_active:
                updates["active_model"] = profile.id
            updated = self._config.model_copy(update=updates)
            return self.save(updated)

    def set_env_secret(self, env_name: str, value: str) -> None:
        """Set an API key in the current process env and persist it to ~/.PapersStudio/.env."""
        env_name = env_name.strip()
        value = value.strip()
        if not env_name or not value:
            return
        with self._lock:
            os.environ[env_name] = value
            dotenv_path = self.home_dir / ".env"
            lines: list[str] = []
            replaced = False
            if dotenv_path.is_file():
                for raw in dotenv_path.read_text(encoding="utf-8").splitlines():
                    stripped = raw.strip()
                    if stripped and not stripped.startswith("#") and "=" in stripped:
                        k, _ = stripped.split("=", 1)
                        if k.strip() == env_name:
                            lines.append(f"{env_name}={value}")
                            replaced = True
                            continue
                    lines.append(raw)
            if not replaced:
                lines.append(f"{env_name}={value}")
            dotenv_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")

    @staticmethod
    def has_api_key(profile: ModelProfile) -> bool:
        """Return True if the profile needs no key or has a key available."""
        if profile.api_key.strip():
            return True
        if not profile.api_key_env.strip():
            return True
        if profile.api_key_env.strip().startswith("sk-"):
            return True
        return bool(os.environ.get(profile.api_key_env.strip(), "").strip())

    def update_reader_preferences(
        self,
        *,
        add_focus: list[str],
        remove_focus: list[str],
        add_excluded: list[str],
        remove_excluded: list[str],
        add_notes: list[str],
        remove_notes: list[str],
        download_directory: str | None,
    ) -> ReaderPreferences:
        additions = ReaderPreferences(focus_topics=add_focus, excluded_topics=add_excluded, reading_notes=add_notes)
        removals = ReaderPreferences(focus_topics=remove_focus, excluded_topics=remove_excluded, reading_notes=remove_notes)
        with self._lock:
            current = self._config.reader_preferences
            excluded_from_focus = {topic.casefold() for topic in [*removals.focus_topics, *additions.excluded_topics]}
            excluded_from_excluded = {topic.casefold() for topic in [*removals.excluded_topics, *additions.focus_topics]}
            removed_notes = {note.casefold() for note in removals.reading_notes}
            patch = {
                "reading_notes": [
                    note for note in [*current.reading_notes, *additions.reading_notes]
                    if note.casefold() not in removed_notes
                ],
                "focus_topics": [
                    topic for topic in [*current.focus_topics, *additions.focus_topics]
                    if topic.casefold() not in excluded_from_focus
                ],
                "excluded_topics": [
                    topic for topic in [*current.excluded_topics, *additions.excluded_topics]
                    if topic.casefold() not in excluded_from_excluded
                ],
            }
            if download_directory is not None:
                patch["download_directory"] = download_directory
            return self.update_partial({"reader_preferences": patch}).reader_preferences

    def update_partial(self, patch: dict[str, Any]) -> AppConfig:
        with self._lock:
            merged = self._config.model_dump()
            for key, value in patch.items():
                if isinstance(value, dict) and isinstance(merged.get(key), dict):
                    merged[key] = {**merged[key], **value}
                else:
                    merged[key] = value
            updated = AppConfig.model_validate(merged)
            for field in ("active_model", "vision_model", "digest_model"):
                if field in patch:
                    model_id = getattr(updated, field)
                    if (model_id or field == "active_model") and model_id not in updated.models:
                        raise ValueError(f"Unknown model profile for {field}: {model_id}")
            return self.save(updated)
