# -*- coding: utf-8 -*-
"""V8.1.5用户YAML到真机已验证内部参数结构的适配器。"""
from __future__ import annotations

import os
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_DIR = PROJECT_ROOT / 'dpd_lab' / 'resources' / 'verified_defaults'
def _user_config_dir() -> Path:
    value = os.environ.get('DPD_LAB_CONFIG_ROOT', '').strip()
    return Path(value).resolve() if value else PROJECT_ROOT / 'config'

STEP_CONFIGS = {
    'step01': '01_single_instrument/step01_vxg.yaml',
    'step02': '01_single_instrument/step02_uts3036a.yaml',
    'step03': '01_single_instrument/step03_upo2104hd.yaml',
    'step04': '02_joint_debug/step04_vxg_uts_cw.yaml',
    'step05': '02_joint_debug/step05_vxg_uts_upo_cw.yaml',
    'step06': '02_joint_debug/step06_vxg_uts_iq_chain.yaml',
    'step07': '03_calibration/step07_cw_power_calibration.yaml',
    'step08': '03_calibration/step08_iq_timebase_calibration.yaml',
    'step09': '03_calibration/step09_direct_chain_baseline.yaml',
    'n5171b': 'others/n5171b_safe_cw.yaml',
    'dsox3104t': 'others/dsox3104t_capture.yaml',
}


def _read(path: Path) -> dict[str, Any]:
    with path.open('r', encoding='utf-8') as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise TypeError(f'YAML顶层必须是映射：{path}')
    return data


@lru_cache(maxsize=None)
def _default_file(filename: str) -> dict[str, Any]:
    return _read(DEFAULT_DIR / filename)


@lru_cache(maxsize=None)
def _project() -> dict[str, Any]:
    return _read(_user_config_dir() / '00_project.yaml')


@lru_cache(maxsize=None)
def _step(step_id: str) -> dict[str, Any]:
    rel = STEP_CONFIGS[step_id]
    return _read(_user_config_dir() / rel)


def _active_step() -> str:
    return os.environ.get('DPD_LAB_ACTIVE_STEP', '').strip().lower()


def _active_task(step_id: str | None = None) -> str:
    sid = step_id or _active_step()
    if not sid:
        return ''
    env_step = _active_step()
    env_task = os.environ.get('DPD_LAB_ACTIVE_TASK', '').strip()
    if env_task and (not env_step or env_step == sid):
        return env_task
    return str(_step(sid).get('step', {}).get('active_task', '')).strip()


def _deep_merge(base: dict[str, Any], override: dict[str, Any] | None) -> dict[str, Any]:
    result = deepcopy(base)
    if not isinstance(override, dict):
        return result
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = deepcopy(value)
    return result


def _section(filename: str, section: str) -> dict[str, Any]:
    data = _default_file(filename)
    value = data.get(section)
    if not isinstance(value, dict):
        raise KeyError(f'{filename}缺少配置段：{section}')
    return deepcopy(value)


def _instrument(section: dict[str, Any], key: str) -> dict[str, Any]:
    project_inst = _project().get('instruments', {}).get(key, {})
    return _deep_merge(section, project_inst)


def _merge_safety(target: dict[str, Any], step_id: str) -> dict[str, Any]:
    safety = _step(step_id).get('safety', {})
    return _deep_merge(target, safety)


def get_keysight_n5171b_instrument_config() -> dict[str, Any]:
    return _instrument(_section('keysight_n5171b_instrument.yaml','keysight_n5171b_instrument'),'n5171b')


def get_keysight_n5171b_cw_rf_config() -> dict[str, Any]:
    cfg = _section('keysight_n5171b_cw_rf.yaml','keysight_n5171b_cw_rf')
    task = _step('n5171b').get('tasks', {}).get('safe_cw', {})
    # V8短YAML使用更直观的字段名，显式映射到真机验证基线已验证核心字段。
    if 'frequency_hz' in task:
        cfg['center_frequency_hz'] = float(task['frequency_hz'])
    if 'power_dbm' in task:
        cfg['safe_start_power_dbm'] = float(task['power_dbm'])
    if 'enable_rf_output' in task:
        cfg['enable_rf_output'] = bool(task['enable_rf_output'])
    cfg['termination_confirmed'] = bool(_step('n5171b').get('safety',{}).get('termination_confirmed',False))
    return cfg


def get_keysight_m9484c_vxg_instrument_config() -> dict[str, Any]:
    return _instrument(_section('keysight_m9484c_vxg_instrument.yaml','keysight_m9484c_vxg_instrument'),'vxg')


def get_keysight_m9484c_vxg_safe_cw_config() -> dict[str, Any]:
    cfg = _section('keysight_m9484c_vxg_safe_cw.yaml','keysight_m9484c_vxg_safe_cw')
    task = _step('step01').get('tasks',{}).get('safe_cw',{})
    cfg = _deep_merge(cfg, task)
    # 两级确认：任务明确请求打开RF，并且安全区明确允许RF，才会真正打开。
    cfg['enable_rf_output'] = bool(task.get('enable_rf_output',False)) and bool(
        _step('step01').get('safety',{}).get('allow_rf_output',False)
    )
    return cfg


