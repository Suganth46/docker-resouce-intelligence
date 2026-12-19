"""Configuration loading and validation for DRI agent."""

import asyncio
from fnmatch import fnmatchcase
from urllib.parse import urlsplit
from pathlib import Path
from typing import Dict, Any, Optional, List, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator
import yaml
import os
import re

from .core.log_parser import DEFAULT_CRASH, DEFAULT_ERRORS

from .utils.logger import get_logger

logger = get_logger("config")


POLICY_METRICS = {
    "log_new_templates_5m": "log_new_templates_5m",
    "log_errors_1m": "log_errors_1m",
    "log_errors_5m": "log_errors_5m",
    "log_warnings_5m": "log_warnings_5m",
    "log_crash_signals_5m": "log_crash_signals_5m",
    "cpu": "cpu_percent",
    "cpu_5m": "cpu_percent_5m",
    "cpu_15m": "cpu_percent_15m",
    "cpu_60m": "cpu_percent_60m",
    "memory": "memory_percent",
    "memory_5m": "memory_percent_5m",
    "memory_15m": "memory_percent_15m",
    "memory_60m": "memory_percent_60m",
    "growth_rate_1m": "memory_growth_rate_1m",
    "memory_growth_rate_1m": "memory_growth_rate_1m",
    "growth_rate_5m": "memory_growth_rate_5m",
    "memory_growth_rate_5m": "memory_growth_rate_5m",
}


class ConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class ThresholdRule(ConfigModel):
    """Threshold rule for policy evaluation."""
    metric: str
    operator: str  # ">", "<", ">="
    value: float
    duration_seconds: int = 60  # How long before triggering
    action: str  # "warning", "throttle", "isolate", "restart"

    @field_validator("metric")
    @classmethod
    def validate_metric(cls, value: str) -> str:
        if value not in POLICY_METRICS:
            raise ValueError(f"Unknown policy metric {value!r}. Valid metrics: {', '.join(POLICY_METRICS)}")
        return value

    @field_validator("operator")
    @classmethod
    def validate_operator(cls, v: str) -> str:
        if v not in [">", "<", ">=", "<=", "=="]:
            raise ValueError(f"Invalid operator: {v}")
        return v

    @field_validator("action")
    @classmethod
    def validate_action(cls, v: str) -> str:
        if v not in ["warning", "throttle", "isolate", "restart", "webhook"]:
            raise ValueError(f"Invalid action: {v}")
        return v


class ContainerPolicy(ConfigModel):
    """Policy for a container or image."""
    name: str
    mode: Optional[Literal["dry_run", "approval", "enforce"]] = None
    selector: Dict[Literal["image", "container_id"], str] = Field(default_factory=dict)
    rules: List[ThresholdRule] = Field(default_factory=list)
    enabled: bool = True

    @field_validator("selector")
    @classmethod
    def validate_selector(cls, selector):
        if any(not value.strip() for value in selector.values()):
            raise ValueError("Selector values must be nonempty")
        if "image" in selector:
            try:
                re.compile(selector["image"])
            except re.error as exc:
                raise ValueError(f"Invalid image selector regex: {exc}") from exc
        return selector

    def matches(self, container_id: str, image: str) -> bool:
        if "container_id" in self.selector and self.selector["container_id"] != container_id:
            return False
        if "image" in self.selector:
            return bool(image and re.search(self.selector["image"], image))
        return True


def throttle_resource(metric: str) -> Optional[str]:
    if metric in ("cpu", "cpu_5m", "cpu_15m", "cpu_60m"):
        return "cpu"
    if metric in ("memory", "memory_5m", "memory_15m", "memory_60m", "growth_rate_1m",
                  "growth_rate_5m", "memory_growth_rate_1m", "memory_growth_rate_5m"):
        return "memory"
    return None


class ThrottleConfig(ConfigModel):
    """CPU/Memory throttling configuration."""
    cpu_shares: Optional[int] = None
    cpu_quota: Optional[int] = None  # microseconds
    memory_limit: Optional[str] = None  # e.g., "512m"
    memory_reservation: Optional[str] = None


class ActionConfig(ConfigModel):
    """Configuration for actions."""
    throttle: ThrottleConfig = Field(default_factory=ThrottleConfig)
    isolate_cpuset: Optional[str] = None  # e.g., "0-1"
    webhook_url: Optional[str] = None
    restart_grace_period: int = 30  # seconds


