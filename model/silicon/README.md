# AIE2 实机探针

本目录包含在 Ryzen 7 8845HS（XDNA1 / NPU1）上运行的指令探针、驱动脚本，以及 C++ 参考模型的对拍工具。各探针对应的未决问题见 [../../todo.md](../../todo.md)，已确认的结论已写入规范正文。

## 文件一览

| 文件 | 作用 |
|---|---|
| `run_silicon_verify.py`、`probe.cc`、`pipeline.s`、`cascade.cc`、`cascade_halves.s`、`events.s`、`fixture.hpp` | 指令探针与对拍：在 NPU1 上运行，用 `--model` 与 C++ 参考模型对拍，或用 `--capture-events` 检查核心事件序列 |
| `pipeline_hazards.s`、`run_pipeline_hazards.py` | 流水线冒险探针（P-06 bank 冲突、P-07 写回与旁路、P-13 子字存储），观察核等待被测核的完成令牌 |
| `pipeline_verified_flow.s`、`run_pipeline_verified_flow.py` | 同类流水线探针的有界观察核版本（见下文），新探针推荐使用 |
| `p06_lock_stall.s`、`run_p06_lock_stall.py` | 锁停顿期间在途 load 是否冻结 |
| `lock_release_ordering.s`、`run_lock_release_ordering.py` | `acq` 到读取、存储到 `rel` 的时序 |
| `done_and_lock_limits.s`、`run_done_and_lock_limits.py` | `done` 之后的存储包、`acq -64` 与大于 63 的 `rel` 增量 |
| `address_windows.s`、`run_address_windows.py`、`address_windows_p01b.s`、`run_address_windows_p01b.py` | 数据地址窗口标量、向量、多字及边缘 Tile 探针 |
| `spec_p08_p11.s`、`run_spec_p08_p11.py` | SBZ 位、`conf`、`s0..s3`、`CORE_ID`、`vclr bm` |
| `core_id_grid.s`、`run_core_id_grid.py` | `CORE_ID` 全网格取值与设备分区宽度对照 |
| `control_flow.s`、`run_control_flow.py` | 零开销循环、循环设置距离、2 B 对齐的控制转移 |
| `reference.cc` | C++ 参考模型的探针入口 |

## 环境与上板前提

使用装有 IRON/mlir-aie、llvm-aie（Peano）、NumPy 和 XRT Python 绑定（`pyxrt`）的 Python 环境。将 `PEANO_INSTALL_DIR` 和 `MLIR_AIE_INSTALL_DIR` 指向各自的安装目录，然后在本目录执行。

```bash
export PATH="$MLIR_AIE_INSTALL_DIR/bin:$PATH"
export PYTHONPATH="$MLIR_AIE_INSTALL_DIR/python${PYTHONPATH:+:$PYTHONPATH}"
export LD_LIBRARY_PATH="$MLIR_AIE_INSTALL_DIR/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
```

所有 `run_*.py`（`run_silicon_verify.py` 除外）共用以下约定：

- `--compile-only`：只做离线构建与检查，不接触设备。上板前先跑一遍。
- `--case <glob>`：按通配符选档；`--repeat N`：每档独立运行 N 次，默认 3 次。新档先用 `--repeat 1` 单独试跑，再放大重复次数。
- `--ready-file <路径>`：上板必须提供的交接文件，每次 dispatch 前脚本都会检查它是否存在。
- 上板前检查设备空闲：`fuser -v /dev/accel/accel0` 应无输出；脚本在每次 dispatch 前也会再检查一次。
- 超时：单次 XRT 等待上限 2 秒，每次运行的子进程超时 60 秒。
- 脚本会核对链接后的指令包、调用参数与物理 MLIR 的 `keep_pkt_header = true`，不通过则不上板。
- 每次运行的日志、镜像和 `results.csv` 保存在 `/tmp/` 下的构建目录中（如 `/tmp/aie2_pipeline_probes_build/run-*/`）。出现 XRT 异常时立即停止，不要重试，先分析原因。

### 使用 `lda.tm` / `st.tm` 的探针

