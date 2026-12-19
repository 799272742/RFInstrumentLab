import numpy as np
from scipy import ndimage
from dpd_lab._verified_core.processing.unique_alignment import generate_unique_iq, align_unique_iq_capture

def _periodic_interp(x,pos):
    c=np.asarray(pos)[None,:]
    return ndimage.map_coordinates(x.real,c,order=3,mode="wrap",prefilter=True)+1j*ndimage.map_coordinates(x.imag,c,order=3,mode="wrap",prefilter=True)

def test_alignment_across_reference_wrap_boundary():
    w=generate_unique_iq(sample_rate_sps=2e6,sequence_sample_count=4096,upload_sample_count=4096,occupied_half_bandwidth_hz=400e3,amplitude_peak=.45,random_seed=13567)
    reported=6.953103182e6; effective=6.90046e6; start=4074.6; n=np.arange(1001,dtype=float)
    ref=_periodic_interp(w.reference_iq,(start+n*w.sample_rate_sps/effective)%4096)
    measured=.0195*np.exp(1j*.7)*ref
    r=align_unique_iq_capture(w,measured,reported,maximum_sample_rate_error_ppm=12000,coarse_sample_rate_grid_points=21,coarse_peak_exclusion_output_samples=32,optimizer_start_count=3,optimizer_max_iterations=500)
    err=((r.reference_start_sample-start+2048)%4096)-2048
    assert abs(err)<0.3; assert r.normalized_correlation>0.995; assert r.position_psr_db>6


def test_reference_boundary_marker_for_observed_start_position():
    from dpd_lab._verified_core.pipelines.unique_iq_alignment import (
        _reference_capture_crosses_boundary,
    )

    crosses, advance = _reference_capture_crosses_boundary(
        start_sample=4074.6,
        measured_points=1001,
        reference_sample_rate_sps=2_000_000.0,
        estimated_output_sample_rate_sps=6_900_400.0,
        sequence_sample_count=4096,
    )
    assert crosses is True
    assert advance > 280.0

    crosses, _ = _reference_capture_crosses_boundary(
        start_sample=1000.0,
        measured_points=1001,
        reference_sample_rate_sps=2_000_000.0,
        estimated_output_sample_rate_sps=6_900_400.0,
        sequence_sample_count=4096,
    )
    assert crosses is False
