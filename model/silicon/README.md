# AIE2 实机探针

各探针对应的待确认问题见 [../../todo.md](../../todo.md)。

> **上板状态说明**：第九轮确认 `lda.tm` 所需的核心处理器总线访问必须由运行序列显式开启。`run_pipeline_verified_flow.py` 已在启动 DMA 前设置目标 Tile 的 `Core_Processor_Bus_Control`，并保留有界就绪轮询、固定观察窗口和独立读回。已知答案对照通过，后续实机测试可在设备空闲且提供交接文件后进行。第八轮的 XRT `unexpected command state` 和 TDR 仍是重要停止案例，任何新的 XRT 异常都应立即终止本轮实机测试。

`run_silicon_verify.py` 在 NPU1 上运行指令探针，可用 `--model` 与 C++ 参考模型对拍，或用 `--capture-events` 检查核心事件序列。

## 流水线冒险探针

`pipeline_hazards.s` 和 `run_pipeline_hazards.py` 在 Ryzen 7 8845HS（XDNA1 / NPU1）上测量流水线停顿、数据依赖和存储可见性。`d` 表示生产者与消费者的发射包编号之差，`d=0` 是同包，`d=1` 是相邻两包。

- **P-06** 对 `lda` 和 `vlda` 分别在第 `k=1`、`k=3` 包制造同 bank 冲突，并用不同 bank 做对照。两组均在 `k=7` 首次读到新值，计时分别为 19 和 18 拍。
- **P-07** 扫描 `vadd.32 → vadd.32`、`vmac → vmac`、`vmac.f → vmac.f`、`mul → add`，最小距离依次为 1、2、4、2。同拍争用标量写口时，`add` 写回保留，`mul` 写回丢失。脚本覆盖相同和不同目的寄存器，也检查可编码的 `mul; add.nc` 同包形式。
- **P-13** 扫描 `st`、`vst.srs.d16.s32` 和 `st.s8` 写入后同址 `lda` 首次读到新值的距离，依次为 1、2、6。子字读改写在 `d=0..5` 覆盖全字写入，在所测的 `d=6..10` 保留全字写入。

使用装有 IRON/mlir-aie、llvm-aie（Peano）、NumPy 和 XRT Python 绑定（`pyxrt`）的 Python 环境。将 `PEANO_INSTALL_DIR` 和 `MLIR_AIE_INSTALL_DIR` 指向各自的安装目录，然后在本目录执行。

```bash
export PATH="$MLIR_AIE_INSTALL_DIR/bin:$PATH"
export PYTHONPATH="$MLIR_AIE_INSTALL_DIR/python${PYTHONPATH:+:$PYTHONPATH}"
export LD_LIBRARY_PATH="$MLIR_AIE_INSTALL_DIR/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

python run_pipeline_hazards.py --compile-only
fuser -v /dev/accel/accel0
# 确认设备空闲后先试跑一个短档位。
: "${READY_FILE:?请先将 NPU 交接文件路径设置到 READY_FILE}"
python run_pipeline_hazards.py --case p06_lda_separate_3 --repeat 1 --ready-file "$READY_FILE"
python run_pipeline_hazards.py --ready-file "$READY_FILE"
```

脚本在上板前核对指令包、调用参数和物理 MLIR 的 `keep_pkt_header`，每次上板前都检查 NPU 占用。每档默认独立运行 3 次，单次 XRT 等待上限为 2 秒，进程超时为 60 秒。指定 `--repeat 1` 可让每档只跑一次。

`run_pipeline_hazards.py` 输出各探针的 PASS/FAIL 和关键距离，任何观测不符或执行失败时返回非零。被测核通过启动 FIFO 开始运行，并在探针写回完成后发送完成令牌；观察核收到令牌后才读取结果。主机等待输出 DMA 完成后再复位两个核心。每次运行的日志、镜像和 `results.csv` 保存在 `/tmp/aie2_pipeline_probes_build/run-*/`。4 个 P-07 同槽指令包和 P-13 的 `lda; st.s8` 同槽指令包由汇编器拒绝，脚本检查对应诊断。

`run_pipeline_verified_flow.py` 保留 `control_flow.s` 的有界观察核结构。其运行序列在 DMA 前开启目标 Tile 的核心处理器总线访问，使 `lda.tm`/`st.tm` 可访问 TM 窗口。第九轮已知答案 `p07_vadd_1` 通过，读回 8 lane 均为 6，计时 11 拍。

## 锁停顿期间的流水线探针

