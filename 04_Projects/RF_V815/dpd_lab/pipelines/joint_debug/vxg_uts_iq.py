from dpd_lab._verified_core.pipelines.unique_iq_alignment import main

def run(task: str) -> int:
    if task!='unique_iq_acceptance': raise ValueError(task)
    return int(main())
