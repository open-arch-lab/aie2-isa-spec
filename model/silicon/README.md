# AIE2 实机探针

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

脚本输出各探针的 PASS/FAIL 和关键距离，任何观测不符或执行失败时返回非零。每次运行的日志、镜像和 `results.csv` 保存在 `/tmp/aie2_pipeline_probes_build/run-*/`。4 个 P-07 同槽指令包和 P-13 的 `lda; st.s8` 同槽指令包由汇编器拒绝，脚本检查对应诊断。
