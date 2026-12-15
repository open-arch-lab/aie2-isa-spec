# AIE2 实机探针

各探针对应的待确认问题见 [../../todo.md](../../todo.md)。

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
python run_pipeline_hazards.py --case p06_lda_separate_3 --repeat 1
python run_pipeline_hazards.py
```

脚本在上板前核对指令包、调用参数和物理 MLIR 的 `keep_pkt_header`，每次上板前都检查 NPU 占用。每档默认独立运行 3 次，单次 XRT 等待上限为 2 秒，进程超时为 60 秒。指定 `--repeat 1` 可让每档只跑一次。

`run_pipeline_hazards.py` 输出各探针的 PASS/FAIL 和关键距离，任何观测不符或执行失败时返回非零。每次运行的日志、镜像和 `results.csv` 保存在 `/tmp/aie2_pipeline_probes_build/run-*/`。4 个 P-07 同槽指令包和 P-13 的 `lda; st.s8` 同槽指令包由汇编器拒绝，脚本检查对应诊断。

## 锁与存储访问顺序探针

`lock_release_ordering.s` 和 `run_lock_release_ordering.py` 测量 AIE2 核心锁获取到读取，以及存储到锁释放的时序。脚本扫描 core B 的 `acq` 到 `lda` 距离 `k=1…10`，再扫描 `st`、`vst.srs.d16.s32` 和 `st.s8` 到 `rel` 的距离 `d=1…12`。DMA 变体扫描 `st` 和 `st.s8`。默认每档运行三次，`--case` 可选择档位，`--repeat` 可调整重复次数，`--load-distance` 可固定 core B 的读取距离。

在 Ryzen 7 8845HS 上，core B 从 `k=4` 起三次均读到新值，`k=1…3` 均读到旧值。core B 在所测三类存储的 `d=1…12` 均读到新值。MM2S BD 消费者的 `st` 从 `d=1` 起稳定读到新值，`st.s8` 从 `d=2` 起稳定读到新值。早期计时器和晚期计时器读数显示 core B 的获取锁停顿可达约 145 拍。core B 的 `d=1` 读取路径在 `rel` 后约 5–6 拍进入 E5 访存阶段，因此存储到释放的核心扫描未能分辨出 LLVM 调度器给出的 4、6、10 拍保守距离。

```bash
python run_lock_release_ordering.py --compile-only
fuser -v /dev/accel/accel0
python run_lock_release_ordering.py --case acq_word_4 --repeat 1
python run_lock_release_ordering.py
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