class StorageConfig(ConfigModel):
    """Storage backend configuration."""
    backend: str = "sqlite"
    
    sqlite_path: str = "/var/lib/dri/metrics.db"
    # Must be >= recommender lookback_days * 24; default matches 7-day lookback.
    retention_hours: int = 168

    # TimescaleDB (optional alternative backend — Phase 6 spike)
    # Enable by setting backend: "timescaledb" and providing a DSN.
    # The example DSN requires psycopg2 in the agent environment.
    #
    # Example DSN: "postgresql+psycopg2://dri:secret@timescaledb:5432/dri"
    timescaledb_url: Optional[str] = None

    @field_validator("backend")
    @classmethod
    def validate_backend(cls, v: str) -> str:
        if v not in ["sqlite", "timescaledb"]:
            raise ValueError(f"Invalid storage backend: {v}")
        return v


class APIConfig(ConfigModel):
    """HTTP API configuration."""
    host: str = "127.0.0.1"
    port: int = 8000
    enable_cors: bool = True
    allowed_origins: List[str] = Field(default_factory=lambda: ["http://localhost:5173"])
    prometheus_metrics: bool = True
    api_key: Optional[str] = None

    @field_validator("port")
    @classmethod
    def valid_port(cls, value):
        if not 1 <= value <= 65535:
            raise ValueError("Invalid API port")
        return value


class LLMConfig(ConfigModel):
    enabled: bool = False
    provider: Literal["ollama"] = "ollama"
    base_url: str = "http://ollama:11434"
    model: str = Field("qwen2.5:1.5b", min_length=1)
    timeout_seconds: int = Field(60, gt=0)
    max_input_chars: int = Field(1500, gt=0)
    max_output_tokens: int = Field(200, gt=0)
    num_ctx: int = Field(2048, gt=0)
    temperature: float = Field(0.0, ge=0)
    cache_minutes: int = Field(10, gt=0)
    queue_size: int = Field(20, gt=0)
    probe_interval_seconds: int = Field(30, gt=0)

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("base_url must be an HTTP(S) URL with a host")
        return value


class LogConfig(ConfigModel):
    llm: LLMConfig = Field(default_factory=LLMConfig)
    memory_growth_pct: float = Field(5, gt=0)
    cpu_saturation_pct: float = Field(100, gt=0)
    surge_warmup_minutes: int = Field(30, ge=0)
    warmup_minutes: int = Field(10, ge=0)
    enabled: bool = True
    retention_hours: int = Field(24, gt=0)
    max_line_length: int = Field(1000, gt=0)
    max_lines_per_second: int = Field(200, gt=0)
    flush_interval_seconds: float = Field(2.0, gt=0)
    flush_batch_size: int = Field(200, gt=0)
    discover_interval_seconds: int = Field(15, gt=0)
    max_followed_containers: int = Field(50, gt=0)
    error_patterns: List[str] = Field(default_factory=lambda: list(DEFAULT_ERRORS))
    crash_patterns: List[str] = Field(default_factory=lambda: list(DEFAULT_CRASH))

    @field_validator("error_patterns", "crash_patterns")
    @classmethod
    def validate_patterns(cls, patterns: List[str]) -> List[str]:
        for pattern in patterns:
            try:
                re.compile(pattern, re.I)
            except re.error as exc:
                raise ValueError(f"Invalid log regex {pattern!r}: {exc}") from exc
        return patterns


class RecommenderConfig(ConfigModel):
    """Configurable thresholds for long-term memory trend confidence."""
    leak_slope_threshold_pct_per_hour: float = Field(0.5, ge=0.0)
    trend_min_elapsed_minutes: float = Field(30.0, ge=0.0)
    trend_min_distinct_samples: int = Field(20, ge=2)
    trend_required_growing_windows: int = Field(3, ge=1)
    trend_window_width_minutes: int = Field(10, ge=1)


