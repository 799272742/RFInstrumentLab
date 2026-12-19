from __future__ import annotations

import csv
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from dpd_lab.runtime.config import PROJECT_ROOT
from dpd_lab.workflows.safety import force_vxg_rf_off

_ALLOWED_MODES = {"dry_run", "live_low_power"}
_EXPECTED_STEP_IDS = [f"step{index:02d}" for index in range(1, 10)]
_REQUIRED_LIVE_CONFIRMATIONS = (
    "fixed_chain_confirmed",
    "enable_rf_output",
    "physical_connection_confirmed",
    "splitter_outputs_terminated_confirmed",
    "power_amplifier_disconnected_confirmed",
    "uts_iq_option_active_confirmed",
    "uts_network_checked",
    "manual_escape_after_run_confirmed",
    "allow_nonvolatile_upload",
    "allow_scope_configuration_and_capture",
    "low_power_direct_vxg_chain_confirmed",
)



def _workflow_log(message: str, *, level: str = "INFO") -> None:
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    print(f"[{timestamp}] [WORKFLOW-{level}] {message}", flush=True)


def _run_child_streaming(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    log_path: Path,
    timeout_s: float,
) -> tuple[int, bool]:
    """实时转发子步骤输出，同时完整保存控制台日志。"""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    timed_out = False
    with log_path.open("w", encoding="utf-8") as log_file:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True, encoding="utf-8",
            errors="replace",
            bufsize=1,
        )

        def _pump() -> None:
            assert process.stdout is not None
            for line in process.stdout:
                print(line, end="", flush=True)
                log_file.write(line)
                log_file.flush()

        reader = threading.Thread(target=_pump, name="workflow-console-pump", daemon=True)
        reader.start()
        try:
            return_code = process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            _workflow_log(
                f"子步骤运行超过{timeout_s:.1f} s，正在终止进程。",
                level="ERROR",
            )
            process.kill()
            return_code = process.wait(timeout=10.0)
        finally:
            reader.join(timeout=10.0)
            if process.stdout is not None:
                process.stdout.close()
    return int(return_code), timed_out

def _read_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise TypeError(f"YAML顶层必须为映射：{path}")
    return data