TM 窗口（`0x80000` 起）经核心处理器总线访问。**任何使用 `lda.tm`/`st.tm` 的探针，必须在运行序列中于启动核心和 DMA 之前，对目标 Tile 的 `Core_Processor_Bus`（`0x32038`）bit 0 写 1**；该位复位值为 0，为 0 时核心会停在 `lda.tm` 处。计时用的 `lda.tm` 读数就依赖这一点。`run_pipeline_verified_flow.py` 与健康检查探针已内置此写入。

## 两套流水线探针驱动

两者都用相邻观察核读回结果、被测核运行完后由运行序列复位，主机的完成等待不依赖被测核返回，区别在观察核何时读回。

| | `run_pipeline_hazards.py` | `run_pipeline_verified_flow.py` |
|---|---|---|
| 观察核 | 等待被测核发来的完成令牌，收到后才读结果 | 有界轮询就绪标记（有次数上限），随后等待固定窗口再读回 |
| 被测核停滞时 | 令牌不会到来，作业等待到超时 | 轮询和窗口均有界，作业仍会完成，读回可显示被测核没有走完 |
| 使用的汇编 | `pipeline_hazards.s` | `pipeline_verified_flow.s` |

被测核一旦停滞（如漏开处理器总线、写回冲突后行为异常），令牌式观察核会使整个作业挂住。因此新探针推荐使用有界观察核驱动。两者都已通过已知答案对照 `p07_vadd_1`：读回 8 个 lane 均为 6，计时 11 拍。

```bash
python run_pipeline_verified_flow.py --compile-only
fuser -v /dev/accel/accel0
: "${READY_FILE:?请先将 NPU 交接文件路径设置到 READY_FILE}"
python run_pipeline_verified_flow.py --case p07_vadd_1 --repeat 1 --ready-file "$READY_FILE"
python run_pipeline_hazards.py --case p06_lda_separate_3 --repeat 1 --ready-file "$READY_FILE"
```

### 有界观察核流程的用例（`run_pipeline_verified_flow.py`）

用例名为 `<探针>_<变体>_<距离>`，可用 `--case` 按通配符选择。

- **P-17 `st.tm`**：`p17_st_tm_bus_off_0` 保持 `Core_Processor_Bus` 为 0，`p17_st_tm_bus_late_enable_0` 在启动 DMA 之后再置位该位（延迟开启变体）。结果：该位为 0 时核心停在 `st.tm`，置位后继续执行。
- **P-13 子字存储同拍写冲突**：`p13_half_other_samebank_<d>`、`p13_half_other_bank_<d>`（`d=0..12`）在 `st.s16` 之后相隔 `d` 个包发射 `st`，写同 bank 的另一个字或另一个 bank 的字。结果：只有 `d=6` 时子字写回丢失，其余距离正常，计时不变。
- **P-13 存储类型扫距**。用 `--compile-only --case 'p13_pair_*'` 选择下列用例。结果 CSV 的 `observed` 先记录第一条存储的目标字，再记录第二条存储的全部目标字（标量 1 个字，向量 8 个字），`cycles` 记录计时，`completion_marker` 记录被测核的完成标记 `0xb10b0001`，`xrt_state` 记录 XRT dispatch 状态。
  - `p13_pair_byte_samebank_<d>`、`p13_pair_byte_otherbank_<d>` 比较 `st.s8 → st` 写同 bank 异字、异 bank 两种地址关系，均扫 `d=0..12`。归档全量扫描的 samebank 地址为 word 4→word 1（异行），仅 d=6 丢失第一条写回，3/3；恢复版补测 word 4→word 5（同一个 128 位行），d=6 同样丢失，3/3，邻距 d=5、7 正常，各 3/3。otherbank 变体也仅在 d=6 丢失，3/3；以上计时均为 `10+d`。
  - `p13_pair_half_{vst,srs,conv,pack,byte,half}_<d>` 比较 `st.s16` 后发射 `vst`（256 位）、`vst.srs.d16.s32`、`vst.conv.bf16.fp32`、`vst.pack.s8.s16`、`st.s8`、`st.s16`，第二目的地址均在异 bank。各扫 `d=0..12`，其中 `byte` 和 `half` 的 `d=0` 检查汇编器拒绝同占 `lda` 槽，实机扫 `d=1..12`。