`p06_lock_stall.s` 和 `run_p06_lock_stall.py` 比较无停顿和锁停顿时的 `lda`、`vlda` 可见距离。目标寄存器先有旧值，存储器中是新值。观察核先放行被测核，再延迟 128 个包释放锁；它在固定窗口后读取结果、源值和完成标记。

距离 6 的读回可区分停顿期间在途 load 是否继续写回：旧值符合流水线冻结，新值表明 load 在等待期间已写回。距离 7 是新值对照。此前的锁停顿探针曾在距离 7 读到新值，但不能区分冻结与部分排空。

本轮 8845HS 设备检查和旧 `acq_control` 对照通过。之后 P-13 的首次 dispatch 出现 XRT 异常并触发 TDR，本轮未运行新的 P-06 档位。新探针的 8 个锁与对照档均已离线编译，尚无新实测结果。AXI-Stream 空端口停顿未测：当前单观察核若以阻塞式 `MS` 供数，观察核的读回完成会依赖被测核接收数据，无法满足独立读回条件。

```bash
python run_p06_lock_stall.py --compile-only
fuser -v /dev/accel/accel0
: "${READY_FILE:?请先将 NPU 交接文件路径设置到 READY_FILE}"
python run_p06_lock_stall.py --case p06_control_lda_6 --repeat 1 --ready-file "$READY_FILE"
python run_p06_lock_stall.py --case p06_lock_lda_6 --repeat 1 --ready-file "$READY_FILE"
python run_p06_lock_stall.py --case p06_lock_lda_6 --repeat 3 --ready-file "$READY_FILE"
python run_p06_lock_stall.py --case p06_control_lda_7 --repeat 1 --ready-file "$READY_FILE"
python run_p06_lock_stall.py --case p06_lock_lda_7 --repeat 1 --ready-file "$READY_FILE"
python run_p06_lock_stall.py --case p06_lock_lda_7 --repeat 3 --ready-file "$READY_FILE"
python run_p06_lock_stall.py --case p06_lock_vlda_6 --repeat 1 --ready-file "$READY_FILE"
python run_p06_lock_stall.py --case p06_lock_vlda_6 --repeat 3 --ready-file "$READY_FILE"
```

脚本检查交接文件、设备空闲状态和物理路由的 `keep_pkt_header`；主机只等待相邻观察核的输出，读回后通过 NPU 控制寄存器复位被测核。XRT 等待上限为 2 秒，子进程超时为 60 秒。

## P-07 其他旁路与结构冒险组合

`pipeline_hazards.s` 原有 `vadd.32 → vst` 距离 0、1、2 档和 `lda → mova`、`vlda → vpack` 候选。上一轮 `vadd.32 → vst` 的 `d=2` 试跑发生 XRT `unexpected command state`，没有读回数据；本轮内核日志记录 TDR 超时和上下文恢复失败。链接包表明 `vadd.32` 写 `x0`，`vst` 读 `wl0`，而 `wl0` 是 `x0[255:0]`，该包序确实把结果低半部传给存储指令。异常档的测试地址位于本地数据 SRAM，函数会返回。旧单核输出路径在等待 DMA 前复位被测核，现已改为独立观察核读回、DMA 完成后复位。由于 XRT/TDR 根因仍未确认，本轮没有重试该档。

```bash
python run_pipeline_hazards.py --compile-only --case 'p07_lda_mova_*'
python run_pipeline_hazards.py --compile-only --case 'p07_vlda_vpack_*'
fuser -v /dev/accel/accel0
: "${READY_FILE:?请先将 NPU 交接文件路径设置到 READY_FILE}"
python run_pipeline_hazards.py --case p07_lda_mova_6 --repeat 1 --ready-file "$READY_FILE"
```

XRT 异常后停止了本轮所有后续 dispatch。板上试跑前须检查设备空闲，并给脚本提供交接文件；XRT 等待上限为 2 秒，子进程超时为 60 秒。出现异常时先停下并分析原因。

离线反汇编显示 `vadd.32 x0` 后隔一个 NOP 发射 `vst wl0`。寄存器映射中 `wl0=x0[255:0]`，所以该距离 2 档能检查结果低半部的存储依赖。链接结果将 store 目标定位到本地数据 SRAM 的 `0x70420`；测试函数没有循环或跳转跑飞，会返回。该次单核控制序列在等待输出 DMA 前复位被测核，主机完成也依赖该核返回。这一完成路径缺陷已在新探针中修正，但与 XRT/TDR 的因果关系仍未确定，因此本轮未重试。

