from __future__ import annotations

import logging
import logging.config
from pathlib import Path

import yaml

from app.core.settings import CONFIG_DIR, get_settings


def configure_logging() -> None:
    settings = get_settings()
    settings.logs_path.mkdir(parents=True, exist_ok=True)

    config_path = CONFIG_DIR / "logging.yaml"
    with open(config_path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}

    file_handler = config.get("handlers", {}).get("file")
    if file_handler:
        file_handler["filename"] = str(settings.logs_path / "service.log")

    logging.config.dictConfig(config)
    logging.getLogger(__name__).info("Logging configured.")