- **P-16 寄存器读口冲突**：`p16_rr_word_bundle_0` 与 `p16_rr_byte_<4..8>` 测试 `st`/`st.s8` 和读取 conf 的 `vmac` 对 `R_RV_PORT` 的同包与 d=6 冲突；`p16_rr_conf_r5_ref_0` 记录 conf=`r5=7` 的累加器结果。`p16_prm_bundle_0` 使用指向 word 40 的诱饵指针测试 `P_RM_PORT`，`p16_prm_nonshared_bundle_0` 是不共享该端口的对照；`p16_wrs_vunpack_vst_<4..8>` 测试 `W_RS_PORT` 的预测 d=6；`p16_cm_vaddmac_srs_<0..4>` 及 `p16_cm_srs_baseline_0` 测试 `CM_RM_PORT`，复测顺序为先 `vaddmac`、后 `vst.srs`。所有向量访存基址均 32 字节对齐，数据初始化于 shared。R_RV 同包及 d=6 时存储读到 `r4=8`，W_RS d=6 时 `vunpack` 读到 `wl1`；P_RM 无可见影响。CM_RM 的 SRS-only 基线三次读回 `0x1234`；新顺序 d=0..4 均无可见影响，计时为 `10+d`，包括预测 d=2 冲突点。旧顺序 `p16_cm_srs_vaddmac_<0..4>` 保留为未构成冲突的对照。全程无卡死或 XRT 异常。

```bash
python run_pipeline_verified_flow.py --compile-only --case 'p16_*'
```
- **P-07 写回冲突**：`p07_lda_mova_<d>`（`d=5/6/7`）、`p07_vlda_vpack_<d>`（`d=4/5/6`）为正序用例；`p07_lda_mova_rev_alt_<d>`、`p07_vlda_vpack_rev_alt_<d>` 为反序用例（短延迟的 `mova`/`vpack` 在前，load 在后，写同一个寄存器）；`p07_lda_mova_separate_<d>`、`p07_vlda_vpack_separate_<d>` 为两条指令写不同目的寄存器的用例。正序结果：同拍写回时只有 `mova`、`vpack` 的结果留在寄存器中。

注意事项：

- P-07 向量反序用例（`vpack` 在前、`vlda` 在后写同一个 `w`，即 `p07_vlda_vpack_rev_alt_<d>`）在相隔 4 个包时读回的 8 个 lane 都是非预期值，相隔 6 个包时设备超时、硬件上下文恢复失败，原因未查清，查清前不要运行。
- `p06_lock_stall.s` 的 observer 直接对本 Tile 执行 `rel #15`、`rel #14`，没有绑定到被测 Tile（row 2）声明的锁，被测核会停在初始 gate `acq`，修正前结果无效。

P-13 存储类型扫距结果：`st.s16 → vst`、`vst.srs.d16.s32`、`vst.pack.s8.s16` 的第一条写回分别在 d=6、4、6 丢失，与预测一致；`vst.conv.bf16.fp32` 在 d=6 丢失，表现与 E5 写回的 `vst` 相同，工具链将它列为 E7 的约束较保守。第二条为 `st.s8` 或 `st.s16` 时，第一条在 d=1..3 丢失、d≥4 正常，原因未明。向量冲突时 8 个目标字均未写入向量数据，word 0 读到 `0x76545678`、其余 7 个字保持旧值；第一目标保持旧值，暂不据此判断写口机制。
- 有界观察核轮询 shared word 0 的 ready 标记 `0x13579bdf`。被测核的测试体不要改写该 word；曾有探针覆盖此标记后命令不完成并触发 TDR，具体机制尚未确认。

## 探针组与当前结果

`d` 表示生产者与消费者的发射包编号之差，`d=0` 是同包，`d=1` 是相邻两包。

### 流水线冒险（`pipeline_hazards.s`）