## `st.s16` 子字窗口探针

`pipeline_hazards.s` 的 P-13 扩展测量 `st.s16 → lda` 同址可见距离、与完整 word store 的同字覆盖，以及窗口内访问同 Bank 其他字和其他 Bank 地址。

本轮先检查设备空闲并运行 `acq_control` 对照，通过后开始 P-13。首档 `p13_half_10` 在 XRT 等待时出现 `unexpected command state`，内核随后报告 TDR 超时、设备无进展和上下文恢复失败；没有读回结果，也没有继续任何上板。离线反汇编确认测试段为 `st.s16`、10 个 NOP、`lda`，输入和输出均位于数据 SRAM。该次生成的控制序列在输出 DMA 等待完成前复位被测核，主机完成也依赖被测单核返回。现已改用相邻观察核独立读回，并把复位放在输出 DMA 等待之后。该修正已离线构建，硬件是否恢复及 TDR 根因是否完全解决均未验证。

```bash
python run_pipeline_hazards.py --compile-only --case 'p13_half*'
fuser -v /dev/accel/accel0
: "${READY_FILE:?请先将 NPU 交接文件路径设置到 READY_FILE}"
python run_pipeline_hazards.py --case p13_half_10 --repeat 1 --ready-file "$READY_FILE"
```

每次 dispatch 前脚本会再次核对交接文件与设备占用。新档先单独试跑，再针对该档运行三次；读取输出后运行时序列复位被测核。XRT 等待上限为 2 秒，子进程超时为 60 秒。

## 新存储类型到 `rel` 的探针

`lock_release_ordering.s` 和 `run_lock_release_ordering.py` 增加 `st.s16` 与 `vst.conv.bf16.fp32`，分别用相邻 Tile 核和 MM2S BD 获取锁并观察数据。新增档位 `d=1…12` 均已离线构建。

本轮 P-13 首档发生 XRT/TDR 异常后停止了全部后续上板，因此没有运行 P-15。MM2S BD 属于 DMA 锁请求路径；外部主机 MM AXI 锁请求路径也未运行。

```bash
python run_lock_release_ordering.py --compile-only --case 'core_half_*'
fuser -v /dev/accel/accel0
: "${READY_FILE:?请先将 NPU 交接文件路径设置到 READY_FILE}"
python run_lock_release_ordering.py --case core_half_1 --repeat 1 --ready-file "$READY_FILE"
```

每次 dispatch 前核对设备占用；新档先单独试跑，再独立运行三次。观察结果读回后通过 NPU 控制寄存器复位被测核。XRT 等待上限为 2 秒，子进程超时为 60 秒。

## 锁与存储访问顺序探针

`lock_release_ordering.s` 和 `run_lock_release_ordering.py` 测量 AIE2 核心锁获取到读取，以及存储到锁释放的时序。脚本扫描 core B 的 `acq` 到 `lda` 距离 `k=1…10`，再扫描 `st`、`vst.srs.d16.s32`、`st.s8`、`st.s16` 和 `vst.conv.bf16.fp32` 到 `rel` 的距离 `d=1…12`。DMA 变体支持这些存储类型。默认每档运行三次，`--case` 可选择档位，`--repeat` 可调整重复次数，`--load-distance` 可固定 core B 的读取距离。

在 Ryzen 7 8845HS 上，core B 从 `k=4` 起三次均读到新值，`k=1…3` 均读到旧值。core B 在所测三类存储的 `d=1…12` 均读到新值。MM2S BD 消费者的 `st` 从 `d=1` 起稳定读到新值，`st.s8` 从 `d=2` 起稳定读到新值。早期计时器和晚期计时器读数显示 core B 的获取锁停顿可达约 145 拍。core B 的 `d=1` 读取路径在 `rel` 后约 5–6 拍进入 E5 访存阶段，因此存储到释放的核心扫描未能分辨出 LLVM 调度器给出的 4、6、10 拍保守距离。

```bash
python run_lock_release_ordering.py --compile-only
fuser -v /dev/accel/accel0
: "${READY_FILE:?请先将 NPU 交接文件路径设置到 READY_FILE}"
python run_lock_release_ordering.py --case acq_word_4 --repeat 1 --ready-file "$READY_FILE"
python run_lock_release_ordering.py --ready-file "$READY_FILE"
```

## `done` 与锁立即数边界探针

