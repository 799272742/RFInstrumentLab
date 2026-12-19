# -*- coding: utf-8 -*-
"""I/Q记录扫描 UTS3036A复频谱记录长度扫描的纯计算函数。

本模块不连接仪器，只负责：
1. 构造唯一扫描点；
2. 计算每个点的记录窗、等效基带点数和带宽约束；
3. 按“有效、带宽足够、记录窗最长”的原则推荐正式采集配置；
4. 汇总推荐点的重复验证稳定性。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

import numpy as np


@dataclass(frozen=True)
class IQRecordScanPoint:
    index: int
    name: str
    span_hz: float
    rbw_hz: float
    if_path_auto: bool
    if_path: str
    is_baseline: bool = False


def build_iq_record_scan_points(
    baseline: dict[str, Any],
    matrix: dict[str, Any],
) -> list[IQRecordScanPoint]:
    """生成扫描点并确保已验证基准点排在第一个且不重复。"""
    baseline_key = (
        float(baseline["span_hz"]),
        float(baseline["rbw_hz"]),
        bool(baseline["if_path_auto"]),
        str(baseline["if_path"]).upper(),
    )
    raw: list[tuple[str, float, float, bool, str, bool]] = [
        (
            str(baseline["name"]),
            baseline_key[0],
            baseline_key[1],
            baseline_key[2],
            baseline_key[3],
            True,
        )
    ]
    for mode in matrix["if_path_modes"]:
        for span in matrix["span_hz"]:
            for rbw in matrix["rbw_hz"]:
                auto = bool(mode["if_path_auto"])
                if_path = str(mode["if_path"]).upper()
                name = (
                    f"span_{float(span):.0f}_rbw_{float(rbw):.0f}_"
                    f"{str(mode['name'])}"
                )
                raw.append((name, float(span), float(rbw), auto, if_path, False))

    seen: set[tuple[float, float, bool, str]] = set()
    points: list[IQRecordScanPoint] = []
    for name, span, rbw, auto, if_path, is_baseline in raw:
        key = (span, rbw, auto, if_path)
        if key in seen:
            continue
        seen.add(key)
        points.append(
            IQRecordScanPoint(
                index=len(points) + 1,
                name=name,
                span_hz=span,
                rbw_hz=rbw,
                if_path_auto=auto,
                if_path=if_path,
                is_baseline=is_baseline,
            )
        )
    return points


def calculate_iq_record_capture_metrics(
    *,
    time_iq_points: int,
    time_step_s: float,
    reported_total_scan_time_s: float,
    finite_pair_fraction: float,
    magnitude_rms_v: float,
    magnitude_peak_v: float,
    actual_span_hz: float,
    actual_rbw_hz: float,
    actual_if_path_auto: bool,
    actual_if_path: str,
    reference_sample_rate_sps: float,
    occupied_full_bandwidth_hz: float,
    span_guard_factor: float,
    sample_rate_guard_factor: float,
    minimum_record_duration_s: float,
) -> dict[str, Any]:
    """计算单个配置点是否满足正式DPD采集的基础带宽和记录窗条件。"""
    points = int(time_iq_points)
    dt = float(time_step_s)
    sample_rate = float(1.0 / dt) if dt > 0 else float("nan")
    record_duration = float(points * dt) if points > 0 and dt > 0 else float("nan")
    equivalent_reference_points = (
        float(record_duration * reference_sample_rate_sps)
        if np.isfinite(record_duration)
        else float("nan")
    )
    minimum_span = float(occupied_full_bandwidth_hz * span_guard_factor)
    minimum_sample_rate = float(
        occupied_full_bandwidth_hz * sample_rate_guard_factor
    )
    checks = {
        "finite_pairs_ok": bool(finite_pair_fraction >= 1.0),
        "record_duration_ok": bool(
            np.isfinite(record_duration)
            and record_duration >= minimum_record_duration_s
        ),
        "span_covers_signal_ok": bool(
            np.isfinite(actual_span_hz) and actual_span_hz >= minimum_span
        ),
        "complex_sample_rate_ok": bool(
            np.isfinite(sample_rate) and sample_rate >= minimum_sample_rate
        ),
        "rms_ok": bool(np.isfinite(magnitude_rms_v) and magnitude_rms_v > 0.0),
        "point_count_ok": points > 0,
    }
    return {
        "time_iq_points": points,
        "time_step_s": dt,
        "sample_rate_sps": sample_rate,
        "record_duration_s": record_duration,
        "record_duration_us": record_duration * 1e6,
        "reported_total_scan_time_s": float(reported_total_scan_time_s),
        "equivalent_reference_points": equivalent_reference_points,
        "finite_pair_fraction": float(finite_pair_fraction),
        "magnitude_rms_v": float(magnitude_rms_v),
        "magnitude_peak_v": float(magnitude_peak_v),
        "actual_span_hz": float(actual_span_hz),
        "actual_rbw_hz": float(actual_rbw_hz),
        "actual_if_path_auto": bool(actual_if_path_auto),
        "actual_if_path": str(actual_if_path),
        "minimum_required_span_hz": minimum_span,
        "minimum_required_sample_rate_sps": minimum_sample_rate,
        **checks,
        "eligible_for_recommendation": bool(all(checks.values())),
    }


def recommend_iq_record_configuration(
    rows: Iterable[dict[str, Any]],
    *,
    prefer_if_path_auto_when_tied: bool,
) -> dict[str, Any]:
    """从有效扫描结果中推荐最长时间窗配置，并保留完整排序证据。"""
    all_rows = [dict(row) for row in rows]
    eligible = [row for row in all_rows if bool(row.get("eligible_for_recommendation"))]
    if not eligible:
        return {
            "recommended": None,
            "eligible_count": 0,
            "total_count": len(all_rows),
            "ranking_basis": (
                "无配置同时满足有效I/Q、信号带宽覆盖、复采样率和最小记录窗要求"
            ),
            "ranked_names": [],
        }

    def key(row: dict[str, Any]) -> tuple[float, float, int, float]:
        auto_preference = 1 if (
            prefer_if_path_auto_when_tied and bool(row.get("actual_if_path_auto"))
        ) else 0
        return (
            float(row["record_duration_s"]),
            float(row["time_iq_points"]),
            auto_preference,
            -float(row.get("total_point_duration_s", float("inf"))),
        )

    ranked = sorted(eligible, key=key, reverse=True)
    best = dict(ranked[0])
    best["recommendation_reason"] = (
        "在满足复数I/Q有效性、信号带宽覆盖和采样率约束的配置中，"
        "该点的记录时间窗最长；若记录窗相同，则优先点数更多、自动中频路径和耗时更短。"
    )
    return {
        "recommended": best,
        "eligible_count": len(eligible),
        "total_count": len(all_rows),
        "ranking_basis": (
            "先要求有效I/Q与带宽/采样率合格，再按记录时间窗、点数、自动IF和耗时排序"
        ),
        "ranked_names": [str(row.get("point_name", "")) for row in ranked],
    }


def summarize_iq_record_recommended_validation(
    rows: list[dict[str, Any]],
    *,
    maximum_point_count_peak_to_peak: int,
    maximum_sample_rate_relative_peak_to_peak: float,
) -> dict[str, Any]:
    if not rows:
        raise ValueError("I/Q记录扫描推荐配置重复验证结果为空")
    valid = [bool(row.get("capture_valid")) for row in rows]
    point_counts = np.asarray(
        [float(row.get("time_iq_points", np.nan)) for row in rows], dtype=np.float64
    )
    sample_rates = np.asarray(
        [float(row.get("sample_rate_sps", np.nan)) for row in rows], dtype=np.float64
    )
    finite = bool(np.all(np.isfinite(point_counts)) and np.all(np.isfinite(sample_rates)))
    point_ptp = int(np.ptp(point_counts)) if finite else -1
    rate_mean = float(np.mean(sample_rates)) if finite else float("nan")
    rate_relative_ptp = (
        float(np.ptp(sample_rates) / rate_mean)
        if finite and rate_mean > 0
        else float("inf")
    )
    checks = {
        "all_captures_valid": all(valid),
        "point_count_stable": point_ptp <= int(maximum_point_count_peak_to_peak),
        "sample_rate_stable": rate_relative_ptp
        <= float(maximum_sample_rate_relative_peak_to_peak),
    }
    return {
        "repetition_count": len(rows),
        "valid_capture_count": sum(valid),
        "point_count_mean": float(np.mean(point_counts)) if finite else float("nan"),
        "point_count_peak_to_peak": point_ptp,
        "sample_rate_mean_sps": rate_mean,
        "sample_rate_peak_to_peak_sps": (
            float(np.ptp(sample_rates)) if finite else float("nan")
        ),
        "sample_rate_relative_peak_to_peak": rate_relative_ptp,
        **checks,
        "validation_ok": bool(all(checks.values())),
    }
