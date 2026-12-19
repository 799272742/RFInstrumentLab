from dpd_lab._verified_core.pipelines.vxg_uts_cw import main

def run(task: str) -> int:
    if task!='multi_power_cw': raise ValueError(task)
    return int(main())
