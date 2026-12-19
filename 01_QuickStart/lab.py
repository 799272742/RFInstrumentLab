# coding: utf-8
"""Offline by default. Explicit live actions query identity, read an existing UTS frame or listen to RS485."""
import sys, json, csv, math, re, hashlib, time, os
from pathlib import Path
from datetime import datetime
HERE=Path(__file__).resolve().parent
ROOT=HERE.parent
sys.dont_write_bytecode=True
sys.path[:0]=[str(HERE/'vendor'),str(ROOT/'04_Projects/Matcher_V230')]
import pyvisa, pyvisa_py, serial
from matcher_protocol import parse_status_frame, RFMatcherClient
def require(ok,msg):
    if not ok: raise ValueError(msg)
def make_run(tag):
    p=ROOT/'07_Runs'/(datetime.now().strftime('%Y%m%d_%H%M%S_%f_')+tag)
    p.mkdir(parents=True)
    return p
def save_csv(path,columns,rows):
    with path.open('x',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f); w.writerow(columns);w.writerows(rows)
def iq(info,data):
    def nums(s):
        v=[float(x.strip()) for x in s.strip().rstrip(',').split(',')]
        require(all(map(math.isfinite,v)),'存在非有限值，请核对模式、量程和数据格式')
        return v
    a=nums(info);b=nums(data)
    require(len(a)>=11 and a[8]==1 and a[7]>0 and a[5]>=2 and a[5].is_integer(),'复频谱参数不合法')
    require(len(b)==2*int(a[5]),'复数点数与数据长度不符')
    return [(a[6]+i*a[7],b[2*i],b[2*i+1]) for i in range(int(a[5]))]
def trace(start,stop,data):
    lo,hi=float(start),float(stop)
    vals=[float(t.strip()) for t in data.strip().rstrip(',').split(',')]
    require(math.isfinite(lo) and math.isfinite(hi) and hi>lo and len(vals)>1 and all(map(math.isfinite,vals)),'请核对线性扫频、ASCII 格式和频谱值')
    return [(lo+(hi-lo)*i/(len(vals)-1),v) for i,v in enumerate(vals)]
def offline():
    p=ROOT/'05_Samples';u=p/'UTS3036A'
    data=iq(*[(u/('spectrum%d_raw.txt'%i)).read_text(encoding='utf-8-sig') for i in (1,0)])
    require(len(data)==1001,'UTS 样本不完整')
    with (p/'Matcher/frame_log.csv').open(encoding='utf-8-sig') as f:
        frames=list(csv.DictReader(f))
    require(len(frames)==276,'匹配器帧数异常')
    for row in frames:
        dec=parse_status_frame(bytes.fromhex(row['frame_hex']))
        require(all(abs(dec[k]-float(row['read_'+k]))<1e-6 for k in ('c1_pf','c2_pf')),'电容解码与记录不符')
    with (p/'Matcher/sample_metrics.csv').open(encoding='utf-8-sig') as f:
        samples=list(csv.DictReader(f))
    require(len(samples)==65 and all(x['sample_success']=='1' for x in samples),'目标回放记录异常')
    with (p/'UPO2104HD/channel3_waveform_preview.csv').open(encoding='utf-8-sig') as f:
        scope=list(csv.DictReader(f))
    require(len(scope)>100 and all(math.isfinite(float(x['voltage_v'])) for x in scope),'示波器预览数据异常')
    with (u/'uts_trace.csv').open(encoding='utf-8-sig') as f:
        spec=list(csv.DictReader(f))
    points=trace(spec[0]['frequency_hz'],spec[-1]['frequency_hz'],','.join(x['amplitude_dbm'] for x in spec))
    require(all(abs(v[0]-float(row['frequency_hz']))<0.1 for v,row in zip(points,spec)),'频率轴错误')
    run=make_run('OFFLINE')
    save_csv(run/'spectrum.csv',['frequency_hz','amplitude_dbm'],points)
    save_csv(run/'uts_iq.csv',['time_s','I_V','Q_V'],data)
    note='PASS | OFFLINE | UTS 1001 IQ | UPO %d preview | Matcher 276 frames, 65/65 targets'%len(scope)
    (run/'status.txt').write_text(note,encoding='utf8');print(note,run,sep='\n')
