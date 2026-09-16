"""Persistent storage for the canonical configuration document."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from .schema import Config, ConfigError, deserialize_config, serialize_config

DEFAULT_CONFIG_PATH: Final = Path.home() / ".config" / "openrazer-synapse" / "config.json"


class ConfigStorageError(ConfigError):
    """A canonical configuration could not be safely read or written."""


class ConfigNotFoundError(ConfigStorageError):
    """The requested canonical configuration file does not exist."""


def _atomic_write(path: Path, payload: bytes) -> None:
    """Replace ``path`` atomically with durable file contents."""

    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as temporary_file:
            temporary_file.write(payload)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        os.replace(temporary_path, path)
        try:
            directory_descriptor = os.open(path.parent, os.O_RDONLY)
        except OSError:
            directory_descriptor = None
        if directory_descriptor is not None:
            try:
                os.fsync(directory_descriptor)
            finally:
                os.close(directory_descriptor)
    finally:
        try:
            temporary_path.unlink()
        except FileNotFoundError:
            pass


@dataclass(frozen=True, slots=True)
class ConfigStore:
    """Read and atomically persist one canonical configuration path."""

    path: Path = DEFAULT_CONFIG_PATH

    def __post_init__(self) -> None:
        object.__setattr__(self, "path", Path(self.path))

    @property
    def backup_path(self) -> Path:
        """Return the adjacent backup path used before an overwrite."""

        return self.path.with_suffix(f"{self.path.suffix}.bak")

    def load(self) -> Config:
        """Read only: parse the stored configuration without rewriting it."""

        try:
            payload = self.path.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise ConfigNotFoundError(
                f"configuration file does not exist: {self.path}"
            ) from exc
        except (OSError, UnicodeError) as exc:
            raise ConfigStorageError(
                f"unable to read configuration file {self.path}: {exc}"
            ) from exc
        return deserialize_config(payload)

    def save(self, config: Config) -> None:
        """Create a backup of an existing file, then atomically replace it."""

        try:
            payload = f"{serialize_config(config)}\n".encode("utf-8")
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                previous_payload = self.path.read_bytes()
            except FileNotFoundError:
                previous_payload = None
            if previous_payload is not None:
                _atomic_write(self.backup_path, previous_payload)
            _atomic_write(self.path, payload)
        except ConfigError:
            raise
        except (OSError, UnicodeError) as exc:
            raise ConfigStorageError(
                f"unable to write configuration file {self.path}: {exc}"
            ) from exc


def load_config(path: Path | str = DEFAULT_CONFIG_PATH) -> Config:
    """Load a canonical configuration without changing the file."""

    return ConfigStore(Path(path)).load()


def save_config(config: Config, path: Path | str = DEFAULT_CONFIG_PATH) -> None:
    """Atomically save a canonical configuration at ``path``."""

    ConfigStore(Path(path)).save(config)


__all__ = [
    "DEFAULT_CONFIG_PATH",
    "ConfigNotFoundError",
    "ConfigStorageError",
    "ConfigStore",
    "load_config",
    "save_config",
]