from dpd_lab._verified_core.pipelines.periodic_iq_alignment import main

def run(task: str) -> int:
    if task!='periodic_alignment': raise ValueError(task)
    return int(main())