- **P-06 bank 冲突**：对 `lda` 和 `vlda` 分别在第 `k=1`、`k=3` 包制造同 bank 冲突，并用不同 bank 做对照。两组均在 `k=7` 首次读到新值，计时分别为 19 和 18 拍。
- **P-07 写回与旁路**：`vadd.32 → vadd.32`、`vmac → vmac`、`vmac.f → vmac.f`、`mul → add` 的最小距离依次为 1、2、4、2。同拍争用标量写口时，`add` 写回保留，`mul` 写回丢失。`vadd.32 → vst`：`d=0`、`d=1` 存储旧值，`d≥2` 存储新结果。`lda → mova` 的 `d=5/6/7` 读回 `0x76543210` / `0x246` / `0x246`；`vlda → vpack` 的 `d=4/5/6` 读回 `0x76543210` / `0x34343434` / `0x34343434`（8 个 lane 相同）；这两组同拍写回同一寄存器时的结果见下文有界观察核用例。4 个 P-07 同槽指令包和 P-13 的 `lda; st.s8` 同槽指令包由汇编器拒绝，脚本检查对应诊断。
- **P-13 子字存储**：`st`、`vst.srs.d16.s32`、`st.s8`、`st.s16` 写入后同址 `lda` 首次读到新值的距离依次为 1、2、6、6。子字存储后同字的全字存储：`d=0..5` 被子字合并结果覆盖，`d=6..10` 全字存储生效。子字窗口内访问其他地址：`d=1,3,5,7,10` 读到更新后的值，`d=6` 的同 bank 与另一 bank 变体都读到旧值（周期 16，模型预测 17）；该现象的解释与补充用例见下文有界观察核用例。

```bash
python run_pipeline_hazards.py --compile-only --case 'p13_half*'
python run_pipeline_hazards.py --compile-only --case 'p07_lda_mova_*'
python run_pipeline_hazards.py --compile-only --case 'p07_vlda_vpack_*'
```

### 锁停顿期间的流水线（`p06_lock_stall.s`）

比较无停顿和锁停顿时 `lda`、`vlda` 的可见距离。目标寄存器先有旧值，存储器中是新值；观察核先放行被测核，再延迟 128 个包释放锁，固定窗口后读取结果、源值和完成标记。距离 6 的读回可区分停顿期间在途 load 是否继续写回：旧值符合流水线冻结，新值表明 load 在等待期间已写回；距离 7 是新值对照。8 个锁与对照档已可离线编译，实机结论尚未确定。AXI-Stream 空端口停顿未测：单观察核以阻塞式 `MS` 供数时，观察核的读回依赖被测核接收数据，无法满足独立读回条件。

```bash
python run_p06_lock_stall.py --compile-only
python run_p06_lock_stall.py --case p06_control_lda_6 --repeat 1 --ready-file "$READY_FILE"
python run_p06_lock_stall.py --case p06_lock_lda_6 --repeat 1 --ready-file "$READY_FILE"
python run_p06_lock_stall.py --case p06_lock_vlda_6 --repeat 1 --ready-file "$READY_FILE"
```

### 锁与存储访问顺序（`lock_release_ordering.s`）

扫描 core B 的 `acq` 到 `lda` 距离 `k=1…10`，以及 `st`、`vst.srs.d16.s32`、`st.s8`、`st.s16`、`vst.conv.bf16.fp32` 到 `rel` 的距离 `d=1…12`；DMA 变体支持这些存储类型。`--load-distance` 可固定 core B 的读取距离。

- core B 从 `k=4` 起三次均读到新值，`k=1…3` 均读到旧值。
- core B 对所测三类存储（`st`、`vst.srs`、`st.s8`）的 `d=1…12` 均读到新值；MM2S BD 消费者的 `st` 从 `d=1` 起、`st.s8` 从 `d=2` 起稳定读到新值。获取锁的停顿可达约 145 拍。
- core B 的 `d=1` 读取路径在 `rel` 后约 5–6 拍进入 E5 访存阶段，因此核心扫描分辨不出 LLVM 调度器给出的 4、6、10 拍保守距离。
- `st.s16`（`core_half_*`，相邻 Tile 的 core B 读取）与 `vst.conv.bf16.fp32`（`dma_conv_*`，MM2S BD 读取）在 `d=1…12` 均三次读到新值；先 `rel` 后存储的对照读到旧值。MM2S BD 之外的外部主机 MM AXI 锁请求路径未测。
- P-15 剩余部分补测了 `core_conv_*`、`dma_half_*`、`dma_srs_*`，以及两个消费者的 `vst`、`vst.pack.s8.s16`，均扫描 `d=1…12`；`dma_byte_1`、`dma_byte_2` 各重复 10 次。另实测了所有七种存储与 `rel` 同包的 d=0 档。