def get_keysight_m9484c_vxg_iq_waveform_config() -> dict[str, Any]:
    cfg = _section('keysight_m9484c_vxg_iq_waveform.yaml','keysight_m9484c_vxg_iq_waveform')
    sid = _active_step()
    if sid == 'step01':
        task = _step('step01').get('tasks',{}).get('iq_upload',{})
        cfg = _deep_merge(cfg, task)
        if 'keep_uploaded_file_after_run' in task:
            cfg['keep_uploaded_file_after_run'] = bool(task['keep_uploaded_file_after_run'])
        safety = _step('step01').get('safety',{})
        cfg['physical_connection_confirmed'] = bool(safety.get('physical_connection_confirmed',False))
        cfg['termination_confirmed'] = bool(safety.get('termination_confirmed',False))
        cfg['enable_rf_output'] = bool(safety.get('allow_rf_output',False))
    return cfg


def get_keysight_dsox3104t_instrument_config() -> dict[str, Any]:
    return _instrument(_section('keysight_dsox3104t_instrument.yaml','keysight_dsox3104t_instrument'),'dsox3104t')


def get_keysight_dsox3104t_rf_waveform_config() -> dict[str, Any]:
    cfg = _section('keysight_dsox3104t_rf_waveform.yaml','keysight_dsox3104t_rf_waveform')
    return _deep_merge(cfg, _step('dsox3104t').get('common',{}))


def get_uni_t_upo2104hd_instrument_config() -> dict[str, Any]:
    return _instrument(_section('uni_t_upo2104hd_instrument.yaml','uni_t_upo2104hd_instrument'),'upo2104hd')


def get_uni_t_upo2104hd_rf_waveform_config() -> dict[str, Any]:
    cfg = _section('uni_t_upo2104hd_rf_waveform.yaml','uni_t_upo2104hd_rf_waveform')
    user = _step('step03')
    cfg = _deep_merge(cfg, user.get('common',{}))
    active_task = _active_task('step03')
    if active_task:
        cfg = _deep_merge(cfg, user.get('tasks', {}).get(active_task, {}))
    cfg = _deep_merge(cfg, user.get('safety',{}))
    return cfg


def get_uni_t_uts3036a_instrument_config() -> dict[str, Any]:
    return _instrument(_section('uni_t_uts3036a_instrument.yaml','uni_t_uts3036a_instrument'),'uts3036a')


def get_project_network_config() -> dict[str, Any]:
    return _section('project_network.yaml','project_network')


def get_project_paths_config() -> dict[str, Any]:
    return deepcopy(_default_file('project_paths.yaml'))


def get_project_safety_config() -> dict[str, Any]:
    cfg = deepcopy(_default_file('project_safety.yaml'))
    gs = _project().get('global_safety',{})
    low = cfg.setdefault('low_power',{})
    if 'low_power_hard_limit_dbm' in gs:
        low['keysight_m9484c_vxg_hard_limit_dbm'] = float(gs['low_power_hard_limit_dbm'])
    if 'require_rf_off_at_start' in gs:
        low['require_rf_off_at_start'] = bool(gs['require_rf_off_at_start'])
    if 'require_rf_off_at_exit' in gs:
        low['require_rf_off_at_exit'] = bool(gs['require_rf_off_at_exit'])
    sid = _active_step()
    if sid in STEP_CONFIGS:
        safety = _step(sid).get('safety',{})
        if 'termination_confirmed' in safety:
            low['termination_confirmed'] = bool(safety['termination_confirmed'])
    cfg.setdefault('high_power',{})['allow_high_power_operation'] = bool(gs.get('allow_high_power_operation',False))
    return cfg


def get_project_experiment_config() -> dict[str, Any]:
    return _section('project_experiment.yaml','project_experiment')


def _uts_common(cfg: dict[str, Any]) -> dict[str, Any]:
    common = _step('step02').get('common',{})
    mapping = {
        'center_frequency_hz': 'center_frequency_hz',
        'input_attenuation_db': 'input_attenuation_db',
        'preamplifier_enabled': 'preamplifier_enabled',
    }
    out = deepcopy(cfg)
    for src, dst in mapping.items():
        if src in common: out[dst] = common[src]
    return out


def get_uni_t_uts3036a_carrier_spectrum_trace_config() -> dict[str, Any]:
    cfg = _section('uni_t_uts3036a_carrier_spectrum_trace.yaml','uni_t_uts3036a_carrier_spectrum_trace')
    cfg = _uts_common(cfg)
    return _deep_merge(cfg, _step('step02').get('tasks',{}).get('carrier_spectrum',{}))


