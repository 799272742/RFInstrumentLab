import importlib.util
import math
from pathlib import Path
import sys
sys.dont_write_bytecode = True
import unittest
import tempfile
import json
import io
from contextlib import redirect_stdout
from unittest.mock import patch
import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import matcher_protocol as protocol
import reliable_matcher_control as control
from speed_measurement import sampled_speed
import step03_algorithm_replay as replay
import step04_cap_speed_test as speed_runner
import step02_control_test as diagnostic
from replay_metrics import write_metrics


def load_old(name, filename):
    path = ROOT / 'tests' / 'baseline_v220' / filename
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Clock:
    def __init__(self): self.now = 0.0
    def perf_counter(self): return self.now
    def sleep(self, value): self.now += max(value, 0.0)


class FakeMatcher:
    """5 Hz observations; accepts a move after two writes, without hardware."""
    timeout_s = 0.1
    discarded_byte_counts = {}
    discarded_bytes_total = 0
    def __init__(self, clock, accept=True):
        self.clock = clock
        self.next_frame = 0.2
        self.last_rx = 0.0
        self.caps = (220.0, 460.0)
        self.sent = []
        self.accept = accept
    def discard_pending_input(self): pass
    def open(self): pass
    def close(self): pass
    def read_one_frame(self, max_wait_s=2):
        if self.next_frame > self.clock.now + max_wait_s + 1e-10:
            self.clock.sleep(max_wait_s)
            return None
        self.clock.now = max(self.clock.now, self.next_frame)
        self.next_frame += 0.2
        self.last_rx = self.clock.now
        return dict(perf_counter=self.clock.now, c1_pf=self.caps[0], c2_pf=self.caps[1])
    def send_manual_caps(self, c1, c2, tx_counter, guard_delay_s):
        self.clock.now = max(self.clock.now, self.last_rx + guard_delay_s)
        tx = dict(perf_counter=self.clock.now, tx_counter=tx_counter,
                  tx_counter_hex=hex(tx_counter), target_c1_pf=c1, target_c2_pf=c2)
        self.sent.append(tx)
        if self.accept and len(self.sent) >= 2: self.caps = (c1, c2)
        self.clock.sleep(0.002)
        return tx


CFG = dict(send_strategy='preactivate_then_single', preactivation_delay_s=0.05,
           double_pulse_interval_s=0.05, send_guard_delay_s=0.04,
           stable_frame_count=3, post_success_delay_s=0.35, target_timeout_s=3)
HW = dict(matcher=dict(c1_min_pf=50, c1_max_pf=500, c2_min_pf=100, c2_max_pf=1500))


