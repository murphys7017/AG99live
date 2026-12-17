"""AstrBot filesystem paths exposed to the adapter composition root."""

from __future__ import annotations

from pathlib import Path

from astrbot.core.utils.astrbot_path import get_astrbot_config_path
from astrbot.core.utils.astrbot_path import get_astrbot_temp_path


def get_astrbot_config_dir() -> Path:
    return Path(get_astrbot_config_path())


def get_astrbot_temp_dir() -> Path:
    return Path(get_astrbot_temp_path())


__all__ = ["get_astrbot_config_dir", "get_astrbot_temp_dir"]
