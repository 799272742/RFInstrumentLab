# MXA_N9021B_DPD_Probe_V0_1_12_2

V0.1.8是一次“手册驱动”的收敛版本。目标不是继续猜SCPI，也不是立即上高功率，而是先用Keysight官方N9060-90042把N9021B IQ Analyzer/Waveform的数据语义、采样率、采样周期、Digital IF BW、IF Path、Recording和Fast Capture命令体系固定下来，再让A.40.09真机自己的SCPI命令目录做兼容性裁决。

## 已冻结的真机事实

- N9021B，Serial MY64162020，Instrument SW A.40.09。
- B2X 255 MHz分析带宽，DP4 4 GB Capture Memory。
- LAN/VISA：PASS。
- Step02 Spectrum Trace：PASS。
- Step02B：VXG 13.56 MHz / 约-30 dBm物理RF链PASS；RF ON/OFF载波差约48.85 dB。
- Step03：`FETCh:WAVeform0?`二进制下载PASS。
- Step04B：BASIC/Waveform raw RF ON/OFF pair RMS差约55.235 dB，证明IQ Waveform真实看到RF。

## V0.1.8依据官方手册冻结的语义

N9060-90042的IQ Waveform Remote Command Results明确：

- `FETCh:WAVeform0?`：原始I/Q trace，单位V，顺序为`I0,Q0,I1,Q1,...`。
- `FETCh:WAVeform1?`：7项标量元数据，包括Sample Time、Mean Power、Number of Samples等。
- `FETCh:WAVeform4?`：Spectrum=INVert时返回共轭I/Q，否则与Waveform0相同。
- `:SENSe:WAVeform:SRATe`：DP2/B40或更宽IF选件下可设置采样率；B2X路径手册最大采样率300 MSa/s。
- `:SENSe:WAVeform:APERture?`：返回采样周期，满足Sample Period=1/Sample Rate。
- `:SENSe:WAVeform:SWEep:TIME`：设置Waveform时间记录长度。
- `:SENSe:WAVeform:DIF:BANDwidth`：设置Digital IF BW；B2X的RF输入最大值255 MHz。
- `:SENSe:WAVeform:SPECtrum NORMal|INVert`：控制频谱正常/反转，其中INVert意味着I/Q共轭。
- `:SYSTem:HELP:HEADers?`：返回当前Mode下真机支持的SCPI命令目录，是A.40.09兼容性最终门。

V0.1.7.3中为了猜测planar/interleaved而增加的Step04C路线正式废弃，不运行。

## 本轮只运行Step05

运行前确认VXG RF OUTPUT为OFF。程序不控制VXG，也不会开启RF。

```powershell
conda activate DPDInstrumentLab
cd "...\MXA_N9021B_DPD_Probe_V0_1_8"

python validate_project.py
python check_environment.py
python -m pytest tests -q
python step05_manual_capability_probe.py
```

Step05会：

1. 进入BASIC/Waveform但不开始深度捕获；
2. 执行`:SYSTem:HELP:HEADers?`并保存A.40.09完整SCPI目录；
3. 查询Sample Rate、Aperture、Meas Time、Digital IF BW、Spectrum Normal/Invert、IF Path、Trigger；
4. 尝试只读查询Recording与Fast Capture能力；
5. 不执行`:INIT:FCAP`，不执行`:WAV:REC`，不拉取巨型数据；
6. 输出`results/..._step05_manual_capability/step05_capability_report.json`和`a4009_scpi_headers.txt`。

请把Step05完整控制台输出贴回。不要先运行Step06。

## Step06已经预置，但等Step05确认后再运行

Step06要求VXG RF保持OFF，只用接收机噪声验证采样率设置与I/Q二进制几何：

- 125 kSa/s，10 ms -> 预期约1251 complex points；
- 1 MSa/s，10 ms -> 预期约10001 complex points；
- 2 MSa/s，10 ms -> 预期约20001 complex points。