```bash
python run_lock_release_ordering.py --compile-only
python run_lock_release_ordering.py --case acq_word_4 --repeat 1 --ready-file "$READY_FILE"
python run_lock_release_ordering.py --ready-file "$READY_FILE"
```

包括 d=0 在内，首次稳定读到新值的距离为：core 的 `st`、`vst.srs`、`vst.conv`、`vst`、`vst.pack` 均为 d=0，`st.s8`、`st.s16` 为 d=1；DMA 的 `st`、`vst.srs`、`vst.conv`、`vst`、`vst.pack` 均为 d=0，`st.s8`、`st.s16` 均为 d=2。`dma_half_1` 三次中 2 次旧值，d=2…12 均 3/3 新值。d=0 时，core 与 DMA 的 `st`、`vst.srs`、`vst.conv`、`vst`、`vst.pack` 均读新值，`st.s8`、`st.s16` 均读旧值；`core_byte_0` 单次冒烟曾读新值，随后复扫 3 次为旧值。`dma_byte_1` 复测 10 次为 4 次新值、6 次旧值，`dma_byte_2` 为 10 次新值。

离线用例可按消费者与存储类型选择，例如 `python run_lock_release_ordering.py --compile-only --case 'core_vst_*'`；同包档名为 `core_<类型>_0` 和 `dma_<类型>_0`。目前运行设计仍使用 lock 15 作为启动 gate、lock 14 作为测试锁，早写地址对照标记位于 shared word 20（`0x13579bdf`），被测存储目标为 shared word 0；新存储档不写握手标记。

### `done` 与锁立即数边界（`done_and_lock_limits.s`）

DONE 探针先将 12 个不同标记写入本地缓冲区，再在 `done` 后逐包写入相同标记；NOP 档作存储与回读对照。锁探针由相邻核心观察锁值和溢出／下溢状态。

- `done` 后第 1–4 个标记写入可见，第 5–12 个仍为初始值，3 次一致；NOP 对照 12 个标记全部可见。
- `acq -1` 将锁值从 5 减至 4，`rel +1` 从 5 加至 6。`acq -64` 在初值 0 和 63 时核心均未继续推进，锁值不变。`rel` 寄存器值 64、65、127 的结果依次为锁值 5、6、4，其中前两档置下溢状态。
- 本探针没有直接读取 `CORE_STATUS.lock_stall` 位。
- **P-04 DONE 后的寄存器写回**：`done_alu_i1..i3` 在 `done` 后第 1、2、3 包执行 `add`，随后存储；`done_alu_mul_i1_j3` 在第 1 包执行 `mul`、第 3 包存储，带对应 NOP 对照。每组 3 次均存出新值，分别为 `0x22440015` 和 `0x0000000f`，没有观测到写回取消或存储取消。

```bash
python run_done_and_lock_limits.py --compile-only
python run_done_and_lock_limits.py --case acq_control --repeat 1
python run_done_and_lock_limits.py
```

### 数据地址窗口（`address_windows.s`）

被测核取阵列内部的 (1,3)，四个方向各有 memory module：South (1,2)、West (0,3)、North (1,4)、本地 (1,3)。探针先经 NPU 控制流在四个 module 的相同偏移预写不同签名，再由被测核读写，北侧相邻核延时后分早、晚两次读出；访问前后各读一次 `CORE_STATUS` 和 4 个事件状态字。

- 高窗口 `0x40000/0x50000/0x60000/0x70000` 依次对应 South、West、North、本地 module。
- 低窗口按 64 KiB 分块，`0x00000/0x10000/0x20000/0x30000` 块分别与 South、West、North、本地相同，即 `addr ^ 0x40000`；块内四种偏移均读到对应高窗口的签名，不读零、不停顿；store 写入对应物理 module，其余三个不变。
- 每次低地址访问置位 `DM_ADDRESS_OUT_OF_RANGE`（事件 60）及错误组事件，`CORE_STATUS` 仍只有 enable 位。
- post-increment 指针从 `0x3FFFC` 加 4 得 `0x40000`，继续读出 South 的签名，不回绕；从 `0x7FFFC` 加 4 得 `0x80000`，保留 20 位值。
- 以上为标量 32-bit 访问的结果；向量、多字访问与边缘 Tile 见下文 P-01 扩展用例。

