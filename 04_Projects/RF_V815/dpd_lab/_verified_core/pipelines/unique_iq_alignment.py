# -*- coding: utf-8 -*-
"""长周期唯一I/Q对齐：长周期唯一伪随机I/Q全周期位置对齐和数据质量验证。"""
from __future__ import annotations
import os
import csv,sys,time,traceback
from datetime import datetime
from pathlib import Path
from typing import Any
import numpy as np, yaml
PROJECT_ROOT=Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path: sys.path.insert(0,str(PROJECT_ROOT))
from dpd_lab._verified_core.common.config import get_unique_iq_alignment_config,get_uni_t_uts3036a_instrument_config
from dpd_lab._verified_core.common.logging import RunLogger
from dpd_lab._verified_core.common.paths import get_named_result_dir
from dpd_lab._verified_core.common.visa import open_visa_resource
from dpd_lab._verified_core.instruments.vxg_iq import capture_keysight_m9484c_vxg_iq_signal_state,configure_keysight_m9484c_vxg_uploaded_waveform_off,delete_keysight_m9484c_vxg_project_waveform,restore_keysight_m9484c_vxg_iq_signal_state,upload_keysight_m9484c_vxg_ascii_waveform
from dpd_lab._verified_core.instruments.vxg_cw import read_keysight_m9484c_vxg_error_queue,set_keysight_m9484c_vxg_channel_rf_output
from dpd_lab._verified_core.instruments.uts_iq import parse_uni_t_uts3036a_spectrum0,parse_uni_t_uts3036a_spectrum1,temporary_visa_timeout
from dpd_lab._verified_core.instruments.uts_iq_scan import apply_uni_t_uts3036a_iq_spectrum_scan_point,configure_uni_t_uts3036a_iq_spectrum_automatic_baseline,drain_uni_t_uts3036a_scan_errors
from dpd_lab._verified_core.pipelines.periodic_iq_alignment import classify_periodic_iq_activation_state,_build_vxg_runtime,_uts_capture_config,_build_uts_automatic_config,_make_uts_log_callback,_has_nonzero_scpi_error,_validate_recommended_iq_capture_recommended_state,_validate_recommended_iq_capture_capture_geometry,_enable_vxg_iq_output,_force_vxg_rf_off,_save_capture_files,_save_alignment_files,_save_alignment_plots,build_recommended_iq_capture_recommended_scan_point
from dpd_lab._verified_core.processing.unique_alignment import generate_unique_iq,build_unique_iq_ascii_iq_payload,calculate_unique_iq_reference_metrics,save_unique_iq_reference_files,align_unique_iq_capture,unique_iq_alignment_summary,evaluate_unique_iq_quality,summarize_unique_iq_repetitions

def _save_yaml(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('w',encoding='utf-8') as f: yaml.safe_dump(data,f,allow_unicode=True,sort_keys=False)
def _save_rows(path,rows):
    path.parent.mkdir(parents=True,exist_ok=True)
    if not rows:return
    fields=[]
    for row in rows:
        for k in row:
            if k not in fields:fields.append(k)
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)

def _reference_capture_crosses_boundary(*,start_sample:float,measured_points:int,reference_sample_rate_sps:float,estimated_output_sample_rate_sps:float,sequence_sample_count:int)->tuple[bool,float]:
    if measured_points<1 or reference_sample_rate_sps<=0 or estimated_output_sample_rate_sps<=0 or sequence_sample_count<1:
        raise ValueError('循环边界判断参数非法')
    advance=(measured_points-1)*reference_sample_rate_sps/estimated_output_sample_rate_sps
    return bool(float(start_sample)+advance>=int(sequence_sample_count)),float(advance)

