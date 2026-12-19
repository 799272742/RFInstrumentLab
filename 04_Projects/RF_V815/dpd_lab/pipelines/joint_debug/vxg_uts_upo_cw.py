from dpd_lab._verified_core.pipelines.three_instrument_cw import main

def run(task: str) -> int:
    if task!='three_instrument_cw': raise ValueError(task)
    return int(main())
