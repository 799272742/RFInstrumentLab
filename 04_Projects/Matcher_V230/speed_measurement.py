"""Estimate a sampled capacitance slope, never infer full-travel motor speed.

Only intermediate points are used: endpoint dwell/stability frames cannot
produce a speed estimate. Host reception timing is not a device timestamp.
"""
import math
import statistics


def sampled_speed(frames, axis, start, target, tolerance, success, min_span_s=0.4):
    result = {f"{axis}_speed_status": "insufficient_interior_samples",
              f"{axis}_sampled_speed_pf_s": math.nan,
              f"{axis}_interior_sample_count": 0, f"{axis}_sample_span_s": 0.0}
    if not success or abs(target - start) <= tolerance:
        result[f"{axis}_speed_status"] = "failed_target" if not success else "no_motion_required"
        return result
    low, high = sorted((start, target))
    points = [(float(f["perf_counter"]), float(f[f"{axis}_pf"])) for f in frames
              if low + tolerance < float(f[f"{axis}_pf"]) < high - tolerance]
    result[f"{axis}_interior_sample_count"] = len(points)
    if len(points) < 3:
        return result
    times, values = zip(*points)
    span = times[-1] - times[0]
    result[f"{axis}_sample_span_s"] = span
    if any(b <= a for a, b in zip(times, times[1:])) or span < min_span_s - 1e-9:
        result[f"{axis}_speed_status"] = "insufficient_time_resolution"
        return result
    direction = 1 if target > start else -1
    if any(direction * (b - a) < -tolerance for a, b in zip(values, values[1:])):
        result[f"{axis}_speed_status"] = "nonmonotonic_trace"
        return result
    mt, mv = statistics.mean(times), statistics.mean(values)
    slope = sum((t - mt) * (v - mv) for t, v in points) / sum((t - mt)**2 for t in times)
    if direction * slope <= 0:
        result[f"{axis}_speed_status"] = "no_resolved_progress"
        return result
    result[f"{axis}_speed_status"] = "sampled_slope_only"
    result[f"{axis}_sampled_speed_pf_s"] = abs(slope)
    return result
