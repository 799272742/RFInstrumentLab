"""单轴反馈测速；采样不足时不输出电机速度。需要 V2.3 Step02 重新通过。"""
import json
import shutil
import time
from pathlib import Path
import pandas as pd
from reliable_matcher_control import (
    load_yaml, require_hardware_safety, validate_target_range, build_client,
    create_output_dir, open_csv_writer, execute_target,
    FRAME_LOG_FIELDS, COMMAND_LOG_FIELDS, TARGET_RESULT_FIELDS,
)
from step03_algorithm_replay import require_communication_validation

ROOT = Path(__file__).resolve().parent


def main():
    hardware = load_yaml(ROOT/'config/hardware.yaml')
    cfg = load_yaml(ROOT/'config/cap_speed.yaml')
    require_hardware_safety(hardware)
    validation = require_communication_validation(cfg['experiment'])
    override = validation.get('recommended_control_override')
    if not override: raise RuntimeError('Step02 尚未提供可用策略')
    control = {**cfg['control'], **override}
    exp = cfg['experiment']
    initial = (float(exp['initial_c1_pf']), float(exp['initial_c2_pf']))
    validate_target_range(*initial, hardware)
    count = int(exp['repeat_count'])
    if count < 1: raise ValueError('repeat_count 必须为正数')
    for axis, held in [('c1', initial[1]), ('c2', initial[0])]:
        for value in exp[f'{axis}_targets_pf']:
            target = (float(value), held) if axis == 'c1' else (held, float(value))
            validate_target_range(*target, hardware)
    out = create_output_dir(ROOT/'outputs', 'step04_cap_speed')
    for filename in ['hardware.yaml', 'cap_speed.yaml']:
        shutil.copy2(ROOT/'config'/filename, out/filename)
    (out/'effective_control.json').write_text(json.dumps(control, indent=2), encoding='utf-8')
    (out/'step02_validation_snapshot.json').write_text(json.dumps(validation, indent=2), encoding='utf-8')
    ff, fw = open_csv_writer(out/'frame_log.csv', FRAME_LOG_FIELDS)
    cf, cw = open_csv_writer(out/'command_log.csv', COMMAND_LOG_FIELDS)
    rf, rw = open_csv_writer(out/'speed_results.csv', ['repeat_index', 'axis', 'step_index', *TARGET_RESULT_FIELDS])
    client = build_client(hardware, out/'raw_serial_stream.bin')
    records = []
    started = time.perf_counter()
    failure = ''
    try:
        client.open()
        for repeat in range(1, count+1):
            for axis in ['c1', 'c2']:
                context = dict(experiment='speed_positioning', repeat_index=repeat, axis=axis)
                reset = execute_target(client, *initial, control, hardware, fw, cw, context)
                if not reset['success_flag']: raise RuntimeError('测速前定位失败')
                for step, value in enumerate(exp[f'{axis}_targets_pf'], 1):
                    target = (float(value), initial[1]) if axis == 'c1' else (initial[0], float(value))
                    context = dict(experiment='cap_speed', repeat_index=repeat, axis=axis, step_index=step)
                    result = execute_target(client, *target, control, hardware, fw, cw, context)
                    row = dict(repeat_index=repeat, axis=axis, step_index=step, **result)
                    records.append(row)
                    rw.writerow(row)
                    for f in (ff, cf, rf): f.flush()
                    print(f"{axis} {step}: success={result['success_flag']}, "
                          f"speed_status={result.get(axis+'_speed_status', 'no_motion_required')}")
                    if not result['success_flag']: raise RuntimeError('测速目标未到位，停止后续命令')
    except BaseException as exc:
        failure = repr(exc)
        raise
    finally:
        client.close()
        for f in (ff, cf, rf): f.close()
        df = pd.DataFrame(records)
        summaries = []
        for axis in ['c1', 'c2']:
            group = df[df.axis.eq(axis)] if len(df) else df
            valid = group[group[f'{axis}_speed_status'].eq('sampled_slope_only')] if (
                len(group) and f'{axis}_speed_status' in group) else pd.DataFrame()
            summaries.append(dict(axis=axis, record_count=len(group), resolved_slope_count=len(valid),
                median_sampled_slope_pf_s=float(valid[f'{axis}_sampled_speed_pf_s'].median()) if len(valid) else None,
                interpretation='Host-sampled interior slope only; unresolved moves have no speed estimate.'))
        (out/'summary.json').write_text(json.dumps(dict(run_wall_s=time.perf_counter()-started,
            error=failure, axes=summaries), indent=2), encoding='utf-8')
        print(out)


if __name__ == '__main__': main()