class OfflineTests(unittest.TestCase):
    def setUp(self):
        blocker = patch.object(protocol.serial, 'Serial', side_effect=AssertionError('Hardware forbidden in offline tests'))
        blocker.start()
        self.addCleanup(blocker.stop)
    def run_target(self, module=control, cfg=None, target=(230, 460), accept=True):
        clock = Clock()
        client = FakeMatcher(clock, accept=accept)
        with patch.object(module, 'time', clock):
            result = module.execute_target(client, *target, cfg or CFG, HW)
        return result, client

    def test_reproduces_old_gap_and_fixes_it(self):
        old = load_old('old_control', 'reliable_matcher_control.py')
        _, client = self.run_target(old)
        self.assertAlmostEqual(client.sent[1]['perf_counter'] - client.sent[0]['perf_counter'], .01)
        for strategy in ('double_pulse', 'preactivate_then_single'):
            for gap in (.02, .05, .1, .2, .5):
                cfg = {**CFG, 'send_strategy': strategy, 'preactivation_delay_s': gap,
                       'double_pulse_interval_s': gap}
                result, client = self.run_target(cfg=cfg)
                self.assertEqual(result['success_flag'], 1)
                self.assertAlmostEqual(client.sent[1]['perf_counter'] - client.sent[0]['perf_counter'], gap)

    def test_wall_time_and_strategy_success(self):
        r, _ = self.run_target()
        self.assertEqual(r['first_send_success'], '')
        self.assertEqual(r['first_strategy_success'], 1)
        self.assertEqual(r['retry_frame_count'], 0)
        self.assertEqual(r['physical_frame_count'], 2)
        self.assertAlmostEqual(r['execute_wall_s'], r['before_first_send_s'] +
                               r['first_send_to_stable_s'] + r['after_stable_s'])
        self.assertAlmostEqual(r['arrive_to_stable_s'], .4)
        self.assertGreaterEqual(r['after_stable_s'], .35 - 1e-9)
        self.assertEqual(r['c1_speed_status'], 'insufficient_interior_samples')

    def test_noop_still_measures_observation_cost(self):
        r, client = self.run_target(target=(220, 460))
        self.assertEqual(r['movement_required'], 0)
        self.assertEqual(len(client.sent), 0)
        self.assertAlmostEqual(r['execute_wall_s'], .6)

    def test_unexpected_motion_aborts_before_retry_or_second_pulse(self):
        class ExcursionMatcher(FakeMatcher):
            def read_one_frame(self, max_wait_s=2):
                frame = super().read_one_frame(max_wait_s)
                if frame is not None and self.sent:
                    frame['c2_pf'] = 99.8
                return frame
        for strategy in ('retry', 'single', 'double_pulse', 'preactivate_then_single'):
            clock = Clock()
            client = ExcursionMatcher(clock)
            cfg = {**CFG, 'send_strategy': strategy,
                   'double_pulse_interval_s': .5, 'preactivation_delay_s': .5}
            with patch.object(control, 'time', clock):
                with self.assertRaises(control.UnexpectedPositionError):
                    control.execute_target(client, 230, 470, cfg, HW)
            self.assertEqual(len(client.sent), 1)

    def test_position_guard_allows_normal_both_directions(self):
        for start, target in (((100, 200), (450, 1000)), ((450, 1000), (100, 200))):
            for position in (start, target, (275, 600)):
                control.assert_expected_position(dict(c1_pf=position[0],c2_pf=position[1]),
                                                 start, target, (1,1))
        for value in (99.8, 1500, float('nan')):
            with self.assertRaises(control.UnexpectedPositionError):
                control.assert_expected_position(dict(c1_pf=220,c2_pf=value),
                                                 (220,460),(220,470),(1,1))

    def test_timeout_not_disguised_as_success_time(self):
        r, _ = self.run_target(accept=False)
        self.assertEqual(r['success_flag'], 0)
        self.assertTrue(math.isnan(r['first_send_to_stable_s']))
        self.assertGreaterEqual(r['execute_wall_s'], 3)

    def test_parser_old_loses_adjacent_26_byte_frame(self):
        old = load_old('old_protocol', 'legacy/matcher_protocol_core_old.py')
        frames = [b'\x55\xab' + bytes([i]) + bytes(23) for i in range(4)]
        client = old.RFMatcherClient('OFFLINE')
        client.rx_buffer.extend(b''.join(frames))
        got = []
        while True:
            f = client._try_extract_one_frame()
            if f is None: break
            got.append(f[2])
        self.assertEqual(got, [0, 2])
        client = protocol.RFMatcherClient('OFFLINE')
        client.rx_buffer.extend(b''.join(frames))
        self.assertEqual([client._extract_frame()[2] for _ in frames], [0, 1, 2, 3])

    def test_parser_chunk_boundaries(self):
        frames = [b'\x55\xab' + bytes([i]) + bytes(23) for i in range(4)]
        stream = b'noise' + frames[0] + b'\xff' + b''.join(frames[1:])
        for size in (1, 2, 7, 26, 27, 4096):
            client = protocol.RFMatcherClient('OFFLINE')
            got = []
            for offset in range(0, len(stream), size):
                client.rx_buffer.extend(stream[offset:offset+size])
                while True:
                    f = client._extract_frame()
                    if f is None: break
                    got.append(f)
            self.assertEqual(got, frames)

    def test_truncated_packet_resynchronization(self):
        good = bytes.fromhex('55 ab 96 01 01 11 b3 00 23 ff f3 01 9f 0f f2 02 00 00 5e 00 00 00 00 00 01 01')
        for cut in range(2, 26):
            for size in (1, 2, 7, 26, 27, 4096):
                client = protocol.RFMatcherClient('OFFLINE')
                stream = good[:cut] + good + b'\xff'
                got = []
                for offset in range(0, len(stream), size):
                    chunk = stream[offset:offset+size]
                    client.rx_buffer.extend(chunk)
                    client.rx_read_times.extend([float(offset)] * len(chunk))
                    while True:
                        frame = client._extract_frame()
                        if frame is None: break
                        got.append(frame)
                self.assertEqual(got, [good], (cut, size))
                self.assertEqual(client.truncated_frames_total, 1)

    def test_payload_header_without_status_prefix_is_preserved(self):
        good = bytearray(bytes.fromhex('55 ab 96 01 01 11 b3 00 23 ff f3 01 9f 0f f2 02 00 00 5e 00 00 00 00 00 01 01'))
        good[14:20] = bytes.fromhex('55 ab 00 7f 7f 7f')
        client = protocol.RFMatcherClient('OFFLINE')
        client.rx_buffer.extend(good)
        self.assertEqual(client._extract_frame(), bytes(good))

    def test_modem_lines_configured_before_open_without_writes(self):
        class SerialStub:
            def __init__(self):
                self.is_open = False
                self.port = None
            def open(self):
                self.open_state = (self.port, self.dtr, self.rts)
                self.is_open = True
            def reset_input_buffer(self): pass
            def reset_output_buffer(self): pass
            def close(self): self.is_open = False
        stub = SerialStub()
        with patch.object(protocol.serial, 'Serial', return_value=stub) as constructor:
            client = protocol.RFMatcherClient('OFFLINE', dtr_enabled=False, rts_enabled=False)
            client.open()
            self.assertIsNone(constructor.call_args.kwargs['port'])
            self.assertEqual(stub.open_state, ('OFFLINE', False, False))
            client.close()

    def test_receiving_never_reconfigures_serial_timeout(self):
        payload = bytes.fromhex('55 ab 96 01 01 11 b3 00 23 ff f3 01 9f 0f f2 02 00 00 5e 00 00 00 00 00 01 01')
        class NoReconfigureSerial:
            is_open = True
            in_waiting = len(payload)
            @property
            def timeout(self): return 0
            @timeout.setter
            def timeout(self, value): raise AssertionError('Serial reconfiguration during receive')
            def read(self, count):
                self.in_waiting = 0
                self.count = count
                return payload
        clock = Clock()
        client = protocol.RFMatcherClient('OFFLINE')
        client.ser = NoReconfigureSerial()
        with patch.object(protocol, 'time', clock):
            frame = client.read_one_frame(.005)
            self.assertEqual(frame['c2_pf'], 399.9)
            self.assertEqual(client.ser.count, len(payload))
            self.assertIsNone(client.read_one_frame(.005))
            self.assertAlmostEqual(clock.now, .005)

    def test_serial_read_honors_short_deadline(self):
        clock = Clock()
        class Serial:
            is_open = True
            in_waiting = 0
            timeout = .1
            def read(self, count):
                clock.sleep(self.timeout)
                return b''
        client = protocol.RFMatcherClient('OFFLINE')
        client.ser = Serial()
        with patch.object(protocol, 'time', clock):
            self.assertIsNone(client.read_one_frame(.005))
        self.assertAlmostEqual(clock.now, .005)
        self.assertAlmostEqual(client.ser.timeout, .1)

    def test_same_read_batch_has_same_timestamp(self):
        clock = Clock()
        stream = (b'\x55\xab' + bytes(24)) * 3
        class Serial:
            is_open = True
            timeout = .1
            def __init__(self): self.data = stream
            @property
            def in_waiting(self): return len(self.data)
            def read(self, count):
                out, self.data = self.data[:count], self.data[count:]
                return out
        client = protocol.RFMatcherClient('OFFLINE')
        client.ser = Serial()
        with patch.object(protocol, 'time', clock):
            values = [client.read_one_frame()['perf_counter'] for _ in range(3)]
        self.assertEqual(values, [0, 0, 0])

    def test_old_speed_formula_can_report_100_for_unresolved_jump(self):
        # Synthetic 20 pF jump already complete at first observation, next
        # stable sample 0.2 s later: old formula reports 100 regardless of
        # whether the true move took 10 ms or 100 ms.
        self.assertEqual(20 / (.4 - .2), 100)
        frames = [dict(perf_counter=t, c1_pf=220) for t in (.2, .4)]
        result = sampled_speed(frames, 'c1', 200, 220, 1, True)
        self.assertTrue(math.isnan(result['c1_sampled_speed_pf_s']))

    def test_sampled_slope_excludes_endpoint_dwell(self):
        frames = [dict(perf_counter=t, c1_pf=v) for t, v in
                  [(0, 200), (.2, 210), (.4, 220), (.6, 230), (.8, 240), (1, 240)]]
        r = sampled_speed(frames, 'c1', 200, 240, 1, True)
        self.assertEqual(r['c1_speed_status'], 'sampled_slope_only')
        self.assertAlmostEqual(r['c1_sampled_speed_pf_s'], 50)

    def test_failed_and_unexecuted_samples_remain_in_metrics(self):
        expected = pd.DataFrame([
            dict(method='T', sample_order=1, sample_id='a', command_order=1),
            dict(method='T', sample_order=1, sample_id='a', command_order=2),
            dict(method='T', sample_order=2, sample_id='b', command_order=1)])
        records = [dict(repeat_index=1, method='T', sample_order=1, sample_id='a',
                        success_flag=0, execute_wall_s=3.5, first_send_to_stable_s=math.nan)]
        with tempfile.TemporaryDirectory() as directory:
            metric = write_metrics(directory, records, expected, 1, {'error':'timeout'})
            samples = pd.read_csv(Path(directory)/'sample_metrics.csv')
            self.assertEqual(metric['recorded_target_call_wall_s'], 3.5)
            self.assertFalse(metric['complete'])
            self.assertFalse(metric['successful_run'])
            self.assertEqual(samples.recorded_command_count.tolist(), [1, 0])
            self.assertEqual(samples.sample_success.tolist(), [0, 0])

    def make_replay_fixture(self, root):
        (root/'config').mkdir()
        (root/'data').mkdir()
        hw = dict(HW, safety=dict(enable_hardware_control=True,
                  matcher_self_test_completed=True, rf_input_disconnected_confirmed=True),
                  serial=dict(port='OFFLINE'))
        (root/'config/hardware.yaml').write_text(yaml.safe_dump(hw), encoding='utf-8')
        cfg = dict(algorithm=dict(name='Test', mode='command_sequence', input_file='data/input.csv'),
            experiment=dict(repeat_count=1, reset_before_run=True, initial_c1_pf=220,
                initial_c2_pf=460, continuous_samples=True, require_step02_pass=True), control=CFG)
        (root/'config/algorithm_replay.yaml').write_text(yaml.safe_dump(cfg), encoding='utf-8')
        pd.DataFrame([dict(method='Test', sample_order=1, sample_id='A', command_order=i,
                          target_c1_pf=220+i*10, target_c2_pf=460) for i in [1,2]]).to_csv(root/'data/input.csv',index=False)
        validation = dict(version='2.3.0', ready_for_algorithm_replay=True,
            validated_hardware={k:hw[k] for k in ('serial','matcher')},
            recommended_control_override=dict(send_strategy='preactivate_then_single', preactivation_delay_s=.05))
        (root/'outputs').mkdir()
        (root/'outputs/latest_communication_validation.json').write_text(json.dumps(validation), encoding='utf-8')
        return hw, validation

    def test_replay_end_to_end_success_and_failure_with_fake_hardware(self):
        for accept in (True, False):
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self.make_replay_fixture(root)
                clock = Clock()
                client = FakeMatcher(clock, accept=accept)
                with patch.multiple(replay, PROJECT_ROOT=root, OUTPUT_ROOT=root/'outputs',
                    HARDWARE_CONFIG=root/'config/hardware.yaml', REPLAY_CONFIG=root/'config/algorithm_replay.yaml',
                    time=clock), patch.object(replay,'build_client',return_value=client), \
                    patch.object(control, 'time', clock), redirect_stdout(io.StringIO()):
                    if accept: replay.main()
                    else:
                        with self.assertRaises(RuntimeError): replay.main()
                out = next((root/'outputs').glob('step03*'))
                metrics = json.loads((out/'run_metrics.json').read_text(encoding='utf-8'))
                samples = pd.read_csv(out/'sample_metrics.csv')
                self.assertEqual(metrics['successful_run'], accept)
                self.assertEqual(len(samples), 1)
                self.assertEqual(samples.recorded_command_count.iloc[0], 2 if accept else 1)
                self.assertTrue((out/'summary.txt').exists())
                self.assertGreater(metrics['run_wall_s'], metrics['recorded_target_call_wall_s'])

    def test_old_validation_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_replay_fixture(root)
            path = root/'outputs/latest_communication_validation.json'
            data = json.loads(path.read_text(encoding='utf-8')); data['version']='2.2.0'
            path.write_text(json.dumps(data))
            with patch.multiple(replay, OUTPUT_ROOT=root/'outputs', HARDWARE_CONFIG=root/'config/hardware.yaml'):
                with self.assertRaises(RuntimeError): replay.require_communication_validation({})

    def test_duplicate_and_nonfinite_commands_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'input.csv'
            base = dict(method='T', sample_id='A', sample_order=1, command_order=1,
                        target_c1_pf=220, target_c2_pf=460)
            for records in ([base, base], [{**base, 'target_c1_pf':float('inf')}]):
                pd.DataFrame(records).to_csv(path,index=False)
                with self.assertRaises(ValueError): replay.load_algorithm_table(path,'command_sequence')

    def test_speed_runner_end_to_end_with_fake_hardware(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, validation = self.make_replay_fixture(root)
            cfg = dict(experiment=dict(repeat_count=1,initial_c1_pf=220,initial_c2_pf=460,
                c1_targets_pf=[230], c2_targets_pf=[470]), control=CFG)
            (root/'config/cap_speed.yaml').write_text(yaml.safe_dump(cfg),encoding='utf-8')
            clock = Clock(); client=FakeMatcher(clock)
            with patch.multiple(speed_runner, ROOT=root, time=clock), \
                patch.object(speed_runner,'require_communication_validation',return_value=validation), \
                patch.object(speed_runner,'build_client',return_value=client), \
                patch.object(control,'time',clock), redirect_stdout(io.StringIO()):
                speed_runner.main()
            out=next((root/'outputs').glob('step04*'))
            df=pd.read_csv(out/'speed_results.csv')
            summary=json.loads((out/'summary.json').read_text(encoding='utf-8'))
            self.assertEqual(len(df),2)
            self.assertTrue(df.success_flag.eq(1).all())
            self.assertTrue(all(a['resolved_slope_count']==0 for a in summary['axes']))

    def test_step02_writes_current_validation_with_fake_hardware(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            self.make_replay_fixture(root)
            cfg = dict(control={**CFG, 'counter_sequence': [127, 128]}, control_test=dict(mode='mechanism_diagnostic',
                targets=[[230,460],[220,460]], diagnostic=dict(
                    single_frame=dict(enabled=False), preactivation=dict(enabled=False),
                    double_pulse=dict(enabled=True,intervals_s=[.05],repeat_count_per_interval=1),
                    selection=dict(minimum_success_rate=1,verification_repeat_count=1))))
            path=root/'config/communication_test.yaml'
            path.write_text(yaml.safe_dump(cfg),encoding='utf-8')
            clock=Clock();client=FakeMatcher(clock)
            with patch.multiple(diagnostic, OUTPUT_ROOT=root/'outputs',TEST_CONFIG=path,
                HARDWARE_CONFIG=root/'config/hardware.yaml'), \
                patch.object(diagnostic,'build_client',return_value=client), \
                patch.object(control,'time',clock), redirect_stdout(io.StringIO()):
                diagnostic.main()
            validation=json.loads((root/'outputs/latest_communication_validation.json').read_text(encoding='utf-8'))
            self.assertEqual(validation['version'],'2.3.0')
            self.assertTrue(validation['ready_for_algorithm_replay'])
            self.assertEqual(validation['verification_target_count'],2)
            self.assertEqual(validation['recommended_control_override']['counter_sequence'], [127, 128])

    def test_step02_excursion_writes_failure_without_recovery(self):
        class BadMatcher(FakeMatcher):
            def read_one_frame(self, max_wait_s=2):
                frame = super().read_one_frame(max_wait_s)
                if frame is not None and self.sent:
                    frame['c2_pf'] = 1500.0
                return frame
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_replay_fixture(root)
            cfg = dict(control=CFG, control_test=dict(mode='mechanism_diagnostic',
                targets=[[230,460]], diagnostic=dict(
                    single_frame=dict(enabled=True, observation_s=3, repeat_count=1),
                    preactivation=dict(enabled=False), double_pulse=dict(enabled=False))))
            path = root/'config/communication_test.yaml'
            path.write_text(yaml.safe_dump(cfg), encoding='utf-8')
            clock = Clock()
            client = BadMatcher(clock)
            with patch.multiple(diagnostic, OUTPUT_ROOT=root/'outputs', TEST_CONFIG=path,
                HARDWARE_CONFIG=root/'config/hardware.yaml'), \
                patch.object(diagnostic, 'build_client', return_value=client), \
                patch.object(control, 'time', clock), redirect_stdout(io.StringIO()):
                with self.assertRaises(control.UnexpectedPositionError):
                    diagnostic.main()
            validation = json.loads((root/'outputs/latest_communication_validation.json').read_text(encoding='utf-8'))
            self.assertEqual(validation['status'], 'failed')
            self.assertFalse(validation['ready_for_algorithm_replay'])
            self.assertEqual(len(client.sent), 1)
            out = next((root/'outputs').glob('step02*'))
            frames = pd.read_csv(out/'frame_log.csv')
            self.assertIn('1500', frames.abort_reason.dropna().iloc[0])


if __name__ == '__main__': unittest.main()
