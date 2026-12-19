from dpd_lab._verified_core.instruments.n5171b import main

def run(task: str) -> int:
    if task != 'safe_cw': raise ValueError(f'不支持的N5171B任务：{task}')
    return int(main())
