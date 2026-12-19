"""Read-only historical analysis. Never opens a serial port."""
import collections
import csv
import hashlib
import importlib.util
import json
from pathlib import Path
import statistics
import sys
from matcher_protocol import RFMatcherClient

ROOT = Path(__file__).resolve().parent
OLD = ROOT.parent / 'ImpedanceMatchingControl_Lab_V2_2_0'


def rows(path):
    with path.open(encoding='utf-8-sig', newline='') as f: return list(csv.DictReader(f))


def stats(values):
    return dict(count=len(values), mean=statistics.mean(values), min=min(values), max=max(values))


def main():
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location('legacy_protocol', OLD/'legacy/matcher_protocol_core_old.py')
    legacy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(legacy)
    report = {'parser_replay': [], 'strategy_actual_gaps_s': {}, 'pimn_repeat_spans': []}
    for path in sorted((OLD/'outputs').glob('*/raw_serial_stream.bin')):
        data = path.read_bytes()
        clients = [legacy.RFMatcherClient('OFFLINE'), RFMatcherClient('OFFLINE')]
        counts = []
        for client, extract in zip(clients, ['_try_extract_one_frame', '_extract_frame']):
            client.rx_buffer.extend(data)
            n = 0
            while getattr(client, extract)() is not None: n += 1
            counts.append(n)
        report['parser_replay'].append(dict(run=path.parent.name, legacy_frames=counts[0], corrected_frames=counts[1]))
    diag = next((OLD/'outputs').glob('step02*/command_log.csv'))
    grouped = collections.defaultdict(list)
    for row in rows(diag): grouped[row['context_json']].append(row)
    gaps = collections.defaultdict(list)
    for group in grouped.values():
        if len(group) == 2:
            first, second = group
            gaps[first['send_strategy'] + '_' + first['strategy_parameter_s']].append(
                float(second['perf_counter'])-float(first['perf_counter']))
    report['strategy_actual_gaps_s'] = {k: stats(v) for k, v in gaps.items()}
    latest = OLD/'outputs/step03_PIMN_20260729_211836'
    commands = rows(latest/'command_log.csv')
    results = rows(latest/'algorithm_results.csv')
    grouped = collections.defaultdict(list)
    for row in commands: grouped[row['context_json']].append(row)
    targets = {key: group for key, group in grouped.items() if json.loads(key)['experiment']=='algorithm_replay'}
    report['pimn_actual_gap_s'] = stats([float(g[1]['perf_counter'])-float(g[0]['perf_counter']) for g in targets.values()])
    for repeat in range(1, 6):
        group = [r for r in results if int(r['repeat_index'])==repeat]
        first_tx = float(targets[group[0]['context_json']][0]['perf_counter'])
        last_stable = float(targets[group[-1]['context_json']][0]['perf_counter']) + float(group[-1]['first_send_to_stable_s'])
        total = sum(float(r['first_send_to_stable_s']) for r in group)
        report['pimn_repeat_spans'].append(dict(repeat=repeat, recorded_send_to_stable_sum_s=total,
            first_tx_to_last_stable_span_s=last_stable-first_tx,
            inter_target_time_excluded_s=last_stable-first_tx-total))
    report['pimn_zero_observed_motion_intervals'] = sum(float(r['motion_to_arrive_s'])==0 for r in results)
    report['pimn_time_components_s'] = {col:stats([float(r[col]) for r in results]) for col in
        ['first_send_to_motion_s', 'motion_to_arrive_s', 'arrive_to_stable_s', 'first_send_to_stable_s']}
    manifest = json.loads((ROOT/'audit/original_sha256.json').read_text(encoding='utf-8'))
    report['original_files_changed'] = [name for name, checksum in manifest.items()
        if hashlib.sha256((ROOT.parent/name).read_bytes()).hexdigest()!=checksum]
    (ROOT/'audit/historical_evidence.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps(report,indent=2))


if __name__ == '__main__': main()
