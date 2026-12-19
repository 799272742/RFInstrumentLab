import numpy as np
from dpd_lab._verified_core.processing.periodic_tools import generate_periodic_iq

def test_periodic_waveform_is_deterministic():
    a=generate_periodic_iq(sample_rate_sps=2e6,fundamental_sample_count=96,upload_sample_count=4032,occupied_half_bandwidth_hz=400e3,amplitude_peak=.45,random_seed=13560)
    b=generate_periodic_iq(sample_rate_sps=2e6,fundamental_sample_count=96,upload_sample_count=4032,occupied_half_bandwidth_hz=400e3,amplitude_peak=.45,random_seed=13560)
    assert np.array_equal(a.upload_iq,b.upload_iq); assert a.period_s==48e-6
