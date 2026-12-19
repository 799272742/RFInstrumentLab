# RFInstrumentLab · 仪器控制与数据采集

[完整离线包与校验文件](https://github.com/799272742/RFInstrumentLab/releases/tag/v1.0.0) · [软件清单](03_Software/README.md) · [实测样本](05_Samples/) · [Python 使用说明](Python_上手指南.md)

完整下载请到 Releases 选择 **RFInstrumentLab_Full_v1.0.0.zip**。解压后打开 **00_从这里开始.html**。GitHub 自动生成的 Source code 压缩包不含厂商安装文件。历史资料仅供授权人员内部参考。

## 仪器怎么连、怎么控、怎么读数

**查协议从这里开始。** 这份资料记录实验室已经走通的控制和采集路径。MATLAB、LabVIEW、C#、Python 都可以按同一份命令与数据格式实现。配套 Python 工程用于对照历史行为，查协议不需要安装它。

## 1　控制网络与三种接口

**四台射频仪器走交换机和 LAN，两台示波器走 USB，匹配器走 USB 转 RS-485。** 下图汇总不同时期的控制连接，按实验需要接入相应设备。控制线与射频同轴线、参考时钟线和硬件触发线分开看。

~~~text
控制电脑
├─ 有线网卡 → 普通非网管交换机（独立实验网，无 DHCP）
│              ├─ LAN → N5171B EXG      192.168.50.100
│              ├─ LAN → UTS3036A        192.168.50.110
│              ├─ LAN → M9484C VXG      169.254.95.154
│              └─ LAN → N9021B MXA      169.254.227.190（后期另见 169.254.221.208）
├─ USB 数据线 → UPO2104HD USB Device
├─ USB 数据线 → DSO-X 3104T 的 USB Device
├─ USB 转 RS-485 → 匹配器控制板（历史 COM9）
└─ Wi-Fi → 校园网，独立于仪器控制网
~~~

| 电脑同一块有线网卡 | 子网掩码 | 对应仪器 |
|---|---|---|
| 主 IPv4　192.168.50.10 | 255.255.255.0（/24） | N5171B、UTS3036A |
| 附加 IPv4　169.254.95.10 | 255.255.0.0（/16） | M9484C、N9021B |

当时在同一网卡的 IPv4 高级设置里保留两个地址。交换机只转发以太网帧，不给两个网段做路由。实验有线网卡的默认网关和 DNS 留空，校园网继续用 Wi-Fi。只接一组仪器时，电脑只需能到达对应的网段。

> 全部地址均为历史实测或历史配置。换机时先查看仪器面板和电脑已有地址，确认没有冲突。MXA 后期记录为 169.254.221.208。EXG 早期记录也出现过其他地址。不要为套用示例擅改借用设备的网络配置。若同一网段只有一台仪器不通，重点核对实际地址和掩码，尤其是 UTS 重启后的掩码。

## 2　按型号找到会话

| 型号 | 连接和协议 | 历史 VISA 资源名或串口参数 |
|---|---|---|
| N5171B EXG | LAN · VXI-11 · SCPI | `TCPIP0::192.168.50.100::inst0::INSTR` |
| UTS3036A | LAN · VXI-11 · SCPI | `TCPIP::192.168.50.110::INSTR` |
| M9484C VXG | LAN · VXI-11 · SCPI | `TCPIP0::169.254.95.154::inst0::INSTR` |
| N9021B MXA | LAN · VXI-11 · SCPI | `TCPIP0::169.254.227.190::inst0::INSTR` |
| UPO2104HD | USB Device · USBTMC / VISA · SCPI | `USB0::0x5656::0x0832::APH2325150005::0::INSTR` |
| DSO-X 3104T | USB Device · USBTMC / VISA · SCPI | `USB0::0x2A8D::0x1760::MY62164408::0::INSTR` |
| 双电容匹配器 | USB 转 RS-485 · 厂家二进制帧 | `COM9`，115200 bit/s，8 数据位、无校验、1 停止位，DTR/RTS 关闭 |

VISA 是程序访问仪器的接口，SCPI 是发给仪器的命令。LAN 和 USB 都能承载 SCPI。先在当前电脑的 VISA 资源列表核对完整资源名。MXA 项目还保留了 `TCPIP0::169.254.227.190::5025::SOCKET` 备用配置。主线用 VXI-11，不能把它当作普通 5025 TCP 连接。不要给匹配器发送 SCPI。

**验证顺序**　先保持源 RF 关闭并断开功放。打开指定资源 → 查询 `*IDN?` → 对照型号和序列号 → 检查模式与参数回读 → 获取一条数据 → 核对点数、单位、有限值与面板 → 保存原始响应和设置 → 恢复状态并关闭会话。只收到身份字符串只能证明通信成功。查询每次读完回复后再发下一条，二进制数据按长度读，不按换行拆包。

## 3　信号源和分析仪的成功路径

### N5171B EXG · 连续波

先核实 50 Ω 终端与输入保护。输出关闭时下发 `:OUTP OFF` 并用 `:OUTP?` 确认 0。历史设置示例为 `:FREQ 13560000HZ`、`:POW -30DBM`，分别以 `:FREQ?` 和 `:POW?` 回读。实验曾完成 −30 至 −10 dBm 五点扫描。这里的功率回读是源的设置值，接收端功率需另测。测试后确认 RF OFF 并检查错误队列。本机历史任意 I/Q 选件未授权。

### M9484C VXG · 波形回放

RF1 输出用 `:SOURce:RF1:OUTPut?` 查询。先关 RF 并回读，保存原始状态。历史路径为两列 I、Q 浮点 CSV → `:MMEMory:DATA` 配合 IEEE 长度块上传到 `NVCSVWFM1` → `:SOURce:GROup1:SIGNal1:MODE WAVeform` → 选择该文件 → 设置并回读 `:SOURce:GROup1:SIGNal1:WAVeform:SCLock:RATE?`。上传验收可保持 RF 关闭。实际回放需分别核对 Signal、调制、RF 输出及外部参考。只清理本次创建的波形。控制网络不承担采样同步，历史共享时钟方向为 MXA 10 MHz OUT → VXG Ref In。

### UTS3036A · 最容易复现的一条数据

1. 在面板选择普通 SA、线性扫频、非零 Span、dBm 和 ASCII 格式。等 TRACE1 有稳定数据。即便信号源关闭，也可先读取底噪。
2. 依次查询 `:FREQuency:STARt?`、`:FREQuency:STOP?`、`:TRACe:DATA? TRACE1`。最后一条为逗号分隔的幅度数组。若返回 N 个点，频率轴为 `start + k × (stop − start)/(N − 1)`，k 从 0 到 N−1。和 [实测频谱 CSV](05_Samples/UTS3036A/uts_trace.csv) 核对。
3. 需要复数数据时，先确认 IQ 分析授权并转到“复频谱测量”。历史设置为 13.56 MHz、Span 2 MHz、RBW 10 kHz、平均关闭、ASCII。先问 `:FETCh:SPECtrum1?` 再问 `:FETCh:SPECtrum0?`。两次读取应对应同一条稳定记录。
4. 参数按第 1 项开始数。第 6 项为复数点数 N，第 7 项为起始时间，第 8 项为采样间隔秒，第 9 项为复数标志 1。数据应有 2N 个有限实数，按 I0,Q0,I1,Q1… 组合，单位 V。历史样本为 1001 对，首对约为 −1.02708×10⁻⁵、3.28002×10⁻⁵ V。记录窗约 144 µs，可覆盖 10 kHz 一周期，不能完整覆盖 1 kHz 一周期。
5. [参数原文](05_Samples/UTS3036A/spectrum1_raw.txt) · [I/Q 原文](05_Samples/UTS3036A/spectrum0_raw.txt)。UTS 的 WAVeform0 路径曾出现异常值，不作为复数采集依据。关闭会话后必要时按 Esc 恢复面板操作。

### N9021B MXA · 长记录 I/Q

使用 BASIC / Waveform 模式。完成配置与采集，等待测量结束后以 `FORMat:DATA ASCii` 读取 `FETCh:WAVeform1?` 元数据，再设 `FORMat:DATA REAL,32`、`FORMat:BORDer NORMal`，用 `FETCh:WAVeform0?` 读取 IEEE 二进制块。按大端 float32 交错 I/Q 解码，N 点有效载荷应为 8N 字节。回读实际采样率、间隔和点数。13.56 MHz 链路曾在 2 MSa/s、100 ms 下取得 200001 个复数点。**同名 WAVeform0 命令在 MXA 上有成功证据，在 UTS 上不采用。**

## 4　USB 示波器与波形换算

两台设备均使用 USB Device 口及系统 VISA。第一次先查身份，确认探头、量程、终端和通道后，保存状态并采集。下表列出关键命令，触发及量程需要按现场设置。

| 项目 | UPO2104HD | DSO-X 3104T |
|---|---|---|
| 已验收通道 | CH3，50 Ω | CH3，历史仅该通道稳定 |
| 采集与选择 | 触发完成后停止，`:WAVeform:SOURce CHANnel3` | `:DIGitize CHANnel3`，等待完成后选择 CH3 |
| 数据设置 | `:WAVeform:MODe RAW`、`:WAVeform:FORMat WORD` | `:WAVeform:FORMat BYTE`、`:WAVeform:UNSigned 1`、`:WAVeform:POINts:MODE RAW` |
| 解码 | 小端有符号 int16，每点 2 字节 | 无符号 uint8，每点 1 字节 |
| 实测记录 | 20 × 25000 点，合计 500000 点 | 约 1 ms，实际下载 625000 点 |

两台都先读 `:WAVeform:PREamble?`，再读 `:WAVeform:DATA?`。定长块结构为 #、一位长度字段位数、对应位数的十进制字节数、有效载荷。若 VISA 接口已去掉块头，不要重复剥离。UPO 的 `:WAVeform:POINts?` 在 RAW 模式代表块长，连续读取时核对 `:WAVeform:STARt?` 是否推进，避免重复第一块。按完整记录的全局 0 基采样序号 k 换算。

~~~text
t[k] = (k − Xreference) × Xincrement + Xorigin
v[k] = (code[k] − Yreference) × Yincrement + Yorigin
~~~

保存原始码、前导参数和物理量。核对总点数、时间跨度、波形幅度与面板。示波器采样率与这次传输数据的等效采样率可能不同。

## 5　匹配器的串口协议

先断开 RF 输入，等自检结束，关闭占用串口的厂家上位机。控制板约每 0.2 s 主动发送一帧。只收不发即可验收通信。使用二进制字节缓冲区，定位帧头，保留跨次读取的残帧。历史核心帧 26 字节，文档另有可选的 0x1E 帧尾。若读到下一帧的 55 AB，不能把它当作本帧缺少的尾字节。短帧需丢弃并重新同步。

**下表偏移从整帧第一个字节算起，首字节为 0。** MATLAB 数组索引需加 1。多字节数据均为小端。

| 接收偏移 | 内容 | 解释 |
|---|---|---|
| 0–1 | 55 AB | 状态帧头 |
| 2–5 | 计数、模式、重复模式、使能 | 每项 1 字节 |
| 6–7、8–9 | 导纳实部、虚部 | uint16、int16，分别除以 10000，单位 S |
| 10–11、12–13 | C1、C2 | uint16，分别除以 10，单位 pF |
| 14–17、18–21、22–23 | 电压、电流、相位原码 | int32、int32、int16，未经标定不当作实际功率 |
| 24–25 | 发送计数回显 | 保存两个字节供对照 |

[实测帧表](05_Samples/Matcher/frame_log.csv) 第一行的 C1 原码为 2E 04，换算 107.0 pF。C2 原码为 32 08，换算 209.8 pF。导纳为 0.0085 + j0.0009 S。先用此行做离线解码对照。反射系数和驻波比由软件按参考阻抗计算，RF 断开时不能据此验收匹配质量。

**位置控制记录**　手动发送帧 18 字节。0–1 为 55 AA，2 为计数，3–5 为 01 01 00，6–7 与 8–9 为 C1、C2 的 pF 值乘 10 后取整并小端编码，10–17 补零。V2.3.0 在 RF 断开时用同一目标发两帧，计数 7F、80，配置间隔 20 ms。以两轴误差均在 ±1 pF 内并连续 3 帧满足条件判断到位，65/65 个预计算目标成功。实际间隔受主机调度影响。发送前必须核实自检、机械限位、运动范围、超时和异常停机处置，不能仅凭帧格式直接驱动。详见 [厂家协议与维护说明](02_Instruments/Matcher/manuals/) 和 [控制工程](04_Projects/Matcher_V230/)。

## 6　换成 MATLAB 或其他语言

**先在 VISA 交互窗口试一条查询。** 如果 `*IDN?` 已成功，换语言时复用同一个资源名、命令、超时、终止符和数据类型即可。MATLAB 的示例只查询身份，不启动输出。使用支持 visadev 的 Instrument Control Toolbox 及匹配的 VISA 驱动。先将示例地址换成现场资源名。下面是语法示例，未在 MATLAB 真机运行。

~~~matlab
v = visadev("TCPIP0::192.168.50.110::inst0::INSTR");
id = writeread(v,"*IDN?");
disp(id)
clear v
~~~

MathWorks 的 [visadev](https://www.mathworks.com/help/instrument/visadev.html) 与 [writeread](https://www.mathworks.com/help/instrument/visadev.writeread.html) 示例适用于 R2021a 起的对应接口。旧版本使用该版本支持的 VISA 查询接口。LabVIEW 可用 VISA Open、Write、Read、Close。匹配器打开串口后按字节流接收，独立于 VISA 身份查询。对二进制波形采用定长块读取，不用文本查询函数直接解释。

**交接验收分三层**　能读身份、能正确解码一条记录、能在已核实的物理条件下重复控制并安全退出。三者分别留证。历史上 VXG＋UTS＋UPO 走通过九步联合验收。匹配器另做断 RF 回放，尚未证明四类设备在带 RF 时形成完整在线匹配闭环。

## 7　原始依据与工具

- [原始控制网络配置](00_Guide/project_network.yaml) · [两阶段接入记录](00_Guide/网络记录摘录.md) · [历史验收样本](05_Samples/)
- [仪器手册和源码参考](02_Instruments/) · [配套软件](03_Software/) · [完整工程](04_Projects/)
- [可选 Python 操作说明](Python_上手指南.html) · [交班记录模板](00_Guide/现场交接表.md)

热像单列在历史资料中。H11Pro 有厂商录制和 CSV 配对记录，后续另有 SDK 试采。它们不属于上述射频仪器的 SCPI 设备清单。
