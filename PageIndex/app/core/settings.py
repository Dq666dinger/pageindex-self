from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = PROJECT_ROOT / "config"
DEFAULT_CONFIG_PATH = CONFIG_DIR / "appsettings.yaml"
ENV_FILE_PATH = CONFIG_DIR / ".env"


def _deep_get(data: dict[str, Any], path: list[str], default: Any) -> Any:
    current: Any = data
    for key in path:
        if not isinstance(current, dict) or key not in current:
            return default
        current = current[key]
    return current


def _parse_bool(value: str | None, default: bool) -> bool:
    """解析布尔值环境变量，支持 true/false/1/0/yes/no/on/off"""
    if value is None or value == "":
        return default
    return value.lower() in ("true", "1", "yes", "on")


@dataclass(slots=True)
class Settings:
    app_name: str
    environment: str
    api_host: str
    api_port: int
    sqlite_path: Path
    pageindex_upstream_path: Path
    pageindex_workspace_path: Path
    api_base: str
    api_key: str
    index_model: str
    select_model: str
    qa_model: str
    log_level: str
    logs_path: Path
    # P0 性能优化配置
    ingest_async_enabled: bool
    ingest_max_concurrent: int
    search_cache_enabled: bool
    search_cache_ttl_seconds: int
    search_cache_prompt_version: str
    llm_timeout_seconds: int
    slow_search_threshold_ms: int


def load_settings(config_path: Path = DEFAULT_CONFIG_PATH) -> Settings:
    load_dotenv(ENV_FILE_PATH, override=False)

    with open(config_path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}

    app_name = os.getenv("APP_NAME", _deep_get(raw, ["app", "name"], "PageIndex Local KB Service"))
    environment = os.getenv("ENVIRONMENT") or os.getenv("APP_ENV", _deep_get(raw, ["app", "environment"], "dev"))
    api_host = os.getenv("API_HOST", _deep_get(raw, ["api", "host"], "127.0.0.1"))
    api_port = int(os.getenv("API_PORT", _deep_get(raw, ["api", "port"], 8011)))

    sqlite_rel = Path(os.getenv("SQLITE_PATH", _deep_get(raw, ["storage", "sqlite_path"], "data/db/pageindex_local.sqlite3")))
    upstream_rel = Path(
        os.getenv("PAGEINDEX_UPSTREAM_PATH", _deep_get(raw, ["pageindex", "upstream_path"], "PageIndex"))
    )
    workspace_rel = Path(
        os.getenv("PAGEINDEX_WORKSPACE_PATH", _deep_get(raw, ["pageindex", "workspace_path"], "data/pageindex_workspace"))
    )
    logs_rel = Path(os.getenv("LOGS_PATH", _deep_get(raw, ["logging", "logs_path"], "data/logs")))

    # LLM config — 内网统一 API Base，不同模型名
    api_base = os.getenv("API_BASE", _deep_get(raw, ["llm", "api_base"], ""))
    api_key = os.getenv("API_KEY", _deep_get(raw, ["llm", "api_key"], ""))
    index_model = os.getenv("INDEX_MODEL", _deep_get(raw, ["llm", "index_model"], "openai/your-local-model"))
    select_model = os.getenv("SELECT_MODEL", _deep_get(raw, ["llm", "select_model"], "openai/your-local-model"))
    qa_model = os.getenv("QA_MODEL", _deep_get(raw, ["llm", "qa_model"], "openai/your-local-model"))

    log_level = os.getenv("LOG_LEVEL", _deep_get(raw, ["logging", "level"], "INFO"))

    # P0 性能优化配置
    ingest_async_enabled = _parse_bool(
        os.getenv("INGEST_ASYNC_ENABLED"),
        _deep_get(raw, ["performance", "ingest_async_enabled"], True),
    )
    ingest_max_concurrent = int(
        os.getenv("INGEST_MAX_CONCURRENT", _deep_get(raw, ["performance", "ingest_max_concurrent"], 1))
    )
    search_cache_enabled = _parse_bool(
        os.getenv("SEARCH_CACHE_ENABLED"),
        _deep_get(raw, ["performance", "search_cache_enabled"], True),
    )
    search_cache_ttl_seconds = int(
        os.getenv("SEARCH_CACHE_TTL_SECONDS", _deep_get(raw, ["performance", "search_cache_ttl_seconds"], 86400))
    )
    search_cache_prompt_version = os.getenv(
        "SEARCH_CACHE_PROMPT_VERSION", _deep_get(raw, ["performance", "search_cache_prompt_version"], "search-v1")
    )
    llm_timeout_seconds = int(
        os.getenv("LLM_TIMEOUT_SECONDS", _deep_get(raw, ["performance", "llm_timeout_seconds"], 30))
    )
    slow_search_threshold_ms = int(
        os.getenv("SLOW_SEARCH_THRESHOLD_MS", _deep_get(raw, ["performance", "slow_search_threshold_ms"], 5000))
    )

    return Settings(
        app_name=app_name,
        environment=environment,
        api_host=api_host,
        api_port=api_port,
        sqlite_path=(PROJECT_ROOT / sqlite_rel).resolve(),
        pageindex_upstream_path=(PROJECT_ROOT / upstream_rel).resolve(),
        pageindex_workspace_path=(PROJECT_ROOT / workspace_rel).resolve(),
        api_base=api_base,
        api_key=api_key,
        index_model=index_model,
        select_model=select_model,
        qa_model=qa_model,
        log_level=log_level,
        logs_path=(PROJECT_ROOT / logs_rel).resolve(),
        ingest_async_enabled=ingest_async_enabled,
        ingest_max_concurrent=ingest_max_concurrent,
        search_cache_enabled=search_cache_enabled,
        search_cache_ttl_seconds=search_cache_ttl_seconds,
        search_cache_prompt_version=search_cache_prompt_version,
        llm_timeout_seconds=llm_timeout_seconds,
        slow_search_threshold_ms=slow_search_threshold_ms,
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()
