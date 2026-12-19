import os
from dpd_lab._verified_core.common import config

def activate(step,task):
    os.environ["DPD_LAB_ACTIVE_STEP"]=step; os.environ["DPD_LAB_ACTIVE_TASK"]=task; config.clear_config_cache()

def test_new_step_mapping_and_power_field():
    activate("step05","three_instrument_cw")
    cfg=config.get_keysight_m9484c_vxg_uni_t_uts3036a_uni_t_upo2104hd_cw_calibration_config()
    assert cfg["output_power_dbm"]==-25.0

def test_unique_alignment_mappings():
    activate("step06","unique_iq_acceptance")
    cfg=config.get_unique_iq_alignment_config(); assert cfg["capture_repetitions"]==3; assert cfg["waveform_basename"]=="DPD_STEP06_IQ_ACCEPTANCE"
    activate("step09","unique_alignment")
    cfg=config.get_unique_iq_alignment_config(); assert cfg["capture_repetitions"]==10; assert cfg["waveform_basename"]=="DPD_STEP09_DIRECT_CHAIN_BASELINE"