def _write_yaml(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = deepcopy(value)
    return result


def _validate_workflow_config(cfg: dict[str, Any]) -> None:
    workflow = cfg.get("workflow")
    jobs = cfg.get("jobs")
    safety = cfg.get("safety", {})
    if not isinstance(workflow, dict):
        raise ValueError("工作流配置缺少workflow映射")
    if not isinstance(jobs, list):
        raise ValueError("工作流配置缺少jobs列表")

    mode = str(workflow.get("mode", "dry_run")).strip().lower()
    if mode not in _ALLOWED_MODES:
        raise ValueError(f"workflow.mode无效：{mode!r}；全部可选项：{sorted(_ALLOWED_MODES)}")
    timeout_s = float(workflow.get("per_step_timeout_s", 300.0))
    if timeout_s <= 0:
        raise ValueError("per_step_timeout_s必须大于0")
    start_from_step = str(workflow.get("start_from_step", "step01")).strip().lower()
    if start_from_step not in _EXPECTED_STEP_IDS:
        raise ValueError(
            f"workflow.start_from_step无效：{start_from_step!r}；"
            f"全部可选项：{_EXPECTED_STEP_IDS}"
        )

    step_ids = [str(job.get("step_id", "")).strip().lower() for job in jobs if isinstance(job, dict)]
    if len(jobs) != 9 or step_ids != _EXPECTED_STEP_IDS:
        raise ValueError("主链路工作流必须按顺序包含Step01～Step09共9个任务")

    for expected_id, job in zip(_EXPECTED_STEP_IDS, jobs):
        if not isinstance(job, dict):
            raise TypeError(f"{expected_id}任务配置必须为映射")
        task = str(job.get("task", "")).strip()
        script = str(job.get("script", "")).strip()
        config = str(job.get("config", "")).strip()
        phase = str(job.get("phase", "")).strip()
        if not task or not script or not config or not phase:
            raise ValueError(f"{expected_id}缺少task、script、config或phase")
        script_path = (PROJECT_ROOT / script).resolve()
        config_path = (PROJECT_ROOT / "config" / config).resolve()
        if not script_path.is_file():
            raise FileNotFoundError(f"{expected_id}入口不存在：{script_path}")
        if not config_path.is_file():
            raise FileNotFoundError(f"{expected_id}配置不存在：{config_path}")
        if "others" in script_path.parts or "others" in config_path.parts:
            raise ValueError(f"{expected_id}不得引用others备用仪器")

    if mode == "live_low_power":
        if not isinstance(safety, dict):
            raise ValueError("真机工作流缺少safety映射")
        missing = [name for name in _REQUIRED_LIVE_CONFIRMATIONS if not bool(safety.get(name, False))]
        if missing:
            raise RuntimeError("主链路真机安全确认未完成：" + "、".join(missing))


def _latest_run(step: dict[str, Any], started_at: float) -> Path | None:
    root = PROJECT_ROOT / "results" / step["phase"] / step["step_id"] / step["task"]
    if not root.is_dir():
        return None
    candidates = [
        path
        for path in root.iterdir()
        if path.is_dir() and path.stat().st_mtime >= started_at - 2.0
    ]
    return max(candidates, key=lambda path: path.stat().st_mtime) if candidates else None


def _collect_quality(run_root: Path | None) -> tuple[bool, dict[str, Any]]:
    if run_root is None:
        return False, {"reason": "未找到步骤结果目录"}
    flags: list[bool] = []
    metrics: dict[str, Any] = {}
    quality_keys = {
        "overall_quality_ok",
        "quality_ok",
        "all_repetitions_quality_ok",
        "all_point_amplitude_limits_passed",
        "corrected_error_stability_passed",
        "analyzer_linearity_passed",
        "scope_linearity_passed",
    }
    metric_keys = {
        "correlation_minimum",
        "nmse_worst_db",
        "evm_worst_percent",
        "position_psr_minimum_db",
        "corrected_error_peak_to_peak_db",
    }
    for path in run_root.rglob("*.yaml"):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        stack = [data]
        while stack:
            value = stack.pop()
            if isinstance(value, dict):
                for key, item in value.items():
                    if key in quality_keys and isinstance(item, bool):
                        flags.append(item)
                        metrics[key] = item
                    elif key in metric_keys:
                        metrics[key] = item
                    stack.append(item)
            elif isinstance(value, list):
                stack.extend(value)
    return (all(flags) if flags else True), metrics


def _apply_live_safety(data: dict[str, Any], workflow_safety: dict[str, Any]) -> None:
    section = data.setdefault("safety", {})
    if not isinstance(section, dict):
        raise TypeError("步骤safety必须为映射")
    source_for_target = {
        "allow_rf_output": "enable_rf_output",
        "enable_rf_output": "enable_rf_output",
        "allow_vxg_rf_output": "enable_rf_output",
        "physical_connection_confirmed": "physical_connection_confirmed",
        "termination_confirmed": "splitter_outputs_terminated_confirmed",
        "splitter_outputs_terminated_confirmed": "splitter_outputs_terminated_confirmed",
        "power_amplifier_disconnected_confirmed": "power_amplifier_disconnected_confirmed",
        "uts_iq_option_active_confirmed": "uts_iq_option_active_confirmed",
        "uts_network_checked": "uts_network_checked",
        "manual_escape_after_run_confirmed": "manual_escape_after_run_confirmed",
        "allow_nonvolatile_upload": "allow_nonvolatile_upload",
        "allow_scope_configuration_and_capture": "allow_scope_configuration_and_capture",
        "low_power_direct_vxg_chain_confirmed": "low_power_direct_vxg_chain_confirmed",
    }
    for target, source in source_for_target.items():
        if target in section:
            section[target] = bool(workflow_safety[source])


def _prepare_config_tree(workflow_cfg: dict[str, Any], root: Path) -> None:
    _validate_workflow_config(workflow_cfg)
    source = PROJECT_ROOT / "config"
    shutil.copytree(source, root, dirs_exist_ok=True)
    mode = str(workflow_cfg["workflow"].get("mode", "dry_run")).strip().lower()
    safety = workflow_cfg.get("safety", {})
    for job in workflow_cfg["jobs"]:
        target = root / job["config"]
        data = _read_yaml(target)
        data.setdefault("run", {})["mode"] = mode
        data.setdefault("step", {})["active_task"] = job["task"]
        if mode == "live_low_power":
            _apply_live_safety(data, safety)
        # Job-specific overrides are applied last. This is important for Step01:
        # IQ upload is intentionally verified with Signal=OFF and RF=OFF.
        if isinstance(job.get("overrides"), dict):
            data = _deep_merge(data, job["overrides"])
        _write_yaml(target, data)


def _write_summary_csv(path: Path, jobs: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(
            file,
            fieldnames=(
                "step_id",
                "task",
                "execution_success",
                "quality_success",
                "safety_cleanup_success",
                "result_directory",
            ),
        )
        writer.writeheader()
        for item in jobs:
            writer.writerow({key: item.get(key) for key in writer.fieldnames})


def run_workflow(config_path: Path | None = None) -> int:
    config_path = config_path or PROJECT_ROOT / "config/workflows/main_chain_step01_to_step09.yaml"
    cfg = _read_yaml(config_path)
    _validate_workflow_config(cfg)
    workflow = cfg["workflow"]
    jobs = cfg["jobs"]
    mode = str(workflow.get("mode", "dry_run")).strip().lower()
    start_from_step = str(workflow.get("start_from_step", "step01")).strip().lower()
    start_index = _EXPECTED_STEP_IDS.index(start_from_step)
    selected_jobs = jobs[start_index:]

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_root = PROJECT_ROOT / "results/00_workflows/main_chain_step01_to_step09" / stamp
    run_root.mkdir(parents=True, exist_ok=False)
    _workflow_log("Step01～Step09主链路自动回归启动")
    _workflow_log(f"工作流配置：{config_path}")
    _workflow_log(f"运行模式：{mode}")
    _workflow_log(f"起始步骤：{start_from_step}")
    _workflow_log(f"总结果目录：{run_root}")
    if mode == "dry_run":
        _workflow_log(
            "当前是dry_run：只验证配置与软件流程，不连接仪器、不上传波形、不打开RF。",
            level="WARNING",
        )
    config_root = run_root / "runtime_config"
    _prepare_config_tree(cfg, config_root)
    _write_yaml(run_root / "workflow_config_snapshot.yaml", cfg)
    manifest: dict[str, Any] = {
        "workflow": workflow.get("name"),
        "mode": mode,
        "start_from_step": start_from_step,
        "start_time": datetime.now().isoformat(timespec="seconds"),
        "status": "running",
        "jobs": [],
    }
    _write_yaml(run_root / "workflow_manifest.yaml", manifest)

    timeout_s = float(workflow.get("per_step_timeout_s", 300.0))
    stop_on_failure = bool(workflow.get("stop_on_failure", True))
    env_base = os.environ.copy()
    env_base["PYTHONIOENCODING"] = "utf-8"
    env_base["DPD_LAB_CONFIG_ROOT"] = str(config_root)
    env_base["DPD_LAB_WORKFLOW_RUN_ROOT"] = str(run_root)
    env_base["DPD_LAB_DEFER_UTS_LOCAL_RETURN"] = (
        "1" if workflow.get("defer_uts_local_return_until_end", True) else "0"
    )
    env_base["PYTHONUNBUFFERED"] = "1"

    old_handler = signal.getsignal(signal.SIGINT)

    def _interrupt(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, _interrupt)
    try:
        if mode == "live_low_power":
            preflight = force_vxg_rf_off(verify=True)
            _write_yaml(run_root / "preflight_rf_off.yaml", preflight)
            if not preflight.get("success"):
                raise RuntimeError("工作流启动前无法确认VXG RF关闭")

        for sequence_index, job in enumerate(selected_jobs, start=1):
            index = _EXPECTED_STEP_IDS.index(job["step_id"]) + 1
            started = time.time()
            env = env_base.copy()
            env["DPD_LAB_WORKFLOW_JOB"] = job["step_id"]
            command = [sys.executable, "-u", str(PROJECT_ROOT / job["script"])]
            _workflow_log(
                f"开始主流程第{index}/9步（本次第{sequence_index}/{len(selected_jobs)}步）："
                f"{job['step_id']}（{job['task']}）"
            )
            return_code, timed_out = _run_child_streaming(
                command,
                cwd=PROJECT_ROOT,
                env=env,
                log_path=run_root / f"{job['step_id']}_console.log",
                timeout_s=timeout_s,
            )
            child_root = _latest_run(job, started)
            execution_ok = return_code == 0 and not timed_out
            quality_evaluated = mode == "live_low_power" and execution_ok
            if quality_evaluated:
                quality_ok, metrics = _collect_quality(child_root)
            elif mode == "dry_run":
                quality_ok, metrics = None, {"note": "dry_run不评价真机数据质量"}
            else:
                quality_ok, metrics = False, {"reason": "步骤执行失败，未评价数据质量"}
            rf_safety: dict[str, Any] = {"success": True, "skipped": mode != "live_low_power"}
            if mode == "live_low_power":
                rf_safety = force_vxg_rf_off(verify=True)
            status = {
                "index": index,
                "step_id": job["step_id"],
                "task": job["task"],
                "return_code": return_code,
                "timed_out": timed_out,
                "execution_success": execution_ok,
                "quality_evaluated": quality_evaluated,
                "quality_success": quality_ok,
                "safety_cleanup_success": bool(rf_safety.get("success")),
                "result_directory": str(child_root) if child_root else None,
                "key_metrics": metrics,
                "rf_off_check": rf_safety,
            }
            _write_yaml(run_root / f"{job['step_id']}_status.yaml", status)
            manifest["jobs"].append(status)
            _write_yaml(run_root / "workflow_manifest.yaml", manifest)
            passed = (
                status["execution_success"]
                and status["safety_cleanup_success"]
                and (status["quality_success"] if mode == "live_low_power" else True)
            )
            if passed and mode == "live_low_power":
                _workflow_log(
                    f"完成{job['step_id']}：执行、真机质量和RF安全检查均通过。"
                )
            elif passed:
                _workflow_log(
                    f"完成{job['step_id']}：dry_run配置、入口和安全流程检查通过；"
                    "未评价真机数据质量。"
                )
            else:
                _workflow_log(
                    f"{job['step_id']}未通过：execution={status['execution_success']}，"
                    f"quality={status['quality_success']}，"
                    f"rf_safety={status['safety_cleanup_success']}。",
                    level="ERROR",
                )
            if not passed and stop_on_failure:
                manifest["status"] = "failed"
                break
        else:
            manifest["status"] = "passed" if all(
                item["execution_success"]
                and item["safety_cleanup_success"]
                and (item["quality_success"] if mode == "live_low_power" else True)
                for item in manifest["jobs"]
            ) else "failed"
    except KeyboardInterrupt:
        manifest["status"] = "interrupted"
        _workflow_log("收到中断请求，工作流停止。", level="ERROR")
        if mode == "live_low_power":
            _write_yaml(run_root / "interrupt_rf_off.yaml", force_vxg_rf_off(verify=True))
    except Exception as error:
        manifest["status"] = "failed"
        manifest["error"] = f"{type(error).__name__}: {error}"
        _workflow_log(manifest["error"], level="ERROR")
        if mode == "live_low_power":
            _write_yaml(run_root / "failure_rf_off.yaml", force_vxg_rf_off(verify=True))
    finally:
        signal.signal(signal.SIGINT, old_handler)
        manifest["end_time"] = datetime.now().isoformat(timespec="seconds")
        _write_yaml(run_root / "workflow_manifest.yaml", manifest)
        _write_summary_csv(run_root / "summary.csv", manifest["jobs"])
        lines = [
            "# Step01～Step09主链路自动回归",
            "",
            f"状态：{manifest['status']}",
            "",
            "| Step | Task | 执行 | 质量 | RF安全 |",
            "|---|---|---|---|---|",
        ]
        for item in manifest["jobs"]:
            lines.append(
                f"| {item['step_id']} | {item['task']} | "
                f"{item['execution_success']} | "
                f"{item['quality_success'] if item.get('quality_evaluated') else 'N/A'} | "
                f"{item['safety_cleanup_success']} |"
            )
        if mode == "live_low_power" and workflow.get("defer_uts_local_return_until_end", True):
            lines += ["", "全部任务结束后，请在UTS3036A实体面板按一次Esc并确认恢复本地操作。"]
        (run_root / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        _workflow_log(f"工作流结束，状态：{manifest['status']}")
        _workflow_log(f"总报告：{run_root / 'summary.md'}")
    return 0 if manifest["status"] == "passed" else 1
