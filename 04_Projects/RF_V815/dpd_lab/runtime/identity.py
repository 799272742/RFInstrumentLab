from __future__ import annotations
import os
import re
from pathlib import Path
from typing import Any

def active_identity() -> tuple[str, str]:
    return os.environ.get("DPD_LAB_ACTIVE_STEP", "").strip().lower(), os.environ.get("DPD_LAB_ACTIVE_TASK", "").strip()

def canonical_label(step_id: str | None = None, task: str | None = None) -> str:
    active_step, active_task = active_identity()
    sid = (step_id or active_step or "entry").lower()
    selected_task = task or active_task or "task"
    if sid.startswith("step") and sid[4:].isdigit():
        return f"Step{sid[4:]}（{selected_task}）"
    names = {"n5171b": "N5171B备用工具", "dsox3104t": "DSO-X 3104T备用工具"}
    return f"{names.get(sid, sid)}（{selected_task}）"

def canonical_stem(step_id: str | None = None, task: str | None = None) -> str:
    active_step, active_task = active_identity()
    sid = (step_id or active_step or "entry").lower()
    selected_task = task or active_task or "task"
    safe_task = re.sub(r"[^0-9A-Za-z_\-]+", "_", selected_task).strip("_")
    return f"{sid}_{safe_task}"

def normalize_user_text(value: Any) -> str:
    text = str(value)
    step_id, task = active_identity()
    run_root = os.environ.get("DPD_LAB_RUN_ROOT", "").strip()
    if run_root and step_id and task and "metadata" in text.lower() and text.lower().endswith((".yaml", ".yml")):
        path = Path(text)
        try:
            if Path(run_root) in path.parents:
                return str(Path(run_root) / "metadata" / f"{canonical_stem(step_id, task)}.yaml")
        except (OSError, ValueError):
            pass
    return text

def normalize_data_strings(value: Any) -> Any:
    if isinstance(value, dict): return {k: normalize_data_strings(v) for k,v in value.items()}
    if isinstance(value, list): return [normalize_data_strings(v) for v in value]
    if isinstance(value, tuple): return tuple(normalize_data_strings(v) for v in value)
    if isinstance(value, str): return normalize_user_text(value)
    return value
