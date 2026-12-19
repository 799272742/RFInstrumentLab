from dpd_lab._verified_core.instruments.vxg_cw import main as cw_main
from dpd_lab._verified_core.instruments.vxg_iq import main_capability, main_upload

def run(task: str) -> int:
    table={'safe_cw':cw_main,'iq_capability':main_capability,'iq_upload':main_upload}
    if task not in table: raise ValueError(f'不支持的VXG任务：{task}')
    return int(table[task]())
