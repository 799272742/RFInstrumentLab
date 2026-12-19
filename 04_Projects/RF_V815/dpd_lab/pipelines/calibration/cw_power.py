from dpd_lab._verified_core.pipelines.cw_power_calibration import main

def run(task: str) -> int:
    if task!='three_power_points': raise ValueError(task)
    return int(main())