2 MSa/s是当前最重要的阶段目标，因为现有VXG DPD参考波形长期使用2 MSa/s。这个阶段通过后再做已知非平凡复数I/Q物理资格验证，不再用CW去猜lane语义。

## Fast Capture定位

Fast Capture暂不在V0.1.8执行。官方手册给出DP4+B2X下理论最大Fast Capture长度：BIT64为536,870,912 samples，BIT32为1,073,741,824 samples。后面如果普通Waveform在长时间/高采样率下受限，再进入Fast Capture分块下载；不是现在的第一步。

## 安全边界

本项目不会自动打开VXG RF。正式高功率阶段只能使用：

`PA输出 -> 定向耦合器Forward -> 足够衰减/保护 -> N9021B`

不得把高功率功放主输出直接接到N9021B。


## V0.1.8.1 correction before Step06

Step05 on the real N9021B A.40.09 passed and confirmed:
- 944 SCPI headers in BASIC mode
- Waveform SRATe / APERture / SWEep:TIME / DIF:BANDwidth
- Recording time/points
- Fast Capture length/block/fetch/initiate commands
- current sample rate 125 kSa/s and aperture 8 us

Before running Step06, two defects in the V0.1.8 Step06 script were corrected:

1. `FETCh:WAVeform1?` obeys `FORMat:DATA`.
   V0.1.8 left the format at REAL,32 and then used a text query, which could reproduce the earlier UnicodeDecodeError.
   V0.1.8.1 explicitly switches to ASCII for Waveform1 metadata and back to REAL,32 for Waveform0.

2. V0.1.8 checked only acquisition geometry.
   If the analyzer silently rounded/rejected a requested sample rate, a stage could still have passed at the wrong actual rate.
   V0.1.8.1 now requires the readback to match the requested:
   - sample rate
   - measurement time
   - Digital IF bandwidth

The script also snapshots and restores the prior Waveform settings when it exits.


## V0.1.8.2 correction from real A.40.09 Step06 result

Real Step06 V0.1.8.1:
- Stage 1 125 kSa/s / 100 kHz BW: PASS.
- Stage 2 requested SRATe=1 MHz, then wrote DIF BW=500 kHz.
- Readback became SRATe=625 kSa/s.
- 625 kSa/s = 1.25 × 500 kHz.
- Aperture still read 8 us before acquisition, inconsistent with 1/625 kSa/s.

Interpretation:
The Digital IF BW write re-coupled the sample rate after the requested SRATe had been written.
The manual states that changing Sample Rate forces the Digital IF BW coupling state to Manual.
Therefore, when both are explicitly controlled, the robust order is:

1. Digital IF BW
2. Sample Rate (last bandwidth/timebase coupling control)
3. Measurement Time
4. readback
5. INIT/acquire
6. post-acquisition readback + Waveform1 metadata + Waveform0

V0.1.8.2 implements that order and logs the coupled sample rate immediately after the BW write.
The pre-acquisition APERture value is diagnostic only; the formal aperture check is made after INIT/FETCH.


## V0.1.8.3

V0.1.8.2 did not reveal an instrument failure. It revealed that the test incorrectly
treated Sample Rate and Digital IF BW as two freely independent exact settings.

Real A.40.09 behavior:
- 125 kSa/s -> 100 kHz Digital IF BW
- setting 1 MSa/s -> Digital IF BW becomes 800 kHz

The official IQ Waveform manual also documents coupling between Sample Rate and
Digital IF BW. V0.1.8.3 therefore uses Sample Rate as the explicit acquisition-timebase
target and treats Digital IF BW as a coupled read-back. It only checks that the
resulting bandwidth is sufficient for the planned signal.

This version no longer writes a stage-specific Digital IF BW after/before SRATe.


## V0.1.9：进入真实复杂I/Q物理保真度验证

Step06已经真机完整PASS：

