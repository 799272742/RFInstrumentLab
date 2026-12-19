# -*- coding: utf-8 -*-
"""长周期唯一I/Q对齐长周期唯一伪随机I/Q生成与全周期位置对齐。"""
from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path
from typing import Any
import numpy as np
from scipy import ndimage, optimize, signal

@dataclass(frozen=True)
class UniqueIQWaveform:
    reference_iq: np.ndarray
    upload_iq: np.ndarray
    sample_rate_sps: float
    occupied_half_bandwidth_hz: float
    random_seed: int
    amplitude_peak: float
    @property
    def sequence_sample_count(self) -> int: return int(self.reference_iq.size)
    @property
    def upload_sample_count(self) -> int: return int(self.upload_iq.size)
    @property
    def period_s(self) -> float: return float(self.sequence_sample_count/self.sample_rate_sps)

@dataclass(frozen=True)
class UniqueSequenceIQAlignmentResult:
    orientation: str
    reported_output_sample_rate_sps: float
    estimated_output_sample_rate_sps: float
    sample_rate_error_ppm: float
    reference_start_sample: float
    reference_start_time_s: float
    frequency_offset_hz: float
    complex_gain: complex
    complex_offset: complex
    normalized_correlation: float
    nmse_db: float
    evm_percent: float
    position_psr_db: float
    position_peak_margin: float
    coarse_normalized_correlation: float
    optimizer_success: bool
    optimizer_function_evaluations: int
    optimizer_objective: float
    reference_aligned: np.ndarray
    measured_corrected: np.ndarray
    fitted_output: np.ndarray
    error: np.ndarray


def _validate_iq(values: np.ndarray, name: str, minimum: int=16) -> np.ndarray:
    x=np.asarray(values,dtype=np.complex128)
    if x.ndim!=1 or x.size<minimum: raise ValueError(f"{name}必须是一维复数数组且至少{minimum}点")
    if not np.all(np.isfinite(x.real)) or not np.all(np.isfinite(x.imag)): raise ValueError(f"{name}包含NaN或Inf")
    return x


