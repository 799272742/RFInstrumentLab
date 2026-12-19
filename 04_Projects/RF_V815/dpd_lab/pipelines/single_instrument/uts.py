from dpd_lab._verified_core.instruments.uts_spectrum import main as carrier_main
from dpd_lab._verified_core.instruments.uts_dpd_spectrum import main_harmonics, main_stability
from dpd_lab._verified_core.pipelines.uts_iq_record_scan import main as record_scan_main
from dpd_lab._verified_core.pipelines.periodic_iq_alignment import main as periodic_main
from dpd_lab._verified_core.pipelines.unique_iq_alignment import main as unique_main

def run(task: str) -> int:
    table={'carrier_spectrum':carrier_main,'harmonic_measurement':main_harmonics,'stability_measurement':main_stability,'iq_record_scan':record_scan_main,'periodic_iq_alignment':periodic_main,'unique_iq_alignment':unique_main}
    if task not in table: raise ValueError(f'不支持的UTS3036A任务：{task}')
    return int(table[task]())