class DRIConfig(ConfigModel):
    """Main DRI configuration."""
    model_config = ConfigDict(hide_input_in_errors=True)
    log_level: str = "INFO"
    mode: Literal["dry_run", "approval", "enforce"] = "dry_run"
    approval_seconds: int = Field(300, gt=0)
    observation_seconds: int = Field(300, gt=0)
    log_json: bool = False
    log_file: Optional[str] = None

    collector_interval: int = 5  # seconds
    aggregator_interval: int = 10  # seconds
    policy_check_interval: int = 10  # seconds
    # How often (seconds) the background worker recomputes and caches
    # recommendations and forecasts for all known containers.
    recommendation_cache_interval: int = 3600  # 1 hour
    # How often (seconds) to poll all containers (incl. stopped) to detect
    # status transitions.  15 s is a good balance between responsiveness and
    # Docker API overhead.
    container_status_interval: int = 15  # seconds
    # How many minutes after a container stops before its metrics window is
    # evicted from the in-memory aggregator.  Keeping it at 5 min lets the
    # dashboard show recent history briefly without lingering for 24 h.
    container_status_cleanup_minutes: int = 5

    logs: LogConfig = Field(default_factory=LogConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    api: APIConfig = Field(default_factory=APIConfig)
    actions: ActionConfig = Field(default_factory=ActionConfig)
    recommender: RecommenderConfig = Field(default_factory=RecommenderConfig)

    # Alert re-notify: once an alert fires for a violation episode, suppress
    # repeat alerts for this many seconds (unless the breach clears and restarts).
    # Default 300 s (5 min). Set to 0 to disable de-duplication.
    alert_renotify_seconds: int = 300

    # Global and per-container policies
    policy_exclude_names: List[str] = Field(default_factory=lambda: ["dri-*"])

    def excludes_name(self, name: str) -> bool:
        return any(fnmatchcase(name, pattern) for pattern in self.policy_exclude_names)

    global_policy: ContainerPolicy = Field(default_factory=lambda: ContainerPolicy(name="global"))
    container_policies: List[ContainerPolicy] = Field(default_factory=list)

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, v: str) -> str:
        if v not in ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]:
            raise ValueError(f"Invalid log level: {v}")
        return v


def load_config(config_path: Optional[str] = None) -> DRIConfig:
    """
    Load DRI configuration from YAML file.

    Args:
        config_path: Path to config file. If None, uses DRI_CONFIG env var or default.

    Returns:
        Parsed DRIConfig instance
    """
    if not config_path:
        config_path = os.environ.get("DRI_CONFIG", "config/config.yaml")

    config_file = Path(config_path)

    config_data = {}
    if config_file.exists():
        logger.info(f"Loading config from {config_file}")
        with config_file.open() as f:
            config_data = yaml.safe_load(f) or {}
    else:
        logger.warning(f"Config file not found: {config_file}, using defaults")

    try:
        for field in ("enabled", "base_url", "model"):
            env_name = "DRI_LLM_" + field.upper()
            if env_name in os.environ:
                config_data.setdefault("logs", {}).setdefault("llm", {})[field] = os.environ[env_name]
                logger.info(f"Overriding logs.llm.{field} from {env_name}")
        if "DRI_API_HOST" in os.environ:
            config_data.setdefault("api", {})["host"] = os.environ["DRI_API_HOST"]
        if "DRI_API_KEY_FILE" in os.environ:
            key = Path(os.environ["DRI_API_KEY_FILE"]).read_text().strip()
            if not key:
                raise ValueError("Empty API key file")
            config_data.setdefault("api", {})["api_key"] = key
        config = DRIConfig(**config_data)
        logger.info(f"Config loaded successfully")
        return config
    except Exception as e:
        logger.error(f"Config validation failed: {e}")
        raise


async def watch_config(
    config_path: str,
    on_reload: Any,
    check_interval: int = 5,
) -> None:
    """
    Watch config file for changes and trigger reload callback.

    Args:
        config_path: Path to config file
        on_reload: Async callable to invoke on config change
        check_interval: Check interval in seconds
    """
    config_file = Path(config_path)
    last_mtime = config_file.stat().st_mtime_ns if config_file.exists() else 0

    while True:
        try:
            await asyncio.sleep(check_interval)

            if not config_file.exists():
                continue

            current_mtime = config_file.stat().st_mtime_ns
            if current_mtime != last_mtime:
                logger.info(f"Config file changed, reloading...")
                try:
                    new_config = load_config(str(config_file))
                    await on_reload(new_config)
                    last_mtime = current_mtime
                except Exception as e:
                    logger.error(f"Failed to reload config: {e}")
        except Exception as e:
            logger.error(f"Config watcher error: {e}")
            await asyncio.sleep(5)
