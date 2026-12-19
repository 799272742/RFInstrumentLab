# -*- coding: utf-8 -*-
from __future__ import annotations
import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def resolve_project_path(relative_path: str) -> Path:
    p = Path(relative_path)
    return p if p.is_absolute() else PROJECT_ROOT / p


def get_named_result_dir(name: str, create: bool = True) -> Path:
    run_root = os.environ.get('DPD_LAB_RUN_ROOT','').strip()
    if run_root:
        path = Path(run_root) / name
    else:
        path = PROJECT_ROOT / 'results' / '_unscoped' / name
    if create: path.mkdir(parents=True, exist_ok=True)
    return path


def get_result_paths(create: bool = True) -> dict[str, Path]:
    names = ('raw','processed','figures','logs','metadata','calibration','datasets','simulation')
    return {name:get_named_result_dir(name,create=create) for name in names}
