"""Keep failures, no-ops and incomplete trajectories in replay accounting."""
import json
from pathlib import Path
import pandas as pd


def write_metrics(out_dir, rows, expected, repeat_count, run_info):
    out_dir = Path(out_dir)
    results = pd.DataFrame(rows)
    samples = []
    keys = ['method', 'sample_order', 'sample_id']
    for repeat in range(1, repeat_count + 1):
        for key, expected_group in expected.groupby(keys, sort=False):
            if results.empty:
                actual = results
            else:
                mask = results['repeat_index'].eq(repeat)
                for col, value in zip(keys, key): mask &= results[col].eq(value)
                actual = results[mask]
            count = len(actual)
            complete = count == len(expected_group)
            success = bool(complete and count and actual['success_flag'].eq(1).all())
            samples.append(dict(repeat_index=repeat, **dict(zip(keys, key)),
                expected_command_count=len(expected_group), recorded_command_count=count,
                sample_complete=int(complete), sample_success=int(success),
                recorded_call_wall_s=float(actual['execute_wall_s'].sum()) if count else 0.0,
                successful_send_to_stable_s=float(actual.loc[actual.success_flag.eq(1),
                    'first_send_to_stable_s'].sum()) if count else 0.0))
    pd.DataFrame(samples).to_csv(out_dir / 'sample_metrics.csv', index=False, encoding='utf-8-sig')
    completed = len(rows) == len(expected) * repeat_count
    success_count = sum(int(row['success_flag']) for row in rows)
    metrics = dict(run_info, expected_command_count=len(expected)*repeat_count,
                   recorded_command_count=len(rows), successful_command_count=success_count,
                   failed_command_count=len(rows)-success_count,
                   complete=completed,
                   successful_run=bool(completed and success_count == len(rows)
                                       and not run_info.get('error') and not run_info.get('interrupted')),
                   recorded_target_call_wall_s=sum(float(r['execute_wall_s']) for r in rows),
                   measurement_scope='precomputed_trajectory_hardware_replay')
    (out_dir / 'run_metrics.json').write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding='utf-8')
    return metrics