`done_and_lock_limits.s` 和 `run_done_and_lock_limits.py` 测量 `done` 之后的存储包，以及 `acq -64` 和大于 63 的 `rel` 增量。DONE 探针先将 12 个不同标记写入本地缓冲区，再在 `done` 后逐包写入相同标记；NOP 档作为存储与回读对照。锁探针由相邻核心观察锁值和溢出／下溢状态，`acq -64` 档完成观察后复位测试核心。

在 Ryzen 7 8845HS 上，`done` 后第 1–4 个标记写入可见，第 5–12 个仍为初始化值，3 次结果一致；NOP 对照的 12 个标记全部可见。`acq -1` 将锁值从 5 减至 4，`rel +1` 将其从 5 加至 6。`acq -64` 在初值 0 和 63 时均未见核心继续推进，锁值保持不变。`rel` 寄存器值 64、65、127 的实测结果依次为锁值 5、6、4，其中前两档置下溢状态。

```bash
python run_done_and_lock_limits.py --compile-only
fuser -v /dev/accel/accel0
python run_done_and_lock_limits.py --case acq_control --repeat 1
python run_done_and_lock_limits.py
```

运行前脚本会核对链接后的指令包和物理路由头。每次 dispatch 前检查设备占用，XRT 等待上限为 2 秒，进程超时为 60 秒；默认每档独立运行 3 次。DONE 结果反映标记存储的可见性，本探针没有直接读取测试核心的 `CORE_STATUS.lock_stall` 位。

## 数据地址窗口探针

`address_windows.s` 和 `run_address_windows.py` 测量 AIE2 核心普通 load/store 对 `0x00000–0x7FFFF` 的译码，重点是 `0x00000–0x3FFFF` 与 `0x40000–0x7FFFF` 的关系。被测核心取阵列内部的 (1,3)，四个方向各有 memory module：South (1,2)、West (0,3)、North (1,4)、本地 (1,3)。探针先通过 NPU 控制流在四个 module 的相同偏移预写不同签名，再由被测核心读写，结果由北侧相邻核心延时后分早、晚两次读出，主机的完成等待不依赖被测核心。被测核心的 `CORE_STATUS` 和 4 个事件状态字在访问前后各读一次，运行结束后经 NPU 控制寄存器复位。

在 Ryzen 7 8845HS 上，高窗口 `0x40000/0x50000/0x60000/0x70000` 依次对应 South、West、North、本地 module，与文档一致。低窗口按 64 KiB 分块，`0x00000/0x10000/0x20000/0x30000` 块分别与 South、West、North、本地 module 相同，即 `addr ^ 0x40000`（此范围内等价于 `addr + 0x40000`）：读取起点、`0x1000`、`0x7FFC`、`0xFFFC` 四种块内偏移均读到对应高窗口的签名，没有读零，也没有停顿；store 到低地址会写入对应的物理 module，其余三个 module 不变。每次低地址访问都置位 `DM_ADDRESS_OUT_OF_RANGE`（事件 60）及错误组事件，`CORE_STATUS` 仍只有 enable 位，核心未被停住。post-increment 指针从 `0x3FFFC` 加 4 得 `0x40000`，继续读出 South 的签名，指针没有回绕；从 `0x7FFFC` 加 4 得 `0x80000`，指针保留 20 位值。

```bash
python run_address_windows.py --compile-only
fuser -v /dev/accel/accel0
python run_address_windows.py --case high_base --repeat 1
python run_address_windows.py --case low_01000 --repeat 1
python run_address_windows.py
```

每个低地址读或写是独立的一档、独立编译，且新档位先单独试跑一次。运行前脚本核对链接后的测试地址、指令包和物理路由头，每次 dispatch 前检查设备占用；XRT 等待上限为 2 秒，进程超时为 60 秒，每档默认运行 3 次。运行结束后脚本复位被测核心。本探针没有覆盖阵列边缘缺少邻居的核心，也没有测试向量 load/store 和多字访问。

## 编码与状态探针

`spec_p08_p11.s` 和 `run_spec_p08_p11.py` 测量 SBZ 位、矩阵控制字 `conf`、移位量寄存器 `s0..s3`、`CORE_ID` 及 `vclr bm` 对 `srFPFlags` 的影响。SBZ 档在汇编后修改目标指令机器码；`conf` 档比较 INT8 矩阵结果；寄存器档写入高位值并读取多个 Tile 的 `CORE_ID`；标志档分别以零和非零值初始化 `srFPFlags`。