def generate_unique_iq(*, sample_rate_sps: float, sequence_sample_count: int,
    upload_sample_count: int, occupied_half_bandwidth_hz: float,
    amplitude_peak: float, random_seed: int) -> UniqueIQWaveform:
    if sample_rate_sps<=0: raise ValueError("采样率必须大于0")
    if sequence_sample_count<1024 or sequence_sample_count%8: raise ValueError("唯一序列至少1024点且必须为8的整数倍")
    if upload_sample_count<sequence_sample_count or upload_sample_count%sequence_sample_count: raise ValueError("上传点数必须是唯一序列点数的整数倍")
    if not 0<occupied_half_bandwidth_hz<sample_rate_sps/2: raise ValueError("占用半带宽非法")
    if not 0<amplitude_peak<=1: raise ValueError("峰值幅度必须位于(0,1]")
    f=np.fft.fftfreq(sequence_sample_count,d=1/sample_rate_sps)
    bin_hz=sample_rate_sps/sequence_sample_count
    active=(np.abs(f)<=occupied_half_bandwidth_hz)&(np.abs(f)>=0.5*bin_hz)
    rng=np.random.default_rng(int(random_seed))
    phases=rng.integers(0,4,size=int(active.sum()))
    spectrum=np.zeros(sequence_sample_count,dtype=np.complex128)
    spectrum[active]=np.exp(1j*(np.pi/4+phases*np.pi/2))
    ref=np.fft.ifft(spectrum); ref-=np.mean(ref)
    peak=float(np.max(np.abs(ref)))
    if peak<=0: raise RuntimeError("唯一参考波形峰值为0")
    ref*=float(amplitude_peak)/peak
    upload=np.tile(ref,upload_sample_count//sequence_sample_count)
    return UniqueIQWaveform(ref.astype(np.complex128),upload.astype(np.complex128),float(sample_rate_sps),float(occupied_half_bandwidth_hz),int(random_seed),float(amplitude_peak))


def build_unique_iq_ascii_iq_payload(waveform: UniqueIQWaveform, decimal_places: int) -> bytes:
    if not 1<=int(decimal_places)<=15: raise ValueError("CSV小数位数必须位于1～15")
    fmt=f"{{:.{int(decimal_places)}f}},{{:.{int(decimal_places)}f}}\n"
    return ''.join(fmt.format(float(v.real),float(v.imag)) for v in waveform.upload_iq).encode('utf-8')


def calculate_unique_iq_reference_metrics(w: UniqueIQWaveform) -> dict[str,Any]:
    return {'sample_rate_sps':w.sample_rate_sps,'sequence_sample_count':w.sequence_sample_count,
        'upload_sample_count':w.upload_sample_count,'period_s':w.period_s,'period_us':w.period_s*1e6,
        'occupied_half_bandwidth_hz':w.occupied_half_bandwidth_hz,'random_seed':w.random_seed,
        'magnitude_peak':float(np.max(np.abs(w.reference_iq))),
        'magnitude_rms':float(np.sqrt(np.mean(np.abs(w.reference_iq)**2))),
        'i_mean':float(np.mean(w.reference_iq.real)),'q_mean':float(np.mean(w.reference_iq.imag))}


def save_unique_iq_reference_files(directory: Path,w:UniqueIQWaveform)->dict[str,str]:
    directory.mkdir(parents=True,exist_ok=True)
    csvp=directory/'unique_iq_reference.csv'; npzp=directory/'unique_iq_reference.npz'
    np.savetxt(csvp,np.column_stack((np.arange(w.sequence_sample_count)/w.sample_rate_sps,w.reference_iq.real,w.reference_iq.imag)),delimiter=',',header='time_s,i,q',comments='',fmt='%.12e')
    np.savez_compressed(npzp,reference_iq=w.reference_iq,upload_iq=w.upload_iq,sample_rate_sps=w.sample_rate_sps,period_s=w.period_s)
    return {'reference_csv':str(csvp),'reference_npz':str(npzp)}


def _periodic_interpolate(reference:np.ndarray,positions:np.ndarray,order:int)->np.ndarray:
    coords=np.asarray(positions,dtype=np.float64)[None,:]
    real=ndimage.map_coordinates(reference.real,coords,order=int(order),mode='wrap',prefilter=True)
    imag=ndimage.map_coordinates(reference.imag,coords,order=int(order),mode='wrap',prefilter=True)
    return real+1j*imag


def _fit_metrics(reference:np.ndarray,measured:np.ndarray):
    reference_centered=reference-np.mean(reference)
    measured_centered=measured-np.mean(measured)
    er=float(np.vdot(reference_centered,reference_centered).real); em=float(np.vdot(measured_centered,measured_centered).real)
    if er<=0 or em<=0: return 0.0,0j,0j,float('inf'),float('inf')
    gain=np.vdot(reference_centered,measured_centered)/er
    offset=np.mean(measured)-gain*np.mean(reference)
    fitted=gain*reference+offset; error=measured-fitted
    ee=float(np.vdot(error,error).real); ef=float(np.vdot(fitted-np.mean(fitted),fitted-np.mean(fitted)).real)
    corr=float(abs(np.vdot(reference_centered,measured_centered))/np.sqrt(er*em))
    nmse=float(10*np.log10(ee/em)) if ee>0 else float('-inf')
    evm=float(100*np.sqrt(ee/ef)) if ef>0 else float('inf')
    return corr,complex(gain),complex(offset),nmse,evm


def _estimate_cfo(reference: np.ndarray, measured: np.ndarray, sample_rate_sps: float, maximum_frequency_offset_hz: float) -> float:
    product = measured * np.conj(reference)
    magnitude = np.abs(product)
    threshold = np.percentile(magnitude, 25.0)
    valid = magnitude >= threshold
    if np.count_nonzero(valid) < 32:
        valid = np.ones(product.size, dtype=bool)
    phase = np.unwrap(np.angle(product[valid]))
    index = np.flatnonzero(valid).astype(np.float64)
    weights = np.maximum(magnitude[valid], 1.0e-15)
    design = np.column_stack((index, np.ones(index.size)))
    weighted = design * np.sqrt(weights)[:, None]
    target = phase * np.sqrt(weights)
    slope, _ = np.linalg.lstsq(weighted, target, rcond=None)[0]
    value = float(slope * sample_rate_sps / (2.0 * np.pi))
    return float(np.clip(value, -maximum_frequency_offset_hz, maximum_frequency_offset_hz))


def _coarse_search(reference,measured,input_fs,reported_fs,max_ppm,grid_points,evaluate_conjugated,exclusion):
    m=measured.size; orientations=[('normal',measured-np.mean(measured))]
    if evaluate_conjugated:
        conjugated=np.conj(measured); orientations.append(('conjugated',conjugated-np.mean(conjugated)))
    fs_values=np.linspace(reported_fs*(1-max_ppm*1e-6),reported_fs*(1+max_ppm*1e-6),int(grid_points))
    best=None
    for fs in fs_values:
        cycle_points=int(round(reference.size*fs/input_fs))
        cycle=signal.resample(reference,cycle_points)
        extended=np.concatenate((cycle,cycle[:m-1]))
        window=np.ones(m)
        segment_energy_raw=signal.convolve(np.abs(extended)**2,window,mode='valid',method='fft').real
        segment_sum=signal.convolve(extended,window,mode='valid',method='fft')
        segment_energy=np.maximum(segment_energy_raw-np.abs(segment_sum)**2/m,1.0e-30)
        for orientation,current in orientations:
            corr=signal.correlate(extended,current,mode='valid',method='fft')
            denom=np.sqrt(np.maximum(segment_energy,1e-30)*float(np.vdot(current,current).real))
            scores=np.abs(corr)/denom
            index=int(np.argmax(scores)); score=float(scores[index])
            mask=np.ones(cycle_points,dtype=bool)
            for delta in range(-int(exclusion),int(exclusion)+1): mask[(index+delta)%cycle_points]=False
            second=float(np.max(scores[mask])) if np.any(mask) else 0.0
            psr=float(20*np.log10(max(score,1e-15)/max(second,1e-15)))
            margin=float(score-second)
            if best is None or score>best['score']:
                best={'score':score,'second':second,'psr_db':psr,'margin':margin,'fs':float(fs),'cycle_points':cycle_points,'index':index,'orientation':orientation}
    if best is None: raise RuntimeError("唯一序列粗搜索未产生结果")
    return best


def align_unique_iq_capture(waveform:UniqueIQWaveform, measured_iq:np.ndarray, reported_output_sample_rate_sps:float,
    *,remove_reference_dc:bool=True,remove_measured_dc:bool=True,evaluate_conjugated_iq:bool=True,
    maximum_sample_rate_error_ppm:float=12000.0,coarse_sample_rate_grid_points:int=25,
    coarse_peak_exclusion_output_samples:int=32,maximum_frequency_offset_hz:float=5000.0,
    optimizer_max_iterations:int=700,optimizer_tolerance:float=1e-8,optimizer_start_count:int=5,
    interpolation_order:int=3)->UniqueSequenceIQAlignmentResult:
    reference=_validate_iq(waveform.reference_iq,'reference_iq',1024).copy(); measured=_validate_iq(measured_iq,'measured_iq').copy()
    if remove_reference_dc: reference-=np.mean(reference)
    # 长周期短截取的局部均值属于有效信号，不能直接从measured中减去。
    # 常量仪器DC由复增益+复偏置的仿射最小二乘模型吸收。
    if reported_output_sample_rate_sps<=0: raise ValueError("报告采样率必须大于0")
    coarse=_coarse_search(reference,measured,waveform.sample_rate_sps,reported_output_sample_rate_sps,
        maximum_sample_rate_error_ppm,coarse_sample_rate_grid_points,evaluate_conjugated_iq,coarse_peak_exclusion_output_samples)
    oriented=measured if coarse['orientation']=='normal' else np.conj(measured)
    n=np.arange(oriented.size,dtype=np.float64)
    fs_min=reported_output_sample_rate_sps*(1-maximum_sample_rate_error_ppm*1e-6)
    fs_max=reported_output_sample_rate_sps*(1+maximum_sample_rate_error_ppm*1e-6)
    start0=coarse['index']*waveform.sample_rate_sps/coarse['fs']
    def objective(params):
        start,fs=map(float,params)
        if fs<fs_min or fs>fs_max:
            return 10.0+abs(fs-np.clip(fs,fs_min,fs_max))/reported_output_sample_rate_sps
        pos=(start+n*waveform.sample_rate_sps/fs)%reference.size
        ref=_periodic_interpolate(reference,pos,interpolation_order)
        cfo=_estimate_cfo(ref,oriented,reported_output_sample_rate_sps,maximum_frequency_offset_hz)
        corrected=oriented*np.exp(-2j*np.pi*cfo*n/reported_output_sample_rate_sps)
        corr,_,_,_,_=_fit_metrics(ref,corrected)
        return float(1-corr*corr)
    starts=[]
    for ds in (0.0,-1.0,1.0,-2.0,2.0):
        if len(starts)>=int(optimizer_start_count): break
        starts.append(np.asarray([start0+ds,coarse['fs']],dtype=np.float64))
    best=None; evaluations=0
    for start in starts:
        result=optimize.minimize(objective,start,method='Nelder-Mead',options={'maxiter':int(optimizer_max_iterations),'xatol':float(optimizer_tolerance),'fatol':float(optimizer_tolerance),'adaptive':False})
        evaluations+=int(result.nfev)
        if best is None or float(result.fun)<float(best.fun): best=result
    if best is None: raise RuntimeError("唯一序列连续优化未产生结果")
    start,estimated_fs=map(float,best.x); start%=reference.size; estimated_fs=float(np.clip(estimated_fs,fs_min,fs_max))
    positions=(start+n*waveform.sample_rate_sps/estimated_fs)%reference.size
    reference_aligned=_periodic_interpolate(reference,positions,interpolation_order)
    cfo=_estimate_cfo(reference_aligned,oriented,reported_output_sample_rate_sps,maximum_frequency_offset_hz)
    measured_corrected=oriented*np.exp(-2j*np.pi*cfo*n/reported_output_sample_rate_sps)
    corr,gain,offset,nmse,evm=_fit_metrics(reference_aligned,measured_corrected)
    fitted=gain*reference_aligned+offset; error=measured_corrected-fitted
    error_ppm=float((estimated_fs/reported_output_sample_rate_sps-1)*1e6)
    return UniqueSequenceIQAlignmentResult(coarse['orientation'],float(reported_output_sample_rate_sps),estimated_fs,error_ppm,start,float(start/waveform.sample_rate_sps),cfo,gain,offset,corr,nmse,evm,float(coarse['psr_db']),float(coarse['margin']),float(coarse['score']),bool(best.success),evaluations,float(best.fun),reference_aligned,measured_corrected,fitted,error)


def unique_iq_alignment_summary(r:UniqueSequenceIQAlignmentResult)->dict[str,Any]:
    return {'orientation':r.orientation,'reported_output_sample_rate_sps':r.reported_output_sample_rate_sps,
        'estimated_output_sample_rate_sps':r.estimated_output_sample_rate_sps,'sample_rate_error_ppm':r.sample_rate_error_ppm,
        'reference_start_sample':r.reference_start_sample,'reference_start_time_s':r.reference_start_time_s,
        'frequency_offset_hz':r.frequency_offset_hz,'complex_gain_real':float(r.complex_gain.real),'complex_gain_imag':float(r.complex_gain.imag),
        'complex_gain_magnitude':float(abs(r.complex_gain)),'complex_gain_phase_rad':float(np.angle(r.complex_gain)),'complex_offset_real':float(r.complex_offset.real),'complex_offset_imag':float(r.complex_offset.imag),
        'normalized_correlation':r.normalized_correlation,'nmse_db':r.nmse_db,'evm_percent':r.evm_percent,
        'position_psr_db':r.position_psr_db,'position_peak_margin':r.position_peak_margin,
        'coarse_normalized_correlation':r.coarse_normalized_correlation,'optimizer_success':r.optimizer_success,
        'optimizer_function_evaluations':r.optimizer_function_evaluations,'optimizer_objective':r.optimizer_objective,
        'position_interpretation':'完整4096点参考周期内的唯一位置；自由触发下跨帧起点允许变化'}


def evaluate_unique_iq_quality(summary:dict[str,Any],section:dict[str,Any])->dict[str,Any]:
    checks={'correlation_ok':float(summary['normalized_correlation'])>=float(section['minimum_normalized_correlation']),
        'nmse_ok':float(summary['nmse_db'])<=float(section['maximum_nmse_db']),
        'evm_ok':float(summary['evm_percent'])<=float(section['maximum_evm_percent']),
        'position_psr_ok':float(summary['position_psr_db'])>=float(section['minimum_position_psr_db']),
        'position_margin_ok':float(summary['position_peak_margin'])>=float(section['minimum_position_peak_margin']),
        'sample_rate_ok':abs(float(summary['sample_rate_error_ppm']))<=float(section['maximum_abs_sample_rate_error_ppm']),
        'frequency_offset_ok':abs(float(summary['frequency_offset_hz']))<=float(section['maximum_abs_frequency_offset_hz'])}
    return {**checks,'quality_ok':bool(all(checks.values()))}


def summarize_unique_iq_repetitions(rows:list[dict[str,Any]])->dict[str,Any]:
    if not rows: raise ValueError("长周期唯一I/Q对齐重复结果为空")
    def vals(k): return np.asarray([float(r[k]) for r in rows])
    gain=vals('complex_gain_magnitude'); reported=vals('reported_output_sample_rate_sps'); estimated=vals('estimated_output_sample_rate_sps')
    corr=vals('normalized_correlation'); nmse=vals('nmse_db'); evm=vals('evm_percent'); psr=vals('position_psr_db'); margin=vals('position_peak_margin'); cfo=vals('frequency_offset_hz'); duration=vals('uts_record_duration_us')
    orientations=[str(r['orientation']) for r in rows]; quality=sum(bool(r['quality_ok']) for r in rows)
    return {'repetition_count':len(rows),'quality_pass_count':quality,'all_repetitions_quality_ok':quality==len(rows),
        'orientation_consistent':len(set(orientations))==1,'orientations':orientations,
        'reported_sample_rate_mean_sps':float(np.mean(reported)),'reported_sample_rate_peak_to_peak_sps':float(np.ptp(reported)),
        'estimated_sample_rate_mean_sps':float(np.mean(estimated)),'estimated_sample_rate_peak_to_peak_sps':float(np.ptp(estimated)),
        'gain_magnitude_mean':float(np.mean(gain)),'gain_magnitude_peak_to_peak_relative':float(np.ptp(gain)/np.mean(gain)) if np.mean(gain)>0 else float('inf'),
        'correlation_minimum':float(np.min(corr)),'correlation_mean':float(np.mean(corr)),'nmse_worst_db':float(np.max(nmse)),'nmse_mean_db':float(np.mean(nmse)),
        'evm_worst_percent':float(np.max(evm)),'evm_mean_percent':float(np.mean(evm)),'position_psr_minimum_db':float(np.min(psr)),
        'position_peak_margin_minimum':float(np.min(margin)),'frequency_offset_mean_hz':float(np.mean(cfo)),'frequency_offset_peak_to_peak_hz':float(np.ptp(cfo)),
        'record_duration_mean_us':float(np.mean(duration)),'record_duration_peak_to_peak_us':float(np.ptp(duration)),
        'reference_start_samples':[float(r['reference_start_sample']) for r in rows],
        'start_position_note':'自由触发下每帧在2.048 ms参考周期中的起点允许变化；每帧位置置信度必须独立通过'}
