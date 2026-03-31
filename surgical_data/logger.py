"""
Structured logging module using structlog.

Provides JSON-formatted logs with rotation for observability.
"""

import structlog
import logging
import logging.handlers
from pathlib import Path
from typing import Optional


def setup_logging(
    log_level: str = "INFO",
    log_format: str = "json",
    log_dir: Optional[Path] = None,
    retention_days: int = 30
) -> None:
    """Set up structured logging with file rotation.

    Args:
        log_level: Logging level (DEBUG, INFO, WARNING, ERROR, CRITICAL)
        log_format: Output format ('json' or 'console')
        log_dir: Directory for log files (defaults to project_root/logs)
        retention_days: Number of days to retain log files
    """
    # Determine log directory
    if log_dir is None:
        log_dir = Path(__file__).parent.parent / "logs"

    log_dir.mkdir(exist_ok=True)

    # Set up Python's standard logging first
    root_logger = logging.getLogger()
    root_logger.setLevel(getattr(logging, log_level.upper()))

    # Clear any existing handlers
    root_logger.handlers.clear()

    # Console handler for immediate feedback
    console_handler = logging.StreamHandler()
    console_handler.setLevel(getattr(logging, log_level.upper()))
    root_logger.addHandler(console_handler)

    # Rotating file handler (rotates at midnight, keeps retention_days worth)
    file_handler = logging.handlers.TimedRotatingFileHandler(
        log_dir / "surgical_data.log",
        when="midnight",
        interval=1,
        backupCount=retention_days,
        encoding="utf-8"
    )
    file_handler.setLevel(getattr(logging, log_level.upper()))
    root_logger.addHandler(file_handler)

    # Configure structlog processors
    processors = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.StackInfoRenderer(),
        structlog.dev.set_exc_info,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
    ]

    # Add appropriate renderer based on format
    if log_format == "json":
        processors.append(structlog.processors.JSONRenderer())
    else:
        # Console-friendly format for development
        processors.append(structlog.dev.ConsoleRenderer())

    # Configure structlog
    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, log_level.upper())
        ),
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """Get a structured logger instance.

    Args:
        name: Logger name (typically __name__ of the calling module)

    Returns:
        Configured structlog logger instance
    """
    return structlog.get_logger(name)


# Initialize logging with defaults (can be reconfigured later)
def _initialize_default_logging():
    """Initialize logging with default settings from config."""
    try:
        from surgical_data.config import config
        log_config = config.app_config.get("logging", {})

        setup_logging(
            log_level=log_config.get("level", "INFO"),
            log_format=log_config.get("format", "json"),
            retention_days=log_config.get("retention_days", 30)
        )
    except Exception:
        # Fallback to basic logging if config is not available
        setup_logging()


# Auto-initialize when module is imported
_initialize_default_logging()