P-01 的扩展用例为 `p01b_load_*`、`p01b_store_*`、`p01b_tail_*` 和 `p01b_edge_*`：

- **内部 Tile `(1,3)`**（`p01b_load_*`、`p01b_store_*`、`p01b_tail_*`，62 个用例各运行两次，全部完成且逐次一致）：
  - 8/16/32/128/256-bit load（A、B 两个 load 单元）在 4 个低窗口块的读回与对应高窗口逐 word 相同；
  - 8/16/32/128/256-bit store 只改写对应的 South、West、North 或本地 module，子字 store 只改目标字节，其他 module 的签名保持；
  - 起点 `0x3FFE0` 的 256-bit 读，8 个 word 全部来自本地 module；
  - 所有低窗口访问都置位 `DM_ADDRESS_OUT_OF_RANGE`（事件 60），`CORE_STATUS` 只有 enable 位；
  - `vldb.4x64.lo` 取低 4 个 32 位地址。探针按 64 位间距放置地址，实际输入依次为 `A, 0, A+16, 0`。按 §5.5.2，四路有效地址为 `A, 0x10, A+8, 0x10`。输出 word 0、1、4、5 对应偏移 `0x1000`、`0x1004`、`0x1008`、`0x100c`，word 2、3、6、7 为零。此输入只能核对偶数路的窗口别名。访问后额外置位事件 23（`CORE_MEMORY_STALL`）。
- **边缘 Tile**（`p01b_edge_*`，每档 2～5 次，dispatch 全部完成，核心没有停顿）：
  - 北边缘 `(1,5)` 读 N 窗口（高窗口、低窗口别名、256-bit）：读到非零且随运行变化的值，置位 `DM_ACCESS_TO_UNAVAILABLE`（事件 66）；N 窗口标量写后核心继续执行，同样置位事件 66；
  - 南边缘 `(1,2)` 读 S 窗口：读到固定的非零值，不是预写在 Mem Tile `(1,1)` 的签名，即 S 窗口不访问 Mem Tile；高窗口与低窗口别名的读值不同；置位事件 66；
  - 西边缘 `(0,3)` 读 W 窗口（指向分区外的列）：首次读值与之后不同，之后稳定；高窗口访问没有置位事件 66 或任何错误组事件，表现与访问一个存在的存储模块相同；
  - 边缘读到的值都不是 0、全 1 或已知签名，按未定义处理。

```bash
python run_address_windows.py --compile-only
python run_address_windows.py --case high_base --repeat 1
python run_address_windows.py --case low_01000 --repeat 1
python run_address_windows.py
python run_address_windows_p01b.py --compile-only
```

### 编码与状态（`spec_p08_p11.s`）

测量 SBZ 位、矩阵控制字 `conf`、移位量寄存器 `s0..s3`、`CORE_ID` 及 `vclr bm` 对 `srFPFlags` 的影响。SBZ 档在汇编后修改目标指令机器码；被测核在执行风险指令前先释放相邻观察核，结果由观察核写回。

- `vadd.32` 的测试位非零时结果与基线一致；`lda.s8` 的测试位非零后被解码为另一条向量 load，核心继续运行，但结果与基线不同。
- 矩阵 `conf[15]` 和 `conf[24]` 非零时结果与基线一致；P-09b 的 19 个整数稠密、2 个浮点稠密和 5 个稀疏合法形式输出均非零且互不相同。稀疏 tuple 配稠密指令形式时五档均为全零。未列出的整数组合中，amode 0 全零，amode 1 有 5 档完整匹配其他合法模式、16 档全零，amode 2 有 6 档在 word 16–31 匹配部分合法结果、23 档全零，amode 3 有 8 档在 word 16–31 匹配部分合法结果、24 档全零；浮点未列出组合有 6 档匹配合法模式、23 档全零。整数 `vmul` 的 amode 2 档是浮点模式与整数指令配对，另行记录。`conf[14]`、`conf[15]`、`conf[24..31]` 改位均与基线相同，10 个模式各三次读回一致。
- `s0..s3` 写入后只保留低 6 位，读取为零扩展。
- 所测 Tile 的 `CORE_ID`：MLIR 列 0/1、行 2/3 上分别为 `0x00010002`、`0x00020002`、`0x00010003`、`0x00020003`。
- `vclr bm` 在 `crFPMask=31` 时保留已初始化的零值和 `0x1f` 标志值。
- 未测试的 SBZ 位、`conf` 组合和 Tile 坐标不作推断。

