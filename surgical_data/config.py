"""
Configuration management module.

Loads configuration from YAML files and environment variables.
"""

from pathlib import Path
from typing import Any, Dict
import yaml
from dotenv import load_dotenv
import os


class Config:
    """Configuration loader for the surgical data pipeline.

    Loads:
    - Application config from config/config.yaml
    - Data sources from config/sources.yaml
    - Collection schedules from config/schedules.yaml
    - Secrets from .env file
    """

    def __init__(self):
        """Initialize configuration by loading YAML and .env files."""
        self.base_dir = Path(__file__).parent.parent

        # Load environment variables from .env
        env_path = self.base_dir / ".env"
        if env_path.exists():
            load_dotenv(env_path)

        # Load YAML configuration files
        self.app_config = self._load_yaml("config.yaml")
        self.sources = self._load_yaml("sources.yaml")
        self.schedules = self._load_yaml("schedules.yaml")

    def _load_yaml(self, filename: str) -> Dict[str, Any]:
        """Load a YAML configuration file.

        Args:
            filename: Name of the YAML file in config/ directory

        Returns:
            Parsed YAML content as dictionary

        Raises:
            FileNotFoundError: If configuration file doesn't exist
        """
        config_path = self.base_dir / "config" / filename
        if not config_path.exists():
            raise FileNotFoundError(f"Configuration file not found: {config_path}")

        with open(config_path, 'r') as f:
            return yaml.safe_load(f)

    @property
    def database_url(self) -> str:
        """Get database connection URL from environment.

        Returns:
            PostgreSQL connection URL

        Raises:
            ValueError: If DATABASE_URL is not set
        """
        url = os.getenv("DATABASE_URL", "")
        if not url:
            raise ValueError(
                "DATABASE_URL environment variable is not set. "
                "Please check your .env file."
            )
        return url

    @property
    def database_url_test(self) -> str:
        """Get test database connection URL from environment.

        Returns:
            PostgreSQL test connection URL
        """
        return os.getenv("DATABASE_URL_TEST", "")

    @property
    def environment(self) -> str:
        """Get current environment (development/production).

        Returns:
            Environment name, defaults to 'development'
        """
        return os.getenv("ENVIRONMENT", "development")

    def get_source_config(self, source_code: str) -> Dict[str, Any]:
        """Get configuration for a specific data source.

        Args:
            source_code: Source identifier (e.g., 'cms_mpop', 'pos')

        Returns:
            Source configuration dictionary

        Raises:
            KeyError: If source_code is not found
        """
        sources = self.sources.get("sources", {})
        if source_code not in sources:
            raise KeyError(f"Data source '{source_code}' not found in configuration")
        return sources[source_code]

    def get_schedule_config(self, source_code: str) -> Dict[str, Any]:
        """Get schedule configuration for a specific data source.

        Args:
            source_code: Source identifier (e.g., 'cms_mpop', 'pos')

        Returns:
            Schedule configuration dictionary

        Raises:
            KeyError: If source_code is not found
        """
        schedules = self.schedules.get("schedules", {})
        if source_code not in schedules:
            raise KeyError(f"Schedule for '{source_code}' not found in configuration")
        return schedules[source_code]


# Global configuration instance
config = Config()