def main()->int:
    section=get_unique_iq_alignment_config();activation=classify_periodic_iq_activation_state(section)
    run_id=datetime.now().strftime('%Y%m%d_%H%M%S_unique_iq_alignment')
    raw_dir=get_named_result_dir('raw')/'unique_iq_alignment'/run_id;processed_dir=get_named_result_dir('processed')/'unique_iq_alignment'/run_id
    figure_dir=get_named_result_dir('figures')/'unique_iq_alignment'/run_id;log_dir=get_named_result_dir('logs')/'unique_iq_alignment'/run_id
    metadata_path=get_named_result_dir('metadata')/'unique_iq_alignment'/f'{run_id}.yaml';logger=RunLogger(log_dir,'unique_iq_alignment')
    metadata={'run_id':run_id,'step':'Unique_IQ_Alignment','start_time':datetime.now().isoformat(timespec='seconds'),'activation':activation,'status':'running','config':section,'files':{},'captures':[],'warnings':[]}
    exit_code=1;vxg_rm=vxg=uts_rm=uts=None;vxg_original=None;waveform_uploaded=False;vxg_rf_may_have_been_enabled=False;plot_jobs=[]
    try:
        logger.write('长周期唯一I/Q对齐配置验证通过',level='OK',actual=f'activation={activation}')
        if activation=='safe_default':
            metadata['status']='safe_default_no_hardware_run';metadata['message']='八项安全确认均为false，未连接仪器、未上传波形、未开启RF';logger.write('长周期唯一I/Q对齐保持安全默认状态',level='OK',actual=metadata['message']);exit_code=0;return exit_code
        waveform=generate_unique_iq(sample_rate_sps=float(section['waveform_sample_rate_sps']),sequence_sample_count=int(section['unique_sequence_sample_count']),upload_sample_count=int(section['upload_sample_count']),occupied_half_bandwidth_hz=float(section['occupied_half_bandwidth_hz']),amplitude_peak=float(section['waveform_amplitude_peak']),random_seed=int(section['waveform_random_seed']))
        metrics=calculate_unique_iq_reference_metrics(waveform);metadata['reference_metrics']=metrics
        if bool(section['save_reference_files']):metadata['files'].update(save_unique_iq_reference_files(raw_dir/'reference',waveform))
        payload=build_unique_iq_ascii_iq_payload(waveform,int(section['csv_decimal_places']))
        uts_cfg=get_uni_t_uts3036a_instrument_config();uts_rm,uts=open_visa_resource(str(uts_cfg['resource']),str(uts_cfg['visa_backend']),int(uts_cfg['timeout_ms']))
        uts_auto=_build_uts_automatic_config(section);metadata['uts_stale_errors_before_setup']=drain_uni_t_uts3036a_scan_errors(uts,uts_auto)
        configure_uni_t_uts3036a_iq_spectrum_automatic_baseline(uts,uts_auto,log_callback=_make_uts_log_callback(logger,'uts_unique_iq_baseline'),mode_switch_wait_s=float(section['uts_mode_switch_wait_s']))
        point=build_recommended_iq_capture_recommended_scan_point(section);state=apply_uni_t_uts3036a_iq_spectrum_scan_point(uts,point,uts_auto,log_callback=_make_uts_log_callback(logger,'uts_unique_iq_recommended'))
        _validate_recommended_iq_capture_recommended_state(state,section);errors=drain_uni_t_uts3036a_scan_errors(uts,uts_auto);metadata['uts_errors_after_setup']=errors
        if _has_nonzero_scpi_error(errors):raise RuntimeError('UTS3036A自动配置产生SCPI错误：'+' | '.join(errors))
        logger.write('UTS3036A I/Q记录扫描推荐配置已自动复现',level='OK',actual=f"Span={state['spectrum_span_hz']}，RBW={state['spectrum_rbw_hz']}，IF_auto={state['if_path_auto']}")
        vxg_config=_build_vxg_runtime(section);vxg_rm,vxg=open_visa_resource(vxg_config.resource,vxg_config.visa_backend,vxg_config.timeout_ms)
        set_keysight_m9484c_vxg_channel_rf_output(vxg,vxg_config.rf_channel,False,logger);vxg_original=capture_keysight_m9484c_vxg_iq_signal_state(vxg,vxg_config)
        metadata['vxg_upload']=upload_keysight_m9484c_vxg_ascii_waveform(vxg,vxg_config,payload,logger);waveform_uploaded=True
        metadata['vxg_selected']=configure_keysight_m9484c_vxg_uploaded_waveform_off(vxg,vxg_config,logger);vxg_rf_may_have_been_enabled=True;_enable_vxg_iq_output(vxg,vxg_config,logger)
        logger.write('长周期唯一I/Q对齐 VXG低功率长周期唯一I/Q已开启',level='OK',actual=f"fc={section['carrier_frequency_hz']} Hz，P={section['output_power_dbm']} dBm，period={metrics['period_us']:.3f} us")
        time.sleep(float(section['settle_time_s']))
        cap_cfg=_uts_capture_config(section);rows=[];repetitions=int(section['capture_repetitions'])
        for index in range(1,repetitions+1):
            capture_dir=raw_dir/f'capture_{index:02d}'
            with temporary_visa_timeout(uts,cap_cfg.acquisition_timeout_ms):info_response=str(uts.query(cap_cfg.info_query));iq_response=str(uts.query(cap_cfg.iq_query))
            info=parse_uni_t_uts3036a_spectrum1(info_response,cap_cfg);duration_us=_validate_recommended_iq_capture_capture_geometry(info,section)
            fraction=(info.time_iq_points*info.time_step_s)/waveform.period_s
            if fraction>float(section['maximum_waveform_period_fraction_per_capture']):raise RuntimeError(f'UTS单帧覆盖完整长周期的{fraction:.3f}，不再满足唯一短截取验证')
            measured,finite,rms,peak=parse_uni_t_uts3036a_spectrum0(iq_response,info,cap_cfg)
            files=_save_capture_files(capture_dir,index,info_response,iq_response,info,measured,section)
            result=align_unique_iq_capture(waveform,measured,info.sample_rate_sps,remove_reference_dc=bool(section['remove_reference_dc']),remove_measured_dc=bool(section['remove_measured_dc']),evaluate_conjugated_iq=bool(section['evaluate_conjugated_iq']),maximum_sample_rate_error_ppm=float(section['maximum_sample_rate_error_ppm_for_search']),coarse_sample_rate_grid_points=int(section['coarse_sample_rate_grid_points']),coarse_peak_exclusion_output_samples=int(section['coarse_peak_exclusion_output_samples']),maximum_frequency_offset_hz=float(section['maximum_frequency_offset_hz_for_search']),optimizer_max_iterations=int(section['optimizer_max_iterations']),optimizer_tolerance=float(section['optimizer_tolerance']),optimizer_start_count=int(section['optimizer_start_count']),interpolation_order=int(section['interpolation_order']))
            summary=unique_iq_alignment_summary(result)
            crosses_reference_boundary,reference_advance_samples=_reference_capture_crosses_boundary(start_sample=summary['reference_start_sample'],measured_points=info.time_iq_points,reference_sample_rate_sps=waveform.sample_rate_sps,estimated_output_sample_rate_sps=result.estimated_output_sample_rate_sps,sequence_sample_count=waveform.sequence_sample_count)
            summary.update({'reference_advance_samples':float(reference_advance_samples),'crosses_reference_boundary':crosses_reference_boundary})
            quality=evaluate_unique_iq_quality(summary,section)
            row={'repetition':index,'uts_time_iq_points':info.time_iq_points,'uts_time_step_s':info.time_step_s,'uts_sample_rate_sps':info.sample_rate_sps,'uts_record_duration_us':duration_us,'captured_waveform_period_fraction':fraction,'finite_pair_fraction':finite,'measured_magnitude_rms_v':rms,'measured_magnitude_peak_v':peak,**summary,**quality};rows.append(row)
            files.update(_save_alignment_files(processed_dir/f'capture_{index:02d}',index,result,section));metadata['captures'].append({'summary':row,'files':files})
            if bool(section['save_each_alignment_png']):plot_jobs.append((figure_dir/f'capture_{index:02d}',result))
            boundary_note='，跨循环边界' if crosses_reference_boundary else ''
            logger.write('完成长周期唯一I/Q对齐唯一序列采集与对齐',level='OK' if quality['quality_ok'] else 'WARNING',actual=f"{index}/{repetitions}，start={summary['reference_start_sample']:.2f}，PSR={summary['position_psr_db']:.2f} dB，corr={summary['normalized_correlation']:.5f}，NMSE={summary['nmse_db']:.3f} dB，EVM={summary['evm_percent']:.3f}%{boundary_note}")
            if index<repetitions:time.sleep(float(section['repetition_interval_s']))
        rep=summarize_unique_iq_repetitions(rows);sample_stable=rep['reported_sample_rate_peak_to_peak_sps']<=float(section['maximum_reported_sample_rate_peak_to_peak_sps']);estimated_stable=rep['estimated_sample_rate_peak_to_peak_sps']<=float(section['maximum_estimated_sample_rate_peak_to_peak_sps']);duration_stable=rep['record_duration_peak_to_peak_us']<=float(section['maximum_record_duration_peak_to_peak_us']);gain_stable=rep['gain_magnitude_peak_to_peak_relative']<=float(section['maximum_gain_magnitude_peak_to_peak_relative'])
        overall=bool((rep['all_repetitions_quality_ok'] or not bool(section['require_all_repetitions_quality_ok'])) and (rep['orientation_consistent'] or not bool(section['require_orientation_consistent'])) and sample_stable and estimated_stable and duration_stable and gain_stable)
        active_step=os.environ.get('DPD_LAB_ACTIVE_STEP','').strip().lower()
        next_step_when_passed={'step02':'UTS3036A单机唯一I/Q验证通过；进入Step03 UPO2104HD单机回归。','step06':'完整I/Q链路验收通过；进入Step07 CW功率校准。','step09':'Step01～Step09无功放主链路验证完成；下一阶段先设计功率放大器接入功率预算与安全检查。'}.get(active_step,'冻结当前无功放唯一I/Q对齐结果。')
        boundary_count=sum(bool(row.get('crosses_reference_boundary',False)) for row in rows)
        final={'overall_quality_ok':overall,'reported_sample_rate_stable':sample_stable,'estimated_sample_rate_stable':estimated_stable,'record_duration_stable':duration_stable,'gain_magnitude_stable':gain_stable,'reference_boundary_crossing_count':boundary_count,**rep,'interpretation':'每帧在完整4096点、2.048 ms参考周期内独立找到唯一位置；自由触发导致起点变化是正常现象。跨循环边界帧采用周期延拓，并单独标记。','next_step_when_passed':next_step_when_passed,'next_step_when_failed':'不接功放；检查唯一位置PSR、采样率搜索范围、循环边界和UTS量程。'}
        metadata['summary']=final
        if bool(section['save_summary_csv']):p=processed_dir/'unique_iq_alignment_repetitions.csv';_save_rows(p,rows);metadata['files']['repetitions_csv']=str(p)
        if bool(section['save_summary_yaml']):p=processed_dir/'unique_iq_alignment_quality_report.yaml';_save_yaml(p,{'reference':metrics,'repetitions':rows,'summary':final});metadata['files']['quality_report_yaml']=str(p)
        metadata['status']='success' if overall else 'quality_failed';exit_code=0 if overall else 2;logger.write('长周期唯一I/Q对齐长周期唯一序列对齐验证通过' if overall else '长周期唯一I/Q对齐采集完成但质量门槛未全部通过',level='OK' if overall else 'WARNING',actual=str(final))
    except KeyboardInterrupt:metadata['status']='interrupted';metadata['error']='KeyboardInterrupt';exit_code=130;logger.write('用户中断长周期唯一I/Q对齐',level='WARNING')
    except Exception as e:metadata['status']='failed';metadata['error']=f'{type(e).__name__}: {e}';metadata['traceback']=traceback.format_exc();exit_code=1;logger.write('长周期唯一I/Q对齐失败',level='ERROR',actual=metadata['error'],message=metadata['traceback'].replace('\n',' | '))
    finally:
        warnings=[];rf_off_confirmed=not vxg_rf_may_have_been_enabled
        if vxg is not None:
            rf_off_confirmed=_force_vxg_rf_off(vxg,_build_vxg_runtime(section),section,logger)
            try:
                if vxg_original is not None and bool(section['restore_vxg_signal_state']):warnings.extend(restore_keysight_m9484c_vxg_iq_signal_state(vxg,_build_vxg_runtime(section),vxg_original))
            except Exception as e:warnings.append(f'恢复VXG原始状态失败：{type(e).__name__}: {e}')
            try:
                if waveform_uploaded and bool(section['delete_project_waveform_after_run']):metadata['vxg_waveform_deleted']=bool(delete_keysight_m9484c_vxg_project_waveform(vxg,_build_vxg_runtime(section),logger))
            except Exception as e:warnings.append(f'删除长周期唯一I/Q对齐波形失败：{type(e).__name__}: {e}')
            rf_off_confirmed=bool(rf_off_confirmed and _force_vxg_rf_off(vxg,_build_vxg_runtime(section),section,logger))
            try:metadata['vxg_error_queue']=read_keysight_m9484c_vxg_error_queue(vxg,str(section['error_query_vxg']),logger,max_reads=int(section['maximum_error_reads']))
            except Exception as e:warnings.append(f'读取VXG错误队列失败：{type(e).__name__}: {e}')
        metadata['vxg_rf_off_confirmed']=rf_off_confirmed
        if uts is not None:
            try:metadata['uts_error_queue_final']=drain_uni_t_uts3036a_scan_errors(uts,_build_uts_automatic_config(section))
            except Exception as e:warnings.append(f'读取UTS结束错误队列失败：{type(e).__name__}: {e}')
        for obj,label in ((uts,'UTS会话'),(vxg,'VXG会话'),(uts_rm,'UTS资源管理器'),(vxg_rm,'VXG资源管理器')):
            if obj is not None:
                try:obj.close();logger.write(f'关闭{label}',level='OK')
                except Exception as e:warnings.append(f'关闭{label}失败：{type(e).__name__}: {e}')
        try:_save_alignment_plots(plot_jobs)
        except Exception as e:warnings.append(f'生成长周期唯一I/Q对齐图片失败：{type(e).__name__}: {e}')
        metadata['warnings'].extend(warnings);metadata['end_time']=datetime.now().isoformat(timespec='seconds')
        if activation=='confirmed_low_power':
            deferred=os.environ.get('DPD_LAB_DEFER_UTS_LOCAL_RETURN','0')=='1'
            logger.write('UTS3036A本地模式恢复提示',level='INFO' if deferred else 'WARNING',actual='主工作流结束后统一按一次Esc' if deferred else '请按频谱仪实体Esc键，并测试旋钮、数字键和触屏')
        if vxg_rf_may_have_been_enabled and not rf_off_confirmed and activation=='confirmed_low_power':exit_code=2;logger.write('VXG RF未确认关闭',level='ERROR',actual='请立即人工关闭RF Output')
        if bool(section.get('save_metadata',True)):_save_yaml(metadata_path,metadata);logger.write('保存长周期唯一I/Q对齐元数据',level='OK',actual=str(metadata_path))
        logger.close()
    return exit_code
if __name__=='__main__':raise SystemExit(main())