P-10 的 `p10b_grid_c<列>_r<行>` 覆盖 `npu1` 的列 0–3、行 2–5，16 个用例的两次读数全部一致，解码列号均为 MLIR 列号加 1，解码行号等于 MLIR 行号；bits 5–15 和 23–31 全为 0。`p10b_partition_npu1_1col_c0_r2`、`p10b_partition_npu1_2col_c0_r2`、`p10b_partition_npu1_3col_c0_r2` 和 `p10b_partition_npu1_c0_r2` 的读数也都为 `0x00010002`，每个两次一致。目标核经 2-word output objectfifo 回传原始 `CORE_ID` 与完成标记，目标 Tile 的 MM2S BD 和 shim S2MM DMA 均传输 2 word；主机 128-word 输出缓冲其余位置预填哨兵。

```bash
python run_core_id_grid.py --compile-only --case 'p10b_*'
python run_core_id_grid.py --case 'p10b_grid_*' --repeat 2 --ready-file "$READY_FILE"
python run_core_id_grid.py --case 'p10b_partition_*' --repeat 2 --ready-file "$READY_FILE"
```

```bash
python run_spec_p08_p11.py --compile-only
python run_spec_p08_p11.py --case 'p08_*' --repeat 1
python run_spec_p08_p11.py --case 'p09_*' --repeat 1
python run_spec_p08_p11.py --case 'p10_*' --repeat 1
python run_spec_p08_p11.py --case 'p11_*' --repeat 1
python run_spec_p08_p11.py --compile-only --case 'p11b_*'
python run_spec_p08_p11.py
```

- **P-11 `vclr bm` 与 `srFPFlags`**：`p11b_invalid_*`、`p11b_overflow_*`、`p11b_tiny_*`、`p11b_subnormal_input_*`、`p11b_exact_zero_*` 和 `p11b_normal_*` 检查不同浮点结果及 `crFPMask`；`p11b_vclr_*` 扫描初始 flags 与掩码；`p11b_overlap_invalid_d1..d8` 检查异常 `vmul.f` 与 `vclr` 的包距。浮点配置使用合法 `(amode,bmode,variant)=(2,3,0)`，输入向量位于 shared word 64..79 与 96..111，flag 前后快照位于 word 8/9。实测掩码只保留打开的标志位；正规数下溢置 `Zero|Tiny`，精确零只置 `Zero`，次正规输入读到 `Zero|Tiny`；22 个 `p11b_vclr_*` 均保持初始 flags，`p11b_overlap_invalid_d1..d8` 全部保留 Invalid，所有用例均两次一致。

- **P-08 其他格式的 SBZ 位**：dontcare 位的 `vbcst.64`、`paddb`、`padds`、`padda.3d` bit8/4 和 `vfloor` bit2 改位结果均与基线相同。固定零位 `nopx` bit19、`vadd.f` bit13、`nopxm` bit41 的改位结果也均与基线相同，LR 为 `0x60`，返回后标记存在。`vadd.f` 的 `r4=1` 将第一输入累加器 `acc1` 视为零，因此每 lane 的基线和改位结果为 `0+2.25f=2.25f`，即 `0x40100000`；若 bit13 仅影响 `acc1` 通路，本探针无法观察该差异。

### 控制流边界（`control_flow.s`）

观察核在固定窗口后读取计数和 `lc`（P-02），或读回已知迭代数下的标记（P-03、P-05）；运行序列随后复位被测核。