def verify():
    entries=json.loads((ROOT/'06_Inventory/sha256.json').read_text(encoding='utf8'))
    software_files = [n for n in entries if n.startswith('03_Software/') and Path(n).suffix.lower() in ('.exe','.rar','.zip')]
    if software_files and not any((ROOT/n).exists() for n in software_files):
        print('Source checkout: 6 installers excluded. Use the full Release ZIP for software.')
        entries={n:v for n,v in entries.items() if n not in software_files}
    bad=[]
    for name,expected in entries.items():
        h=hashlib.sha256()
        try:
            with (ROOT/name).open('rb') as f:
                for b in iter(lambda:f.read(1048576),b''):h.update(b)
            if h.hexdigest()!=expected:bad.append(name)
        except OSError:bad.append(name)
    require(not bad,'缺少或修改了交接文件 '+str(bad))
    print('PASS | checked',len(entries),'files')
def check_idn(ans,dev):
    fields=ans.strip().split(',')
    norm=lambda x:re.sub('[^A-Z0-9]','',x.upper())
    require(len(fields)>=3 and norm(dev['model'])==norm(fields[1]) and dev['serial'] and fields[2].strip().upper()==dev['serial'].upper(),'型号或序列号不符，请检查铭牌和本机配置。实收 '+ans)
def live(action,key):
    cfg=json.loads((HERE/'devices.local.json').read_text(encoding='utf-8-sig'))
    dev=cfg[key];addr=dev['resource'].strip()
    require(addr and dev['checked'] is True,'请先按现场核对设备，在 devices.local.json 设置 checked')
    require((action=='listen' and key=='matcher') or (action=='id' and key in ['exg','vxg','uts','upo','dsox','mxa']) or (action in ('iq','trace') and key=='uts'),'操作和设备不匹配')
    if action=='listen':
        require(re.fullmatch(r'COM[1-9][0-9]*',addr,re.I),'请填写实际 COM 号')
        run=make_run('LIVE_matcher');rows=[]
        with RFMatcherClient(port=addr,baudrate=115200,dtr_enabled=False,rts_enabled=False,raw_stream_path=run/'rx.bin') as rx:
            end=time.monotonic()+8
            while time.monotonic()<end and len(rows)<10:
                sample=rx.read_one_frame(max_wait_s=0.6)
                if sample:rows.append(sample)
        keys=['timestamp','counter_rx','c1_pf','c2_pf','y_real_s','y_imag_s','frame_hex']
        save_csv(run/'feedback.csv',keys,([r[k] for k in keys] for r in rows))
        require(len(rows)==10 and len({x['counter_rx'] for x in rows})>1,'有效帧不足或计数未更新，请核对串口和接线 '+str(run))
    else:
        require(addr.upper().startswith(('TCPIP','USB')) and addr.upper().endswith('::INSTR'),'只支持 VXI-11 或 USB INSTR')
        rm=pyvisa.ResourceManager('@py' if addr.upper().startswith('TCPIP') else '@ivi')
        try:
            inst=rm.open_resource(addr,open_timeout=5000)
            try:
                inst.timeout=10000
                ans=inst.query('*IDN?').strip();print(ans);check_idn(ans,dev)
                run=make_run('LIVE_'+key+'_'+action)
                (run/'idn.txt').write_text(addr+'\n'+ans,encoding='utf8')
                if action=='trace':
                    a,b,raw=[inst.query(cmd) for cmd in (':FREQuency:STARt?',':FREQuency:STOP?',':TRACe:DATA? TRACE1')]
                    (run/'trace_raw.txt').write_text(raw,encoding='utf8')
                    points=trace(a,b,raw)
                    save_csv(run/'spectrum.csv',['frequency_hz','amplitude_dbm'],points);print(len(points),'points')
                if action=='iq':
                    readings=[]
                    for i in [1,0]:
                        resp=inst.query(':FETCh:SPECtrum%d?'%i)
                        (run/('spectrum%d_raw.txt'%i)).write_text(resp,encoding='utf8');readings.append(resp)
                    data=iq(*readings)
                    save_csv(run/'uts_iq.csv',['time_s','I_V','Q_V'],data);print(len(data),'IQ')
            finally:inst.close()
        finally:rm.close()
    (run/'status.txt').write_text('PASS '+key+' '+action+' '+addr,encoding='utf8')
    print('PASS',run)
def main(args):
    if not args or args==['offline']:offline()
    elif args==['verify']:verify()
    elif args==['init']:
        with (HERE/'devices.local.json').open('x',encoding='utf8') as f:f.write((HERE/'devices.example.json').read_text(encoding='utf-8-sig'))
        print('已生成 devices.local.json，请逐项核对，勿照搬历史地址。')
    elif len(args)==2:live(*args)
    else:raise ValueError('用法 python lab.py [offline|verify|init|id 设备名|trace uts|iq uts|listen matcher]')
if __name__=='__main__':
    try:main(sys.argv[1:])
    except Exception as e:print('FAIL',type(e).__name__,str(e));sys.exit(1)
