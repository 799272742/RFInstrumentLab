from __future__ import annotations

"""整理一次运行产生的用户可见元数据。"""

import shutil
from pathlib import Path
from typing import Any

import yaml

from dpd_lab.runtime.identity import canonical_label, canonical_stem, normalize_user_text


def _read_yaml(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as file:
        return yaml.safe_load(file)


def _write_yaml(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file:
        yaml.safe_dump(data, file, allow_unicode=True, sort_keys=False)




def _normalize_step_fields(value: Any, step_id: str, task: str) -> Any:
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        for key, item in value.items():
            if str(key).lower() in {"step", "step_name", "step_label"} and isinstance(item, str):
                out[key] = canonical_label(step_id, task)
            else:
                out[key] = _normalize_step_fields(item, step_id, task)
        return out
    if isinstance(value, list):
        return [_normalize_step_fields(item, step_id, task) for item in value]
    if isinstance(value, str):
        return normalize_user_text(value)
    return value

def normalize_run_artifacts(run_root: Path, step_id: str, task: str) -> None:
    """统一YAML中的V8步骤标签，并把单一主元数据改成短文件名。

    内部结果由当前Step编号和任务名统一归档。
    """
    for path in sorted(run_root.rglob("*.yaml")):
        try:
            data = _read_yaml(path)
        except Exception:
            continue
        data = _normalize_step_fields(data, step_id, task)
        if isinstance(data, dict) and path.name not in {"config_snapshot.yaml", "run_context.yaml"}:
            if isinstance(data.get("step"), str):
                data["step"] = canonical_label(step_id, task)
            data.setdefault("v8_entry", {"step_id": step_id, "task": task})
        _write_yaml(path, data)

    metadata_root = run_root / "metadata"
    if not metadata_root.is_dir():
        return
    metadata_files = sorted(metadata_root.rglob("*.yaml"))
    if not metadata_files:
        return

    canonical = metadata_root / f"{canonical_stem(step_id, task)}.yaml"
    if len(metadata_files) == 1:
        source = metadata_files[0]
        if source.resolve() != canonical.resolve():
            canonical.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(canonical))
    else:
        index: dict[str, Any] = {
            "step": canonical_label(step_id, task),
            "step_id": step_id,
            "task": task,
            "metadata_files": [],
        }
        for number, source in enumerate(metadata_files, start=1):
            target = metadata_root / f"{canonical_stem(step_id, task)}_{number:02d}.yaml"
            if source.resolve() != target.resolve():
                shutil.move(str(source), str(target))
            index["metadata_files"].append(target.name)
        _write_yaml(canonical, index)

    # 删除迁移后留下的空目录，不触碰含其他文件的目录。
    for directory in sorted(metadata_root.rglob("*"), reverse=True):
        if directory.is_dir():
            try:
                directory.rmdir()
            except OSError:
                pass