在 Ryzen 7 8845HS 上，`vadd.32` 的测试位非零时结果与基线一致。`lda.s8` 的测试位非零后被解码为另一条向量 load，核心继续运行，但结果与基线不同。矩阵 `conf[15]` 和 `conf[24]` 非零时结果与基线一致；测试的未列出 `amode` 和 `variant` 分别产生部分结果和全零结果，核心均继续运行。`s0..s3` 写入后只保留低 6 位，读取为零扩展。所测 Tile 的 `CORE_ID` 在 MLIR 列 0/1、行 2/3 上分别为 `0x00010002`、`0x00020002`、`0x00010003`、`0x00020003`。`vclr bm` 在 `crFPMask=31` 时保留已初始化的零值和 `0x1f` 标志值。各档三次正式测量一致。

```bash
python run_spec_p08_p11.py --compile-only
fuser -v /dev/accel/accel0
python run_spec_p08_p11.py --case 'p08_*' --repeat 1
python run_spec_p08_p11.py --case 'p09_*' --repeat 1
python run_spec_p08_p11.py --case 'p10_*' --repeat 1
python run_spec_p08_p11.py --case 'p11_*' --repeat 1
python run_spec_p08_p11.py
```

每个档位独立编译，新档位先单独运行一次。被测核心在执行风险指令前释放相邻观察核心，观察结果由观察核心写回。每次 dispatch 前检查设备占用，XRT 等待上限为 2 秒，进程超时为 60 秒；物理指令包要求 `keep_pkt_header = true`。读回状态与结果后，脚本经 NPU 控制寄存器复位被测核心。对未测试的 SBZ 位、`conf` 组合和 Tile 坐标不作推断。

## 控制流边界探针

`control_flow.s` 和 `run_control_flow.py` 测量 `lc=0` 时的零开销循环、循环设置到末包距离不足 112 B 的行为，以及 `j`、`jl`/`ret` 和 `ls` 目标仅按 2 B 对齐时的控制转移。P-02 用相邻观察核在固定窗口后读取计数和 `lc`；P-03 与 P-05 使用已知迭代数，比较观察核读回的标记。观察核完成后，运行序列经 NPU 控制寄存器复位被测核心，主机等待不依赖被测核心退出。

在 Ryzen 7 8845HS 上，`lc=0` 的 8 种设置（`movx`/`add.nc` 写入，`lc` 写入到 `ls` 相距 16、32、48、80 B）各运行 3 次，均观察到 `lc` 回卷到 `0xFFFFFFF0` 或 `0xFFFFFFF1` 后循环仍在继续。另一个 `movx lc,#0` 档将 `ls` 设为 `2 mod16`，三次均在两次循环体写入后落下，采样 `lc=0xFFFFFFFF`。从写 `lc` 的最后设置包到 `le` 所指末包的距离为 112、96、80 B 时，各 3 次均执行 3 次并以 `lc=1` 落下；64 B 档分别观察到 4 次写入、4 次写入和 1 次写入，末次读数对应 `lc=1、1、3`；48、32、16 B 档各 3 次均只观察到 1 次写入，`lc` 保持 3。直接分支目标、调用目标和 `jl` 后的返回点均设为地址模 16 等于 2，标记均正确到达；`ls` 目标模 16 等于 2 时稳定观察到 2 次写入和 `lc=2`，对照的 16 B 对齐循环执行 3 次并以 `lc=1` 落下。

```bash
set -o pipefail
export BUILD_DIR="$(python run_control_flow.py --compile-only | sed -n '1p')"
fuser -v /dev/accel/accel0
: "${READY_FILE:?请先将 NPU 交接文件路径设置到 READY_FILE}"
python run_control_flow.py --run-built "$BUILD_DIR" \
    --case p02_movx_gap0 --run-ids 1 --repeat 1 --ready-file "$READY_FILE"
python run_control_flow.py --run-built "$BUILD_DIR" \
    --case p02_movx_gap0 --run-ids 2,3 --repeat 2 --ready-file "$READY_FILE"
python run_control_flow.py --run-built "$BUILD_DIR" \
    --case p02_unaligned_ls_movx --run-ids 1 --repeat 1 --ready-file "$READY_FILE"
```

离线构建检查目标地址、循环间距、链接后的指令包、观察核参数和物理路由的 `keep_pkt_header = true`。每档独立运行 3 次，新档先单独运行 1 次；XRT 等待上限为 2 秒，进程超时为 60 秒。回卷循环和短距离循环都由观察核限时读回，再复位被测核心。若观察核不能完成读回，该档停止并检查设备状态。
