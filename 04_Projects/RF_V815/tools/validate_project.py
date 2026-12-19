from __future__ import annotations

from pathlib import Path
import sys

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dpd_lab.workflows.main_chain import _validate_workflow_config


def fail(message: str) -> int:
    print(f"[FAIL] {message}")
    return 1


def _load_yaml(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise TypeError(f"YAML顶层必须为映射：{path}")
    return data


def main() -> int:
    expected = [f"step{index:02d}" for index in range(1, 10)]
    for token in expected:
        py_files = list((ROOT / "steps").rglob(f"{token}_*.py"))
        yaml_files = list((ROOT / "config").rglob(f"{token}_*.yaml"))
        if len(py_files) != 1:
            return fail(f"{token}主入口PY数量异常：{len(py_files)}")
        if len(yaml_files) != 1:
            return fail(f"{token}主配置YAML数量异常：{len(yaml_files)}")

    auxiliary = (
        ROOT / "steps/others/n5171b_safe_cw.py",
        ROOT / "steps/others/dsox3104t_capture.py",
        ROOT / "config/others/n5171b_safe_cw.yaml",
        ROOT / "config/others/dsox3104t_capture.yaml",
    )
    if not all(path.is_file() for path in auxiliary):
        return fail("N5171B或DSO-X 3104T备用文件未完整移入others")

    project = _load_yaml(ROOT / "config/00_project.yaml")
    if project.get("project", {}).get("name") != "DPD_Lab_V8_1_5":
        return fail("config/00_project.yaml项目名称不是DPD_Lab_V8_1_5")
    if project.get("project", {}).get("main_steps") != "step01-step09":
        return fail("主Step范围不是step01-step09")

    environment = _load_yaml(ROOT / "environment_verified.yml")
    pip_items = environment.get("dependencies", [])
    if not any(isinstance(item, dict) and "pip" in item and "-r requirements.txt" in item["pip"] for item in pip_items):
        return fail("environment_verified.yml未引用现有requirements.txt")

    workflow_path = ROOT / "config/workflows/main_chain_step01_to_step09.yaml"
    workflow = _load_yaml(workflow_path)
    try:
        _validate_workflow_config(workflow)
    except Exception as error:
        return fail(f"自动回归配置异常：{type(error).__name__}: {error}")
    if workflow["workflow"]["mode"] != "live_low_power":
        return fail("V8.1.5自动回归交付模式不是live_low_power")
    if workflow["workflow"].get("start_from_step") != "step01":
        return fail("V8.1.5自动回归未配置为从step01开始")
    incomplete = [key for key, value in workflow.get("safety", {}).items() if value is not True]
    if incomplete:
        return fail(f"V8.1.5自动回归安全确认未全部启用：{incomplete}")

    for path in (ROOT / "config").rglob("*.yaml"):
        if "04_pa_measurement" in path.parts or path.name == "00_project.yaml":
            continue
        data = _load_yaml(path)
        if "run" in data and data["run"].get("mode") != "dry_run":
            return fail(f"安全默认异常：{path}")

    for path in list((ROOT / "steps/04_pa_measurement").glob("*.py")) + list(
        (ROOT / "config/04_pa_measurement").glob("*.yaml")
    ):
        if path.stat().st_size != 0:
            return fail(f"未实现的功放占位文件不是空白：{path}")

    forbidden = [
        "V8" + "_0",
        "V8" + ".0",
        "V7" + ".",
        "Step " + "8E",
        "step" + "8e",
        "Step " + "8B",
        "step" + "8b",
        "Step " + "8A",
        "step" + "8a",
        "DPD_" + "STEP8",
        "Step02/" + "iq_",
        "Step04（" + "short_capture",
        "step03_" + "uts3036a",
        "keysight_m9484c_vxg_" + "step5",
        "keysight_n5171b_" + "step1",
        "run_keysight_dsox3104t_rf_short_" + "step2",
    ]
    roots = (
        ROOT / "dpd_lab",
        ROOT / "config",
        ROOT / "steps",
        ROOT / "workflows",
        ROOT / "calibration",
        ROOT / "records",
        ROOT / "datasets",
        ROOT / "docs",
        ROOT / "README.md",
        ROOT / "RUNBOOK.md",
        ROOT / "CHANGELOG.md",
        ROOT / "requirements.txt",
        ROOT / "environment_verified.yml",
        ROOT / "tools",
        ROOT / "仪器连接与调试要点总览.txt",
    )
    for root in roots:
        files = [root] if root.is_file() else [
            path for path in root.rglob("*")
            if path.is_file() and path.suffix.lower() in {".py", ".yaml", ".yml", ".md", ".txt"}
        ]
        for path in files:
            text = path.read_text(encoding="utf-8")
            for token in forbidden:
                if token in text:
                    return fail(f"发现历史口径残留：{path} -> {token}")

    print("[OK] V8.1.5项目结构、Step01～Step09、others、占位文件和自动回归配置验证通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