def get_uni_t_uts3036a_dpd_spectrum_config() -> dict[str, Any]:
    cfg = _section('uni_t_uts3036a_dpd_spectrum.yaml','uni_t_uts3036a_dpd_spectrum')
    step = _step('step02')
    common_user = step.get('common',{})
    task_user = step.get('tasks',{})
    if 'center_frequency_hz' in common_user:
        cfg['carrier_frequency_hz'] = float(common_user['center_frequency_hz'])
        cfg.setdefault('stability_measurement',{})['center_frequency_hz'] = float(common_user['center_frequency_hz'])
    common = cfg.setdefault('common',{})
    if 'input_attenuation_db' in common_user:
        common['input_attenuation_db'] = float(common_user['input_attenuation_db'])
    if 'preamplifier_enabled' in common_user:
        common['preamplifier_enabled'] = bool(common_user['preamplifier_enabled'])
    if 'harmonic_orders' in task_user.get('harmonic_measurement',{}):
        cfg['harmonic_orders'] = task_user['harmonic_measurement']['harmonic_orders']
    cfg.setdefault('stability_measurement',{}).update(task_user.get('stability_measurement',{}))
    return cfg


def get_keysight_m9484c_vxg_uni_t_uts3036a_cw_output_validation_config() -> dict[str, Any]:
    cfg = _section('keysight_m9484c_vxg_uni_t_uts3036a_cw_output_validation.yaml','keysight_m9484c_vxg_uni_t_uts3036a_cw_output_validation')
    cfg = _deep_merge(cfg, _step('step04').get('workflow',{}))
    return _merge_safety(cfg,'step04')


def get_keysight_m9484c_vxg_uni_t_uts3036a_uni_t_upo2104hd_cw_calibration_config() -> dict[str, Any]:
    cfg = _section('keysight_m9484c_vxg_uni_t_uts3036a_uni_t_upo2104hd_cw_calibration.yaml','keysight_m9484c_vxg_uni_t_uts3036a_uni_t_upo2104hd_cw_calibration')
    cfg = _deep_merge(cfg, _step('step05').get('workflow',{}))
    return _merge_safety(cfg,'step05')


def get_cw_power_calibration_config() -> dict[str, Any]:
    cfg = _section('keysight_m9484c_vxg_uni_t_uts3036a_uni_t_upo2104hd_cw_power_calibration.yaml','keysight_m9484c_vxg_uni_t_uts3036a_uni_t_upo2104hd_cw_power_calibration')
    cfg = _deep_merge(cfg, _step('step07').get('workflow',{}))
    return _merge_safety(cfg,'step07')


def _alignment_step_id(kind: str) -> str:
    sid = _active_step()
    if kind == 'periodic' and sid in {'step02','step08'}: return sid
    if kind == 'unique' and sid in {'step02','step06','step09'}: return sid
    return 'step02'


def _alignment_overrides(kind: str) -> tuple[dict[str, Any],dict[str, Any]]:
    sid = _alignment_step_id(kind)
    user = _step(sid)
    if sid == 'step02':
        task = user.get('tasks',{}).get('periodic_iq_alignment' if kind=='periodic' else 'unique_iq_alignment',{})
    else:
        task = user.get('workflow',{})
    return task, user.get('safety',{})


def get_iq_record_scan_config() -> dict[str, Any]:
    cfg = _section('keysight_m9484c_vxg_uni_t_uts3036a_iq_record_scan.yaml','keysight_m9484c_vxg_uni_t_uts3036a_iq_record_scan')
    cfg = _deep_merge(cfg, _step('step02').get('tasks',{}).get('iq_record_scan',{}))
    return _deep_merge(cfg, _step('step02').get('safety',{}))


def get_periodic_iq_alignment_config() -> dict[str, Any]:
    cfg = _section('keysight_m9484c_vxg_uni_t_uts3036a_periodic_iq_alignment.yaml','keysight_m9484c_vxg_uni_t_uts3036a_periodic_iq_alignment')
    task, safety = _alignment_overrides('periodic')
    return _deep_merge(_deep_merge(cfg,task),safety)


def get_unique_iq_alignment_config() -> dict[str, Any]:
    cfg = _section(
        'keysight_m9484c_vxg_uni_t_uts3036a_unique_iq_alignment.yaml',
        'keysight_m9484c_vxg_uni_t_uts3036a_unique_iq_alignment',
    )
    task, safety = _alignment_overrides('unique')
    cfg = _deep_merge(_deep_merge(cfg, task), safety)
    sid = _alignment_step_id('unique')
    cfg['waveform_basename'] = (
        'DPD_STEP06_IQ_ACCEPTANCE' if sid == 'step06'
        else 'DPD_STEP09_DIRECT_CHAIN_BASELINE' if sid == 'step09'
        else 'DPD_STEP02_UNIQUE_IQ_ALIGNMENT'
    )
    return cfg


def clear_config_cache() -> None:
    _default_file.cache_clear(); _project.cache_clear(); _step.cache_clear()


