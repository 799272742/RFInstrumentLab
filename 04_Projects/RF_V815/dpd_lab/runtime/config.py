from __future__ import annotations
import os
from pathlib import Path
from typing import Any
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]

def config_root() -> Path:
    value = os.environ.get("DPD_LAB_CONFIG_ROOT", "").strip()
    return Path(value).resolve() if value else PROJECT_ROOT / "config"

def load_step_config(relative_path: str) -> dict[str, Any]:
    path = config_root() / relative_path
    with path.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file) or {}
    if not isinstance(data, dict):
        raise TypeError(f"YAML顶层必须为映射：{path}")
    return data
