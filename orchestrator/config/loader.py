"""
Configuration management for UDS
"""

import os
from pathlib import Path
from typing import Any, Dict, Optional

import yaml
from dynaconf import Dynaconf


def load_config(config_path: Optional[Path] = None) -> Dict[str, Any]:
    """
    Load configuration from YAML file

    Args:
        config_path: Path to configuration file (optional)

    Returns:
        Configuration dictionary
    """
    if config_path is None:
        config_path = Path(__file__).parent / "config.yaml"

    if not config_path.exists():
        raise FileNotFoundError(f"Configuration file not found: {config_path}")

    with open(config_path, "r") as f:
        config = yaml.safe_load(f)

    # Perform environment variable substitution
    config = _substitute_env_vars(config)

    return config


def _substitute_env_vars(obj: Any) -> Any:
    """
    Recursively substitute environment variables in configuration

    Supports format: ${VAR_NAME:default_value}
    """
    if isinstance(obj, dict):
        return {k: _substitute_env_vars(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [_substitute_env_vars(item) for item in obj]
    elif isinstance(obj, str) and obj.startswith("${") and obj.endswith("}"):
        # Extract variable name and default value
        var_spec = obj[2:-1]  # Remove ${ and }
        if ":" in var_spec:
            var_name, default = var_spec.split(":", 1)
        else:
            var_name = var_spec
            default = ""

        return os.environ.get(var_name, default)
    else:
        return obj


# Create Dynaconf settings object for advanced configuration
settings = Dynaconf(
    envvar_prefix="UDS",
    settings_files=["orchestrator/config/config.yaml", ".env"],
    environments=True,
    load_dotenv=True,
)

__all__ = ["load_config", "settings"]