- `lc=0` 的 8 种设置（`movx`/`add.nc` 写入，`lc` 写入到 `ls` 相距 16、32、48、80 B）均观察到 `lc` 回卷到 `0xFFFFFFF0` 或 `0xFFFFFFF1` 后循环继续。另一个 `movx lc,#0` 档将 `ls` 设为 `2 mod 16`，三次均在两次循环体写入后落下，采样 `lc=0xFFFFFFFF`。
- 从写 `lc` 的最后设置包到 `le` 末包的距离为 112、96、80 B 时，各 3 次均执行 3 次并以 `lc=1` 落下；64 B 档分别观察到 4、4、1 次写入（末次读数对应 `lc=1、1、3`）；48、32、16 B 档只观察到 1 次写入，`lc` 保持 3。
- **P-02 `lc=0` 落下条件与 `le` 对齐**：`p02b_lc0_d<16|32|48|64|80|112>` 与同距离的 `p02b_lc3_d*` 使用单包循环体（`ls == le`），只改变写 `lc` 的包到 `le` 末包的距离；`p02b_lc3_le<2|8|12>`、`p02b_lc0_le2` 将末包起点放在对应的 mod 16 偏移，`p02b_lc3_le0` 为对齐对照。各 3 次：`lc=0` 在 d=16/32/48 执行 1 次后落下且 `lc` 保持 0，d=64/80/112 持续循环；`lc=3` 在 d=16/32/48 执行 1 次后落下且 `lc` 保持 3，d=64 分别执行 4、1、4 次，d=80/112 执行 3 次并以 `lc=1` 落下。`le` 在 2、8、12 mod 16 时均执行 1 次后落下，`lc` 保持设定值；其中 12 mod 16 档的末包跨 16 B 边界，结果与不跨界的 2 mod 16 档相同。
- **循环设置距离与计数值**：单包循环中 `ls == le == 0x1a0`。细扫 d=64/66 均 6/6 执行 1 次，d=68 在单次和 4 次之间各占 3/6，d=70..80 均 6/6 执行 3 次。顺序验证显示 d=68 时，上一次退出 LC=1 后执行 1 次并以 LC=3 退出，上一次退出 LC=3 后执行 4 次并以 LC=1 退出，支持“复位后 LC 保留，首个回跳判定使用旧值”的推断；d=64/66 在前值为 1 或 3 时均只执行 1 次，符合 LE 尚未生效的解释。V1 预设 LC=1 时短距单次落下，预设 LC=7 时 d=32/48/64/80 分别执行 6/5/4/3 次，与每缩短 16 B 多一次旧值判定的解释一致；V2 提前写 `lc=3` 时 d=32/48/64 单次落下，d=80 执行 3 次，说明 LE 延迟也会影响结果。同样字节距离下，填充包越少（周期越少），需要的距离越大；d=80 的细扫/16 B 填充分别为 39/11 个包，前者稳定执行 3 次，后者依赖旧 LC 执行 1 或 4 次。d=112 时 `lc=1/2/4/7/100` 均准确执行对应次数并以 `lc=1` 退出。
- 非对齐分支目标的标记显示，偏移 4、8、14 的陷阱会执行，偏移 0、2 不会；这支持跳转后从目标所在 16 B 块的起点继续执行、再顺序到达目标的判断。直接 `jl` 的偏移 8 正常返回；偏移 4 到达返回点但未写完成标记，偏移 14 到达目标但没有返回点标记，二者的返回路径都可能从包中间开始解码，具体异常解码尚未确认。间接 `jl` 的偏移 2、14 均返回并完成。`ls` 在 2、4、8、14 mod 16、`lc=3` 时，循环体都执行 2 次（计数字为初值 1 加迭代次数，读回 3），第二次迭代中采样到 `lc=2`，之后落下。偏移 4、8、14 的陷阱读到 2，说明第一次回跳经过对齐块起点。这与 `lc=0` 及旧的 2 mod 16 非对齐 `ls` 用例一样：`ls` 不对齐时只回跳一次。

```bash
set -o pipefail
export BUILD_DIR="$(python run_control_flow.py --compile-only | sed -n '1p')"
python run_control_flow.py --run-built "$BUILD_DIR" \
    --case p02_movx_gap0 --run-ids 1 --repeat 1 --ready-file "$READY_FILE"
python run_control_flow.py --run-built "$BUILD_DIR" \
    --case p02_movx_gap0 --run-ids 2,3 --repeat 2 --ready-file "$READY_FILE"
python run_control_flow.py --run-built "$BUILD_DIR" \
    --case p02_unaligned_ls_movx --run-ids 1 --repeat 1 --ready-file "$READY_FILE"
```