- 125 kSa/s → 100 kHz Digital IF BW；
- 1 MSa/s → 800 kHz Digital IF BW；
- 2 MSa/s → 1.6 MHz Digital IF BW；
- 三档实际Sample Rate都严格等于请求值；
- 0.8是本机当前状态的`Digital IF BW / Sample Rate`实测耦合，不是采样率缩水；
- INIT后Aperture、Waveform1 sample time和点数与真实Sample Rate一致。

详细冻结记录见：

`docs/STEP06_FINAL_2MSPS_COUPLING_20260811.md`

V0.1.9新增：

`step07_complex_iq_fidelity_qualification.py`

固定低功率链路：

`M9484C VXG → 黑色2.4 mm线 → 粉色细线 → 转接头 → N9021B`

无功放。脚本使用DPD_Lab已经验证过的M9484C CSV I/Q上传形式和4096点、2 MSa/s、±300 kHz确定性参考I/Q，N9021B以2 MSa/s采集1.5 ms（预期3001 complex points），采集完成后立即关闭VXG RF，再做复数对齐。

本轮建议只运行Step07，不再重复Step05/Step06。


## V0.1.9.1：修复Step07启动阶段VISA backend回归

V0.1.9首次Step07在MXA会话建立阶段报：

`VI_ERROR_LIBRARY_NFOUND`

此时尚未生成参考I/Q、尚未连接/开启VXG RF，也未执行任何Step07采集。

根因是新ZIP不携带历史`results/selected_resource.json`，而原`fixed_preferred`逻辑在没有选择文件时直接使用系统默认VISA；当前该Python进程无法定位vendor VISA库。

V0.1.9.1改为自动backend fallback：

`历史/选中backend -> default VISA -> @py`

每个backend必须通过N9021B `*IDN?`型号/序列号门禁才会被采用。`check_environment.py`也会直接验证`ResourceManager("@py")`，而系统默认VISA不可用只作为提示，不再阻断TCPIP实验。

详细记录：

`docs/V019_VISA_BACKEND_FAILURE_AND_FIX_20260811.md`


## V0.1.9.2：加入官方SCPI Socket 5025与纯Python Socket后备

V0.1.9.1真机表明：

- default VISA：`VI_ERROR_LIBRARY_NFOUND`
- `@py + inst0::INSTR`：`VI_ERROR_RSRC_NFOUND`

因此V0.1.9.2新增N9021B官方SCPI Socket 5025路线。Keysight IQ Analyzer手册明确指出第一实例socket port为5025。

本版优先先跑只读：

```powershell
python step00c_transport_probe.py
```

预期N9021B最终可能选择：

```text
TCPIP0::169.254.227.190::5025::SOCKET
backend = @py
```

若PyVISA Socket仍不可用，则自动退到：

```text
backend = raw_socket
host = 169.254.227.190
port = 5025
```

Step00C PASS且VXG RF状态为OFF后，再运行Step07。


## V0.1.10：Step07冻结，进入长记录与1 kHz脉冲多周期

2026-08-11 Step07真机最终结果：

`PASS_FOR_DPD_DATA_ACQUISITION`

- corr = 0.9999490891
- NMSE = −39.9217 dB
- EVM = 1.0091%
- orientation = normal
- 2 MSa/s
- Digital IF BW = 1.6 MHz
- sample-rate error ≈0.1502 ppm

V0.1.10不再重复基础复杂I/Q保真度验证。

新增：

### Step08
`step08_waveform_long_record_probe.py`

RF OFF，2 MSa/s，依次：
- 10 ms
- 50 ms
- 100 ms

验证普通Waveform能否稳定得到200,001个complex samples。

### Step09
`step09_pulse_multicycle_capture.py`

低功率直连：
- 1 kHz
- 25% duty
- 2 MSa/s
- VXG −30 dBm
- N9021B 100 ms
- 预期约100周期、200,001 complex samples

