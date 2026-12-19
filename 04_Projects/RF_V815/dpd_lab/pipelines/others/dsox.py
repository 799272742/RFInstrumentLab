from dpd_lab._verified_core.instruments.dsox import main
from dpd_lab.runtime.config import load_step_config
from dpd_lab.runtime.identity import canonical_label


def run(task: str) -> int:
    cfg = load_step_config("others/dsox3104t_capture.yaml")
    tasks = cfg.get("tasks", {})
    selected = tasks.get(task)
    if not isinstance(selected, dict):
        raise ValueError(f"不支持的DSO-X任务：{task}")
    profile = str(selected.get("profile", "")).strip()
    if not profile:
        raise ValueError(f"DSO-X任务{task}缺少profile")
    return int(
        main(
            profile_name=profile,
            step_name=canonical_label("dsox3104t", task),
        )
    )