脚本自动输出pulse count、period、duty、ON/OFF contrast和pulse-to-pulse magnitude stability。

根目录请先看：
- `背景_当前进度与下一步_20260811.txt`
- `仪器连接与调试要点总览.txt`
- `先看这里_V0.1.10运行顺序.txt`


## V0.1.11：PA前最后一步——正式DPD x/y自动对齐与dataset

新增：

`step10_dpd_pair_alignment_dataset_qualification.py`

低功率直连、无PA：
- 参考I/Q 32768点 / 2 MSa/s / 16.384 ms周期
- occupied half BW ±300 kHz
- N9021B 2 MSa/s / 10 ms / 20001 complex
- VXG −30 dBm

对齐自动估计：
- orientation
- source start + fractional position
- effective sample rate / SRO
- residual CFO
- global complex gain/offset
- corr / NMSE / EVM

标准dataset保存：
- raw_capture.npz
- aligned_full.npz
- training_pair_all.npz
- training_pair_train.npz
- training_pair_validation.npz
- training_pair_test.npz
- aligned_pairs.csv
- dataset_manifest.json

默认训练通道：
`x_aligned` ↔ `y_aligned_physical`

温度只预留接口：
正式大规模高功率训练优先1 fps；
可先用短5 fps升温/冷却实验验证1 fps是否足够。

运行前看：
`先看这里_V0.1.11运行顺序.txt`


## V0.1.12：高功率单Run迁移 + 1 fps热像同步框架

新增：

- `step11a_high_power_preflight.py`
- `step11b_high_power_pulse_baseline_with_thermal_sync.py`
- `mxa_probe/high_power_tools.py`

高功率拓扑：
VXG→25 W驱动→1000 W前级→定向耦合器→2000 W负载；
Forward（−50.22 dB）→额外衰减/保护→N9021B。

V0.1.12默认**不解锁高功率**：
`high_power_pulse_baseline.runtime_arm.arm_high_power_run: false`

必须根据现场真实的：
- 预计主路输出功率
- 额外反馈衰减
- 散热/负载/Forward方向/保护/电源限流/急停/连接器

填写YAML并通过Step11A后，Step11B才允许进入RF ON。

Step11B：
- 1 kHz
- 25% Duty
- 2 MSa/s
- 100 ms
- H11Pro+人工1 fps录像
- 保存timeline、run manifest、pulse metrics、early/middle/late segment metrics

第一次高功率Run不自动扫功率。


## V0.1.12.1：PA前最终收尾

高功率Step11B暂缓。

新增：
- `step10d_reproducibility_preflight.py`
- `step10e_shared_10mhz_iq_qualification.py`
- `step10f_direct_chain_calibration.py`

目的：
1. 把所有当前直通链射频线/转接头和10 MHz线写入唯一标签；
2. N9021B 10 MHz Out作为当前借用期master；
3. M9484C External 10 MHz并验证Current Reference Source=EXT；
4. 共享参考下重新验证复杂I/Q；
5. 用5个CW功率点量化历史约−9.47 dB端到端偏差；
6. 用复杂I/Q估计直通链H(f)。

Step10E/10F cleanup均恢复M9484C Internal Reference，
避免N9021B归还后VXG遗留外部参考依赖。

先看：
`先看这里_V0.1.12.1运行顺序.txt`


## V0.1.12.2：按当前实际接线冻结

相对V0.1.12.1：
- `labels_confirmed=true`
- `REF_CLK_01`、`C_TX1`、`C_TX2`已正式写入
- 删除不存在的转接头及`adapter_id`
- RF直通链固定为：
  `M9484C RF OUT1 -> C_TX1 -> C_TX2 -> N9021B RF Input`
- 10 MHz链固定为：
  `N9021B 10 MHz OUT -> REF_CLK_01 -> M9484C Ref In`

现在可直接先跑Step10D，无需再手工修改YAML。
